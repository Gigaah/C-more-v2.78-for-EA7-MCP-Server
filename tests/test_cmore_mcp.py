"""Comprehensive unit tests for C-more Programming Software Ver 2.78 SP2 (EA7 Series) MCP Server V6.1 (91 Tools)."""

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
