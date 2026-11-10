/** 純後端 OIDC 測試入口；瀏覽器只收到不透明 session，token 不下發。 */
import * as oauth from 'oauth4webapi';
import { protectEntry } from './rate-limit.js';
import { favicon } from './favicon.js';
import { loginFailure, failureMessage } from './login-failure.js';

const LOGIN_COOKIE = '__Host-array_sso_login';
const SESSION_COOKIE = '__Host-array_sso_session';
const encoder = new TextEncoder();
const escape = (text) =>
  String(text ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const random = () => oauth.generateRandomState();
const cookie = (name, value, ttl) =>
  `${name}=${value}; Max-Age=${ttl}; Path=/; Secure; HttpOnly; SameSite=Lax`;

function readCookie(request, name) {
  const values = (request.headers.get('Cookie') || '')
    .split(';')
    .map((value) => value.trim())
    .filter((value) => value.startsWith(name + '='));
  if (values.length !== 1) return '';
  const value = values[0].slice(name.length + 1);
  return /^[A-Za-z0-9_-]{32,128}$/.test(value) ? value : '';
}

async function hash(value) {
  return Array.from(
    new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(value))),
    (byte) => byte.toString(16).padStart(2, '0'),
  ).join('');
}

function response(body, status = 200, type = 'text/html; charset=utf-8', extra = {}) {
  const headers = new Headers({
    'Content-Type': type,
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Content-Security-Policy':
      "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    ...extra,
  });
  return new Response(body, { status, headers });
}
const json = (value, status = 200) =>
  response(JSON.stringify(value), status, 'application/json; charset=utf-8');
function redirect(location, cookies = []) {
  const result = response(null, 303, 'text/plain', { Location: location });
  for (const value of cookies) result.headers.append('Set-Cookie', value);
  return result;
}

function page(user, csrf, error = null) {
  const failure = error ? failureMessage(error) : null;
  return `<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ARRAY · SSO 測試</title><link rel="icon" type="image/svg+xml" href="/favicon.svg?v=2">
<style>*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(ellipse at top,#183b3e,#0a1016 70%);color:#dfedf0;font:15px/1.8 system-ui,sans-serif;padding:24px}main{width:100%;max-width:560px;border:1px solid #30474e;border-radius:14px;background:#111d26;padding:38px}small{color:#71daca;letter-spacing:2px}h1{font-size:28px;line-height:1.4}p{color:#9ab2bf}a,button{display:block;text-align:center;width:100%;border:0;border-radius:5px;background:#71daca;color:#12322e;padding:13px;font:inherit;text-decoration:none;cursor:pointer}dl{background:#0a151e;padding:18px;border-radius:6px}dt{font-size:12px;color:#92a8b4}dd{margin:0 0 12px;overflow-wrap:anywhere}footer{margin-top:24px;font-size:12px;color:#7e98a6}.error{padding:12px;background:#47301e;color:#f5c780}input{display:none}</style></head><body><main>
<small>ARRAY / SSO TEST</small><h1>${user ? '後端 SSO 登入成功' : '測試集中式 SSO 登入'}</h1>
${user ? '' : '<p>Cloudflare SSO 測試入口</p>'}
${failure ? `<p class="error" role="alert">${failure.message}<br><small>${failure.code}</small></p>` : ''}
${user ? `<dl><dt>固定使用者 ID</dt><dd>${escape(user.sub)}</dd><dt>Email</dt><dd>${escape(user.email || '未提供')}</dd><dt>姓名</dt><dd>${escape(user.name || '未提供')}</dd></dl><form method="post" action="/auth/logout"><input type="hidden" name="csrf" value="${escape(csrf)}"><button type="submit">登出本站</button></form>` : '<a href="/auth/login">Auth-Service 登入 →</a>'}
${user ? '' : '<footer>登出本站會撤銷本站 session，保留集中式 SSO 與 Google 登入。</footer>'}</main></body></html>`;
}

