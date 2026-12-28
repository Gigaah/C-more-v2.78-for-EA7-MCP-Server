"""High-level controller orchestrating C-more Programming Software Ver 2.78 SP2 (EA7 Series, V6.2 — 91 Tools)."""

from __future__ import annotations

import re
import shutil
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Any

from .cmore_csv import parse_tag_csv, validate_tags
from .cmore_xls_recipe import (
    parse_address_book_xls,
    parse_event_xls,
    parse_language_xls,
    parse_message_xls,
    parse_recipe_csv,
)
from .config import ServerConfig, discover_cmore_installation, is_process_elevated
from .knowledge import (
    CMORE_HMI_OBJECTS,
    CMORE_MENU_COMMANDS,
    CMORE_PANEL_MODELS,
    CMORE_PROTOCOLS,
    EA9_ONLY_PROTOCOLS,
    LIVE_PANEL_MUTATION_COMMANDS,
    TAG_REQUIRED_HMI_OBJECTS,
    normalize_cmore_data_type,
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
    escape_pywinauto_keys,
)

# Matches: "C-more Programming Software (Ver2.78+SP2) - [sample_alarms_events.eap - #1 Alarms and Events]"
_TITLE_RE = re.compile(
    r"C-more Programming Software\s*\((?P<version>[^)]+)\)(?:\s*-\s*\[(?P<project>[^\]]+?)(?:\s*-\s*#(?P<screen_num>\d+)\s*(?P<screen_name>[^\]]*))?\])?",
    re.IGNORECASE,
)

