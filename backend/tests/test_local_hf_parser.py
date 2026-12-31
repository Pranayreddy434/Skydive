"""Unit tests for local_hf_parser native output parsing and coordinate scaling."""

from __future__ import annotations

from app.agent.llm.local_hf_parser import parse_local_model_output, scale_coordinate


def test_scale_coordinate_modes():
    # Normalized [0, 1]
    assert scale_coordinate(0.5, 0.25, 1280, 720, coord_scale="normalized") == (640, 180)
    # 0-1000 scale (OS-Atlas / UI-TARS)
    assert scale_coordinate(500, 500, 1280, 720, coord_scale="1000") == (640, 360)
    # Pixel clamped to bounds
    assert scale_coordinate(9999, -20, 1280, 720, coord_scale="pixel") == (1279, 0)
    # Auto detects float normalized values
    assert scale_coordinate(0.5, 0.5, 1280, 720, coord_scale="auto") == (640, 360)


def test_parses_json_and_fenced_json():
    tc, err = parse_local_model_output(
        '```json\n{"action": "click", "x": 320, "y": 180, "reason": "open menu"}\n```',
        1280,
        720,
    )
    assert err == "" and tc is not None
    assert tc.name == "click"
    assert tc.arguments["x"] == 320
    assert tc.arguments["y"] == 180

    tc2, err2 = parse_local_model_output(
        '{"name": "type_text", "arguments": {"text": "hello world", "reason": "greet"}}',
        1280,
        720,
    )
    assert err2 == "" and tc2 is not None
    assert tc2.name == "type_text"
    assert tc2.arguments["text"] == "hello world"


def test_parses_showui_dict_format():
    tc, err = parse_local_model_output(
        "{'action': 'CLICK', 'value': None, 'position': [0.5, 0.5]}",
        1280,
        720,
    )
    assert err == "" and tc is not None
    assert tc.name == "click"
    assert tc.arguments["x"] == 640
    assert tc.arguments["y"] == 360

    tc_type, err_t = parse_local_model_output(
        "{'action': 'TYPE', 'value': 'Notepad', 'position': None}",
        1280,
        720,
    )
    assert err_t == "" and tc_type is not None
    assert tc_type.name == "type_text"
    assert tc_type.arguments["text"] == "Notepad"


def test_parses_holo_and_ui_tars_function_syntax():
    tc, err = parse_local_model_output("Click(640, 360)", 1280, 720)
    assert err == "" and tc is not None
    assert tc.name == "click" and tc.arguments["x"] == 640 and tc.arguments["y"] == 360

    tc_tars, err_t = parse_local_model_output(
        "click(start_box='(500, 250)')",
        1280,
        720,
    )
    assert err_t == "" and tc_tars is not None
    assert tc_tars.name == "click"
    assert tc_tars.arguments["x"] == 640
    assert tc_tars.arguments["y"] == 180

    tc_done, err_d = parse_local_model_output("finished(content='Opened Notepad')", 1280, 720)
    assert err_d == "" and tc_done is not None
    assert tc_done.name == "done"
    assert "Opened Notepad" in tc_done.arguments["summary"]


def test_rejects_malformed_output():
    tc, err = parse_local_model_output("I am not sure what to do next.", 1280, 720)
    assert tc is None and err != ""

    tc2, err2 = parse_local_model_output("", 1280, 720)
    assert tc2 is None and "empty" in err2.lower()

    tc3, err3 = parse_local_model_output('{"action": "fly_to_mars"}', 1280, 720)
    assert tc3 is None and "Unsupported" in err3
