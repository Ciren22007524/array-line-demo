/** 使用真實 RSA 簽章與隔離 fetch，確認 Worker 後端 OIDC 與 session 邊界。 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { generateKeyPair, exportJWK, SignJWT } from 'jose';
import * as oauth from 'oauth4webapi';
import { createApp } from '../src/app.js';

const origin = 'https://array.cirenjhong.com',
  issuer = 'https://auth.cirenjhong.com';
const allow = {
  async limit() {
    return { success: true };
  },
};
const env = {
  APP_ORIGIN: origin,
  SSO_ISSUER: issuer,
  SSO_CLIENT_ID: 'array',
  SSO_CLIENT_SECRET: 'test-secret',
  SSO_SCOPES: 'email profile',
  REQUEST_LIMITER: allow,
  LOGIN_LIMITER: allow,
  CALLBACK_LIMITER: allow,
};
const keys = await generateKeyPair('RS256');
const publicKey = {
  ...(await exportJWK(keys.publicKey)),
  kid: 'test-key',
  use: 'sig',
  alg: 'RS256',
};
function cookies(response) {
  return response.headers
    .getSetCookie()
    .map((value) => value.split(';')[0])
    .join('; ');
}

function fixture() {
  const records = new Map();
  const store = (key) => ({
    async put(value) {
      records.set(key, structuredClone(value));
    },
    async read() {
      const value = records.get(key);
      return value?.expires > Date.now() / 1000 ? structuredClone(value) : null;
    },
    async take() {
      const value = records.get(key);
      records.delete(key);
      return value?.expires > Date.now() / 1000 ? value : null;
    },
    async remove() {
      records.delete(key);
    },
  });
  const state = {
    exchange: 0,
    nonce: '',
    challenge: '',
    claims: {},
    down: false,
    badKey: false,
    tokenBody: null,
    tokenFailure: null,
    profile: { sub: 'usr_worker', email: 'worker@example.test', name: '<script>bad()</script>' },
    profileStatus: 200,
  };
  const app = createApp(async (input, init) => {
    const url = new URL(input);
    if (state.down)
      return new Response('{}', { status: 503, headers: { 'content-type': 'application/json' } });
    if (url.pathname === '/.well-known/openid-configuration')
      return Response.json({
        issuer,
        authorization_endpoint: issuer + '/oidc/auth',
        token_endpoint: issuer + '/oidc/token',
        jwks_uri: issuer + '/oidc/jwks',
        userinfo_endpoint: state.userinfoEndpoint || issuer + '/oidc/me',
        response_types_supported: ['code'],
        subject_types_supported: ['public'],
        id_token_signing_alg_values_supported: ['RS256'],
        token_endpoint_auth_methods_supported: ['client_secret_basic'],
        code_challenge_methods_supported: ['S256'],
      });
    if (url.pathname === '/oidc/jwks') return Response.json({ keys: [publicKey] });
    if (url.pathname === '/oidc/me') {
      if (state.profileFailure) return state.profileFailure();
      assert.equal(new Headers(init.headers).get('authorization'), 'Bearer backend-only-token');
      return Response.json(state.profile, { status: state.profileStatus });
    }
    assert.equal(url.href, issuer + '/oidc/token');
    state.exchange++;
    const params = new URLSearchParams(init.body);
    state.tokenBody = params;
    if (new Headers(init.headers).get('authorization') !== 'Basic ' + btoa('array:test%2Dsecret'))
      return Response.json({ error: 'invalid_client' }, { status: 401 });
    if (state.tokenFailure) return state.tokenFailure();
    assert.equal(params.has('client_id'), false);
    assert.equal(params.get('redirect_uri'), origin + '/auth/callback');
    assert.equal(params.get('grant_type'), 'authorization_code');
    assert.equal(params.has('client_secret'), false);
    if ((await oauth.calculatePKCECodeChallenge(params.get('code_verifier'))) !== state.challenge)
      return Response.json({ error: 'invalid_grant' }, { status: 400 });
    const key = state.badKey ? (await generateKeyPair('RS256')).privateKey : keys.privateKey;
    const idToken = await new SignJWT({
      sub: 'usr_worker',
      nonce: state.nonce,
      iss: issuer,
      aud: 'array',
      iat: Math.floor(Date.now() / 1000),
      exp: Math.floor(Date.now() / 1000) + 900,
      ...state.claims,
    })
      .setProtectedHeader({ alg: 'RS256', kid: 'test-key' })
      .sign(key);
    return Response.json({
      token_type: 'Bearer',
      access_token: 'backend-only-token',
      expires_in: 900,
      id_token: idToken,
    });
  });
  const call = (path, init = {}, customEnv = env) =>
    app(new Request(origin + path, init), customEnv, store);
  async function start() {
    const response = await call('/auth/login');
    assert.equal(response.status, 303);
    const url = new URL(response.headers.get('Location'));
    assert.equal(url.origin, issuer);
    state.nonce = url.searchParams.get('nonce');
    state.challenge = url.searchParams.get('code_challenge');
    return {
      cookie: cookies(response),
      callback: '/auth/callback?code=one-time&state=' + url.searchParams.get('state'),
    };
  }
  return { state, records, call, start };
}

test('登入、後端換碼、簽章驗證、身分顯示與立即登出', async () => {
  const f = fixture();
  assert.equal((await f.call('/api/me')).status, 401);
  const login = await f.start();
  const callback = await f.call(login.callback, { headers: { Cookie: login.cookie } });
  assert.equal(callback.headers.get('Location'), '/');
  assert.ok(
    callback.headers
      .getSetCookie()
      .some(
        (value) =>
          value.includes('Secure') && value.includes('HttpOnly') && value.includes('SameSite=Lax'),
      ),
  );
  assert.ok(!JSON.stringify(callback.headers.getSetCookie()).includes('backend-only-token'));
  const cookie = cookies(callback);
  const me = await (await f.call('/api/me', { headers: { Cookie: cookie } })).json();
  assert.equal(me.user.sub, 'usr_worker');
  assert.equal(me.user.email, 'worker@example.test');
  assert.equal(me.user.name, '<script>bad()</script>');
  assert.ok(!JSON.stringify(me).includes('access_token'));
  assert.equal(callback.headers.get('Referrer-Policy'), 'no-referrer');
  const home = await f.call('/', { headers: { Cookie: cookie } });
  assert.equal(home.headers.get('Referrer-Policy'), 'same-origin');
  const page = await home.text();
  assert.ok(page.includes('&lt;script&gt;'));
  assert.ok(!page.includes('<script>bad()'));
  const csrf = page.match(/name="csrf" value="([^"]+)"/)[1];
  for (const [requestOrigin, value] of [
    [origin, 'wrong'],
    ['https://evil.test', csrf],
    ['null', csrf],
  ])
    assert.equal(
      (
        await f.call('/auth/logout', {
          method: 'POST',
          headers: {
            Cookie: cookie,
            Origin: requestOrigin,
            'Content-Type': 'application/x-www-form-urlencoded',
          },
          body: new URLSearchParams({ csrf: value }),
        })
      ).status,
      403,
    );
  const logout = await f.call('/auth/logout', {
    method: 'POST',
    headers: {
      Cookie: cookie,
      Origin: origin,
      'Content-Type': 'application/x-www-form-urlencoded',
    },
    body: new URLSearchParams({ csrf }),
  });
  assert.equal(logout.status, 303);
  assert.equal((await f.call('/api/me', { headers: { Cookie: cookie } })).status, 401);
  assert.equal(f.state.exchange, 1);
});

test('state、瀏覽器綁定、過期及回呼重放拒絕', async () => {
  for (const kind of ['state', 'cookie', 'expiry']) {
    const f = fixture(),
      login = await f.start();
    if (kind === 'expiry') for (const value of f.records.values()) value.expires = 1;
    const result = await f.call(
      kind === 'state' ? login.callback.replace(/state=.*/, 'state=wrong') : login.callback,
      { headers: { Cookie: kind === 'cookie' ? '' : login.cookie } },
    );
    assert.equal(result.headers.get('Location'), '/?error=login_failed&reason=' +
      ({ state: 'authorization_invalid', cookie: 'transaction_missing', expiry: 'transaction_expired' }[kind]));
    assert.equal(f.state.exchange, 0);
  }
  const f = fixture(),
    login = await f.start();
  await f.call(login.callback, { headers: { Cookie: login.cookie } });
  assert.equal(
    (await f.call(login.callback, { headers: { Cookie: login.cookie } })).headers.get('Location'),
    '/?error=login_failed&reason=transaction_expired',
  );
  assert.equal(f.state.exchange, 1);
});

