"""Comprehensive unit tests for C-more Programming Software Ver 2.78 SP2 MCP Server."""

from __future__ import annotations

from pathlib import Path

import pytest

from cmore_programmer_mcp.cmore_controller import CmoreController, parse_cmore_window_title
from cmore_programmer_mcp.cmore_csv import (
    CmoreTagRecord,
    convert_domore_doc_csv_to_cmore_tags,
    generate_event_csv,
    generate_message_csv,
    generate_screen_layout_plan,
    generate_tag_csv,
    parse_message_csv,
    parse_tag_csv,
    validate_tags,
)
from cmore_programmer_mcp.config import ServerConfig, discover_cmore_installation
from cmore_programmer_mcp.knowledge import (
    CMORE_HMI_OBJECTS,
    CMORE_MENU_COMMANDS,
    CMORE_PANEL_MODELS,
    CMORE_PROTOCOLS,
    resolve_cmore_color_index,
    resolve_hmi_object_type,
    search_hmi_objects,
)
from cmore_programmer_mcp.safety import SafetyManager, SafetyViolationError
from cmore_programmer_mcp.server import create_server
from cmore_programmer_mcp.win_uia import MockUIABackend, WindowInfo, escape_pywinauto_keys


def test_parse_cmore_window_title() -> None:
    parsed = parse_cmore_window_title(
        "C-more Programming Software (Ver2.78+SP2) - [sample_alarms_events.eap - #1 Alarms and Events]"
    )
    assert parsed["version"] == "Ver2.78+SP2"
    assert parsed["project_name"] == "sample_alarms_events.eap"
    assert parsed["screen_number"] == 1
    assert parsed["screen_name"] == "Alarms and Events"


def test_tag_csv_roundtrip_and_validation(tmp_path: Path) -> None:
    tags = [
        CmoreTagRecord(0, "<INTERNAL>", "HMI_Start", "Discrete", 1, 0, "", 0, 0),
        CmoreTagRecord(2510, "DEV001", "Motor_Speed", "Floating_PT_32", 1, 0, "R10", 0, 0),
        CmoreTagRecord(2510, "DEV001", "Batch_Name", "ASCII_String", 32, 1, "SS0", 0, 0),
    ]
    val = validate_tags(tags)
    assert val.valid is True
    assert val.tag_count == 3

    out_csv = tmp_path / "tags.csv"
    text = generate_tag_csv(tags, output_path=out_csv)
    assert text.startswith('"ProtocolID","DeviceName","TagName","DataType","DataCount","Retentive","Address","ArrayStart","ArrayEnd"')
    parsed = parse_tag_csv(out_csv)
    assert len(parsed) == 3
    assert parsed[1].protocol_id == 2510
    assert parsed[1].address == "R10"
    assert parsed[2].data_count == 32


def test_tag_validation_catches_errors() -> None:
    bad = [
        {"protocol_id": 2510, "device_name": "<INTERNAL>", "tag_name": "BadTag", "data_type": "Discrete", "address": ""},
        {"protocol_id": 0, "device_name": "<INTERNAL>", "tag_name": "BadTag", "data_type": "InvalidType"},
    ]
    val = validate_tags(bad)
    assert val.valid is False
    assert any("Duplicate TagName" in e for e in val.errors)
    assert any("Unknown DataType" in e for e in val.errors)
    assert any("requires a PLC DeviceName" in e for e in val.errors)


