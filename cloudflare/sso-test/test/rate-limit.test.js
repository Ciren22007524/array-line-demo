/** 驗證限流在上游與 DO 前執行，且 cookie／query／XFF 不能重設額度。 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { protectEntry } from '../src/rate-limit.js';
import { createApp } from '../src/app.js';

const config = JSON.parse(
  readFileSync(new URL('../wrangler.jsonc', import.meta.url), 'utf8').replace(/,\s*([}\]])/g, '$1'),
);
function fixture() {
  let now = 0;
  const env = { ...config.vars, SSO_CLIENT_ID: 'array', SSO_CLIENT_SECRET: 'rate-limit-test-secret' };
  for (const spec of config.ratelimits) {
    const counters = new Map();
    env[spec.name] = {
      async limit({ key }) {
        const window = Math.floor(now / spec.simple.period);
        const entry = counters.get(key);
        const count = entry?.window === window ? entry.count + 1 : 1;
        counters.set(key, { window, count });
        return { success: count <= spec.simple.limit };
      },
    };
  }
  const request = (path, headers = {}) =>
    new Request('https://array.cirenjhong.com' + path, {
      headers: { 'CF-Connecting-IP': '203.0.113.10', ...headers },
    });
  return {
    env,
    request,
    advance: () => {
      now += 60;
    },
  };
}

test('登入每 IP 每分鐘 10 次；換 cookie、query、XFF 仍回 429，下一窗口可恢復', async () => {
  const f = fixture();
  assert.equal(new Set(config.ratelimits.map((rule) => rule.namespace_id)).size, 3);
  for (let i = 0; i < 10; i++)
    assert.equal(
      await protectEntry(
        f.request('/auth/login?attempt=' + i, {
          Cookie: 'arbitrary=' + i,
          'X-Forwarded-For': '198.51.100.' + i,
        }),
        f.env,
      ),
      null,
    );
  const limited = await protectEntry(f.request('/auth/login?another=1'), f.env);
  assert.equal(limited.status, 429);
  assert.equal(limited.headers.get('Retry-After'), '60');
  assert.equal(limited.headers.get('Cache-Control'), 'no-store');
  assert.equal((await limited.json()).error, 'rate_limited');
  assert.equal(
    await protectEntry(f.request('/auth/login', { 'CF-Connecting-IP': '203.0.113.11' }), f.env),
    null,
  );
  f.advance();
  assert.equal(await protectEntry(f.request('/auth/login'), f.env), null);
});

test('回呼額度與登入分開計算；換 state 不能重設回呼 30 次額度', async () => {
  const f = fixture();
  for (let i = 0; i < 30; i++)
    assert.equal(await protectEntry(f.request('/auth/callback?state=' + i), f.env), null);
  assert.equal((await protectEntry(f.request('/auth/callback?state=new'), f.env)).status, 429);
  assert.equal(await protectEntry(f.request('/auth/login'), f.env), null);
});

test('全入口額度 120 次，偽造 session 的超額 API 不觸碰 DO 或上游', async () => {
  const f = fixture();
  for (let i = 0; i < 120; i++) assert.equal(await protectEntry(f.request('/health'), f.env), null);
  let upstream = 0,
    storage = 0;
  const app = createApp(async () => {
    upstream++;
    throw Error('upstream must not run');
  });
  const result = await app(
    f.request('/api/me', { Cookie: '__Host-array_sso_session=' + 'a'.repeat(43) }),
    f.env,
    () => {
      storage++;
      throw Error('storage must not run');
    },
  );
  assert.equal(result.status, 429);
  assert.equal(upstream, 0);
  assert.equal(storage, 0);
});

test('登入與回呼超額時，在 session 查詢、交易消耗與換碼前拒絕', async () => {
  for (const [path, max] of [
    ['/auth/login', 10],
    ['/auth/callback', 30],
  ]) {
    const f = fixture();
    for (let i = 0; i < max; i++) await protectEntry(f.request(path), f.env);
    let called = 0;
    const app = createApp(async () => {
      called++;
      throw Error('unexpected upstream');
    });
    const result = await app(
      f.request(path, { Cookie: '__Host-array_sso_session=' + 'b'.repeat(43) }),
      f.env,
      () => {
        called++;
        throw Error('unexpected storage');
      },
    );
    assert.equal(result.status, 429);
    assert.equal(called, 0);
  }
});

test('缺少綁定或限流故障回 503，不略過保護', async () => {
  for (const name of ['REQUEST_LIMITER', 'LOGIN_LIMITER', 'CALLBACK_LIMITER']) {
    const f = fixture();
    delete f.env[name];
    assert.equal((await protectEntry(f.request('/auth/login'), f.env)).status, 503);
  }
  const f = fixture();
  f.env.REQUEST_LIMITER = {
    async limit() {
      throw Error('unavailable');
    },
  };
  let calls = 0;
  const app = createApp(async () => {
    calls++;
  });
  const result = await app(f.request('/auth/login'), f.env, () => {
    calls++;
  });
  assert.equal(result.status, 503);
  assert.equal((await result.json()).error, 'rate_limit_unavailable');
  assert.equal(calls, 0);
});