test('錯誤 issuer／audience／nonce／效期／簽章與 PKCE 拒絕', async () => {
  for (const invalid of [
    { iss: 'https://evil.test' },
    { aud: 'planner' },
    { nonce: 'wrong' },
    { exp: 1 },
    { sub: '' },
    { iat: Math.floor(Date.now() / 1000) + 1000 },
    'signature',
    'pkce',
  ]) {
    const f = fixture(),
      login = await f.start();
    if (invalid === 'signature') f.state.badKey = true;
    else if (invalid === 'pkce') f.state.challenge = 'wrong';
    else f.state.claims = invalid;
    const result = await f.call(login.callback, { headers: { Cookie: login.cookie } });
    assert.equal(result.headers.get('Location'), '/?error=login_failed&reason=' +
      (invalid === 'pkce' ? 'token_grant' : invalid === 'signature' ? 'signature' : 'token_validation'), JSON.stringify(invalid));
    assert.equal([...f.records.keys()].filter((key) => key.startsWith('session:')).length, 0);
  }
});

test('session 到期、設定錯誤、來源及 provider 中斷皆拒絕', async () => {
  const f = fixture(),
    login = await f.start();
  const callback = await f.call(login.callback, { headers: { Cookie: login.cookie } });
  for (const value of f.records.values()) value.expires = 1;
  assert.equal((await f.call('/api/me', { headers: { Cookie: cookies(callback) } })).status, 401);
  assert.equal((await f.call('/', {}, { ...env, APP_ORIGIN: '' })).status, 503);
  assert.equal((await f.call('/', {}, { ...env, APP_ORIGIN: 'https://other.test' })).status, 400);
  f.state.down = true;
  // 清除快取前的換碼仍必須因上游中斷而拒絕。
  const second = await f.start();
  assert.equal(
    (await f.call(second.callback, { headers: { Cookie: second.cookie } })).headers.get('Location'),
    '/?error=login_failed&reason=token_503',
  );
});

