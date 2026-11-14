"""驗證「大門打開時開客廳燈」是否正常運作。"""
import time

from sre_agent import lab
from sre_agent.ha_client import HAClient
from sre_agent.settings import get_settings, load_dotenv

LIGHT = "input_boolean.living_room_light"
DOOR = "binary_sensor.front_door"

load_dotenv()
s = get_settings()
ha = HAClient(s.ha_url, s.ha_token)

# 1. 檢查前提條件
door = (ha.get_state(DOOR) or {}).get("state")
print(f"大門感應器狀態：{door}")
if door in (None, "unavailable", "unknown"):
    print("FAIL：大門感應器離線，無法觸發自動化")
    raise SystemExit(1)

for st in ha.get_states():
    if (st.get("attributes") or {}).get("id") == "demo_door_light":
        print(f"自動化狀態：{st['state']}")

# 2. 先把燈關掉，再模擬開門
ha.call_service("input_boolean", "turn_off", {"entity_id": LIGHT})
time.sleep(1)
lab.open_door(ha)
time.sleep(2)

# 3. 檢查結果
light = (ha.get_state(LIGHT) or {}).get("state")
print(f"開門後客廳燈：{light}")
print("PASS：自動化正常運作" if light == "on" else "FAIL：開門後燈沒有亮")