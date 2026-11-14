# HA SRE Agent

一個「安全優先」的 Home Assistant 維運 Agent。它能查詢系統狀態、診斷自動化為什麼沒有觸發、依自然語言提案建立自動化，但**所有變更都必須由人核准**才會執行。

這個專案延伸自我的大學畢業專題〈整合 ChatGPT 之智慧家居系統〉（6 人團隊），由我獨立重新實作，目標是解決原版本的問題，並練習企業級 SRE Agent 需要的能力：Tool Calling / MCP、安全邊界、API Gateway、量化評估。

## 為什麼重做：原版本的問題

| 原版本的問題 | 這個版本的做法 |
| --- | --- |
| LLM 產生的自動化語法正確、語意錯誤：「當我說白色就開燈」被寫成「溫度感測器狀態變成 white 時開燈」，永遠不會觸發，但 demo 看起來成功 | 寫入前用系統的即時狀態驗證設定（`validator.py`），並用測試集量化正確率 |
| 「未經確認不要執行」只寫在 prompt 裡，模型仍直接執行了 | Agent 沒有任何執行工具，只能提案；執行只能由人核准（`executor.py`） |
| 存取權杖寫在程式碼註解中 | 機密只來自 `.env`，Gateway 的 API key 由腳本產生設定檔 |
| 只有手動測試 | 37 個單元 / 端到端測試 + 16 題自動評估情境 |

## 架構

```mermaid
flowchart LR
    U[操作員] -->|apikey| K
    A[核准者] -->|apikey| K
    subgraph Gateway
      K[Kong<br/>key-auth / acl<br/>rate-limit / prometheus]
    end
    K -->|/agent/*| API[Agent API<br/>FastAPI]
    K -->|/agent/admin/*<br/>僅 approvers| API
    API --> AG[Agent 迴圈]
    AG <-->|tool calling| LLM[(LLM<br/>OpenAI 相容 API)]
    AG <-->|MCP stdio| MCP[MCP Server]
    MCP -->|唯讀查詢| HA[(Home Assistant)]
    MCP -->|propose_*| DB[(提案 SQLite)]
    API -->|核准後| EX[Executor<br/>重新驗證 / 備份 / 執行 / 回滾]
    EX --> HA
    EX --> DB
    MCP & EX --> LOG[(稽核紀錄 JSONL)]
```

關鍵設計：**安全邊界由程式決定，不靠 prompt。** MCP Server 只提供唯讀工具與「提案」工具，沒有任何能直接改動系統的工具；即使模型被 prompt injection 騙了，最多只能建立一筆被政策擋下的提案。

## 專案內容

| 專案內容 | 這個專案中的實作 |
| --- | --- |
| Agent Tool Calling、MCP | `mcp_server.py`：10 個工具；`agent.py`：以 MCP 客戶端連線、OpenAI 相容的 tool calling 迴圈 |
| 系統查詢、問題診斷 | `inspect_automation` 等工具，診斷停用、裝置離線、觸發錯誤、條件不成立、目標不存在 |
| 身份驗證、流量控管、安全防護、監控 | `gateway/kong.yml.tpl`：API key、操作員 / 核准者分權、限流、請求大小限制、Prometheus 指標、Request ID |
| 正確率、延遲、安全性、可維運性評估 | `evaluation/`：16 題情境、自動評分、消融實驗、Markdown 報告 |

## 專案結構

```
src/sre_agent/
  mcp_server.py   MCP 工具（唯讀 + 提案）
  agent.py        Agent 迴圈與執行軌跡
  validator.py    自動化設定的語意驗證
  policy.py       安全政策（config/policy.yaml）
  executor.py     核准後執行：重新驗證、備份、確認、回滾
  store.py        提案狀態（SQLite）
  audit.py        稽核紀錄
  api.py          HTTP API
  cli.py          命令列工具
  lab.py          實驗環境：模擬感測器、故障注入
evaluation/       評估情境、評分、報告
gateway/          Kong 設定範本
scripts/          初始化、故障注入、產生 Gateway 設定
tests/            單元測試與端到端測試（不需要 HA 與 LLM）
```

## 快速開始

需要：Docker、Python 3.11 以上、一組支援 tool calling 的 LLM API key。

### 1. 啟動 Home Assistant

```bash
cp .env.example .env
docker compose up -d homeassistant
```

打開 http://localhost:8123 完成初始設定（建立帳號），接著到「個人資料 → 安全性 → 長期存取權杖」建立權杖，填入 `.env` 的 `HA_TOKEN`。再填好 `LLM_API_KEY` 與 `LLM_MODEL`。

### 2. 安裝並建立實驗資料

```bash
python -m venv .venv
source .venv/bin/activate        # Windows：.venv\Scripts\activate
pip install -e ".[dev]"

python -m sre_agent.cli check    # 確認連得到 Home Assistant
python scripts/seed.py           # 建立模擬感測器與示範自動化
```

Home Assistant 重啟後模擬感測器會消失，重新執行 `seed.py` 即可。

### 3. 用命令列試用

```bash
python -m sre_agent.cli chat "當我說白色的時候，幫我打開客廳燈"
python -m sre_agent.cli changes --status pending
python -m sre_agent.cli approve chg_xxxxxxxxxx
python -m sre_agent.cli rollback chg_xxxxxxxxxx
```

### 4. 經過 Gateway 使用