test('缺少 secret 時拒絕服務，不呼叫上游或儲存', async () => {
  const app = createApp(() => { throw new Error('unexpected upstream'); });
  for (const secret of [undefined, '', '   ']) {
    const result = await app(new Request(origin + '/auth/login'), { ...env, SSO_CLIENT_SECRET: secret }, () => { throw new Error('unexpected storage'); });
    assert.equal(result.status, 503);
    assert.deepEqual(await result.json(), { error: 'sso_configuration_error' });
  }
});

test('錯誤 secret 被 token endpoint 拒絕，不建立 session 或洩漏憑證', async () => {
  const f = fixture();
  const login = await f.start();
  const result = await f.call(login.callback,
    { headers: { Cookie: login.cookie } }, { ...env, SSO_CLIENT_SECRET: 'wrong-secret' });
  assert.equal(result.headers.get('location'), '/?error=login_failed&reason=token_client');
  assert.ok(!cookies(result).includes('__Host-array_sso_session='));
  assert.ok(!(await result.text()).includes('wrong-secret'));
  assert.equal(f.state.exchange, 1);
  assert.ok(![...f.records.keys()].some((key) => key.startsWith('session:')));
});

test('UserInfo 必須符合 ID token sub，上游失敗不建立 session', async () => {
  for (const [profile, status] of [
    [{ sub: 'another-user', email: 'other@example.test' }, 200],
    [{ email: 'missing-sub@example.test' }, 200],
    [{ error: 'invalid_token' }, 401],
    [{ error: 'unavailable' }, 503],
  ]) {
    const f = fixture(), login = await f.start();
    f.state.profile = profile; f.state.profileStatus = status;
    const result = await f.call(login.callback, { headers: { Cookie: login.cookie } });
    assert.equal(result.headers.get('Location'), '/?error=login_failed&reason=' +
      (status === 200 ? 'userinfo_validation' : 'userinfo_' + status));
    assert.ok(![...f.records.keys()].some(key => key.startsWith('session:')));
  }
});

test('UserInfo 沒有 email/profile 時維持未提供，不捏造資料', async () => {
  const f = fixture(), login = await f.start();
  f.state.profile = { sub: 'usr_worker' };
  const result = await f.call(login.callback, { headers: { Cookie: login.cookie } });
  const me = await (await f.call('/api/me', { headers: { Cookie: cookies(result) } })).json();
  assert.equal(me.user.email, ''); assert.equal(me.user.name, '');
});

test('拒絕跨來源 UserInfo endpoint，避免 access token 外洩', async () => {
  const f = fixture();
  f.state.userinfoEndpoint = 'https://evil.test/me';
  assert.equal((await f.call('/auth/login')).status, 503);
  assert.equal(f.state.exchange, 0);
});

