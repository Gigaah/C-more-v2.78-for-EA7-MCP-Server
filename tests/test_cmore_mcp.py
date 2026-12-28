"""Comprehensive unit tests for C-more Programming Software Ver 2.78 SP2 (EA7 Series) MCP Server V6.2 (91 Tools)."""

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
from cmore_programmer_mcp.cmore_xls_recipe import (
    _write_biff8_xls,
    convert_l5k_tags_to_cmore,
    convert_plc_tags_to_cmore,
    generate_address_book_xls,
    generate_event_xls,
    generate_message_xls,
    generate_recipe_csv,
    parse_address_book_xls,
    parse_event_xls,
    parse_language_xls,
    parse_message_xls,
    parse_recipe_csv,
    update_language_xls,
)
from cmore_programmer_mcp.config import ServerConfig
from cmore_programmer_mcp.knowledge import (
    CMORE_HMI_OBJECTS,
    CMORE_MENU_COMMANDS,
    CMORE_PANEL_MODELS,
    CMORE_PROTOCOLS,
    normalize_cmore_data_type,
    resolve_cmore_color_index,
    resolve_hmi_object_type,
    search_hmi_objects,
)
from cmore_programmer_mcp.safety import SafetyManager, SafetyViolationError
from cmore_programmer_mcp.server import create_server
from cmore_programmer_mcp.win_uia import (
    _RECT,
    _RECT32,
    MockUIABackend,
    WindowInfo,
    WindowsUIABackend,
    _HwndCtrl,
    escape_pywinauto_keys,
)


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


def test_tag_validation_catches_errors_and_ea9_only_protocols() -> None:
    bad = [
        {"protocol_id": 2510, "device_name": "<INTERNAL>", "tag_name": "BadTag", "data_type": "Discrete", "address": ""},
        {"protocol_id": 0, "device_name": "<INTERNAL>", "tag_name": "BadTag", "data_type": "InvalidType"},
        {"protocol_id": 2511, "device_name": "DEV001", "tag_name": "SymTag", "data_type": "Discrete", "address": "MyBit"},
    ]
    val = validate_tags(bad)
    assert val.valid is False
    assert any("Duplicate TagName" in e for e in val.errors)
    assert any("Unknown DataType" in e for e in val.errors)
    assert any("requires a PLC DeviceName" in e for e in val.errors)
    assert any("EA9-only" in e for e in val.errors)
    assert normalize_cmore_data_type("float32") == "Floating_PT_32"
    assert normalize_cmore_data_type("uint16") == "Unsigned_int_16"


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

    # EA9-only Do-more Symbolic (2511) must fail fast on EA7
    with pytest.raises(ValueError, match="EA9-only"):
        convert_domore_doc_csv_to_cmore_tags(domore_csv, protocol_id=2511)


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

    with pytest.raises(ValueError, match="requires a non-empty 'tag_name'"):
        generate_event_csv([{"event_name": "BAD_EVT"}])


def test_screen_layout_planner_and_portrait_rejection() -> None:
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
    assert plan["orientation"] == "Landscape"
    assert plan["placed_count"] == 4
    assert plan["overflow_count"] == 0

    with pytest.raises(ValueError, match="Landscape-only"):
        generate_screen_layout_plan("EA7-T8C", "Portrait Fail", [], portrait=True)


def test_knowledge_catalogs_ea7_completeness() -> None:
    assert len(CMORE_PANEL_MODELS) == 12
    assert "EA7-S6M" in CMORE_PANEL_MODELS
    assert "EA7-T8C" in CMORE_PANEL_MODELS
    assert "EA7-T10C" in CMORE_PANEL_MODELS
    assert "EA7-T15C" in CMORE_PANEL_MODELS
    assert len(CMORE_PROTOCOLS) == 28
    assert 2510 in CMORE_PROTOCOLS
    assert 409 in CMORE_PROTOCOLS
    assert len(CMORE_HMI_OBJECTS) == 51
    assert "Calendar" in CMORE_HMI_OBJECTS
    assert "Print Screen" not in CMORE_HMI_OBJECTS
    assert "Call Ladder" not in CMORE_HMI_OBJECTS
    assert CMORE_MENU_COMMANDS["file.export.tag_database"] == 40371
    assert CMORE_MENU_COMMANDS["database.tag_name"] == 40397
    assert CMORE_MENU_COMMANDS["tool.tag_cross_reference"] == 40396
    assert CMORE_MENU_COMMANDS["tool.project_memory"] == 40443
    assert CMORE_MENU_COMMANDS["file.simulation"] == 40324
    assert len(search_hmi_objects("trend")) >= 2


