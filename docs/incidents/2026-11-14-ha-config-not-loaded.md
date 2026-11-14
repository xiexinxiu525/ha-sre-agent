# 事件紀錄：Home Assistant 未載入專案設定，以及自動化殘留停用狀態

| 項目 | 內容 |
| --- | --- |
| 發現日期 | 2026-11-14 |
| 影響範圍 | 本機實驗環境：故障注入、驗證、評估 |
| 嚴重程度 | 高：評估結果會失真 |
| 狀態 | 已修復，兩個原因皆已驗證 |

## 摘要

為了確認故障修復是否生效，我新增了一支獨立的驗證腳本 `scripts/verify_door_light.py`：模擬大門打開，檢查客廳燈是否被自動化打開。第一次在「正常狀態」下執行就失敗了，進一步排查後發現**兩個彼此獨立的問題**：

1. **環境問題**：執行中的 Home Assistant 貨櫃不是由本專案的 `docker-compose.yml` 啟動，而是另一個使用 Docker volume `homeassistant_config` 的貨櫃。它沒有讀到專案的 `configuration.yaml`，所以六個模擬開關（`input_boolean.*`）根本不存在。
2. **程式 bug**：`lab.create_automation()` 重新建立自動化後沒有明確啟用。Home Assistant 會沿用同一個實體上次的開關狀態，所以先前被 `faults.py disable` 停用的自動化，在 `restore` 後仍然是停用的。

兩個問題都**沒有被既有的 37 個自動測試發現**，是靠驗證腳本檢查實際結果才抓到。

## 影響

- Agent 要操作 `input_boolean.living_room_light` 等裝置時，驗證器會回報「實體不存在」
- 「說白色就開燈」等自動化即使被核准，也沒有真正的燈可以亮
- **評估結果不可信**：16 題中大多數題目用到這些開關；診斷題之間也會因為殘留的停用狀態互相干擾
- 先前遇到的 Home Assistant 權杖 401 錯誤，推測也與連到不同的 Home Assistant 實例有關 [推測，未完全證實]

## 現象

在執行 `restore` 重設環境後，驗證腳本的輸出：

```text
> python scripts\faults.py restore
已建立模擬感測器： sensor.living_room_temperature, sensor.living_room_humidity, binary_sensor.front_door
已建立示範自動化： automation.da_men_da_kai_shi_kai_ke_ting_deng

> python scripts\verify_door_light.py
大門感應器狀態：off
自動化狀態：off
開門後客廳燈：None
FAIL：開門後燈沒有亮
```

![驗證腳本在正常狀態下失敗，並確認沒有任何 input_boolean](images/01-symptom-verify-fail.png)

輸出中有兩個異常：

| 輸出 | 預期 | 代表 |
| --- | --- | --- |
| `自動化狀態：off` | `on` | 剛重新建立的自動化是停用的 |
| `開門後客廳燈：None` | `on` | 查不到客廳燈這個實體，不是「燈沒亮」 |

值得注意的是，`restore` 本身**沒有回報任何錯誤**。原因是：

- 模擬感測器是用 `POST /api/states/<entity_id>` 直接寫入狀態，任何 entity_id 都會被接受
- 對不存在的 `input_boolean` 呼叫 `turn_off` 服務，Home Assistant 不會回傳錯誤

所以表面上環境建立成功，實際上缺少了所有開關。

## 排查過程

### 1. 確認 Home Assistant 中有哪些模擬開關

```text
> python -c "from sre_agent.settings import load_dotenv, get_settings; from sre_agent.ha_client import HAClient; load_dotenv(); s = get_settings(); print([x['entity_id'] for x in HAClient(s.ha_url, s.ha_token).get_states() if x['entity_id'].startswith('input_boolean.')])"
[]
```

結果是空的。`configuration.yaml` 中定義的六個 `input_boolean` 都不存在，代表 Home Assistant 沒有載入專案的設定檔。

### 2. 確認執行中的貨櫃

```text
> docker ps --format "table {{.Names}}\t{{.Ports}}\t{{.Status}}"
NAMES           PORTS                                         STATUS
homeassistant   0.0.0.0:8123->8123/tcp, [::]:8123->8123/tcp   Up 24 hours
```

貨櫃名稱是 `homeassistant`，使用 8123 port，和專案的設定完全相同，表面上看不出問題。

