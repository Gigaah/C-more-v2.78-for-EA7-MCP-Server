"""Windows 11 MCP Server for AutomationDirect C-more Programming Software Ver 2.78 SP2."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP, Image

from .cmore_controller import CmoreController
from .cmore_csv import (
    convert_domore_doc_csv_to_cmore_tags,
    generate_event_csv,
    generate_message_csv,
    generate_screen_layout_plan,
    generate_tag_csv,
    parse_message_csv,
    parse_tag_csv,
    validate_tags,
)
from .config import ServerConfig, discover_cmore_installation, list_cmore_projects
from .knowledge import (
    CMORE_DATA_TYPES,
    CMORE_HMI_OBJECTS,
    CMORE_MENU_COMMANDS,
    CMORE_PANEL_MODELS,
    CMORE_PROTOCOLS,
    CMORE_SHORTCUTS,
    parse_device_ini,
    search_hmi_objects,
)
from .safety import SafetyManager
from .win_uia import UIABackend

# CRITICAL for MCP stdio transport: all logs MUST go to stderr, never stdout!
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("cmore_programmer_mcp")

SERVER_INSTRUCTIONS = """
You are connected to the C-more Programming Software Ver 2.78 SP2 MCP Server on Windows 11.

Core Workflows & Architecture (Verified on EA-PGM.exe Ver 2.78.2.0):
1. INSPECT FIRST: Call `cmore_discover_environment` and `cmore_get_state` to confirm EA-PGM.exe, EA-Run.exe Simulator, VirtualStore project paths, and UIPI elevation compatibility.
2. HYBRID CSV-FIRST + UIA WORKFLOW:
   - Prefer generating and validating Tag Name Database CSVs (`cmore_generate_tag_csv`, `cmore_validate_tags`) and Message/Event CSVs (`cmore_generate_message_csv`, `cmore_generate_event_csv`) offline before importing into C-more.
   - PLC-TO-HMI TAG BRIDGE: Use `cmore_convert_domore_tags` to convert Do-more Designer Element Documentation CSVs directly into C-more v2.78 SP2 Tag Name Database CSVs using Protocol 2510 (Do-more Ethernet), 2500 (Do-more Serial), or 211 (Modbus TCP).
   - C-more v2.78 SP2 exact Tag CSV header:
     `"ProtocolID","DeviceName","TagName","DataType","DataCount","Retentive","Address","ArrayStart","ArrayEnd"`
3. SCREEN LAYOUT & OBJECT AUTOMATION:
   - Use `cmore_plan_screen_layout` to compute non-overlapping, grid-aligned coordinates for any EA7 panel resolution (320x240 .. 1024x768).
   - Use verified Win32 menu commands (`cmore_run_menu_command`, `cmore_new_screen`, `cmore_open_database`, `cmore_open_setup`) instead of fragile menu-bar mouse clicks (immune to 250% HiDPI scaling).
   - Use `cmore_inspect_ui` + `cmore_ui_action` (including `drag_drop` from Object List to Workspace) and `cmore_screenshot` to configure dialogs and verify visual HMI layouts.
4. SIMULATION & LIVE PANEL SAFETY:
   - Always test projects in C-more Project Simulator (`cmore_launch_simulator` -> `EA-Run.exe`) before touching a physical HMI panel.
   - Live panel operations (`cmore_transfer_to_panel`, `cmore_read_from_panel`, `cmore_panel_command`) require `confirm_live_panel=True` after verifying operator and machine safety.
