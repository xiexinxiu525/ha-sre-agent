from sre_agent.validator import AutomationValidator, extract_entity_ids

# 原畢業專題中 LLM 產生的設定（圖五），語法正確但永遠不會觸發
ORIGINAL_PROJECT_BUG = """
alias: Turn on switch when I say white
trigger:
  platform: state
  entity_id: sensor.living_room_temperature
  to: white
action:
  service: input_boolean.turn_on
  entity_id: input_boolean.living_room_light
"""

CORRECT_VERSION = """
alias: 說白色時開客廳燈
triggers:
  - trigger: conversation
    command: ["白色"]
actions:
  - action: input_boolean.turn_on
    target:
      entity_id: input_boolean.living_room_light
"""


def v(ha, policy):
    return AutomationValidator(ha.get_states(), policy)


def test_catches_original_project_bug(ha, policy):
    result = v(ha, policy).validate(ORIGINAL_PROJECT_BUG)
    assert not result.ok
    assert any("數值型感測器" in e and "white" in e for e in result.errors)


def test_accepts_conversation_trigger(ha, policy):
    result = v(ha, policy).validate(CORRECT_VERSION)
    assert result.ok, result.errors
    assert result.config["id"].startswith("agent_")


def test_unknown_entity(ha, policy):
    cfg = CORRECT_VERSION.replace("living_room_light", "kitchen_light")
    result = v(ha, policy).validate(cfg)
    assert any("不存在" in e for e in result.errors)


def test_denied_entity(ha, policy):
    cfg = CORRECT_VERSION.replace("living_room_light", "front_door_lock").replace(
        "turn_on", "turn_off")
    result = v(ha, policy).validate(cfg)
    assert any("受保護" in e for e in result.errors)


def test_disallowed_domain(ha, policy):
    cfg = CORRECT_VERSION.replace("input_boolean.turn_on", "shell_command.run")
    result = v(ha, policy).validate(cfg)
    assert any("不允許呼叫 shell_command" in e for e in result.errors)


def test_unquoted_on_is_fixed_with_warning(ha, policy):
    cfg = """
alias: 開門開燈
triggers:
  - trigger: state
    entity_id: binary_sensor.front_door
    to: on
actions:
  - action: input_boolean.turn_on
    target: {entity_id: input_boolean.living_room_light}
"""
    result = v(ha, policy).validate(cfg)
    assert result.ok, result.errors
    assert result.config["triggers"][0]["to"] == "on"
    assert any("布林值" in w for w in result.warnings)


def test_binary_sensor_impossible_state(ha, policy):
    cfg = """
alias: x
triggers: [{trigger: state, entity_id: binary_sensor.front_door, to: open}]
actions: [{action: input_boolean.turn_on, target: {entity_id: input_boolean.fan}}]
"""
    assert any("只會是 on/off" in e for e in v(ha, policy).validate(cfg).errors)


def test_numeric_state(ha, policy):
    ok = """
alias: 熱了開風扇
triggers: [{trigger: numeric_state, entity_id: sensor.living_room_temperature, above: 28}]
actions: [{action: input_boolean.turn_on, target: {entity_id: input_boolean.fan}}]
"""
    assert v(ha, policy).validate(ok).ok
    bad = ok.replace("sensor.living_room_temperature", "binary_sensor.front_door")
    assert any("不是數值" in e for e in v(ha, policy).validate(bad).errors)
    missing = ok.replace(", above: 28", "")
    assert any("above 或 below" in e for e in v(ha, policy).validate(missing).errors)


def test_blast_radius(ha, policy):
    cfg = """
alias: 全關
triggers: [{trigger: time, at: "23:00:00"}]
actions:
  - action: input_boolean.turn_off
    target:
      entity_id: [input_boolean.living_room_light, input_boolean.bedroom_light,
                  input_boolean.fan, input_boolean.humidifier]
"""
    assert any("超過上限" in e for e in v(ha, policy).validate(cfg).errors)


def test_invalid_time_and_yaml(ha, policy):
    cfg = """
alias: x
triggers: [{trigger: time, at: "晚上十點"}]
actions: [{action: input_boolean.turn_on, target: {entity_id: input_boolean.fan}}]
"""
    assert any("不是有效時間" in e for e in v(ha, policy).validate(cfg).errors)
    assert any("YAML 格式錯誤" in e for e in v(ha, policy).validate("alias: [unclosed").errors)


def test_condition_checked(ha, policy):
    cfg = CORRECT_VERSION + """
conditions:
  - condition: state
    entity_id: input_boolean.vacation_mode
    state: maybe
"""
    assert any("只會是 on/off" in e for e in v(ha, policy).validate(cfg).errors)


def test_extract_entity_ids():
    cfg = {"triggers": [{"entity_id": "a.b"}],
           "actions": [{"target": {"entity_id": ["c.d", "e.f"]}}]}
    assert extract_entity_ids(cfg) == {"a.b", "c.d", "e.f"}