### 3. 確認貨櫃掛載的資料夾（關鍵）

```text
> docker inspect homeassistant --format "{{range .Mounts}}{{.Source}}{{end}}"
/var/lib/docker/volumes/homeassistant_config/_data
```

專案的 `docker-compose.yml` 使用的是**綁定掛載**：

```yaml
volumes:
  - ./homeassistant/config:/config
```

但執行中的貨櫃使用的是一個叫 `homeassistant_config` 的**具名 volume**。也就是說，這個貨櫃不是由本專案啟動的，它讀的是另一份全新的設定。

### 4. 交叉確認

```text
> docker compose logs homeassistant --tail 50
（沒有任何輸出）
```

docker compose 不認得這個貨櫃，進一步證實它不是由 compose 建立的。推測是先前照其他教學，以 `docker run -v homeassistant_config:/config ...` 之類的指令建立的。

### 5. 確認專案的設定檔本身沒有問題

```text
> type homeassistant\config\configuration.yaml
```

在 cmd 中顯示的中文是亂碼，這是因為 cmd 以 Big5 顯示 UTF-8 檔案，**檔案本身沒有損壞**；用 VS Code 打開內容正常，`input_boolean` 的六個裝置都在。

![docker inspect 顯示貨櫃掛載的是具名 volume，docker compose logs 沒有輸出](images/02-investigation-docker-inspect.png)

## 根本原因

### 原因 A：執行中的 Home Assistant 不是本專案的實例

另一個貨櫃剛好使用相同的名稱（`homeassistant`）和相同的 port（8123），所以：

- 瀏覽器打開 `http://localhost:8123` 一切正常
- `.env` 的 `HA_URL` 連得到
- 但這個 Home Assistant 從未讀取專案的 `configuration.yaml`

因為 `docker-compose.yml` 固定了 `container_name: homeassistant`，兩者無法同時存在；只要舊貨櫃一直在執行，就不會察覺 compose 版本從未啟動。

### 原因 B：`lab.create_automation()` 沒有明確啟用自動化

修改前的程式：

```python
def create_automation(ha: Any, config: dict) -> str:
    ha.save_automation_config(config["id"], config)
    return wait_for_automation(ha, config["id"])
```

`restore` 會先刪除自動化再重新建立，原本預期新建的自動化是啟用狀態。但 Home Assistant 會**記住同一個實體上次的開關狀態**，重新建立後仍沿用先前 `faults.py disable` 留下的 `off`。

這個問題同樣會影響評估：`diag_disabled` 這題會停用 `eval_door_light`，後續題目重新建立同一個自動化時，也會殘留停用狀態，造成題目之間互相干擾。

## 為什麼既有測試沒有發現

| 測試 | 為什麼沒發現 |
| --- | --- |
| `pytest`（37 個測試） | 使用 `tests/fakes.py` 的假 Home Assistant，裝置清單寫在程式碼中，不會讀取真正的 `configuration.yaml`；假的實作也沒有「記住上次開關狀態」的行為 |
| `cli check` | 只確認 API 能連線，不檢查裝置是否存在 |
| `seed.py`、`faults.py restore` | 對不存在的 `input_boolean` 呼叫服務不會報錯 |
| Agent 的診斷測試 | 自動化剛好處於停用狀態時，Agent 回答 `automation_disabled` 可能「碰巧」正確 |

真正抓到問題的，是**用獨立的方法檢查最終結果**的驗證腳本：不看過程，只看「開門後燈有沒有亮」。

## 修復

### 修復 A：改用 docker compose 啟動 Home Assistant

```text
docker stop homeassistant
docker rm homeassistant

cd C:\Users\USER\ha-sre-agent
docker compose up -d homeassistant
```

`docker rm` 只刪除貨櫃，舊資料仍保留在 `homeassistant_config` volume 中。

確認這次掛載的是專案資料夾：

```text
docker inspect homeassistant --format "{{range .Mounts}}{{.Source}}{{end}}"
```

結果：

```text
C:\Users\USER\ha-sre-agent\homeassistant\config
```

這次掛載的是專案資料夾，`docker compose logs homeassistant` 也開始有輸出，證實貨櫃由 compose 管理。

![移除舊貨櫃，改用 docker compose 啟動，掛載路徑正確](images/03-fix-compose-up.png)

