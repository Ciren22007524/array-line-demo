> 此文件對應 oauth2 分支；main 保留 OIDC。詳見 [兩版本比較](oauth2.md)。

> 若只測 SSO，可直接用 [Python Workers](python-workers.md)，不需要 Tunnel。本文是完整 Java／Python Demo 或既有主機的公開入口方案。

# Cloudflare Demo：本機與主機共用 Python

Cloudflare 提供 `https://array.cirenjhong.com`，Tunnel 把整個網站導到 Flask。
Authlib OAuth2 是唯一登入實作；完整模式另連內部 Java MES。未來移到主機，程式與對外網址不變。

```mermaid
flowchart LR
    Visitor[訪客] --> CF[Cloudflare HTTPS / WAF]
    CF --> Tunnel[cloudflared Tunnel]
    Tunnel --> Flask[Python Flask / Authlib OAuth2]
    Flask --> Auth[auth-service]
    Flask --> MES[Java MES / SQLite]
    Flask --> Data[設備資料 / session volume]
```

本機 Demo 需要電腦、程式與 Tunnel 保持啟動。Tunnel 只轉接入站流量；Python 仍需能連到 auth-service。

## 首次設定

1. Cloudflare Zero Trust → Networks → Connectors／Tunnels，建立 **Cloudflared、遠端管理**的 Tunnel，例如 `array-demo`。
2. 取得 connector token，保存到自己的環境變數或 `.env`，不提交 Git、不貼到聊天。
3. auth-service 註冊「有後端／Confidential」client，需允許 `email profile`（或 OAUTH2_SCOPES 選用的資料範圍）。callback 填：

   ```text
   https://array.cirenjhong.com/auth/callback
   ```

4. 依下面方式啟動 Python 與 connector；本機 `/health` 正常、Tunnel 顯示 Healthy 後，再新增 Published application route／Public hostname。
5. Hostname 填 `array.cirenjhong.com`、Path 留空、Service 按下表設定。不覆寫 HTTP Host Header；保留外部 Host。

| 運行方式 | Dashboard Service |
| --- | --- |
| IntelliJ SSO 測試 + 本機 cloudflared | `http://127.0.0.1:8083` |
| IntelliJ 完整主程式 + 本機 cloudflared | `http://127.0.0.1:8082` |
| Docker SSO + Docker Tunnel | `http://sso-test:8083` |
| Docker 完整主程式 + Docker Tunnel | `http://monitor:8082` |

Docker 的 localhost 是 Tunnel 容器自己，請使用服務名稱。只公開 Flask，不公開 MES 8081。
同一網域一次指向 SSO 測試或完整主程式其中一個，兩者共用同一 Python 登入整合。

### 從舊 Worker 切換

先完成本機服務及 connector 健康檢查，**停用舊 Worker 的 Git 自動部署／Workers Builds**（保留 Worker 本身）。
舊 wrangler 設定仍有 Custom Domain，若繼續自動部署會把網域綁回去。然後到 `array-sso-test` Worker → Settings → Domains & Routes，
移除 **`array.cirenjhong.com` 這個 Custom Domain**，然後新增 Tunnel 的同名 Published route。
若提示 DNS record 已存在，只處理該 hostname 的舊記錄，不改 auth／butler 等服務。
Cloudflare 會建立 Tunnel 的 DNS；同一 hostname 不要再被 Worker route 攔截。

切換會短暫中斷；本次程式調整沒有修改 Cloudflare／DNS。可用另一個測試 hostname 先驗證，
但 APP_ORIGIN 與 auth-service callback 也要對應。舊 Worker 暫留作回退，不再擴充第二套登入。
回退時先移除 Tunnel 的該 hostname route／DNS，再把 Custom Domain 加回原 Worker。

## IntelliJ Terminal：先測 SSO（Windows PowerShell）

專案根目錄的第一個 Terminal：

```powershell
py -m poetry install
# 先在 repo 的 .env 設定 APP_ORIGIN=https://array.cirenjhong.com，及 SSO client ID／secret。
py -m poetry run sso
```

第二個 Terminal 安裝並啟動 connector（安裝後可能需重開 Terminal）：

```powershell
winget install --id Cloudflare.cloudflared --exact
$env:TUNNEL_TOKEN="填入Cloudflare的connector token"
cloudflared tunnel --no-autoupdate run
```

Dashboard Service 填 `http://127.0.0.1:8083`。本機健康檢查用 `http://127.0.0.1:8083/health`；
**登入請開 `https://array.cirenjhong.com`**，不要從 localhost 開始，以免 Cookie 網域不同。
OAUTH2_REDIRECT_URI 必須明確設為 `https://array.cirenjhong.com/auth/callback`；另填完整 OAUTH2_AUTHORIZATION_URL／TOKEN_URL／USERINFO_URL／SCOPES，見 [設定範例](oauth2.md)。
不需要 `SSO_ALLOW_INSECURE_LOCAL`。本機 CLI 現在自動讀 repo 根目錄 `.env`；Poetry 安裝方式見 [本機啟動](local-development.md)。
完整主程式依 [SSO 文件](sso.md) 原生啟動，再把 Tunnel Service 改成 `http://127.0.0.1:8082`。

Python 用 Waitress，Windows／Linux 都支援。HTTP scheme 採 APP_ORIGIN，避免 Tunnel 後回跳 HTTP；
不任意信任用戶傳入的 X-Forwarded headers，也不啟用 Flask debug server 或 URL access log。

## Docker：Demo 與主機共用

複製 `.env.example` 為 `.env`，填入 APP_ORIGIN、OAUTH2_CLIENT_ID／SECRET 與 CLOUDFLARE_TUNNEL_TOKEN。
APP_ORIGIN 用 `https://array.cirenjhong.com`；完整主程式另需至少 32 字元隨機 MES_SERVICE_TOKEN。
connector token 只提供給 cloudflared，Flask 不取得它；MES 不取得 SSO secret。
原 Worker 的變數不會自動帶到本機。

只測 SSO：

```sh
docker compose -f compose.sso.yaml -f compose.tunnel.yaml up --build -d
```

完整主程式（先用 Python 下載、校驗 JDBC）：

```sh
python scripts/fetch_deps.py
docker compose -f compose.yaml -f compose.tunnel.yaml --profile monitor up --build -d
```

Dashboard Service 分別用上表的容器服務名稱，開同一個 HTTPS 網址。
查看日誌、停止（完整模式）：

```sh
docker compose -f compose.yaml -f compose.tunnel.yaml --profile monitor logs -f
docker compose -f compose.yaml -f compose.tunnel.yaml --profile monitor down
```

SSO 模式改用 `compose.sso.yaml` 並拿掉 `--profile monitor`。
`down` 保留 volumes；不要加 `-v`。session 含登入憑證，資料及備份須限制存取。

## 搬到主機

1. 停止舊電腦的 Tunnel 與應用，依 [儲存與備份](storage.md) 備份資料與 session volumes。
2. 新主機取得相同程式、`.env` 和資料，以同一 Compose 命令啟動。
3. 確認健康、登入與操作；舊主機保持停止。

目前是單機 SQLite／檔案 session，**不要同時讓兩台主機用同一 Tunnel 提供服務**，否則會分流到獨立資料庫。
多 connector 不會同步資料；未來多實例需共用資料庫與 session。
網域與 callback 不變，就不需重新註冊 SSO。未自動修改 WAF；目前仍是共用的模擬產線，未細分角色。

參考：[Cloudflare Tunnel 官方設定](https://developers.cloudflare.com/tunnel/get-started/)。
