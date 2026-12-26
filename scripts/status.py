r"""在終端機顯示實驗環境目前的狀態。

    python scripts/status.py           顯示一次
    python scripts/status.py --watch   每 2 秒更新一次，按 Ctrl+C 結束
"""
import os
import sys
import time
from datetime import datetime

from sre_agent.ha_client import HAClient
from sre_agent.settings import get_settings, load_dotenv

DEVICES = [
    "input_boolean.living_room_light",
    "input_boolean.bedroom_light",
    "input_boolean.fan",
    "input_boolean.front_door_lock",
    "input_boolean.vacation_mode",
    "binary_sensor.front_door",
    "sensor.living_room_temperature",
]


def describe_trigger(t: dict) -> str:
    kind = t.get("trigger") or t.get("platform")
    parts = [str(kind)]
    if t.get("entity_id"):
        parts.append(str(t["entity_id"]))
    if "to" in t:
        parts.append(f"→ {t['to']}")
    if "above" in t:
        parts.append(f"> {t['above']}")
    if "below" in t:
        parts.append(f"< {t['below']}")
    if "at" in t:
        parts.append(f"@ {t['at']}")
    if "command" in t:
        parts.append(f"說「{t['command']}」")
    return " ".join(parts)


def show(ha: HAClient) -> None:
    states = {s["entity_id"]: s for s in ha.get_states()}
    print(f"系統狀態　{datetime.now():%H:%M:%S}\n")

    print("── 裝置 ──")
    for eid in DEVICES:
        st = states.get(eid)
        if st is None:
            print(f"  {eid:<34} 不存在")
            continue
        unit = st["attributes"].get("unit_of_measurement", "")
        print(f"  {eid:<34} {st['state']}{unit}")

    print("\n── 自動化 ──")
    autos = [s for eid, s in states.items() if eid.startswith("automation.")]
    if not autos:
        print("  （沒有自動化）")
    for st in autos:
        attrs = st["attributes"]
        print(f"  {attrs.get('friendly_name')}  [{st['state']}]")
        cfg = ha.get_automation_config(attrs.get("id")) if attrs.get("id") else None
        triggers = (cfg or {}).get("triggers") or (cfg or {}).get("trigger") or []
        if isinstance(triggers, dict):
            triggers = [triggers]
        for t in triggers:
            print(f"    觸發：{describe_trigger(t)}")


def main() -> None:
    load_dotenv()
    s = get_settings()
    ha = HAClient(s.ha_url, s.ha_token)
    if "--watch" not in sys.argv:
        show(ha)
        return
    try:
        while True:
            os.system("cls" if os.name == "nt" else "clear")
            show(ha)
            time.sleep(2)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()