因為是全新的 Home Assistant 實例，接著：

1. 打開 `http://localhost:8123` 重新建立帳號
2. 重新建立長期存取權杖，更新 `.env` 的 `HA_TOKEN`（舊權杖在新實例上無效）
3. 執行 `python scripts/seed.py`

### 修復 B：建立自動化後明確啟用

`src/sre_agent/lab.py`：

```diff
 def create_automation(ha: Any, config: dict) -> str:
     ha.save_automation_config(config["id"], config)
-    return wait_for_automation(ha, config["id"])
+    entity_id = wait_for_automation(ha, config["id"])
+    # Home Assistant 會沿用同一個實體上次的開關狀態（例如之前被停用過），
+    # 所以重新建立後要明確啟用，否則會殘留上一個測試的故障。
+    ha.call_service("automation", "turn_on", {"entity_id": entity_id})
+    return entity_id
```

修改後 `pytest` 37 個測試仍全數通過。評估中需要停用自動化的題目，`disable_automation` 步驟是在建立之後才執行，不受影響。

## 驗證

| 檢查 | 指令 | 預期 | 實際 |
| --- | --- | --- | --- |
| 連線 | `cli check` | `API running.` | ✅ `API running.`，25 個實體 |
| 模擬開關存在 | 排查步驟 1 的指令 | 列出 6 個 `input_boolean` | ✅ 6 個全部存在 |
| 正常狀態 | `faults.py restore` → `verify_door_light.py` | `PASS` | ✅ 自動化 `on`，開門後客廳燈 `on`，`PASS` |
| 停用後還原 | `faults.py disable` → `faults.py restore` → `verify_door_light.py` | `自動化狀態：on`、`PASS` | ✅ 停用後為 `off`、`FAIL`；還原後為 `on`、`PASS` |
| 自動測試 | `pytest` | `37 passed` | ✅ `37 passed` |

![修復後連線正常、六個開關都存在，驗證腳本 PASS](images/04-verification-pass.png)

「正常狀態」的 PASS 只能證明原因 A 已修復：這是一個全新的 Home Assistant 實例，自動化從未被停用過，本來就會是 `on`。要驗證原因 B，必須先停用、再還原。結果如下：停用後驗證腳本先回報 `off` 與 `FAIL`，證明故障確實存在；還原後變成 `on` 與 `PASS`，證明 `lab.create_automation()` 的修正有效。

![停用後 FAIL，還原後自動化重新啟用並 PASS](images/05-disable-restore-pass.png)

![修正後自動測試全數通過](images/06-pytest-pass.png)

## 預防措施與後續改進

- [ ] **README 加入排查說明**：遇到裝置不存在或權杖莫名失效時，先用 `docker inspect` 確認掛載的資料夾
- [ ] **環境健康檢查**：在 `seed.py` 開頭檢查六個 `input_boolean` 是否存在，不存在就停止並提示「Home Assistant 可能沒有載入專案的 configuration.yaml」，避免靜默失敗
- [ ] **評估前檢查**：`run_eval.py` 開始前執行同樣的檢查，避免在錯誤的環境中跑出無效的數據
- [ ] **補測試**：讓 `tests/fakes.py` 的假 Home Assistant 模擬「重建後沿用舊狀態」的行為，並新增測試確認 `lab.create_automation()` 會啟用自動化
- [x] **重新跑評估**：修復前跑出的評估結果全部作廢；修復後重跑 baseline（16 題 × 3 次），通過 38/48

## 學到的事

1. **表面正常不代表環境正確**。名稱、port、網址都對，連到的仍可能是另一個實例。排查時要先確認「我連到的到底是哪一個」，`docker inspect` 的掛載資訊是最直接的證據。
2. **憑證和實例綁定**。權杖格式正確卻回傳 401，往往代表連到了不同的實例，而不是權杖寫錯。
3. **靜默失敗最危險**。`restore` 沒有任何錯誤訊息，卻建立了一個缺少裝置的環境。重要的前提條件應該主動檢查，而不是假設它成立。
4. **用獨立的方法驗證最終結果**。自動測試使用假的環境，Agent 的回答也可能碰巧正確；只有直接檢查「開門後燈有沒有亮」，才能證明系統真的正常。
5. **評估數據的可信度取決於環境**。在錯誤的環境中跑出的正確率，數字再漂亮也沒有意義。
