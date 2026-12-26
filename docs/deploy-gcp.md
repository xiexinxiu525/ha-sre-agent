# 部署到 Google Cloud：打開網址就能使用

完成後，任何人打開 `https://你的網址`，輸入帳號密碼，就能在瀏覽器中向 Agent 提問、製造故障、查看系統狀態。核准修改則需要另外的「核准者權杖」。

```
瀏覽器 ──HTTPS──> Caddy（80/443） ──> Agent API + 網頁（FastAPI） ──> Home Assistant
                  自動申請憑證          登入、使用量限制、核准權限        只在主機內部開放
```

| 元件 | 角色 |
| --- | --- |
| Caddy | 對外唯一的入口，自動申請並更新 HTTPS 憑證 |
| Agent API | 提供網頁介面；`DEMO_PASSWORD` 保護整個網站；核准需要 `APPROVER_TOKEN`；限制每日提問次數 |
| Home Assistant | 只綁定在主機的 127.0.0.1，網路上連不到 |

---

## 0. 費用與準備

- **GCP**：新帳號有 90 天、300 美元的免費額度，註冊時需要信用卡驗證身分。建議使用 `e2-medium`（2 vCPU、4 GB 記憶體），實際價格以 GCP 的計價器為準
- **LLM**：OpenAI 等服務的費用**另外計算**，不在 GCP 額度內
- **控制費用**：完成部署後，務必做第 12 步的費用設定

---

## 1. 建立 GCP 專案