LIVE_PANEL_COMMANDS: set[str] = set(LIVE_PANEL_MUTATION_COMMANDS)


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
    """Orchestrates EA-PGM.exe (Ver 2.78 SP2), EA-Run.exe Simulator, VCL/Win32 dialogs, batch placement, CSV, XLS & Recipes."""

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
        self._screen_objects_cache: dict[int, list[dict[str, Any]]] = {}
        self._last_dialog_error: str | None = None

    def _is_mock_backend(self) -> bool:
        return type(self.backend).__name__ == "MockUIABackend" or not getattr(self.backend, "_user32", None)

    def _require_main_window(self) -> WindowInfo:
        win = self.backend.find_cmore_window()
        if win is None:
            raise UIAutomationError(
                "C-more Programming Software Ver 2.78 SP2 (EA-PGM.exe) is not running. "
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

    def _dismiss_dialogs(self, main: WindowInfo, *, max_rounds: int = 5) -> list[str]:
        """Dismiss completion/info popups (OK/Yes) and close residual export/import dialogs cleanly."""
        dismissed: list[str] = []
        for _ in range(max_rounds):
            dlg = self.backend.get_active_dialog(main.handle, main.pid)
            if dlg is None:
                break
            title = dlg.title or dlg.class_name
            clicked = False
            for btn_name in ("OK", "&OK", "Yes", "&Yes", "Close", "&Close", "Cancel"):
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
            time.sleep(0.28)
        return dismissed

    def _ensure_screen_navigation_mode(self, main: WindowInfo) -> tuple[WindowInfo, bool]:
        """If Define Keypad mode (#10000+) is active, toggle Define Keypad (40403) off to restore normal Screen editing mode."""
        cur_num = parse_cmore_window_title(main.title).get("screen_number")
        if isinstance(cur_num, int) and cur_num >= 10000:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["database.define_keypad"])
            time.sleep(0.40)
            self._dismiss_dialogs(main, max_rounds=2)
            return (self._require_main_window(), True)
        return (main, False)

    # -------------------------------------------------------------------------
    # State & Lifecycle
    # -------------------------------------------------------------------------

    def get_state(self) -> dict[str, Any]:
        """Return live state of EA-PGM.exe, active .eap project/screen, active modal dialog, and EA-Run.exe Simulator."""
        main = self.backend.find_cmore_window()
        sim_wins = self.backend.find_simulator_windows()
        sim = sim_wins.get("display") or sim_wins.get("control")
        if main is None:
            return {
                "running": False,
                "main_window": None,
                "parsed_title": None,
                "active_dialog": None,
                "simulator_running": sim is not None,
                "simulator_window": sim.to_dict() if sim else None,
                "simulator_windows": {k: (v.to_dict() if v else None) for k, v in sim_wins.items()},
            }
        dlg = self.backend.get_active_dialog(main.handle, main.pid)
        return {
            "running": True,
            "main_window": main.to_dict(),
            "parsed_title": parse_cmore_window_title(main.title),
            "active_dialog": dlg.to_dict() if dlg else None,
            "simulator_running": sim is not None,
            "simulator_window": sim.to_dict() if sim else None,
            "simulator_windows": {k: (v.to_dict() if v else None) for k, v in sim_wins.items()},
        }

    def launch(
        self,
        project_path: str | None = None,
        wait_seconds: float = 4.0,
        *,
        maximize: bool = True,
    ) -> dict[str, Any]:
        """Launch EA-PGM.exe Ver 2.78 SP2 (or reuse existing), skipping File->Open if project_path is already open."""
        existing = self.backend.find_cmore_window()
        if existing is not None:
            if maximize:
                self.backend.maximize_window(existing.handle)
            if project_path:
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
        if win is None and not self._is_mock_backend():
            dl_launch = time.time() + max(4.0, float(wait_seconds))
            while time.time() < dl_launch:
                time.sleep(0.25)
                win = self.backend.find_cmore_window()
                if win is not None:
                    break
        if win is not None:
            if maximize:
                self.backend.maximize_window(win.handle)
                time.sleep(0.2)
            # Dismiss initial 'Start a Project' wizard if launched without a project_path and modal opened automatically
            if not project_path:
                dlg = self.backend.get_active_dialog(win.handle, win.pid)
                if dlg is not None and "start" in (dlg.title or "").lower():
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name="Cancel", control_type="Button"))
                        time.sleep(0.2)
                    except Exception:
                        pass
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
        """Start C-more Project Simulator (EA-Run.exe, 40324), auto-confirming 'Simulate' and tiling windows."""
        main = self.backend.find_cmore_window()
        if main is not None and not project_path:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.simulation"])
            dlg = self._wait_for_dialog(main, timeout=3.5)
            confirmed_dialog: str | None = None
            if dlg is not None and ("simulate" in dlg.title.lower() or dlg.class_name == "#32770"):
                confirmed_dialog = dlg.title
                clicked_sim = False
                for btn_label in ("Start", "OK", "Yes"):
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name=btn_label, control_type="Button"))
                        clicked_sim = True
                        break
                    except Exception:
                        continue
                if not clicked_sim:
                    self.backend.send_keys(dlg.handle, "{ENTER}")

            sim_wins: dict[str, WindowInfo | None] = {"display": None, "control": None}
            deadline = time.time() + timeout
            while time.time() < deadline:
                sim_wins = self.backend.find_simulator_windows()
                if sim_wins.get("display") is not None and (
                    sim_wins.get("control") is not None or self._is_mock_backend()
                ):
                    break
                time.sleep(0.25)

            sim = sim_wins.get("display") or sim_wins.get("control") or self.backend.find_simulator_window()
            tiled = self.backend.tile_simulator_windows() if sim is not None else {"ok": False}
            sim_wins = self.backend.find_simulator_windows()
            self.safety.record_audit("cmore_launch_simulator", target="EA-Run.exe (via IDE)")
            return {
                "ok": sim is not None,
                "method": "menu_command",
                "confirmed_dialog": confirmed_dialog,
                "tiled": tiled,
                "simulator_running": sim is not None,
                "simulator_window": sim.to_dict() if sim else None,
                "simulator_windows": {k: (v.to_dict() if v else None) for k, v in sim_wins.items()},
            }

        inst = discover_cmore_installation(self.config)
        sim_exe = self.config.ea_run_exe or inst.ea_run_exe
        if not sim_exe:
            raise UIAutomationError("EA-Run.exe (C-more Simulator) not found.")
        args = [str(project_path)] if project_path else []
        pid = self.backend.launch_process(sim_exe, args=args, wait_seconds=1.5)
        sim_wins = {"display": None, "control": None}
        dl_direct = time.time() + max(3.0, timeout)
        while time.time() < dl_direct:
            sim_wins = self.backend.find_simulator_windows()
            if sim_wins.get("display") is not None and (
                sim_wins.get("control") is not None or self._is_mock_backend()
            ):
                break
            time.sleep(0.25)
        sim = sim_wins.get("display") or sim_wins.get("control") or self.backend.find_simulator_window()
        tiled = self.backend.tile_simulator_windows() if sim is not None else {"ok": False}
        self.safety.record_audit("cmore_launch_simulator", target=project_path or sim_exe, details={"pid": pid})
        return {
            "ok": sim is not None,
            "method": "direct_launch",
            "pid": pid,
            "tiled": tiled,
            "simulator_running": sim is not None,
            "simulator_window": sim.to_dict() if sim else None,
            "simulator_windows": {k: (v.to_dict() if v else None) for k, v in sim_wins.items()},
        }

    def simulator_control(
        self,
        action: str = "status",
        *,
        tag_name: str | None = None,
        value: str | int | float | None = None,
        screen_number: int | None = None,
        x: int | None = None,
        y: int | None = None,
        pin: str | None = None,
    ) -> dict[str, Any]:
        """Interactively control live EA-Run.exe C-more 2.78 Simulator."""
        return self.backend.simulator_action(
            action,
            tag_name=tag_name,
            value=value,
            screen_number=screen_number,
            x=x,
            y=y,
            pin=pin,
        )

    # -------------------------------------------------------------------------
    # Project Operations (Create, Open, Save, Save Protected, Close/Exit, Import Data)
    # -------------------------------------------------------------------------

    def new_project(self) -> dict[str, Any]:
        """Open the File -> Start a Project wizard dialog (WM_COMMAND 40290)."""
        main = self._require_main_window()
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.start_project"])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        self.safety.record_audit("cmore_new_project", target=main.title)
        return {
            "ok": True,
            "dialog": dlg.to_dict() if dlg else None,
            "note": "Use cmore_create_project for atomic zero-touch .eap creation, or cmore_ui_action(action='select_combo').",
        }

    def create_project(
        self,
        project_name: str,
        save_dir: str,
        *,
        panel_model: str = "EA7-T8C",
        orientation: str = "Landscape (Default)",
        plc_protocol: str = "Do-more Ethernet",
        plc_ip: str | None = None,
        plc_port: int | None = None,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Atomically create and save a brand-new .eap project via Start a Project (40290) + optional Panel Manager PLC IP/port."""
        if "portrait" in (orientation or "").lower():
            raise ValueError(
                "C-more Ver 2.78 SP2 (EA7 Series) supports Landscape panel orientation only. "
                "Portrait orientation is an EA9-only feature."
            )
        model_key = panel_model.strip().upper()
        if model_key.startswith("EA9-"):
            raise ValueError(
                f"Panel model {panel_model!r} is an EA9 Series panel (C-more 6.8). "
                f"Valid EA7 models: {', '.join(sorted(CMORE_PANEL_MODELS))}."
            )
        if model_key not in CMORE_PANEL_MODELS:
            raise ValueError(
                f"Unknown EA7 panel model {panel_model!r}. Valid EA7 models: {', '.join(sorted(CMORE_PANEL_MODELS))}."
            )
        for ea9_pid, ea9_msg in EA9_ONLY_PROTOCOLS.items():
            if str(ea9_pid) == str(plc_protocol).strip() or "symbolic" in str(plc_protocol).lower() or "micro800" in str(plc_protocol).lower():
                raise ValueError(ea9_msg)

        clean_stem = Path(project_name).stem or "New_EA7_Project"
        out_dir = Path(save_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_eap = out_dir / f"{clean_stem}.eap"
        if not overwrite and out_eap.exists():
            raise FileExistsError(f"Target project already exists and overwrite=False: {out_eap}")

        self.safety.check_write_allowed("cmore_create_project", target=str(out_eap), is_live_panel_action=False)
        self.safety.backup_file(out_eap, reason="pre_create_project")

        if self.backend.find_cmore_window() is None:
            self.launch(wait_seconds=4.0, maximize=True)
        main = self._require_main_window()

        if self._is_mock_backend():
            out_eap.write_bytes(b"MOCK_EAP_PROJECT")
            if getattr(self.backend, "main_window", None) is not None:
                self.backend.main_window.title = f"C-more Programming Software (Ver2.78+SP2) - [{out_eap.name} - #1 Screen1]"  # type: ignore[union-attr]
            return {
                "ok": True,
                "project_path": str(out_eap),
                "panel_model": model_key,
                "plc_protocol": plc_protocol,
                "state": self.get_state(),
            }

        # Close any existing modal first
        self._dismiss_dialogs(main, max_rounds=2)
        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.start_project"])  # 40290

        steps: list[str] = []
        dlg = self._wait_for_dialog(main, timeout=5.0)
        # If an unsaved project was open, C-more asks "Save changes to ...?" -> click No
        if dlg is not None and dlg.class_name == "#32770" and "start" not in (dlg.title or "").lower():
            msg_low = (self.backend.read_dialog_message_text(dlg.handle) or "").lower()
            if "save" in msg_low:
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name="No", control_type="Button"))
                    steps.append("declined_previous_unsaved_changes")
                    time.sleep(0.4)
                    dlg = self._wait_for_dialog(main, timeout=5.0)
                except Exception:
                    pass

        if dlg is None:
            raise UIAutomationError("Start a Project wizard (40290) did not appear.")

        # Inspect controls in Start a Project wizard (Win32 #32770 Dlg 462 or VCL dialog)
        hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
        edits = sorted(
            [c for c in hctrls if c.enabled and ("edit" in c.class_name.lower())],
            key=lambda c: c.rect.top,
        )
        combos = sorted(
            [c for c in hctrls if c.enabled and ("combo" in c.class_name.lower())],
            key=lambda c: c.rect.top,
        )
        # In Dlg 462 ('Start a Project'): edits contain Project Name (and optional Path); combos contain Panel Type & PLC Protocol
        for ed in edits:
            cur_ed = (ed.text or "").strip()
            if "\\" not in cur_ed and ":" not in cur_ed:
                self.backend._set_vcl_edit_text(ed, clean_stem)  # type: ignore[attr-defined]
                steps.append(f"project_name:{clean_stem}")
                break

        # Resolve protocol display string if numeric protocol ID was given
        proto_needle = str(plc_protocol).strip()
        if proto_needle.isdigit() and int(proto_needle) in CMORE_PROTOCOLS:
            proto_needle = CMORE_PROTOCOLS[int(proto_needle)]["name"]
        elif "do-more ethernet" in proto_needle.lower():
            proto_needle = "AutomationDirect Do-more Ethernet"

        for cb in combos:
            if self.backend._send_msg_timeout(cb.hwnd, 0x014C, -1, "EA7-") >= 0:  # CB_FINDSTRING  # type: ignore[attr-defined]
                if self.backend._select_combo_hwnd_text(cb.hwnd, model_key) >= 0:  # type: ignore[attr-defined]
                    steps.append(f"panel_model:{model_key}")
            elif (
                self.backend._send_msg_timeout(cb.hwnd, 0x014C, -1, "AutomationDirect") >= 0  # type: ignore[attr-defined]
                or self.backend._send_msg_timeout(cb.hwnd, 0x014C, -1, "Modicon") >= 0  # type: ignore[attr-defined]
            ):
                if self.backend._select_combo_hwnd_text(cb.hwnd, proto_needle) >= 0:  # type: ignore[attr-defined]
                    steps.append(f"plc_protocol:{proto_needle}")
                elif self.backend._select_combo_hwnd_text(cb.hwnd, str(plc_protocol)) >= 0:  # type: ignore[attr-defined]
                    steps.append(f"plc_protocol:{plc_protocol}")

        self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=4.0)
        time.sleep(0.5)
        self._dismiss_dialogs(main, max_rounds=3)

        if plc_ip is not None or plc_port is not None:
            pm_res = self.configure_panel_manager(plc_ip=plc_ip, plc_port=plc_port)
            steps.append(f"panel_manager:{pm_res.get('ok')}")

        save_res = self.save_project(target_path=str(out_eap))
        self._screen_objects_cache = {1: []}
        steps.append(f"saved_as:{out_eap}")
        self.safety.record_audit("cmore_create_project", target=str(out_eap), details={"steps": steps})
        return {
            "ok": out_eap.is_file() or save_res.get("ok", False),
            "project_path": str(out_eap.resolve()),
            "panel_model": model_key,
            "plc_protocol": plc_protocol,
            "steps": steps,
            "state": self.get_state(),
        }

    def open_project(self, project_path: str) -> dict[str, Any]:
        """Open an existing .eap project in the running EA-PGM.exe via File -> Open Project (with already-open guard)."""
        p = Path(project_path)
        if not p.is_file():
            raise FileNotFoundError(f"C-more project file not found: {project_path}")
        if p.suffix.lower() == ".eap9":
            raise ValueError(
                f"Cannot open EA9 project {p.name!r} (.eap9) in C-more Ver 2.78 SP2 (EA7). "
                "Use the C-more EA9 v6.8 MCP Server for .eap9 projects."
            )
        main = self._require_main_window()
        active_proj = (parse_cmore_window_title(main.title).get("project_name") or "").strip().lower()
        if active_proj and active_proj in (p.name.strip().lower(), p.stem.strip().lower()):
            return {"ok": True, "already_open": True, "state": self.get_state()}
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.open_project"])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Open Project dialog did not appear.")
        # Handle "Save changes to current project?" prompt if one appeared before #32770 Open
        if "open" not in (dlg.title or "").lower() and "save" in (self.backend.read_dialog_message_text(dlg.handle) or "").lower():
            try:
                self.backend.click_control(dlg.handle, ControlSpec(name="No", control_type="Button"))
                time.sleep(0.4)
                dlg = self._wait_for_dialog(main, timeout=5.0)
            except Exception:
                pass
        if dlg is None:
            raise UIAutomationError("Open Project file dialog did not appear.")
        res = self.backend.complete_file_dialog(dlg.handle, str(p.resolve()), mode="open")
        time.sleep(1.0)
        self._dismiss_dialogs(main, max_rounds=2)
        self._screen_objects_cache.clear()
        self.safety.record_audit("cmore_open_project", target=str(p))
        return {"ok": True, "dialog_result": res, "state": self.get_state()}

    def save_project(self, target_path: str | None = None) -> dict[str, Any]:
        """Save the active .eap project (WM_COMMAND 40364) or Save Project As (40365)."""
        self.safety.check_write_allowed(
            "cmore_save_project", target=target_path or "active_project", is_live_panel_action=False
        )
        main = self._require_main_window()
        if target_path:
            out_p = Path(target_path)
            if not out_p.suffix:
                out_p = out_p.with_suffix(".eap")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            backup = self.safety.backup_file(out_p, reason="pre_save_as")
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.save_project_as"])
            dlg = self._wait_for_dialog(main, timeout=5.0)
            if dlg is None:
                if self._is_mock_backend():
                    out_p.write_bytes(b"MOCK_EAP")
                    return {"ok": True, "backup_path": backup, "target_path": str(out_p), "state": self.get_state()}
                raise UIAutomationError("Save Project As dialog did not appear.")
            res = self.backend.complete_file_dialog(dlg.handle, str(out_p.resolve()), mode="save")
            time.sleep(0.8)
            self._dismiss_dialogs(main, max_rounds=2)
            self.safety.record_audit("cmore_save_project_as", target=str(out_p))
            return {"ok": True, "backup_path": backup, "dialog_result": res, "state": self.get_state()}

        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.save_project"])
        time.sleep(0.6)
        self._dismiss_dialogs(main, max_rounds=2)
        self.safety.record_audit("cmore_save_project", target=main.title)
        return {"ok": True, "state": self.get_state()}

    def save_protected_project(
        self,
        target_path: str,
        *,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Save a read-only OEM deployment .eap copy via File -> Save Project As Protected Copy... (40292)."""
        self.safety.check_write_allowed("cmore_save_protected_project", target=target_path, is_live_panel_action=False)
        out_p = Path(target_path)
        if not out_p.suffix:
            out_p = out_p.with_suffix(".eap")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        backup = self.safety.backup_file(out_p, reason="pre_save_protected") if out_p.exists() else None

        main = self._require_main_window()
        main, _ = self._ensure_screen_navigation_mode(main)
        if self._is_mock_backend():
            if overwrite or not out_p.exists():
                out_p.write_bytes(b"MOCK_PROTECTED_EAP")
            return {
                "ok": True,
                "target_path": str(out_p.resolve()),
                "file_size_bytes": out_p.stat().st_size if out_p.exists() else 0,
                "backup_created": backup,
                "steps": ["mock_saved_protected"],
                "state": self.get_state(),
            }

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.save_project_protected"])  # 40292
        steps: list[str] = []
        warn_dlg = self._wait_for_dialog(main, timeout=4.0)
        if warn_dlg is None:
            raise UIAutomationError("Save Project As Protected Copy dialog (40292) did not appear.")

        save_dlg: WindowInfo | None = None
        if "save" in (warn_dlg.title or "").lower() and any(
            ch_cls.lower() == "edit" for _h, ch_cls, _c in self.backend._enum_child_hwnds(warn_dlg.handle)  # type: ignore[attr-defined]
        ):
            save_dlg = warn_dlg
        else:
            for ybn in ("&Yes", "Yes", "OK"):
                try:
                    self.backend.click_control(warn_dlg.handle, ControlSpec(name=ybn, control_type="Button"))
                    steps.append(f"confirmed_protected_warning:{ybn}")
                    break
                except Exception:
                    continue
            time.sleep(0.35)
            save_dlg = self._wait_for_dialog(main, timeout=5.0)

        if save_dlg is None:
            raise UIAutomationError("'Save Copy As' file dialog did not appear after confirming protected copy warning.")

        self.backend.complete_file_dialog(save_dlg.handle, str(out_p.resolve()), mode="save")
        steps.append(f"save_copy_as:{out_p.name}")

        dl = time.time() + 4.0
        while time.time() < dl:
            time.sleep(0.20)
            cur_d = self.backend.get_active_dialog(main.handle, main.pid)
            if cur_d is None:
                break
            if cur_d.handle == save_dlg.handle:
                continue
            choice_btns = ("&Yes", "Yes", "OK") if overwrite else ("&No", "No", "Cancel")
            handled_c = False
            for cbn in choice_btns:
                try:
                    self.backend.click_control(cur_d.handle, ControlSpec(name=cbn, control_type="Button"))
                    steps.append(f"prompt:{cur_d.title}:{cbn}")
                    handled_c = True
                    break
                except Exception:
                    continue
            if not handled_c:
                self.backend.close_window(cur_d.handle)
            if not overwrite:
                time.sleep(0.15)
                rem_d = self.backend.get_active_dialog(main.handle, main.pid)
                if rem_d is not None:
                    self.backend.close_window(rem_d.handle)
                break

        time.sleep(0.25)
        exists_now = out_p.is_file() and out_p.stat().st_size > 0
        self.safety.record_audit("cmore_save_protected_project", target=str(out_p), details={"steps": steps})
        return {
            "ok": exists_now if overwrite else True,
            "target_path": str(out_p.resolve()),
            "file_size_bytes": out_p.stat().st_size if out_p.is_file() else 0,
            "backup_created": backup,
            "steps": steps,
            "state": self.get_state(),
        }

    def close_project(
        self,
        *,
        save_changes: bool = False,
        exit_app: bool = False,
        stop_simulator: bool = False,
    ) -> dict[str, Any]:
        """Cleanly close the active .eap project (40363) or exit EA-PGM.exe (57665), handling 'Save changes?' prompts zero-touch."""
        if save_changes:
            self.safety.check_write_allowed("cmore_close_project", target="save_before_close", is_live_panel_action=False)
        self._screen_objects_cache.clear()

        stopped_sim = None
        if stop_simulator or exit_app:
            try:
                if self.backend.find_simulator_window() is not None:
                    stopped_sim = self.backend.simulator_action("stop")
            except Exception:
                pass

        main = self.backend.find_cmore_window()
        if main is None:
            return {"ok": True, "already_closed": True, "simulator_stopped": stopped_sim}

        handled: list[str] = []
        for _ in range(4):
            pre_dlg = self.backend.get_active_dialog(main.handle, main.pid)
            if pre_dlg is None:
                break
            closed_pre = False
            for cbtn in ("Cancel", "Close", "No"):
                try:
                    self.backend.click_control(pre_dlg.handle, ControlSpec(name=cbtn, control_type="Button"))
                    handled.append(f"pre_close:{pre_dlg.title}:{cbtn}")
                    closed_pre = True
                    break
                except Exception:
                    continue
            if not closed_pre:
                self.backend.close_window(pre_dlg.handle)
                handled.append(f"pre_close:{pre_dlg.title}:WM_CLOSE")
            time.sleep(0.20)

        if save_changes and parse_cmore_window_title(main.title).get("project_name") is not None:
            self.save_project()
            main = self.backend.find_cmore_window()
            if main is None:
                return {"ok": True, "exited": True, "saved": True}

        cmd_key = "file.exit" if exit_app else "file.close_project"
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[cmd_key])
        deadline = time.time() + 4.0
        while time.time() < deadline:
            time.sleep(0.18)
            cur_main = self.backend.find_cmore_window()
            if cur_main is None:
                break
            dlg = self.backend.get_active_dialog(cur_main.handle, cur_main.pid)
            if dlg is None:
                if not exit_app and parse_cmore_window_title(cur_main.title).get("project_name") is None:
                    break
                continue
            msg_txt = (self.backend.read_dialog_message_text(dlg.handle) or dlg.title or "").lower()
            if "save" in msg_txt:
                choice = "Yes" if save_changes else "No"
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=choice, control_type="Button"))
                    handled.append(f"{dlg.title}:{choice}")
                    continue
                except Exception:
                    pass
            cancelled = False
            for cbtn in ("Cancel", "Close", "No"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=cbtn, control_type="Button"))
                    handled.append(f"{dlg.title}:{cbtn}")
                    cancelled = True
                    break
                except Exception:
                    continue
            if not cancelled:
                self.backend.close_window(dlg.handle)
                handled.append(f"{dlg.title}:WM_CLOSE")

        final_state = self.get_state()
        self.safety.record_audit(
            "cmore_close_project",
            target="exit_app" if exit_app else "close_project",
            details={"save_changes": save_changes, "handled": handled},
        )
        return {
            "ok": True,
            "action": "exit" if exit_app else "close_project",
            "saved_changes": save_changes,
            "handled_prompts": handled,
            "simulator_stopped": stopped_sim,
            "state": final_state,
        }

    def import_project_data(
        self,
        source_project_path: str,
        *,
        auto_complete: bool = True,
        select_all: bool = True,
        screen_numbers: list[int] | None = None,
        databases: list[str] | None = None,
    ) -> dict[str, Any]:
        """Import reusable screens and databases from another .eap project via File -> Import -> Project Data (40297)."""
        self.safety.check_write_allowed("cmore_import_project_data", target=source_project_path, is_live_panel_action=False)
        src_p = Path(source_project_path)
        if not src_p.is_file():
            raise FileNotFoundError(f"Source C-more project not found: {source_project_path}")
        if src_p.suffix.lower() == ".eap9":
            raise ValueError("C-more Ver 2.78 SP2 can only import Project Data from .eap projects (not EA9 .eap9).")

        main = self._require_main_window()
        if self._is_mock_backend():
            return {"ok": True, "source_project_path": str(src_p.resolve()), "auto_completed": auto_complete, "steps": ["mock_imported_project_data"]}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.import.project_data"])  # 40297
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Import Project Data dialog (40297) did not appear.")

        steps: list[str] = []
        # Step 1: Complete #32770 Open dialog (cid=1152/1148/1001) if shown first, or click Browse... inside Dlg 5069
        dlg_cids = {cid for _h, _cls, cid in self.backend._enum_child_hwnds(dlg.handle)}  # type: ignore[attr-defined]
        is_open_file_dlg = (
            dlg.class_name == "#32770"
            and not (dlg_cids & {1444, 1708})
            and ("open" in (dlg.title or "").lower() or bool(dlg_cids & {1148, 1152, 1001}))
        )
        if is_open_file_dlg:
            self.backend.complete_file_dialog(dlg.handle, str(src_p.resolve()), mode="open")
            steps.append("selected_source_eap")
            time.sleep(0.7)
            dlg = self._wait_for_dialog(main, timeout=5.0)
        else:
            for b_nm in ("Browse...", "...", "Browse"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=b_nm, control_type="Button"))
                    time.sleep(0.4)
                    fd = self._wait_for_dialog(main, timeout=4.0)
                    if fd and fd.handle != dlg.handle:
                        self.backend.complete_file_dialog(fd.handle, str(src_p.resolve()), mode="open")
                        steps.append("browsed_source_eap")
                        time.sleep(0.7)
                        dlg = self._wait_for_dialog(main, timeout=5.0)
                    break
                except Exception:
                    continue

        if "selected_source_eap" not in steps and "browsed_source_eap" not in steps:
            dismissed_err = self._dismiss_dialogs(main, max_rounds=3)
            return {
                "ok": False,
                "error": "Failed to select source .eap project in Import Project Data Open dialog.",
                "source_project_path": str(src_p.resolve()),
                "steps": steps + [f"dismissed:{d}" for d in dismissed_err],
                "state": self.get_state(),
            }

        # Clear any intermediate info/conversion popups before Dlg 5069 ('Import Project Data')
        for _ in range(3):
            if dlg is None:
                break
            cur_cids = {cid for _h, _cls, cid in self.backend._enum_child_hwnds(dlg.handle)}  # type: ignore[attr-defined]
            if "import project data" in (dlg.title or "").lower() or (cur_cids & {1444, 1708}):
                break
            msg_txt = (self.backend.read_dialog_message_text(dlg.handle) or dlg.title or "").strip()
            if "error" in (dlg.title or "").lower() or "error" in msg_txt.lower():
                self._dismiss_dialogs(main, max_rounds=3)
                return {
                    "ok": False,
                    "error": f"Import Project Data rejected source project: {msg_txt}",
                    "source_project_path": str(src_p.resolve()),
                    "steps": steps,
                    "state": self.get_state(),
                }
            for btn_ack in ("OK", "&OK", "Yes", "&Yes"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=btn_ack, control_type="Button"))
                    steps.append(f"ack_pre_popup:{dlg.title}:{btn_ack}")
                    break
                except Exception:
                    continue
            time.sleep(0.4)
            dlg = self._wait_for_dialog(main, timeout=4.0)

        if auto_complete and dlg is not None:
            import ctypes as _ct

            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            # EA-PGM Dlg 5069 ('Import Project Data'):
            #   cid=1444 'Screen Data' checkbox + cid=1308 LBS_MULTIPLESEL Screen ListBox
            #   cid=1708 'Tag Name Database', 1709 'Message Database', 1710 'Event Database',
            #   cid=1711 'Address Book', 1714 'Recipe Database', cid=1 'OK'
            do_all_screens = bool(select_all and screen_numbers is None and databases is None)
            do_specific_screens = bool(screen_numbers)
            do_all_dbs = bool(select_all and databases is None and screen_numbers is None)
            do_specific_dbs = bool(databases)

            cb_scr = next((hc for hc in hctrls if hc.ctrl_id == 1444 or "screen data" in hc.text.lower()), None)
            if cb_scr is not None and cb_scr.enabled:
                want_scr_cb = do_all_screens or do_specific_screens
                self.backend._set_checkbox_hwnd(cb_scr.hwnd, want_scr_cb)  # type: ignore[attr-defined]
                if want_scr_cb:
                    steps.append("checked:Screen Data")
                time.sleep(0.10)
                hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]

            lb_scr = next((hc for hc in hctrls if hc.ctrl_id == 1308 or hc.class_name == "ListBox"), None)
            if lb_scr is not None and (do_all_screens or do_specific_screens):
                cnt_lb = self.backend._send_msg_timeout(lb_scr.hwnd, 0x018B, 0, 0)  # LB_GETCOUNT  # type: ignore[attr-defined]
                if cnt_lb > 0:
                    if do_all_screens:
                        self.backend._send_msg_timeout(lb_scr.hwnd, 0x0185, 1, -1)  # LB_SETSEL all  # type: ignore[attr-defined]
                        self.backend._send_msg_timeout(dlg.handle, 0x0111, (1 << 16) | (lb_scr.ctrl_id & 0xFFFF), lb_scr.hwnd)  # type: ignore[attr-defined]
                        steps.append(f"selected_all_screens:{cnt_lb}")
                    elif screen_numbers:
                        want_sns = {int(sn) for sn in screen_numbers}
                        self.backend._send_msg_timeout(lb_scr.hwnd, 0x0185, 0, -1)  # clear selection  # type: ignore[attr-defined]
                        matched_sns: list[int] = []
                        for idx_l in range(cnt_lb):
                            tl = self.backend._send_msg_timeout(lb_scr.hwnd, 0x018A, idx_l, 0)  # LB_GETTEXTLEN  # type: ignore[attr-defined]
                            if tl >= 0:
                                bf = _ct.create_unicode_buffer(max(1, tl) + 2)
                                self.backend._send_msg_timeout(lb_scr.hwnd, 0x0189, idx_l, _ct.addressof(bf))  # LB_GETTEXT  # type: ignore[attr-defined]
                                m_sn = re.match(r"^\s*#?0*(\d+)\b", bf.value)
                                if m_sn and int(m_sn.group(1)) in want_sns:
                                    self.backend._send_msg_timeout(lb_scr.hwnd, 0x0185, 1, idx_l)  # type: ignore[attr-defined]
                                    matched_sns.append(int(m_sn.group(1)))
                        self.backend._send_msg_timeout(dlg.handle, 0x0111, (1 << 16) | (lb_scr.ctrl_id & 0xFFFF), lb_scr.hwnd)  # type: ignore[attr-defined]
                        steps.append(f"selected_screens:{sorted(matched_sns)}")

            db_cids = {1708, 1709, 1710, 1711, 1714}
            groupbox_cids = {1444, 1712, 1122, 1713}
            want_db_kw = [d.lower() for d in (databases or [])]
            for hc in hctrls:
                is_db_cb = hc.ctrl_id in db_cids or (
                    hc.class_name in ("Button", "TCheckBox")
                    and hc.ctrl_id not in groupbox_cids
                    and any(k in hc.text.lower() for k in ("tag name database", "message database", "event database", "address book", "recipe database"))
                )
                if is_db_cb and hc.enabled:
                    want_this_db = do_all_dbs or (do_specific_dbs and any(w in hc.text.lower() for w in want_db_kw))
                    self.backend._set_checkbox_hwnd(hc.hwnd, want_this_db)  # type: ignore[attr-defined]
                    if want_this_db:
                        steps.append(f"checked_db:{hc.text}")

            clicked_import = False
            for imp_btn in ("OK", "&OK", "Import", "&Import"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=imp_btn, control_type="Button"))
                    steps.append(f"clicked:{imp_btn}")
                    clicked_import = True
                    break
                except Exception:
                    continue
            if not clicked_import:
                self.backend.click_control(dlg.handle, ControlSpec(automation_id="1", control_type="Button"))
                steps.append("clicked:cid=1")

            time.sleep(0.6)
            for _ in range(10):
                post = self.backend.get_active_dialog(main.handle, main.pid)
                if post is None:
                    break
                if post.handle == dlg.handle:
                    time.sleep(0.25)
                    continue
                p_lbl = post.title or post.class_name
                p_clicked = False
                for b_yes in ("Yes to All", "&Yes to All", "Yes", "&Yes", "OK", "&OK", "Close"):
                    try:
                        self.backend.click_control(post.handle, ControlSpec(name=b_yes, control_type="Button"))
                        steps.append(f"confirmed:{p_lbl}:{b_yes}")
                        p_clicked = True
                        break
                    except Exception:
                        continue
                if not p_clicked:
                    self.backend.close_window(post.handle)
                    steps.append(f"closed:{p_lbl}")
                time.sleep(0.30)
            dismissed = self._dismiss_dialogs(main, max_rounds=4)
            steps.extend([f"dismissed:{d}" for d in dismissed])
            self._screen_objects_cache.clear()

        self.safety.record_audit("cmore_import_project_data", target=str(src_p), details={"steps": steps})
        return {
            "ok": True,
            "source_project_path": str(src_p.resolve()),
            "auto_completed": auto_complete,
            "steps": steps,
            "state": self.get_state(),
        }

    # -------------------------------------------------------------------------
    # Database Export & Import Workflows (Tag CSV, BIFF8 .XLS, UTF-16 Recipe .CSV)
    # -------------------------------------------------------------------------

    def export_tag_database(
        self,
        output_csv_path: str,
        *,
        with_internal: bool = True,
        with_unused: bool = True,
    ) -> dict[str, Any]:
        """Export Tag Name Database to CSV, then cleanly dismiss completion popup and TfrmExportTag."""
        main = self._require_main_window()
        out_path = Path(output_csv_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        stem = out_path.stem

        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.export.tag_database"])
        dlg = self._wait_for_dialog(main, timeout=6.0)
        if dlg is None:
            if self._is_mock_backend():
                self.backend.complete_vcl_tag_export_dialog(0, str(out_path.parent), stem, fmt="CSV", with_internal=with_internal, with_unused=with_unused)
                tags_m = parse_tag_csv(out_path.parent / f"{stem}.CSV")
                return {"ok": True, "exported_path": str(out_path.parent / f"{stem}.CSV"), "tag_count": len(tags_m), "tags_preview": [t.to_dict() for t in tags_m]}
            raise UIAutomationError("Export Tag Name Database dialog (TfrmExportTag) did not appear.")

        res = self.backend.complete_vcl_tag_export_dialog(
            dlg.handle,
            folder=str(out_path.parent.resolve()),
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
            time.sleep(0.25)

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
            if self._is_mock_backend():
                return {"ok": True, "csv_path": str(p), "auto_completed": auto_complete, "steps": ["mock_import"], "validation": validation_report, "state": self.get_state()}
            raise UIAutomationError("Import Tag Name Database dialog (TfrmImportTagExcel) did not appear.")

        steps_done: list[str] = []
        if auto_complete:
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
                time.sleep(0.45)
                file_dlg = self._wait_for_dialog(main, timeout=5.0)
                if file_dlg is not None and file_dlg.handle != dlg.handle:
                    self.backend.complete_file_dialog(file_dlg.handle, str(p.resolve()), mode="open")
                    steps_done.append("completed_open_dialog")
                    time.sleep(0.55)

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

            for btn_name in ("Import", "OK"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=btn_name, control_type="Button"))
                    steps_done.append(f"clicked_{btn_name.lower()}")
                    break
                except Exception:
                    continue

            time.sleep(0.8)
            post_dlg = self.backend.get_active_dialog(main.handle, main.pid)
            if post_dlg is not None and "error" in (post_dlg.title or "").lower():
                err_msg = self.backend.read_dialog_message_text(post_dlg.handle) or post_dlg.title
                self._dismiss_dialogs(main, max_rounds=4)
                return {
                    "ok": False,
                    "error": f"C-more reported import error: {err_msg}",
                    "csv_path": str(p),
                    "steps": steps_done,
                    "validation": validation_report,
                }
            dismissed = self._dismiss_dialogs(main, max_rounds=5)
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

    def _run_vcl_folder_stem_export(
        self,
        cmd_key: str,
        out_xls_path: str,
        *,
        radio_label: str | None = None,
    ) -> tuple[list[Path], list[str]]:
        """Automate C-more 2.78 VCL TfrmExport / TfrmExportLanguage / TfrmImportExportEvent folder+stem XLS export."""
        out_p = Path(out_xls_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        folder = str(out_p.parent.resolve())
        stem = out_p.stem
        main = self._require_main_window()

        if self._is_mock_backend():
            from .cmore_xls_recipe import (
                _write_biff8_xls,
                generate_address_book_xls,
                generate_event_xls,
                generate_message_xls,
            )

            if "event" in cmd_key:
                mode_m = "all" if radio_label and "all" in radio_label.lower() else "simple"
                generate_event_xls([{"event_name": "EV1", "tag_name": "C0", "alarm_text": "Mock Alarm"}], output_path=out_p, mode=mode_m)
                return ([out_p], ["mock_export_event"])
            if "message" in cmd_key:
                generate_message_xls([{"message_number": 1, "text": "Mock Msg"}], output_path=out_p)
                return ([out_p], ["mock_export_message"])
            if "address" in cmd_key:
                m_p = out_p.parent / f"(Mail){stem}.XLS"
                f_p = out_p.parent / f"(FTP){stem}.XLS"
                generate_address_book_xls([{"name": "Admin", "email": "admin@plant.local"}], output_path=m_p, book_type="mail")
                generate_address_book_xls([{"name": "LogFTP", "ip_address": "192.168.1.50"}], output_path=f_p, book_type="ftp")
                return ([m_p, f_p], ["mock_export_address_book"])
            if "language" in cmd_key:
                _write_biff8_xls(
                    out_p,
                    "Lang",
                    ["Key1", "Key2", "Key3"] + [f"Language{i}" for i in range(1, 10)],
                    [["1 - Main Screen", "PushButton1", "OFF Text", "START", "", "", "", "", "", "", "", ""]],
                )
                return ([out_p], ["mock_export_language"])

        # Snapshot existing matching files timestamps so we detect newly written files cleanly
        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[cmd_key])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError(f"Export dialog for {cmd_key} did not appear.")

        steps: list[str] = [f"opened:{dlg.class_name}:{dlg.title}"]
        hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]

        if radio_label:
            want_r = radio_label.strip().lower()
            for hc in hctrls:
                if hc.class_name == "TRadioButton" and want_r in hc.text.strip().lower():
                    self.backend._user32.PostMessageW(hc.hwnd, 0x00F5, 0, 0)  # BM_CLICK  # type: ignore[attr-defined]
                    steps.append(f"radio:{hc.text}")
                    time.sleep(0.06)
                    break

        edits = sorted(
            [c for c in hctrls if c.enabled and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")],
            key=lambda c: c.rect.top,
        )
        if len(edits) >= 2:
            self.backend._set_vcl_edit_text(edits[0], folder)  # type: ignore[attr-defined]
            self.backend._set_vcl_edit_text(edits[1], stem)  # type: ignore[attr-defined]
            steps.append(f"folder_stem:{folder}\\{stem}")

        # Ensure XLS format in cmbFileType if present
        combos = [c for c in hctrls if c.enabled and "combo" in c.class_name.lower()]
        for cb in combos:
            if self.backend._send_msg_timeout(cb.hwnd, 0x014C, -1, "xls") >= 0 or self.backend._send_msg_timeout(cb.hwnd, 0x014C, -1, "Excel") >= 0:  # type: ignore[attr-defined]
                if self.backend._select_combo_hwnd_text(cb.hwnd, "xls") < 0:  # type: ignore[attr-defined]
                    self.backend._select_combo_hwnd_text(cb.hwnd, "Excel")  # type: ignore[attr-defined]

        clicked_exp = False
        for bname in ("Export", "&Export", "OK", "&OK", "Save"):
            try:
                self.backend.click_control(dlg.handle, ControlSpec(name=bname, control_type="Button"))
                steps.append(f"clicked:{bname}")
                clicked_exp = True
                break
            except Exception:
                continue
        if not clicked_exp:
            self.backend.send_keys(dlg.handle, "{ENTER}")

        # Poll for exported .XLS file(s) and confirm overwrite/completion popups
        found_files: list[Path] = []
        dl = time.time() + 8.0
        while time.time() < dl:
            time.sleep(0.25)
            sub_d = self.backend.get_active_dialog(main.handle, main.pid)
            if sub_d is not None and sub_d.handle != dlg.handle:
                for pbn in ("Yes", "&Yes", "OK", "&OK", "Close"):
                    try:
                        self.backend.click_control(sub_d.handle, ControlSpec(name=pbn, control_type="Button"))
                        steps.append(f"popup:{sub_d.title}:{pbn}")
                        break
                    except Exception:
                        continue
            cands = [
                out_p,
                out_p.parent / f"{stem}.XLS",
                out_p.parent / f"{stem}.xls",
                out_p.parent / f"(Mail){stem}.XLS",
                out_p.parent / f"(FTP){stem}.XLS",
                out_p.parent / f"(Mail){stem}.xls",
                out_p.parent / f"(FTP){stem}.xls",
            ]
            found_files = []
            for c in cands:
                if c.is_file() and c.stat().st_size > 0 and c.resolve() not in [x.resolve() for x in found_files]:
                    found_files.append(c)
            if found_files and ("address" not in cmd_key or len(found_files) >= 2):
                break

        dismissed = self._dismiss_dialogs(main, max_rounds=4)
        steps.extend([f"dismissed:{d}" for d in dismissed])
        return (found_files, steps)

    def _run_vcl_xls_import(
        self,
        cmd_key: str,
        xls_path: str,
        *,
        contain_header_row: bool = True,
        overwrite: bool = True,
        radio_label: str | None = None,
    ) -> dict[str, Any]:
        """Automate C-more 2.78 VCL TfrmImportLanguage / TfrmImportExportEvent XLS import (supports VCL-first & #32770-first)."""
        p = Path(xls_path)
        if not p.is_file():
            raise FileNotFoundError(f"XLS file not found: {xls_path}")
        main = self._require_main_window()

        if self._is_mock_backend():
            return {"ok": True, "xls_path": str(p.resolve()), "steps": [f"mock_import:{cmd_key}"]}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[cmd_key])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError(f"Import dialog for {cmd_key} did not appear.")

        steps: list[str] = [f"opened:{dlg.class_name}:{dlg.title}"]

        # Flow A: #32770 Open dialog appeared first
        opened_file_first = False
        if dlg.class_name == "#32770" and any(
            cid in (1148, 1152, 1001) for _h, _cls, cid in self.backend._enum_child_hwnds(dlg.handle)  # type: ignore[attr-defined]
        ):
            self.backend.complete_file_dialog(dlg.handle, str(p.resolve()), mode="open")
            steps.append("completed_open_first")
            opened_file_first = True
            time.sleep(0.5)
            dlg = self._wait_for_dialog(main, timeout=4.5)

        if dlg is not None:
            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            if radio_label:
                want_r = radio_label.strip().lower()
                for hc in hctrls:
                    if hc.class_name == "TRadioButton" and hc.enabled and want_r in hc.text.strip().lower():
                        self.backend._user32.PostMessageW(hc.hwnd, 0x00F5, 0, 0)  # type: ignore[attr-defined]
                        steps.append(f"radio:{hc.text}")
                        time.sleep(0.06)
                        break

            # Flow B (only when VCL dialog opened without #32770 Open first!):
            if not opened_file_first:
                browse_clicked = False
                for bname in ("...", "Browse...", "Browse"):
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name=bname, control_type="Button"))
                        browse_clicked = True
                        steps.append(f"clicked_browse:{bname}")
                        break
                    except Exception:
                        continue

                if browse_clicked:
                    time.sleep(0.45)
                    fdlg = self._wait_for_dialog(main, timeout=5.0)
                    if fdlg is not None and fdlg.handle != dlg.handle and fdlg.class_name == "#32770":
                        has_file_edit = any(
                            ch_cls.lower() == "edit" for _h, ch_cls, _cid in self.backend._enum_child_hwnds(fdlg.handle)  # type: ignore[attr-defined]
                        )
                        if has_file_edit:
                            self.backend.complete_file_dialog(fdlg.handle, str(p.resolve()), mode="open")
                            steps.append("completed_open_dialog")
                        else:
                            self.backend.close_window(fdlg.handle)
                            time.sleep(0.20)
                            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                            edits = sorted(
                                [c for c in hctrls if c.enabled and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")],
                                key=lambda c: c.rect.top,
                            )
                            if len(edits) >= 2:
                                self.backend._set_vcl_edit_text(edits[0], str(p.parent.resolve()))  # type: ignore[attr-defined]
                                self.backend._set_vcl_edit_text(edits[1], p.stem)  # type: ignore[attr-defined]
                                steps.append(f"set_folder_stem:{p.parent}\\{p.stem}")
                    time.sleep(0.45)
                else:
                    edits = sorted(
                        [c for c in hctrls if c.enabled and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")],
                        key=lambda c: c.rect.top,
                    )
                    if len(edits) >= 2:
                        self.backend._set_vcl_edit_text(edits[0], str(p.parent.resolve()))  # type: ignore[attr-defined]
                        self.backend._set_vcl_edit_text(edits[1], p.stem)  # type: ignore[attr-defined]
                        steps.append(f"set_folder_stem:{p.parent}\\{p.stem}")
                    elif len(edits) == 1:
                        self.backend._set_vcl_edit_text(edits[0], str(p.resolve()))  # type: ignore[attr-defined]
                        steps.append(f"set_filepath:{p}")

            # Set Header Row & Overwrite checkboxes
            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            for hc in hctrls:
                if hc.class_name == "TCheckBox" and hc.enabled:
                    low = hc.text.lower()
                    if "header" in low or "1st" in low or "first" in low:
                        self.backend._set_checkbox_hwnd(hc.hwnd, bool(contain_header_row))  # type: ignore[attr-defined]
                        steps.append(f"header_row:{contain_header_row}")
                    elif "overwrite" in low:
                        self.backend._set_checkbox_hwnd(hc.hwnd, bool(overwrite))  # type: ignore[attr-defined]
                        steps.append(f"overwrite:{overwrite}")

            for ibtn in ("Import", "&Import", "OK", "&OK"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=ibtn, control_type="Button"))
                    steps.append(f"clicked:{ibtn}")
                    break
                except Exception:
                    continue

            time.sleep(0.75)
            # Check for validation/import error modal or TfrmLogView
            err_msg: str | None = None
            for _ in range(5):
                post_d = self.backend.get_active_dialog(main.handle, main.pid)
                if post_d is None:
                    break
                if post_d.handle == dlg.handle:
                    # Parent import dialog still open -> close it
                    self.backend.close_window(dlg.handle)
                    time.sleep(0.25)
                    break
                p_txt = self.backend.read_dialog_message_text(post_d.handle) or post_d.title
                p_low = p_txt.lower()
                if (
                    "error" in (post_d.title or "").lower()
                    or post_d.class_name == "TfrmLogView"
                    or any(w in p_low for w in ("fail", "error", "unable to add", "illegal"))
                ):
                    if "0 error" not in p_low:
                        err_msg = p_txt
                clicked_p = False
                for pbn in ("Yes", "&Yes", "OK", "&OK", "Close"):
                    try:
                        self.backend.click_control(post_d.handle, ControlSpec(name=pbn, control_type="Button"))
                        steps.append(f"popup:{post_d.title}:{pbn}")
                        clicked_p = True
                        break
                    except Exception:
                        continue
                if not clicked_p:
                    self.backend.close_window(post_d.handle)
                time.sleep(0.25)

            self._dismiss_dialogs(main, max_rounds=3)
            if err_msg:
                return {"ok": False, "xls_path": str(p.resolve()), "error": err_msg, "steps": steps}

        return {"ok": True, "xls_path": str(p.resolve()), "steps": steps}

    def export_event_manager(self, output_xls_path: str, *, mode: str = "simple") -> dict[str, Any]:
        """Export Event Manager Database (40439) to .XLS ('simple' or 'all') and return parsed events."""
        radio = "All" if mode.strip().lower() == "all" else "Simple"
        files, steps = self._run_vcl_folder_stem_export("file.export.event_manager", output_xls_path, radio_label=radio)
        parsed = parse_event_xls(files[0]) if files else {"count": 0, "events": []}
        self.safety.record_audit("cmore_export_event_manager", target=output_xls_path, details={"mode": mode, "count": parsed.get("count")})
        return {
            "ok": len(files) > 0,
            "exported_path": str(files[0]) if files else None,
            "files": [str(f) for f in files],
            "steps": steps,
            **parsed,
        }

    def import_event_manager(
        self,
        xls_path: str,
        *,
        mode: str = "simple",
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Import a BIFF8 .XLS Event Manager Database (40442) into the active EA7 project."""
        self.safety.check_write_allowed("cmore_import_event_manager", target=xls_path, is_live_panel_action=False)
        radio = "All" if mode.strip().lower() == "all" else "Simple"
        res = self._run_vcl_xls_import("file.import.event_manager", xls_path, overwrite=overwrite, radio_label=radio)
        self.safety.record_audit("cmore_import_event_manager", target=xls_path, details=res)
        return res

    def export_message_database(self, output_xls_path: str) -> dict[str, Any]:
        """Export Message Database (40372) to .XLS and return parsed messages."""
        files, steps = self._run_vcl_folder_stem_export("file.export.message_database", output_xls_path)
        parsed = parse_message_xls(files[0]) if files else {"count": 0, "messages": []}
        self.safety.record_audit("cmore_export_message_database", target=output_xls_path, details={"count": parsed.get("count")})
        return {
            "ok": len(files) > 0,
            "exported_path": str(files[0]) if files else None,
            "steps": steps,
            **parsed,
        }

    def import_message_database(
        self,
        xls_path: str,
        *,
        contain_header_row: bool = True,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Import a BIFF8 .XLS Message Database (40298) into the active EA7 project."""
        self.safety.check_write_allowed("cmore_import_message_database", target=xls_path, is_live_panel_action=False)
        res = self._run_vcl_xls_import(
            "file.import.message_database",
            xls_path,
            contain_header_row=contain_header_row,
            overwrite=overwrite,
        )
        self.safety.record_audit("cmore_import_message_database", target=xls_path, details=res)
        return res

    def export_address_book(self, output_xls_path: str) -> dict[str, Any]:
        """Export E-mail ((Mail)<stem>.XLS) and FTP ((FTP)<stem>.XLS) Address Books (40374)."""
        files, steps = self._run_vcl_folder_stem_export("file.export.address_book", output_xls_path)
        books = [parse_address_book_xls(f) for f in files if f.is_file()]
        mail_p = next((str(f) for f in files if "(mail)" in f.name.lower()), None)
        ftp_p = next((str(f) for f in files if "(ftp)" in f.name.lower()), None)
        self.safety.record_audit("cmore_export_address_book", target=output_xls_path, details={"files": [str(f) for f in files]})
        return {
            "ok": len(files) > 0,
            "files": [str(f) for f in files],
            "mail_exported_path": mail_p,
            "ftp_exported_path": ftp_p,
            "books": books,
            "steps": steps,
        }

    def import_address_book(
        self,
        xls_path: str,
        *,
        book_type: str | None = None,
        contain_header_row: bool = True,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Import a MailAddrBook or FTPAddrBook .XLS (40367) into the active EA7 project."""
        self.safety.check_write_allowed("cmore_import_address_book", target=xls_path, is_live_panel_action=False)
        res = self._run_vcl_xls_import(
            "file.import.address_book",
            xls_path,
            contain_header_row=contain_header_row,
            overwrite=overwrite,
            radio_label=book_type,
        )
        self.safety.record_audit("cmore_import_address_book", target=xls_path, details=res)
        return res

    def export_language_edit(self, output_xls_path: str) -> dict[str, Any]:
        """Export Multi-Language Language Edit .XLS (40376, sheet='Lang', 12 columns Key1..Key3 + Language1..9)."""
        files, steps = self._run_vcl_folder_stem_export("file.export.language_edit", output_xls_path)
        parsed = parse_language_xls(files[0]) if files else {"count": 0, "rows": []}
        self.safety.record_audit("cmore_export_language_edit", target=output_xls_path, details={"count": parsed.get("count")})
        return {
            "ok": len(files) > 0,
            "exported_path": str(files[0]) if files else None,
            "steps": steps,
            **parsed,
        }

    def import_language_edit(self, xls_path: str, *, contain_header_row: bool = True) -> dict[str, Any]:
        """Import an updated Language Edit .XLS (40369, sheet='Lang') into the active EA7 project."""
        self.safety.check_write_allowed("cmore_import_language_edit", target=xls_path, is_live_panel_action=False)
        res = self._run_vcl_xls_import("file.import.language_edit", xls_path, contain_header_row=contain_header_row)
        self.safety.record_audit("cmore_import_language_edit", target=xls_path, details=res)
        return res

    def import_recipe_sheet(self, csv_path: str, *, sheet_name: str | None = None) -> dict[str, Any]:
        """Import a UTF-16LE tab-delimited Recipe Sheet .csv into C-more 2.78 Recipe Database (40440 / 40401)."""
        self.safety.check_write_allowed("cmore_import_recipe_sheet", target=csv_path, is_live_panel_action=False)
        p = Path(csv_path)
        if not p.is_file():
            raise FileNotFoundError(f"Recipe CSV file not found: {csv_path}")
        target_sheet = (sheet_name or p.stem).strip()

        main = self._require_main_window()
        if self._is_mock_backend():
            sheets: list[str] = getattr(self.backend, "_mock_recipe_sheets", ["RECIPE1"])
            if target_sheet not in sheets:
                sheets.append(target_sheet)
            self.backend._mock_recipe_sheets = sheets  # type: ignore[attr-defined]
            return {"ok": True, "csv_path": str(p.resolve()), "sheet_name": target_sheet, "steps": ["mock_import_recipe"]}

        steps: list[str] = []
        staged_to_cleanup: Path | None = None
        import_p = p.resolve()
        if sheet_name and target_sheet and target_sheet != p.stem:
            # Stage in p.parent (not %TEMP% inside hidden AppData, which legacy Delphi TOpenDialog cid=1152 blocks!)
            cand_stage = import_p.parent / f"{target_sheet}{p.suffix or '.csv'}"
            if cand_stage.resolve() != import_p:
                if not cand_stage.exists():
                    staged_to_cleanup = cand_stage
                shutil.copy2(import_p, cand_stage)
                import_p = cand_stage
                steps.append(f"staged_sheet_csv:{cand_stage.name}")

        try:
            self.backend.bring_to_foreground(main.handle)
            # Direct File -> Import -> Recipe Sheet (40440)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.import.recipe_sheet"])  # 40440
            if not self._is_mock_backend():
                time.sleep(0.45)
            dlg = self._wait_for_dialog(main, timeout=4.0)

            if dlg is not None and dlg.class_name == "#32770":
                dlg = self.backend.get_active_dialog(main.handle, main.pid) or dlg
                open_hwnd = dlg.handle
                self.backend.complete_file_dialog(open_hwnd, str(import_p), mode="open")
                steps.append("completed_40440_open_dialog")
                # Wait until the #32770 Open File dialog itself closes before inspecting post-import popup!
                close_dl = time.time() + 4.0
                while time.time() < close_dl:
                    time.sleep(0.10)
                    cur_d = self.backend.get_active_dialog(main.handle, main.pid)
                    if cur_d is None or cur_d.handle != open_hwnd:
                        break
                time.sleep(0.25)
                for _ in range(4):
                    post_d = self.backend.get_active_dialog(main.handle, main.pid)
                    if post_d is None or post_d.handle == open_hwnd:
                        break
                    p_msg = self.backend.read_dialog_message_text(post_d.handle) or post_d.title
                    if post_d.class_name != "#32770" and sheet_name:
                        hctrls = self.backend._enum_hwnd_controls(post_d.handle, visible_only=True)  # type: ignore[attr-defined]
                        eds = sorted([c for c in hctrls if c.enabled and "edit" in c.class_name.lower()], key=lambda c: c.rect.top)
                        if eds:
                            self.backend._set_vcl_edit_text(eds[0], target_sheet)  # type: ignore[attr-defined]
                            steps.append(f"sheet_name:{target_sheet}")
                    is_err = any(w in p_msg.lower() for w in ("error", "fail", "illegal", "invalid", "cannot"))
                    clicked_b = False
                    for bnm in ("Yes", "&Yes", "OK", "&OK", "Import"):
                        try:
                            self.backend.click_control(post_d.handle, ControlSpec(name=bnm, control_type="Button"))
                            steps.append(f"confirmed:{post_d.title}:{bnm}")
                            clicked_b = True
                            break
                        except Exception:
                            continue
                    if not clicked_b:
                        self.backend.close_window(post_d.handle)
                    time.sleep(0.25)
                    if is_err:
                        self._dismiss_dialogs(main, max_rounds=3)
                        return {"ok": False, "csv_path": str(p.resolve()), "sheet_name": target_sheet, "error": p_msg, "steps": steps}
            elif dlg is not None:
                res_v = self._run_vcl_xls_import("file.import.recipe_sheet", str(import_p))
                steps.extend(res_v.get("steps", []))
            else:
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["database.recipe"])  # 40401
                rv = self._wait_for_dialog(main, timeout=4.0)
                if rv is None:
                    raise UIAutomationError("Recipe Database dialog (40401) did not appear.")
                for bnm in ("Import...", "Import", "Add New...", "Add"):
                    try:
                        self.backend.click_control(rv.handle, ControlSpec(name=bnm, control_type="Button"))
                        steps.append(f"recipe_view:{bnm}")
                        break
                    except Exception:
                        continue
                time.sleep(0.45)
                sub = self._wait_for_dialog(main, timeout=4.0)
                if sub and sub.handle != rv.handle:
                    if sub.class_name == "#32770":
                        self.backend.complete_file_dialog(sub.handle, str(import_p), mode="open")
                        steps.append("completed_recipe_open")
                    else:
                        for bnm2 in ("Import...", "Import"):
                            try:
                                self.backend.click_control(sub.handle, ControlSpec(name=bnm2, control_type="Button"))
                                time.sleep(0.4)
                                fd = self._wait_for_dialog(main, timeout=4.0)
                                if fd and fd.class_name == "#32770":
                                    self.backend.complete_file_dialog(fd.handle, str(import_p), mode="open")
                                    steps.append("completed_sub_recipe_open")
                                break
                            except Exception:
                                continue
                        time.sleep(0.35)
                        self._confirm_dialog_ok_and_wait_closed(main, sub.handle, timeout=2.5)
                time.sleep(0.3)

            dismissed = self._dismiss_dialogs(main, max_rounds=4)
            steps.extend([f"dismissed:{d}" for d in dismissed])
        finally:
            if staged_to_cleanup is not None:
                try:
                    staged_to_cleanup.unlink(missing_ok=True)
                except Exception:
                    pass
        self.safety.record_audit("cmore_import_recipe_sheet", target=str(p), details={"sheet_name": target_sheet, "steps": steps})
        return {"ok": True, "csv_path": str(p.resolve()), "sheet_name": target_sheet, "steps": steps}

    def export_recipe_sheet(
        self,
        output_csv_path: str,
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        """Export a Recipe Sheet from C-more 2.78 via File -> Export -> Recipe Sheet (40441 -> TfrmRecipeView -> Export...) to UTF-16 .csv."""
        # Backward-compat if called positionally as (sheet_name, output_csv_path)
        if sheet_name and sheet_name.lower().endswith(".csv") and not output_csv_path.lower().endswith(".csv"):
            output_csv_path, sheet_name = sheet_name, output_csv_path
        out_p = Path(output_csv_path)
        if not out_p.suffix:
            out_p = out_p.with_suffix(".csv")
        out_p.parent.mkdir(parents=True, exist_ok=True)
        folder = str(out_p.parent.resolve())
        stem = out_p.stem
        main = self._require_main_window()

        if self._is_mock_backend():
            from .cmore_xls_recipe import generate_recipe_csv

            generate_recipe_csv(
                columns=[{"tag_name": "TARGET_TEMP", "data_type": "Unsigned_int_16"}],
                rows=[{"name": "Batch_1", "values": {"TARGET_TEMP": 350}}],
                output_path=out_p,
            )
            return {"ok": True, "exported_path": str(out_p), "sheet_name": sheet_name or "Recipe1", **parse_recipe_csv(out_p)}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.export.recipe_sheet"])  # 40441
        rv = self._wait_for_dialog(main, timeout=4.5)
        if rv is None:
            raise UIAutomationError("Export Recipe Sheet dialog (40441, TfrmRecipeView) did not appear.")

        steps: list[str] = []
        chosen_sheet = sheet_name or ""
        try:
            hctrls = self.backend._enum_hwnd_controls(rv.handle, visible_only=True)  # type: ignore[attr-defined]
            lv = next((c for c in hctrls if "listview" in c.class_name.lower()), None)
            if lv is not None:
                rows = self.backend.read_win32_listview_table(lv.hwnd, main.pid, ncols=4)  # type: ignore[attr-defined]
                parsed_sheets: list[tuple[int, str]] = []
                for idx_r, r in enumerate(rows):
                    c0 = (r[0] or "").strip()
                    c1 = (r[1] or "").strip() if len(r) > 1 else ""
                    if not c0 and not c1:
                        continue
                    s_nm = c1 if (c0.isdigit() and c1) else c0
                    parsed_sheets.append((idx_r, s_nm))
                if not parsed_sheets:
                    return {"ok": False, "exported_path": None, "error": "No Recipe Sheets exist in the project to export.", "steps": steps}
                row_idx = parsed_sheets[0][0]
                chosen_sheet = parsed_sheets[0][1]
                if sheet_name:
                    hit_s = next(((ri, sn) for ri, sn in parsed_sheets if sn.lower() == sheet_name.strip().lower()), None)
                    if hit_s is not None:
                        row_idx, chosen_sheet = hit_s
                pt = self.backend.get_win32_listview_item_screen_center(lv.hwnd, main.pid, row_idx)  # type: ignore[attr-defined]
                if pt:
                    self.backend.bring_to_foreground(rv.handle)
                    self.backend.click_screen(pt[0], pt[1])
                    steps.append(f"selected_sheet_row:{row_idx}:{chosen_sheet}")
                    time.sleep(0.20)

            for exp_b in ("Export...", "Export", "&Export..."):
                try:
                    self.backend.click_control(rv.handle, ControlSpec(name=exp_b, control_type="Button"))
                    steps.append(f"clicked:{exp_b}")
                    break
                except Exception:
                    continue
            time.sleep(0.45)
            edlg = self._wait_for_dialog(main, timeout=4.0)
            if edlg is not None and edlg.handle != rv.handle:
                if edlg.class_name == "#32770":
                    save_h = edlg.handle
                    self.backend.complete_file_dialog(save_h, str(out_p.resolve()), mode="save")
                    steps.append("completed_save_dialog")
                    wait_f_dl = time.time() + 4.5
                    while time.time() < wait_f_dl:
                        time.sleep(0.15)
                        cur_ed = self.backend.get_active_dialog(main.handle, main.pid)
                        if cur_ed is not None and cur_ed.handle not in (rv.handle, save_h):
                            for ok_p in ("Yes", "&Yes", "OK", "&OK"):
                                try:
                                    self.backend.click_control(cur_ed.handle, ControlSpec(name=ok_p, control_type="Button"))
                                    steps.append(f"confirmed_export_popup:{cur_ed.title}:{ok_p}")
                                    break
                                except Exception:
                                    continue
                        if any(
                            cand.is_file() and cand.stat().st_size > 0
                            for cand in (out_p, out_p.parent / f"{stem}.csv", out_p.parent / f"{stem}.CSV")
                        ):
                            break
                else:
                    ectrls = self.backend._enum_hwnd_controls(edlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    edits = sorted(
                        [c for c in ectrls if c.enabled and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")],
                        key=lambda c: c.rect.top,
                    )
                    if len(edits) >= 2:
                        self.backend._set_vcl_edit_text(edits[0], folder)  # type: ignore[attr-defined]
                        self.backend._set_vcl_edit_text(edits[1], stem)  # type: ignore[attr-defined]
                    for okb in ("Export", "OK", "&OK"):
                        try:
                            self.backend.click_control(edlg.handle, ControlSpec(name=okb, control_type="Button"))
                            steps.append(f"export_sub:{okb}")
                            break
                        except Exception:
                            continue
                    time.sleep(0.6)
        finally:
            self._dismiss_dialogs(main, max_rounds=5)

        actual_csv: Path | None = None
        for cand in (out_p, out_p.parent / f"{stem}.csv", out_p.parent / f"{stem}.CSV"):
            if cand.is_file() and cand.stat().st_size > 0:
                actual_csv = cand
                break
        parsed = parse_recipe_csv(actual_csv) if actual_csv else {"column_count": 0, "row_count": 0, "columns": [], "rows": []}
        self.safety.record_audit("cmore_export_recipe_sheet", target=str(actual_csv or out_p), details={"sheet": chosen_sheet})
        return {
            "ok": actual_csv is not None,
            "exported_path": str(actual_csv) if actual_csv else None,
            "sheet_name": chosen_sheet,
            "steps": steps,
            **parsed,
        }

    def manage_recipe_sheets(
        self,
        action: str = "list",
        *,
        sheet_name: str | None = None,
        new_name: str | None = None,
    ) -> dict[str, Any]:
        """List, delete, or rename Recipe Sheets inside Database -> Recipe (40401, VCL TfrmRecipeView)."""
        act = action.strip().lower()
        if act not in ("list", "delete", "rename"):
            raise ValueError(f"manage_recipe_sheets action must be 'list', 'delete', or 'rename' (got {action!r}).")
        if act in ("delete", "rename") and not sheet_name:
            raise ValueError(f"action={act!r} requires sheet_name.")
        if act == "rename" and not new_name:
            raise ValueError("action='rename' requires new_name.")
        if act != "list":
            self.safety.check_write_allowed("cmore_manage_recipe_sheets", target=f"{act}:{sheet_name}", is_live_panel_action=False)

        main = self._require_main_window()
        if self._is_mock_backend():
            sheets: list[str] = getattr(self.backend, "_mock_recipe_sheets", ["RECIPE1"])
            if act == "list":
                return {"ok": True, "count": len(sheets), "sheets": [{"name": s} for s in sheets]}
            if act == "delete":
                sheets[:] = [s for s in sheets if s.lower() != str(sheet_name).strip().lower()]
                return {"ok": True, "action": "delete", "deleted": sheet_name, "sheets": list(sheets)}
            if act == "rename":
                for idx_s, s in enumerate(sheets):
                    if s.lower() == str(sheet_name).strip().lower():
                        sheets[idx_s] = str(new_name).strip()
                return {"ok": True, "action": "rename", "old_name": sheet_name, "new_name": new_name, "sheets": list(sheets)}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["database.recipe"])  # 40401
        rv = self._wait_for_dialog(main, timeout=4.5)
        if rv is None:
            raise UIAutomationError("Recipe Database dialog (40401) did not appear.")

        try:
            hctrls = self.backend._enum_hwnd_controls(rv.handle, visible_only=True)  # type: ignore[attr-defined]
            lv = next((c for c in hctrls if "listview" in c.class_name.lower()), None)
            rows = self.backend.read_win32_listview_table(lv.hwnd, main.pid, ncols=4) if lv else []  # type: ignore[attr-defined]
            sheet_list: list[dict[str, Any]] = []
            for i, r in enumerate(rows):
                c0 = (r[0] or "").strip()
                c1 = (r[1] or "").strip() if len(r) > 1 else ""
                c2 = (r[2] or "").strip() if len(r) > 2 else ""
                if not c0 and not c1:
                    continue
                if c0.isdigit() and c1:
                    sheet_list.append({"index": i, "sheet_number": int(c0), "name": c1, "memory_size": c2})
                else:
                    sheet_list.append({"index": i, "sheet_number": i + 1, "name": c0, "rows": c1, "columns": c2})
            if act == "list":
                return {"ok": True, "count": len(sheet_list), "sheets": sheet_list}

            hit = next((s for s in sheet_list if s["name"].lower() == str(sheet_name).strip().lower()), None)
            if hit is None:
                return {"ok": False, "error": f"Recipe Sheet {sheet_name!r} not found.", "available": [s["name"] for s in sheet_list]}

            if lv is not None:
                pt = self.backend.get_win32_listview_item_screen_center(lv.hwnd, main.pid, int(hit["index"]))  # type: ignore[attr-defined]
                if pt:
                    self.backend.click_screen(pt[0], pt[1])
                    time.sleep(0.15)

            if act == "delete":
                self.backend.click_control(rv.handle, ControlSpec(name="Delete", control_type="Button"))
                time.sleep(0.25)
                sub = self.backend.get_active_dialog(main.handle, main.pid)
                if sub and sub.handle != rv.handle:
                    for ybn in ("Yes", "&Yes", "OK"):
                        try:
                            self.backend.click_control(sub.handle, ControlSpec(name=ybn, control_type="Button"))
                            break
                        except Exception:
                            continue
                    time.sleep(0.2)
                return {"ok": True, "action": "delete", "deleted": hit["name"]}

            if act == "rename":
                for ebn in ("Edit...", "Edit"):
                    try:
                        self.backend.click_control(rv.handle, ControlSpec(name=ebn, control_type="Button"))
                        break
                    except Exception:
                        continue
                time.sleep(0.35)
                ed_sub = self.backend.get_active_dialog(main.handle, main.pid)
                if ed_sub and ed_sub.handle != rv.handle:
                    ectrls = self.backend._enum_hwnd_controls(ed_sub.handle, visible_only=True)  # type: ignore[attr-defined]
                    eds = sorted([c for c in ectrls if c.enabled and "edit" in c.class_name.lower()], key=lambda c: c.rect.top)
                    if eds:
                        self.backend._set_vcl_edit_text(eds[0], str(new_name).strip())  # type: ignore[attr-defined]
                    self._confirm_dialog_ok_and_wait_closed(main, ed_sub.handle, timeout=2.5)
                return {"ok": True, "action": "rename", "old_name": hit["name"], "new_name": str(new_name).strip()}
        finally:
            self._dismiss_dialogs(main, max_rounds=4)
        return {"ok": False}

    # -------------------------------------------------------------------------
    # Panel & Project Setup Subsystems (Panel Manager, Multi-PLC, Network, Passwords, Languages, Clock/Protection, Data Logging)
    # -------------------------------------------------------------------------

    def configure_panel_manager(
        self,
        *,
        panel_model: str | None = None,
        start_screen: int | None = None,
        screen_saver_minutes: int | None = None,
        default_language: int | None = None,
        device_name: str = "DEV001",
        plc_protocol: str | None = None,
        plc_ip: str | None = None,
        plc_port: int | None = None,
        poll_time_ms: int | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> Panel Manager (40404, PanelMgr.dll Dlg 3003) for EA7 panel settings and DEV001 PLC protocol/IP/port."""
        if panel_model:
            mk = panel_model.strip().upper()
            if mk.startswith("EA9-"):
                raise ValueError(f"Panel model {panel_model!r} is an EA9 model; valid EA7 models: {', '.join(sorted(CMORE_PANEL_MODELS))}.")
            if mk not in CMORE_PANEL_MODELS:
                raise ValueError(f"Unknown EA7 panel model {panel_model!r}.")
        if plc_protocol:
            for ea9_pid, ea9_msg in EA9_ONLY_PROTOCOLS.items():
                if str(ea9_pid) == str(plc_protocol).strip() or "symbolic" in str(plc_protocol).lower() or "micro800" in str(plc_protocol).lower():
                    raise ValueError(ea9_msg)

        self.safety.check_write_allowed("cmore_configure_panel_manager", target="setup.panel_manager", is_live_panel_action=False)
        main = self._require_main_window()
        if self._is_mock_backend():
            return {
                "ok": True,
                "applied": [
                    f"{k}:{v}"
                    for k, v in (
                        ("panel_model", panel_model),
                        ("start_screen", start_screen),
                        ("default_language", default_language),
                        ("device_name", device_name),
                        ("plc_protocol", plc_protocol),
                        ("plc_ip", plc_ip),
                        ("plc_port", plc_port),
                    )
                    if v is not None
                ],
                "state": self.get_state(),
            }

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.panel_manager"])  # 40404
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Panel Manager dialog (40404) did not appear.")

        applied: list[str] = []
        try:
            tree_items = [
                c
                for c in self.backend.inspect_controls(dlg.handle, max_depth=5, max_controls=150)
                if c.get("control_type") == "TreeItem"
            ]

            # 1. Panel settings node (root or 'EA7-...')
            if any(v is not None for v in (panel_model, start_screen, screen_saver_minutes, default_language)):
                pnl_node = next(
                    (t for t in tree_items if "ea7" in str(t.get("name") or "").lower() or "panel" in str(t.get("name") or "").lower()),
                    tree_items[0] if tree_items else None,
                )
                if pnl_node:
                    self.backend.click_screen(int(pnl_node["center_x"]), int(pnl_node["center_y"]))
                    time.sleep(0.20)
                hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                combos = sorted([c for c in hctrls if c.enabled and "combo" in c.class_name.lower()], key=lambda c: c.rect.top)
                if panel_model:
                    for cb in combos:
                        if self.backend._send_msg_timeout(cb.hwnd, 0x014C, -1, "EA7-") >= 0:  # type: ignore[attr-defined]
                            if self.backend._select_combo_hwnd_text(cb.hwnd, panel_model.strip().upper()) >= 0:  # type: ignore[attr-defined]
                                applied.append(f"panel_model:{panel_model.strip().upper()}")
                                time.sleep(0.2)
                                # Confirm panel resolution conversion prompt if popped
                                sub = self.backend.get_active_dialog(main.handle, main.pid)
                                if sub and sub.handle != dlg.handle:
                                    for ybn in ("Yes", "&Yes", "OK"):
                                        try:
                                            self.backend.click_control(sub.handle, ControlSpec(name=ybn, control_type="Button"))
                                            break
                                        except Exception:
                                            continue
                                    time.sleep(0.2)
                            break
                if default_language is not None:
                    for cb in combos:
                        if self.backend._send_msg_timeout(cb.hwnd, 0x014C, -1, "Language") >= 0:  # type: ignore[attr-defined]
                            if self.backend._select_combo_hwnd_text(cb.hwnd, f"Language {int(default_language)}") >= 0:  # type: ignore[attr-defined]
                                applied.append(f"default_language:{int(default_language)}")
                            break
                if start_screen is not None:
                    edits = sorted([c for c in hctrls if c.enabled and c.class_name == "Edit"], key=lambda c: c.rect.top)
                    if edits:
                        self.backend._set_vcl_edit_text(edits[0], str(int(start_screen)))  # type: ignore[attr-defined]
                        applied.append(f"start_screen:{int(start_screen)}")

            # 2. Device node (DEV001)
            if any(v is not None for v in (plc_protocol, plc_ip, plc_port, poll_time_ms)):
                tree_items = [
                    c
                    for c in self.backend.inspect_controls(dlg.handle, max_depth=5, max_controls=150)
                    if c.get("control_type") == "TreeItem"
                ]
                dev_node = next(
                    (t for t in tree_items if device_name.strip().lower() in str(t.get("name") or "").lower()),
                    None,
                )
                if dev_node:
                    self.backend.click_screen(int(dev_node["center_x"]), int(dev_node["center_y"]))
                    time.sleep(0.20)
                hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                if plc_protocol:
                    proto_str = str(plc_protocol).strip()
                    if proto_str.isdigit() and int(proto_str) in CMORE_PROTOCOLS:
                        proto_str = CMORE_PROTOCOLS[int(proto_str)]["name"]
                    for cb in [c for c in hctrls if c.enabled and "combo" in c.class_name.lower()]:
                        if self.backend._select_combo_hwnd_text(cb.hwnd, proto_str) >= 0:  # type: ignore[attr-defined]
                            applied.append(f"plc_protocol:{proto_str}")
                            time.sleep(0.20)
                            sub = self.backend.get_active_dialog(main.handle, main.pid)
                            if sub and sub.handle != dlg.handle:
                                for ybn in ("Yes", "&Yes", "OK"):
                                    try:
                                        self.backend.click_control(sub.handle, ControlSpec(name=ybn, control_type="Button"))
                                        break
                                    except Exception:
                                        continue
                                time.sleep(0.20)
                            break
                hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                # IP Address control: either SysIPAddress32 (4 child Edit fields) or single Edit
                if plc_ip:
                    ip_octets = [x.strip() for x in plc_ip.strip().split(".")]
                    ip_ctrl = next((c for c in hctrls if c.class_name == "SysIPAddress32"), None)
                    if ip_ctrl is not None and len(ip_octets) == 4:
                        sub_eds = sorted(
                            [
                                c
                                for c in hctrls
                                if c.class_name == "Edit"
                                and ip_ctrl.rect.left <= c.rect.left <= ip_ctrl.rect.right
                                and ip_ctrl.rect.top <= c.rect.top <= ip_ctrl.rect.bottom
                            ],
                            key=lambda c: c.rect.left,
                        )
                        for idx_o, ed_o in enumerate(sub_eds[:4]):
                            self.backend._set_vcl_edit_text(ed_o, ip_octets[idx_o])  # type: ignore[attr-defined]
                        applied.append(f"plc_ip:{plc_ip}")
                    else:
                        eds = sorted([c for c in hctrls if c.enabled and "edit" in c.class_name.lower()], key=lambda c: c.rect.top)
                        for ed in eds:
                            if "." in (ed.text or "") or ed.text.strip() == "":
                                self.backend._set_vcl_edit_text(ed, plc_ip.strip())  # type: ignore[attr-defined]
                                applied.append(f"plc_ip:{plc_ip}")
                                break
                if plc_port is not None:
                    ip_rects = [c.rect for c in hctrls if c.class_name == "SysIPAddress32"]
                    port_eds = [
                        c
                        for c in hctrls
                        if c.enabled
                        and c.class_name == "Edit"
                        and not any(ir.left <= c.rect.left <= ir.right and ir.top <= c.rect.top <= ir.bottom for ir in ip_rects)
                    ]
                    port_eds.sort(key=lambda c: c.rect.top)
                    for pe in port_eds:
                        if pe.text.strip().isdigit() and int(pe.text.strip()) >= 100:
                            self.backend._set_vcl_edit_text(pe, str(int(plc_port)))  # type: ignore[attr-defined]
                            applied.append(f"plc_port:{int(plc_port)}")
                            break

            self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)
        finally:
            self._dismiss_dialogs(main, max_rounds=4)

        self.safety.record_audit("cmore_configure_panel_manager", target=device_name, details={"applied": applied})
        return {"ok": True, "applied": applied, "state": self.get_state()}

    def manage_plc_devices(
        self,
        action: str = "list",
        *,
        device_name: str = "DEV001",
        port: str = "Ethernet",
        plc_protocol: str | int | None = None,
        plc_ip: str | None = None,
        plc_port: int | None = None,
        poll_time_ms: int | None = None,
        baud_rate: int | str | None = None,
        parity: str | None = None,
        stop_bits: int | str | None = None,
        station_number: int | None = None,
        new_name: str | None = None,
    ) -> dict[str, Any]:
        """List, add (DEV002+ on Ethernet or Serial), configure, rename, or delete PLC devices in Setup -> Panel Manager (40404)."""
        act = action.strip().lower()
        if act not in ("list", "add", "configure", "rename", "delete"):
            raise ValueError(f"Unsupported manage_plc_devices action {action!r}. Valid: list, add, configure, rename, delete.")
        if plc_protocol is not None:
            if str(plc_protocol).strip().isdigit() and int(str(plc_protocol).strip()) in EA9_ONLY_PROTOCOLS:
                raise ValueError(EA9_ONLY_PROTOCOLS[int(str(plc_protocol).strip())])
            for _pid_k, msg_e in EA9_ONLY_PROTOCOLS.items():
                if "symbolic" in str(plc_protocol).lower() or "micro800" in str(plc_protocol).lower():
                    raise ValueError(msg_e)
        if act != "list":
            self.safety.check_write_allowed("cmore_manage_plc_devices", target=f"{act}:{device_name}", is_live_panel_action=False)

        main = self._require_main_window()
        if self._is_mock_backend():
            devs: list[dict[str, Any]] = getattr(
                self.backend,
                "_mock_plc_devices",
                [{"device_name": "DEV001", "port": "Ethernet", "protocol": "Do-more Ethernet"}],
            )
            self.backend._mock_plc_devices = devs  # type: ignore[attr-defined]
            if act == "list":
                return {"ok": True, "count": len(devs), "devices": list(devs)}
            if act == "add":
                rec = {"device_name": device_name, "port": port, "protocol": str(plc_protocol or "Modicon Modbus TCP/IP Ethernet"), "plc_ip": plc_ip}
                devs.append(rec)
                return {"ok": True, "action": "add", "device": rec}
            if act == "configure":
                return self.configure_panel_manager(device_name=device_name, plc_protocol=str(plc_protocol) if plc_protocol else None, plc_ip=plc_ip, plc_port=plc_port)
            if act == "rename" and new_name:
                for d in devs:
                    if d["device_name"].lower() == device_name.lower():
                        d["device_name"] = new_name
                return {"ok": True, "action": "rename", "old_name": device_name, "new_name": new_name}
            if act == "delete":
                devs[:] = [d for d in devs if d["device_name"].lower() != device_name.lower()]
                return {"ok": True, "action": "delete", "deleted": device_name}

        if act == "configure":
            return self.configure_panel_manager(
                device_name=device_name,
                plc_protocol=str(plc_protocol) if plc_protocol is not None else None,
                plc_ip=plc_ip,
                plc_port=plc_port,
                poll_time_ms=poll_time_ms,
            )

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.panel_manager"])  # 40404
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Panel Manager dialog (40404) did not appear.")

        try:
            tree_items = [
                c
                for c in self.backend.inspect_controls(dlg.handle, max_depth=6, max_controls=180)
                if c.get("control_type") == "TreeItem"
            ]
            if act == "list":
                devices = [
                    {"name": str(t.get("name") or "")}
                    for t in tree_items
                    if str(t.get("name") or "").strip()
                    and not str(t.get("name") or "").lower().startswith(("ea7-", "panel", "ethernet", "com ", "serial"))
                ]
                return {"ok": True, "count": len(devices), "devices": devices, "tree_nodes": [t.get("name") for t in tree_items]}

            if act == "add":
                port_node = next(
                    (t for t in tree_items if port.strip().lower() in str(t.get("name") or "").lower()),
                    None,
                )
                if port_node:
                    self.backend.click_screen(int(port_node["center_x"]), int(port_node["center_y"]), right=True)
                    time.sleep(0.15)
                    self.backend.send_keys(dlg.handle, "{DOWN}{ENTER}", focus_first=False)
                    time.sleep(0.35)
                self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)
                self._dismiss_dialogs(main, max_rounds=3)
                if any(v is not None for v in (plc_protocol, plc_ip, plc_port)):
                    self.configure_panel_manager(
                        device_name=device_name,
                        plc_protocol=str(plc_protocol) if plc_protocol is not None else None,
                        plc_ip=plc_ip,
                        plc_port=plc_port,
                    )
                return {"ok": True, "action": "add", "device_name": device_name, "port": port}

            dev_node = next((t for t in tree_items if device_name.strip().lower() in str(t.get("name") or "").lower()), None)
            if dev_node is None:
                return {"ok": False, "error": f"Device {device_name!r} not found in Panel Manager tree."}

            if act == "delete":
                self.backend.click_screen(int(dev_node["center_x"]), int(dev_node["center_y"]), right=True)
                time.sleep(0.15)
                self.backend.send_keys(dlg.handle, "d{ENTER}", focus_first=False)
                time.sleep(0.30)
                sub = self.backend.get_active_dialog(main.handle, main.pid)
                if sub and sub.handle != dlg.handle:
                    for ybn in ("Yes", "&Yes", "OK"):
                        try:
                            self.backend.click_control(sub.handle, ControlSpec(name=ybn, control_type="Button"))
                            break
                        except Exception:
                            continue
                self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)
                return {"ok": True, "action": "delete", "deleted": device_name}

            if act == "rename" and new_name:
                self.backend.click_screen(int(dev_node["center_x"]), int(dev_node["center_y"]))
                time.sleep(0.20)
                hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                eds = sorted([c for c in hctrls if c.enabled and c.class_name == "Edit"], key=lambda c: c.rect.top)
                if eds:
                    self.backend._set_vcl_edit_text(eds[0], new_name.strip())  # type: ignore[attr-defined]
                self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)
                return {"ok": True, "action": "rename", "old_name": device_name, "new_name": new_name.strip()}
        finally:
            self._dismiss_dialogs(main, max_rounds=4)
        return {"ok": False}

    def configure_panel_network(
        self,
        *,
        panel_name: str | None = None,
        ethernet_port: int = 1,
        use_dhcp: bool | None = None,
        ip_address: str | None = None,
        subnet_mask: str | None = None,
        gateway: str | None = None,
        dns_preferred: str | None = None,
        port2_use_dhcp: bool | None = None,
        port2_ip_address: str | None = None,
        port2_subnet_mask: str | None = None,
        web_server_enabled: bool | None = None,
        web_port: int | None = None,
        web_https: bool | None = None,
        ftp_enabled: bool | None = None,
        ftp_port: int | None = None,
        smtp_server: str | None = None,
        smtp_port: int | None = None,
        email_from: str | None = None,
        remote_access_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> Panel Network (40409, VCL TfrmNetwork) across General, Ethernet Port, CF1 SLOT (EA-ECOM), DNS, Web, FTP, Email, and Remote Access."""
        self.safety.check_write_allowed("cmore_configure_panel_network", target="setup.touch_panel_network", is_live_panel_action=False)
        warnings: list[str] = []
        if web_https is True:
            warnings.append("C-more Ver 2.78 SP2 (EA7) supports HTTP Web Server only (HTTPS was added in C-more EA9).")

        main = self._require_main_window()
        if self._is_mock_backend():
            return {
                "ok": True,
                "applied": [
                    f"{k}:{v}"
                    for k, v in (
                        ("panel_name", panel_name),
                        ("ip_address", ip_address),
                        ("port2_ip_address", port2_ip_address),
                        ("web_server_enabled", web_server_enabled),
                        ("ftp_enabled", ftp_enabled),
                        ("smtp_server", smtp_server),
                        ("remote_access_enabled", remote_access_enabled),
                    )
                    if v is not None
                ],
                "warnings": warnings,
                "state": self.get_state(),
            }

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.touch_panel_network"])  # 40409
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Panel Network dialog (40409, TfrmNetwork) did not appear.")

        applied: list[str] = []
        try:
            def _apply_eth_tab(tab_lbl: str, dhcp: bool | None, ip: str | None, mask: str | None, gw: str | None, label_prefix: str) -> None:
                if all(x is None for x in (dhcp, ip, mask, gw)):
                    return
                if self.backend._switch_vcl_tab(dlg.handle, tab_lbl):  # type: ignore[attr-defined]
                    ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    cbs = sorted([c for c in ctrls if c.class_name == "TCheckBox"], key=lambda c: c.rect.top)
                    if cbs:
                        self.backend._set_checkbox_hwnd(cbs[0].hwnd, True)  # type: ignore[attr-defined]
                        time.sleep(0.06)
                    want_dhcp = False if (dhcp is None and ip is not None) else dhcp
                    if want_dhcp is not None:
                        ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                        for c in ctrls:
                            if c.class_name == "TRadioButton":
                                low = c.text.lower()
                                is_dhcp_radio = "obtain" in low or ("dhcp" in low and "not" not in low)
                                is_static_radio = "following" in low or "specify" in low or "manual" in low or "static" in low or "ip address" in low
                                if (want_dhcp and is_dhcp_radio) or (not want_dhcp and is_static_radio):
                                    self.backend._user32.PostMessageW(c.hwnd, 0x00F5, 0, 0)  # type: ignore[attr-defined]
                                    applied.append(f"{label_prefix}_dhcp:{want_dhcp}")
                                    time.sleep(0.06)
                                    break
                    ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    eds = sorted([c for c in ctrls if c.enabled and c.class_name in ("TEdit", "TTntEdit.UnicodeClass")], key=lambda c: c.rect.top)
                    if ip is not None and len(eds) >= 1:
                        self.backend._set_vcl_edit_text(eds[0], ip.strip())  # type: ignore[attr-defined]
                        applied.append(f"{label_prefix}_ip:{ip.strip()}")
                    if mask is not None and len(eds) >= 2:
                        self.backend._set_vcl_edit_text(eds[1], mask.strip())  # type: ignore[attr-defined]
                        applied.append(f"{label_prefix}_mask:{mask.strip()}")
                    if gw is not None and len(eds) >= 3:
                        self.backend._set_vcl_edit_text(eds[2], gw.strip())  # type: ignore[attr-defined]
                        applied.append(f"{label_prefix}_gateway:{gw.strip()}")

            if panel_name is not None:
                self.backend._switch_vcl_tab(dlg.handle, "General")  # type: ignore[attr-defined]
                ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                cbs = sorted([c for c in ctrls if c.class_name == "TCheckBox"], key=lambda c: c.rect.top)
                if cbs:
                    self.backend._set_checkbox_hwnd(cbs[0].hwnd, bool(panel_name.strip()))  # type: ignore[attr-defined]
                    time.sleep(0.06)
                ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                eds = sorted([c for c in ctrls if c.enabled and c.class_name in ("TEdit", "TTntEdit.UnicodeClass")], key=lambda c: c.rect.top)
                if eds and panel_name.strip():
                    self.backend._set_vcl_edit_text(eds[0], panel_name.strip())  # type: ignore[attr-defined]
                    applied.append(f"panel_name:{panel_name.strip()}")

            if ethernet_port == 2:
                _apply_eth_tab("CF1", use_dhcp, ip_address, subnet_mask, gateway, "port2")
            else:
                _apply_eth_tab("Ethernet", use_dhcp, ip_address, subnet_mask, gateway, "port1")
            _apply_eth_tab("CF1", port2_use_dhcp, port2_ip_address, port2_subnet_mask, None, "port2")

            if dns_preferred is not None and self.backend._switch_vcl_tab(dlg.handle, "DNS"):  # type: ignore[attr-defined]
                ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                for c in ctrls:
                    if c.class_name == "TCheckBox":
                        self.backend._set_checkbox_hwnd(c.hwnd, True)  # type: ignore[attr-defined]
                        time.sleep(0.05)
                        break
                eds = sorted([c for c in self.backend._enum_hwnd_controls(dlg.handle, visible_only=True) if c.enabled and c.class_name == "TEdit"], key=lambda c: c.rect.top)  # type: ignore[attr-defined]
                if eds:
                    self.backend._set_vcl_edit_text(eds[0], dns_preferred.strip())  # type: ignore[attr-defined]
                    applied.append(f"dns_preferred:{dns_preferred.strip()}")

            for tab_nm, flag_val, port_val, key_lbl in (
                ("Web", web_server_enabled, web_port, "web_server"),
                ("FTP", ftp_enabled, ftp_port, "ftp"),
                ("Remote", remote_access_enabled, None, "remote_access"),
            ):
                if (flag_val is not None or port_val is not None) and self.backend._switch_vcl_tab(dlg.handle, tab_nm):  # type: ignore[attr-defined]
                    ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    if flag_val is not None:
                        cbs = sorted([c for c in ctrls if c.class_name == "TCheckBox"], key=lambda c: c.rect.top)
                        if cbs:
                            self.backend._set_checkbox_hwnd(cbs[0].hwnd, bool(flag_val))  # type: ignore[attr-defined]
                            applied.append(f"{key_lbl}:{bool(flag_val)}")
                            time.sleep(0.05)
                    if port_val is not None:
                        eds = sorted([c for c in self.backend._enum_hwnd_controls(dlg.handle, visible_only=True) if c.enabled and c.class_name == "TEdit"], key=lambda c: c.rect.top)  # type: ignore[attr-defined]
                        for ed in eds:
                            if ed.text.strip().isdigit():
                                self.backend._set_vcl_edit_text(ed, str(int(port_val)))  # type: ignore[attr-defined]
                                applied.append(f"{key_lbl}_port:{int(port_val)}")
                                break

            if any(x is not None for x in (smtp_server, smtp_port, email_from)) and self.backend._switch_vcl_tab(dlg.handle, "Email"):  # type: ignore[attr-defined]
                ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                cbs = sorted([c for c in ctrls if c.class_name == "TCheckBox"], key=lambda c: c.rect.top)
                if cbs:
                    self.backend._set_checkbox_hwnd(cbs[0].hwnd, True)  # type: ignore[attr-defined]
                    time.sleep(0.06)
                ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                eds = sorted([c for c in ctrls if c.enabled and c.class_name in ("TEdit", "TTntEdit.UnicodeClass")], key=lambda c: c.rect.top)
                if smtp_server and len(eds) >= 1:
                    self.backend._set_vcl_edit_text(eds[0], smtp_server.strip())  # type: ignore[attr-defined]
                    applied.append(f"smtp_server:{smtp_server.strip()}")
                if email_from and len(eds) >= 2:
                    self.backend._set_vcl_edit_text(eds[1], email_from.strip())  # type: ignore[attr-defined]
                    applied.append(f"email_from:{email_from.strip()}")

            self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)
        finally:
            self._dismiss_dialogs(main, max_rounds=4)

        self.safety.record_audit("cmore_configure_panel_network", target="panel_network", details={"applied": applied})
        return {"ok": True, "applied": applied, "warnings": warnings, "state": self.get_state()}

    def configure_passwords(
        self,
        *,
        groups: list[dict[str, Any]] | None = None,
        keypad_type: str | None = None,
        clear_unspecified: bool = False,
    ) -> dict[str, Any]:
        """Automate Setup -> Configure Password (40406, VCL TfrmPrjAt_Password) for Password Groups 1..8."""
        if groups is not None or clear_unspecified:
            self.safety.check_write_allowed("cmore_configure_passwords", target="setup.configure_password", is_live_panel_action=False)

        main = self._require_main_window()
        if self._is_mock_backend():
            store: list[dict[str, Any]] = getattr(
                self.backend,
                "_mock_passwords",
                [{"group": i, "name": f"Group{i}", "password": "", "password_tag": ""} for i in range(1, 9)],
            )
            if groups:
                for g in groups:
                    gnum = int(g.get("group") or g.get("group_number") or g.get("slot") or 1)
                    if 1 <= gnum <= 8:
                        store[gnum - 1] = {
                            "group": gnum,
                            "name": "" if g.get("enabled") is False else str(g.get("name", f"Group{gnum}")),
                            "password": str(g.get("password", g.get("pin", ""))),
                            "password_tag": str(g.get("password_tag", g.get("tag_name", ""))),
                        }
            self.backend._mock_passwords = store  # type: ignore[attr-defined]
            return {"ok": True, "groups": list(store)}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.configure_password"])  # 40406
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Configure Password dialog (40406, TfrmPrjAt_Password) did not appear.")

        applied: list[str] = []
        readback: list[dict[str, Any]] = []
        try:
            def _collect_slots() -> list[dict[str, Any]]:
                ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                gboxes = [
                    c for c in ctrls if c.class_name == "TGroupBox" and re.search(r"password\s*[1-8]", c.text, re.IGNORECASE)
                ]
                gboxes.sort(key=lambda g: int(re.search(r"([1-8])", g.text).group(1)))  # type: ignore[union-attr]
                slots = []
                for idx_g, gb in enumerate(gboxes[:8], start=1):
                    in_gb = [
                        c
                        for c in ctrls
                        if gb.rect.left <= c.rect.left <= gb.rect.right and gb.rect.top <= c.rect.top <= gb.rect.bottom and c.hwnd != gb.hwnd
                    ]
                    nm_ed = next((c for c in in_gb if c.class_name == "TTntEdit.UnicodeClass"), None)
                    pw_ed = next((c for c in in_gb if c.class_name == "TEdit"), None)
                    tag_cb = next((c for c in in_gb if "combo" in c.class_name.lower()), None)
                    radios = sorted([c for c in in_gb if c.class_name == "TRadioButton"], key=lambda c: c.rect.top)
                    slots.append({"group": idx_g, "name_ed": nm_ed, "pw_ed": pw_ed, "tag_cb": tag_cb, "radios": radios})
                return slots

            slots = _collect_slots()
            if groups or clear_unspecified:
                by_num: dict[int, dict[str, Any]] = {}
                for idx_i, g in enumerate(groups or [], start=1):
                    gn = int(g.get("group") or g.get("group_number") or g.get("slot") or idx_i)
                    if not (1 <= gn <= 8):
                        raise ValueError(f"Password group must be 1..8 (got {gn}).")
                    by_num[gn] = g

                for sl in slots:
                    gn = sl["group"]
                    spec_g = by_num.get(gn)
                    if spec_g is None and not clear_unspecified:
                        continue
                    if spec_g is None or spec_g.get("enabled") is False:
                        if sl["name_ed"]:
                            self.backend._set_vcl_edit_text(sl["name_ed"], "")  # type: ignore[attr-defined]
                        if sl["pw_ed"] and sl["pw_ed"].enabled:
                            self.backend._set_vcl_edit_text(sl["pw_ed"], "")  # type: ignore[attr-defined]
                        applied.append(f"cleared_group:{gn}")
                        continue

                    g_name = spec_g.get("name")
                    if g_name is not None and sl["name_ed"]:
                        self.backend._set_vcl_edit_text(sl["name_ed"], str(g_name))  # type: ignore[attr-defined]
                        applied.append(f"group[{gn}].name:{g_name}")

                    pw_tag = spec_g.get("password_tag") or spec_g.get("tag_name")
                    pw_val = spec_g.get("password") if spec_g.get("password") is not None else spec_g.get("pin")
                    if pw_tag:
                        if len(sl["radios"]) >= 2:
                            self.backend._user32.PostMessageW(sl["radios"][1].hwnd, 0x00F5, 0, 0)  # type: ignore[attr-defined]
                            time.sleep(0.05)
                        if sl["tag_cb"]:
                            self.backend._select_combo_hwnd_text(sl["tag_cb"].hwnd, str(pw_tag))  # type: ignore[attr-defined]
                            applied.append(f"group[{gn}].tag:{pw_tag}")
                    elif pw_val is not None:
                        if len(sl["radios"]) >= 1:
                            self.backend._user32.PostMessageW(sl["radios"][0].hwnd, 0x00F5, 0, 0)  # type: ignore[attr-defined]
                            time.sleep(0.05)
                        if sl["pw_ed"]:
                            self.backend._set_vcl_edit_text(sl["pw_ed"], str(pw_val))  # type: ignore[attr-defined]
                            applied.append(f"group[{gn}].pin_set:True")

            slots = _collect_slots()
            for sl in slots:
                readback.append(
                    {
                        "group": sl["group"],
                        "name": self.backend._get_hwnd_text(sl["name_ed"].hwnd).strip() if sl["name_ed"] else "",  # type: ignore[attr-defined]
                        "password_tag": self.backend._read_combo_hwnd(sl["tag_cb"].hwnd) if sl["tag_cb"] else "",  # type: ignore[attr-defined]
                    }
                )

            if groups is not None or clear_unspecified:
                self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.0)
            else:
                self.backend.click_control(dlg.handle, ControlSpec(name="Cancel", control_type="Button"))
        finally:
            self._dismiss_dialogs(main, max_rounds=3)

        return {"ok": True, "applied": applied, "groups": readback}

    def configure_languages(
        self,
        *,
        languages: list[dict[str, Any]] | None = None,
        default_language: int | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> Language (40407, VCL TfrmSetup2_Language) for Language Slots 1..9."""
        if languages is not None or default_language is not None:
            self.safety.check_write_allowed("cmore_configure_languages", target="setup.language", is_live_panel_action=False)

        main = self._require_main_window()
        if self._is_mock_backend():
            langs: list[dict[str, Any]] = getattr(
                self.backend,
                "_mock_languages",
                [{"slot": i, "name": "English" if i == 1 else f"Language{i}", "system_language": "English", "font": "Arial"} for i in range(1, 10)],
            )
            if languages:
                for l_in in languages:
                    sl = int(l_in.get("slot") or l_in.get("language_number") or 1)
                    if 1 <= sl <= 9:
                        if l_in.get("name"):
                            langs[sl - 1]["name"] = str(l_in["name"])
                        if l_in.get("system_language"):
                            langs[sl - 1]["system_language"] = str(l_in["system_language"]).split("(")[0].strip()
                        if l_in.get("font"):
                            langs[sl - 1]["font"] = str(l_in["font"])
            self.backend._mock_languages = langs  # type: ignore[attr-defined]
            return {"ok": True, "languages": list(langs), "default_language": default_language or 1}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.language"])  # 40407
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Language Setup dialog (40407, TfrmSetup2_Language) did not appear.")

        applied: list[str] = []
        readback: list[dict[str, Any]] = []
        try:
            def _sort_two_col(items: list[Any]) -> list[Any]:
                if len(items) <= 1:
                    return items
                min_x = min(c.rect.left for c in items)
                max_x = max(c.rect.left for c in items)
                if (max_x - min_x) > 120:
                    mid_x = (min_x + max_x) // 2
                    return sorted(items, key=lambda c: (0 if c.rect.left <= mid_x else 1, c.rect.top))
                return sorted(items, key=lambda c: c.rect.top)

            ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            name_eds = _sort_two_col([c for c in ctrls if c.class_name == "TTntEdit.UnicodeClass"])
            sys_cbs = _sort_two_col([c for c in ctrls if c.class_name == "TComboBox"])
            font_cbs = _sort_two_col([c for c in ctrls if c.class_name == "TTntComboBox.UnicodeClass"])

            if languages:
                for idx_l, l_in in enumerate(languages, start=1):
                    sl = int(l_in.get("slot") or l_in.get("language_number") or idx_l)
                    if not (1 <= sl <= 9):
                        raise ValueError(f"Language slot must be 1..9 (got {sl}).")
                    ri = sl - 1
                    if l_in.get("name") is not None and ri < len(name_eds):
                        self.backend._set_vcl_edit_text(name_eds[ri], str(l_in["name"]))  # type: ignore[attr-defined]
                        applied.append(f"slot[{sl}].name:{l_in['name']}")
                    if l_in.get("system_language") and ri < len(sys_cbs):
                        raw_sl = str(l_in["system_language"]).strip()
                        short_sl = raw_sl.split("(")[0].strip()
                        if (
                            self.backend._select_combo_hwnd_text(sys_cbs[ri].hwnd, raw_sl) >= 0  # type: ignore[attr-defined]
                            or self.backend._select_combo_hwnd_text(sys_cbs[ri].hwnd, short_sl) >= 0  # type: ignore[attr-defined]
                        ):
                            applied.append(f"slot[{sl}].system_language:{short_sl}")
                    if l_in.get("font") and ri < len(font_cbs):
                        if self.backend._select_combo_hwnd_text(font_cbs[ri].hwnd, str(l_in["font"])) >= 0:  # type: ignore[attr-defined]
                            applied.append(f"slot[{sl}].font:{l_in['font']}")

            for ri in range(min(9, len(name_eds))):
                readback.append(
                    {
                        "slot": ri + 1,
                        "name": self.backend._get_hwnd_text(name_eds[ri].hwnd).strip(),  # type: ignore[attr-defined]
                        "system_language": self.backend._read_combo_hwnd(sys_cbs[ri].hwnd) if ri < len(sys_cbs) else "",  # type: ignore[attr-defined]
                        "font": self.backend._read_combo_hwnd(font_cbs[ri].hwnd) if ri < len(font_cbs) else "",  # type: ignore[attr-defined]
                    }
                )

            if languages is not None:
                self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.0)
            else:
                self.backend.click_control(dlg.handle, ControlSpec(name="Cancel", control_type="Button"))
        finally:
            self._dismiss_dialogs(main, max_rounds=3)

        if default_language is not None:
            self.configure_panel_manager(default_language=int(default_language))
            applied.append(f"default_language:{int(default_language)}")

        return {"ok": True, "applied": applied, "languages": readback}

    def configure_clock_and_protection(
        self,
        *,
        clock_source: str | None = None,
        synchronize_schedule: str | None = None,
        year_tag: str | None = None,
        month_tag: str | None = None,
        day_tag: str | None = None,
        week_tag: str | None = None,
        hour_tag: str | None = None,
        minute_tag: str | None = None,
        second_tag: str | None = None,
        alarm_protection_enabled: bool | None = None,
        alarm_protection_groups: list[int] | None = None,
        auto_save_enabled: bool | None = None,
        auto_save_minutes: int | None = None,
        backup_save_enabled: bool | None = None,
        backup_path: str | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> Clock Source (40248), Alarm Log Protection (40408), and File -> Project Property / Auto Save (40438)."""
        self.safety.check_write_allowed("cmore_configure_clock_and_protection", target="setup.clock_protection", is_live_panel_action=False)
        main = self._require_main_window()
        if self._is_mock_backend():
            return {"ok": True, "applied": ["mock_clock_and_protection"]}

        applied: list[str] = []

        # 1. Clock Source (40248, VCL TfrmPrjAt_Clock)
        clock_tags = [year_tag, month_tag, day_tag, week_tag, hour_tag, minute_tag, second_tag]
        if clock_source is not None or synchronize_schedule is not None or any(t is not None for t in clock_tags):
            self.backend.bring_to_foreground(main.handle)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.clock_source"])  # 40248
            cdlg = self._wait_for_dialog(main, timeout=4.5)
            if cdlg is not None:
                try:
                    ctrls = self.backend._enum_hwnd_controls(cdlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    eff_src = (clock_source or ("external" if any(clock_tags) else "internal")).strip().lower()
                    for c in ctrls:
                        if c.class_name == "TRadioButton" and eff_src in c.text.lower():
                            self.backend._user32.PostMessageW(c.hwnd, 0x00F5, 0, 0)  # type: ignore[attr-defined]
                            applied.append(f"clock_source:{eff_src}")
                            time.sleep(0.06)
                            break
                    if any(clock_tags) or synchronize_schedule:
                        ctrls = self.backend._enum_hwnd_controls(cdlg.handle, visible_only=True)  # type: ignore[attr-defined]
                        for c in ctrls:
                            if c.class_name == "TCheckBox" and ("plc" in c.text.lower() or "schedule" in c.text.lower()):
                                self.backend._set_checkbox_hwnd(c.hwnd, True)  # type: ignore[attr-defined]
                                time.sleep(0.05)
                                break
                        cbs = sorted(
                            [c for c in self.backend._enum_hwnd_controls(cdlg.handle, visible_only=True) if c.enabled and "combo" in c.class_name.lower()],  # type: ignore[attr-defined]
                            key=lambda c: c.rect.top,
                        )
                        for idx_ct, t_val in enumerate(clock_tags):
                            if t_val and idx_ct < len(cbs):
                                if self.backend._select_combo_hwnd_text(cbs[idx_ct].hwnd, t_val) >= 0:  # type: ignore[attr-defined]
                                    applied.append(f"clock_tag[{idx_ct}]:{t_val}")
                        if synchronize_schedule and len(cbs) >= 8:
                            if self.backend._select_combo_hwnd_text(cbs[-1].hwnd, synchronize_schedule) >= 0:  # type: ignore[attr-defined]
                                applied.append(f"synchronize_schedule:{synchronize_schedule}")
                    self._confirm_dialog_ok_and_wait_closed(main, cdlg.handle, timeout=3.0)
                finally:
                    self._dismiss_dialogs(main, max_rounds=3)

        # 2. Alarm Log Protection (40408, VCL TfrmPrjAt_Alarm)
        if alarm_protection_enabled is not None or alarm_protection_groups is not None:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.alarm_log_protection"])  # 40408
            adlg = self._wait_for_dialog(main, timeout=4.5)
            if adlg is not None:
                try:
                    ctrls = self.backend._enum_hwnd_controls(adlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    want_ap = True if (alarm_protection_enabled is None and alarm_protection_groups) else bool(alarm_protection_enabled)
                    for c in ctrls:
                        if c.class_name == "TCheckBox" and "password" in c.text.lower():
                            self.backend._set_checkbox_hwnd(c.hwnd, want_ap)  # type: ignore[attr-defined]
                            applied.append(f"alarm_protection_enabled:{want_ap}")
                            time.sleep(0.05)
                            break
                    if want_ap and alarm_protection_groups:
                        ctrls = self.backend._enum_hwnd_controls(adlg.handle, visible_only=True)  # type: ignore[attr-defined]
                        grp_cbs = [
                            c for c in ctrls if c.enabled and c.class_name == "TCheckBox" and "password protect" not in c.text.lower() and "master" not in c.text.lower()
                        ]
                        grp_cbs.sort(key=lambda c: (c.rect.left // 140, c.rect.top))
                        want_set = {int(g) for g in alarm_protection_groups}
                        for idx_g, gcb in enumerate(grp_cbs[:8], start=1):
                            self.backend._set_checkbox_hwnd(gcb.hwnd, idx_g in want_set)  # type: ignore[attr-defined]
                        applied.append(f"alarm_protection_groups:{sorted(want_set)}")
                    self._confirm_dialog_ok_and_wait_closed(main, adlg.handle, timeout=3.0)
                finally:
                    self._dismiss_dialogs(main, max_rounds=3)

        # 3. Auto Save and Backup (40438 file.project_option, VCL TfrmProjectProperty)
        if any(x is not None for x in (auto_save_enabled, auto_save_minutes, backup_save_enabled, backup_path)):
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.project_option"])  # 40438
            pdlg = self._wait_for_dialog(main, timeout=4.5)
            if pdlg is not None:
                try:
                    self.backend._switch_vcl_tab(pdlg.handle, "Save")  # type: ignore[attr-defined]
                    ctrls = self.backend._enum_hwnd_controls(pdlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    if auto_save_enabled is not None:
                        for c in ctrls:
                            if c.class_name == "TCheckBox" and "auto" in c.text.lower():
                                self.backend._set_checkbox_hwnd(c.hwnd, bool(auto_save_enabled))  # type: ignore[attr-defined]
                                applied.append(f"auto_save_enabled:{bool(auto_save_enabled)}")
                                time.sleep(0.05)
                                break
                    if auto_save_minutes is not None:
                        for c in self.backend._enum_hwnd_controls(pdlg.handle, visible_only=True):  # type: ignore[attr-defined]
                            if c.enabled and "combo" in c.class_name.lower():
                                if self.backend._select_combo_hwnd_text(c.hwnd, str(int(auto_save_minutes))) >= 0:  # type: ignore[attr-defined]
                                    applied.append(f"auto_save_minutes:{int(auto_save_minutes)}")
                                    break
                    if backup_save_enabled is not None:
                        for c in self.backend._enum_hwnd_controls(pdlg.handle, visible_only=True):  # type: ignore[attr-defined]
                            if c.class_name == "TCheckBox" and "backup" in c.text.lower():
                                self.backend._set_checkbox_hwnd(c.hwnd, bool(backup_save_enabled))  # type: ignore[attr-defined]
                                applied.append(f"backup_save_enabled:{bool(backup_save_enabled)}")
                                time.sleep(0.05)
                                break
                    if backup_path is not None:
                        Path(backup_path).mkdir(parents=True, exist_ok=True)
                        eds = [c for c in self.backend._enum_hwnd_controls(pdlg.handle, visible_only=True) if c.enabled and c.class_name == "TEdit"]  # type: ignore[attr-defined]
                        if eds:
                            self.backend._set_vcl_edit_text(eds[0], str(Path(backup_path).resolve()))  # type: ignore[attr-defined]
                            applied.append(f"backup_path:{backup_path}")
                    self._confirm_dialog_ok_and_wait_closed(main, pdlg.handle, timeout=3.0)
                finally:
                    self._dismiss_dialogs(main, max_rounds=3)

        return {"ok": True, "applied": applied}

    @staticmethod
    def _normalize_ea7_storage_target(val: str | None) -> str | None:
        if val is None:
            return None
        v = val.strip().upper()
        # Seamless EA9 -> EA7 alias mapping: SD1/CF1 -> Compact FLASH1, SD2/CF2 -> Compact FLASH2
        return {
            "SD1": "CF1",
            "SD2": "CF2",
            "SD": "CF1",
            "CF": "CF1",
            "COMPACT FLASH1": "CF1",
            "COMPACT FLASH2": "CF2",
        }.get(v, v)

    def configure_data_logging(
        self,
        *,
        alarm_save_to: str | None = None,
        message_save_to: str | None = None,
        capture_save_to: str | None = None,
        add_header_row: bool | None = None,
        save_sd1: bool | None = None,
        save_sd2: bool | None = None,
        save_usb: bool | None = None,
        enable_all: bool | None = None,
    ) -> dict[str, Any]:
        """Configure C-more 2.78 (EA7) Data Logging storage targets (CF1, CF2, USB + Header Row) in Setup -> Panel Manager (40404)."""
        self.safety.check_write_allowed("cmore_configure_data_logging", target="setup.panel_manager.logging", is_live_panel_action=False)
        alm_dst = self._normalize_ea7_storage_target(alarm_save_to) or ("USB" if save_usb else ("CF2" if save_sd2 else ("CF1" if save_sd1 else None)))
        msg_dst = self._normalize_ea7_storage_target(message_save_to) or alm_dst
        cap_dst = self._normalize_ea7_storage_target(capture_save_to) or alm_dst

        main = self._require_main_window()
        if self._is_mock_backend():
            cfg_l = {
                "alarm_save_to": alm_dst or "CF1",
                "message_save_to": msg_dst or "CF1",
                "capture_save_to": cap_dst or "CF1",
                "add_header_row": True if add_header_row is None else bool(add_header_row),
            }
            self.backend._mock_data_logging = cfg_l  # type: ignore[attr-defined]
            return {"ok": True, "storage_media": "EA7 CompactFlash (CF1/CF2) & USB Pen Drive", "applied": cfg_l}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.panel_manager"])  # 40404
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Panel Manager dialog (40404) did not appear.")

        applied: list[str] = []
        try:
            tree_items = [
                c for c in self.backend.inspect_controls(dlg.handle, max_depth=5, max_controls=120) if c.get("control_type") == "TreeItem"
            ]
            pnl_node = next((t for t in tree_items if "ea7" in str(t.get("name") or "").lower() or "panel" in str(t.get("name") or "").lower()), tree_items[0] if tree_items else None)
            if pnl_node:
                self.backend.click_screen(int(pnl_node["center_x"]), int(pnl_node["center_y"]))
                time.sleep(0.20)

            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            log_combos = sorted(
                [
                    c
                    for c in hctrls
                    if c.enabled
                    and "combo" in c.class_name.lower()
                    and (
                        self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "Compact") >= 0  # type: ignore[attr-defined]
                        or self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "CF") >= 0  # type: ignore[attr-defined]
                        or self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "USB") >= 0  # type: ignore[attr-defined]
                    )
                ],
                key=lambda c: c.rect.top,
            )
            combo_text_map = {"CF1": "Compact FLASH1", "CF2": "Compact FLASH2", "USB": "USB"}
            for idx_lc, dst_val in enumerate((alm_dst, msg_dst, cap_dst)):
                if dst_val and idx_lc < len(log_combos):
                    ui_dst = combo_text_map.get(dst_val, dst_val)
                    if (
                        self.backend._select_combo_hwnd_text(log_combos[idx_lc].hwnd, ui_dst) >= 0  # type: ignore[attr-defined]
                        or self.backend._select_combo_hwnd_text(log_combos[idx_lc].hwnd, dst_val) >= 0  # type: ignore[attr-defined]
                    ):
                        applied.append(f"log_dest[{idx_lc}]:{dst_val}")
            if add_header_row is not None:
                for c in hctrls:
                    if c.class_name in ("Button", "TCheckBox") and "header" in c.text.lower():
                        self.backend._set_checkbox_hwnd(c.hwnd, bool(add_header_row))  # type: ignore[attr-defined]
                        applied.append(f"add_header_row:{bool(add_header_row)}")
                        break

            self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)
        finally:
            self._dismiss_dialogs(main, max_rounds=3)

        return {
            "ok": True,
            "storage_media": "EA7 CompactFlash (CF1/CF2) & USB Pen Drive (SD1/SD2 aliases mapped to CF1/CF2)",
            "applied": applied,
            "note": "In C-more Ver 2.78 SP2 (EA7), individual logging sources are enabled per Line Trend Graph ('Save Log Data'), Event Manager ('Log'), and Message DB ('Log').",
        }

    def inspect_data_logging(self, *, close_after: bool = True) -> dict[str, Any]:
        """Inspect EA7 Data Logging storage targets in Setup -> Panel Manager (40404)."""
        main = self._require_main_window()
        if self._is_mock_backend():
            cfg_l = getattr(
                self.backend,
                "_mock_data_logging",
                {"alarm_save_to": "CF1", "message_save_to": "CF1", "capture_save_to": "CF1", "add_header_row": True},
            )
            return {
                "ok": True,
                "ea7_architecture": "Panel Manager CF1/CF2/USB storage + per-object/event Log flags (standalone Log Manager 40635 is EA9-only).",
                "storage_targets": cfg_l,
            }

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.panel_manager"])  # 40404
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Panel Manager dialog (40404) did not appear.")

        targets: list[str] = []
        header_row: bool | None = None
        try:
            tree_items = [
                c for c in self.backend.inspect_controls(dlg.handle, max_depth=5, max_controls=120) if c.get("control_type") == "TreeItem"
            ]
            pnl_node = next((t for t in tree_items if "ea7" in str(t.get("name") or "").lower() or "panel" in str(t.get("name") or "").lower()), tree_items[0] if tree_items else None)
            if pnl_node:
                self.backend.click_screen(int(pnl_node["center_x"]), int(pnl_node["center_y"]))
                time.sleep(0.20)
            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            for c in sorted([x for x in hctrls if "combo" in x.class_name.lower()], key=lambda x: x.rect.top):
                if (
                    self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "CF") >= 0  # type: ignore[attr-defined]
                    or self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "USB") >= 0  # type: ignore[attr-defined]
                ):
                    targets.append(self.backend._read_combo_hwnd(c.hwnd))  # type: ignore[attr-defined]
            for c in hctrls:
                if c.class_name in ("Button", "TCheckBox") and "header" in c.text.lower():
                    header_row = self.backend._read_checkbox_state_hwnd(c.hwnd)  # type: ignore[attr-defined]
                    break
        finally:
            if close_after:
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name="Cancel", control_type="Button"))
                except Exception:
                    self.backend.close_window(dlg.handle)
                time.sleep(0.2)
                self._dismiss_dialogs(main, max_rounds=2)

        return {
            "ok": True,
            "ea7_architecture": "Panel Manager CF1/CF2/USB storage + per-object/event Log flags (standalone Log Manager 40635 is EA9-only).",
            "storage_destinations": targets,
            "add_header_row": header_row,
        }

    # -------------------------------------------------------------------------
    # Screen & Object Inventory, Lifecycle, Geometry, Alignment & Property Readback
    # -------------------------------------------------------------------------

    def _confirm_dialog_ok_and_wait_closed(
        self,
        main: WindowInfo,
        dlg_handle: int,
        timeout: float = 3.0,
        *,
        ok_button_names: tuple[str, ...] = ("OK", "&OK"),
    ) -> bool:
        """Click OK/confirm on a dialog and verify dlg_handle genuinely closes (detecting & dismissing #32770 error popups)."""
        self._last_dialog_error = None
        u32 = getattr(self.backend, "_user32", None)

        def _is_target_open() -> bool:
            if self._is_mock_backend() or not u32:
                cur_m = self.backend.get_active_dialog(main.handle, main.pid)
                return cur_m is not None and cur_m.handle == dlg_handle
            return bool(u32.IsWindow(int(dlg_handle)) and u32.IsWindowVisible(int(dlg_handle)))

        def _inspect_child_popup() -> str | None:
            cur_p = self.backend.get_active_dialog(main.handle, main.pid)
            if cur_p is None or cur_p.handle == dlg_handle:
                return None
            msg_txt = (self.backend.read_dialog_message_text(cur_p.handle) or cur_p.title or "").strip()
            ttl_low = (cur_p.title or "").lower()
            is_err = (
                "error" in ttl_low
                or "error" in msg_txt.lower()
                or bool(re.search(r"\b[A-Z]{2,4}-\d{3}\b", msg_txt))
            )
            if is_err:
                self._last_dialog_error = msg_txt or (cur_p.title or "Validation error")
                dismissed_e = False
                for b_err in ("OK", "&OK", "Close", "Cancel"):
                    try:
                        self.backend.click_control(cur_p.handle, ControlSpec(name=b_err, control_type="Button"))
                        dismissed_e = True
                        break
                    except Exception:
                        continue
                if not dismissed_e:
                    self.backend.close_window(cur_p.handle)
                time.sleep(0.15)
                return self._last_dialog_error
            # Non-error confirmation popup spawned on OK (e.g. 'Are you sure?' -> Yes / OK)
            for b_ack in ("Yes", "&Yes", "OK", "&OK"):
                try:
                    self.backend.click_control(cur_p.handle, ControlSpec(name=b_ack, control_type="Button"))
                    time.sleep(0.18)
                    break
                except Exception:
                    continue
            if not _is_target_open():
                return "__CLOSED__"
            return None

        for attempt in range(3):
            pop_pre = _inspect_child_popup()
            if pop_pre == "__CLOSED__":
                return True
            if pop_pre is not None:
                return False
            if not _is_target_open():
                return True

            if attempt == 0:
                clicked = False
                for b_nm in ok_button_names:
                    try:
                        self.backend.click_control(dlg_handle, ControlSpec(name=b_nm, control_type="Button"))
                        clicked = True
                        break
                    except Exception:
                        continue
                if not clicked:
                    try:
                        self.backend.click_control(dlg_handle, ControlSpec(automation_id="1", control_type="Button"))
                    except Exception:
                        self.backend.send_keys(dlg_handle, "{ENTER}")
            elif attempt == 1:
                try:
                    want_low = {b.lower().replace("&", "") for b in ok_button_names}
                    ctrls = self.backend.inspect_controls(dlg_handle, max_depth=3, max_controls=80, control_type_filter="Button")
                    ok_btn = next(
                        (
                            c
                            for c in ctrls
                            if (c.get("name") or "").strip().lower().replace("&", "") in want_low
                            or c.get("automation_id") == "1"
                        ),
                        None,
                    )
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
                time.sleep(0.14)
                pop_st = _inspect_child_popup()
                if pop_st == "__CLOSED__":
                    return True
                if pop_st is not None:
                    return False
                if not _is_target_open():
                    return True
        return not _is_target_open()

    def list_screens(self) -> dict[str, Any]:
        """List all HMI screens in the active EA7 project from Navigation pane."""
        main = self._require_main_window()
        main, _ = self._ensure_screen_navigation_mode(main)
        closed = self.backend.close_floating_property_panes(main.handle, main.pid)
        raw = self.backend.list_navigation_screens_detailed(main.handle, main.pid)
        screens = [
            {k: v for k, v in s.items() if k not in ("row_index", "lv_hwnd")}
            for s in raw
            if int(s["screen_number"]) < 10000
        ]
        active_scr = parse_cmore_window_title(main.title).get("screen_number")
        return {
            "ok": True,
            "active_screen": active_scr,
            "count": len(screens),
            "screens": screens,
            "closed_property_panes": closed,
        }

    def switch_screen(self, screen_number: int) -> dict[str, Any]:
        """Switch active HMI screen via Navigation (103) -> SysListView32 (106/105) + LVM_ENSUREVISIBLE + double-click."""
        if screen_number < 1 or screen_number > 999:
            raise ValueError(f"screen_number must be 1..999 (got {screen_number}).")
        main = self._require_main_window()
        parsed = parse_cmore_window_title(main.title)
        if parsed.get("screen_number") == screen_number:
            return {"ok": True, "already_active": True, "screen_number": screen_number, "active_screen": screen_number, "state": self.get_state()}

        closed_props = self.backend.close_floating_property_panes(main.handle, main.pid)

        switched = False
        matched_item: dict[str, Any] | None = None

        # Fast Win32 Navigation table/list lookup first
        if not self._is_mock_backend() and hasattr(self.backend, "get_win32_listview_item_screen_center"):
            cur_scr_num = parsed.get("screen_number")
            if isinstance(cur_scr_num, int) and cur_scr_num >= 10000:
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["database.define_keypad"])  # toggle off 40403
                time.sleep(0.40)
                self._dismiss_dialogs(main, max_rounds=2)
                main = self._require_main_window()
                if parse_cmore_window_title(main.title).get("screen_number") == screen_number:
                    return {"ok": True, "screen_number": screen_number, "active_screen": screen_number, "closed_property_panes": closed_props, "state": self.get_state()}
            detailed = self.backend.list_navigation_screens_detailed(main.handle, main.pid)
            if detailed and all(int(s["screen_number"]) >= 10000 for s in detailed):
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["database.define_keypad"])
                time.sleep(0.40)
                main = self._require_main_window()
                detailed = self.backend.list_navigation_screens_detailed(main.handle, main.pid)
            hit_s = next((s for s in detailed if int(s["screen_number"]) == int(screen_number)), None)
            if hit_s is not None and hit_s.get("lv_hwnd"):
                pt = self.backend.get_win32_listview_item_screen_center(int(hit_s["lv_hwnd"]), main.pid, int(hit_s["row_index"]))  # type: ignore[attr-defined]
                if pt is not None:
                    self.backend.bring_to_foreground(main.handle)
                    self.backend.click_screen(pt[0], pt[1], double=True)
                    time.sleep(0.40)
                    matched_item = {"index": hit_s["row_index"], "name": hit_s["raw"], "center_x": pt[0], "center_y": pt[1]}
                    switched = True

        if not switched:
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
            if nav is not None and nav.get("handle"):
                nav_controls = self.backend.inspect_controls(int(nav["handle"]), max_depth=3, max_controls=60)
                lv = next(
                    (
                        c
                        for c in nav_controls
                        if c.get("automation_id") in ("105", "106")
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
                        self.backend.click_screen(
                            int(matched_item["center_x"]),
                            int(matched_item["center_y"]),
                            double=True,
                        )
                        time.sleep(0.40)
                        switched = True

        if self._is_mock_backend() and getattr(self.backend, "main_window", None) is not None:
            self.backend.main_window.title = f"C-more Programming Software (Ver2.78+SP2) - [demo_hmi.eap - #{screen_number} Screen{screen_number}]"  # type: ignore[union-attr]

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

    def manage_screen(
        self,
        action: str,
        *,
        screen_number: int | None = None,
        name: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Create ('new'), 'duplicate' (via copy + paste), 'delete', 'copy', or 'paste' an HMI screen in C-more 2.78."""
        act = action.strip().lower()
        if act not in ("new", "duplicate", "delete", "copy", "paste"):
            raise ValueError(f"manage_screen action must be 'new', 'duplicate', 'delete', 'copy', or 'paste' (got {action!r}).")
        self.safety.check_write_allowed("cmore_manage_screen", target=f"{act}:{screen_number or name or 'active'}", is_live_panel_action=False)

        main = self._require_main_window()
        main, _ = self._ensure_screen_navigation_mode(main)
        self.backend.close_floating_property_panes(main.handle, main.pid)

        if self._is_mock_backend():
            scrs: list[dict[str, Any]] = getattr(self.backend, "mock_screens", [])
            if act == "new":
                sn = int(screen_number or (max((s["screen_number"] for s in scrs), default=0) + 1))
                rec = {"row_index": len(scrs), "lv_hwnd": 100106, "screen_number": sn, "name": name or f"Screen{sn}", "is_startup": False, "background_screen": None, "has_password": False, "memory_size": "1.0 KB", "memory_kb": 1.0, "description": description or "", "raw": f"{sn} - {name or f'Screen{sn}'}"}
                scrs.append(rec)
                return {"ok": True, "action": "new", "screen_number": sn, "name": rec["name"]}
            if act == "duplicate":
                sn = max((s["screen_number"] for s in scrs), default=1) + 1
                rec = {"row_index": len(scrs), "lv_hwnd": 100106, "screen_number": sn, "name": name or f"Copy_{sn}", "is_startup": False, "background_screen": None, "has_password": False, "memory_size": "1.0 KB", "memory_kb": 1.0, "description": description or "", "raw": f"{sn} - {name or f'Copy_{sn}'}"}
                scrs.append(rec)
                return {"ok": True, "action": "duplicate", "screen_number": sn}
            if act == "delete" and screen_number is not None:
                scrs[:] = [s for s in scrs if int(s["screen_number"]) != int(screen_number)]
                return {"ok": True, "action": "delete", "deleted_screen": int(screen_number)}
            return {"ok": True, "action": act}

        if act == "new":
            self.backend.bring_to_foreground(main.handle)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.new"])  # 40173 -> Dlg 333
            dlg = self._wait_for_dialog(main, timeout=4.0)
            if dlg is None:
                raise UIAutomationError("New Screen dialog (40173) did not appear.")
            # Verified EA-PGM Dlg 333 ('New Screen') control IDs:
            #   cid=1311 = Screen Number:, cid=1312 = Screen Name:, cid=1314 = Screen Description:
            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            edits = sorted([c for c in hctrls if c.enabled and c.class_name == "Edit"], key=lambda c: c.rect.top)
            ed_num = next((c for c in edits if c.ctrl_id == 1311), edits[0] if len(edits) >= 1 else None)
            ed_name = next((c for c in edits if c.ctrl_id == 1312), edits[1] if len(edits) >= 2 else None)
            ed_desc = next((c for c in edits if c.ctrl_id == 1314), edits[2] if len(edits) >= 3 else None)
            if screen_number is not None and ed_num is not None:
                self.backend._set_vcl_edit_text(ed_num, str(int(screen_number)))  # type: ignore[attr-defined]
            if name is not None and ed_name is not None:
                self.backend._set_vcl_edit_text(ed_name, str(name))  # type: ignore[attr-defined]
            if description is not None and ed_desc is not None:
                self.backend._set_vcl_edit_text(ed_desc, str(description))  # type: ignore[attr-defined]
            self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.0)
            time.sleep(0.35)
            self._dismiss_dialogs(main, max_rounds=2)
            cur_st = self.get_state()
            created_sn = (cur_st.get("parsed_title") or {}).get("screen_number")
            if isinstance(created_sn, int):
                self._screen_objects_cache[created_sn] = []
            return {"ok": True, "action": "new", "active_screen": created_sn, "state": cur_st}

        if screen_number is not None:
            self.switch_screen(int(screen_number))
            main = self._require_main_window()

        # Focus Navigation screen list item before copy/paste/delete so Edit/Screen commands apply to the Screen!
        detailed = self.backend.list_navigation_screens_detailed(main.handle, main.pid)
        cur_sn = screen_number or parse_cmore_window_title(main.title).get("screen_number")
        hit_s = next((s for s in detailed if int(s["screen_number"]) == int(cur_sn or 0)), None)
        if hit_s and hit_s.get("lv_hwnd"):
            pt = self.backend.get_win32_listview_item_screen_center(int(hit_s["lv_hwnd"]), main.pid, int(hit_s["row_index"]))  # type: ignore[attr-defined]
            if pt:
                self.backend.click_screen(pt[0], pt[1])
                time.sleep(0.12)

        if act == "copy":
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.copy"])  # 40176
            time.sleep(0.2)
            return {"ok": True, "action": "copy", "screen_number": cur_sn}

        if act == "paste":
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.paste"])  # 40177
            time.sleep(0.35)
            pdlg = self.backend.get_active_dialog(main.handle, main.pid)
            if pdlg is not None:
                self._confirm_dialog_ok_and_wait_closed(main, pdlg.handle, timeout=3.0)
            self._dismiss_dialogs(main, max_rounds=3)
            return {"ok": True, "action": "paste", "state": self.get_state()}

        if act == "duplicate":
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.copy"])  # 40176
            time.sleep(0.20)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.paste"])  # 40177
            time.sleep(0.35)
            pdlg = self.backend.get_active_dialog(main.handle, main.pid)
            if pdlg is not None:
                self._confirm_dialog_ok_and_wait_closed(main, pdlg.handle, timeout=3.0)
            self._dismiss_dialogs(main, max_rounds=3)
            if name is not None or description is not None:
                self.configure_screen(name=name, description=description)
            return {"ok": True, "action": "duplicate", "state": self.get_state()}

        if act == "delete":
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.delete"])  # 40175
            time.sleep(0.30)
            ddlg = self.backend.get_active_dialog(main.handle, main.pid)
            if ddlg is not None:
                for ybn in ("Yes", "&Yes", "OK"):
                    try:
                        self.backend.click_control(ddlg.handle, ControlSpec(name=ybn, control_type="Button"))
                        break
                    except Exception:
                        continue
                time.sleep(0.30)
            self._dismiss_dialogs(main, max_rounds=2)
            if isinstance(cur_sn, int):
                self._screen_objects_cache.pop(cur_sn, None)
            return {"ok": True, "action": "delete", "deleted_screen": cur_sn, "state": self.get_state()}

        return {"ok": False}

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
        eff_scr = int(screen_number) if screen_number is not None else (parse_cmore_window_title(self._require_main_window().title).get("screen_number") or 1)
        self._screen_objects_cache[int(eff_scr)] = []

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
        description: str | None = None,
        password_groups: list[int] | None = None,
    ) -> dict[str, Any]:
        """Configure EA7 screen name, description, background color (TfrmColor swatch 0..127), background screen, and password groups (1..8)."""
        self.safety.check_write_allowed(
            "cmore_configure_screen", target=f"screen:{screen_number or 'active'}", is_live_panel_action=False
        )
        main = self._require_main_window()
        actions: list[str] = []

        if screen_number is not None:
            self.switch_screen(screen_number)
            actions.append(f"switched_to:{screen_number}")
            main = self._require_main_window()

        active_sn_cfg = screen_number if screen_number is not None else parse_cmore_window_title(main.title).get("screen_number")

        if name is not None:
            # Focus Navigation screen list item first so Screen -> Rename (40218, EA-PGM Dlg 5021 'Rename Screen') targets active_sn_cfg
            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)
                detailed = self.backend.list_navigation_screens_detailed(main.handle, main.pid)
                hit_s = next((s for s in detailed if int(s["screen_number"]) == int(active_sn_cfg or 0)), None)
                if hit_s and hit_s.get("lv_hwnd"):
                    pt = self.backend.get_win32_listview_item_screen_center(int(hit_s["lv_hwnd"]), main.pid, int(hit_s["row_index"]))  # type: ignore[attr-defined]
                    if pt:
                        self.backend.bring_to_foreground(main.handle)
                        self.backend.click_screen(pt[0], pt[1])
                        time.sleep(0.10)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.rename"])  # 40218 -> Dlg 5021
            dlg = self._wait_for_dialog(main, timeout=4.0)
            if dlg is not None:
                try:
                    # Verified EA-PGM Dlg 5021 ('Rename Screen'):
                    #   From: cid=1317 (Screen Number), cid=1319 (Screen Name)
                    #   To  : cid=1320 (Screen Number), cid=1322 (Screen Name)
                    #   Btn : cid=1 ('Rename')
                    if not self._is_mock_backend():
                        hctrls_rn = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                        if active_sn_cfg is not None:
                            for cid_sn in (1317, 1320):
                                ed_sn = next((c for c in hctrls_rn if c.ctrl_id == cid_sn and c.enabled), None)
                                if ed_sn is not None and ed_sn.text.strip() != str(int(active_sn_cfg)):
                                    self.backend._set_vcl_edit_text(ed_sn, str(int(active_sn_cfg)))  # type: ignore[attr-defined]
                        ed_to_name = next(
                            (c for c in hctrls_rn if c.ctrl_id in (1322, 1312) and c.enabled),
                            None,
                        )
                        if ed_to_name is not None:
                            self.backend._set_vcl_edit_text(ed_to_name, str(name))  # type: ignore[attr-defined]
                        else:
                            self.backend.set_control_text(dlg.handle, ControlSpec(automation_id="1322", control_type="Edit"), str(name))
                    else:
                        self.backend.set_control_text(dlg.handle, ControlSpec(automation_id="1322", control_type="Edit"), str(name))
                    closed_rn = self._confirm_dialog_ok_and_wait_closed(
                        main,
                        dlg.handle,
                        timeout=3.0,
                        ok_button_names=("Rename", "&Rename", "OK", "&OK"),
                    )
                    if closed_rn:
                        actions.append(f"renamed:{name}")
                    else:
                        self.backend.close_window(dlg.handle)
                        self._dismiss_dialogs(main, max_rounds=2)
                        actions.append(f"rename_warn:{self._last_dialog_error or 'dialog_did_not_close'}")
                except Exception as exc:
                    self.backend.close_window(dlg.handle)
                    self._dismiss_dialogs(main, max_rounds=2)
                    actions.append(f"rename_warn:{exc}")
            time.sleep(0.22)

        bg_swatch = resolve_cmore_color_index(background_color)
        if description is not None or background_screen is not None or bg_swatch is not None or password_groups is not None:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["screen.option"])  # 40223 -> Dlg 5022/5023/5024
            dlg = self._wait_for_dialog(main, timeout=4.0)
            if dlg is not None:
                if description is not None or bg_swatch is not None:
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name="General", control_type="TabItem"))
                        time.sleep(0.12)
                    except Exception:
                        pass
                if description is not None:
                    try:
                        self.backend.set_control_text(dlg.handle, ControlSpec(automation_id="1314", control_type="Edit"), str(description))
                        actions.append(f"description:{description}")
                    except Exception as exc:
                        actions.append(f"description_warn:{exc}")
                if bg_swatch is not None:
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(automation_id="1316"))
                        time.sleep(0.15)
                        if self.backend.pick_tfrm_color_swatch(main.handle, main.pid, bg_swatch):
                            actions.append(f"background_color_swatch:{bg_swatch}")
                        else:
                            actions.append("bg_color_warn:tfrm_color_not_found")
                    except Exception as exc:
                        actions.append(f"bg_color_warn:{exc}")

                if background_screen is not None:
                    try:
                        self.backend.click_control(dlg.handle, ControlSpec(name="View", control_type="TabItem"))
                        time.sleep(0.18)
                    except Exception:
                        pass
                    try:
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
                            checked = False
                            if cb_1291.get("handle") and hasattr(self.backend, "_send_msg_timeout"):
                                checked = bool(self.backend._send_msg_timeout(int(cb_1291["handle"]), 0x00F0, 0, 0) == 1)  # type: ignore[attr-defined]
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

                if password_groups is not None and not self._is_mock_backend():
                    try:
                        if not self.backend._switch_vcl_tab(dlg.handle, "Password"):  # type: ignore[attr-defined]
                            self.backend.click_control(dlg.handle, ControlSpec(name="Password", control_type="TabItem"))
                        time.sleep(0.15)

                        def _is_true_checkbox(ctrl_c: Any) -> bool:
                            cl = ctrl_c.class_name.lower()
                            if "checkbox" in cl:
                                return True
                            if ctrl_c.class_name == "Button" and getattr(self.backend, "_user32", None):
                                st_b = int(self.backend._user32.GetWindowLongW(int(ctrl_c.hwnd), -16) or 0) & 0x0F  # type: ignore[attr-defined]
                                return st_b in (2, 3, 5, 6)
                            return False

                        hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                        for hc in hctrls:
                            if _is_true_checkbox(hc) and "password" in hc.text.lower() and ("option" in hc.text.lower() or "use" in hc.text.lower()):
                                self.backend._set_checkbox_hwnd(hc.hwnd, bool(password_groups))  # type: ignore[attr-defined]
                                time.sleep(0.06)
                                break
                        hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                        grp_cbs = [
                            c
                            for c in hctrls
                            if c.enabled
                            and _is_true_checkbox(c)
                            and "option" not in c.text.lower()
                            and "use" not in c.text.lower()
                            and "master" not in c.text.lower()
                        ]
                        if len(grp_cbs) >= 2:
                            min_gx = min(c.rect.left for c in grp_cbs)
                            max_gx = max(c.rect.left for c in grp_cbs)
                            mid_gx = (min_gx + max_gx) // 2
                            two_col = (max_gx - min_gx) > int(80 * self.backend.get_window_dpi_scale(dlg.handle))
                            grp_cbs.sort(key=lambda c: (0 if (not two_col or c.rect.left <= mid_gx) else 1, c.rect.top))
                        want_p = {int(g) for g in password_groups}
                        for idx_g, gcb in enumerate(grp_cbs[:8], start=1):
                            self.backend._set_checkbox_hwnd(gcb.hwnd, idx_g in want_p)  # type: ignore[attr-defined]
                        actions.append(f"password_groups:{sorted(want_p)}")
                    except Exception as exc:
                        actions.append(f"password_warn:{exc}")

                closed = self._confirm_dialog_ok_and_wait_closed(main, dlg.handle)
                self._dismiss_dialogs(main, max_rounds=4)
                actions.append(f"screen_option_closed:{closed}")
            time.sleep(0.22)

            if background_screen is not None:
                try:
                    top_c = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
                    nav = next((c for c in top_c if c.get("automation_id") == "103"), None)
                    if nav and nav.get("handle"):
                        nav_c = self.backend.inspect_controls(int(nav["handle"]), max_depth=4, max_controls=100)
                        cb_1189 = next((c for c in nav_c if c.get("automation_id") == "1189"), None)
                        if cb_1189 and cb_1189.get("handle") and hasattr(self.backend, "_send_msg_timeout"):
                            is_chk = bool(self.backend._send_msg_timeout(int(cb_1189["handle"]), 0x00F0, 0, 0) == 1)  # type: ignore[attr-defined]
                            if not is_chk:
                                self.backend.click_screen(int(cb_1189["center_x"]), int(cb_1189["center_y"]))
                                actions.append("enabled_nav_bg_preview:1189")
                except Exception:
                    pass

        self.safety.record_audit("cmore_configure_screen", target=str(screen_number or "active"), details={"actions": actions})
        return {"ok": True, "actions": actions, "state": self.get_state()}

    def _upsert_cached_screen_object(self, screen_number: int, obj_rec: dict[str, Any]) -> None:
        bucket = self._screen_objects_cache.setdefault(int(screen_number), [])
        nm_low = str(obj_rec.get("name") or "").strip().lower()
        for idx_o, existing in enumerate(bucket):
            if str(existing.get("name") or "").strip().lower() == nm_low:
                merged = dict(existing)
                merged.update(obj_rec)
                if all(k in merged for k in ("x", "y", "width", "height")):
                    merged["right"] = int(merged["x"]) + int(merged["width"])
                    merged["bottom"] = int(merged["y"]) + int(merged["height"])
                bucket[idx_o] = merged
                return
        rec_copy = dict(obj_rec)
        if all(k in rec_copy for k in ("x", "y", "width", "height")):
            rec_copy["right"] = int(rec_copy["x"]) + int(rec_copy["width"])
            rec_copy["bottom"] = int(rec_copy["y"]) + int(rec_copy["height"])
        bucket.append(rec_copy)

    def _remove_cached_screen_object(self, screen_number: int, object_name: str) -> None:
        if int(screen_number) in self._screen_objects_cache:
            want = object_name.strip().lower()
            self._screen_objects_cache[int(screen_number)] = [
                o for o in self._screen_objects_cache[int(screen_number)] if str(o.get("name") or "").strip().lower() != want
            ]

    def _scan_canvas_objects_into_cache(self, main: WindowInfo, scr_num: int) -> list[dict[str, Any]]:
        """Discover selectable HMI objects on an externally-opened .eap screen via coarse canvas hit-scan + Property List 1px geometry."""
        discovered: list[dict[str, Any]] = []
        if self._is_mock_backend():
            return discovered
        self.backend.close_floating_property_panes(main.handle, main.pid)
        top_c = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
        ws = next((c for c in top_c if c.get("class_name") == "MDIClient"), None)
        if ws is None:
            self._screen_objects_cache[scr_num] = discovered
            return discovered
        scale = self.backend.get_window_dpi_scale(main.handle)
        ws_left = int(ws["rect"]["left"])
        ws_top = int(ws["rect"]["top"])
        pl_h, lv_h, _ = self.backend._ensure_property_list_open(main.handle, main.pid)  # type: ignore[attr-defined]
        if not pl_h or not lv_h:
            self._screen_objects_cache[scr_num] = discovered
            return discovered

        seen_names: set[str] = set()
        seen_boxes: list[tuple[int, int, int, int]] = []
        try:
            for gy in range(24, 460, 48):
                for gx in range(28, 630, 56):
                    if any(bx0 <= gx <= bx1 and by0 <= gy <= by1 for bx0, by0, bx1, by1 in seen_boxes):
                        continue
                    sx = int(round(ws_left + (2 + gx) * scale))
                    sy = int(round(ws_top + (2 + gy) * scale))
                    if sx < 540:
                        self.backend.close_floating_property_panes(main.handle, main.pid)
                        self.backend.bring_to_foreground(main.handle)
                        self.backend.click_screen(sx, sy)
                        time.sleep(0.04)
                        pl_h, lv_h, _ = self.backend._ensure_property_list_open(main.handle, main.pid)  # type: ignore[attr-defined]
                    else:
                        self.backend.bring_to_foreground(main.handle)
                        self.backend.click_screen(sx, sy)
                        time.sleep(0.04)
                    cnt_pl = self.backend._send_msg_timeout(lv_h, 0x1004, 0, 0) if lv_h else 0  # type: ignore[attr-defined]
                    if cnt_pl < 5:
                        continue
                    g = self.backend.read_selected_object_geometry_via_property_list(main.handle, main.pid)
                    if not g.get("ok"):
                        continue
                    box = (int(g["x"]), int(g["y"]), int(g["right"]), int(g["bottom"]))
                    if box in seen_boxes:
                        continue
                    seen_boxes.append(box)
                    self.backend.close_floating_property_panes(main.handle, main.pid)
                    self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.edit_object"])
                    dlg = self._wait_for_dialog(main, timeout=1.2)
                    oname = f"Object{len(discovered) + 1}"
                    otype = "HMI Object"
                    if dlg is not None:
                        try:
                            p_quick = self.backend.read_vcl_object_dialog(dlg.handle, include_tabs=False)
                            if p_quick.get("object_name"):
                                oname = str(p_quick["object_name"]).strip()
                            raw_ttl = str(p_quick.get("dialog_title") or dlg.title or "").strip()
                            if raw_ttl:
                                otype = re.sub(r"^setup\s+", "", raw_ttl, flags=re.IGNORECASE).strip() or otype
                        finally:
                            self.backend.close_window(dlg.handle)
                            time.sleep(0.10)
                    pl_h, lv_h, _ = self.backend._ensure_property_list_open(main.handle, main.pid)  # type: ignore[attr-defined]
                    if oname.lower() not in seen_names:
                        seen_names.add(oname.lower())
                        discovered.append(
                            {
                                "name": oname,
                                "raw": f"{oname} ({otype})",
                                "object_type": otype,
                                "is_screen": False,
                                "x": g["x"],
                                "y": g["y"],
                                "width": g["width"],
                                "height": g["height"],
                                "right": g["right"],
                                "bottom": g["bottom"],
                            }
                        )
        finally:
            self.backend.close_floating_property_panes(main.handle, main.pid)

        self._screen_objects_cache[scr_num] = discovered
        return discovered

    def _get_active_screen_objects(self, main: WindowInfo, *, rescan_if_unknown: bool = True) -> list[dict[str, Any]]:
        """Return all HMI objects on the active screen (via Property List ComboBox when populated, or EA7 screen cache / canvas scan)."""
        raw_items = self.backend.list_property_list_objects(main.handle, main.pid)
        non_scr = [it for it in raw_items if not it.get("is_screen")]
        if non_scr or self._is_mock_backend():
            return non_scr
        scr_num = int(parse_cmore_window_title(main.title).get("screen_number") or 1)
        if scr_num in self._screen_objects_cache:
            return [dict(o, index=i) for i, o in enumerate(self._screen_objects_cache[scr_num])]
        if rescan_if_unknown:
            scanned = self._scan_canvas_objects_into_cache(main, scr_num)
            return [dict(o, index=i) for i, o in enumerate(scanned)]
        return []

    def _select_screen_object(self, main: WindowInfo, object_name: str) -> dict[str, Any]:
        """Deterministically select an object on the active screen via Property List ComboBox or direct canvas bounding-box click."""
        sel = self.backend.select_property_list_object(main.handle, main.pid, object_name)
        if sel.get("ok") or self._is_mock_backend():
            return sel

        objs = self._get_active_screen_objects(main)
        want = object_name.strip().lower()
        chosen: dict[str, Any] | None = None
        for it in objs:
            if str(it.get("name") or "").lower() == want or str(it.get("raw") or "").lower() == want:
                chosen = it
                break
        if chosen is None and want.isdigit():
            idx_num = int(want)
            if 0 <= idx_num < len(objs):
                chosen = objs[idx_num]
        if chosen is None:
            for it in objs:
                if want in str(it.get("name") or "").lower():
                    chosen = it
                    break
        if chosen is None or "x" not in chosen:
            return {
                "ok": False,
                "error": f"Object {object_name!r} not found on active screen.",
                "available": [str(o.get("name") or "") for o in objs],
            }

        self.backend.close_floating_property_panes(main.handle, main.pid)
        top_c = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
        ws = next((c for c in top_c if c.get("class_name") == "MDIClient"), None)
        if ws is None:
            return {"ok": False, "error": "Workspace MDIClient not found."}
        scale = self.backend.get_window_dpi_scale(main.handle)
        cx = int(round(int(ws["rect"]["left"]) + (2 + int(chosen["x"]) + max(4, int(chosen["width"]) // 2)) * scale))
        cy = int(round(int(ws["rect"]["top"]) + (2 + int(chosen["y"]) + max(4, int(chosen["height"]) // 2)) * scale))
        self.backend.bring_to_foreground(main.handle)
        self.backend.click_screen(cx, cy)
        time.sleep(0.08)
        return {"ok": True, "selected": chosen, "clicked_xy": [cx, cy]}

    def list_screen_objects(self, screen_number: int | None = None) -> dict[str, Any]:
        """List all HMI objects on a screen."""
        main = self._require_main_window()
        if screen_number is not None:
            self.switch_screen(int(screen_number))
            main = self._require_main_window()
        objs = self._get_active_screen_objects(main)
        if not self._is_mock_backend():
            self.backend.close_floating_property_panes(main.handle, main.pid)
        return {
            "ok": True,
            "screen": parse_cmore_window_title(main.title).get("screen_name"),
            "screen_number": parse_cmore_window_title(main.title).get("screen_number"),
            "count": len(objs),
            "objects": objs,
        }

    def inspect_screen_objects(
        self,
        *,
        screen_number: int | None = None,
        include_geometry: bool = True,
        panel_width: int | None = None,
        panel_height: int | None = None,
    ) -> dict[str, Any]:
        """Inspect all objects on a screen with 1-pixel bounding-box geometry and foreground overlap/bounds analysis."""
        main = self._require_main_window()
        if screen_number is not None:
            self.switch_screen(int(screen_number))
            main = self._require_main_window()

        objs = self._get_active_screen_objects(main)
        active_sn = int(parse_cmore_window_title(main.title).get("screen_number") or 1)

        enriched: list[dict[str, Any]] = []
        try:
            for obj in objs:
                rec = dict(obj)
                if include_geometry:
                    sel = self._select_screen_object(main, str(obj["name"]))
                    if sel.get("ok"):
                        g = self.backend.read_selected_object_geometry_via_property_list(main.handle, main.pid)
                        if g.get("ok"):
                            rec.update(
                                {
                                    "x": g["x"],
                                    "y": g["y"],
                                    "width": g["width"],
                                    "height": g["height"],
                                    "right": g["right"],
                                    "bottom": g["bottom"],
                                }
                            )
                            if not self._is_mock_backend():
                                self._upsert_cached_screen_object(active_sn, rec)
                enriched.append(rec)
        finally:
            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)

        container_types = {"frame", "rectangle", "circle", "triangle", "line"}
        overlaps: list[dict[str, Any]] = []
        out_of_bounds: list[dict[str, Any]] = []
        for i, a in enumerate(enriched):
            if "x" not in a:
                continue
            if a["x"] < 0 or a["y"] < 0 or (panel_width and a["right"] > panel_width) or (panel_height and a["bottom"] > panel_height):
                out_of_bounds.append({"name": a["name"], "rect": [a["x"], a["y"], a["right"], a["bottom"]]})
            for b in enriched[i + 1 :]:
                if "x" not in b:
                    continue
                if a["object_type"].lower() in container_types or b["object_type"].lower() in container_types:
                    continue
                ix0 = max(a["x"], b["x"])
                iy0 = max(a["y"], b["y"])
                ix1 = min(a["right"], b["right"])
                iy1 = min(a["bottom"], b["bottom"])
                if ix1 > ix0 and iy1 > iy0:
                    overlaps.append(
                        {
                            "object_a": a["name"],
                            "object_b": b["name"],
                            "intersection": {"x": ix0, "y": iy0, "width": ix1 - ix0, "height": iy1 - iy0},
                            "overlap_area_px": (ix1 - ix0) * (iy1 - iy0),
                        }
                    )

        return {
            "ok": True,
            "screen": parse_cmore_window_title(main.title).get("screen_name"),
            "screen_number": parse_cmore_window_title(main.title).get("screen_number"),
            "count": len(enriched),
            "objects": enriched,
            "overlap_count": len(overlaps),
            "overlaps": overlaps,
            "out_of_bounds": out_of_bounds,
        }

    def inspect_object_properties(
        self,
        object_name: str,
        *,
        screen_number: int | None = None,
        include_tabs: bool = True,
        include_geometry: bool = True,
        tab_filter: set[str] | None = None,
    ) -> dict[str, Any]:
        """Read back bound PLC/Internal tags, mode, target/popup/selectable screens, captions, numerics, pens, visibility, and password groups of an HMI object (read-only)."""
        main = self._require_main_window()
        main, _ = self._ensure_screen_navigation_mode(main)
        if screen_number is not None:
            sw = self.switch_screen(int(screen_number))
            if not sw.get("ok"):
                return sw
            main = self._require_main_window()

        sel_res = self._select_screen_object(main, object_name)
        if not sel_res.get("ok"):
            return sel_res

        geom: dict[str, Any] | None = None
        if include_geometry:
            try:
                g = self.backend.read_selected_object_geometry_via_property_list(main.handle, main.pid)
                if g.get("ok"):
                    geom = {k: g[k] for k in ("x", "y", "width", "height", "right", "bottom") if k in g}
                elif all(k in sel_res["selected"] for k in ("x", "y", "width", "height")):
                    s_obj = sel_res["selected"]
                    geom = {
                        "x": s_obj["x"],
                        "y": s_obj["y"],
                        "width": s_obj["width"],
                        "height": s_obj["height"],
                        "right": s_obj["x"] + s_obj["width"],
                        "bottom": s_obj["y"] + s_obj["height"],
                    }
            except Exception:
                geom = None
            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)

        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.edit_object"])  # 40179
        dlg = self._wait_for_dialog(main, timeout=1.8)
        if dlg is None:
            self._select_screen_object(main, object_name)
            time.sleep(0.08)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.edit_object"])
            dlg = self._wait_for_dialog(main, timeout=2.0)
        if dlg is None:
            return {
                "ok": False,
                "object_name": sel_res["selected"]["name"],
                "object_type": sel_res["selected"]["object_type"],
                "geometry": geom,
                "error": f"Property dialog did not open for {object_name!r}.",
            }

        cancel_hwnd = 0
        try:
            props = self.backend.read_vcl_object_dialog(
                dlg.handle,
                include_tabs=include_tabs,
                tab_filter=tab_filter,
            )
            cancel_hwnd = int(props.pop("_cancel_hwnd", 0) or 0)
        finally:
            try:
                if cancel_hwnd and hasattr(self.backend, "_user32") and self.backend._user32:  # type: ignore[attr-defined]
                    self.backend._user32.PostMessageW(cancel_hwnd, 0x00F5, 0, 0)  # BM_CLICK  # type: ignore[attr-defined]
                else:
                    self.backend.click_control(dlg.handle, ControlSpec(name="Cancel", control_type="Button"))
            except Exception:
                self.backend.close_window(dlg.handle)
            time.sleep(0.12)
            if self.backend.get_active_dialog(main.handle, main.pid) is not None:
                self._dismiss_dialogs(main, max_rounds=2)
            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)

        active_scr = parse_cmore_window_title(self._require_main_window().title).get("screen_number")
        return {
            "ok": True,
            "screen_number": active_scr,
            "object_name": sel_res["selected"]["name"],
            "object_type": sel_res["selected"]["object_type"],
            "geometry": geom,
            "properties": props,
        }

    def modify_screen_object(
        self,
        object_name: str,
        *,
        screen_number: int | None = None,
        action: str = "select",
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Select an existing object by name and resize/move (1px), edit properties, delete, duplicate, or z-order."""
        act = action.strip().lower().replace("-", "_")
        if act in ("lock", "unlock", "hide", "show"):
            raise ValueError(
                f"Action {action!r} is an EA9-only design-time feature (commands 40460..40463 do not exist in C-more Ver 2.78 SP2). "
                "For runtime conditional visibility on EA7, use modify_screen_object(action='edit', properties={'visibility_tag': '...'})."
            )
        valid_acts = {
            "select",
            "move",
            "resize",
            "geometry",
            "edit",
            "delete",
            "duplicate",
            "bring_to_front",
            "send_to_back",
            "bring_forward",
            "send_backward",
        }
        if act not in valid_acts:
            raise ValueError(f"Unsupported modify_screen_object action {action!r}. Valid: {', '.join(sorted(valid_acts))}.")

        if act != "select" or any(v is not None for v in (x, y, width, height, properties)):
            self.safety.check_write_allowed("cmore_modify_screen_object", target=f"{act}:{object_name}", is_live_panel_action=False)

        main = self._require_main_window()
        if screen_number is not None:
            sw = self.switch_screen(int(screen_number))
            if not sw.get("ok"):
                return sw
            main = self._require_main_window()

        sel = self._select_screen_object(main, object_name)
        if not sel.get("ok"):
            return sel

        active_sn = int(parse_cmore_window_title(main.title).get("screen_number") or 1)
        out: dict[str, Any] = {"ok": True, "action": act, "object": sel["selected"]}
        try:
            if act in ("edit", "select") and properties:
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.edit_object"])  # 40179
                dlg = self._wait_for_dialog(main, timeout=2.5)
                if dlg is None:
                    return {"ok": False, "error": f"Property dialog did not open for {object_name!r}."}
                spec_edit = dict(properties)
                spec_edit.setdefault("object_type", sel["selected"]["object_type"])
                cfg = self.backend.configure_vcl_object_dialog(dlg.handle, spec_edit)
                out["configured_fields"] = cfg.get("applied", [])
                self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=2.5)
                self._dismiss_dialogs(main, max_rounds=2)

            if any(v is not None for v in (x, y, width, height)):
                self.backend.set_grid_options(main.handle, snap_to_grid=False)
                g_res = self.backend.set_selected_object_geometry_via_property_list(
                    main.handle,
                    main.pid,
                    left=x,
                    top=y,
                    width=width,
                    height=height,
                )
                out["geometry"] = g_res
                if g_res.get("ok") and not self._is_mock_backend():
                    upd_obj = dict(sel["selected"])
                    for k_src, val_src in (("x", x), ("y", y), ("width", width), ("height", height)):
                        if val_src is not None:
                            upd_obj[k_src] = int(val_src)
                    self._upsert_cached_screen_object(active_sn, upd_obj)

            if act == "delete":
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.delete"])  # 40011
                time.sleep(0.18)
                self._dismiss_dialogs(main, max_rounds=2)
                self._remove_cached_screen_object(active_sn, str(sel["selected"]["name"]))
                if self._is_mock_backend():
                    self.backend.mock_objects[:] = [o for o in self.backend.mock_objects if o["name"] != sel["selected"]["name"]]  # type: ignore[attr-defined]
            elif act == "duplicate":
                # C-more 2.78 uses Edit -> Copy (57634) + Edit -> Paste (57637) for object duplication!
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.copy"])
                time.sleep(0.12)
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.paste"])
                time.sleep(0.22)
                if any(v is not None for v in (x, y, width, height)):
                    out["duplicate_geometry"] = self.backend.set_selected_object_geometry_via_property_list(
                        main.handle, main.pid, left=x, top=y, width=width, height=height
                    )
            elif act in ("bring_to_front", "send_to_back", "bring_forward", "send_backward"):
                self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[f"edit.order.{act}"])
                time.sleep(0.15)
        finally:
            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)

        self.safety.record_audit("cmore_modify_screen_object", target=f"{act}:{object_name}")
        return out

    def arrange_screen_objects(
        self,
        action: str,
        *,
        object_names: list[str] | None = None,
        screen_number: int | None = None,
        target_screen: int | None = None,
    ) -> dict[str, Any]:
        """Multi-select objects on a screen and align, distribute (1px arithmetic via Property List!), match size, group/ungroup, z-order, or copy_to_screen."""
        act = action.strip().lower().replace("-", "_").replace(" ", "_")
        cmd_lookup: dict[str, str] = {
            "align_left": "edit.align.left",
            "left": "edit.align.left",
            "align_center": "edit.align.vertical_center",
            "align_vertical_center": "edit.align.vertical_center",
            "vertical_center": "edit.align.vertical_center",
            "align_right": "edit.align.right",
            "right": "edit.align.right",
            "align_top": "edit.align.top",
            "top": "edit.align.top",
            "align_middle": "edit.align.horizontal_center",
            "align_horizontal_center": "edit.align.horizontal_center",
            "horizontal_center": "edit.align.horizontal_center",
            "align_bottom": "edit.align.bottom",
            "bottom": "edit.align.bottom",
            "same_size": "edit.align.same_size",
            "same_height": "edit.align.same_height",
            "same_width": "edit.align.same_width",
            "group": "edit.group",
            "ungroup": "edit.ungroup",
            "bring_to_front": "edit.order.bring_to_front",
            "send_to_back": "edit.order.send_to_back",
            "bring_forward": "edit.order.bring_forward",
            "send_backward": "edit.order.send_backward",
        }
        special_acts = {"copy_to_screen", "distribute_horizontally", "distribute_vertically"}
        if act not in cmd_lookup and act not in special_acts:
            raise ValueError(
                f"Unsupported arrange_screen_objects action {action!r}. "
                f"Valid: {', '.join(sorted(set(cmd_lookup) | special_acts))}."
            )
        self.safety.check_write_allowed("cmore_arrange_screen_objects", target=f"{act}:{screen_number}", is_live_panel_action=False)
        main = self._require_main_window()
        if screen_number is not None:
            self.switch_screen(int(screen_number))
            main = self._require_main_window()

        active_sn = int(parse_cmore_window_title(main.title).get("screen_number") or 1)
        # Exact 1-pixel arithmetic distribution via Property List (since C-more 2.78 lacks native 40090/40091 menu items)!
        if act in ("distribute_horizontally", "distribute_vertically"):
            all_objs = self._get_active_screen_objects(main)
            targets = [o["name"] for o in all_objs] if not object_names else list(object_names)
            if len(targets) < 3:
                return {"ok": True, "action": act, "selected_objects": targets, "note": "Need >= 3 objects to distribute."}
            self.backend.set_grid_options(main.handle, snap_to_grid=False)
            geoms: list[dict[str, Any]] = []
            for nm in targets:
                sel = self._select_screen_object(main, nm)
                if not sel.get("ok"):
                    return sel
                g = self.backend.read_selected_object_geometry_via_property_list(main.handle, main.pid)
                if g.get("ok"):
                    geoms.append({"name": sel["selected"]["name"], "object_type": sel["selected"].get("object_type", "HMI Object"), **g})
                elif all(k in sel["selected"] for k in ("x", "y", "width", "height")):
                    s_fb = sel["selected"]
                    geoms.append(
                        {
                            "name": s_fb["name"],
                            "object_type": s_fb.get("object_type", "HMI Object"),
                            "x": int(s_fb["x"]),
                            "y": int(s_fb["y"]),
                            "width": int(s_fb["width"]),
                            "height": int(s_fb["height"]),
                            "right": int(s_fb["x"]) + int(s_fb["width"]),
                            "bottom": int(s_fb["y"]) + int(s_fb["height"]),
                        }
                    )
            if len(geoms) >= 3:
                if act == "distribute_horizontally":
                    geoms.sort(key=lambda r: r["x"])
                    span = geoms[-1]["right"] - geoms[0]["x"]
                    total_w = sum(r["width"] for r in geoms)
                    gap = (span - total_w) / float(len(geoms) - 1)
                    cur_x = float(geoms[0]["x"]) + geoms[0]["width"] + gap
                    for item_g in geoms[1:-1]:
                        new_x = int(round(cur_x))
                        self._select_screen_object(main, item_g["name"])
                        self.backend.set_selected_object_geometry_via_property_list(main.handle, main.pid, left=new_x)
                        item_g["x"] = new_x
                        if not self._is_mock_backend():
                            self._upsert_cached_screen_object(active_sn, item_g)
                        cur_x += item_g["width"] + gap
                else:
                    geoms.sort(key=lambda r: r["y"])
                    span = geoms[-1]["bottom"] - geoms[0]["y"]
                    total_h = sum(r["height"] for r in geoms)
                    gap = (span - total_h) / float(len(geoms) - 1)
                    cur_y = float(geoms[0]["y"]) + geoms[0]["height"] + gap
                    for item_g in geoms[1:-1]:
                        new_y = int(round(cur_y))
                        self._select_screen_object(main, item_g["name"])
                        self.backend.set_selected_object_geometry_via_property_list(main.handle, main.pid, top=new_y)
                        item_g["y"] = new_y
                        if not self._is_mock_backend():
                            self._upsert_cached_screen_object(active_sn, item_g)
                        cur_y += item_g["height"] + gap
            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)
            return {"ok": True, "action": act, "method": "property_list_1px_arithmetic", "selected_objects": [g["name"] for g in geoms]}

        top_children = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
        ws = next(
            (c for c in top_children if c.get("automation_id") == "59648" and c.get("class_name") == "MDIClient"),
            None,
        ) or next((c for c in top_children if c.get("class_name") == "MDIClient"), None)
        dpi_scale = self.backend.get_window_dpi_scale(main.handle)

        selected_names: list[str] = []
        if not object_names:
            self.backend.close_floating_property_panes(main.handle, main.pid)
            if ws:
                self.backend.bring_to_foreground(main.handle)
                self.backend.click_screen(int(ws["rect"]["left"] + 40 * dpi_scale), int(ws["rect"]["top"] + 40 * dpi_scale))
                time.sleep(0.08)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.select_all"])
            time.sleep(0.15)
            selected_names = ["<ALL>"]
        elif len(object_names) == 1:
            sel = self._select_screen_object(main, object_names[0])
            if not sel.get("ok"):
                return sel
            selected_names = [object_names[0]]
            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)
        else:
            centers: list[tuple[str, int, int]] = []
            obj_geoms: list[dict[str, Any]] = []
            for nm in object_names:
                sel = self._select_screen_object(main, nm)
                if not sel.get("ok"):
                    return sel
                g = self.backend.read_selected_object_geometry_via_property_list(main.handle, main.pid)
                s_obj = sel["selected"]
                if g.get("ok"):
                    gx, gy, gw, gh = int(g["x"]), int(g["y"]), int(g["width"]), int(g["height"])
                elif all(k in s_obj for k in ("x", "y", "width", "height")):
                    gx, gy, gw, gh = int(s_obj["x"]), int(s_obj["y"]), int(s_obj["width"]), int(s_obj["height"])
                else:
                    continue
                obj_geoms.append(
                    {
                        "name": s_obj["name"],
                        "object_type": s_obj.get("object_type", "HMI Object"),
                        "x": gx,
                        "y": gy,
                        "width": gw,
                        "height": gh,
                        "right": gx + gw,
                        "bottom": gy + gh,
                    }
                )
                if ws:
                    cx = int(round(ws["rect"]["left"] + (2 + gx + gw // 2) * dpi_scale))
                    cy = int(round(ws["rect"]["top"] + (2 + gy + gh // 2) * dpi_scale))
                    centers.append((s_obj["name"], cx, cy))

            # Deterministic 1-pixel Property List alignment/sizing for align_* and same_* when >= 2 objects!
            align_1px_actions = {
                "edit.align.left",
                "edit.align.right",
                "edit.align.top",
                "edit.align.bottom",
                "edit.align.vertical_center",
                "edit.align.horizontal_center",
                "edit.align.same_width",
                "edit.align.same_height",
                "edit.align.same_size",
            }
            if act != "copy_to_screen" and cmd_lookup.get(act) in align_1px_actions and len(obj_geoms) >= 2 and not self._is_mock_backend():
                self.backend.set_grid_options(main.handle, snap_to_grid=False)
                anchor = obj_geoms[0]
                ck = cmd_lookup[act]
                for item_g in obj_geoms[1:]:
                    upd_left: int | None = None
                    upd_top: int | None = None
                    upd_w: int | None = None
                    upd_h: int | None = None
                    if ck == "edit.align.left":
                        upd_left = anchor["x"]
                    elif ck == "edit.align.right":
                        upd_left = anchor["right"] - item_g["width"]
                    elif ck == "edit.align.top":
                        upd_top = anchor["y"]
                    elif ck == "edit.align.bottom":
                        upd_top = anchor["bottom"] - item_g["height"]
                    elif ck == "edit.align.vertical_center":
                        upd_left = int(round((anchor["x"] + anchor["width"] / 2.0) - item_g["width"] / 2.0))
                    elif ck == "edit.align.horizontal_center":
                        upd_top = int(round((anchor["y"] + anchor["height"] / 2.0) - item_g["height"] / 2.0))
                    elif ck == "edit.align.same_width":
                        upd_w = anchor["width"]
                    elif ck == "edit.align.same_height":
                        upd_h = anchor["height"]
                    elif ck == "edit.align.same_size":
                        upd_w, upd_h = anchor["width"], anchor["height"]

                    self._select_screen_object(main, item_g["name"])
                    self.backend.set_selected_object_geometry_via_property_list(
                        main.handle,
                        main.pid,
                        left=upd_left,
                        top=upd_top,
                        width=upd_w,
                        height=upd_h,
                    )
                    if upd_left is not None:
                        item_g["x"] = upd_left
                    if upd_top is not None:
                        item_g["y"] = upd_top
                    if upd_w is not None:
                        item_g["width"] = upd_w
                    if upd_h is not None:
                        item_g["height"] = upd_h
                    self._upsert_cached_screen_object(active_sn, item_g)
                self.backend.close_floating_property_panes(main.handle, main.pid)
                selected_names = [g["name"] for g in obj_geoms]
                self.safety.record_audit("cmore_arrange_screen_objects", target=act, details={"objects": selected_names})
                return {"ok": True, "action": act, "command": ck, "method": "property_list_1px_exact", "selected_objects": selected_names}

            if not self._is_mock_backend():
                self.backend.close_floating_property_panes(main.handle, main.pid)
            self.backend.bring_to_foreground(main.handle)
            for idx_c, (nm, cx, cy) in enumerate(centers):
                if idx_c == 0:
                    self.backend.click_screen(cx, cy)
                else:
                    if hasattr(self.backend, "_user32") and self.backend._user32:  # type: ignore[attr-defined]
                        self.backend._user32.keybd_event(0x10, 0, 0, 0)  # VK_SHIFT down (MFC multi-select)  # type: ignore[attr-defined]
                        self.backend._user32.keybd_event(0x11, 0, 0, 0)  # VK_CONTROL down  # type: ignore[attr-defined]
                        try:
                            time.sleep(0.025)
                            self.backend.click_screen(cx, cy)
                        finally:
                            self.backend._user32.keybd_event(0x11, 0, 0x0002, 0)  # VK_CONTROL up  # type: ignore[attr-defined]
                            self.backend._user32.keybd_event(0x10, 0, 0x0002, 0)  # VK_SHIFT up  # type: ignore[attr-defined]
                    else:
                        self.backend.click_screen(cx, cy)
                selected_names.append(nm)
                time.sleep(0.06)

        if act == "copy_to_screen":
            if target_screen is None:
                raise ValueError("action='copy_to_screen' requires target_screen.")
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.copy"])
            time.sleep(0.16)
            sw_res = self.switch_screen(int(target_screen))
            if not sw_res.get("ok"):
                return sw_res
            main = self._require_main_window()
            if ws:
                self.backend.click_screen(int(ws["rect"]["left"] + 40 * dpi_scale), int(ws["rect"]["top"] + 40 * dpi_scale))
                time.sleep(0.08)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.paste"])
            time.sleep(0.22)
            self._dismiss_dialogs(main, max_rounds=2)
            return {"ok": True, "action": "copy_to_screen", "selected_objects": selected_names, "target_screen": int(target_screen)}

        cmd_key = cmd_lookup[act]
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[cmd_key])
        time.sleep(0.18)
        self._dismiss_dialogs(main, max_rounds=2)
        self.safety.record_audit("cmore_arrange_screen_objects", target=act, details={"objects": selected_names})
        return {"ok": True, "action": act, "command": cmd_key, "selected_objects": selected_names}

    def export_screen_images(
        self,
        output_dir: str,
        *,
        folder_name: str = "ScreenImages",
        image_format: str = "BMP",
        all_screens: bool = True,
        with_object_names: bool = False,
    ) -> dict[str, Any]:
        """Batch export screen PNG/BMP/JPG images via File -> Export -> Screen Image (40296, VCL TfrmExportScreenImages)."""
        self.safety.check_write_allowed("cmore_export_screen_images", target=output_dir, is_live_panel_action=False)
        out_root = Path(output_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        dest_folder = out_root / folder_name
        main = self._require_main_window()
        main, _ = self._ensure_screen_navigation_mode(main)

        if self._is_mock_backend():
            dest_folder.mkdir(parents=True, exist_ok=True)
            sample = dest_folder / f"Screen1.{image_format.strip().lower()}"
            self.backend.capture_screenshot(output_path=str(sample))
            return {"ok": True, "output_folder": str(dest_folder), "count": 1, "images": [str(sample)]}

        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.export.screen_image"])  # 40296
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("Export Screen Images dialog (40296, TfrmExportScreenImages) did not appear.")

        steps: list[str] = []
        want_fmt = image_format.strip().upper()
        try:
            hctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
            edits = sorted([c for c in hctrls if c.enabled and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")], key=lambda c: c.rect.top)
            if len(edits) >= 2:
                self.backend._set_vcl_edit_text(edits[0], str(out_root.resolve()))  # type: ignore[attr-defined]
                self.backend._set_vcl_edit_text(edits[1], folder_name)  # type: ignore[attr-defined]
                steps.append(f"dest:{dest_folder}")
            for hc in hctrls:
                if hc.class_name == "TCheckBox":
                    low = hc.text.lower()
                    if "all" in low:
                        self.backend._set_checkbox_hwnd(hc.hwnd, bool(all_screens))  # type: ignore[attr-defined]
                    elif "object" in low:
                        self.backend._set_checkbox_hwnd(hc.hwnd, bool(with_object_names))  # type: ignore[attr-defined]
                elif hc.class_name == "TRadioButton" and want_fmt and want_fmt.lower() in hc.text.lower():
                    self.backend._user32.PostMessageW(hc.hwnd, 0x00F5, 0, 0)  # type: ignore[attr-defined]
                    steps.append(f"format_radio:{hc.text}")
                elif "combo" in hc.class_name.lower() and want_fmt:
                    if self.backend._select_combo_hwnd_text(hc.hwnd, want_fmt) >= 0:  # type: ignore[attr-defined]
                        steps.append(f"format_combo:{want_fmt}")
            for bnm in ("Export", "&Export", "Save", "OK"):
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name=bnm, control_type="Button"))
                    steps.append(f"clicked:{bnm}")
                    break
                except Exception:
                    continue
            time.sleep(0.8)
        finally:
            self._dismiss_dialogs(main, max_rounds=5)

        imgs = sorted([str(p) for p in dest_folder.glob("*.*") if p.suffix.lower() in (".png", ".bmp", ".jpg", ".jpeg")]) if dest_folder.is_dir() else []
        return {"ok": len(imgs) > 0, "output_folder": str(dest_folder), "count": len(imgs), "images": imgs, "steps": steps}

    def configure_plc_to_panel(
        self,
        *,
        current_screen_tag: str | None = None,
        switch_screen_tag: str | None = None,
        backlight_tag: str | None = None,
        buzzer_tag: str | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> PLC <-> Panel (WM_COMMAND 40320, VCL TfrmPLCPanel) across both tabs and verify clean closure."""
        self.safety.check_write_allowed(
            "cmore_configure_plc_to_panel", target="setup.plc_to_panel", is_live_panel_action=False
        )
        main = self._require_main_window()
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["setup.plc_to_panel"])
        dlg = self._wait_for_dialog(main, timeout=5.0)
        if dlg is None:
            raise UIAutomationError("PLC <-> Panel dialog did not appear.")

        applied: list[str] = []

        def _set_plc_panel_combo_by_top_row(row_idx: int, label: str, tag_val: str) -> None:
            if self._is_mock_backend():
                self.backend.set_tag_combo(
                    dlg.handle, ControlSpec(control_type="ComboBox", found_index=row_idx), tag_val
                )
                applied.append(f"{label}={tag_val}")
                return
            # Delphi VCL TfrmPLCPanel enumerates TComboBox HWNDs in reverse Z-order; sort strictly by rect.top ascending!
            from pywinauto.keyboard import send_keys as pwa_send_keys

            combos = sorted(
                [
                    c
                    for c in self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    if c.enabled and "combo" in c.class_name.lower()
                ],
                key=lambda c: (c.rect.top, c.rect.left),
            )
            if row_idx >= len(combos):
                applied.append(f"{label}_warn=combo_row_{row_idx}_not_found(count={len(combos)})")
                return
            cb_c = combos[row_idx]
            # Focus combo first so Delphi cboTagEnter populates matching-datatype tags
            cx = cb_c.rect.left + max(18, (cb_c.rect.right - cb_c.rect.left) // 3)
            cy = (cb_c.rect.top + cb_c.rect.bottom) // 2
            self.backend.bring_to_foreground(dlg.handle)
            self.backend.click_screen(cx, cy)
            time.sleep(0.05)
            if self.backend._select_combo_hwnd_text(cb_c.hwnd, tag_val) >= 0:  # type: ignore[attr-defined]
                pwa_send_keys("{TAB}", pause=0.01)
                time.sleep(0.04)
            else:
                pwa_send_keys("^a{BACKSPACE}" + escape_pywinauto_keys(tag_val) + "{TAB}", pause=0.015)
                time.sleep(0.05)
            applied.append(f"{label}={tag_val}")

        if current_screen_tag:
            if not self._is_mock_backend():
                self.backend._switch_vcl_tab(dlg.handle, "Panel to PLC")  # type: ignore[attr-defined]
                time.sleep(0.15)
            else:
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name_regex="Panel to PLC"))
                except Exception:
                    pass
            try:
                # Verified Dialog.dll :: TFRMPLCPANEL TabSheet1 ('Panel to PLC') row 0 (Top=40) = cboCurScr ('Current Screen (Word)')
                _set_plc_panel_combo_by_top_row(0, "current_screen_tag", current_screen_tag)
            except Exception as exc:
                applied.append(f"current_screen_tag_warn={exc}")

        if any((switch_screen_tag, backlight_tag, buzzer_tag)):
            if not self._is_mock_backend():
                self.backend._switch_vcl_tab(dlg.handle, "PLC to Panel")  # type: ignore[attr-defined]
                time.sleep(0.18)
            else:
                try:
                    self.backend.click_control(dlg.handle, ControlSpec(name_regex="PLC to Panel"))
                except Exception:
                    pass
            # Verified Dialog.dll :: TFRMPLCPANEL TabSheet2 ('PLC to Panel') top-to-bottom row layout:
            #   row 0 (Top=40) : cboSwitchScr     -> Switch to Screen Number (Word)
            #   row 1 (Top=94) : cboBeeper        -> Beep On/Off (Discrete)       [buzzer_tag]
            #   row 6 (Top=364): cboStartScrSaver -> Start Screen Saver (Discrete) [backlight_tag]
            for row_idx, label, tag_val in (
                (0, "switch_screen_tag", switch_screen_tag),
                (1, "buzzer_tag", buzzer_tag),
                (6, "backlight_tag", backlight_tag),
            ):
                if tag_val:
                    try:
                        _set_plc_panel_combo_by_top_row(row_idx, label, tag_val)
                    except Exception as exc:
                        applied.append(f"{label}_warn={exc}")

        dialog_closed = self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=3.5)
        err_msg = self._last_dialog_error
        if not dialog_closed:
            # Never leak TfrmPLCPanel or an error modal on validation failure!
            try:
                self.backend.click_control(dlg.handle, ControlSpec(name="Cancel", control_type="Button"))
            except Exception:
                self.backend.close_window(dlg.handle)
            time.sleep(0.20)
            self._dismiss_dialogs(main, max_rounds=4)

        self.safety.record_audit(
            "cmore_configure_plc_to_panel",
            target="plc_to_panel",
            details={"applied": applied, "dialog_closed": dialog_closed, "error": err_msg},
        )
        out_res: dict[str, Any] = {
            "ok": bool(dialog_closed),
            "dialog_closed": bool(dialog_closed),
            "applied": applied,
            "state": self.get_state(),
        }
        if not dialog_closed:
            out_res["error"] = err_msg or "PLC <-> Panel validation failed; dialog cancelled cleanly."
        return out_res

    # -------------------------------------------------------------------------
    # Batch Object Placement (Direct WM_COMMAND 50001..50255 + Parts List Fallback + Multi-Tab VCL + 1px Property List)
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
        """Place, style (multi-tab VCL + 128-color swatches), and closed-loop 1px position/size EA7 HMI objects."""
        self.safety.check_write_allowed(
            "cmore_place_objects_batch",
            target=f"screen:{screen_number or 'active'}",
            is_live_panel_action=False,
        )
        if not objects:
            return {"ok": True, "placed_count": 0, "results": []}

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
            has_any_multi_tag = any(
                obj.get(k)
                for k in (
                    "indicator_tag",
                    "read_tag",
                    "write_tag",
                    "open_tag",
                    "close_tag",
                    "pv_tag",
                    "sp_tag",
                    "output_tag",
                    "step_tags",
                    "pens",
                )
            )
            if otype == "Dynamic Text":
                if not (str_tag_val or tag_val):
                    raise ValueError(
                        f"Object[{idx}] ('Dynamic Text') requires 'string_tag' or 'tag_name' (or alias 'tag') before GUI placement."
                    )
            elif otype == "Line Trend Graph":
                if not (tag_val or obj.get("pens")):
                    raise ValueError(f"Object[{idx}] ('Line Trend Graph') requires 'pens' or 'tag_name' before GUI placement.")
            elif otype in TAG_REQUIRED_HMI_OBJECTS and not has_any_multi_tag:
                if (tag_val is None or not str(tag_val).strip()) and not (otype == "Text Entry" and str_tag_val):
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

            item_dict = dict(obj)
            item_dict.update(
                {
                    "index": idx,
                    "object_type": otype,
                    "cmd_id": defaults.get("cmd_id"),
                    "x": ox,
                    "y": oy,
                    "width": ow,
                    "height": oh,
                    "tag_name": str(tag_val).strip() if tag_val is not None and str(tag_val).strip() else None,
                    "string_tag": str(str_tag_val).strip() if str_tag_val is not None and str(str_tag_val).strip() else None,
                    "label": obj.get("label") if obj.get("label") is not None else obj.get("text"),
                    "mode": obj.get("mode") if obj.get("mode") is not None else obj.get("button_type"),
                    "total_digits": obj.get("total_digits") if obj.get("total_digits") is not None else obj.get("digits"),
                    "fractional_digits": obj.get("fractional_digits") if obj.get("fractional_digits") is not None else obj.get("decimals"),
                    "leading_zeros": bool(raw_lz) if raw_lz is not None else None,
                    "line_width": int(raw_line_w) if raw_line_w is not None else None,
                    "display_frame": disp_frame,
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
            validated.append(item_dict)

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
            main = self._require_main_window()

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
        if ws is None:
            raise UIAutomationError("Could not locate Workspace (MDIClient 59648).")

        ol_lv_handle = 0
        if obj_list and obj_list.get("handle"):
            ol_children = self.backend.inspect_controls(int(obj_list["handle"]), max_depth=2, max_controls=40)
            ol_lv = next(
                (c for c in ol_children if c.get("automation_id") == "104" or c.get("class_name") == "SysListView32"),
                None,
            )
            if ol_lv and ol_lv.get("handle"):
                ol_lv_handle = int(ol_lv["handle"])

        pl_lv_handle = 0
        if parts_list and parts_list.get("handle"):
            pl_children = self.backend.inspect_controls(int(parts_list["handle"]), max_depth=2, max_controls=40)
            pl_lv = next(
                (c for c in pl_children if c.get("automation_id") == "104" or c.get("class_name") == "SysListView32"),
                None,
            )
            if pl_lv and pl_lv.get("handle"):
                pl_lv_handle = int(pl_lv["handle"])

        dpi_scale = self.backend.get_window_dpi_scale(main.handle)
        ws_rect = dict(ws["rect"])
        ws_left = int(ws_rect["left"])
        ws_top = int(ws_rect["top"])
        ol_cx = int(obj_list["center_x"]) if obj_list else (ws_left + 400)
        ol_cy = int(obj_list["center_y"]) if obj_list else (ws_top + 200)
        CANVAS_BORDER_LOGICAL_PX = 2

        def _force_close_stuck_dialogs() -> list[str]:
            cleaned: list[str] = []
            for _ in range(4):
                d = self.backend.get_active_dialog(main.handle, main.pid)
                if d is None:
                    break
                label = d.title or d.class_name
                closed_one = False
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
                time.sleep(0.25)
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
                if self.backend.get_active_dialog(main.handle, main.pid) is not None:
                    entry["pre_cleaned_dialogs"] = _force_close_stuck_dialogs()

                # Close floating Property List opened by the previous object's 1px geometry step so it never occludes right-side canvas drops on 800x600+ panels!
                if not self._is_mock_backend():
                    self.backend.close_floating_property_panes(main.handle, main.pid)

                drop_x = int(round(ws_left + (CANVAS_BORDER_LOGICAL_PX + item["x"]) * dpi_scale))
                drop_y = int(round(ws_top + (CANVAS_BORDER_LOGICAL_PX + item["y"]) * dpi_scale))
                dlg: WindowInfo | None = None

                # Strategy 1 (V6.0 Fast Direct Creation): WM_COMMAND 50001..50255 + canvas drag/click!
                cmd_id = item.get("cmd_id")
                lookup_otype = "Digital Clock" if item["object_type"] == "Calendar" else item["object_type"]
                if cmd_id:
                    self.backend.bring_to_foreground(main.handle)
                    self.backend.post_menu_command(main.handle, int(cmd_id))
                    time.sleep(0.05)
                    end_x = drop_x + int(round(min(item["width"], 80) * dpi_scale))
                    end_y = drop_y + int(round(min(item["height"], 48) * dpi_scale))
                    self.backend.drag_drop_screen(drop_x, drop_y, end_x, end_y)
                    dlg = self._wait_for_dialog(main, timeout=1.4, poll_interval=0.03)
                    if dlg is not None:
                        entry["placement_method"] = f"direct_cmd:{cmd_id}"
                    elif item["object_type"] == "Line":
                        # Line (50001) draws directly onto the canvas without opening TfrmLine on release; open via 40179 if styling requested!
                        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["edit.edit_object"])
                        dlg = self._wait_for_dialog(main, timeout=1.0, poll_interval=0.03)
                        if dlg is not None:
                            entry["placement_method"] = f"direct_cmd_line_edit:{cmd_id}"

                # Strategy 2 (Battle-Tested V5.1 Parts List Drag Fallback):
                if dlg is None and obj_list is not None:
                    for drag_attempt in range(2):
                        self.backend.bring_to_foreground(main.handle)
                        src_x, src_y = ol_cx, ol_cy
                        if (
                            drag_attempt == 0
                            and cached_otype == lookup_otype
                            and cached_src_xy is not None
                        ):
                            src_x, src_y = cached_src_xy
                            entry["source_item"] = cached_src_item
                            if cached_drag_source:
                                entry["drag_source"] = cached_drag_source
                        elif ol_lv_handle:
                            matched = self.backend.ensure_listview_item_visible(
                                ol_lv_handle, name=lookup_otype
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
                                cached_otype = lookup_otype
                                cached_src_xy = (src_x, src_y)
                                cached_src_item = entry.get("source_item", "")
                                cached_drag_source = entry.get("drag_source", "")

                        self.backend.drag_drop_screen(src_x, src_y, drop_x, drop_y)
                        dlg = self._wait_for_dialog(main, timeout=1.8, poll_interval=0.03)
                        if dlg is not None:
                            entry["placement_method"] = "parts_list_drag"
                            break
                        cached_otype = None
                        time.sleep(0.12)

                if dlg is None:
                    entry["error"] = (
                        f"Property dialog did not open after placing {item['object_type']!r} at ({drop_x}, {drop_y})."
                    )
                    results.append(entry)
                    continue

                prop_dlg_handle = dlg.handle
                cfg_res = self.backend.configure_vcl_object_dialog(prop_dlg_handle, item)
                entry["configured_fields"] = cfg_res.get("applied", [])
                assigned_obj_name = ""
                if not self._is_mock_backend():
                    try:
                        q_props = self.backend.read_vcl_object_dialog(prop_dlg_handle, include_tabs=False)
                        assigned_obj_name = str(q_props.get("object_name") or "").strip()
                    except Exception:
                        assigned_obj_name = ""
                if not assigned_obj_name:
                    assigned_obj_name = f"{item['object_type'].replace(' ', '')}{item['index'] + 1}"
                entry["object_name"] = assigned_obj_name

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

                if post_dlg is not None and (
                    post_dlg.class_name == "TfrmTagDBAdd"
                    or "tag name - add" in (post_dlg.title or "").lower()
                ):
                    is_num = any(
                        k in item["object_type"].lower()
                        for k in ("numeric", "meter", "thumbwheel", "slider", "increment", "trend", "multi-state")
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
                    for add_lbl in ("Add", "OK", "Apply"):
                        try:
                            self.backend.click_control(post_dlg.handle, ControlSpec(name=add_lbl, control_type="Button"))
                            entry["configured_fields"].append("auto_added_internal_tag:True")
                            break
                        except Exception:
                            continue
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
                if not self._is_mock_backend():
                    active_sn_b = int(
                        screen_number
                        if screen_number is not None
                        else (parse_cmore_window_title(main.title).get("screen_number") or 1)
                    )
                    self._upsert_cached_screen_object(
                        active_sn_b,
                        {
                            "name": assigned_obj_name,
                            "raw": f"{assigned_obj_name} ({item['object_type']})",
                            "object_type": item["object_type"],
                            "is_screen": False,
                            "x": item["x"],
                            "y": item["y"],
                            "width": item["width"],
                            "height": item["height"],
                        },
                    )
            except Exception as exc:
                _force_close_stuck_dialogs()
                entry["error"] = str(exc)
            results.append(entry)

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
    # Libraries, Live Tag CRUD & Rename, Diagnostics, Cross-Reference, Audit & Custom Keypads
    # -------------------------------------------------------------------------

    def manage_libraries(
        self,
        library_type: str = "sound",
        *,
        action: str = "list",
        file_path: str | None = None,
        part_name: str | None = None,
        x: int = 80,
        y: int = 80,
    ) -> dict[str, Any]:
        """List, import, export, or place items from C-more 2.78 Sound (40254), Graphic (40253), Object (40252), or Screen (40251) Libraries."""
        ltype = library_type.strip().lower()
        act = action.strip().lower()
        lib_cmds = {
            "sound": "tool.sound_library",
            "graphic": "tool.graphic_library",
            "object": "tool.object_library",
            "screen": "tool.screen_library",
        }
        if ltype not in lib_cmds:
            raise ValueError(f"library_type must be one of {sorted(lib_cmds)} (got {library_type!r}).")
        if act not in ("list", "import", "export", "place"):
            raise ValueError(f"action must be 'list', 'import', 'export', or 'place' (got {action!r}).")
        if act in ("import", "export", "place"):
            self.safety.check_write_allowed("cmore_manage_libraries", target=f"{ltype}:{act}", is_live_panel_action=False)

        main = self._require_main_window()
        if self._is_mock_backend():
            if act == "list":
                return {"ok": True, "library_type": ltype, "count": 1, "items": ["Default"]}
            return {"ok": True, "library_type": ltype, "action": act, "file_path": file_path, "placed_part": part_name}

        self.backend.bring_to_foreground(main.handle)

        if act in ("import", "export"):
            if not file_path:
                raise ValueError(f"action={act!r} requires file_path.")
            src_p = Path(file_path).resolve()
            if act == "import" and not src_p.is_file():
                raise FileNotFoundError(f"Library file not found: {file_path}")

            # Raw .wav / .bmp / .olb asset copy to EA7 User <Type> directory if importing raw user asset
            raw_dir_map = {
                "sound": ("User Sound", {".wav"}),
                "graphic": ("User Graphic", {".bmp", ".png", ".jpg", ".jpeg"}),
                "object": ("User Object", {".olb"}),
            }
            if act == "import" and ltype in raw_dir_map and src_p.suffix.lower() in raw_dir_map[ltype][1]:
                sub_folder, _exts = raw_dir_map[ltype]
                inst = discover_cmore_installation(self.config)
                cand_dirs: list[Path] = []
                if inst.virtualstore_dir:
                    cand_dirs.append(Path(inst.virtualstore_dir) / sub_folder)
                if inst.install_dir:
                    cand_dirs.append(Path(inst.install_dir) / sub_folder)
                for cdir in cand_dirs:
                    try:
                        cdir.mkdir(parents=True, exist_ok=True)
                        dst_f = cdir / src_p.name
                        shutil.copy2(src_p, dst_f)
                        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[lib_cmds[ltype]])
                        time.sleep(0.3)
                        return {"ok": True, "library_type": ltype, "action": "import", "file_path": str(src_p), "installed_to": str(dst_f)}
                    except PermissionError:
                        continue

            cmd_ie = "file.import.library" if act == "import" else "file.export.library"
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[cmd_ie])
            fdlg = self._wait_for_dialog(main, timeout=4.5)
            if fdlg is None:
                raise UIAutomationError(f"Library {act} dialog did not appear.")
            steps_lib: list[str] = []
            try:
                if fdlg.class_name == "#32770":
                    self.backend.complete_file_dialog(fdlg.handle, str(src_p), mode="open" if act == "import" else "save")
                    steps_lib.append("completed_win32_file_dialog")
                else:
                    # VCL TfrmImportLibrary / TfrmExportLibrary
                    hctrls = self.backend._enum_hwnd_controls(fdlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    edits = sorted([c for c in hctrls if c.enabled and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")], key=lambda c: c.rect.top)
                    if act == "export" and len(edits) >= 2:
                        src_p.parent.mkdir(parents=True, exist_ok=True)
                        self.backend._set_vcl_edit_text(edits[0], str(src_p.parent))  # type: ignore[attr-defined]
                        self.backend._set_vcl_edit_text(edits[1], src_p.stem)  # type: ignore[attr-defined]
                        for hc in hctrls:
                            if hc.class_name == "TCheckBox" and ltype in hc.text.lower():
                                self.backend._set_checkbox_hwnd(hc.hwnd, True)  # type: ignore[attr-defined]
                        self.backend.click_control(fdlg.handle, ControlSpec(name="Export", control_type="Button"))
                        steps_lib.append("clicked:Export")
                    elif act == "import" and edits:
                        self.backend._set_vcl_edit_text(edits[0], str(src_p.parent))  # type: ignore[attr-defined]
                        for hc in hctrls:
                            if hc.class_name == "TCheckBox" and "all" in hc.text.lower():
                                self.backend._set_checkbox_hwnd(hc.hwnd, True)  # type: ignore[attr-defined]
                        self.backend.click_control(fdlg.handle, ControlSpec(name="Import", control_type="Button"))
                        steps_lib.append("clicked:Import")
                time.sleep(0.5)
            finally:
                self._dismiss_dialogs(main, max_rounds=4)
            return {"ok": True, "library_type": ltype, "action": act, "file_path": str(src_p), "steps": steps_lib}

        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS[lib_cmds[ltype]])
        time.sleep(0.35)
        dlg = self.backend.get_active_dialog(main.handle, main.pid)
        if dlg is not None and ltype == "screen":
            items_s: list[str] = []
            lv_1715 = next(
                (c for c in self.backend._enum_hwnd_controls(dlg.handle, visible_only=True) if c.ctrl_id == 1715 or c.class_name == "SysListView32"),  # type: ignore[attr-defined]
                None,
            )
            if lv_1715 is not None:
                rows_1715 = self.backend.read_win32_listview_table(lv_1715.hwnd, main.pid, ncols=3)  # type: ignore[attr-defined]
                items_s = [r[0].strip() for r in rows_1715 if r and r[0].strip()]
            self.backend.close_window(dlg.handle)
            time.sleep(0.20)
            return {"ok": True, "library_type": ltype, "count": len(items_s), "items": items_s}

        top_c = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
        parts_pane = next((c for c in top_c if c.get("automation_id") == "5008" or c.get("name") == "Parts List"), None)
        if parts_pane is None:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["view.window.parts_list"])
            time.sleep(0.30)
            top_c = self.backend.inspect_controls(main.handle, max_depth=1, max_controls=60)
            parts_pane = next((c for c in top_c if c.get("automation_id") == "5008" or c.get("name") == "Parts List"), None)

        lv_h = 0
        items: list[str] = []
        if parts_pane and parts_pane.get("handle"):
            sub_c = self.backend.inspect_controls(int(parts_pane["handle"]), max_depth=3, max_controls=120)
            lv = next((s for s in sub_c if s.get("class_name") == "SysListView32"), None)
            if lv and lv.get("handle"):
                lv_h = int(lv["handle"])
            items = [str(s.get("name") or "") for s in sub_c if s.get("control_type") == "ListItem" and s.get("name")]

        if act == "list":
            return {"ok": True, "library_type": ltype, "count": len(items), "items": items}

        if not part_name:
            raise ValueError("action='place' requires part_name.")
        if not lv_h:
            return {"ok": False, "error": "Parts List SysListView32 not found."}
        hit = self.backend.ensure_listview_item_visible(lv_h, name=part_name)
        if hit is None:
            return {"ok": False, "error": f"Library item {part_name!r} not found in {ltype} library.", "available": items}
        ws = next((c for c in top_c if c.get("class_name") == "MDIClient"), None)
        if ws is None:
            raise UIAutomationError("Workspace MDIClient not found.")
        scale = self.backend.get_window_dpi_scale(main.handle)
        dst_x = int(round(ws["rect"]["left"] + (2 + int(x)) * scale))
        dst_y = int(round(ws["rect"]["top"] + (2 + int(y)) * scale))
        self.backend.drag_drop_screen(int(hit["center_x"]), int(hit["center_y"]), dst_x, dst_y)
        time.sleep(0.35)
        pdlg = self.backend.get_active_dialog(main.handle, main.pid)
        if pdlg is not None:
            self._confirm_dialog_ok_and_wait_closed(main, pdlg.handle, timeout=2.5)
        return {"ok": True, "library_type": ltype, "action": "place", "placed_part": hit["name"], "at": [x, y]}

    def manage_tags(
        self,
        action: str = "list",
        *,
        tag_name: str | None = None,
        new_name: str | None = None,
        device_name: str = "<INTERNAL>",
        data_type: str = "Discrete",
        address: str | None = None,
        data_count: int = 1,
        retentive: bool = False,
        include_internal: bool = True,
        include_system_tags: bool = False,
        include_system: bool | None = None,
        filter_device: str | None = None,
        used_only: bool | None = None,
        keep_tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """List, add, edit, rename (auto-updating all bound HMI objects!), delete, or delete_unused tags in Tag Name Database (40397, VCL TfrmTagDB)."""
        if include_system is not None:
            include_system_tags = bool(include_system)
        act = action.strip().lower()
        valid_actions = ("list", "add", "edit", "rename", "delete", "delete_unused")
        if act not in valid_actions:
            raise ValueError(f"Unsupported manage_tags action {action!r}. Valid: {', '.join(valid_actions)}.")
        if act in ("add", "edit", "rename", "delete") and not (tag_name and tag_name.strip()):
            raise ValueError(f"manage_tags action={act!r} requires a non-empty tag_name.")
        if act == "rename" and not (new_name and new_name.strip()):
            raise ValueError("manage_tags action='rename' requires a non-empty new_name.")
        if act != "list":
            self.safety.check_write_allowed("cmore_manage_tags", target=f"{act}:{tag_name or 'unused'}", is_live_panel_action=False)

        main = self._require_main_window()

        if self._is_mock_backend():
            mock_store: list[dict[str, Any]] = getattr(
                self.backend,
                "_mock_tag_db",
                [
                    {"tag_no": 1, "device_name": "<INTERNAL>", "tag_name": "C0", "data_type": "Discrete", "address": "", "data_count": 1, "retentive": False, "access": "R/W", "used": True, "is_system": False},
                    {"tag_no": 2, "device_name": "<INTERNAL>", "tag_name": "OLD_SPARE", "data_type": "Unsigned_int_16", "address": "", "data_count": 1, "retentive": False, "access": "R/W", "used": False, "is_system": False},
                ],
            )
            self.backend._mock_tag_db = mock_store  # type: ignore[attr-defined]
            if act == "list":
                filtered_m = [
                    t
                    for t in mock_store
                    if (include_system_tags or not t["is_system"])
                    and (not filter_device or t["device_name"].lower() == filter_device.strip().lower())
                    and (used_only is None or t["used"] == bool(used_only))
                    and (not tag_name or tag_name.strip().lower() in t["tag_name"].lower())
                ]
                return {"ok": True, "action": "list", "count": len(filtered_m), "tags": filtered_m}
            if act == "add":
                rec_m = {"tag_no": len(mock_store) + 1, "device_name": device_name, "tag_name": str(tag_name).strip(), "data_type": normalize_cmore_data_type(data_type), "address": address or "", "data_count": int(data_count), "retentive": bool(retentive), "access": "R/W", "used": False, "is_system": False}
                mock_store.append(rec_m)
                return {"ok": True, "action": "add", "tag": rec_m}
            if act in ("rename", "edit"):
                hit_m = next((t for t in mock_store if t["tag_name"].lower() == str(tag_name).strip().lower()), None)
                if not hit_m:
                    return {"ok": False, "error": f"Tag {tag_name!r} not found."}
                prev_nm = hit_m["tag_name"]
                if new_name:
                    hit_m["tag_name"] = new_name.strip()
                return {"ok": True, "action": act, "previous_name": prev_nm, "tag": hit_m}
            if act == "delete":
                before_n = len(mock_store)
                mock_store[:] = [t for t in mock_store if t["tag_name"].lower() != str(tag_name).strip().lower()]
                return {"ok": len(mock_store) < before_n, "action": "delete", "deleted": [str(tag_name).strip()]}
            if act == "delete_unused":
                del_names = [t["tag_name"] for t in mock_store if not t["used"] and not t["is_system"]]
                mock_store[:] = [t for t in mock_store if t["used"] or t["is_system"]]
                return {"ok": True, "action": "delete_unused", "deleted_count": len(del_names), "deleted": del_names}

        # Live C-more 2.78 TfrmTagDB uses LVS_OWNERDRAWFIXED | LVS_OWNERDATA (LVM_GETITEMTEXT returns '').
        # For 'list', use C-more's native CSV export (with_unused=True vs with_unused=False) for exact 100% inventory + 'used' status!
        if act == "list":
            tmp_tag_dir = Path(tempfile.mkdtemp(prefix="cmore_ea7_taglist_"))
            try:
                all_res = self.export_tag_database(
                    str(tmp_tag_dir / "all_tags.csv"),
                    with_internal=bool(include_internal),
                    with_unused=True,
                )
                all_csv = Path(all_res["exported_path"]) if all_res.get("exported_path") else None
                all_parsed = parse_tag_csv(all_csv) if (all_csv and all_csv.is_file()) else []

                used_res = self.export_tag_database(
                    str(tmp_tag_dir / "used_tags.csv"),
                    with_internal=bool(include_internal),
                    with_unused=False,
                )
                used_csv = Path(used_res["exported_path"]) if used_res.get("exported_path") else None
                used_names = {
                    t.tag_name.strip().lower()
                    for t in (parse_tag_csv(used_csv) if (used_csv and used_csv.is_file()) else [])
                }

                built_rows: list[dict[str, Any]] = []
                for idx_t, tr in enumerate(all_parsed, start=1):
                    is_sys_t = tr.device_name.upper() in ("<INTERNAL>", "INTERNAL") and tr.tag_name.upper().startswith("SYS ")
                    is_used_t = tr.tag_name.strip().lower() in used_names
                    built_rows.append(
                        {
                            "tag_no": idx_t,
                            "device_name": tr.device_name,
                            "tag_name": tr.tag_name,
                            "data_type": tr.data_type,
                            "address": tr.address,
                            "data_count": tr.data_count,
                            "retentive": bool(tr.retentive),
                            "used": is_used_t,
                            "is_system": is_sys_t,
                        }
                    )

                filtered = [
                    r
                    for r in built_rows
                    if (include_system_tags or not r["is_system"])
                    and (not filter_device or r["device_name"].lower().strip("<>") == filter_device.strip().lower().strip("<>"))
                    and (used_only is None or r["used"] == bool(used_only))
                    and (not tag_name or tag_name.strip().lower() in r["tag_name"].lower())
                ]
                return {
                    "ok": True,
                    "action": "list",
                    "count": len(filtered),
                    "total_in_database": len(built_rows),
                    "tags": filtered,
                }
            finally:
                shutil.rmtree(tmp_tag_dir, ignore_errors=True)

        unused_precheck_names: list[str] = []
        if act == "delete_unused":
            pre_list = self.manage_tags(
                "list",
                include_internal=include_internal,
                include_system_tags=False,
                filter_device=filter_device,
                used_only=False,
            )
            keep_lower = {k.strip().lower() for k in (keep_tags or []) if k and k.strip()}
            unused_precheck_names = [
                str(r["tag_name"])
                for r in pre_list.get("tags", [])
                if not r.get("is_system") and not r.get("used") and str(r["tag_name"]).lower() not in keep_lower
            ]
            if not unused_precheck_names:
                return {"ok": True, "action": "delete_unused", "deleted_count": 0, "deleted": []}

        import ctypes

        u32 = self.backend._user32  # type: ignore[attr-defined]
        self.backend.bring_to_foreground(main.handle)
        self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["database.tag_name"])  # 40397
        tdlg = self._wait_for_dialog(main, timeout=5.0)
        if tdlg is None:
            raise UIAutomationError("Tag Name Database dialog (40397, TfrmTagDB) did not appear.")

        committed = False

        def _click_vcl_btn(parent_h: int, *names: str) -> bool:
            want_set = {n.strip().lower().replace("&", "") for n in names}
            for hc in self.backend._enum_hwnd_controls(parent_h, visible_only=True):  # type: ignore[attr-defined]
                if hc.class_name in ("TButton", "TBitBtn", "Button"):
                    lbl = hc.text.strip().lower().replace("&", "")
                    if lbl in want_set or any(lbl.startswith(w) for w in want_set):
                        u32.PostMessageW(hc.hwnd, 0x00F5, 0, 0)
                        return True
            return False

        def _ensure_tag_db_user_filters() -> int:
            for hc in self.backend._enum_hwnd_controls(tdlg.handle, visible_only=True):  # type: ignore[attr-defined]
                if hc.class_name == "TCheckBox":
                    low = hc.text.lower()
                    if "display" in low and "internal" in low:
                        self.backend._set_checkbox_hwnd(hc.hwnd, True)  # type: ignore[attr-defined]
                    elif "display" in low and "system" in low:
                        self.backend._set_checkbox_hwnd(hc.hwnd, False)  # type: ignore[attr-defined]
                elif hc.class_name == "TComboBox":
                    if self.backend._send_msg_timeout(hc.hwnd, 0x014C, -1, "ALL") >= 0:  # type: ignore[attr-defined]
                        self.backend._select_combo_hwnd_text(hc.hwnd, "ALL")  # type: ignore[attr-defined]
            time.sleep(0.10)
            for hc in self.backend._enum_hwnd_controls(tdlg.handle, visible_only=True):  # type: ignore[attr-defined]
                if hc.class_name in ("TListView", "TTntListView.UnicodeClass", "SysListView32"):
                    return hc.hwnd
            return 0

        def _get_lv_count(lv_hwnd: int) -> int:
            return int(self.backend._send_msg_timeout(lv_hwnd, 0x1004, 0, 0) or 0) if lv_hwnd else 0  # type: ignore[attr-defined]

        def _select_lv_row(lv_hwnd: int, row_index: int) -> bool:
            pt = self.backend.get_win32_listview_item_screen_center(lv_hwnd, main.pid, row_index)  # type: ignore[attr-defined]
            if pt is not None:
                self.backend.bring_to_foreground(tdlg.handle)
                self.backend.click_screen(pt[0], pt[1])
                time.sleep(0.10)
                return True
            return False

        def _read_open_tag_edit_dialog(sub_h: int, row_idx: int) -> dict[str, Any]:
            ctrls = self.backend._enum_hwnd_controls(sub_h, visible_only=True)  # type: ignore[attr-defined]
            combos = sorted([c for c in ctrls if c.enabled and "combo" in c.class_name.lower()], key=lambda c: (c.rect.top // 16, c.rect.left))
            dev_cb = next(
                (
                    c
                    for c in combos
                    if self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "INTERNAL") >= 0  # type: ignore[attr-defined]
                    or self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "DEV") >= 0  # type: ignore[attr-defined]
                ),
                None,
            )
            dt_cb = next(
                (
                    c
                    for c in combos
                    if self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "Discrete") >= 0  # type: ignore[attr-defined]
                    or self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "Unsigned") >= 0  # type: ignore[attr-defined]
                ),
                None,
            )
            edits = sorted(
                [c for c in ctrls if c.enabled and c.class_name in ("TEdit", "TTntEdit.UnicodeClass")],
                key=lambda c: (c.rect.top // 16, c.rect.left),
            )
            tag_info_gb = next((c for c in ctrls if c.class_name == "TGroupBox" and "tag info" in c.text.lower()), None)
            if tag_info_gb is not None:
                in_info_eds = [
                    e
                    for e in edits
                    if tag_info_gb.rect.top <= e.rect.top <= tag_info_gb.rect.bottom
                    and (dev_cb is None or e.rect.top >= dev_cb.rect.top)
                ]
            elif dev_cb is not None:
                in_info_eds = [e for e in edits if e.rect.top > dev_cb.rect.top]
            else:
                in_info_eds = sorted(edits, key=lambda e: e.rect.right - e.rect.left, reverse=True)
            name_ed = in_info_eds[0] if in_info_eds else (max(edits, key=lambda e: e.rect.right - e.rect.left) if edits else None)
            tname_val = name_ed.text.strip() if name_ed is not None else ""
            dev_val = self.backend._read_combo_hwnd(dev_cb.hwnd) if dev_cb is not None else "<INTERNAL>"  # type: ignore[attr-defined]
            dt_val = self.backend._read_combo_hwnd(dt_cb.hwnd) if dt_cb is not None else "Discrete"  # type: ignore[attr-defined]
            ret_cb = next((c for c in ctrls if c.class_name == "TCheckBox" and "retentive" in c.text.lower()), None)
            ret_val = self.backend._read_checkbox_state_hwnd(ret_cb.hwnd) if ret_cb is not None else False  # type: ignore[attr-defined]
            return {
                "row_index": row_idx,
                "tag_no": int(edits[0].text.strip()) if (edits and edits[0].text.strip().isdigit()) else (row_idx + 1),
                "device_name": dev_val,
                "tag_name": tname_val,
                "data_type": dt_val,
                "address": edits[-1].text.strip() if len(edits) >= 4 else "",
                "retentive": ret_val,
                "is_system": dev_val.upper() in ("<INTERNAL>", "INTERNAL") and tname_val.upper().startswith("SYS "),
            }

        def _locate_tag_row_via_edit_probe(lv_hwnd: int, target_name: str, *, keep_edit_open: bool) -> tuple[int, dict[str, Any]] | None:
            cnt_rows = _get_lv_count(lv_hwnd)
            if cnt_rows <= 0:
                return None
            want_up = target_name.strip().upper()
            probed: set[int] = set()

            def _probe_idx(idx_p: int) -> tuple[int, dict[str, Any]] | None:
                probed.add(idx_p)
                if not _select_lv_row(lv_hwnd, idx_p):
                    return None
                _click_vcl_btn(tdlg.handle, "Edit...", "Edit")
                sub_p = 0
                dl_p = time.time() + 1.5
                while time.time() < dl_p:
                    time.sleep(0.04)
                    sub_p = self.backend._find_pid_top_hwnd(main.pid, exclude_hwnds={main.handle, tdlg.handle})  # type: ignore[attr-defined]
                    if sub_p:
                        break
                if not sub_p:
                    return None
                info_p = _read_open_tag_edit_dialog(sub_p, idx_p)
                if info_p["tag_name"].upper() == want_up and keep_edit_open:
                    return (sub_p, info_p)
                if not _click_vcl_btn(sub_p, "Close", "Cancel"):
                    self.backend.close_window(sub_p)
                cl_dl = time.time() + 0.6
                while time.time() < cl_dl and u32.IsWindowVisible(sub_p):
                    time.sleep(0.03)
                return (0, info_p)

            lo, hi = 0, cnt_rows - 1
            while lo <= hi:
                mid = (lo + hi) // 2
                res_p = _probe_idx(mid)
                if res_p is None:
                    break
                sub_open, info_m = res_p
                cur_up = info_m["tag_name"].upper()
                if cur_up == want_up:
                    return (sub_open, info_m)
                if cur_up < want_up:
                    lo = mid + 1
                else:
                    hi = mid - 1

            for idx_rem in range(cnt_rows):
                if idx_rem in probed:
                    continue
                res_p = _probe_idx(idx_rem)
                if res_p is not None and res_p[1]["tag_name"].upper() == want_up:
                    return res_p
            return None

        def _populate_vcl_tag_add_edit(
            sub_h: int,
            *,
            set_dev: str | None,
            set_tname: str | None,
            set_dt: str | None,
            set_addr: str | None,
            set_ret: bool | None,
            set_cnt: int | None,
        ) -> list[str]:
            from pywinauto.keyboard import send_keys as pwa_send_keys

            sub_app: list[str] = []
            ctrls = self.backend._enum_hwnd_controls(sub_h, visible_only=True)  # type: ignore[attr-defined]
            combos = sorted([c for c in ctrls if c.enabled and "combo" in c.class_name.lower()], key=lambda c: (c.rect.top // 16, c.rect.left))

            # Locate Device & DataType combos by inspecting dropdown items!
            dev_cb = next(
                (
                    c
                    for c in combos
                    if self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "INTERNAL") >= 0  # type: ignore[attr-defined]
                    or self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "DEV") >= 0  # type: ignore[attr-defined]
                ),
                None,
            )
            dt_cb = next(
                (
                    c
                    for c in combos
                    if self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "Discrete") >= 0  # type: ignore[attr-defined]
                    or self.backend._send_msg_timeout(c.hwnd, 0x014C, -1, "Unsigned") >= 0  # type: ignore[attr-defined]
                ),
                None,
            )

            if set_dev is not None and dev_cb is not None:
                norm_dev = "<INTERNAL>" if "INTERNAL" in set_dev.upper() else set_dev.strip()
                if (
                    self.backend._select_combo_hwnd_text(dev_cb.hwnd, norm_dev) >= 0  # type: ignore[attr-defined]
                    or self.backend._select_combo_hwnd_text(dev_cb.hwnd, norm_dev.strip("<>")) >= 0  # type: ignore[attr-defined]
                ):
                    sub_app.append(f"device_name:{norm_dev}")
                    time.sleep(0.06)

            if set_dt is not None and dt_cb is not None:
                norm_dt = normalize_cmore_data_type(set_dt)
                if (
                    self.backend._select_combo_hwnd_text(dt_cb.hwnd, norm_dt) >= 0  # type: ignore[attr-defined]
                    or self.backend._select_combo_hwnd_text(dt_cb.hwnd, norm_dt.replace("_", " ")) >= 0  # type: ignore[attr-defined]
                ):
                    sub_app.append(f"data_type:{norm_dt}")
                    time.sleep(0.06)

            # Re-enumerate enabled TEdits in TfrmTagDBAdd:
            # Top narrow TEdit (above 'Tag Information' TGroupBox / dev_cb) is Tag Number ('73') — DO NOT overwrite!
            # edtTagName is INSIDE 'Tag Information' TGroupBox (below dev_cb, widest TEdit in dialog).
            ctrls = self.backend._enum_hwnd_controls(sub_h, visible_only=True)  # type: ignore[attr-defined]
            edits = sorted(
                [c for c in ctrls if c.enabled and c.class_name in ("TEdit", "TTntEdit.UnicodeClass")],
                key=lambda c: (c.rect.top // 16, c.rect.left),
            )
            tag_info_gb = next((c for c in ctrls if c.class_name == "TGroupBox" and "tag info" in c.text.lower()), None)
            if tag_info_gb is not None:
                in_info_eds = [
                    e
                    for e in edits
                    if tag_info_gb.rect.top <= e.rect.top <= tag_info_gb.rect.bottom
                    and (dev_cb is None or e.rect.top >= dev_cb.rect.top)
                ]
            elif dev_cb is not None:
                in_info_eds = [e for e in edits if e.rect.top > dev_cb.rect.top]
            else:
                in_info_eds = sorted(edits, key=lambda e: e.rect.right - e.rect.left, reverse=True)
            name_ed = in_info_eds[0] if in_info_eds else (max(edits, key=lambda e: e.rect.right - e.rect.left) if edits else None)
            if set_tname is not None and name_ed is not None:
                self.backend.click_screen((name_ed.rect.left + name_ed.rect.right) // 2, (name_ed.rect.top + name_ed.rect.bottom) // 2)
                time.sleep(0.03)
                pwa_send_keys("^a{BACKSPACE}" + escape_pywinauto_keys(set_tname), pause=0.01)
                self.backend._set_vcl_edit_text(name_ed, set_tname)  # type: ignore[attr-defined]
                sub_app.append(f"tag_name:{set_tname}")

            if set_cnt is not None and int(set_cnt) > 1:
                cnt_eds = [
                    e
                    for e in edits
                    if (name_ed is None or e.hwnd != name_ed.hwnd)
                    and (dt_cb is None or e.rect.top >= dt_cb.rect.top)
                    and e.text.strip().isdigit()
                ]
                if cnt_eds:
                    self.backend._set_vcl_edit_text(cnt_eds[0], str(int(set_cnt)))  # type: ignore[attr-defined]
                    sub_app.append(f"data_count:{int(set_cnt)}")

            if set_ret is not None:
                for c in ctrls:
                    if c.enabled and c.class_name == "TCheckBox" and "retentive" in c.text.lower():
                        self.backend._set_checkbox_hwnd(c.hwnd, bool(set_ret))  # type: ignore[attr-defined]
                        sub_app.append(f"retentive:{bool(set_ret)}")
                        break

            if set_addr is not None and set_addr.strip():
                addr_val = set_addr.strip()
                ctrls = self.backend._enum_hwnd_controls(sub_h, visible_only=True)  # type: ignore[attr-defined]
                mem_cbs = [
                    c
                    for c in ctrls
                    if c.enabled
                    and "combo" in c.class_name.lower()
                    and (dev_cb is None or c.hwnd != dev_cb.hwnd)
                    and (dt_cb is None or c.hwnd != dt_cb.hwnd)
                ]
                m_mt = re.match(r"^([A-Za-z]+)(\d.*)$", addr_val)
                if m_mt and mem_cbs:
                    pref_mt, rest_mt = m_mt.group(1), m_mt.group(2)
                    for mcb in mem_cbs:
                        cnt_m = self.backend._send_msg_timeout(mcb.hwnd, 0x0146, 0, 0)  # type: ignore[attr-defined]
                        matched_m = False
                        for idx_m in range(max(0, cnt_m)):
                            tl_m = self.backend._send_msg_timeout(mcb.hwnd, 0x0149, idx_m, 0)  # type: ignore[attr-defined]
                            bf_m = ctypes.create_unicode_buffer(max(1, tl_m) + 2)
                            self.backend._send_msg_timeout(mcb.hwnd, 0x0148, idx_m, ctypes.addressof(bf_m))  # type: ignore[attr-defined]
                            if bf_m.value.strip().upper() == pref_mt.upper():
                                self.backend._select_combo_hwnd_text(mcb.hwnd, bf_m.value.strip())  # type: ignore[attr-defined]
                                addr_val = rest_mt
                                matched_m = True
                                time.sleep(0.04)
                                break
                        if matched_m:
                            break
                ctrls = self.backend._enum_hwnd_controls(sub_h, visible_only=True)  # type: ignore[attr-defined]
                addr_eds = sorted(
                    [
                        c
                        for c in ctrls
                        if c.enabled
                        and c.class_name == "TEdit"
                        and (name_ed is None or c.hwnd != name_ed.hwnd)
                        and (dt_cb is None or c.rect.top > dt_cb.rect.bottom)
                    ],
                    key=lambda c: c.rect.top,
                )
                if addr_eds:
                    aed = addr_eds[-1]
                    self.backend.click_screen((aed.rect.left + aed.rect.right) // 2, (aed.rect.top + aed.rect.bottom) // 2)
                    time.sleep(0.03)
                    pwa_send_keys("^a{BACKSPACE}" + escape_pywinauto_keys(addr_val), pause=0.01)
                    self.backend._set_vcl_edit_text(aed, addr_val)  # type: ignore[attr-defined]
                    sub_app.append(f"address:{set_addr.strip()}")

            return sub_app

        def _confirm_tag_warning_or_error(excl_set: set[int]) -> tuple[bool, str]:
            """Handle #32770 or VCL TfrmTagDBWarning popups; return (is_error, message)."""
            pop_h = self.backend._find_pid_top_hwnd(main.pid, exclude_hwnds=excl_set)  # type: ignore[attr-defined]
            if not pop_h:
                return (False, "")
            p_info = self.backend._window_info_from_hwnd(pop_h)  # type: ignore[attr-defined]
            p_msg = self.backend.read_dialog_message_text(pop_h) or p_info.title
            if p_info.class_name == "TfrmTagDBWarning":
                _click_vcl_btn(pop_h, "OK", "Yes")
                time.sleep(0.18)
                return (False, p_msg)
            is_err = any(w in p_msg.lower() for w in ("error", "invalid", "already exists", "duplicate", "cannot"))
            if not _click_vcl_btn(pop_h, "Yes", "OK"):
                self.backend.close_window(pop_h)
            time.sleep(0.18)
            return (is_err, p_msg)

        try:
            lv_h = _ensure_tag_db_user_filters()
            before_cnt = _get_lv_count(lv_h)

            if act == "add":
                t_clean = str(tag_name).strip()
                _click_vcl_btn(tdlg.handle, "Add...", "Add")
                time.sleep(0.30)
                sub_h = self.backend._find_pid_top_hwnd(main.pid, exclude_hwnds={main.handle, tdlg.handle})  # type: ignore[attr-defined]
                if not sub_h:
                    raise UIAutomationError("TfrmTagDBAdd ('Tag Name - Add') dialog did not appear.")
                try:
                    sub_app = _populate_vcl_tag_add_edit(
                        sub_h,
                        set_dev=device_name,
                        set_tname=t_clean,
                        set_dt=data_type,
                        set_addr=address if "INTERNAL" not in device_name.upper() else None,
                        set_ret=retentive,
                        set_cnt=data_count,
                    )
                    _click_vcl_btn(sub_h, "Add", "OK", "Apply")
                    time.sleep(0.28)
                    is_err, err_msg = _confirm_tag_warning_or_error({main.handle, tdlg.handle, sub_h})
                    if is_err:
                        return {"ok": False, "action": "add", "error": f"C-more 2.78 rejected tag {t_clean!r}: {err_msg}"}
                finally:
                    if u32.IsWindowVisible(sub_h):
                        if not _click_vcl_btn(sub_h, "Close", "Cancel"):
                            self.backend.close_window(sub_h)
                        time.sleep(0.20)

                after_cnt = _get_lv_count(lv_h)
                if after_cnt > before_cnt:
                    _click_vcl_btn(tdlg.handle, "OK", "Close")
                    committed = True
                    time.sleep(0.30)
                    self._dismiss_dialogs(main, max_rounds=3)
                    norm_dev = "<INTERNAL>" if "INTERNAL" in device_name.upper() else device_name.strip()
                    added_rec = {
                        "tag_no": after_cnt,
                        "device_name": norm_dev,
                        "tag_name": t_clean,
                        "data_type": normalize_cmore_data_type(data_type),
                        "address": (address or "") if norm_dev != "<INTERNAL>" else "",
                        "data_count": int(data_count),
                        "retentive": bool(retentive),
                        "used": False,
                        "is_system": False,
                    }
                    self.safety.record_audit("cmore_manage_tags", target=f"add:{t_clean}", details={"applied": sub_app})
                    return {"ok": True, "action": "add", "applied": sub_app, "tag": added_rec}
                return {"ok": False, "action": "add", "error": f"Tag {t_clean!r} did not increase Tag Name Database count ({before_cnt} -> {after_cnt})."}

            if act in ("rename", "edit"):
                t_clean = str(tag_name).strip()
                if t_clean.upper().startswith("SYS "):
                    return {"ok": False, "action": act, "error": f"System tag {t_clean!r} is read-only and cannot be modified."}
                located = _locate_tag_row_via_edit_probe(lv_h, t_clean, keep_edit_open=True)
                if located is None or not located[0]:
                    return {"ok": False, "action": act, "error": f"Tag {t_clean!r} not found in Tag Name Database."}
                sub_h, target_row = located
                target_new_name = new_name.strip() if new_name else target_row["tag_name"]
                try:
                    sub_app = _populate_vcl_tag_add_edit(
                        sub_h,
                        set_dev=device_name if (act == "edit" and device_name.strip("<>").upper() != target_row["device_name"].strip("<>").upper()) else None,
                        set_tname=target_new_name if target_new_name != target_row["tag_name"] else None,
                        set_dt=data_type if (act == "edit" and normalize_cmore_data_type(data_type).lower().replace("_", " ") != target_row["data_type"].lower().replace("_", " ")) else None,
                        set_addr=address if (act == "edit" and address is not None) else None,
                        set_ret=retentive if act == "edit" else None,
                        set_cnt=data_count if (act == "edit" and int(data_count) > 1) else None,
                    )
                    _click_vcl_btn(sub_h, "Apply", "OK", "Add")
                    time.sleep(0.28)
                    is_err, err_msg = _confirm_tag_warning_or_error({main.handle, tdlg.handle, sub_h})
                    if is_err:
                        return {"ok": False, "action": act, "error": f"C-more 2.78 rejected {act} on {t_clean!r}: {err_msg}"}
                finally:
                    if u32.IsWindowVisible(sub_h):
                        if not _click_vcl_btn(sub_h, "Close", "Cancel"):
                            self.backend.close_window(sub_h)
                        time.sleep(0.20)

                _click_vcl_btn(tdlg.handle, "OK", "Close")
                committed = True
                time.sleep(0.35)
                _confirm_tag_warning_or_error({main.handle})
                self._dismiss_dialogs(main, max_rounds=3)
                edited_rec = dict(target_row)
                edited_rec.pop("row_index", None)
                edited_rec["tag_name"] = target_new_name
                self.safety.record_audit("cmore_manage_tags", target=f"{act}:{t_clean}->{target_new_name}", details={"applied": sub_app})
                return {
                    "ok": True,
                    "action": act,
                    "previous_name": target_row["tag_name"],
                    "applied": sub_app,
                    "tag": edited_rec,
                }

            if act == "delete":
                t_clean = str(tag_name).strip()
                if t_clean.upper().startswith("SYS "):
                    return {"ok": False, "action": "delete", "error": f"System tag {t_clean!r} cannot be deleted."}
                located = _locate_tag_row_via_edit_probe(lv_h, t_clean, keep_edit_open=False)
                if located is None:
                    return {"ok": False, "action": "delete", "error": f"Tag {t_clean!r} not found in Tag Name Database."}
                _, target_row = located
                _click_vcl_btn(tdlg.handle, "Delete")
                time.sleep(0.25)
                _is_err, warn_msg = _confirm_tag_warning_or_error({main.handle, tdlg.handle})
                after_cnt = _get_lv_count(lv_h)
                if after_cnt < before_cnt:
                    _click_vcl_btn(tdlg.handle, "OK", "Close")
                    committed = True
                    time.sleep(0.30)
                    self._dismiss_dialogs(main, max_rounds=2)
                    self.safety.record_audit("cmore_manage_tags", target=f"delete:{t_clean}")
                    return {"ok": True, "action": "delete", "deleted": [target_row["tag_name"]]}
                return {
                    "ok": False,
                    "action": "delete",
                    "used": True,
                    "error": f"Tag {t_clean!r} could not be deleted (likely in use): {warn_msg}",
                }

            if act == "delete_unused":
                deleted_names: list[str] = []
                for del_nm in unused_precheck_names:
                    cur_cnt = _get_lv_count(lv_h)
                    loc_d = _locate_tag_row_via_edit_probe(lv_h, del_nm, keep_edit_open=False)
                    if loc_d is None:
                        continue
                    _click_vcl_btn(tdlg.handle, "Delete")
                    time.sleep(0.22)
                    _confirm_tag_warning_or_error({main.handle, tdlg.handle})
                    if _get_lv_count(lv_h) < cur_cnt:
                        deleted_names.append(loc_d[1]["tag_name"])
                _click_vcl_btn(tdlg.handle, "OK", "Close")
                committed = True
                time.sleep(0.30)
                self._dismiss_dialogs(main, max_rounds=2)
                self.safety.record_audit("cmore_manage_tags", target="delete_unused", details={"deleted": deleted_names})
                return {"ok": True, "action": "delete_unused", "deleted_count": len(deleted_names), "deleted": deleted_names}
        finally:
            if not committed:
                try:
                    if u32.IsWindowVisible(tdlg.handle):
                        if not _click_vcl_btn(tdlg.handle, "Cancel", "Close"):
                            self.backend.close_window(tdlg.handle)
                        time.sleep(0.20)
                except Exception:
                    pass
                self._dismiss_dialogs(main, max_rounds=2)
        return {"ok": False}

    def get_project_diagnostics(
        self,
        *,
        project_info: bool = True,
        tag_counts: bool = True,
        runtime_memory: bool = True,
        update_project_info: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Read (and optionally update) Project Information (40419), Tag Cross Reference counts (40396, Refresh=1614), and Project Memory usage (40443, Dlg 514)."""
        if update_project_info:
            self.safety.check_write_allowed("cmore_get_project_diagnostics", target="project_information", is_live_panel_action=False)

        main = self._require_main_window()
        if self._is_mock_backend():
            inv_m = self._inspect_tag_database_inventory() if tag_counts else None
            return {
                "ok": True,
                "project_information": {"title": "Demo EA7 HMI", **(update_project_info or {})} if project_info else None,
                "tag_counts": (
                    {
                        **inv_m,
                        "used": inv_m["used_user_tags"],
                        "unused": inv_m["unused_user_tags"],
                        "total": inv_m["total_user_tags"],
                    }
                    if inv_m is not None
                    else None
                ),
                "runtime_memory": (
                    {
                        "summary": "Project Memory: 124 KB / 10240 KB",
                        "breakdown": self._parse_project_memory_rows(
                            [["1", "Setup", "2,056,699", ""], ["2", "Database", "12,684", ""]]
                        ),
                    }
                    if runtime_memory
                    else None
                ),
            }

        out: dict[str, Any] = {"ok": True}

        # 1. Project Information (40419)
        if project_info or update_project_info:
            self.backend.bring_to_foreground(main.handle)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["file.project_information"])  # 40419
            dlg = self._wait_for_dialog(main, timeout=4.0)
            if dlg is not None:
                try:
                    ctrls = self.backend._enum_hwnd_controls(dlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    edits = sorted([c for c in ctrls if c.enabled and "edit" in c.class_name.lower()], key=lambda c: c.rect.top)
                    field_keys = ["title", "subject", "author", "company", "comments"]
                    if update_project_info:
                        for idx_f, fk in enumerate(field_keys):
                            if fk in update_project_info and idx_f < len(edits):
                                self.backend._set_vcl_edit_text(edits[idx_f], str(update_project_info[fk]))  # type: ignore[attr-defined]
                    p_info: dict[str, str] = {}
                    for idx_f, ed in enumerate(edits):
                        k = field_keys[idx_f] if idx_f < len(field_keys) else f"field_{idx_f}"
                        p_info[k] = self.backend._get_hwnd_text(ed.hwnd).strip()  # type: ignore[attr-defined]
                    for st in [c for c in ctrls if c.class_name == "Static" and c.text.strip()]:
                        if ":" in st.text:
                            parts = st.text.split(":", 1)
                            p_info[parts[0].strip().lower().replace(" ", "_")] = parts[1].strip()
                    out["project_information"] = p_info
                    if update_project_info:
                        self._confirm_dialog_ok_and_wait_closed(main, dlg.handle, timeout=2.5)
                    else:
                        self.backend.close_window(dlg.handle)
                        time.sleep(0.2)
                finally:
                    self._dismiss_dialogs(main, max_rounds=2)

        # 2. Authoritative User Tag Inventory via Tag Name Database (40397)
        if tag_counts:
            inv = self._inspect_tag_database_inventory()
            out["tag_counts"] = {
                **inv,
                "total": inv["total_user_tags"],
                "used": inv["used_user_tags"],
                "unused": inv["unused_user_tags"],
            }

        # 3. Project Memory (40443, Dlg 514: SysTreeView32 1004, SysListView32 1051 [No., Item, Size, ...], Refresh 1614, summary 1735)
        if runtime_memory:
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["tool.project_memory"])  # 40443
            mdlg = self._wait_for_dialog(main, timeout=4.0)
            if mdlg is not None:
                try:
                    try:
                        self.backend.click_control(mdlg.handle, ControlSpec(automation_id="1614", control_type="Button"))
                        time.sleep(0.25)
                    except Exception:
                        pass
                    ctrls = self.backend._enum_hwnd_controls(mdlg.handle, visible_only=True)  # type: ignore[attr-defined]
                    mem_info: dict[str, Any] = {}
                    for c in ctrls:
                        if c.class_name == "Static" and c.text.strip():
                            if c.ctrl_id == 1735 or "kb" in c.text.lower() or "mb" in c.text.lower() or "%" in c.text:
                                mem_info[f"static_{c.ctrl_id}"] = c.text.strip()
                        elif c.class_name == "SysListView32":
                            rows_m = self.backend.read_win32_listview_table(c.hwnd, main.pid, ncols=5)  # type: ignore[attr-defined]
                            mem_info["breakdown"] = self._parse_project_memory_rows(rows_m)
                    out["runtime_memory"] = mem_info
                finally:
                    self.backend.close_window(mdlg.handle)
                    time.sleep(0.2)
                    self._dismiss_dialogs(main, max_rounds=2)

        return out

    @staticmethod
    def _parse_project_memory_rows(rows_m: list[list[str]]) -> list[dict[str, Any]]:
        """Parse EA7 Project Memory (40443) SysListView32 rows ([No., Item, Size, ...] or [Item, Size, Limit])."""
        breakdown: list[dict[str, Any]] = []
        for r in rows_m:
            c0 = (r[0] if len(r) > 0 else "").strip()
            if not c0:
                continue
            if c0.isdigit():
                item_nm = (r[1] if len(r) > 1 else "").strip()
                sz_val = (r[2] if len(r) > 2 else "").strip()
                lim_val = (r[3] if len(r) > 3 else "").strip()
                if not item_nm and not sz_val:
                    continue
                entry: dict[str, Any] = {
                    "index": int(c0),
                    "item": item_nm,
                    "size": sz_val,
                }
                if lim_val:
                    entry["limit"] = lim_val
                breakdown.append(entry)
            else:
                entry = {
                    "item": c0,
                    "size": (r[1] if len(r) > 1 else "").strip(),
                    "limit": (r[2] if len(r) > 2 else "").strip(),
                }
                breakdown.append(entry)
        return breakdown

    def _inspect_tag_database_inventory(self) -> dict[str, Any]:
        res = self.manage_tags("list", include_system_tags=False)
        tags = list(res.get("tags", []))
        unused = [t["tag_name"] for t in tags if not t.get("used")]
        return {
            "total_user_tags": len(tags),
            "used_user_tags": len(tags) - len(unused),
            "unused_user_tags": len(unused),
            "unused_tag_names": unused,
        }

    def inspect_cross_reference_and_flow(
        self,
        *,
        screen_number: int | None = None,
        tag_filter: str | None = None,
        include_events: bool = True,
    ) -> dict[str, Any]:
        """Build a per-tag cross-reference map and directed screen navigation flow graph with orphan screen detection."""
        main = self._require_main_window()
        main, _ = self._ensure_screen_navigation_mode(main)
        screens_res = self.list_screens()
        all_screens = list(screens_res.get("screens", []))
        orig_screen = screens_res.get("active_screen")
        screen_nums = {int(s["screen_number"]) for s in all_screens if s.get("screen_number") is not None}
        screen_name_by_num = {int(s["screen_number"]): str(s.get("name") or "") for s in all_screens if s.get("screen_number") is not None}

        tag_list_res = self.manage_tags("list", include_system_tags=False)
        user_tags = list(tag_list_res.get("tags", []))

        tag_xref: dict[str, list[dict[str, Any]]] = {}
        nav_edges: list[dict[str, Any]] = []
        screen_summaries: list[dict[str, Any]] = []

        def _record_tag_ref(tname: str, entry: dict[str, Any]) -> None:
            tn = tname.strip()
            if not tn:
                return
            if tag_filter and tag_filter.strip().lower() not in tn.lower():
                return
            tag_xref.setdefault(tn, []).append(entry)

        for s in all_screens:
            sn = int(s["screen_number"])
            bg = s.get("background_screen")
            if bg is not None:
                nav_edges.append(
                    {
                        "from_screen": sn,
                        "to_screen": int(bg),
                        "via": "Background Screen",
                        "object_name": None,
                        "valid_target": int(bg) in screen_nums,
                    }
                )

        target_screens = (
            [s for s in all_screens if int(s["screen_number"]) == int(screen_number)]
            if screen_number is not None
            else all_screens
        )

        _STATIC_NON_XREF_TYPES = {"line", "rectangle", "circle", "triangle", "frame", "static bitmap"}
        _XREF_TABS = {"Pen", "Screen", "Move", "Rotation", "Option"}

        for s in target_screens:
            sn = int(s["screen_number"])
            sname = str(s.get("name") or "")
            sw = self.switch_screen(sn)
            if not sw.get("ok"):
                continue
            main = self._require_main_window()
            objs = self._get_active_screen_objects(main)
            scr_tag_count = 0
            for obj in objs:
                oname = str(obj["name"])
                otype = str(obj["object_type"])
                if otype.strip().lower() in _STATIC_NON_XREF_TYPES:
                    continue
                insp = self.inspect_object_properties(
                    oname,
                    screen_number=None,
                    include_tabs=True,
                    include_geometry=False,
                    tab_filter=_XREF_TABS,
                )
                if not insp.get("ok"):
                    continue
                p = insp.get("properties") or {}
                for role, tval in (p.get("tags") or {}).items():
                    scr_tag_count += 1
                    _record_tag_ref(
                        str(tval),
                        {
                            "source": "screen_object",
                            "screen_number": sn,
                            "screen_name": sname,
                            "object_name": oname,
                            "object_type": otype,
                            "property": role,
                        },
                    )
                t_scr = p.get("target_screen")
                if isinstance(t_scr, int):
                    nav_edges.append(
                        {
                            "from_screen": sn,
                            "to_screen": t_scr,
                            "via": otype or "Screen Change Pushbutton",
                            "object_name": oname,
                            "valid_target": t_scr in screen_nums,
                        }
                    )
                pop_scr = p.get("popup_screen")
                if isinstance(pop_scr, int):
                    nav_edges.append(
                        {
                            "from_screen": sn,
                            "to_screen": pop_scr,
                            "via": otype or "Show Popup Window",
                            "object_name": oname,
                            "valid_target": pop_scr in screen_nums,
                        }
                    )
                for sel_scr in p.get("selectable_screens") or []:
                    nav_edges.append(
                        {
                            "from_screen": sn,
                            "to_screen": int(sel_scr),
                            "via": otype or "Screen Selector",
                            "object_name": oname,
                            "valid_target": int(sel_scr) in screen_nums,
                        }
                    )
            screen_summaries.append({"screen_number": sn, "screen_name": sname, "object_count": len(objs), "tag_binding_count": scr_tag_count})

        event_count = 0
        if include_events and not self._is_mock_backend():
            tmp_evt_dir = Path(tempfile.mkdtemp(prefix="cmore_ea7_xref_evt_"))
            try:
                exp = self.export_event_manager(str(tmp_evt_dir / "xref_events.xls"), mode="all")
                evt_files = list(exp.get("files") or ([exp["exported_path"]] if exp.get("exported_path") else []))
                for ef in evt_files:
                    if str(ef).lower().endswith(".xls") and Path(ef).is_file():
                        pe = parse_event_xls(ef)
                        for ev in pe.get("events", []):
                            event_count += 1
                            ev_name = str(ev.get("event_name") or "")
                            trig_t = str(ev.get("tag_name") or "").strip()
                            if trig_t:
                                _record_tag_ref(
                                    trig_t,
                                    {
                                        "source": "event_manager",
                                        "screen_number": None,
                                        "screen_name": None,
                                        "object_name": ev_name,
                                        "object_type": "Event Trigger",
                                        "property": "trigger_tag",
                                    },
                                )
                            for act_e in ev.get("actions") or []:
                                atype = str(act_e.get("action_type") or "")
                                if act_e.get("tag_name"):
                                    _record_tag_ref(
                                        str(act_e["tag_name"]),
                                        {
                                            "source": "event_manager",
                                            "screen_number": None,
                                            "screen_name": None,
                                            "object_name": ev_name,
                                            "object_type": f"Event Action ({atype})",
                                            "property": "action_tag",
                                        },
                                    )
                                sc_dest = act_e.get("screen_change")
                                if sc_dest is not None and str(sc_dest).isdigit() and int(sc_dest) > 0:
                                    nav_edges.append(
                                        {
                                            "from_screen": "*",
                                            "to_screen": int(sc_dest),
                                            "via": "Event Manager ScreenChange",
                                            "object_name": ev_name,
                                            "valid_target": int(sc_dest) in screen_nums,
                                        }
                                    )
            except Exception:
                pass
            finally:
                shutil.rmtree(tmp_evt_dir, ignore_errors=True)

        if orig_screen and int(orig_screen) in screen_nums:
            self.switch_screen(int(orig_screen))

        startup_roots = [int(s["screen_number"]) for s in all_screens if s.get("is_startup")]
        if not startup_roots and all_screens:
            startup_roots = [int(all_screens[0]["screen_number"])]

        reachable: set[int] = set(startup_roots)
        for ed in nav_edges:
            if ed["from_screen"] == "*" and ed["valid_target"]:
                reachable.add(int(ed["to_screen"]))
        queue: deque[int] = deque(sorted(reachable))
        while queue:
            cur_s = queue.popleft()
            for ed in nav_edges:
                if ed["from_screen"] == cur_s and ed["valid_target"]:
                    nxt_s = int(ed["to_screen"])
                    if nxt_s not in reachable:
                        reachable.add(nxt_s)
                        queue.append(nxt_s)

        orphan_screens = [
            {"screen_number": sn, "name": screen_name_by_num.get(sn, "")}
            for sn in sorted(screen_nums - reachable)
        ]
        broken_targets = [ed for ed in nav_edges if not ed["valid_target"]]
        unused_tags = [t["tag_name"] for t in user_tags if not t.get("used")]

        return {
            "ok": True,
            "inspected_screens": screen_summaries,
            "event_count_scanned": event_count,
            "referenced_tag_count": len(tag_xref),
            "tag_cross_reference": tag_xref,
            "unused_tags": unused_tags,
            "navigation_graph": {
                "startup_screens": startup_roots,
                "edge_count": len(nav_edges),
                "edges": nav_edges,
                "reachable_screens": sorted(reachable),
                "orphan_screens": orphan_screens,
                "broken_screen_targets": broken_targets,
            },
        }

    def audit_project(self, *, check_geometry: bool = False) -> dict[str, Any]:
        """Run a comprehensive EA7 project audit: screens, background links, unused tags, project memory, and optional overlap scan."""
        main = self._require_main_window()
        main, _ = self._ensure_screen_navigation_mode(main)
        screens_info = self.list_screens()
        screens = list(screens_info.get("screens", []))
        screen_nums = {int(s["screen_number"]) for s in screens if s.get("screen_number") is not None}

        startup_screens = [int(s["screen_number"]) for s in screens if s.get("is_startup")]
        bg_links: list[dict[str, Any]] = []
        broken_bg_refs: list[dict[str, Any]] = []
        for s in screens:
            bg = s.get("background_screen")
            if bg is not None:
                link = {"screen": s["screen_number"], "uses_background_screen": int(bg)}
                bg_links.append(link)
                if int(bg) not in screen_nums:
                    broken_bg_refs.append(link)

        diag = self.get_project_diagnostics(project_info=True, tag_counts=False, runtime_memory=True)
        tag_inv = self._inspect_tag_database_inventory()

        geometry_audit: list[dict[str, Any]] = []
        total_overlaps = 0
        if check_geometry:
            orig_scr = screens_info.get("active_screen")
            for s in screens:
                sn = int(s["screen_number"])
                insp = self.inspect_screen_objects(screen_number=sn, include_geometry=True)
                total_overlaps += int(insp.get("overlap_count", 0))
                geometry_audit.append(
                    {
                        "screen_number": sn,
                        "name": s.get("name"),
                        "object_count": insp.get("count", 0),
                        "overlap_count": insp.get("overlap_count", 0),
                        "overlaps": insp.get("overlaps", []),
                    }
                )
            if orig_scr and orig_scr in screen_nums:
                self.switch_screen(int(orig_scr))

        warnings: list[str] = []
        if broken_bg_refs:
            warnings.append(f"Broken background_screen references detected: {broken_bg_refs}")
        if tag_inv.get("unused_user_tags", 0) > 0:
            warnings.append(
                f"{tag_inv['unused_user_tags']} unused user tag(s) in Tag Name Database: {tag_inv['unused_tag_names'][:15]}"
            )
        if total_overlaps > 0:
            warnings.append(f"Detected {total_overlaps} overlapping foreground widget pair(s) across screens.")

        return {
            "ok": True,
            "healthy": len(broken_bg_refs) == 0 and total_overlaps == 0,
            "project_information": diag.get("project_information"),
            "runtime_memory": diag.get("runtime_memory"),
            "screen_count": len(screens),
            "screens": screens,
            "navigation_flow": {
                "startup_screens": startup_screens or ([screens[0]["screen_number"]] if screens else []),
                "background_screen_links": bg_links,
                "broken_background_references": broken_bg_refs,
            },
            "tag_audit": tag_inv,
            "geometry_audit": geometry_audit if check_geometry else None,
            "warnings": warnings,
        }

    def configure_custom_keypad(
        self,
        action: str = "list",
        *,
        keypad_number: int | None = None,
        keypad_name: str | None = None,
        background_color: int | str | None = None,
        exit_keypad_mode: bool | None = None,
        return_screen: int = 1,
    ) -> dict[str, Any]:
        """Inspect, select, customize background color, or exit EA7's 6 built-in virtual keypads via Database -> Define Keypad (40403)."""
        act = action.strip().lower()
        if act not in ("list", "select", "configure", "exit"):
            raise ValueError(f"Unsupported configure_custom_keypad action {action!r}. Valid: list, select, configure, exit.")
        if act == "configure" or background_color is not None:
            self.safety.check_write_allowed("cmore_configure_custom_keypad", target=f"{act}:{keypad_number or keypad_name or 'keypad'}", is_live_panel_action=False)

        main = self._require_main_window()
        if act == "exit":
            sw_back = self.switch_screen(int(return_screen))
            return {"ok": sw_back.get("ok", True), "action": "exit", "returned_to_screen": sw_back.get("active_screen"), "state": self.get_state()}

        should_exit = True if exit_keypad_mode is None and act in ("list", "configure") else (False if exit_keypad_mode is None else bool(exit_keypad_mode))

        if self._is_mock_backend():
            keypads_m = [
                {"keypad_number": 11000, "name": "DEC Keypad", "style": "EA7 Classic Default"},
                {"keypad_number": 11001, "name": "HEX Keypad", "style": "EA7 Classic Default"},
                {"keypad_number": 11002, "name": "OCT Keypad", "style": "EA7 Classic Default"},
                {"keypad_number": 11003, "name": "FLOAT Keypad", "style": "EA7 Classic Default"},
                {"keypad_number": 11004, "name": "ASCII Keypad", "style": "EA7 Classic Default"},
                {"keypad_number": 11005, "name": "Password Keypad", "style": "EA7 Classic Default"},
            ]
            return {"ok": True, "action": act, "count": len(keypads_m), "keypads": keypads_m}

        cur_num = parse_cmore_window_title(main.title).get("screen_number")
        if not (isinstance(cur_num, int) and cur_num >= 10000):
            self.backend.close_floating_property_panes(main.handle, main.pid)
            self.backend.bring_to_foreground(main.handle)
            self.backend.post_menu_command(main.handle, CMORE_MENU_COMMANDS["database.define_keypad"])  # 40403
            time.sleep(0.45)
            kdlg = self.backend.get_active_dialog(main.handle, main.pid)
            if kdlg is not None:
                for okb in ("OK", "Yes", "Close"):
                    try:
                        self.backend.click_control(kdlg.handle, ControlSpec(name=okb, control_type="Button"))
                        break
                    except Exception:
                        continue
                time.sleep(0.20)
            main = self._require_main_window()

        raw_kps = self.backend.list_navigation_screens_detailed(main.handle, main.pid)
        keypads = [
            {
                "keypad_number": int(k["screen_number"]),
                "name": k["name"],
                "style": "EA7 Classic Default",
                "memory_size": k.get("memory_size"),
                "row_index": k["row_index"],
                "lv_hwnd": k["lv_hwnd"],
            }
            for k in raw_kps
            if int(k["screen_number"]) >= 10000
        ]

        applied: list[str] = []
        selected_kp: dict[str, Any] | None = None
        if act in ("select", "configure") and (keypad_number is not None or keypad_name is not None):
            target_kp = next(
                (
                    kp
                    for kp in keypads
                    if (keypad_number is not None and kp["keypad_number"] == int(keypad_number))
                    or (keypad_name and keypad_name.strip().lower() in kp["name"].lower())
                ),
                None,
            )
            if target_kp is None:
                if should_exit:
                    self.switch_screen(int(return_screen))
                return {
                    "ok": False,
                    "action": act,
                    "error": f"Keypad {keypad_number or keypad_name!r} not found.",
                    "available_keypads": [{k: v for k, v in x.items() if k not in ("row_index", "lv_hwnd")} for x in keypads],
                }
            selected_kp = {k: v for k, v in target_kp.items() if k not in ("row_index", "lv_hwnd")}
            pt = self.backend.get_win32_listview_item_screen_center(int(target_kp["lv_hwnd"]), main.pid, int(target_kp["row_index"]))  # type: ignore[attr-defined]
            if pt:
                self.backend.click_screen(pt[0], pt[1], double=True)
                time.sleep(0.35)

        if background_color is not None:
            bg_res = self.configure_screen(background_color=background_color)
            applied.extend(bg_res.get("actions", []))

        if should_exit:
            self.switch_screen(int(return_screen))

        clean_kps = [{k: v for k, v in x.items() if k not in ("row_index", "lv_hwnd")} for x in keypads]
        return {
            "ok": True,
            "action": act,
            "count": len(clean_kps),
            "keypads": clean_kps,
            "selected_keypad": selected_kp,
            "applied": applied,
            "state": self.get_state(),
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
                if key in ("database.log_manager", "database.log_list", "tool.runtime_memory"):
                    raise ValueError(
                        f"Menu command {command!r} is an EA9-only command. "
                        "On C-more Ver 2.78 SP2 (EA7), use 'tool.project_memory' for memory diagnostics or cmore_configure_data_logging for CF1/CF2/USB logging."
                    )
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

    def _resolve_ui_target_window(
        self,
        target: str = "auto",
        *,
        fallback_to_main_on_missing_dialog: bool = False,
    ) -> tuple[WindowInfo | None, str | None]:
        """Resolve UIA/Win32 target window across EA-PGM.exe ('auto', 'main', 'dialog') and EA-Run.exe ('simulator', 'simulator_tags', 'simulator_dialog')."""
        t_low = (target or "auto").strip().lower()
        if t_low in ("simulator", "simulator_display"):
            wins = self.backend.find_simulator_windows()
            disp = wins.get("display")
            if disp is None:
                return (None, "EA-Run.exe simulator display window ('C-more Simulation') is not running.")
            return (disp, None)
        if t_low in ("simulator_tags", "simulator_control"):
            wins = self.backend.find_simulator_windows()
            ctrl = wins.get("control")
            if ctrl is None:
                return (None, "EA-Run.exe Simulation control/Tag List window (#32770 'Simulation') is not running.")
            return (ctrl, None)
        if t_low == "simulator_dialog":
            wins = self.backend.find_simulator_windows()
            disp = wins.get("display")
            ctrl = wins.get("control")
            sim_ref = disp or ctrl
            if sim_ref is None:
                return (None, "EA-Run.exe simulator is not running.")
            excl = {w.handle for w in (disp, ctrl) if w is not None}
            if hasattr(self.backend, "_find_pid_top_hwnd") and hasattr(self.backend, "_window_info_from_hwnd"):
                modal_h = int(
                    self.backend._find_pid_top_hwnd(  # type: ignore[attr-defined]
                        sim_ref.pid,
                        class_name="#32770",
                        exclude_hwnds=excl,
                    )
                    or 0
                )
                if modal_h:
                    return (
                        self.backend._window_info_from_hwnd(  # type: ignore[attr-defined]
                            modal_h,
                            pid=sim_ref.pid,
                            process_name="EA-Run.exe",
                        ),
                        None,
                    )
            cand_dlg = self.backend.get_active_dialog(sim_ref.handle, sim_ref.pid)
            if cand_dlg is not None and cand_dlg.handle not in excl:
                return (cand_dlg, None)
            return ((ctrl or disp), None)

        main = self._require_main_window()
        dlg = self.backend.get_active_dialog(main.handle, main.pid)
        if t_low == "dialog":
            if dlg is None:
                if fallback_to_main_on_missing_dialog:
                    return (main, None)
                return (None, "No active modal dialog found.")
            return (dlg, None)
        if t_low == "auto" and dlg is not None:
            return (dlg, None)
        return (main, None)

    def inspect_ui(
        self,
        *,
        target: str = "auto",
        max_depth: int = 4,
        max_controls: int = 120,
        control_type: str | None = None,
    ) -> dict[str, Any]:
        """Inspect UIA controls of EA-PGM.exe ('auto', 'main', 'dialog') or EA-Run.exe ('simulator', 'simulator_tags', 'simulator_dialog')."""
        win, err = self._resolve_ui_target_window(target, fallback_to_main_on_missing_dialog=False)
        if win is None:
            return {"ok": False, "error": err or f"Target window {target!r} not found.", "controls": []}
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
        win, err = self._resolve_ui_target_window(target, fallback_to_main_on_missing_dialog=True)
        if win is None:
            return {"ok": False, "error": err or f"Target window {target!r} not found."}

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
        """Capture unoccluded PNG screenshot of EA-PGM.exe, active dialog, EA-Run display, Simulation Tag List, or full screen."""
        t_low = target.strip().lower()
        handle: int | None = None
        if t_low in ("simulator", "simulator_display"):
            wins = self.backend.find_simulator_windows()
            sim = wins.get("display") or wins.get("control")
            if sim:
                handle = sim.handle
        elif t_low in ("simulator_control", "simulator_tags"):
            wins = self.backend.find_simulator_windows()
            ctrl = wins.get("control") or wins.get("display")
            if ctrl:
                handle = ctrl.handle
        elif t_low == "dialog":
            main = self._require_main_window()
            dlg = self.backend.get_active_dialog(main.handle, main.pid)
            handle = dlg.handle if dlg else main.handle
        elif t_low == "main":
            main = self._require_main_window()
            handle = main.handle
        elif t_low == "screen":
            handle = None
        else:
            main = self._require_main_window()
            handle = main.handle
        return self.backend.capture_screenshot(handle=handle, output_path=output_path)
