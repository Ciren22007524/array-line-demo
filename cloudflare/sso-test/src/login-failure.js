/** 僅公開固定錯誤碼與處理建議，不回傳上游描述、憑證或網址。 */
import * as oauth from 'oauth4webapi';

const failures = {
  login_failed: '登入未完成，請重新登入。',
  transaction_missing: '找不到登入資訊，請從本站重新登入並允許網站 Cookie。',
  transaction_expired: '登入已逾時，請從本站重新登入。',
  authorization_invalid: '登入驗證未通過，請關閉其他登入頁後重新登入。',
  authorization_scope: '請求的登入範圍未獲允許，請確認 SSO_SCOPES 與子系統授權一致。',
  authorization_denied: '登入未獲核准，請確認帳號與子系統啟用狀態。',
  provider: '無法取得登入服務設定，請稍後重試。',
  token_client: '登入憑證驗證失敗，請確認 Array 的 client ID 與 secret。',
  token_grant: '登入授權碼未獲接受，請重新登入。',
  token_validation: '登入回應驗證未通過，請聯絡管理者。',
  signature: '登入簽章驗證未通過，請聯絡管理者。',
  userinfo_validation: '使用者資料驗證未通過，請聯絡管理者。',
  session: '登入資訊暫時無法保存，請稍後重試。',
  busy: '登入服務請求過多，請稍候再試。',
};
for (const phase of ['token', 'userinfo']) {
  failures[phase + '_request'] = '登入服務連線失敗，請稍後重試。';
  for (const status of [400, 401, 403, 404, 500, 502, 503, 504])
    failures[phase + '_' + status] = phase === 'token'
      ? '登入服務拒絕換碼或暫時無法使用，請聯絡管理者。'
      : '無法讀取使用者資料，請聯絡管理者。';
}

export function loginFailure(phase, error, status) {
  let upstreamError;
  if (error instanceof oauth.ResponseBodyError || error instanceof oauth.AuthorizationResponseError)
    upstreamError = error.error;
  else if (error instanceof oauth.WWWAuthenticateChallengeError) {
    status ??= error.status;
    upstreamError = error.cause.find(challenge => challenge.parameters.error)?.parameters.error;
  }
  if (status === 429) return 'busy';
  if (upstreamError === 'invalid_scope') return 'authorization_scope';
  if (upstreamError === 'access_denied') return 'authorization_denied';
  if (phase.startsWith('token') && upstreamError === 'invalid_client') return 'token_client';
  if (phase.startsWith('token') && upstreamError === 'invalid_grant') return 'token_grant';
  const endpoint = phase.startsWith('token') ? 'token' : phase.startsWith('userinfo') ? 'userinfo' : null;
  if (endpoint && status !== 200 && Object.hasOwn(failures, endpoint + '_' + status))
    return endpoint + '_' + status;
  return Object.hasOwn(failures, phase) ? phase : 'login_failed';
}

export function failureMessage(reason) {
  const code = Object.hasOwn(failures, reason) ? reason : 'login_failed';
  return { message: failures[code], code: 'SSO_' + code.toUpperCase() };
}