def test_domore_to_cmore_tag_bridge(tmp_path: Path) -> None:
    domore_csv = (
        "Element,Nickname,Extra Info,Description\n"
        "X0,EStop_OK,,Emergency Stop Input\n"
        "Y0,Pump_Run,,Main Pump Contactor\n"
        "C10,Auto_Mode,,Automatic Mode Bit\n"
        "V100,Step_Number,,Sequence Step\n"
        "D0,Total_Count,,Production Counter\n"
        "R5,Tank_Temp_F,,Tank Temperature\n"
        "T0.Done,Warmup_Done,,Warmup Timer Done\n"
        "SS0,Recipe_Title,,Active Recipe Name\n"
    )
    out = tmp_path / "cmore_from_domore.csv"
    res = convert_domore_doc_csv_to_cmore_tags(
        domore_csv, device_name="BRX_PLC", protocol_id=2510, output_csv_path=out
    )
    assert res["ok"] is True
    assert res["converted_count"] == 8
    assert out.is_file()
    by_name = {t["tag_name"]: t for t in res["tags"]}
    assert by_name["EStop_OK"]["data_type"] == "Discrete"
    assert by_name["Step_Number"]["data_type"] == "Unsigned_int_16"
    assert by_name["Total_Count"]["data_type"] == "Signed_int_32"
    assert by_name["Tank_Temp_F"]["data_type"] == "Floating_PT_32"
    assert by_name["Warmup_Done"]["data_type"] == "Discrete"
    assert by_name["Recipe_Title"]["data_type"] == "ASCII_String"


def test_message_and_event_csv(tmp_path: Path) -> None:
    msg_csv = tmp_path / "messages.csv"
    generate_message_csv(
        [{"message_number": 1, "message_text": "E-Stop Tripped!", "text_color": "Red"}],
        output_path=msg_csv,
    )
    msgs = parse_message_csv(msg_csv)
    assert len(msgs) == 1
    assert msgs[0].message_text == "E-Stop Tripped!"

    evt_csv = tmp_path / "events.csv"
    txt = generate_event_csv(
        [{"event_name": "ALM_ESTOP", "tag_name": "EStop_OK", "condition": "==", "value": "0", "message_number": 1}],
        output_path=evt_csv,
    )
    assert "ALM_ESTOP" in txt
    assert evt_csv.is_file()


def test_screen_layout_planner() -> None:
    plan = generate_screen_layout_plan(
        "EA7-T10C",
        "Main Overview",
        [
            {"object_type": "Pushbutton", "label": "Start", "tag_name": "HMI_Start"},
            {"object_type": "Pushbutton", "label": "Stop", "tag_name": "HMI_Stop"},
            {"object_type": "Numeric Display", "label": "Temp", "tag_name": "Tank_Temp_F"},
            {"object_type": "Line Trend Graph", "label": "Temp Trend", "tag_name": "Tank_Temp_F"},
        ],
    )
    assert plan["resolution"] == {"width": 640, "height": 480}
    assert plan["placed_count"] == 4
    assert plan["overflow_count"] == 0


def test_knowledge_catalogs() -> None:
    assert "EA7-T10C" in CMORE_PANEL_MODELS
    assert 2510 in CMORE_PROTOCOLS
    assert len(CMORE_HMI_OBJECTS) >= 50
    assert CMORE_MENU_COMMANDS["file.export.tag_database"] == 40371
    assert len(search_hmi_objects("trend")) >= 2


