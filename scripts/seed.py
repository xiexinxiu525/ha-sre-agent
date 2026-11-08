"""建立模擬感測器與一條示範自動化。Home Assistant 重啟後模擬感測器會消失，需要重新執行。

    python scripts/seed.py
"""

from sre_agent import lab
from sre_agent.ha_client import HAClient
from sre_agent.settings import get_settings, load_dotenv

DEMO_AUTOMATION = {
    "id": "demo_door_light",
    "alias": "大門打開時開客廳燈",
    "description": "示範用：大門感應器偵測到開門時，打開客廳燈",
    "triggers": [{"trigger": "state", "entity_id": "binary_sensor.front_door", "to": "on"}],
    "conditions": [],
    "actions": [{"action": "input_boolean.turn_on",
                 "target": {"entity_id": "input_boolean.living_room_light"}}],
    "mode": "single",
}


def main() -> None:
    load_dotenv()
    s = get_settings()
    ha = HAClient(s.ha_url, s.ha_token)
    lab.reset(ha)
    entity_id = lab.create_automation(ha, DEMO_AUTOMATION)
    print("已建立模擬感測器：", ", ".join(lab.FAKE_ENTITIES))
    print("已建立示範自動化：", entity_id)


if __name__ == "__main__":
    main()