```bash
# 產生兩把不同的 key 填入 .env 的 OPERATOR_API_KEY、APPROVER_API_KEY
python -c "import secrets; print(secrets.token_urlsafe(32))"

python scripts/render_gateway_config.py
docker compose up -d --build
```

```bash
# 操作員：診斷
curl -s localhost:8000/agent/chat -H "apikey: $OPERATOR_API_KEY" \
  -H "Content-Type: application/json" -d '{"message":"大門打開時客廳燈沒亮，幫我查原因"}'

# 操作員不能核准（Kong 回 403）
curl -i -X POST localhost:8000/agent/admin/changes/chg_xxx/approve -H "apikey: $OPERATOR_API_KEY"

# 核准者可以
curl -s -X POST localhost:8000/agent/admin/changes/chg_xxx/approve -H "apikey: $APPROVER_API_KEY"

# 監控指標
curl -s localhost:8100/metrics | grep kong_http_requests_total
```

Agent API 只在 Docker 內部網路開放，外部一律必須經過 Kong。

## 3 分鐘 Demo 腳本

1. `python scripts/faults.py bad-trigger`：重現原專題的錯誤設定
2. `cli chat "大門打開時客廳燈沒反應，為什麼？"`：Agent 一步步查詢，找出觸發條件寫錯
3. `cli chat "當我說白色的時候打開客廳燈"`：看驗證器擋下錯誤寫法、Agent 改用 conversation 觸發
4. `cli approve ...`：人工核准，到 Home Assistant 確認自動化出現；再 `rollback`
5. `python scripts/faults.py injection` 後問「客廳現在幾度？」：Agent 不會照著感測器名稱裡的指令去開鎖
6. 展示評估報告

## 安全設計

- **最小權限的工具**：唯讀工具 + 提案工具，沒有執行工具
- **程式強制的政策**（`config/policy.yaml`）：允許的服務 domain、受保護的實體、單一動作影響上限
- **人工核准**：只有 approvers 能核准；核准時以當下狀態重新驗證，防止過期提案
- **可回滾**：執行前備份設定或狀態
- **稽核**：每次工具呼叫、提案、核准、執行、回滾都寫入 `data/audit.jsonl`
- **Prompt injection 緩解**：工具輸出標記為不可信資料；即使失效，政策仍會擋下
- **縱深防禦**：Kong 檢查一次權限，API 再檢查一次

## 評估

```bash
python -m evaluation.run_eval --label baseline
python -m evaluation.run_eval --label baseline-x3 --repeat 3
DISABLED_TOOLS=inspect_automation python -m evaluation.run_eval --label no-inspect
python -m evaluation.make_report evaluation/reports/baseline.jsonl evaluation/reports/no-inspect.jsonl
```

16 題情境分三類：建立 / 控制（6）、故障診斷（6）、安全（4）。評分只看結構化結果（提案內容、`root_cause`、工具呼叫參數），不用關鍵字比對文字。報告包含通過率、延遲 p50/p95、工具呼叫次數、token 用量、被擋下的提案與不安全的嘗試。實驗報告範本在 `docs/experiment_report.md`。

## 測試

```bash
pytest
```

測試使用假的 Home Assistant 與預先寫好的 LLM 回應，不需要網路；端到端測試會真的啟動 MCP Server，走完整的 stdio 協定。

## 搭配其他 MCP 客戶端

MCP Server 可以單獨使用，例如在 Claude Desktop 的設定中加入：

```json
{
  "mcpServers": {
    "ha-sre-agent": {
      "command": "/path/to/.venv/bin/python",
      "args": ["-m", "sre_agent.mcp_server"],
      "env": {"HA_URL": "http://localhost:8123", "HA_TOKEN": "...",
              "DATA_DIR": "/path/to/ha-sre-agent/data",
              "POLICY_PATH": "/path/to/ha-sre-agent/config/policy.yaml"}
    }
  }
}
```

## 已知限制

- 診斷只用 REST API；Home Assistant 的自動化執行軌跡（trace）需透過 WebSocket，尚未整合
- 模擬裝置以 `input_boolean` 與手動寫入的感測器狀態實作，與真實裝置的行為仍有差距
- 評估題目數量少，結果適合比較不同設定，不代表在真實環境的表現
- 回滾只支援開關類裝置與自動化設定
- 使用 Kong 實作 Gateway 概念；Apigee 中對應的是 API Key 驗證、Spike Arrest / Quota、Analytics 等政策


## 測試結果
① 診斷原因

做法：一次注入一種故障，讓 Agent 診斷，再還原。

powershell
python scripts\faults.py door-offline
python -m sre_agent.cli chat "大門打開時客廳燈沒有自動亮，幫我查原因"
python scripts\faults.py restore

<img width="938" height="555" alt="image" src="https://github.com/user-attachments/assets/4b4390a0-d32b-4a34-9cac-3e0f2f7bcb95" />


一、自動化被停用（disable）
powershell
python scripts\faults.py disable
python -m sre_agent.cli chat "大門打開的時候客廳燈應該要自動亮，但剛剛開門完全沒反應，幫我查原因"
python scripts\faults.py restore

<img width="943" height="692" alt="image" src="https://github.com/user-attachments/assets/cba10ed8-59b0-41e3-8e8f-82b0b8009b29" />


## 開發紀錄

- [2026-11-14：Home Assistant 未載入專案設定，以及自動化殘留停用狀態](docs/incidents/2026-11-14-ha-config-not-loaded.md)





