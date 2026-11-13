# Array OAuth 2.0 後端串接

本文件對應 oauth2 分支。main 的 OIDC 實作保留；比較與 auth-service 契約見 [OAuth2 文件](oauth2.md)。

本機 SSO：`poetry install`、`poetry run sso`，或 IDE Run main.py。
完整監控：先啟動 Java MES，再執行 `poetry run monitor`；[本機設定](local-development.md) 與 Docker 方式沿用。

| 設定 | 用途 |
| --- | --- |
| APP_ORIGIN | 外部 origin，與 callback 註冊對應 |
| OAUTH2_AUTHORIZATION_URL | 必填：授權端點完整 URL |
| OAUTH2_TOKEN_URL | 必填：換碼端點完整 URL |
| OAUTH2_USERINFO_URL | 必填：資料 API 完整 URL |
| OAUTH2_REDIRECT_URI | 必填：與 APP_ORIGIN 及註冊值一致的 callback |
| OAUTH2_CLIENT_ID／OAUTH2_CLIENT_SECRET | confidential client 的註冊資料 |
| OAUTH2_SCOPES | 必填：依 client 授權範圍填 email profile 或其中一項，不含 openid |
| MES_SERVICE_TOKEN | 完整主程式的內部共用 token，至少32字元 |

`/auth/login` 先導回 APP_ORIGIN 再產生 state／PKCE，`/auth/callback` 後端換碼，向 UserInfo API 取得資料後建立本站 session。
`/api/me`、`/api/auth/session`、`/api/state`、命令與 POST 登出 API 維持不變。
Cookie 只有 SID；session 不保留 token，token 只存在後端 token vault，供 offline_access 時換新。
人工操作仍使用 session sub 作 actor，Origin／CSRF 及到期檢查保持原有行為。
沒有新增角色權限、API resource 或跨站單點登出，也沒有更改模擬產線邏輯。

原生啟動需要 Python3.11+、Java25與已下載 JDBC：

```sh
poetry install
poetry run python scripts/fetch_deps.py
# 第一個 terminal：注入與 .env 相同的 MES_SERVICE_TOKEN
java --enable-native-access=ALL-UNNAMED -cp 'build/deps/*' services/mes/MesServer.java
# 第二個 terminal：從 .env 讀取設定
poetry run monitor
```

session 預設 `data/sessions`，Docker 仍使用 persistent volume；Worker 使用獨立 D1 cache。
完整 Java Demo 的純 Cloudflare Containers 方案仍待定案，不在這次 OAuth2 串接中替換 Java。