def test_safety_interlocks(tmp_path: Path) -> None:
    cfg = ServerConfig(
        backup_root=str(tmp_path / "backups"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
        require_live_panel_confirmation=True,
    )
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    # Live panel transfer must be blocked without confirm_live_panel=True
    with pytest.raises(SafetyViolationError):
        ctrl.run_menu_command("file.project_transfer", confirm_live_panel=False)

    # Allowed with confirm_live_panel=True
    res = ctrl.run_menu_command("file.project_transfer", confirm_live_panel=True, wait_for_dialog_seconds=0)
    assert res["ok"] is True
    assert (100100, 40302) in backend.command_log


def test_controller_export_tag_database_mock(tmp_path: Path) -> None:
    cfg = ServerConfig(
        backup_root=str(tmp_path / "backups"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
    )
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    backend.active_dialog = WindowInfo(
        pid=4242, handle=100999, title="Export Tag Name Database", class_name="TfrmExportTag"
    )
    ctrl = CmoreController(cfg, safety, backend=backend)

    out_csv = tmp_path / "exported_tags.csv"
    res = ctrl.export_tag_database(str(out_csv))
    assert res["ok"] is True
    assert res["tag_count"] == 1
    assert Path(res["exported_path"]).is_file()


@pytest.mark.asyncio
async def test_mcp_server_registration() -> None:
    server = create_server(uia_backend=MockUIABackend())
    tools = await server.list_tools()
    resources = await server.list_resources()
    prompts = await server.list_prompts()
    tool_names = {t.name for t in tools}

    assert len(tools) == 41
    assert "cmore_discover_environment" in tool_names
    assert "cmore_convert_domore_tags" in tool_names
    assert "cmore_export_tag_database" in tool_names
    assert "cmore_launch_simulator" in tool_names
    assert "cmore_transfer_to_panel" in tool_names
    assert "cmore_place_objects_batch" in tool_names
    assert "cmore_switch_screen" in tool_names
    assert "cmore_configure_screen" in tool_names
    assert "cmore_configure_plc_to_panel" in tool_names
    assert "cmore_clear_screen" in tool_names
    assert "cmore_set_grid_options" in tool_names
    assert len(resources) == 4
    assert len(prompts) == 3


def test_v2_domore_export_cmore_csv_skips_schema_blocks() -> None:
    raw = (
        "// SCHEMA-NAME,number-of-public-fields\n"
        "TIMER,2\n"
        "// PUBLIC-FIELD-NAME,type\n"
        "ACC,SD\n"
        "DONE,BIT\n"
        "COUNTER,1\n"
        "DONE,BIT\n"
        "// ELEMENT,NICKNAME,EXTRA\n"
        "X0,EStop_OK,\n"
        "R10,Tank_Pressure,\n"
    )
    res = convert_domore_doc_csv_to_cmore_tags(raw, device_name="DEV001", protocol_id=2510)
    assert res["ok"] is True
    assert res["converted_count"] == 2
    assert res["skipped_schema_rows"] >= 7
    names = {t["tag_name"] for t in res["tags"]}
    assert names == {"EStop_OK", "Tank_Pressure"}


def test_v2_message_csv_text_alias_and_empty_warning(tmp_path: Path) -> None:
    warnings: list[str] = []
    out = tmp_path / "msgs_v2.csv"
    generate_message_csv(
        [
            {"message_number": 1, "text": "CRM Fault"},
            {"number": 2, "text": ""},
        ],
        output_path=out,
        warnings_out=warnings,
    )
    msgs = parse_message_csv(out)
    assert msgs[0].message_text == "CRM Fault"
    assert len(warnings) == 1
    assert "empty" in warnings[0].lower()


def test_v2_tooltip_excluded_and_select_combo_and_maximize(tmp_path: Path) -> None:
    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    backend.active_dialog = WindowInfo(
        pid=4242, handle=999, title="", class_name="MicrosoftWindowsTooltip"
    )
    ctrl = CmoreController(cfg, safety, backend=backend)

    # Finding #10: Tooltip must not be reported as active_dialog
    assert ctrl.get_state()["active_dialog"] is None

    # Finding #14: launch maximizes existing window by default
    launch_res = ctrl.launch(maximize=True)
    assert launch_res["maximized"] is True
    assert 100100 in backend.maximized_handles

    # Finding #2 & #8: select_combo & set_tag_combo
    sel = ctrl.ui_action("select_combo", automation_id="1233", text="EA7-T8C")
    assert sel["result"]["selected"] is True
    tag = ctrl.ui_action("set_tag_combo", automation_id="1001", text="Motor_Start")
    assert tag["result"]["tag_name"] == "Motor_Start"

    # Finding #9: simulator launches and confirms dialog
    sim_res = ctrl.launch_simulator()
    assert sim_res["ok"] is True
    assert sim_res["simulator_running"] is True

    # Finding #11, #12, #15: batch placement, screen config, PLC <-> Panel
    batch = ctrl.place_objects_batch(
        [{"object_type": "Pushbutton", "x": 20, "y": 60, "tag_name": "Motor_Start", "label": "Start"}],
        dry_run=True,
    )
    assert batch["ok"] is True and batch["object_count"] == 1
    sw = ctrl.switch_screen(1)
    assert sw["ok"] is True and sw["already_active"] is True
    backend.active_dialog = WindowInfo(pid=4242, handle=777, title="PLC <-> Panel", class_name="TfrmPlcToPanel")
    p2p = ctrl.configure_plc_to_panel(current_screen_tag="HMI_CurrScreen", switch_screen_tag="HMI_SwitchScreen")
    assert p2p["ok"] is True
    assert any("current_screen_tag=HMI_CurrScreen" in x for x in p2p["applied"])


def test_v3_thintwindow_and_nicknames_and_live_batch_and_switch(tmp_path: Path) -> None:
    # Finding #6: Do-more *_EXPORT_CMORE.csv '// NICKNAMES' section resumes properly
    raw = (
        "// SCHEMA-NAME,number-of-public-fields\n"
        "TIMER,2\n"
        "ACC,SD\n"
        "DONE,BIT\n"
        "// NICKNAMES\n"
        "SYS_CUR_PANEL_SCR,V100\n"
        "Y0,Pump_Run\n"
    )
    res = convert_domore_doc_csv_to_cmore_tags(raw, device_name="DEV001", protocol_id=2510)
    assert res["ok"] is True
    assert res["converted_count"] == 2
    by_name = {t["tag_name"]: t["address"] for t in res["tags"]}
    assert by_name["SYS_CUR_PANEL_SCR"] == "V100"
    assert by_name["Pump_Run"] == "Y0"

    # Finding #4: THintWindow excluded from active_dialog
    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    backend.active_dialog = WindowInfo(pid=4242, handle=888, title="No Tag", class_name="THintWindow")
    ctrl = CmoreController(cfg, safety, backend=backend)
    assert ctrl.get_state()["active_dialog"] is None

    # Finding #1: live dry_run=False batch placement finds depth=1 MDIClient + Object List + SysListView32
    backend.active_dialog = None
    placed = ctrl.place_objects_batch(
        [{"object_type": "Numeric Entry", "x": 40, "y": 80, "tag_name": "V100"}],
        dry_run=False,
    )
    assert placed["ok"] is True
    assert placed["placed_count"] == 1
    assert any(c["type"] == "drag" for c in backend.clicks_log)

    # Finding #2: switch_screen(5) double-clicks SysListView32 item in Navigation Screen List
    sw = ctrl.switch_screen(5)
    assert sw["ok"] is True
    assert any(c["type"] == "screen" and c["double"] is True for c in backend.clicks_log)


def test_v4_hidpi_scaled_drop_vcl_config_and_resize(tmp_path: Path) -> None:
    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    res = ctrl.place_objects_batch(
        [
            {
                "object_type": "Pushbutton",
                "x": 100,
                "y": 80,
                "width": 148,
                "height": 64,
                "tag_name": "C0",
                "off_text": "OFF",
                "on_text": "ON",
                "mode": "Momentary On",
            }
        ],
        dry_run=False,
    )
    assert res["ok"] is True
    r0 = res["results"][0]
    assert r0["dpi_scale"] == 2.5
    # ws_left=300 + (2 + 100)*2.5 = 555; ws_top=100 + (2 + 80)*2.5 = 305
    assert r0["dropped_at"] == [555, 305]
    assert r0["resized_to"] == [148, 64]
    assert "tag_name:C0" in r0["configured_fields"]
    assert "off_text:OFF" in r0["configured_fields"]
    assert "on_text:ON" in r0["configured_fields"]
    assert "PartsList[0]" in r0["drag_source"]


def test_v41_missing_dialog_fails_cleanly_and_compact_static_text(tmp_path: Path) -> None:
    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    # Finding #1b: If no property dialog opens after drag_drop, must return ok=False (never false ok=True!)
    backend.active_dialog = None
    backend.simulate_drop_opens_dialog = False
    ctrl = CmoreController(cfg, safety, backend=backend)

    missed = ctrl.place_objects_batch(
        [{"object_type": "Pushbutton", "x": 20, "y": 20, "tag_name": "C0"}],
        dry_run=False,
    )
    assert missed["ok"] is False
    assert missed["placed_count"] == 0
    assert "Property dialog did not open" in missed["results"][0]["error"]

    # Finding #3c & #2: Compact Static Text auto-defaults display_frame=False; Dynamic Text accepts trigger_tag/string_tag
    dry = ctrl.place_objects_batch(
        [
            {"object_type": "Static Text", "x": 4, "y": 4, "width": 316, "height": 24, "label": "HEADER"},
            {"object_type": "Dynamic Text", "x": 4, "y": 36, "string_tag": "SYS_MODE_TEXT", "trigger_tag": "SYS BIT ON"},
        ],
        dry_run=True,
    )
    assert dry["validated_objects"][0]["display_frame"] is False
    assert dry["validated_objects"][1]["string_tag"] == "SYS_MODE_TEXT"
    assert dry["validated_objects"][1]["trigger_tag"] == "SYS BIT ON"


def test_v5_colors_multiline_clear_grid_and_already_open_guard(tmp_path: Path) -> None:
    # 1. C-more 128-swatch palette resolver (named colors, hex, int 0..127)
    assert resolve_cmore_color_index("dos_blue") == 51
    assert resolve_cmore_color_index("#0000AA") == 51
    assert resolve_cmore_color_index("red") == 16
    assert resolve_cmore_color_index("button_grey") == 10
    assert resolve_cmore_color_index("green") == 32
    assert resolve_cmore_color_index("yellow") == 24
    assert resolve_cmore_color_index("tan") == 31
    assert resolve_cmore_color_index(127) == 127

    # 2. Multiline '\n' -> '{ENTER}' for TTntMemo 2-line / 3-line captions
    assert escape_pywinauto_keys("Vac\nPump\nCtrl-F7", multiline=True) == "Vac{ENTER}Pump{ENTER}Ctrl-F7"
    assert escape_pywinauto_keys("Vac\nPump", multiline=False) == "Vac{SPACE}Pump"

    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    # 3. launch(project_path=...) and open_project(...) skip File -> Open when project is already open (prevents 2% hang)
    eap = tmp_path / "demo_hmi.eap"
    eap.write_bytes(b"mock")
    lr = ctrl.launch(project_path=str(eap))
    assert lr["ok"] is True
    assert lr["already_open"] is True
    opr = ctrl.open_project(str(eap))
    assert opr["already_open"] is True
    assert (100100, 57601) not in backend.command_log

    # 4. clear_screen & set_grid_options
    clr = ctrl.clear_screen(screen_number=1)
    assert clr["ok"] is True
    assert (100100, 57642) in backend.command_log  # Select All
    assert (100100, 40011) in backend.command_log  # Delete

    grd = ctrl.set_grid_options(snap_to_grid=False, display_grid=False)
    assert grd["ok"] is True
    assert grd["snap_to_grid"] is False
    assert grd["display_grid"] is False

    # 5. configure_screen with background_color='dos_blue' and background_screen=9
    backend.active_dialog = WindowInfo(pid=4242, handle=555, title="Screen", class_name="#32770")
    scfg = ctrl.configure_screen(screen_number=1, background_color="dos_blue", background_screen=9)
    assert scfg["ok"] is True
    assert "background_color_swatch:51" in scfg["actions"]

    # 6. place_objects_batch resolves V5 colors, multiline captions, and exact 1-pixel Property List geometry
    backend.active_dialog = None
    placed = ctrl.place_objects_batch(
        [
            {
                "object_type": "Pushbutton",
                "x": 12,
                "y": 38,
                "width": 76,
                "height": 54,
                "tag_name": "C0",
                "label": "Vac\nPump\nCtrl-F7",
                "off_back_color": "button_grey",
                "on_back_color": "#00AA00",
                "off_text_color": "black",
                "on_text_color": "white",
                "font_size": 8,
            }
        ],
        dry_run=False,
    )
    assert placed["ok"] is True
    r0 = placed["results"][0]
    assert r0["geometry"] == {"x": 12, "y": 38, "width": 76, "height": 54}
    assert "off_back_color:10" in r0["configured_fields"]
    assert "simulate:OFF" in r0["configured_fields"]


def test_v51_fail_fast_validation_aliases_bold_leading_zeros_and_caching(tmp_path: Path) -> None:
    # 1. Object type resolver + fail-fast on missing or unknown object_type
    assert resolve_hmi_object_type("numeric_entry") == "Numeric Entry"
    assert resolve_hmi_object_type("IndicatorLight") == "Indicator Light"
    assert resolve_hmi_object_type("rect") == "Rectangle"
    with pytest.raises(ValueError, match="Missing required 'object_type'"):
        resolve_hmi_object_type(None, index=0)
    with pytest.raises(ValueError, match="Unrecognized C-more object_type"):
        resolve_hmi_object_type("BogusWidget", index=2)

    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    # 2. Fail fast BEFORE touching GUI if tag-bound object is missing tag_name
    with pytest.raises(ValueError, match="requires a non-empty 'tag_name'"):
        ctrl.place_objects_batch([{"object_type": "Numeric Entry", "x": 10, "y": 10}])
    with pytest.raises(ValueError, match="Missing required 'object_type'"):
        ctrl.place_objects_batch([{"x": 10, "y": 10, "tag_name": "C0"}])
    assert len(backend.clicks_log) == 0

    # 3. Ergonomic aliases (type/tag/w/h/zero_fill/fg_color/bg_color/border_width) + bold + leading_zeros + Indicator Light + Rectangle
    res = ctrl.place_objects_batch(
        [
            {
                "type": "Numeric Entry",
                "x": 20,
                "y": 40,
                "w": 52,
                "h": 22,
                "tag": "V2100",
                "digits": 4,
                "decimals": 2,
                "zero_fill": True,
                "bold": True,
                "font_size": 12,
                "display_frame": False,
                "fg_color": "black",
                "bg_color": "white",
            },
            {
                "type": "Numeric Entry",
                "x": 20,
                "y": 66,
                "w": 52,
                "h": 22,
                "tag": "V2101",
                "leading_zeros": True,
                "bold": True,
                "font_size": 12,
            },
            {
                "type": "Rectangle",
                "x": 8,
                "y": 32,
                "w": 200,
                "h": 90,
                "fill_color": 31,
                "line_color": "silver",
                "border_width": 2,
            },
            {
                "type": "Indicator Light",
                "x": 120,
                "y": 40,
                "w": 68,
                "h": 24,
                "tag": "C10",
                "off_text": "DOOR\nOK",
                "on_text": "DOOR\nOPEN",
                "off_back_color": "green",
                "on_back_color": "red",
                "bold": True,
                "font_size": 9,
            },
        ],
        dry_run=False,
    )
    assert res["ok"] is True
    assert res["placed_count"] == 4
    r0, r1, r2, r3 = res["results"]
    assert r0["geometry"] == {"x": 20, "y": 40, "width": 52, "height": 22}
    assert "leading_zeros:True" in r0["configured_fields"]
    assert "bold:True" in r0["configured_fields"]
    assert r1["geometry"] == {"x": 20, "y": 66, "width": 52, "height": 22}
    assert "line_width:2" in r2["configured_fields"]
    assert "fill_color:31" in r2["configured_fields"]
    assert r3["object_type"] == "Indicator Light"
    assert "on_back_color:16" in r3["configured_fields"]