""".strip()


def create_server(
    config: ServerConfig | None = None,
    *,
    uia_backend: UIABackend | None = None,
    host: str = "127.0.0.1",
    port: int = 8766,
) -> FastMCP:
    """Create and wire the C-more Programming Software Ver 2.78 SP2 FastMCP server."""
    cfg = config or ServerConfig.from_env()
    safety = SafetyManager(cfg)
    controller = CmoreController(cfg, safety, backend=uia_backend)

    mcp = FastMCP(
        name="C-more Programming Software Ver 2.78 SP2",
        instructions=SERVER_INSTRUCTIONS,
        host=host,
        port=port,
        streamable_http_path="/mcp",
    )

    # =========================================================================
    # GROUP A: Environment, Workspace & Safety
    # =========================================================================

    @mcp.tool()
    def cmore_discover_environment() -> dict[str, Any]:
        """Discover C-more Ver 2.78 SP2 paths (EA-PGM.exe, EA-Run.exe, Driver INIs, VirtualStore) and safety status."""
        inst = discover_cmore_installation(cfg)
        return {
            "installation": inst.model_dump(),
            "safety": safety.get_status(),
            "config": {
                "target_version": cfg.target_version,
                "default_panel_ip": cfg.default_panel_ip,
                "default_plc_ip": cfg.default_plc_ip,
            },
        }

    @mcp.tool()
    def cmore_list_projects(extra_dirs: list[str] | None = None) -> dict[str, Any]:
        """List C-more .eap projects across Program Files, UAC VirtualStore, Documents, and optional extra_dirs."""
        projects = list_cmore_projects(cfg, extra_dirs=extra_dirs)
        return {"count": len(projects), "projects": projects}

    @mcp.tool()
    def cmore_get_safety_status() -> dict[str, Any]:
        """Get current industrial safety settings (read-only mode, live panel confirmation, backup/audit paths)."""
        return safety.get_status()

    @mcp.tool()
    def cmore_configure_safety(
        read_only_mode: bool | None = None,
        require_live_panel_confirmation: bool | None = None,
        auto_backup_before_write: bool | None = None,
    ) -> dict[str, Any]:
        """Update runtime safety guardrails for the C-more MCP server."""
        if read_only_mode is not None:
            safety.read_only_mode = read_only_mode
        if require_live_panel_confirmation is not None:
            safety.require_live_panel_confirmation = require_live_panel_confirmation
        if auto_backup_before_write is not None:
            safety.auto_backup_before_write = auto_backup_before_write
        safety.record_audit("cmore_configure_safety", details=safety.get_status())
        return safety.get_status()

    # =========================================================================
    # GROUP B: Offline Knowledge, CSV Tag/Message/Event Engines & Do-more Bridge
    # =========================================================================

    @mcp.tool()
    def cmore_lookup_panel_models(model: str = "") -> dict[str, Any]:
        """Look up C-more EA7 panel models, pixel resolutions, color depth, Ethernet/USB/serial specs."""
        if model:
            key = model.strip().upper()
            if key in CMORE_PANEL_MODELS:
                return {"model": key, **CMORE_PANEL_MODELS[key]}
            matches = {k: v for k, v in CMORE_PANEL_MODELS.items() if key in k}
            return {"query": model, "matches": matches}
        return {"count": len(CMORE_PANEL_MODELS), "models": CMORE_PANEL_MODELS}

    @mcp.tool()
    def cmore_lookup_protocols(include_device_ini: bool = False) -> dict[str, Any]:
        """List C-more v2.78 SP2 PLC protocols (Do-more Ethernet 2510, Do-more Serial 2500, Modbus TCP 211, etc.)."""
        out: dict[str, Any] = {"builtin_protocols": CMORE_PROTOCOLS}
        if include_device_ini:
            inst = discover_cmore_installation(cfg)
            if inst.device_ini:
                out["device_ini_path"] = inst.device_ini
                out["device_ini_protocols"] = parse_device_ini(inst.device_ini)
        return out

    @mcp.tool()
    def cmore_lookup_hmi_objects(query: str = "", category: str = "") -> dict[str, Any]:
        """Search the 52 C-more v2.78 SP2 HMI object types (Pushbutton, Numeric Display, Trend Graph, Alarm, etc.)."""
        matches = search_hmi_objects(query=query, category=category)
        return {"count": len(matches), "objects": matches}

    @mcp.tool()
    def cmore_parse_tag_csv(csv_text_or_path: str) -> dict[str, Any]:
        """Parse a C-more v2.78 SP2 Tag Name Database CSV (file path or raw CSV text) into structured records."""
        tags = parse_tag_csv(csv_text_or_path)
        return {"count": len(tags), "tags": [t.to_dict() for t in tags]}

    @mcp.tool()
    def cmore_generate_tag_csv(
        tags: list[dict[str, Any]],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate a validated C-more v2.78 SP2 Tag Name Database CSV (exact 9-column schema)."""
        val = validate_tags(tags)
        if output_path:
            safety.check_write_allowed("cmore_generate_tag_csv", target=output_path, is_live_panel_action=False)
            safety.backup_file(output_path, reason="pre_tag_csv")
        csv_text = generate_tag_csv(tags, output_path=output_path)
        return {
            "ok": val.valid,
            "output_path": output_path,
            "validation": val.to_dict(),
            "csv_text": csv_text if len(csv_text) <= 8000 else csv_text[:8000] + "\n...<truncated>",
        }

    @mcp.tool()
    def cmore_validate_tags(tags: list[dict[str, Any]]) -> dict[str, Any]:
        """Validate C-more Tag Name Database records (types, duplicates, protocol IDs, addresses, string lengths)."""
        return validate_tags(tags).to_dict()

    @mcp.tool()
    def cmore_convert_domore_tags(
        domore_csv_text_or_path: str,
        device_name: str = "DEV001",
        protocol_id: int = 2510,
        include_unnamed: bool = False,
        output_csv_path: str | None = None,
    ) -> dict[str, Any]:
        """PLC-to-HMI Bridge: Convert Do-more Designer Element Documentation CSV into a C-more v2.78 SP2 Tag CSV."""
        if output_csv_path:
            safety.check_write_allowed("cmore_convert_domore_tags", target=output_csv_path, is_live_panel_action=False)
            safety.backup_file(output_csv_path, reason="pre_domore_tag_bridge")
        return convert_domore_doc_csv_to_cmore_tags(
            domore_csv_text_or_path,
            device_name=device_name,
            protocol_id=protocol_id,
            include_unnamed=include_unnamed,
            output_csv_path=output_csv_path,
        )

    @mcp.tool()
    def cmore_generate_message_csv(
        messages: list[dict[str, Any]],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate a C-more Message Database CSV. Accepts 'message_text'/'MessageText'/'text' and 'message_number'/'number'/'id' keys."""
        if output_path:
            safety.check_write_allowed("cmore_generate_message_csv", target=output_path, is_live_panel_action=False)
            safety.backup_file(output_path, reason="pre_message_csv")
        warnings: list[str] = []
        csv_text = generate_message_csv(messages, output_path=output_path, warnings_out=warnings)
        return {
            "ok": True,
            "count": len(messages),
            "output_path": output_path,
            "warnings": warnings,
            "csv_text": csv_text,
        }

    @mcp.tool()
    def cmore_parse_message_csv(csv_text_or_path: str) -> dict[str, Any]:
        """Parse a C-more Message Database CSV into structured records."""
        records = parse_message_csv(csv_text_or_path)
        return {"count": len(records), "messages": [r.to_dict() for r in records]}

    @mcp.tool()
    def cmore_generate_event_csv(
        events: list[dict[str, Any]],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate a C-more Event Manager Database CSV (Alarms, Tag triggers, Screen changes, Sounds)."""
        if output_path:
            safety.check_write_allowed("cmore_generate_event_csv", target=output_path, is_live_panel_action=False)
            safety.backup_file(output_path, reason="pre_event_csv")
        csv_text = generate_event_csv(events, output_path=output_path)
        return {"ok": True, "count": len(events), "output_path": output_path, "csv_text": csv_text}

    @mcp.tool()
    def cmore_plan_screen_layout(
        panel_model: str,
        screen_name: str,
        objects: list[dict[str, Any]],
        header_height: int = 44,
        footer_height: int = 52,
        margin: int = 12,
        gap: int = 10,
        grid_snap: int = 4,
    ) -> dict[str, Any]:
        """Compute a clean, grid-aligned, non-overlapping HMI screen layout plan for any C-more EA7 panel."""
        return generate_screen_layout_plan(
            panel_model=panel_model,
            screen_name=screen_name,
            objects=objects,
            header_height=header_height,
            footer_height=footer_height,
            margin=margin,
            gap=gap,
            grid_snap=grid_snap,
        )

    # =========================================================================
    # GROUP C: C-more IDE Lifecycle, Project & Database UIA Automation
    # =========================================================================

    @mcp.tool()
    def cmore_get_state() -> dict[str, Any]:
        """Get live state of EA-PGM.exe (running, project name, active screen, active modal dialog, Simulator)."""
        return controller.get_state()

    @mcp.tool()
    def cmore_launch(
        project_path: str | None = None,
        wait_seconds: float = 4.0,
        maximize: bool = True,
    ) -> dict[str, Any]:
        """Launch C-more Programming Software Ver 2.78 SP2 (EA-PGM.exe), maximizing by default on 4K HiDPI displays."""
        return controller.launch(project_path=project_path, wait_seconds=wait_seconds, maximize=maximize)

    @mcp.tool()
    def cmore_new_project() -> dict[str, Any]:
        """Open File -> Start Project wizard in EA-PGM.exe."""
        return controller.new_project()

    @mcp.tool()
    def cmore_open_project(project_path: str) -> dict[str, Any]:
        """Open an existing .eap project file in the running EA-PGM.exe instance."""
        return controller.open_project(project_path)

    @mcp.tool()
    def cmore_save_project(target_path: str | None = None) -> dict[str, Any]:
        """Save the active C-more project (or Save Project As when target_path is provided)."""
        return controller.save_project(target_path=target_path)

    @mcp.tool()
    def cmore_export_tag_database(
        output_csv_path: str,
        with_internal: bool = True,
        with_unused: bool = False,
    ) -> dict[str, Any]:
        """Export the active C-more project's Tag Name Database to CSV (automates TfrmExportTag)."""
        return controller.export_tag_database(
            output_csv_path=output_csv_path,
            with_internal=with_internal,
            with_unused=with_unused,
        )

    @mcp.tool()
    def cmore_import_tag_database(
        csv_path: str,
        device_name: str | None = None,
        validate_first: bool = True,
        auto_complete: bool = True,
    ) -> dict[str, Any]:
        """Validate a Tag CSV and atomically import it via TfrmImportTagExcel (Browse -> Open -> Device -> Import)."""
        return controller.import_tag_database(
            csv_path=csv_path,
            device_name=device_name,
            validate_first=validate_first,
            auto_complete=auto_complete,
        )

    @mcp.tool()
    def cmore_new_screen() -> dict[str, Any]:
        """Open Screen -> New Screen dialog (WM_COMMAND 40173)."""
        return controller.run_menu_command("screen.new")

    @mcp.tool()
    def cmore_switch_screen(screen_number: int) -> dict[str, Any]:
        """Switch the active screen in EA-PGM.exe to screen_number (1..999)."""
        return controller.switch_screen(screen_number)

    @mcp.tool()
    def cmore_configure_screen(
        screen_number: int | None = None,
        name: str | None = None,
        background_screen: int | None = None,
        background_color: int | str | None = None,
    ) -> dict[str, Any]:
        """Configure screen name, background_color (TfrmColor swatch 0..127, hex, or 'dos_blue'/'black'), and background_screen ('View' tab)."""
        return controller.configure_screen(
            screen_number=screen_number,
            name=name,
            background_screen=background_screen,
            background_color=background_color,
        )

    @mcp.tool()
    def cmore_clear_screen(screen_number: int | None = None) -> dict[str, Any]:
        """Delete all objects on a screen cleanly (Select All + Delete) so the screen can be rebuilt from scratch."""
        return controller.clear_screen(screen_number=screen_number)

    @mcp.tool()
    def cmore_set_grid_options(
        snap_to_grid: bool | None = None,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        """Idempotently set View -> Snap Objects to Grid (40194) and Display Grid (40193) ON or OFF."""
        return controller.set_grid_options(snap_to_grid=snap_to_grid, display_grid=display_grid)

    @mcp.tool()
    def cmore_configure_plc_to_panel(
        current_screen_tag: str | None = None,
        switch_screen_tag: str | None = None,
        backlight_tag: str | None = None,
        buzzer_tag: str | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> PLC <-> Panel (WM_COMMAND 40320) across Panel-to-PLC and PLC-to-Panel tabs."""
        return controller.configure_plc_to_panel(
            current_screen_tag=current_screen_tag,
            switch_screen_tag=switch_screen_tag,
            backlight_tag=backlight_tag,
            buzzer_tag=buzzer_tag,
        )

    @mcp.tool()
    def cmore_place_objects_batch(
        objects: list[dict[str, Any]],
        screen_number: int | None = None,
        dry_run: bool = False,
        disable_snap_to_grid: bool = True,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        """Place, style (TfrmColor 0..127 swatches, multiline '\\n', font_size, bold via Font Format Setting, leading_zeros/zero_fill, line_width, alignment, Simulate=OFF), and closed-loop 1px position/size HMI objects (accepts type/tag/w/h aliases and fails fast pre-GUI on invalid object_type or missing tag_name)."""
        return controller.place_objects_batch(
            objects=objects,
            screen_number=screen_number,
            dry_run=dry_run,
            disable_snap_to_grid=disable_snap_to_grid,
            display_grid=display_grid,
        )

    @mcp.tool()
    def cmore_open_database(database: str = "tag_name") -> dict[str, Any]:
        """Open a C-more Database dialog: tag_name, message, event_manager, address_book, recipe, define_keypad."""
        key = f"database.{database.strip().lower()}"
        return controller.run_menu_command(key)

    @mcp.tool()
    def cmore_open_setup(dialog: str = "panel_manager") -> dict[str, Any]:
        """Open a C-more Setup dialog: panel_manager, plc_to_panel, touch_panel_network, configure_password, language, clock_source."""
        key = f"setup.{dialog.strip().lower()}"
        return controller.run_menu_command(key)

    @mcp.tool()
    def cmore_open_tool(tool: str = "tag_cross_reference") -> dict[str, Any]:
        """Open a C-more Tool dialog: tag_cross_reference, project_memory, screen_library, object_library, graphic_library, sound_library."""
        key = f"tool.{tool.strip().lower()}"
        return controller.run_menu_command(key)

    @mcp.tool()
    def cmore_run_menu_command(
        command: str,
        confirm_live_panel: bool = False,
        target: str | None = None,
    ) -> dict[str, Any]:
        """Execute any verified C-more v2.78 SP2 Win32 menu command by canonical name (see cmore://knowledge/menu-commands)."""
        return controller.run_menu_command(
            command,
            confirm_live_panel=confirm_live_panel,
            target=target,
        )

    @mcp.tool()
    def cmore_list_menu_commands(prefix: str = "") -> dict[str, Any]:
        """List all verified EA-PGM.exe Ver 2.78 SP2 Win32 WM_COMMAND names and IDs."""
        p = prefix.strip().lower()
        cmds = {k: v for k, v in CMORE_MENU_COMMANDS.items() if not p or k.startswith(p)}
        return {"count": len(cmds), "commands": cmds}

    # =========================================================================
    # GROUP D: Simulator, Live Panel (Safety-Gated) & Generic UIA/Screenshots
    # =========================================================================

    @mcp.tool()
    def cmore_launch_simulator(project_path: str | None = None) -> dict[str, Any]:
        """Launch C-more Project Simulator (EA-Run.exe) to test HMI screens safely before touching a physical panel."""
        return controller.launch_simulator(project_path=project_path)

    @mcp.tool()
    def cmore_transfer_to_panel(
        panel_ip: str | None = None,
        confirm_live_panel: bool = False,
    ) -> dict[str, Any]:
        """Open File -> Project Transfer (Send Project to Panel). Requires confirm_live_panel=True."""
        return controller.run_menu_command(
            "file.project_transfer",
            confirm_live_panel=confirm_live_panel,
            target=panel_ip or cfg.default_panel_ip or "live_panel",
        )

    @mcp.tool()
    def cmore_read_from_panel(
        panel_ip: str | None = None,
        confirm_live_panel: bool = False,
    ) -> dict[str, Any]:
        """Open File -> Read From Panel. Requires confirm_live_panel=True."""
        return controller.run_menu_command(
            "file.read_from_panel",
            confirm_live_panel=confirm_live_panel,
            target=panel_ip or cfg.default_panel_ip or "live_panel",
        )

    @mcp.tool()
    def cmore_panel_command(
        action: str,
        panel_ip: str | None = None,
        confirm_live_panel: bool = False,
    ) -> dict[str, Any]:
        """Execute a live Panel menu command (information, display_screen, reboot, adjust_clock, memory_clear, data_maintenance, update_firmware)."""
        key = f"panel.{action.strip().lower()}"
        return controller.run_menu_command(
            key,
            confirm_live_panel=confirm_live_panel,
            target=panel_ip or cfg.default_panel_ip or "live_panel",
        )

    @mcp.tool()
    def cmore_inspect_ui(
        target: str = "auto",
        max_depth: int = 4,
        max_controls: int = 120,
        control_type: str | None = None,
    ) -> dict[str, Any]:
        """Inspect UIA controls of the active C-more modal dialog or main EA-PGM.exe window (returns physical screen and relative coords)."""
        return controller.inspect_ui(
            target=target,
            max_depth=max_depth,
            max_controls=max_controls,
            control_type=control_type,
        )

    @mcp.tool()
    def cmore_ui_action(
        action: str,
        target: str = "auto",
        name: str | None = None,
        name_regex: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        class_name: str | None = None,
        found_index: int = 0,
        text: str | None = None,
        index: int | None = None,
        keys: str | None = None,
        x: int | None = None,
        y: int | None = None,
        x2: int | None = None,
        y2: int | None = None,
    ) -> dict[str, Any]:
        """Perform a UI action on C-more (click, set_text, select_combo, set_tag_combo, send_keys, click_xy, double_click_xy, right_click_xy, drag_drop)."""
        return controller.ui_action(
            action=action,
            target=target,
            name=name,
            name_regex=name_regex,
            automation_id=automation_id,
            control_type=control_type,
            class_name=class_name,
            found_index=found_index,
            text=text,
            index=index,
            keys=keys,
            x=x,
            y=y,
            x2=x2,
            y2=y2,
        )

    @mcp.tool()
    def cmore_screenshot(target: str = "main", output_path: str | None = None) -> Image:
        """Capture a PNG screenshot of EA-PGM.exe ('main'), active modal ('dialog'), 'simulator', or 'screen'."""
        png = controller.screenshot(target=target, output_path=output_path)
        return Image(data=png, format="png")

    # =========================================================================
    # MCP Resources
    # =========================================================================

    @mcp.resource("cmore://knowledge/panels")
    def resource_panels() -> str:
        """C-more EA7 panel models and resolutions."""
        return json.dumps(CMORE_PANEL_MODELS, indent=2)

    @mcp.resource("cmore://knowledge/protocols")
    def resource_protocols() -> str:
        """C-more v2.78 SP2 PLC protocols and data types."""
        return json.dumps(
            {"protocols": CMORE_PROTOCOLS, "data_types": CMORE_DATA_TYPES},
            indent=2,
        )

    @mcp.resource("cmore://knowledge/objects")
    def resource_objects() -> str:
        """52 C-more v2.78 SP2 HMI object types."""
        return json.dumps(CMORE_HMI_OBJECTS, indent=2)

    @mcp.resource("cmore://knowledge/menu-commands")
    def resource_menu_commands() -> str:
        """Verified Win32 WM_COMMAND IDs and keyboard shortcuts for EA-PGM.exe Ver 2.78 SP2."""
        return json.dumps(
            {"commands": CMORE_MENU_COMMANDS, "shortcuts": CMORE_SHORTCUTS},
            indent=2,
        )

    # =========================================================================
    # MCP Prompts
    # =========================================================================

    @mcp.prompt()
    def create_hmi_from_domore(
        panel_model: str = "EA7-T10C",
        plc_ip: str = "192.168.1.100",
        domore_doc_csv: str = "",
    ) -> str:
        """Guided workflow to bridge a Do-more BRX PLC project into a C-more v2.78 SP2 HMI project."""
        return (
            f"Build a C-more Ver 2.78 SP2 HMI project for panel {panel_model} connected to a Do-more/BRX PLC at {plc_ip}:\n"
            "1. Call `cmore_discover_environment` and `cmore_get_state`.\n"
            f"2. Convert the Do-more Element Documentation CSV ({domore_doc_csv or '<provide path>'}) using "
            "`cmore_convert_domore_tags` with protocol_id=2510 (Do-more Ethernet) and device_name='DEV001'.\n"
            "3. Launch EA-PGM.exe (`cmore_launch`), configure Panel Manager (`cmore_open_setup('panel_manager')`) "
            f"for Do-more Ethernet at {plc_ip}, and import the generated Tag CSV (`cmore_import_tag_database`).\n"
            f"4. Plan screens with `cmore_plan_screen_layout(panel_model='{panel_model}', ...)` and test in `cmore_launch_simulator`."
        )

    @mcp.prompt()
    def setup_alarms_and_events(alarm_tags: str = "Alarm_EStop, Alarm_OverTemp") -> str:
        """Guided workflow to generate Message & Event Manager CSVs for C-more alarms."""
        return (
            f"Configure C-more Ver 2.78 SP2 alarms for tags: {alarm_tags}.\n"
            "1. Generate numbered alarm messages with `cmore_generate_message_csv`.\n"
            "2. Generate Event Manager alarm triggers with `cmore_generate_event_csv`.\n"
            "3. Open Event Manager (`cmore_open_database('event_manager')`) or import via `cmore_run_menu_command('file.import.event_manager')`.\n"
            "4. Verify alarm banner and Alarm History screen in `cmore_launch_simulator`."
        )

    @mcp.prompt()
    def build_hmi_screen_layout(panel_model: str = "EA7-T8C", screen_name: str = "Main Overview") -> str:
        """Guided workflow to design a grid-aligned C-more HMI screen."""
        return (
            f"Design C-more HMI screen '{screen_name}' for {panel_model}:\n"
            f"1. Call `cmore_lookup_panel_models('{panel_model}')` and `cmore_lookup_hmi_objects()`.\n"
            "2. Call `cmore_plan_screen_layout` to calculate clean, non-overlapping object placements.\n"
            "3. Create the screen (`cmore_new_screen`) and verify visually with `cmore_screenshot`."
        )

    return mcp


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for cmore-programmer-mcp."""
    parser = argparse.ArgumentParser(
        description="C-more Programming Software Ver 2.78 SP2 MCP Server"
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host")
    parser.add_argument("--port", type=int, default=8766, help="HTTP bind port")
    args = parser.parse_args(argv)

    server = create_server(host=args.host, port=args.port)
    logger.info("Starting C-more Programming Software Ver 2.78 SP2 MCP Server (%s)", args.transport)
    server.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
