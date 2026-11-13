> 共用 `.env`：main 讀 OIDC_CLIENT_ID／OIDC_CLIENT_SECRET；oauth2 讀 OAUTH2_CLIENT_ID／OAUTH2_CLIENT_SECRET。
> APP_ORIGIN 與本機開關共用；SSO_ISSUER 只供 OIDC 使用，OAuth2 必須另外明確填寫五個端點／範圍設定；舊 SSO_CLIENT_ID／SECRET 仍相容。填入新組任一欄位後，必須成對填齊，不會混用舊 secret。

> 此文件對應 oauth2 分支；main 保留 OIDC。詳見 [兩版本比較](oauth2.md)。

# IntelliJ Terminal：Poetry 本機啟動

本機使用 repo 根目錄的 Poetry 設定；Cloudflare Python Workers 仍使用其獨立的 uv／pywrangler 設定。
不需要手動建立、啟用 venv，也不用每次重打 PowerShell 環境變數。

## 首次設定（Windows PowerShell）

在 IntelliJ Terminal 切到 `array-line-demo` 根目錄。已有 Poetry 可略過安裝：

```powershell
py -m pip install --user "poetry==2.2.1"
py -m poetry install
```

`py -m poetry` 可避開 Windows PATH 找不到 poetry 的問題。若已能使用 `poetry`，兩種寫法相同。
專案設定將虛擬環境放在 `.venv`，既有相容的 `.venv` 會沿用；不要為了升級刪除資料或 secrets。
IntelliJ 如需選 Python interpreter，選 `.venv\Scripts\python.exe`。

若還沒有 `.env`，複製本機範例（這個指令不覆寫既有檔案）：

```powershell
if (!(Test-Path .env)) { Copy-Item .env.local.example .env }
```

在 IntelliJ 開啟 `.env`，設定以下資料；既有 `.env` 可直接修改，不需重建 client：

```dotenv
APP_ORIGIN=http://127.0.0.1:8083
SSO_ISSUER=https://auth.cirenjhong.com
OIDC_CLIENT_ID=填入OIDC註冊的client_id
OIDC_CLIENT_SECRET=填入OIDC註冊的client_secret
OAUTH2_CLIENT_ID=填入OAuth2註冊的client_id
OAUTH2_CLIENT_SECRET=填入OAuth2註冊的client_secret
SSO_ALLOW_INSECURE_LOCAL=1
OAUTH2_AUTHORIZATION_URL=https://auth.cirenjhong.com/oidc/auth
OAUTH2_TOKEN_URL=https://auth.cirenjhong.com/oidc/token
OAUTH2_USERINFO_URL=https://auth.cirenjhong.com/oidc/userinfo
OAUTH2_REDIRECT_URI=http://127.0.0.1:8083/auth/callback
OAUTH2_SCOPES="email profile offline_access"
```

auth-service 必須允許完全相同的 callback：`http://127.0.0.1:8083/auth/callback`。
需允許 `email profile offline_access`（或 OAUTH2_SCOPES 選用的資料範圍；含 offline_access 時才要求 refresh token）；不需要 MES_SERVICE_TOKEN、Node.js、Java 或 Tunnel 即可啟動 SSO 測試。

## 每次啟動

```powershell
py -m poetry run sso
```

如果已可直接執行 Poetry，也可以：

```powershell
poetry run sso
```

開啟 **http://127.0.0.1:8083**。停止用 `Ctrl+C`。
也可以在 IntelliJ 選 Poetry 的 `.venv` interpreter，直接執行根目錄 `main.py`。
升級後先執行一次 `poetry install`，讓 Poetry 安裝新的短指令。
設定讀取順序為「現有環境變數 → `.env`」；若上次仍有 `$env:SSO_*`／APP_ORIGIN，請新開一個未手動設定它們的 Terminal。
修改 `.env` 後重新啟動服務才會生效。`.env` 不會提交 Git。

如需不同設定檔，可用 `--env-file path/to/demo.env`；預設總是讀 repo 根目錄 `.env`，不受啟動工作目錄影響。
Poetry 負責環境與依賴；auth-service 的網路連線與 callback 登記要求不會因此改變。

## 完整主程式

Poetry 同樣管理 Python 監控後端；Java MES 保留原方式啟動，不會由 Poetry 自動啟動。
`.env` 改用 `APP_ORIGIN=http://127.0.0.1:8082`、保留本機 HTTP 開關，OAUTH2_REDIRECT_URI 與註冊 callback 同步改為 8082，
並填入至少 32 字元的 MES_SERVICE_TOKEN。兩個 Terminal 依序執行：

```powershell
# 第一個：同一個內部 token 供 Java MES 使用（互動輸入，不寫進命令歷史）。
$env:MES_SERVICE_TOKEN = Read-Host "MES_SERVICE_TOKEN（與.env相同）"
py -m poetry run python scripts/fetch_deps.py
java --enable-native-access=ALL-UNNAMED -cp "build/deps/*" services/mes/MesServer.java
```

```powershell
# 第二個：監控啟動時自動讀取 .env
py -m poetry run monitor
```

完整模式仍需要 Java 25。若使用正式 HTTPS 網域與 Tunnel，沿用 [Tunnel 部署文件](cloudflare-tunnel.md) 的 APP_ORIGIN 與 callback。

## 依賴維護

`pyproject.toml`／`poetry.lock` 是本機 Python 的依賴來源。Docker 的 requirements 檔由 lock 匯出，
映像裡不必安裝 Poetry。更新依賴時執行：

```sh
poetry lock
poetry export --format requirements.txt --without-hashes --output services/fdc/requirements.txt
```

匯出插件由 Poetry 專案設定自動安裝。CI 檢查 lock、requirements 同步，並透過 Poetry 啟動真實 CLI 測試 `.env` 登入。
Cloudflare Python Workers 的 pyproject 不改成本機 Poetry 環境，以免混入不適合 Workers 的平台依賴。
