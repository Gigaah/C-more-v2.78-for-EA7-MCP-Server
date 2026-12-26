"""High-level controller orchestrating C-more Programming Software Ver 2.78 SP2 (V2.0)."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from .cmore_csv import parse_tag_csv, validate_tags
from .config import ServerConfig, discover_cmore_installation, is_process_elevated
from .knowledge import (
    CMORE_HMI_OBJECTS,
    CMORE_MENU_COMMANDS,
    TAG_REQUIRED_HMI_OBJECTS,
    resolve_cmore_color_index,
    resolve_hmi_object_type,
)
from .safety import SafetyManager
from .win_uia import (
    ControlSpec,
    ElevationMismatchError,
    UIABackend,
    UIAutomationError,
    WindowInfo,
    WindowsUIABackend,
)

# Matches: "C-more Programming Software (Ver2.78+SP2) - [sample_alarms_events.eap - #1 Alarms and Events]"
_TITLE_RE = re.compile(
    r"C-more Programming Software\s*\((?P<version>[^)]+)\)(?:\s*-\s*\[(?P<project>[^\]]+?)(?:\s*-\s*#(?P<screen_num>\d+)\s*(?P<screen_name>[^\]]*))?\])?",
    re.IGNORECASE,
)

LIVE_PANEL_COMMANDS: set[str] = {
    "file.project_transfer",
    "file.read_from_panel",
    "panel.display_screen",
    "panel.reboot",
    "panel.adjust_clock",
    "panel.memory_clear",
    "panel.data_maintenance",
    "panel.update_firmware",
}


def parse_cmore_window_title(title: str) -> dict[str, Any]:
    """Extract software version, project name, active screen number, and screen name from EA-PGM title."""
    m = _TITLE_RE.search(title or "")
    if not m:
        return {
            "raw_title": title,
            "version": None,
            "project_name": None,
            "screen_number": None,
            "screen_name": None,
        }
    snum = m.group("screen_num")
    return {
        "raw_title": title,
        "version": (m.group("version") or "").strip() or None,
        "project_name": (m.group("project") or "").strip() or None,
        "screen_number": int(snum) if snum and snum.isdigit() else None,
        "screen_name": (m.group("screen_name") or "").strip() or None,
    }


class CmoreController:
    """Orchestrates EA-PGM.exe, EA-Run.exe Simulator, dialogs, batch placement, and CSV workflows."""

    def __init__(
        self,
        config: ServerConfig,
        safety: SafetyManager,
        *,
        backend: UIABackend | None = None,
    ) -> None:
        self.config = config
        self.safety = safety
        self.backend: UIABackend = backend or WindowsUIABackend(
            timeout_seconds=config.uia_timeout_seconds
        )

    def _require_main_window(self) -> WindowInfo:
        win = self.backend.find_cmore_window()
        if win is None:
            raise UIAutomationError(
                "C-more Programming Software (EA-PGM.exe) is not running. "
                "Call cmore_launch first."
            )
        mcp_elev = is_process_elevated()
        if win.elevated is True and mcp_elev is False:
            raise ElevationMismatchError(
                "UIPI elevation mismatch: EA-PGM.exe is running as Administrator while the "
                "MCP server is running as a standard user. Restart EA-PGM.exe unelevated."
            )
        return win

    def _wait_for_dialog(
        self,
        main: WindowInfo,
        timeout: float = 6.0,
        *,
        poll_interval: float = 0.05,
    ) -> WindowInfo | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            dlg = self.backend.get_active_dialog(main.handle, main.pid)
            if dlg is not None:
                return dlg
            time.sleep(poll_interval)
        return None

    def _dismiss_dialogs(self, main: WindowInfo, *, max_rounds: int = 4) -> list[str]:
        """Dismiss completion/info popups (OK/Yes) and close residual export/import dialogs cleanly."""
        dismissed: list[str] = []
        for _ in range(max_rounds):
            dlg = self.backend.get_active_dialog(main.handle, main.pid)
            if dlg is None:
                break
            title = dlg.title or dlg.class_name
            clicked = False
            for btn_name in ("OK", "Yes", "Close", "Cancel"):
                try:
                    self.backend.click_control(
                        dlg.handle, ControlSpec(name=btn_name, control_type="Button")
                    )
                    dismissed.append(f"{title}:{btn_name}")
                    clicked = True
                    break
                except Exception:
                    continue
            if not clicked:
                self.backend.close_window(dlg.handle)
                dismissed.append(f"{title}:WM_CLOSE")
            time.sleep(0.35)
        return dismissed

    # -------------------------------------------------------------------------
    # State & Lifecycle
    # -------------------------------------------------------------------------

    def get_state(self) -> dict[str, Any]:
        """Return live state of EA-PGM.exe, active project/screen, active modal dialog, and Simulator."""
        main = self.backend.find_cmore_window()
        sim = self.backend.find_simulator_window()
        if main is None:
            return {
                "running": False,
                "main_window": None,
                "parsed_title": None,
                "active_dialog": None,
                "simulator_running": sim is not None,
                "simulator_window": sim.to_dict() if sim else None,
            }
        dlg = self.backend.get_active_dialog(main.handle, main.pid)
        return {
            "running": True,
            "main_window": main.to_dict(),
            "parsed_title": parse_cmore_window_title(main.title),
            "active_dialog": dlg.to_dict() if dlg else None,
            "simulator_running": sim is not None,
            "simulator_window": sim.to_dict() if sim else None,
        }

    def launch(
        self,
        project_path: str | None = None,
        wait_seconds: float = 4.0,
        *,
        maximize: bool = True,
    ) -> dict[str, Any]:
        """Launch EA-PGM.exe (or reuse existing), skipping File->Open if project_path is already open."""
        existing = self.backend.find_cmore_window()
        if existing is not None:
            if maximize:
                self.backend.maximize_window(existing.handle)
            if project_path:
                # V5.0 Fix (Finding #5): Never re-open an already-open .eap (deadlocks EA-PGM at 2% Reading)!
                active_proj = (parse_cmore_window_title(existing.title).get("project_name") or "").strip().lower()
                req_name = Path(project_path).name.strip().lower()
                req_stem = Path(project_path).stem.strip().lower()
                if active_proj and active_proj in (req_name, req_stem):
                    return {
                        "ok": True,
                        "reused_existing": True,
                        "already_open": True,
                        "maximized": maximize,
                        "state": self.get_state(),
                    }
                return self.open_project(project_path)
            return {
                "ok": True,
                "reused_existing": True,
                "maximized": maximize,
                "state": self.get_state(),
            }

        inst = discover_cmore_installation(self.config)
        exe = self.config.ea_pgm_exe or inst.ea_pgm_exe
        if not exe:
            raise UIAutomationError("EA-PGM.exe not found. Set CMORE_EXE_PATH or install C-more v2.78 SP2.")

        args: list[str] = []
        if project_path:
            p = Path(project_path)
            if not p.is_file():
                raise FileNotFoundError(f"C-more project file not found: {project_path}")
            args.append(str(p))

        pid = self.backend.launch_process(exe, args=args, wait_seconds=wait_seconds)
        win = self.backend.find_cmore_window()
        if win is not None and maximize:
            self.backend.maximize_window(win.handle)
            time.sleep(0.2)
        self.safety.record_audit("cmore_launch", target=project_path or exe, details={"pid": pid, "maximize": maximize})
        return {
            "ok": True,
            "reused_existing": False,
            "pid": pid,
            "exe": exe,
            "project_path": project_path,
            "maximized": maximize,
            "state": self.get_state(),
        }

    def launch_simulator(self, project_path: str | None = None, *, timeout: float = 10.0) -> dict[str, Any]:
        """Start C-more Project Simulator, automatically confirming the 'Simulate' dialog and waiting for EA-Run.exe."""
        main = self.backend.find_cmore_window()
        if main is not None and not project_path:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.simulation"])
            # Finding #9: Automatically click OK on the #32770 "Simulate" confirmation dialog
            dlg = self._wait_for_dialog(main, timeout=3.5)
            confirmed_dialog: str | None = None
            if dlg is not None and ("simulate" in dlg.title.lower() or dlg.class_name == "#32770"):
                confirmed_dialog = dlg.title
                clicked_sim = False
                for btn_label in ("Start", "OK"):
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name=btn_label, control_type="Button"))
                        clicked_sim = True
                        break
                    except Exception:
                        continue
                if not clicked_sim:
                    self.backend.send_keys(dlg.handle, "{ENTER}")

            sim: WindowInfo | None = None
            deadline = time.time() + timeout
            while time.time() < deadline:
                sim = self.backend.find_simulator_window()
                if sim is not None:
                    break
                time.sleep(0.35)

            self.safety.record_audit("cmore_launch_simulator", target="EA-Run.exe (via IDE)")
            return {
                "ok": sim is not None,
                "method": "menu_command",
                "confirmed_dialog": confirmed_dialog,
                "simulator_running": sim is not None,
                "simulator_window": sim.to_dict() if sim else None,
            }

        inst = discover_cmore_installation(self.config)
        sim_exe = self.config.ea_run_exe or inst.ea_run_exe
        if not sim_exe:
            raise UIAutomationError("EA-Run.exe (C-more Simulator) not found.")
        args = [str(project_path)] if project_path else []
        pid = self.backend.launch_process(sim_exe, args=args, wait_seconds=2.5)
        sim = self.backend.find_simulator_window()
        self.safety.record_audit("cmore_launch_simulator", target=project_path or sim_exe, details={"pid": pid})
        return {
            "ok": sim is not None,
            "method": "direct_launch",
            "pid": pid,
            "simulator_running": sim is not None,
            "simulator_window": sim.to_dict() if sim else None,
        }

    # -------------------------------------------------------------------------
    # Project Operations
    # -------------------------------------------------------------------------

    def new_project(self) -> dict[str, Any]:
        """Open the File -> Start Project wizard dialog."""
        main = self._require_main_window()
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.start_project"])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        self.safety.record_audit("cmore_new_project", target=main.title)
        return {
            "ok": True,
            "dialog": dlg.to_dict() if dlg else None,
            "note": "Use cmore_ui_action(action='select_combo') for HMI Type / PLC Protocol dropdowns.",
        }

    def open_project(self, project_path: str) -> dict[str, Any]:
        """Open an existing .eap project in the running EA-PGM.exe via File -> Open Project (with already-open guard)."""
        p = Path(project_path)
        if not p.is_file():
            raise FileNotFoundError(f"C-more project file not found: {project_path}")
        main = self._require_main_window()
        active_proj = (parse_cmore_window_title(main.title).get("project_name") or "").strip().lower()
        if active_proj and active_proj in (p.name.strip().lower(), p.stem.strip().lower()):
            return {"ok": True, "already_open": True, "state": self.get_state()}
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.open_project"])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Open Project dialog did not appear.")
        res = self.backend.complete_file_dialog(dlg.handle, str(p), mode="open")
        time.sleep(1.0)
        self.safety.record_audit("cmore_open_project", target=str(p))
        return {"ok": True, "dialog_result": res, "state": self.get_state()}

    def save_project(self, target_path: str | None = None) -> dict[str, Any]:
        """Save the active project (WM_COMMAND 40364) or Save Project As (40365) with Win11 Save As fix."""
        self.safety.check_write_allowed(
            "cmore_save_project", target=target_path or "active_project", is_live_panel_action=False
        )
        main = self._require_main_window()
        if target_path:
            backup = self.safety.backup_file(target_path, reason="pre_save_as")
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.save_project_as"])
            dlg = self._wait_for_dialog(main, timeout=5.0)
            if dlg is None:
                raise UIAutomationError("Save Project As dialog did not appear.")
            res = self.backend.complete_file_dialog(dlg.handle, str(target_path), mode="save")
            time.sleep(0.8)
            self.safety.record_audit("cmore_save_project_as", target=str(target_path))
            return {"ok": True, "backup_path": backup, "dialog_result": res, "state": self.get_state()}

        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.save_project"])
        time.sleep(0.8)
        self.safety.record_audit("cmore_save_project", target=main.title)
        return {"ok": True, "state": self.get_state()}

    # -------------------------------------------------------------------------
    # Tag Name Database Export / Import (Findings #5 & #6 fixed!)
    # -------------------------------------------------------------------------

    def export_tag_database(
        self,
        output_csv_path: str,
        *,
        with_internal: bool = True,
        with_unused: bool = False,
    ) -> dict[str, Any]:
        """Export Tag Name Database to CSV, then cleanly dismiss completion popup and TfrmExportTag."""
        main = self._require_main_window()
        out_path = Path(output_csv_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        stem = out_path.stem

        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.export.tag_database"])
        dlg = self._wait_for_dialog(main, timeout=6.0)
        if dlg is None:
            raise UIAutomationError("Export Tag Name Database dialog (TfrmExportTag) did not appear.")

        res = self.backend.complete_vcl_tag_export_dialog(
            dlg.handle,
            folder=str(out_path.parent),
            filename_stem=stem,
            fmt="CSV",
            with_internal=with_internal,
            with_unused=with_unused,
        )

        actual_file: Path | None = None
        deadline = time.time() + 8.0
        while time.time() < deadline:
            for cand in (out_path.parent / f"{stem}.CSV", out_path.parent / f"{stem}.csv"):
                if cand.is_file() and cand.stat().st_size > 0:
                    actual_file = cand
                    break
            if actual_file:
                break
            time.sleep(0.3)

        # Finding #6: Dismiss completion popup and close TfrmExportTag so EA-PGM returns to idle
        dismissed = self._dismiss_dialogs(main, max_rounds=4)

        tags = parse_tag_csv(actual_file) if actual_file else []
        self.safety.record_audit(
            "cmore_export_tag_database",
            target=str(actual_file or out_path),
            details={"tag_count": len(tags), "dismissed": dismissed},
        )
        return {
            "ok": actual_file is not None,
            "exported_path": str(actual_file) if actual_file else None,
            "tag_count": len(tags),
            "tags_preview": [t.to_dict() for t in tags[:25]],
            "dismissed_dialogs": dismissed,
            "dialog_result": res,
        }

    def import_tag_database(
        self,
        csv_path: str,
        *,
        device_name: str | None = None,
        validate_first: bool = True,
        auto_complete: bool = True,
    ) -> dict[str, Any]:
        """Validate a Tag CSV and atomically complete TfrmImportTagExcel via Browse + Device select + Import."""
        self.safety.check_write_allowed(
            "cmore_import_tag_database", target=csv_path, is_live_panel_action=False
        )
        p = Path(csv_path)
        if not p.is_file():
            raise FileNotFoundError(f"Tag CSV file not found: {csv_path}")

        validation_report: dict[str, Any] | None = None
        if validate_first:
            tags = parse_tag_csv(p)
            val = validate_tags(tags)
            validation_report = val.to_dict()
            if not val.valid:
                return {
                    "ok": False,
                    "error": "Tag CSV failed validation; import aborted before touching EA-PGM.exe.",
                    "validation": validation_report,
                }

        main = self._require_main_window()
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.import.tag_database"])
        dlg = self._wait_for_dialog(main, timeout=6.0)
        if dlg is None:
            raise UIAutomationError("Import Tag Name Database dialog (TfrmImportTagExcel) did not appear.")

        steps_done: list[str] = []
        if auto_complete:
            # Finding #5: Use Browse ("...") button so Delphi's OnChange/file-inspection handler fires!
            browse_clicked = False
            for btn_name in ("...", "Browse...", "Browse"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=btn_name, control_type="Button"))
                    browse_clicked = True
                    steps_done.append(f"clicked_browse:{btn_name}")
                    break
                except Exception:
                    continue

            if browse_clicked:
                time.sleep(0.5)
                file_dlg = self._wait_for_dialog(main, timeout=5.0)
                if file_dlg is not None and file_dlg.handle != dlg.handle:
                    self.backend.complete_file_dialog(file_dlg.handle, str(p), mode="open")
                    steps_done.append("completed_open_dialog")
                    time.sleep(0.6)

            if device_name:
                try:
                    self.backend.select_combo(
                        dlg.handle,
                        ControlSpec(control_type="ComboBox", found_index=0),
                        item_text=device_name,
                    )
                    steps_done.append(f"selected_device:{device_name}")
                except Exception as exc:
                    steps_done.append(f"device_select_warn:{exc}")

            # Click Import / OK button
            for btn_name in ("Import", "OK"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=btn_name, control_type="Button"))
                    steps_done.append(f"clicked_{btn_name.lower()}")
                    break
                except Exception:
                    continue

            time.sleep(1.0)
            # Check for error popup before dismissing completion modals
            post_dlg = self.backend.get_active_dialog(main.handle, main.pid)
            if post_dlg is not None and "error" in post_dlg.title.lower():
                err_title = post_dlg.title
                self._dismiss_dialogs(main, max_rounds=3)
                return {
                    "ok": False,
                    "error": f"C-more reported import error: {err_title}",
                    "csv_path": str(p),
                    "steps": steps_done,
                    "validation": validation_report,
                }
            dismissed = self._dismiss_dialogs(main, max_rounds=4)
            steps_done.extend([f"dismissed:{d}" for d in dismissed])

        self.safety.record_audit("cmore_import_tag_database", target=str(p), details={"steps": steps_done})
        return {
            "ok": True,
            "csv_path": str(p),
            "auto_completed": auto_complete,
            "steps": steps_done,
            "validation": validation_report,
            "state": self.get_state(),
        }

    # -------------------------------------------------------------------------
    # Screen Management & PLC <-> Panel (Findings #12 & #15)
    # -------------------------------------------------------------------------

    def _confirm_dialog_ok_and_wait_closed(self, main: WindowInfo, dlg_handle: int, timeout: float = 3.0) -> bool:
        """Click OK on a dialog and verify it actually closes (retries physical click / ENTER if needed)."""
        for attempt in range(3):
            cur = self.backend.get_active_dialog(main.handle, main.pid)
            if cur is None or cur.handle != dlg_handle:
                return True
            if attempt == 0:
                try:
                    self.backend.click_control(dlg_handle, ControlSpec(name="OK", control_type="Button"))
                except Exception:
                    self.backend.send_keys(dlg_handle, "{ENTER}")
            elif attempt == 1:
                try:
                    ctrls = self.backend.inspect_controls(dlg_handle, max_depth=3, max_controls=80, control_type_filter="Button")
                    ok_btn = next((c for c in ctrls if (c.get("name") or "").strip().lower() == "ok"), None)
                    if ok_btn:
                        self.backend.click_screen(int(ok_btn["center_x"]), int(ok_btn["center_y"]))
                    else:
                        self.backend.send_keys(dlg_handle, "{ENTER}")
                except Exception:
                    self.backend.send_keys(dlg_handle, "{ENTER}")
            else:
                self.backend.send_keys(dlg_handle, "{ENTER}")

            deadline = time.time() + (timeout / 3.0)
            while time.time() < deadline:
                time.sleep(0.2)
                cur2 = self.backend.get_active_dialog(main.handle, main.pid)
                if cur2 is None or cur2.handle != dlg_handle:
                    return True
        cur3 = self.backend.get_active_dialog(main.handle, main.pid)
        return cur3 is None or cur3.handle != dlg_handle

    def switch_screen(self, screen_number: int) -> dict[str, Any]:
        """Switch active HMI screen via Navigation (103) -> Screen List (122) -> SysListView32 (105) + LVM_ENSUREVISIBLE + double-click."""
        if screen_number < 1 or screen_number > 999:
            raise ValueError(f"screen_number must be 1..999 (got {screen_number}).")
        main = self._require_main_window()
        parsed = parse_cmore_window_title(main.title)
        if parsed.get("screen_number") == screen_number:
            return {"ok": True, "already_active": True, "screen_number": screen_number, "state": self.get_state()}

        # V4.1 Fix (Finding #3a): Close floating 'Property List' / 'Property' panes first so
        # Navigation (left=0..545) is never covered!
        closed_props = self.backend.close_floating_property_panes(main.handle, main.pid)

        # Finding #2: Direct depth=1 lookup of Navigation Pane (aid='103') -> SysListView32 (aid='105')
        top_children = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
        nav = next(
            (c for c in top_children if c.get("automation_id") == "103" or c.get("name") == "Navigation"),
            None,
        )
        if nav is None:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["view.window.navigation"])
            time.sleep(0.3)
            top_children = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
            nav = next(
                (c for c in top_children if c.get("automation_id") == "103" or c.get("name") == "Navigation"),
                None,
            )

        switched = False
        matched_item: dict[str, Any] | None = None
        if nav is not None and nav.get("handle"):
            nav_controls = self.backend.inspect_controls(int(nav["handle"]), max_depth=3, max_controls=60)
            lv = next(
                (
                    c
                    for c in nav_controls
                    if c.get("automation_id") == "105"
                    or (c.get("class_name") == "SysListView32" and c.get("control_type") == "List")
                ),
                None,
            )
            if lv is not None and lv.get("handle"):
                matched_item = self.backend.ensure_listview_item_visible(
                    int(lv["handle"]),
                    name_prefix=f"{screen_number} -",
                    index=screen_number - 1,
                )
                if matched_item is not None:
                    self.backend.bring_to_foreground(main.handle)
                    # Double-click activates the screen (single-click only highlights thumbnail!)
                    self.backend.click_screen(
                        int(matched_item["center_x"]),
                        int(matched_item["center_y"]),
                        double=True,
                    )
                    time.sleep(0.45)
                    switched = True

        new_state = self.get_state()
        new_num = (new_state.get("parsed_title") or {}).get("screen_number")
        self.safety.record_audit("cmore_switch_screen", target=f"#{screen_number}", details={"actual": new_num})
        return {
            "ok": (new_num == screen_number) or switched,
            "requested_screen": screen_number,
            "active_screen": new_num,
            "matched_item": matched_item,
            "closed_property_panes": closed_props,
            "state": new_state,
        }

    def set_grid_options(
        self,
        *,
        snap_to_grid: bool | None = None,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        """Idempotently set View -> Snap Objects to Grid (40194) and Display Grid (40193)."""
        main = self._require_main_window()
        res = self.backend.set_grid_options(
            main.handle,
            snap_to_grid=snap_to_grid,
            display_grid=display_grid,
        )
        self.safety.record_audit("cmore_set_grid_options", target="view.grid", details=res)
        return {"ok": True, **res}

    def clear_screen(self, screen_number: int | None = None) -> dict[str, Any]:
        """Wipe all objects from a screen cleanly (Select All + Delete) before rebuilding."""
        self.safety.check_write_allowed(
            "cmore_clear_screen", target=f"screen:{screen_number or 'active'}", is_live_panel_action=False
        )
        main = self._require_main_window()
        self.backend.close_floating_property_panes(main.handle, main.pid)
        if screen_number is not None:
            self.switch_screen(screen_number)

        top_children = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
        ws = next(
            (c for c in top_children if c.get("automation_id") == "59648" and c.get("class_name") == "MDIClient"),
            None,
        ) or next((c for c in top_children if c.get("class_name") == "MDIClient"), None)
        if ws is None:
            raise UIAutomationError("Could not locate Workspace (MDIClient 59648).")

        dpi_scale = self.backend.get_window_dpi_scale(main.handle)
        cx = int(round(int(ws["rect"]["left"]) + 80 * dpi_scale))
        cy = int(round(int(ws["rect"]["top"]) + 80 * dpi_scale))
        self.backend.bring_to_foreground(main.handle)
        self.backend.click_screen(cx, cy)
        time.sleep(0.15)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.select_all"])
        time.sleep(0.18)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.delete"])
        time.sleep(0.25)
        dismissed = self._dismiss_dialogs(main, max_rounds=2)

        self.safety.record_audit("cmore_clear_screen", target=f"screen:{screen_number or 'active'}")
        return {
            "ok": True,
            "screen_number": screen_number,
            "dismissed_dialogs": dismissed,
            "state": self.get_state(),
        }

    def configure_screen(
        self,
        *,
        screen_number: int | None = None,
        name: str | None = None,
        background_screen: int | None = None,
        background_color: int | str | None = None,
    ) -> dict[str, Any]:
        """Configure screen name, background color (TfrmColor swatch 0..127), and background screen ('View' tab)."""
        self.safety.check_write_allowed(
            "cmore_configure_screen", target=f"screen:{screen_number or 'active'}", is_live_panel_action=False
        )
        main = self._require_main_window()
        actions: list[str] = []

        if screen_number is not None:
            self.switch_screen(screen_number)
            actions.append(f"switched_to:{screen_number}")

        if name is not None:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.rename"])
            dlg = self._wait_for_dialog(main, timeout=4.0)
            if dlg is not None:
                try:
                    self.backend.set_control_text(dlg.handle, ControlSpec(control_type="Edit", found_index=0), name)
                    self._confirm_dialog_ok_and_wait_closed(main, dlg.handle)
                    actions.append(f"renamed:{name}")
                except Exception as exc:
                    actions.append(f"rename_warn:{exc}")
            time.sleep(0.25)

        bg_swatch = resolve_cmore_color_index(background_color)
        if background_screen is not None or bg_swatch is not None:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.option"])
            dlg = self._wait_for_dialog(main, timeout=4.0)
            if dlg is not None:
                # V5.0 Fix (Finding #3a): Set background_color on General tab via aid='1316' -> TfrmColor swatch!
                if bg_swatch is not None:
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name="General", control_type="TabItem"))
                        time.sleep(0.12)
                    except Exception:
                        pass
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(automation_id="1316"))
                        time.sleep(0.15)
                        if self.backend.pick_tfrm_color_swatch(main.handle, main.pid, bg_swatch):
                            actions.append(f"background_color_swatch:{bg_swatch}")
                        else:
                            actions.append("bg_color_warn:tfrm_color_not_found")
                    except Exception as exc:
                        actions.append(f"bg_color_warn:{exc}")

                # V5.0 Fix (Finding #3b): Set background_screen on 'View' tab (CheckBox aid='1291' + Edit aid='1311')!
                if background_screen is not None:
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name="View", control_type="TabItem"))
                        time.sleep(0.18)
                    except Exception:
                        pass
                    try:
                        # Ensure CheckBox aid='1291' ('Use Background Screen') is checked (never uncheck if already checked!)
                        ctrls = self.backend.inspect_controls(dlg.handle, max_depth=4, max_controls=80)
                        cb_1291 = next(
                            (
                                c
                                for c in ctrls
                                if c.get("automation_id") == "1291"
                                or "use background screen" in (c.get("name") or "").lower()
                            ),
                            None,
                        )
                        if cb_1291 is not None:
                            # Use Win32 BM_GETCHECK (0x00F0) when handle is available
                            checked = False
                            if cb_1291.get("handle") and hasattr(self.backend, "_send_msg_timeout"):
                                checked = bool(self.backend._send_msg_timeout(int(cb_1291["handle"]), 0x00F0, 0, 0))  # type: ignore[attr-defined]
                            if not checked:
                                self.backend.click_screen(int(cb_1291["center_x"]), int(cb_1291["center_y"]))
                                time.sleep(0.1)
                                actions.append("checked_use_background_screen:1291")
                    except Exception:
                        pass

                    try:
                        self.backend.set_control_text(
                            dlg.handle, ControlSpec(automation_id="1311", control_type="Edit"), str(int(background_screen))
                        )
                        actions.append(f"background_screen:{int(background_screen)}(aid=1311)")
                    except Exception:
                        try:
                            self.backend.set_control_text(
                                dlg.handle, ControlSpec(control_type="Edit", found_index=0), str(int(background_screen))
                            )
                            actions.append(f"background_screen:{int(background_screen)}(Edit0)")
                        except Exception as exc:
                            actions.append(f"bg_screen_warn:{exc}")

                closed = self._confirm_dialog_ok_and_wait_closed(main, dlg.handle)
                actions.append(f"screen_option_closed:{closed}")
            time.sleep(0.25)

            # Ensure Navigation Background Screen visibility CheckBox (aid='1189') is checked via physical click!
            if background_screen is not None:
                try:
                    top_c = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
                    nav = next((c for c in top_c if c.get("automation_id") == "103"), None)
                    if nav and nav.get("handle"):
                        nav_c = self.backend.inspect_controls(int(nav["handle"]), max_depth=4, max_controls=100)
                        cb_1189 = next((c for c in nav_c if c.get("automation_id") == "1189"), None)
                        if cb_1189 and cb_1189.get("handle") and hasattr(self.backend, "_send_msg_timeout"):
                            is_chk = bool(self.backend._send_msg_timeout(int(cb_1189["handle"]), 0x00F0, 0, 0))  # type: ignore[attr-defined]
                            if not is_chk:
                                self.backend.click_screen(int(cb_1189["center_x"]), int(cb_1189["center_y"]))
                                actions.append("enabled_nav_bg_preview:1189")
                except Exception:
                    pass

        self.safety.record_audit("cmore_configure_screen", target=str(screen_number or "active"), details={"actions": actions})
        return {"ok": True, "actions": actions, "state": self.get_state()}

    def configure_plc_to_panel(
        self,
        *,
        current_screen_tag: str | None = None,
        switch_screen_tag: str | None = None,
        backlight_tag: str | None = None,
        buzzer_tag: str | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> PLC <-> Panel (WM_COMMAND 40320) across both tabs and verify TfrmPLCPanel closes."""
        self.safety.check_write_allowed(
            "cmore_configure_plc_to_panel", target="setup.plc_to_panel", is_live_panel_action=False
        )
        main = self._require_main_window()
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.plc_to_panel"])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("PLC <-> Panel dialog did not appear.")

        applied: list[str] = []
        if current_screen_tag:
            try:
                self.backend.click_control(dlg.handle, ControlSpec(name_regex="Panel to PLC"))
                time.sleep(0.2)
            except Exception:
                pass
            try:
                self.backend.set_tag_combo(
                    dlg.handle, ControlSpec(control_type="ComboBox", found_index=0), current_screen_tag
                )
                applied.append(f"current_screen_tag={current_screen_tag}")
            except Exception as exc:
                applied.append(f"current_screen_tag_warn={exc}")

        if any((switch_screen_tag, backlight_tag, buzzer_tag)):
            try:
                self.backend.click_control(dlg.handle, ControlSpec(name_regex="PLC to Panel"))
                time.sleep(0.25)
            except Exception:
                pass
            for idx, (label, tag_val) in enumerate(
                [
                    ("switch_screen_tag", switch_screen_tag),
                    ("backlight_tag", backlight_tag),
                    ("buzzer_tag", buzzer_tag),
                ]
            ):
                if tag_val:
                    try:
                        self.backend.set_tag_combo(
                            dlg.handle, ControlSpec(control_type="ComboBox", found_index=idx), tag_val
                        )
                        applied.append(f"{label}={tag_val}")
                    except Exception as exc:
                        applied.append(f"{label}_warn={exc}")

        # Finding #3: Confirm OK actually closes TfrmPLCPanel!
        dialog_closed = self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)

        self.safety.record_audit(
            "cmore_configure_plc_to_panel",
            target="plc_to_panel",
            details={"applied": applied, "dialog_closed": dialog_closed},
        )
        return {"ok": True, "dialog_closed": dialog_closed, "applied": applied, "state": self.get_state()}

    # -------------------------------------------------------------------------
    # Batch Object Placement (Finding #11 — High-Leverage Feature!)
    # -------------------------------------------------------------------------

    def place_objects_batch(
        self,
        objects: list[dict[str, Any]],
        *,
        screen_number: int | None = None,
        dry_run: bool = False,
        disable_snap_to_grid: bool = True,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        """Place, style, and 1-pixel position/size multiple HMI objects via Parts List + Property List (40437)."""
        self.safety.check_write_allowed(
            "cmore_place_objects_batch",
            target=f"screen:{screen_number or 'active'}",
            is_live_panel_action=False,
        )
        if not objects:
            return {"ok": True, "placed_count": 0, "results": []}

        # V5.1 Fail-Fast Pre-GUI Validation + Ergonomic Aliases (type/tag/w/h/zero_fill/fg_color/bg_color):
        # Validate EVERY object dict in Python (<1 ms) before touching the GUI so typos or missing tags
        # never waste minutes opening dialogs!
        validated: list[dict[str, Any]] = []
        for idx, obj in enumerate(objects):
            if not isinstance(obj, dict):
                raise ValueError(f"Object[{idx}] must be a dict (got {type(obj).__name__}).")
            raw_otype = obj.get("object_type") if obj.get("object_type") is not None else obj.get("type")
            otype = resolve_hmi_object_type(raw_otype, index=idx)
            defaults = CMORE_HMI_OBJECTS.get(otype, {"default_w": 100, "default_h": 50})

            raw_w = obj.get("width") if obj.get("width") is not None else obj.get("w", defaults["default_w"])
            raw_h = obj.get("height") if obj.get("height") is not None else obj.get("h", defaults["default_h"])
            ow = int(raw_w)
            oh = int(raw_h)
            ox = int(obj.get("x", 20))
            oy = int(obj.get("y", 60))
            if ow <= 0 or oh <= 0:
                raise ValueError(f"Object[{idx}] ({otype!r}) width ({ow}) and height ({oh}) must be >= 1.")

            tag_val = obj.get("tag_name") if obj.get("tag_name") is not None else obj.get("tag")
            str_tag_val = obj.get("string_tag")
            if otype == "Dynamic Text":
                if not (str_tag_val or tag_val):
                    raise ValueError(
                        f"Object[{idx}] ('Dynamic Text') requires 'string_tag' or 'tag_name' (or alias 'tag') before GUI placement."
                    )
            elif otype in TAG_REQUIRED_HMI_OBJECTS:
                if tag_val is None or not str(tag_val).strip():
                    raise ValueError(
                        f"Object[{idx}] ({otype!r}) requires a non-empty 'tag_name' (or alias 'tag') before GUI placement."
                    )

            disp_frame = obj.get("display_frame")
            if otype.lower() == "static text" and disp_frame is None and oh <= 36:
                disp_frame = False

            raw_lz = obj.get("leading_zeros") if obj.get("leading_zeros") is not None else obj.get("zero_fill")
            raw_text_col = obj.get("text_color") if obj.get("text_color") is not None else obj.get("fg_color")
            raw_back_col = obj.get("back_color") if obj.get("back_color") is not None else obj.get("bg_color")
            raw_line_w = obj.get("line_width") if obj.get("line_width") is not None else obj.get("border_width")

            validated.append(
                {
                    "index": idx,
                    "object_type": otype,
                    "x": ox,
                    "y": oy,
                    "width": ow,
                    "height": oh,
                    "tag_name": str(tag_val).strip() if tag_val is not None and str(tag_val).strip() else None,
                    "string_tag": str(str_tag_val).strip() if str_tag_val is not None and str(str_tag_val).strip() else None,
                    "trigger_tag": obj.get("trigger_tag"),
                    "label": obj.get("label") if obj.get("label") is not None else obj.get("text"),
                    "off_text": obj.get("off_text"),
                    "on_text": obj.get("on_text"),
                    "target_screen": obj.get("target_screen"),
                    "mode": obj.get("mode"),
                    "total_digits": obj.get("total_digits") if obj.get("total_digits") is not None else obj.get("digits"),
                    "fractional_digits": obj.get("fractional_digits") if obj.get("fractional_digits") is not None else obj.get("decimals"),
                    "leading_zeros": bool(raw_lz) if raw_lz is not None else None,
                    "line_width": int(raw_line_w) if raw_line_w is not None else None,
                    "display_frame": disp_frame,
                    "transparent": obj.get("transparent"),
                    "font_size": obj.get("font_size"),
                    "bold": obj.get("bold"),
                    "alignment": obj.get("alignment"),
                    "simulate_off": obj.get("simulate_off", True),
                    "back_color": resolve_cmore_color_index(raw_back_col),
                    "fill_color": resolve_cmore_color_index(obj.get("fill_color")),
                    "text_color": resolve_cmore_color_index(raw_text_col),
                    "line_color": resolve_cmore_color_index(obj.get("line_color")),
                    "border_color": resolve_cmore_color_index(obj.get("border_color")),
                    "off_back_color": resolve_cmore_color_index(obj.get("off_back_color")),
                    "on_back_color": resolve_cmore_color_index(obj.get("on_back_color")),
                    "off_text_color": resolve_cmore_color_index(obj.get("off_text_color")),
                    "on_text_color": resolve_cmore_color_index(obj.get("on_text_color")),
                }
            )

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "screen_number": screen_number,
                "object_count": len(validated),
                "validated_objects": validated,
            }

        main = self._require_main_window()
        self.backend.close_floating_property_panes(main.handle, main.pid)
        if screen_number is not None:
            self.switch_screen(screen_number)

        # V5.0 Fix (Finding #1): Disable Snap-to-Grid (40194) idempotently so 1px layouts never snap to 10px!
        grid_state = self.backend.set_grid_options(
            main.handle,
            snap_to_grid=(False if disable_snap_to_grid else None),
            display_grid=display_grid,
        )

        top_children = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
        ws = next(
            (c for c in top_children if c.get("automation_id") == "59648" and c.get("class_name") == "MDIClient"),
            None,
        ) or next((c for c in top_children if c.get("class_name") == "MDIClient"), None)
        obj_list = next(
            (c for c in top_children if c.get("automation_id") == "5007" or c.get("name") == "Object List"),
            None,
        )
        parts_list = next(
            (c for c in top_children if c.get("automation_id") == "5008" or c.get("name") == "Parts List"),
            None,
        )
        if ws is None or obj_list is None:
            raise UIAutomationError(
                f"Could not locate depth=1 Workspace (MDIClient 59648) or Object List (5007) "
                f"among {len(top_children)} direct children."
            )

        ol_lv_handle = 0
        if obj_list.get("handle"):
            ol_children = self.backend.inspect_controls(int(obj_list["handle"]), max_depth=2, max_controls=40)
            ol_lv = next(
                (
                    c
                    for c in ol_children
                    if c.get("automation_id") == "104" or c.get("class_name") == "SysListView32"
                ),
                None,
            )
            if ol_lv and ol_lv.get("handle"):
                ol_lv_handle = int(ol_lv["handle"])

        pl_lv_handle = 0
        if parts_list and parts_list.get("handle"):
            pl_children = self.backend.inspect_controls(int(parts_list["handle"]), max_depth=2, max_controls=40)
            pl_lv = next(
                (
                    c
                    for c in pl_children
                    if c.get("automation_id") == "104" or c.get("class_name") == "SysListView32"
                ),
                None,
            )
            if pl_lv and pl_lv.get("handle"):
                pl_lv_handle = int(pl_lv["handle"])

        dpi_scale = self.backend.get_window_dpi_scale(main.handle)
        ws_rect = dict(ws["rect"])
        ws_left = int(ws_rect["left"])
        ws_top = int(ws_rect["top"])
        ol_cx = int(obj_list["center_x"])
        ol_cy = int(obj_list["center_y"])
        CANVAS_BORDER_LOGICAL_PX = 2

        def _force_close_stuck_dialogs() -> list[str]:
            """Cancel/close any stuck error modal or object property dialog so canvas returns to clean idle."""
            cleaned: list[str] = []
            for _ in range(4):
                d = self.backend.get_active_dialog(main.handle, main.pid)
                if d is None:
                    break
                label = d.title or d.class_name
                closed_one = False
                # For #32770 error popups click OK; for stuck VCL Tfrm* property dialogs click Cancel!
                btn_order = ("OK", "Close", "Cancel") if d.class_name == "#32770" else ("Cancel", "Close")
                for bname in btn_order:
                    try:
                        self.backend.click_control(d.handle, ControlSpec(name=bname, control_type="Button"))
                        cleaned.append(f"{label}:{bname}")
                        closed_one = True
                        break
                    except Exception:
                        continue
                if not closed_one:
                    self.backend.close_window(d.handle)
                    cleaned.append(f"{label}:WM_CLOSE")
                time.sleep(0.3)
            return cleaned

        results: list[dict[str, Any]] = []
        cached_otype: str | None = None
        cached_src_xy: tuple[int, int] | None = None
        cached_src_item: str = ""
        cached_drag_source: str = ""

        for item in validated:
            entry: dict[str, Any] = {
                "index": item["index"],
                "object_type": item["object_type"],
                "ok": False,
                "dpi_scale": dpi_scale,
            }
            try:
                # Pre-item guard (<1 ms via Win32 get_active_dialog): ensure no leftover dialog is open!
                if self.backend.get_active_dialog(main.handle, main.pid) is not None:
                    entry["pre_cleaned_dialogs"] = _force_close_stuck_dialogs()

                drop_x = int(round(ws_left + (CANVAS_BORDER_LOGICAL_PX + item["x"]) * dpi_scale))
                drop_y = int(round(ws_top + (CANVAS_BORDER_LOGICAL_PX + item["y"]) * dpi_scale))

                # V5.1 Speedup: Reuse Parts List[0] ('Default') coords directly when object_type == previous item!
                dlg: WindowInfo | None = None
                for drag_attempt in range(2):
                    self.backend.bring_to_foreground(main.handle)
                    src_x, src_y = ol_cx, ol_cy
                    if (
                        drag_attempt == 0
                        and cached_otype == item["object_type"]
                        and cached_src_xy is not None
                    ):
                        src_x, src_y = cached_src_xy
                        entry["source_item"] = cached_src_item
                        if cached_drag_source:
                            entry["drag_source"] = cached_drag_source
                    elif ol_lv_handle:
                        matched = self.backend.ensure_listview_item_visible(
                            ol_lv_handle, name=item["object_type"]
                        )
                        if matched is not None:
                            entry["source_item"] = matched["name"]
                            if pl_lv_handle:
                                self.backend.click_screen(int(matched["center_x"]), int(matched["center_y"]))
                                time.sleep(0.10)
                                part0 = self.backend.ensure_listview_item_visible(pl_lv_handle, index=0)
                                if part0 is not None:
                                    src_x, src_y = int(part0["center_x"]), int(part0["center_y"])
                                    entry["drag_source"] = f"PartsList[0]:{part0['name']}"
                                else:
                                    src_x, src_y = int(matched["center_x"]), int(matched["center_y"])
                            else:
                                src_x, src_y = int(matched["center_x"]), int(matched["center_y"])
                            cached_otype = item["object_type"]
                            cached_src_xy = (src_x, src_y)
                            cached_src_item = entry.get("source_item", "")
                            cached_drag_source = entry.get("drag_source", "")

                    self.backend.drag_drop_screen(src_x, src_y, drop_x, drop_y)
                    dlg = self._wait_for_dialog(main, timeout=1.8, poll_interval=0.03)
                    if dlg is not None:
                        break
                    cached_otype = None  # Force fresh Object List click on retry
                    time.sleep(0.12)

                if dlg is None:
                    entry["error"] = (
                        f"Property dialog did not open after dragging {item['object_type']!r} to ({drop_x}, {drop_y})."
                    )
                    results.append(entry)
                    continue

                prop_dlg_handle = dlg.handle
                cfg_res = self.backend.configure_vcl_object_dialog(prop_dlg_handle, item)
                entry["configured_fields"] = cfg_res.get("applied", [])

                # Click OK via <1ms Win32 HWND button click, then poll fast (25ms) for dialog closure or #32770 error!
                try:
                    self.backend.click_control(prop_dlg_handle, ControlSpec(name="OK", control_type="Button"))
                except Exception:
                    self.backend.send_keys(prop_dlg_handle, "{ENTER}")

                post_dlg: WindowInfo | None = None
                close_deadline = time.time() + 0.55
                while time.time() < close_deadline:
                    time.sleep(0.025)
                    post_dlg = self.backend.get_active_dialog(main.handle, main.pid)
                    if post_dlg is None:
                        break
                    if (
                        post_dlg.class_name == "#32770"
                        or "error" in (post_dlg.title or "").lower()
                        or post_dlg.handle != prop_dlg_handle
                    ):
                        break

                # If clicking OK opened 'Tag Name - Add' (TfrmTagDBAdd) for a new <INTERNAL> tag,
                # select matching DataType (for numeric/string objects), click 'Add', and confirm OK!
                if post_dlg is not None and (
                    post_dlg.class_name == "TfrmTagDBAdd"
                    or "tag name - add" in (post_dlg.title or "").lower()
                ):
                    is_num = any(
                        k in item["object_type"].lower()
                        for k in ("numeric", "meter", "thumbwheel", "slider", "increment")
                    )
                    is_str = item["object_type"] in ("Dynamic Text", "Text Entry")
                    if hasattr(self.backend, "_enum_hwnd_controls"):
                        want_dt = "ASCII" if is_str else "Unsigned int 16"
                        for tc in self.backend._enum_hwnd_controls(post_dlg.handle, visible_only=True):  # type: ignore[attr-defined]
                            if tc.class_name in ("TComboBox", "TTntComboBox.UnicodeClass") and tc.enabled:
                                if self.backend._send_msg_timeout(tc.hwnd, 0x014C, -1, "INTERNAL") >= 0:  # type: ignore[attr-defined]
                                    if self.backend._send_msg_timeout(tc.hwnd, 0x0147, 0, 0) < 0:  # type: ignore[attr-defined]
                                        self.backend._select_combo_hwnd_text(tc.hwnd, "INTERNAL")  # type: ignore[attr-defined]
                                elif (is_num or is_str) and self.backend._send_msg_timeout(tc.hwnd, 0x014C, -1, "Unsigned") >= 0:  # type: ignore[attr-defined]
                                    if self.backend._select_combo_hwnd_text(tc.hwnd, want_dt) < 0:  # type: ignore[attr-defined]
                                        self.backend._select_combo_hwnd_text(tc.hwnd, "Unsigned_int_16")  # type: ignore[attr-defined]
                    try:
                        self.backend.click_control(post_dlg.handle, ControlSpec(name="Add", control_type="Button"))
                        entry["configured_fields"].append("auto_added_internal_tag:True")
                    except Exception:
                        pass
                    time.sleep(0.10)
                    post_dlg = self.backend.get_active_dialog(main.handle, main.pid)
                    if post_dlg is not None and post_dlg.handle == prop_dlg_handle:
                        try:
                            self.backend.click_control(prop_dlg_handle, ControlSpec(name="OK", control_type="Button"))
                        except Exception:
                            self.backend.send_keys(prop_dlg_handle, "{ENTER}")
                        re_dl = time.time() + 0.45
                        while time.time() < re_dl:
                            time.sleep(0.025)
                            post_dlg = self.backend.get_active_dialog(main.handle, main.pid)
                            if post_dlg is None or post_dlg.handle != prop_dlg_handle:
                                break

                if post_dlg is not None and (
                    post_dlg.class_name == "#32770"
                    or "error" in (post_dlg.title or "").lower()
                    or post_dlg.handle != prop_dlg_handle
                ):
                    err_text = self.backend.read_dialog_message_text(post_dlg.handle) or post_dlg.title
                    cleaned = _force_close_stuck_dialogs()
                    entry["error"] = f"C-more validation error: {err_text}"
                    entry["cleaned_dialogs"] = cleaned
                    results.append(entry)
                    continue

                # Ensure the property dialog itself closed
                if post_dlg is not None and post_dlg.handle == prop_dlg_handle:
                    closed_ok = self._confirm_dialog_ok_and_wait_closed(main, prop_dlg_handle, timeout=1.5)
                    if not closed_ok:
                        after_err = self.backend.get_active_dialog(main.handle, main.pid)
                        err_text = (
                            self.backend.read_dialog_message_text(after_err.handle)
                            if after_err is not None
                            else "Property dialog remained open after OK"
                        )
                        cleaned = _force_close_stuck_dialogs()
                        entry["error"] = f"Object dialog did not close: {err_text}"
                        entry["cleaned_dialogs"] = cleaned
                        results.append(entry)
                        continue

                time.sleep(0.05)

                # V5.1 Closed-Loop 1-Pixel Geometry via Property List (40437, kept open across batch, Edit 5027 verified)!
                geom_res = self.backend.set_selected_object_geometry_via_property_list(
                    main.handle,
                    main.pid,
                    left=item["x"],
                    top=item["y"],
                    width=item["width"],
                    height=item["height"],
                )
                if geom_res.get("ok"):
                    entry["geometry"] = {
                        "x": item["x"],
                        "y": item["y"],
                        "width": item["width"],
                        "height": item["height"],
                    }
                    entry["resized_to"] = [item["width"], item["height"]]
                else:
                    entry["geometry_warn"] = geom_res.get("error")

                entry["ok"] = True
                entry["dropped_at"] = [drop_x, drop_y]
            except Exception as exc:
                _force_close_stuck_dialogs()
                entry["error"] = str(exc)
            results.append(entry)

        # Cleanly close Property List at the end of the batch so Navigation (0..545) is uncovered!
        self.backend.close_floating_property_panes(main.handle, main.pid)

        placed = sum(1 for r in results if r["ok"])
        self.safety.record_audit(
            "cmore_place_objects_batch",
            target=f"screen:{screen_number or 'active'}",
            details={"requested": len(validated), "placed": placed},
        )
        return {
            "ok": placed == len(validated),
            "requested_count": len(validated),
            "placed_count": placed,
            "grid_state": grid_state,
            "results": results,
        }

    # -------------------------------------------------------------------------
    # Menu Commands & Generic UI Inspection / Actions / Screenshots
    # -------------------------------------------------------------------------

    def run_menu_command(
        self,
        command: str | int,
        *,
        confirm_live_panel: bool = False,
        target: str | None = None,
        wait_for_dialog_seconds: float = 2.5,
    ) -> dict[str, Any]:
        """Dispatch any verified C-more v2.78 SP2 menu command by canonical name or Win32 ID."""
        if isinstance(command, int):
            cmd_id = command
            cmd_name = next((k for k, v in CMORE_MENU_COMMANDS.items() if v == cmd_id), f"id:{cmd_id}")
        else:
            key = command.strip().lower()
            if key not in CMORE_MENU_COMMANDS:
                raise ValueError(
                    f"Unknown C-more menu command {command!r}. "
                    "Call cmore_list_menu_commands or read cmore://knowledge/menu-commands."
                )
            cmd_name = key
            cmd_id = CMORE_MENU_COMMANDS[key]

        is_live = cmd_name in LIVE_PANEL_COMMANDS
        if is_live:
            self.safety.check_write_allowed(
                f"menu:{cmd_name}",
                target=target or self.config.default_panel_ip or "live_panel",
                confirm_live_panel=confirm_live_panel,
                is_live_panel_action=True,
            )

        main = self._require_main_window()
        posted = self.backend.post_menu_command(main.handle, cmd_id)
        dlg = self._wait_for_dialog(main, timeout=wait_for_dialog_seconds) if wait_for_dialog_seconds > 0 else None
        self.safety.record_audit(
            "cmore_menu_command",
            target=cmd_name,
            details={"command_id": cmd_id, "posted": posted, "live_panel": is_live},
        )
        return {
            "ok": posted,
            "command_name": cmd_name,
            "command_id": cmd_id,
            "active_dialog": dlg.to_dict() if dlg else None,
        }

    def inspect_ui(
        self,
        *,
        target: str = "auto",
        max_depth: int = 4,
        max_controls: int = 120,
        control_type: str | None = None,
    ) -> dict[str, Any]:
        """Inspect UIA controls of the active dialog (if any) or main EA-PGM.exe window."""
        main = self._require_main_window()
        dlg = self.backend.get_active_dialog(main.handle, main.pid)
        if target == "dialog" or (target == "auto" and dlg is not None):
            if dlg is None:
                return {"ok": False, "error": "No active modal dialog found.", "controls": []}
            win = dlg
        else:
            win = main
        controls = self.backend.inspect_controls(
            win.handle,
            max_depth=max_depth,
            max_controls=max_controls,
            control_type_filter=control_type,
        )
        return {
            "ok": True,
            "window": win.to_dict(),
            "control_count": len(controls),
            "controls": controls,
        }

    def ui_action(
        self,
        action: str,
        *,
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
        """Execute a UI action: click, set_text, select_combo, set_tag_combo, send_keys, click_xy, double_click_xy, right_click_xy, drag_drop."""
        main = self._require_main_window()
        dlg = self.backend.get_active_dialog(main.handle, main.pid)
        win = dlg if (target == "dialog" or (target == "auto" and dlg is not None)) else main
        if win is None:
            win = main

        act = action.strip().lower()
        spec = ControlSpec(
            name=name,
            name_regex=name_regex,
            automation_id=automation_id,
            control_type=control_type,
            class_name=class_name,
            found_index=found_index,
        )

        if act == "click":
            res = self.backend.click_control(win.handle, spec)
        elif act == "set_text":
            res = self.backend.set_control_text(win.handle, spec, text or "")
        elif act == "select_combo":
            res = self.backend.select_combo(win.handle, spec, item_text=text, index=index)
        elif act == "set_tag_combo":
            res = self.backend.set_tag_combo(win.handle, spec, text or "")
        elif act == "send_keys":
            self.backend.send_keys(win.handle, keys or text or "")
            res = {"sent_keys": keys or text or ""}
        elif act in ("click_xy", "double_click_xy", "right_click_xy"):
            if x is None or y is None:
                raise ValueError(f"{act} requires x and y physical screen coordinates.")
            self.backend.click_screen(
                x, y, double=(act == "double_click_xy"), right=(act == "right_click_xy")
            )
            res = {"action": act, "x": x, "y": y}
        elif act == "drag_drop":
            if None in (x, y, x2, y2):
                raise ValueError("drag_drop requires x, y, x2, y2 physical screen coordinates.")
            self.backend.drag_drop_screen(int(x), int(y), int(x2), int(y2))  # type: ignore[arg-type]
            res = {"action": "drag_drop", "from": [x, y], "to": [x2, y2]}
        else:
            raise ValueError(
                f"Unknown ui_action {action!r}. Supported: click, set_text, select_combo, "
                "set_tag_combo, send_keys, click_xy, double_click_xy, right_click_xy, drag_drop."
            )

        self.safety.record_audit("cmore_ui_action", target=win.title, details={"action": act})
        return {"ok": True, "window_title": win.title, "result": res}

    def screenshot(self, *, target: str = "main", output_path: str | None = None) -> bytes:
        """Capture unoccluded PNG screenshot of EA-PGM.exe, active dialog, Simulator, or full screen."""
        handle: int | None = None
        if target == "simulator":
            sim = self.backend.find_simulator_window()
            if sim:
                handle = sim.handle
        elif target == "dialog":
            main = self._require_main_window()
            dlg = self.backend.get_active_dialog(main.handle, main.pid)
            handle = dlg.handle if dlg else main.handle
        elif target == "main":
            main = self._require_main_window()
            handle = main.handle
        return self.backend.capture_screenshot(handle=handle, output_path=output_path)