test('授權 scope 被拒絕時顯示固定處理建議，不反射上游描述', async () => {
  const f = fixture(), login = await f.start();
  const callback = new URL(origin + login.callback);
  callback.searchParams.delete('code');
  callback.searchParams.set('error', 'invalid_scope');
  callback.searchParams.set('error_description', '<script>SECRET-DESCRIPTION</script>');
  const result = await f.call(callback.pathname + callback.search, { headers: { Cookie: login.cookie } });
  assert.equal(result.headers.get('Location'), '/?error=login_failed&reason=authorization_scope');
  const page = await (await f.call(result.headers.get('Location'))).text();
  assert.ok(page.includes('SSO_AUTHORIZATION_SCOPE'));
  assert.ok(page.includes('SSO_SCOPES'));
  assert.ok(!page.includes('已開放 email'));
  assert.ok(!page.includes('SECRET-DESCRIPTION'));
  assert.equal(f.state.exchange, 0);
});

test('換碼被 WAF、服務故障或限流拒絕時保留安全狀態碼', async () => {
  for (const status of [401, 403, 429, 503, 'basic']) {
    const f = fixture(), login = await f.start();
    f.state.tokenFailure = () => new Response('<html>SECRET-BODY</html>', {
      status: status === 'basic' ? 401 : status,
      headers: status === 'basic' ? { 'WWW-Authenticate': 'Basic error="invalid_client", error_description="SECRET-BODY"' } : {},
    });
    const result = await f.call(login.callback, { headers: { Cookie: login.cookie } });
    const expected = status === 'basic' ? 'token_client' : status === 429 ? 'busy' : 'token_' + status;
    assert.equal(result.headers.get('Location'), '/?error=login_failed&reason=' + expected);
    const page = await (await f.call(result.headers.get('Location'))).text();
    assert.ok(page.includes('SSO_' + expected.toUpperCase()));
    assert.ok(!page.includes('SECRET-BODY'));
    assert.ok(![...f.records.keys()].some(key => key.startsWith('session:')));
  }
});

test('未知或偽造的錯誤碼不回顯任意文字', async () => {
  const f = fixture();
  for (const reason of ['__proto__', '<script>injected</script>', 'anything-private']) {
    const page = await (await f.call('/?error=login_failed&reason=' + encodeURIComponent(reason))).text();
    assert.ok(page.includes('SSO_LOGIN_FAILED'));
    assert.ok(!page.includes(reason));
  }
});

test('上游連線例外只顯示固定階段，不洩漏錯誤內容', async () => {
  for (const stage of ['token', 'userinfo']) {
    const f = fixture(), login = await f.start();
    f.state[stage === 'token' ? 'tokenFailure' : 'profileFailure'] = () => {
      throw new Error('PRIVATE_NETWORK_DETAILS');
    };
    const result = await f.call(login.callback, { headers: { Cookie: login.cookie } });
    assert.equal(result.headers.get('Location'), '/?error=login_failed&reason=' + stage + '_request');
    const page = await (await f.call(result.headers.get('Location'))).text();
    assert.ok(!page.includes('PRIVATE_NETWORK_DETAILS'));
    assert.ok(![...f.records.keys()].some(key => key.startsWith('session:')));
  }
});

test('預設只要求 openid，未授權 email/profile 仍可登入', async () => {
  for (const configured of [undefined, '', 'openid']) {
    const f = fixture();
    const minimalEnv = { ...env, SSO_SCOPES: configured };
    const start = await f.call('/auth/login', {}, minimalEnv);
    const authorization = new URL(start.headers.get('Location'));
    assert.equal(authorization.searchParams.get('scope'), 'openid');
    f.state.nonce = authorization.searchParams.get('nonce');
    f.state.challenge = authorization.searchParams.get('code_challenge');
    f.state.profile = { sub: 'usr_worker' };
    const result = await f.call('/auth/callback?code=one-time&state=' + authorization.searchParams.get('state'),
      { headers: { Cookie: cookies(start) } }, minimalEnv);
    assert.equal(result.headers.get('Location'), '/');
    const me = await (await f.call('/api/me', { headers: { Cookie: cookies(result) } }, minimalEnv)).json();
    assert.deepEqual(me.user, { sub: 'usr_worker', email: '', name: '' });
  }
});

test('額外 scope 由設定決定，補入 openid 並去除重複', async () => {
  const f = fixture();
  for (const [configured, expected] of [
    ['email', 'openid email'], ['profile', 'openid profile'],
    [' email  profile openid email ', 'openid email profile'],
    ['employee organization', 'openid employee organization'],
  ]) {
    const result = await f.call('/auth/login', {}, { ...env, SSO_SCOPES: configured });
    assert.equal(new URL(result.headers.get('Location')).searchParams.get('scope'), expected);
  }
  assert.equal((await f.call('/auth/login', {}, { ...env, SSO_SCOPES: 'bad"scope' })).status, 503);
});
