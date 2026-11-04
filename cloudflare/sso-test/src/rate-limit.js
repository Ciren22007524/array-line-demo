/** 使用 Cloudflare 邊緣提供的 IP 限流，在任何 DO 或上游存取之前執行。 */
export async function protectEntry(request, env) {
  const blocked = (status, error) =>
    new Response(JSON.stringify({ error }), {
      status,
      headers: {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
        'Retry-After': '60',
        'X-Content-Type-Options': 'nosniff',
      },
    });
  try {
    for (const name of ['REQUEST_LIMITER', 'LOGIN_LIMITER', 'CALLBACK_LIMITER']) {
      if (typeof env[name]?.limit !== 'function') throw new Error('missing_rate_limit_binding');
    }
    // 不使用 X-Forwarded-For、cookie、query 或 state，避免用戶自行改換計數鍵。
    const ip = request.headers.get('CF-Connecting-IP') || 'unknown';
    const key = 'array-sso:ip:' + ip;
    if (!(await env.REQUEST_LIMITER.limit({ key })).success) return blocked(429, 'rate_limited');
    const path = new URL(request.url).pathname;
    const specific =
      request.method === 'GET' &&
      (path === '/auth/login'
        ? env.LOGIN_LIMITER
        : path === '/auth/callback'
          ? env.CALLBACK_LIMITER
          : null);
    if (specific && !(await specific.limit({ key })).success) return blocked(429, 'rate_limited');
    return null;
  } catch {
    // 綁定缺少或服務失敗時不略過保護，也不建立新的登入／session 物件。
    return blocked(503, 'rate_limit_unavailable');
  }
}
