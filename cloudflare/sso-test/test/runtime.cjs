/** 在真實 Workers runtime 驗證 SQLite Durable Object 與後端登入。 */
const path = require('node:path');
const os = require('node:os');
const { execFileSync } = require('node:child_process');
const { createRequire } = require('node:module');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const wranglerPackage = fs.realpathSync('node_modules/wrangler/package.json');
const r = createRequire(wranglerPackage);
const bundle = fs.mkdtempSync(path.join(os.tmpdir(), 'array-sso-worker-'));
const wranglerMetadata = JSON.parse(fs.readFileSync(wranglerPackage, 'utf8'));
execFileSync(
  process.execPath,
  [
    path.resolve(path.dirname(wranglerPackage), wranglerMetadata.bin.wrangler),
    'deploy',
    '--config',
    path.resolve('cloudflare/sso-test/wrangler.jsonc'),
    '--dry-run',
    '--outdir',
    bundle,
  ],
  { stdio: 'pipe', env: { ...process.env, WRANGLER_SEND_METRICS: 'false' } },
);
const { Miniflare, convertV4MiniflareOptions } = r('miniflare');
(async () => {
  const { generateKeyPair, exportJWK, SignJWT } = await import('jose');
  const oauth = await import('oauth4webapi');
  const key = await generateKeyPair('RS256');
  const pub = { ...(await exportJWK(key.publicKey)), kid: 'runtime-key' };
  let nonce, challenge;
  const origin = 'https://array.cirenjhong.com',
    issuer = 'https://auth.example.test';
  const mf = new Miniflare(
    convertV4MiniflareOptions({
      workers: [
        {
          name: 'sso',
          modules: true,
          modulesRoot: bundle,
          scriptPath: path.join(bundle, 'index.js'),
          compatibilityDate: '2026-10-01',
          bindings: { APP_ORIGIN: origin, SSO_ISSUER: issuer, SSO_CLIENT_ID: 'array', SSO_CLIENT_SECRET: 'runtime-secret' },
          durableObjects: { AUTH_STATE: { className: 'AuthState', useSQLite: true } },
          ratelimits: {
            REQUEST_LIMITER: { namespace_id: '441001', simple: { limit: 120, period: 60 } },
            LOGIN_LIMITER: { namespace_id: '441002', simple: { limit: 10, period: 60 } },
            CALLBACK_LIMITER: { namespace_id: '441003', simple: { limit: 30, period: 60 } },
          },
          outboundService: async (req) => {
            const url = new URL(req.url);
            if (url.pathname === '/.well-known/openid-configuration')
              return Response.json({
                issuer,
                authorization_endpoint: issuer + '/authorize',
                token_endpoint: issuer + '/token',
                jwks_uri: issuer + '/jwks',
                userinfo_endpoint: issuer + '/me',
                response_types_supported: ['code'],
                subject_types_supported: ['public'],
                id_token_signing_alg_values_supported: ['RS256'],
                code_challenge_methods_supported: ['S256'],
              });
            if (url.pathname === '/jwks') return Response.json({ keys: [pub] });
            if (url.pathname === '/me') {
              assert.equal(req.headers.get('authorization'), 'Bearer runtime-only');
              return Response.json({ sub: 'usr_runtime', email: 'runtime@example.test', name: 'Runtime User' });
            }
            assert.equal(url.href, issuer + '/token');
            assert.equal(req.headers.get('authorization'), 'Basic ' + btoa('array:runtime%2Dsecret'));
            const body = await req.formData();
            assert.equal(body.has('client_secret'), false);
            assert.equal(
              await oauth.calculatePKCECodeChallenge(body.get('code_verifier')),
              challenge,
            );
            const token = await new SignJWT({ sub: 'usr_runtime', nonce })
              .setProtectedHeader({ alg: 'RS256', kid: 'runtime-key' })
              .setIssuer(issuer)
              .setAudience('array')
              .setIssuedAt()
              .setExpirationTime('15m')
              .sign(key.privateKey);
            return Response.json({
              access_token: 'runtime-only',
              token_type: 'Bearer',
              id_token: token,
            });
          },
        },
      ],
    }),
  );
  const dispatch = (url, init = {}) => mf.dispatchFetch(url, { redirect: 'manual', ...init });
  try {
    assert.equal((await dispatch(origin + '/api/me')).status, 401);
    const start = await dispatch(origin + '/auth/login');
    assert.equal(start.status, 303, await start.text());
    assert.equal(new URL(start.headers.get('Location')).searchParams.get('scope'), 'openid');
    const url = new URL(start.headers.get('Location'));
    nonce = url.searchParams.get('nonce');
    challenge = url.searchParams.get('code_challenge');
    const cookie = start.headers
      .getSetCookie()
      .map((x) => x.split(';')[0])
      .join('; ');
    const callback =
      origin + '/auth/callback?code=runtime-code&state=' + url.searchParams.get('state');
    const done = await dispatch(callback, { headers: { Cookie: cookie } });
    assert.equal(done.headers.get('Location'), '/', await done.text());
    const session = done.headers
      .getSetCookie()
      .map((x) => x.split(';')[0])
      .join('; ');
    const me = await dispatch(origin + '/api/me', { headers: { Cookie: session } });
    assert.equal(me.status, 200);
    const identity = await me.json();
    assert.equal(identity.user.sub, 'usr_runtime');
    assert.equal(identity.user.email, 'runtime@example.test');
    assert.equal(identity.user.name, 'Runtime User');
    const replay = await dispatch(callback, { headers: { Cookie: cookie } });
    assert.equal(replay.headers.get('Location'), '/?error=login_failed&reason=transaction_expired');
    const diagnostic = await dispatch(origin + replay.headers.get('Location'));
    assert.ok((await diagnostic.text()).includes('SSO_TRANSACTION_EXPIRED'));
    const page = await (await dispatch(origin, { headers: { Cookie: session } })).text();
    const csrf = page.match(/name="csrf" value="([^"]+)"/)[1];
    const logout = await dispatch(origin + '/auth/logout', {
      method: 'POST',
      headers: {
        Cookie: session,
        Origin: origin,
        'Content-Type': 'application/x-www-form-urlencoded',
      },
      body: new URLSearchParams({ csrf }).toString(),
    });
    assert.equal(logout.status, 303);
    assert.equal(
      (await dispatch(origin + '/api/me', { headers: { Cookie: session } })).status,
      401,
    );
    let limited = false;
    for (let i = 0; i < 12; i++) {
      const attempt = await dispatch(origin + '/auth/login', {
        headers: { 'CF-Connecting-IP': '203.0.113.70' },
      });
      if (attempt.status === 429) {
        assert.equal(attempt.headers.get('Retry-After'), '60');
        limited = true;
        break;
      }
      assert.equal(attempt.status, 303);
    }
    assert.ok(limited, 'Real rate limit binding must reject repeated login');
    console.log(
      'Workerd + SQLite Durable Objects: PKCE/JWT login, replay rejection, identity, logout and rate limit passed',
    );
  } finally {
    await mf.dispose();
    fs.rmSync(bundle, { recursive: true, force: true });
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