export function createApp(fetcher = fetch) {
  let metadata,
    cachedUntil = 0;
  const options = {
    [oauth.customFetch]: (input, init) =>
      fetcher(input, { ...init, signal: AbortSignal.timeout(10000), redirect: 'manual' }),
  };

  async function provider(issuer) {
    if (metadata?.issuer === issuer && cachedUntil > Date.now()) return metadata;
    const result = await oauth.processDiscoveryResponse(
      new URL(issuer),
      await oauth.discoveryRequest(new URL(issuer), options),
    );
    for (const key of ['authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint']) {
      const endpoint = new URL(result[key]);
      if (endpoint.origin !== issuer || endpoint.username || endpoint.password || endpoint.hash)
        throw new Error('invalid_provider');
    }
    if (!result.code_challenge_methods_supported?.includes('S256'))
      throw new Error('pkce_required');
    metadata = result;
    cachedUntil = Date.now() + 300000;
    return result;
  }

  return async (request, env, store) => {
    const url = new URL(request.url);
    let scope;
    const origin = env.APP_ORIGIN,
      issuer = env.SSO_ISSUER;
    // 僅提供既定正式來源；測試名稱或 workers.dev 不得冒用正式 callback。
    try {
      if (env.SSO_SCOPES !== undefined && typeof env.SSO_SCOPES !== 'string')
        throw new Error('invalid_scopes');
      const scopes = ['openid', ...(env.SSO_SCOPES || '').split(/\s+/).filter(Boolean)];
      if (scopes.some(value => !/^[\x21\x23-\x5B\x5D-\x7E]+$/.test(value)))
        throw new Error('invalid_scopes');
      scope = [...new Set(scopes)].join(' ');
      for (const value of [origin, issuer])
        if (new URL(value).origin !== value || !value.startsWith('https://'))
          throw new Error('invalid_origin');
      if (url.origin !== origin || !env.SSO_CLIENT_ID)
        return json({ error: 'invalid_origin' }, 400);
    } catch {
      return json({ error: 'sso_configuration_error' }, 503);
    }
    if (typeof env.SSO_CLIENT_SECRET !== 'string' || !env.SSO_CLIENT_SECRET.trim())
      return json({ error: 'sso_configuration_error' }, 503);
    const limited = await protectEntry(request, env);
    if (limited) return limited;
    if (url.pathname === '/favicon.svg' && ['GET', 'HEAD'].includes(request.method))
      return response(request.method === 'HEAD' ? null : favicon, 200, 'image/svg+xml', {
        'Cache-Control': 'public, max-age=86400',
      });
    const client = { client_id: env.SSO_CLIENT_ID, id_token_signed_response_alg: 'RS256' };
    const callback = origin + '/auth/callback';
    const sessionId = readCookie(request, SESSION_COOKIE);
    const sessionKey = 'session:' + (await hash(sessionId));
    try {
      const session = sessionId ? await store(sessionKey).read() : null;
      if (url.pathname === '/health' && request.method === 'GET')
        return json({ service: 'array-sso-test', status: 'up' });
      if (url.pathname === '/' && request.method === 'GET')
        // no-referrer 會讓瀏覽器表單 POST 的 Origin 變成 null，破壞同源登出。
        return response(page(session?.user, session?.csrf, url.searchParams.has('error') ? url.searchParams.get('reason') || 'login_failed' : null),
          200, 'text/html; charset=utf-8', { 'Referrer-Policy': 'same-origin' });
      if (url.pathname === '/api/me' && request.method === 'GET')
        return session
          ? json({ user: session.user, expiresAt: session.expires })
          : json({ error: 'login_required' }, 401);
      if (url.pathname === '/auth/login' && request.method === 'GET') {
        const as = await provider(issuer);
        const verifier = oauth.generateRandomCodeVerifier(),
          state = random(),
          nonce = oauth.generateRandomNonce(),
          transactionId = random();
        const old = readCookie(request, LOGIN_COOKIE);
        if (old) await store('login:' + (await hash(old))).remove();
        await store('login:' + (await hash(transactionId))).put({
          state,
          nonce,
          verifier,
          expires: Date.now() / 1000 + 300,
        });
        const authorization = new URL(as.authorization_endpoint);
        authorization.search = new URLSearchParams({
          client_id: client.client_id,
          redirect_uri: callback,
          response_type: 'code',
          scope,
          state,
          nonce,
          code_challenge: await oauth.calculatePKCECodeChallenge(verifier),
          code_challenge_method: 'S256',
        }).toString();
        return redirect(authorization.href, [cookie(LOGIN_COOKIE, transactionId, 300)]);
      }
      if (url.pathname === '/auth/callback' && request.method === 'GET') {
        let phase = 'transaction_missing', upstreamStatus;
        try {
          const transactionId = readCookie(request, LOGIN_COOKIE);
          if (!transactionId) throw new Error('missing_transaction');
          phase = 'session';
          const transaction = await store('login:' + (await hash(transactionId))).take();
          phase = 'transaction_expired';
          if (!transaction || transaction.expires <= Date.now() / 1000)
            throw new Error('expired_transaction');
          phase = 'provider';
          const as = await provider(issuer);
          phase = 'authorization_invalid';
          const params = oauth.validateAuthResponse(as, client, url, transaction.state);
          phase = 'token_request';
          const tokenResponse = await oauth.authorizationCodeGrantRequest(
            as,
            client,
            oauth.ClientSecretBasic(env.SSO_CLIENT_SECRET),
            params,
            callback,
            transaction.verifier,
            options,
          );
          upstreamStatus = tokenResponse.status;
          phase = 'token_validation';
          const tokens = await oauth.processAuthorizationCodeResponse(as, client, tokenResponse, {
            expectedNonce: transaction.nonce,
            requireIdToken: true,
          });
          phase = 'signature';
          await oauth.validateApplicationLevelSignature(as, tokenResponse, options);
          phase = 'token_validation';
          const claims = oauth.getValidatedIdTokenClaims(tokens);
          if (
            !claims ||
            typeof claims.sub !== 'string' ||
            !claims.sub ||
            !Number.isFinite(claims.exp) ||
            claims.exp <= Date.now() / 1000 ||
            !Number.isFinite(claims.iat) ||
            claims.iat > Date.now() / 1000 + 30
          )
            throw new Error('invalid_claims');
          phase = 'userinfo_request';
          upstreamStatus = undefined;
          const userinfo = await oauth.userInfoRequest(as, client, tokens.access_token, options);
          upstreamStatus = userinfo.status;
          phase = 'userinfo_validation';
          const profile = await oauth.processUserInfoResponse(as, client, claims.sub, userinfo);
          const id = random(),
            csrf = random(),
            expires = Math.min(claims.exp, Math.floor(Date.now() / 1000) + 3600);
          phase = 'session';
          await store('session:' + (await hash(id))).put({
            user: {
              sub: claims.sub,
              email: typeof profile.email === 'string' ? profile.email : '',
              name: typeof profile.name === 'string' ? profile.name : '',
            },
            csrf,
            expires,
          });
          if (sessionId) await store(sessionKey).remove();
          return redirect('/', [
            cookie(SESSION_COOKIE, id, Math.floor(expires - Date.now() / 1000)),
            cookie(LOGIN_COOKIE, '', 0),
          ]);
        } catch (error) {
          const reason = loginFailure(phase, error, upstreamStatus);
          return redirect('/?error=login_failed&reason=' + reason, [cookie(LOGIN_COOKIE, '', 0)]);
        }
      }
      if (url.pathname === '/auth/logout' && request.method === 'POST') {
        if (!session) return json({ error: 'login_required' }, 401);
        if (request.headers.get('Origin') !== origin)
          return json({ error: 'origin_not_allowed' }, 403);
        const body = await request.text();
        if (
          body.length > 2048 ||
          request.headers.get('Content-Type')?.split(';')[0] !== 'application/x-www-form-urlencoded'
        )
          return json({ error: 'invalid_request' }, 400);
        const params = new URLSearchParams(body);
        if (params.getAll('csrf').length !== 1 || params.get('csrf') !== session.csrf)
          return json({ error: 'csrf_failed' }, 403);
        await store(sessionKey).remove();
        return redirect('/', [cookie(SESSION_COOKIE, '', 0)]);
      }
      return json({ error: 'not_found' }, 404);
    } catch {
      return json({ error: 'sso_unavailable' }, 503);
    }
  };
}