def test_safety_interlocks_and_panel_information_readonly(tmp_path: Path) -> None:
    cfg = ServerConfig(
        backup_root=str(tmp_path / "backups"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
        require_live_panel_confirmation=True,
    )
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    # Read-only panel.information is allowed without confirm_live_panel
    info_res = ctrl.run_menu_command("panel.information", confirm_live_panel=False, wait_for_dialog_seconds=0)
    assert info_res["ok"] is True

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
async def test_mcp_server_registration_all_91_tools() -> None:
    server = create_server(uia_backend=MockUIABackend())
    tools = await server.list_tools()
    resources = await server.list_resources()
    prompts = await server.list_prompts()
    tool_names = {t.name for t in tools}

    assert len(tools) == 91
    for expected in (
        "cmore_discover_environment",
        "cmore_create_project",
        "cmore_configure_panel_manager",
        "cmore_manage_plc_devices",
        "cmore_configure_panel_network",
        "cmore_configure_passwords",
        "cmore_configure_languages",
        "cmore_configure_clock_and_protection",
        "cmore_configure_data_logging",
        "cmore_inspect_data_logging",
        "cmore_generate_event_xls",
        "cmore_parse_event_xls",
        "cmore_import_event_manager",
        "cmore_export_event_manager",
        "cmore_generate_message_xls",
        "cmore_parse_message_xls",
        "cmore_import_message_database",
        "cmore_export_message_database",
        "cmore_generate_address_book_xls",
        "cmore_parse_address_book_xls",
        "cmore_import_address_book",
        "cmore_export_address_book",
        "cmore_export_language_edit",
        "cmore_parse_language_xls",
        "cmore_update_language_xls",
        "cmore_import_language_edit",
        "cmore_generate_recipe_csv",
        "cmore_parse_recipe_csv",
        "cmore_import_recipe_sheet",
        "cmore_export_recipe_sheet",
        "cmore_manage_recipe_sheets",
        "cmore_convert_domore_tags",
        "cmore_convert_plc_tags",
        "cmore_convert_l5k_tags",
        "cmore_list_screens",
        "cmore_manage_screen",
        "cmore_place_objects_batch",
        "cmore_list_screen_objects",
        "cmore_inspect_screen_objects",
        "cmore_inspect_object_properties",
        "cmore_modify_screen_object",
        "cmore_arrange_screen_objects",
        "cmore_manage_libraries",
        "cmore_manage_tags",
        "cmore_inspect_cross_reference_and_flow",
        "cmore_get_project_diagnostics",
        "cmore_audit_project",
        "cmore_save_protected_project",
        "cmore_configure_custom_keypad",
        "cmore_simulator_control",
        "cmore_close_project",
    ):
        assert expected in tool_names

    # Verify typed Pydantic $defs schemas are exposed on list-taking tools
    place_tool = next(t for t in tools if t.name == "cmore_place_objects_batch")
    assert "$defs" in place_tool.inputSchema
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

    assert ctrl.get_state()["active_dialog"] is None
    launch_res = ctrl.launch(maximize=True)
    assert launch_res["maximized"] is True
    assert 100100 in backend.maximized_handles

    sel = ctrl.ui_action("select_combo", automation_id="1233", text="EA7-T8C")
    assert sel["result"]["selected"] is True
    tag = ctrl.ui_action("set_tag_combo", automation_id="1001", text="Motor_Start")
    assert tag["result"]["tag_name"] == "Motor_Start"

    sim_res = ctrl.launch_simulator()
    assert sim_res["ok"] is True
    assert sim_res["simulator_running"] is True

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

    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    backend.active_dialog = WindowInfo(pid=4242, handle=888, title="No Tag", class_name="THintWindow")
    ctrl = CmoreController(cfg, safety, backend=backend)
    assert ctrl.get_state()["active_dialog"] is None

    backend.active_dialog = None
    placed = ctrl.place_objects_batch(
        [{"object_type": "Numeric Entry", "x": 40, "y": 80, "tag_name": "V100"}],
        dry_run=False,
    )
    assert placed["ok"] is True
    assert placed["placed_count"] == 1
    assert any(c["type"] == "drag" for c in backend.clicks_log)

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
    assert r0["dropped_at"] == [555, 305]
    assert r0["resized_to"] == [148, 64]
    assert "tag_name:C0" in r0["configured_fields"]
    assert "off_text:OFF" in r0["configured_fields"]
    assert "on_text:ON" in r0["configured_fields"]


def test_v41_missing_dialog_fails_cleanly_and_compact_static_text(tmp_path: Path) -> None:
    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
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
    assert resolve_cmore_color_index("dos_blue") == 51
    assert resolve_cmore_color_index("#0000AA") == 51
    assert resolve_cmore_color_index("red") == 16
    assert resolve_cmore_color_index("button_grey") == 10
    assert resolve_cmore_color_index("green") == 32
    assert resolve_cmore_color_index("yellow") == 24
    assert resolve_cmore_color_index("tan") == 31
    assert resolve_cmore_color_index(127) == 127

    assert escape_pywinauto_keys("Vac\nPump\nCtrl-F7", multiline=True) == "Vac{ENTER}Pump{ENTER}Ctrl-F7"
    assert escape_pywinauto_keys("Vac\\nPump", multiline=True) == "Vac{ENTER}Pump"
    assert escape_pywinauto_keys("Vac\nPump", multiline=False) == "Vac{SPACE}Pump"

    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    eap = tmp_path / "demo_hmi.eap"
    eap.write_bytes(b"mock")
    lr = ctrl.launch(project_path=str(eap))
    assert lr["ok"] is True
    assert lr["already_open"] is True
    opr = ctrl.open_project(str(eap))
    assert opr["already_open"] is True
    assert (100100, 57601) not in backend.command_log

    clr = ctrl.clear_screen(screen_number=1)
    assert clr["ok"] is True
    assert (100100, 57642) in backend.command_log
    assert (100100, 40011) in backend.command_log

    grd = ctrl.set_grid_options(snap_to_grid=False, display_grid=False)
    assert grd["ok"] is True
    assert grd["snap_to_grid"] is False
    assert grd["display_grid"] is False

    backend.active_dialog = WindowInfo(pid=4242, handle=555, title="Screen", class_name="#32770")
    scfg = ctrl.configure_screen(screen_number=1, background_color="dos_blue", background_screen=9)
    assert scfg["ok"] is True
    assert "background_color_swatch:51" in scfg["actions"]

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


def test_v51_fail_fast_validation_aliases_bold_leading_zeros_and_ea9_object_guards(tmp_path: Path) -> None:
    assert resolve_hmi_object_type("numeric_entry") == "Numeric Entry"
    assert resolve_hmi_object_type("IndicatorLight") == "Indicator Light"
    assert resolve_hmi_object_type("rect") == "Rectangle"
    assert resolve_hmi_object_type("Calendar") == "Calendar"
    with pytest.raises(ValueError, match="Missing required 'object_type'"):
        resolve_hmi_object_type(None, index=0)
    with pytest.raises(ValueError, match="Unrecognized C-more object_type"):
        resolve_hmi_object_type("BogusWidget", index=2)
    with pytest.raises(ValueError, match="EA9-only"):
        resolve_hmi_object_type("QR", index=0)
    with pytest.raises(ValueError, match="Call Alarm Screen"):
        resolve_hmi_object_type("Alarm List", index=0)
    with pytest.raises(ValueError, match="disabled unimplemented stub"):
        resolve_hmi_object_type("Print Screen", index=0)

    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    with pytest.raises(ValueError, match="requires a non-empty 'tag_name'"):
        ctrl.place_objects_batch([{"object_type": "Numeric Entry", "x": 10, "y": 10}])
    assert len(backend.clicks_log) == 0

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
    assert res["placed_count"] == 3
    assert "on_back_color:16" in res["results"][2]["configured_fields"]


def test_v6_biff8_xls_recipe_and_plc_l5k_bridges(tmp_path: Path) -> None:
    # 1. Event Manager XLS (Simple & All) + Math rejection
    evt_simple = tmp_path / "events_simple.xls"
    ge_s = generate_event_xls(
        [{"event_name": "EV_HIGH_TEMP", "tag_name": "OVEN_TEMP", "data_type": "U16", "alarm_state": "OUTSIDE", "limit_min": 0, "limit_max": 450, "alarm_text": "Overtemp!", "back_color": "red"}],
        output_path=evt_simple,
        mode="simple",
    )
    assert ge_s["ok"] is True
    pe_s = parse_event_xls(evt_simple)
    assert pe_s["mode"] == "simple" and pe_s["count"] == 1
    assert pe_s["events"][0]["back_color"] == 16  # EA7 red swatch

    evt_all = tmp_path / "events_all.xls"
    ge_a = generate_event_xls(
        [
            {
                "event_name": "EV_MULTI",
                "tag_name": "C0",
                "actions": [
                    {"action_type": "Alarm", "text": "Fault Trip"},
                    {"action_type": "ScreenChange", "screen_change": 2},
                ],
            }
        ],
        output_path=evt_all,
        mode="all",
    )
    assert ge_a["ok"] is True
    pe_a = parse_event_xls(evt_all)
    assert pe_a["mode"] == "all" and pe_a["count"] == 1
    assert len(pe_a["events"][0]["actions"]) == 2

    with pytest.raises(ValueError, match="Math"):
        generate_event_xls(
            [{"event_name": "BAD_MATH", "tag_name": "C0", "actions": [{"action_type": "Math"}]}],
            output_path=tmp_path / "bad_math.xls",
            mode="all",
        )

    # 2. Message DB XLS
    msg_xls = tmp_path / "messages.xls"
    generate_message_xls([{"message_number": 1, "text": "Conveyor Ready", "String2": "Transportador Listo"}], output_path=msg_xls)
    pm = parse_message_xls(msg_xls)
    assert pm["count"] == 1
    assert pm["messages"][0]["String2"] == "Transportador Listo"

    # 3. Address Book XLS (Mail & FTP)
    mail_xls = tmp_path / "mail.xls"
    generate_address_book_xls([{"name": "Ops", "email": "ops@plant.local"}], output_path=mail_xls, book_type="mail")
    assert parse_address_book_xls(mail_xls)["book_type"] == "mail"

    ftp_xls = tmp_path / "ftp.xls"
    generate_address_book_xls([{"name": "NAS", "ip_address": "192.168.1.250", "username": "hmi"}], output_path=ftp_xls, book_type="ftp")
    assert parse_address_book_xls(ftp_xls)["book_type"] == "ftp"

    # 4. Native 12-column C-more 2.78 Language Edit XLS (Key1..Key3, Language1..Language9 — NO Key4)
    lang_xls = tmp_path / "lang_278.xls"
    _write_biff8_xls(
        lang_xls,
        "Lang",
        ["Key1", "Key2", "Key3"] + [f"Language{i}" for i in range(1, 10)],
        [["1 - Main Screen", "PushButton1", "OFF Text", "START", "", "", "", "", "", "", "", ""]],
    )
    pl = parse_language_xls(lang_xls)
    assert pl["has_key4"] is False and pl["count"] == 1
    upd = update_language_xls(
        lang_xls,
        translations=[{"Key1": "1 - Main Screen", "Key2": "PushButton1", "Key3": "OFF Text", "Language2": "INICIAR"}],
    )
    assert upd["updated_count"] == 1
    pl2 = parse_language_xls(lang_xls)
    assert pl2["rows"][0]["Language2"] == "INICIAR"

    # 5. UTF-16LE Recipe Sheet CSV
    rec_csv = tmp_path / "recipe1.csv"
    generate_recipe_csv(
        columns=[
            {"tag_name": "GRADE_NAME", "data_type": "ASCII_String", "string_length": 12},
            {"tag_name": "SET_TEMP", "data_type": "Unsigned_int_16"},
            {"tag_name": "LINE_SPEED", "data_type": "Floating_PT_32"},
        ],
        rows=[{"name": "ABS_Black", "values": {"GRADE_NAME": "ABS-BLK", "SET_TEMP": 410, "LINE_SPEED": 18.5}}],
        output_path=rec_csv,
    )
    pr = parse_recipe_csv(rec_csv)
    assert pr["column_count"] == 3 and pr["row_count"] == 1
    assert pr["rows"][0]["values"]["GRADE_NAME"] == "ABS-BLK"

    # 6. CLICK, Productivity & Rockwell L5K Tag Bridges
    click_csv = "Address,Nickname\nX001,Start_PB\nDS1,Part_Count\nDF1,Line_FPM\n"
    res_c107 = convert_plc_tags_to_cmore(click_csv, plc_family="click", protocol_id=107)
    assert res_c107["protocol_id"] == 107 and res_c107["converted_count"] == 3
    res_c211 = convert_plc_tags_to_cmore(click_csv, plc_family="click")
    by_c = {t["tag_name"]: t["address"] for t in res_c211["tags"]}
    assert by_c["Start_PB"] == "100001"
    assert by_c["Part_Count"] == "400001"
    with pytest.raises(ValueError, match="EA9-only"):
        convert_plc_tags_to_cmore(click_csv, plc_family="click", protocol_id=113)

    l5k_src = (
        "CONTROLLER DemoLogix (\n"
        "DATATYPE MotorUDT (FamilyType := NoFamily)\n"
        "  BOOL Run;\n"
        "  REAL SpeedRPM;\n"
        "END_DATATYPE\n"
        "TAG\n"
        "  MainMotor : MotorUDT;\n"
        "  BatchCounts : DINT[3];\n"
        "END_TAG\n"
        "END_CONTROLLER\n"
    )
    res_l5k = convert_l5k_tags_to_cmore(l5k_src, protocol_id=409)
    assert res_l5k["ok"] is True
    l5k_names = {t["tag_name"] for t in res_l5k["tags"]}
    assert "MainMotor_Run" in l5k_names
    assert "MainMotor_SpeedRPM" in l5k_names
    assert "BatchCounts_0" in l5k_names
    with pytest.raises(ValueError, match="EA9-only"):
        convert_l5k_tags_to_cmore(l5k_src, protocol_id=415)


def test_v6_controller_workflows_mock(tmp_path: Path) -> None:
    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    # Create project + reject EA9 panel / Portrait
    with pytest.raises(ValueError, match="EA9 Series"):
        ctrl.create_project("BadProj", str(tmp_path), panel_model="EA9-T10CL")
    with pytest.raises(ValueError, match="Landscape"):
        ctrl.create_project("BadProj", str(tmp_path), panel_model="EA7-T8C", orientation="Portrait")

    cp = ctrl.create_project("EA7_Demo", str(tmp_path), panel_model="EA7-T8C")
    assert cp["ok"] is True and cp["project_path"].endswith(".eap")

    # Setup & Logging (SD1 -> CF1 alias)
    dl = ctrl.configure_data_logging(alarm_save_to="SD1", add_header_row=True)
    assert dl["ok"] is True and dl["applied"]["alarm_save_to"] == "CF1"
    idl = ctrl.inspect_data_logging()
    assert idl["ok"] is True

    assert ctrl.configure_passwords(groups=[{"group": 1, "name": "Maint", "password": "1234"}])["ok"] is True
    assert ctrl.configure_languages(languages=[{"slot": 2, "name": "Spanish", "system_language": "Spanish (Mexico)"}])["ok"] is True
    assert ctrl.manage_plc_devices("add", device_name="DEV002", plc_protocol=211)["ok"] is True

    # Screen, Object Inspection, Arithmetic Distribute, EA9 Lock Guard, Tag CRUD, Cross-Ref & Audit
    assert ctrl.list_screens()["count"] == 2
    assert ctrl.manage_screen("new", screen_number=3, name="Trends")["ok"] is True
    insp = ctrl.inspect_screen_objects()
    assert insp["ok"] is True and insp["count"] == 2
    props = ctrl.inspect_object_properties("PushButton1")
    assert props["ok"] is True and props["properties"]["primary_tag"] == "C0"

    with pytest.raises(ValueError, match="EA9-only design-time"):
        ctrl.modify_screen_object("PushButton1", action="lock")

    assert ctrl.modify_screen_object("PushButton1", action="move", x=50, y=70)["ok"] is True
    assert ctrl.arrange_screen_objects("distribute_horizontally")["ok"] is True

    assert ctrl.manage_tags("add", tag_name="NEW_TAG", data_type="uint16")["ok"] is True
    assert ctrl.manage_tags("rename", tag_name="NEW_TAG", new_name="RENAMED_TAG")["ok"] is True
    assert ctrl.manage_tags("delete_unused")["ok"] is True

    xref = ctrl.inspect_cross_reference_and_flow()
    assert xref["ok"] is True and "C0" in xref["tag_cross_reference"]
    aud = ctrl.audit_project(check_geometry=True)
    assert aud["ok"] is True

    prot = ctrl.save_protected_project(str(tmp_path / "oem_copy.eap"))
    assert prot["ok"] is True and Path(prot["target_path"]).is_file()
    kp = ctrl.configure_custom_keypad("list")
    assert kp["ok"] is True and kp["count"] == 6

    # Simulator control & close_project
    ctrl.launch_simulator()
    assert ctrl.simulator_control("status")["running"] is True
    assert ctrl.simulator_control("set_tag", tag_name="C0", value="ON")["value"] == "ON"
    assert ctrl.simulator_control("stop")["ok"] is True
    assert ctrl.close_project(exit_app=True)["ok"] is True


def test_v61_zero_touch_interlocks_and_error_modal_recovery(tmp_path: Path) -> None:
    cfg = ServerConfig(
        backup_root=str(tmp_path / "b"),
        audit_log_path=str(tmp_path / "a.jsonl"),
        require_live_panel_confirmation=True,
    )
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    # Finding #7: file.read_from_panel must enforce confirm_live_panel=True
    with pytest.raises(SafetyViolationError, match="SAFETY INTERLOCK"):
        ctrl.run_menu_command("file.read_from_panel", confirm_live_panel=False)
    ok_read = ctrl.run_menu_command("file.read_from_panel", confirm_live_panel=True, wait_for_dialog_seconds=0)
    assert ok_read["ok"] is True
    assert (100100, 40445) in backend.command_log

    # Finding #1: _confirm_dialog_ok_and_wait_closed detects spawned #32770 Error TAG-002 and cancels cleanly
    orig_click = backend.click_control

    def _click_spawning_error(handle: int, spec):
        if handle == 777 and (spec.name or "").upper() == "OK":
            backend.active_dialog = WindowInfo(
                pid=4242,
                handle=999,
                title="Error TAG-002 : Tag Datatype does not match",
                class_name="#32770",
            )
            return {"clicked": True, "method": "mock", "name": "OK"}
        if handle == 999:
            backend.active_dialog = WindowInfo(
                pid=4242,
                handle=777,
                title="PLC <-> Panel",
                class_name="TfrmPLCPanel",
            )
            return {"clicked": True, "method": "mock", "name": spec.name or "OK"}
        return orig_click(handle, spec)

    backend.click_control = _click_spawning_error  # type: ignore[method-assign]
    backend.active_dialog = WindowInfo(pid=4242, handle=777, title="PLC <-> Panel", class_name="TfrmPLCPanel")
    bad_res = ctrl.configure_plc_to_panel(switch_screen_tag="BAD_DISC_TAG")
    assert bad_res["ok"] is False
    assert bad_res["dialog_closed"] is False
    assert "TAG-002" in bad_res["error"]
    assert ctrl.get_state()["active_dialog"] is None

    # Finding #4: configure_screen rename uses cid=1322 + 'Rename' button and Screen Option cid=1314 for description
    backend.click_control = orig_click  # type: ignore[method-assign]
    backend.active_dialog = WindowInfo(pid=4242, handle=601, title="Rename Screen", class_name="#32770")
    rn_res = ctrl.configure_screen(name="COMMON NAV BAR")
    assert rn_res["ok"] is True
    assert "renamed:COMMON NAV BAR" in rn_res["actions"]


def test_v62_patch1_hidpi_listview_scrollbar_and_security_keypad(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes
    import os

    uia = WindowsUIABackend()
    if uia._user32 is None:
        pytest.skip("Windows-only Win32 test")

    # 1A. Verify 250% HiDPI SysListView32 subitem center ignores 42px WS_VSCROLL in border math and clamps left of scrollbar
    monkeypatch.setattr(uia, "get_window_dpi_scale", lambda _h: 2.5)

    class _FakeUser32:
        def GetWindowRect(self, hwnd: int, rc_ptr) -> int:
            rc = ctypes.cast(rc_ptr, ctypes.POINTER(_RECT)).contents
            if hwnd == 5001:  # SysListView32: 5px left border + 800px client + 42px WS_VSCROLL + 5px right border = 852px
                rc.left, rc.top, rc.right, rc.bottom = 1000, 200, 1852, 700
            elif hwnd == 6001:  # EA7 #32770 'Enter Security Code': 200x200 logical client -> 500x500 physical client
                rc.left, rc.top, rc.right, rc.bottom = 1200, 400, 1716, 980
            return 1

        def GetClientRect(self, hwnd: int, rc_ptr) -> int:
            rc = ctypes.cast(rc_ptr, ctypes.POINTER(_RECT)).contents
            if hwnd == 5001:
                rc.left, rc.top, rc.right, rc.bottom = 0, 0, 320, 190
            elif hwnd == 6001:
                rc.left, rc.top, rc.right, rc.bottom = 0, 0, 200, 200
            return 1

        def GetWindowLongW(self, hwnd: int, idx: int) -> int:
            return 0x00000200 if idx == -20 else 0  # WS_EX_CLIENTEDGE

        def GetDlgItem(self, hwnd: int, cid: int) -> int:
            if hwnd == 200201 and cid == 1005:
                return 5001
            if hwnd == 200201 and cid == 1008:
                return 5008
            return 0  # GetDlgItem(6001, 1016) == 0 -> EA7 Keypad_Password.scr

        def EnumWindows(self, cb, lparam: int) -> int:
            if pw_visible[0]:
                cb(6001, lparam)
            return 1

        def IsWindowVisible(self, hwnd: int) -> int:
            if hwnd == 6001:
                return 1 if pw_visible[0] else 0
            return 1

        def GetWindowThreadProcessId(self, hwnd: int, pid_ptr) -> int:
            ctypes.cast(pid_ptr, ctypes.POINTER(ctypes.c_ulong)).contents.value = os.getpid()
            return 1

        def SetCursorPos(self, x: int, y: int) -> int:
            tapped_xy.append((x, y))
            return 1

        def mouse_event(self, flags: int, dx: int, dy: int, data: int, extra: int) -> None:
            if flags == 0x0004 and len(tapped_xy) == 6:  # After CL + '1'*4 + Enter LBUTTONUP
                pw_visible[0] = False

    pw_visible = [True]
    tapped_xy: list[tuple[int, int]] = []
    fake_u32 = _FakeUser32()
    monkeypatch.setattr(uia, "_user32", fake_u32)

    def _fake_send_msg(hwnd: int, msg: int, wp: int, lp: int | str, timeout_ms: int = 3000) -> int:
        if hwnd == 5001 and msg == uia.LVM_GETSUBITEMRECT and isinstance(lp, int) and lp:
            # Subitem 3 ('Value') sits right against the 320px logical right edge: [260..330, top=40..56]
            out = _RECT32(260, 40, 330, 56)
            ctypes.memmove(lp, ctypes.byref(out), ctypes.sizeof(out))
            return 1
        if hwnd == 5008 and msg == uia.LB_GETCOUNT:
            return 2
        if hwnd == 5008 and msg == 0x0188:
            return 0
        if hwnd == 5008 and msg == uia.LB_GETTEXTLEN:
            return 10
        if hwnd == 5008 and msg == uia.LB_GETTEXT and isinstance(lp, int):
            txt = "1 - Main" if wp == 0 else "2 - Secure"
            buf = ctypes.create_unicode_buffer(txt)
            ctypes.memmove(lp, buf, ctypes.sizeof(buf))
            return len(txt)
        return 0

    monkeypatch.setattr(uia, "_send_msg_timeout", _fake_send_msg)
    pt = uia.get_win32_listview_subitem_screen_center(5001, os.getpid(), 2, 3, ensure_visible=False)
    assert pt is not None
    # client_left = 1000 + 5 = 1005, client_right = 1805 (vertical scrollbar starts at 1805); cx MUST be <= 1791!
    assert pt[0] <= 1791
    # client_top = 200 + 5 = 205, cy_logical = (40 + 56) // 2 = 48 -> 205 + 48 * 2.5 = 325 (NOT +26 border drift!)
    assert pt[1] == 325

    # 1A-2. Verify set_tag never returns false-positive ok=True when value fails to update
    sim_disp = WindowInfo(pid=os.getpid(), handle=200200, title="C-more Simulation", class_name="EA-Run")
    sim_ctrl = WindowInfo(pid=os.getpid(), handle=200201, title="Simulation", class_name="#32770")
    monkeypatch.setattr(uia, "find_simulator_windows", lambda: {"display": sim_disp, "control": sim_ctrl})
    monkeypatch.setattr(uia, "tile_simulator_windows", lambda: {"ok": True})
    monkeypatch.setattr(uia, "bring_to_foreground", lambda _h: True)
    monkeypatch.setattr(uia, "click_screen", lambda *_a, **_kw: None)
    monkeypatch.setattr(uia, "_enum_child_hwnds", lambda _h: [])
    monkeypatch.setattr(uia, "_find_pid_top_hwnd", lambda *_a, **_kw: 0)
    monkeypatch.setattr(uia, "inspect_controls", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        uia,
        "read_win32_listview_table",
        lambda *_a, **_kw: [["ZONE1_TEMP", "INTERNAL", "Unsigned int 16", "0"]],
    )
    import pywinauto.keyboard as pwa_kb

    monkeypatch.setattr(pwa_kb, "send_keys", lambda *_a, **_kw: None)
    pw_visible[0] = False
    bad_set = uia.simulator_action("set_tag", tag_name="ZONE1_TEMP", value=365)
    assert bad_set["ok"] is False
    assert "error" in bad_set
    assert bad_set["before"]["value"] == "0"
    assert bad_set["after"]["value"] == "0"

    # 1B. Verify switch_screen reports password_prompt_open=True & enter_password taps EA7 Keypad_Password.scr client coords
    pw_visible[0] = True
    monkeypatch.setattr(
        uia,
        "_find_pid_top_hwnd",
        lambda _pid, **kw: (6001 if (pw_visible[0] and 6001 not in (kw.get("exclude_hwnds") or set())) else 0),
    )
    sw_blocked = uia.simulator_action("switch_screen", screen_number=2)
    assert sw_blocked["ok"] is False
    assert sw_blocked["password_prompt_open"] is True

    pw_res = uia.simulator_action("enter_password", pin="1111")
    assert pw_res["ok"] is True
    assert pw_res["unlocked"] is True
    assert pw_res["password_prompt_open"] is False
    assert pw_res["method"] == "ea7_security_keypad"
    # Client origin on 6001: border_x = (516 - 500)//2 = 8 -> origin_x = 1208, origin_y = 980 - 8 - 500 = 472
    # CL=(0.50,0.90)->(1458,922), '1'=(0.10,0.70)->(1258,822) x4, Enter=(0.80,0.70)->(1608,822) (NOT Cancel at y=922!)
    assert tapped_xy[0] == (1458, 922)
    assert tapped_xy[1:5] == [(1258, 822)] * 4
    assert tapped_xy[5] == (1608, 822)


def test_v62_patch2_thumbwheel_and_multistate_indicator_vcl(monkeypatch: pytest.MonkeyPatch) -> None:
    import pywinauto.keyboard as pwa_kb

    uia = WindowsUIABackend()
    if uia._user32 is None:
        pytest.skip("Windows-only Win32 test")

    monkeypatch.setattr(uia, "bring_to_foreground", lambda _h: True)
    clicked_pts: list[tuple[int, int]] = []
    monkeypatch.setattr(uia, "click_screen", lambda x, y, **_kw: clicked_pts.append((x, y)))
    typed_keys: list[str] = []
    monkeypatch.setattr(pwa_kb, "send_keys", lambda k, **_kw: typed_keys.append(k))
    monkeypatch.setattr(uia, "_find_pid_top_hwnd", lambda *_a, **_kw: 0)

    # --- 2A: Thumbwheel (cmbDataType Top=24 excluded; cmbTag Top=220 receives BELT_FPM) ---
    selected_combos: list[tuple[int, str]] = []
    monkeypatch.setattr(
        uia,
        "_select_combo_hwnd_text",
        lambda hwnd, txt: (selected_combos.append((hwnd, txt)) or 0) if (hwnd == 7102 and txt == "BELT_FPM") else -1,
    )
    monkeypatch.setattr(
        uia,
        "_window_info_from_hwnd",
        lambda h, **_kw: WindowInfo(
            pid=4242,
            handle=h,
            title="Thumbwheel",
            class_name="TfrmThumbwheel",
            rect={"left": 100, "top": 100, "right": 900, "bottom": 700},
        ),
    )
    tw_ctrls = [
        _HwndCtrl(7100, "TTabSheet", 0, "General", True, _RECT(300, 140, 880, 640)),
        _HwndCtrl(7103, "TLabeledEdit", 0, "4", True, _RECT(420, 180, 490, 210)),
        _HwndCtrl(7101, "TComboBox", 0, "Unsigned Decimal", True, _RECT(520, 180, 860, 210)),  # cmbDataType (wide!)
        _HwndCtrl(7102, "TComboBox", 0, "", True, _RECT(320, 480, 720, 510)),  # cmbTag below grpDisplaySetup
    ]
    monkeypatch.setattr(uia, "_enum_hwnd_controls", lambda _h, visible_only=True: list(tw_ctrls))
    monkeypatch.setattr(uia, "_read_combo_hwnd", lambda h: "Unsigned Decimal" if h == 7101 else "BELT_FPM")
    monkeypatch.setattr(uia, "_get_hwnd_text", lambda h: "3" if h == 7103 else "")
    monkeypatch.setattr(uia, "_list_vcl_tabs", lambda _h: [("General", 340, 125)])

    def _tw_send_msg(hwnd: int, msg: int, wp: int, lp: int | str, timeout_ms: int = 3000) -> int:
        if hwnd == 7101 and msg == uia.CB_FINDSTRINGEXACT and lp == "Unsigned Decimal":
            return 0
        if hwnd == 7102 and msg == uia.CB_FINDSTRINGEXACT and lp == "BELT_FPM":
            return 1
        return -1

    monkeypatch.setattr(uia, "_send_msg_timeout", _tw_send_msg)
    monkeypatch.setattr(uia._user32, "GetWindow", lambda _h, _cmd: 100100)

    tw_res = uia.configure_vcl_object_dialog(
        7000,
        {"object_type": "Thumbwheel", "tag_name": "BELT_FPM", "digits": 3, "simulate_off": False},
    )
    assert tw_res["ok"] is True
    assert (7102, "BELT_FPM") in selected_combos
    assert not any(h == 7101 and t == "BELT_FPM" for h, t in selected_combos)
    assert "tag_name:BELT_FPM" in tw_res["applied"]
    assert "digits:3" in tw_res["applied"]

    tw_read = uia.read_vcl_object_dialog(7000, include_tabs=False)
    assert tw_read["primary_tag"] == "BELT_FPM"

    # --- 2B: Multi-State Indicator ('Add New' + edtMsgNo + TTntRichEdit.UnicodeClass, never 'Set Attributes') ---
    clicked_pts.clear()
    typed_keys.clear()
    active_tab = ["General"]
    lv_count = [0]

    monkeypatch.setattr(
        uia,
        "_window_info_from_hwnd",
        lambda h, **_kw: WindowInfo(
            pid=4242,
            handle=h,
            title="Multi-State Text Indicator",
            class_name="TfrmMultiStateIndicator",
            rect={"left": 100, "top": 100, "right": 900, "bottom": 700},
        ),
    )
    monkeypatch.setattr(uia, "_switch_vcl_tab", lambda _h, nm: (active_tab.__setitem__(0, nm) or True))

    def _ms_ctrls(_h: int, visible_only: bool = True) -> list[_HwndCtrl]:
        if active_tab[0] == "General":
            return [
                _HwndCtrl(8100, "TTabSheet", 0, "General", True, _RECT(300, 140, 880, 640)),
                _HwndCtrl(8101, "TComboBox", 0, "", True, _RECT(320, 180, 700, 210)),
                _HwndCtrl(8102, "TRadioButton", 0, "Bit Number", True, _RECT(340, 260, 480, 285)),
                _HwndCtrl(8103, "TRadioButton", 0, "Message Number", True, _RECT(340, 295, 500, 320)),
            ]
        return [
            _HwndCtrl(8200, "TTabSheet", 0, "Message", True, _RECT(300, 140, 880, 640)),
            _HwndCtrl(8201, "TButton", 0, "Add New", True, _RECT(310, 180, 400, 210)),
            _HwndCtrl(8202, "TButton", 0, "Set Attributes", True, _RECT(600, 180, 700, 210)),
            _HwndCtrl(8203, "TButton", 0, "Change Attributes", True, _RECT(710, 180, 820, 210)),
            _HwndCtrl(8204, "TTntListView.UnicodeClass", 0, "", True, _RECT(310, 220, 620, 560)),
            _HwndCtrl(8205, "TEdit", 0, "1", True, _RECT(720, 230, 800, 255)),
            _HwndCtrl(8206, "TTntRichEdit.UnicodeClass", 0, "", True, _RECT(650, 270, 840, 400)),
        ]

    def _ms_click(x: int, y: int, **_kw) -> None:
        clicked_pts.append((x, y))
        if 310 <= x <= 400 and 180 <= y <= 210:  # btnIns 'Add New'
            lv_count[0] += 1
        assert not (600 <= x <= 820 and 180 <= y <= 210), "Must never click Set/Change Attributes sub-dialog buttons!"

    monkeypatch.setattr(uia, "_enum_hwnd_controls", _ms_ctrls)
    monkeypatch.setattr(uia, "click_screen", _ms_click)
    monkeypatch.setattr(
        uia,
        "_select_combo_hwnd_text",
        lambda hwnd, txt: 0 if (hwnd == 8101 and txt == "LINE_STATE") else -1,
    )
    last_edit_num = ["1"]

    def _ms_keys(k: str, **_kw) -> None:
        typed_keys.append(k)
        if k.endswith("{TAB}") and "^a{BACKSPACE}" in k:
            last_edit_num[0] = k.replace("^a{BACKSPACE}", "").replace("{TAB}", "")

    monkeypatch.setattr(pwa_kb, "send_keys", _ms_keys)
    monkeypatch.setattr(uia, "_get_hwnd_text", lambda h: last_edit_num[0] if h == 8205 else "MSG")
    monkeypatch.setattr(
        uia,
        "_send_msg_timeout",
        lambda hwnd, msg, wp, lp, timeout_ms=3000: (
            lv_count[0]
            if (hwnd == 8204 and msg == uia.LVM_GETITEMCOUNT)
            else (1 if (hwnd == 8103 and msg == uia.BM_GETCHECK) else -1)
        ),
    )

    ms_res = uia.configure_vcl_object_dialog(
        8000,
        {
            "object_type": "Multi-State Indicator",
            "tag_name": "LINE_STATE",
            "message_mode": "number",
            "states": [
                {"state": 1, "text": "1: IDLE"},
                {"state": 2, "text": "2: PREHEAT"},
                {"state": 3, "text": "3: CURE"},
            ],
            "simulate_off": False,
        },
    )
    assert ms_res["ok"] is True
    assert lv_count[0] == 3
    assert "message_mode:number" in ms_res["applied"]
    assert "state[1]:1: IDLE" in ms_res["applied"]
    assert "state[2]:2: PREHEAT" in ms_res["applied"]
    assert "state[3]:3: CURE" in ms_res["applied"]


def test_v62_patch3_diagnostics_tag_inventory_and_memory_breakdown(tmp_path: Path) -> None:
    # Verify [No., Item, Size] rows are parsed without off-by-1 column shift
    rows_ea7 = [
        ["1", "Setup", "2,056,699", "", ""],
        ["2", "Database", "12,684", "", ""],
        ["3", "Screen", "84,512", "10,485,760", ""],
    ]
    parsed = CmoreController._parse_project_memory_rows(rows_ea7)
    assert parsed[0] == {"index": 1, "item": "Setup", "size": "2,056,699"}
    assert parsed[1] == {"index": 2, "item": "Database", "size": "12,684"}
    assert parsed[2] == {"index": 3, "item": "Screen", "size": "84,512", "limit": "10,485,760"}

    # Legacy 3-column [Item, Size, Limit] rows remain supported
    legacy = CmoreController._parse_project_memory_rows([["Total", "2,153,895", "10,485,760"]])
    assert legacy == [{"item": "Total", "size": "2,153,895", "limit": "10,485,760"}]

    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    diag = ctrl.get_project_diagnostics(project_info=True, tag_counts=True, runtime_memory=True)
    assert diag["ok"] is True
    assert "total_user_tags" in diag["tag_counts"]
    assert "used_user_tags" in diag["tag_counts"]
    assert "unused_user_tags" in diag["tag_counts"]
    assert diag["runtime_memory"]["breakdown"][0]["item"] == "Setup"


def test_v62_patch4_inspect_ui_and_ui_action_simulator_targets(tmp_path: Path) -> None:
    cfg = ServerConfig(backup_root=str(tmp_path / "b"), audit_log_path=str(tmp_path / "a.jsonl"))
    safety = SafetyManager(cfg)
    backend = MockUIABackend()
    ctrl = CmoreController(cfg, safety, backend=backend)

    # Before simulator launch, simulator targets return clean error instead of silently falling back to EA-PGM.exe
    not_running = ctrl.inspect_ui(target="simulator_tags")
    assert not_running["ok"] is False
    assert "not running" in not_running["error"].lower()
    act_not_running = ctrl.ui_action("send_keys", target="simulator", keys="{ENTER}")
    assert act_not_running["ok"] is False

    # Launch simulator and verify simulator, simulator_tags, and simulator_dialog resolve to EA-Run.exe windows
    ctrl.launch_simulator()
    insp_tags = ctrl.inspect_ui(target="simulator_tags")
    assert insp_tags["ok"] is True
    assert insp_tags["window"]["handle"] == 200201
    assert insp_tags["window"]["title"] == "Simulation"

    insp_disp = ctrl.inspect_ui(target="simulator")
    assert insp_disp["ok"] is True
    assert insp_disp["window"]["handle"] == 200200
    assert insp_disp["window"]["title"] == "C-more Simulation"

    act_sim = ctrl.ui_action("send_keys", target="simulator_tags", keys="{ENTER}")
    assert act_sim["ok"] is True
    assert act_sim["window_title"] == "Simulation"
    assert (200201, "{ENTER}") in backend.keys_log