1. 到 [Google Cloud Console](https://console.cloud.google.com/) 登入並啟用免費試用
2. 上方的專案選單 →「新增專案」，名稱例如 `ha-sre-agent`
3. 左側選單「Compute Engine」→ 第一次進入會要求啟用 API，按「啟用」

## 2. 建立虛擬主機

「Compute Engine」→「VM 執行個體」→「建立執行個體」：

| 欄位 | 設定 |
| --- | --- |
| 名稱 | `sre-agent` |
| 區域 | `asia-east1`（台灣） |
| 機器類型 | `e2-medium` |
| 開機磁碟 | 作業系統選 **Ubuntu**，版本選 **Ubuntu 24.04 LTS**，大小 **20 GB** |
| 防火牆 | 勾選 **允許 HTTP 流量**、**允許 HTTPS 流量** |

按「建立」，等狀態變成綠色勾勾。

## 3. 固定外部 IP

主機重新開機後，外部 IP 預設會改變，網址也會跟著失效，所以要固定下來：

1. 左側選單「VPC 網路」→「IP 位址」
2. 找到 `sre-agent` 使用的外部 IP，按右邊的「⋮」→「升級為靜態 IP 位址」
3. 記下這個 IP，例如 `34.80.12.34`

固定 IP 可能會產生少量費用，以 GCP 計價為準。

**你的網址**：把 IP 中的「`.`」換成「`-`」，後面加上 `.sslip.io`：

```
34.80.12.34  →  34-80-12-34.sslip.io
```

[sslip.io](https://sslip.io) 是免費的網域服務，會自動把這個名稱指向你的 IP，所以不需要購買網域，也能申請 HTTPS 憑證。

## 4. 連線到主機

在「VM 執行個體」列表中，按 `sre-agent` 右邊的「**SSH**」，會開啟一個瀏覽器中的終端機視窗。之後的指令都在這個視窗中執行。

## 5. 安裝 Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

執行完後**關閉 SSH 視窗，重新按一次「SSH」**，讓權限生效。確認：

```bash
docker run --rm hello-world
```

看到 `Hello from Docker!` 就完成了。

## 6. 下載程式碼

```bash
git clone https://github.com/xiexinxiu525/ha-sre-agent.git
cd ha-sre-agent
```

如果出現要求輸入帳號密碼，代表 GitHub 儲存庫是私人的。到 GitHub 儲存庫的「Settings」→ 最下方「Change visibility」改成 **Public**。面試官要看你的程式碼，本來就需要公開。

## 7. 設定 Home Assistant

有兩種方式，**建議用方式 A**。

### 方式 A：上傳你電腦上已經設定好的 Home Assistant（推薦）

這樣帳號和權杖都會一起帶過去，`.env` 中的 `HA_TOKEN` 可以直接沿用。

**在你的 Windows 電腦上**，於專案資料夾執行：

```
docker compose stop homeassistant
tar -a -c -f ha-config.zip -C homeassistant\config .
```

會產生 `ha-config.zip`。

**回到 GCP 的 SSH 視窗**，按右上角的「**上傳檔案**」，選擇 `ha-config.zip`。上傳完成後：

```bash
sudo apt-get update && sudo apt-get install -y unzip
unzip -o ~/ha-config.zip -d ~/ha-sre-agent/homeassistant/config
```

最後在你的電腦上把 Home Assistant 重新啟動：`docker compose start homeassistant`。

### 方式 B：在主機上全新設定

Home Assistant 只開放給主機內部，所以要用 SSH 通道從你的電腦連進去。需要先在 Windows 安裝 [Google Cloud CLI](https://cloud.google.com/sdk/docs/install)。

1. 在主機上先啟動 Home Assistant：

   ```bash
   docker compose -f docker-compose.cloud.yml up -d homeassistant
   ```

2. 在你的電腦上開啟 SSH 通道（區域依你建立主機時的設定）：

   ```
   gcloud compute ssh sre-agent --zone asia-east1-b -- -L 8123:localhost:8123
   ```

3. 視窗保持開著，用瀏覽器打開 `http://localhost:8123`，建立帳號，再到「個人資料 → 安全性 → 長期存取權杖」建立權杖

## 8. 建立設定檔

```bash
cp .env.example .env
nano .env
```

至少填入這幾項：

| 設定 | 內容 |
| --- | --- |
| `HA_TOKEN` | Home Assistant 的長期存取權杖 |
| `LLM_API_KEY`、`LLM_MODEL` | 和你電腦上的設定相同 |
| `SITE_ADDRESS` | 第 3 步的網址，例如 `34-80-12-34.sslip.io` |
| `DEMO_USER`、`DEMO_PASSWORD` | 打開網址時要輸入的帳號密碼 |
| `APPROVER_TOKEN` | 核准修改時需要的權杖 |
| `MAX_CHATS_PER_DAY` | 每日提問上限，預設 50 |

`HA_URL` 不用改，部署時會自動使用內部網址。

`DEMO_PASSWORD` 和 `APPROVER_TOKEN` 都**至少要 12 個字元**、**兩個要不一樣**，而且不能沿用範本中的 `change-me…`。不符合時，Agent API 會拒絕啟動，避免網站在沒有保護的情況下對外開放。

可以用這個指令產生：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

`nano` 的操作：`Ctrl + O` 再按 Enter 存檔，`Ctrl + X` 離開。

## 9. 啟動

```bash
docker compose -f docker-compose.cloud.yml up -d --build
docker compose -f docker-compose.cloud.yml ps
```

三個服務 `homeassistant`、`agent-api`、`caddy` 都應該是 `Up`。第一次會下載映像檔並建置，需要幾分鐘。

確認 HTTPS 憑證申請成功：

```bash
docker compose -f docker-compose.cloud.yml logs caddy | grep -i "certificate obtained"
```

## 10. 打開網址

用瀏覽器打開 `https://34-80-12-34.sslip.io`（換成你的網址），輸入 `DEMO_USER` 和 `DEMO_PASSWORD`。

剛啟動時 Home Assistant 還在準備，系統會在背景自動建立模擬裝置與示範自動化，大約 1～2 分鐘。如果「系統狀態」中有裝置顯示「不存在」，按「重設成正常狀態」即可。

**試一次完整流程**：

1. 「製造故障」→「觸發條件寫錯（溫度 → white）」，系統狀態的觸發條件會變成 `→ white`
2. 點範例問題「這條自動化開著卻從來沒觸發過，請找出原因並提出修正」，按「送出」
3. 「待核准的提案」出現新提案，**系統狀態沒有改變**
4. 輸入核准者權杖，按「核准並執行」，觸發條件變回 `binary_sensor.front_door → on`

## 11. 給面試官使用

提供**網址、帳號、密碼**即可。

- **不需要給核准者權杖**：面試官可以提問、製造故障、查看提案內容，但無法核准，這正好展示了權限分離的設計
- 想讓對方體驗核准，可以在面試現場由你輸入權杖示範

## 12. 控制費用（重要）

| 項目 | 做法 |
| --- | --- |
| LLM 費用 | 到 LLM 平台（例如 OpenAI）的帳單設定，設定每月使用上限 |
| GCP 費用 | 「帳單」→「預算與快訊」→ 建立預算，例如每月 10 美元，超過時寄信通知 |
| 每日提問次數 | `.env` 的 `MAX_CHATS_PER_DAY`，修改後執行第 9 步的 `up -d` |
| 不用的時候 | 在「VM 執行個體」按「停止」，停止後不收主機費用，磁碟與固定 IP 仍會計費；要用時再按「啟動」，網址不變 |

## 13. 更新程式

在自己的電腦上修改並推上 GitHub 後，到主機執行：

```bash
cd ~/ha-sre-agent
git pull
docker compose -f docker-compose.cloud.yml up -d --build
```

## 疑難排解

| 狀況 | 檢查 |
| --- | --- |
| `agent-api` 一直重新啟動 | `docker compose -f docker-compose.cloud.yml logs agent-api`，如果看到「拒絕啟動」，依照訊息修改 `.env` 中的密碼或權杖 |
| 網址打不開 | 第 2 步的防火牆是否勾選 HTTP、HTTPS；`docker compose -f docker-compose.cloud.yml ps` 三個服務是否都在執行 |
| 瀏覽器顯示憑證錯誤 | `SITE_ADDRESS` 是否和目前的外部 IP 一致；查看 `docker compose -f docker-compose.cloud.yml logs caddy` |
| 一直跳出登入視窗 | 帳號或密碼錯誤，檢查 `.env` 的 `DEMO_USER`、`DEMO_PASSWORD`，修改後重新執行第 9 步 |
| 系統狀態顯示「無法連線」 | `HA_TOKEN` 是否正確：`docker compose -f docker-compose.cloud.yml logs agent-api` |
| 裝置顯示「不存在」 | 按「重設成正常狀態」 |
| Agent 回答出現錯誤 | `LLM_API_KEY`、`LLM_MODEL` 是否正確，或 LLM 額度是否用完 |
| 主機變得很慢 | 記憶體可能不足，在 VM 設定中改用更大的機器類型 |

## 安全說明

- 機密（權杖、API key、密碼）只存在主機上的 `.env`，**不要提交到 GitHub**
- Home Assistant 不對外開放，只有 Agent API 能連到它
- 網頁上的「製造故障」按鈕只作用在模擬裝置與示範自動化上，屬於「出題者」，因此不經過核准
- 任何機密外洩時，立即更換：重新建立 Home Assistant 權杖、撤銷 LLM 的 API key、修改 `.env` 中的密碼與權杖
