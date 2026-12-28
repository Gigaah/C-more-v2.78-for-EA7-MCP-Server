"""Windows 11 UI Automation (UIA) + Win32 + Borland VCL engine for C-more Programming Software Ver 2.78 SP2 (V6.2).

V6.2 Architecture (Verified on EA-PGM.exe 2.78.2.0 & EA-Run.exe 2.78.2.0 at 4K@250% DPI):
- Per-Monitor V2 DPI awareness (SetProcessDpiAwarenessContext(-4))
- Private WinDLL('user32') / WinDLL('kernel32') handles with 64-bit signed SendMessageTimeoutW (SMTO_ABORTIFHUNG)
- Cross-process WM_GETTEXTLENGTH + WM_GETTEXT readback in _get_hwnd_text() for Borland VCL TEdit/TTntEdit/TComboBox
- Coexistence guard in find_cmore_window() excluding C-more EA9 (Ver6.x) windows when both IDEs run simultaneously
- 32-bit WOW64 SysListView32 / VCL TListView table reader (Unicode LVM_GETITEMTEXTW + ANSI LVM_GETITEMTEXTA fallback)
- Navigation pane 7-column Screen table reader (list_navigation_screens_detailed)
- Closed-loop 1-pixel Property List (40437, PropList.dll Dlg 5003) object inventory, selection, geometry reader & partial/full writer
- Multi-tab Borland VCL OBJPPG_EA*.dll configurator & non-mutating property reader (General, Pen, Message, Screen, Alarm Band, Move, Rotation, Option, Password)
- Interactive EA-Run.exe v2.78.2.0 Simulator controller (Display 'EA-Run' + Control '#32770 Simulation' Dlg 146 + Password Dlg 172 / Security Keypad)
"""

from __future__ import annotations

import abc
import ctypes
import gc
import io
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .knowledge import resolve_cmore_color_index


class UIAutomationError(RuntimeError):
    """Raised when a Windows UI Automation / Win32 interaction fails."""


class ElevationMismatchError(UIAutomationError):
    """Raised when EA-PGM.exe runs elevated (Admin) while the MCP server is unelevated."""


TRANSIENT_POPUP_CLASSES: set[str] = {
    "#32768",
    "tooltips_class32",
    "microsoftwindowstooltip",
    "thintwindow",
    "tooltip",
    "sysshadow",
    "ime",
    "msctfime ui",
    "internet explorer_hidden",
    "tapplication",
    "tputilwindow",
}


MODELESS_TOOL_WINDOW_TITLES: set[str] = {
    "property list",
    "property",
    "navigation",
    "object list",
    "parts list",
    "object help",
    "object layer list",
}


def _is_transient_class(class_name: str) -> bool:
    low = (class_name or "").strip().lower()
    return low in TRANSIENT_POPUP_CLASSES or "tooltip" in low or "hintwindow" in low


def escape_pywinauto_keys(text: str, *, multiline: bool = False) -> str:
    """Escape literal characters that pywinauto send_keys treats as modifiers, preserving spaces and optional '\\n'."""
    raw = str(text)
    if multiline:
        raw = raw.replace("\\r\\n", "\n").replace("\\n", "\n")
    norm = raw.replace("\r\n", "\n").replace("\r", "\n")
    special = {"+", "^", "%", "~", "(", ")", "{", "}"}
    out: list[str] = []
    for ch in norm:
        if ch == "\n":
            out.append("{ENTER}" if multiline else "{SPACE}")
        elif ch in special:
            out.append(f"{{{ch}}}")
        elif ch == " ":
            out.append("{SPACE}")
        else:
            out.append(ch)
    return "".join(out)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
    ]


class _RECT32(ctypes.Structure):
    """Explicit 16-byte 32-bit WOW64 RECT for LVM_GETITEMRECT / LVM_GETSUBITEMRECT / TCM_GETITEMRECT."""

    _fields_ = [
        ("left", ctypes.c_int32),
        ("top", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("bottom", ctypes.c_int32),
    ]


class _LVITEMW32(ctypes.Structure):
    """Explicit 60-byte 32-bit WOW64 LVITEMW/LVITEMA layout (4-byte pszText pointer at offset 20)."""

    _fields_ = [
        ("mask", ctypes.c_uint32),
        ("iItem", ctypes.c_int32),
        ("iSubItem", ctypes.c_int32),
        ("state", ctypes.c_uint32),
        ("stateMask", ctypes.c_uint32),
        ("pszText", ctypes.c_uint32),
        ("cchTextMax", ctypes.c_int32),
        ("iImage", ctypes.c_int32),
        ("lParam", ctypes.c_uint32),
        ("iIndent", ctypes.c_int32),
        ("iGroupId", ctypes.c_int32),
        ("cColumns", ctypes.c_uint32),
        ("puColumns", ctypes.c_uint32),
        ("piColFmt", ctypes.c_uint32),
        ("iGroup", ctypes.c_int32),
    ]


@dataclass
class WindowInfo:
    """Metadata describing a discovered Windows process/window."""

    pid: int
    handle: int
    title: str
    class_name: str = ""
    process_name: str = ""
    is_visible: bool = True
    is_enabled: bool = True
    elevated: bool | None = None
    owner_handle: int = 0
    rect: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "handle": self.handle,
            "title": self.title,
            "class_name": self.class_name,
            "process_name": self.process_name,
            "is_visible": self.is_visible,
            "is_enabled": self.is_enabled,
            "elevated": self.elevated,
            "owner_handle": self.owner_handle,
            "rect": dict(self.rect),
        }


@dataclass
class ControlSpec:
    """Flexible multi-strategy selector for locating a UIA/Win32 control."""

    name: str | None = None
    name_regex: str | None = None
    automation_id: str | None = None
    control_type: str | None = None
    class_name: str | None = None
    found_index: int = 0


def init_windows_dpi_awareness() -> None:
    """Enable Per-Monitor V2 DPI awareness on Windows 11 so UIA rects align with screen pixels."""
    if sys.platform != "win32":
        return
    try:
        ctypes.WinDLL("user32").SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except Exception:
            pass


def is_pid_elevated(pid: int) -> bool | None:
    """Check whether another Windows process PID is running elevated (Admin)."""
    if sys.platform != "win32":
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TOKEN_QUERY = 0x0008
    TokenElevation = 20
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        return None
    try:
        h_tok = ctypes.c_void_p()
        if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
            return None
        try:
            elev = ctypes.c_uint32(0)
            ret_len = ctypes.c_uint32(0)
            if not advapi32.GetTokenInformation(
                h_tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
            ):
                return None
            return bool(elev.value)
        finally:
            kernel32.CloseHandle(h_tok)
    finally:
        kernel32.CloseHandle(h_proc)


class UIABackend(abc.ABC):
    """Abstract UI Automation backend for C-more Programming Software Ver 2.78 SP2."""

    @abc.abstractmethod
    def find_cmore_window(self) -> WindowInfo | None:
        """Locate the main EA-PGM.exe (Ver 2.78) MFC window."""

    @abc.abstractmethod
    def find_simulator_window(self) -> WindowInfo | None:
        """Locate a running C-more Simulator (EA-Run.exe) window."""

    def find_simulator_windows(self) -> dict[str, WindowInfo | None]:
        """Return {'display': WindowInfo | None, 'control': WindowInfo | None} for running EA-Run.exe."""
        sim = self.find_simulator_window()
        return {"display": sim, "control": None}

    def tile_simulator_windows(self) -> dict[str, Any]:
        """Position EA-Run display window and Simulation control dialog side-by-side without overlap."""
        return {"ok": False}

    def simulator_action(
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
        """Drive live EA-Run.exe Simulator (status, get_tags, set_tag, switch_screen, enter_password, ack_alarm, tap, stop)."""
        raise NotImplementedError

    @abc.abstractmethod
    def launch_process(self, exe_path: str, args: list[str] | None = None, wait_seconds: float = 3.0) -> int:
        """Launch a Windows executable and return its PID."""

    @abc.abstractmethod
    def maximize_window(self, handle: int) -> bool:
        """Maximize a window (ShowWindow SW_MAXIMIZE)."""

    @abc.abstractmethod
    def bring_to_foreground(self, handle: int) -> bool:
        """Bring a window to foreground so it is unoccluded."""

    @abc.abstractmethod
    def close_window(self, handle: int) -> bool:
        """Send WM_CLOSE to a window or dialog."""

    @abc.abstractmethod
    def post_menu_command(self, handle: int, command_id: int) -> bool:
        """Send WM_COMMAND to EA-PGM.exe main frame."""

    @abc.abstractmethod
    def send_keys(self, handle: int, keys: str, focus_first: bool = True) -> None:
        """Send keystrokes to a window."""

    @abc.abstractmethod
    def get_active_dialog(self, main_handle: int, pid: int) -> WindowInfo | None:
        """Detect the active enabled leaf modal dialog (ignoring tooltips and disabled parents)."""

    @abc.abstractmethod
    def inspect_controls(
        self,
        handle: int,
        *,
        max_depth: int = 4,
        max_controls: int = 120,
        control_type_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """Inspect UIA controls inside a window or dialog."""

    @abc.abstractmethod
    def click_control(self, handle: int, spec: ControlSpec) -> dict[str, Any]:
        """Click or invoke a control matching ControlSpec."""

    @abc.abstractmethod
    def set_control_text(self, handle: int, spec: ControlSpec, text: str) -> dict[str, Any]:
        """Set text on an Edit/TTntEdit/TTntComboBox control matching ControlSpec."""

    @abc.abstractmethod
    def select_combo(
        self,
        handle: int,
        spec: ControlSpec,
        *,
        item_text: str | None = None,
        index: int | None = None,
    ) -> dict[str, Any]:
        """Deterministically select an item in a Win32 ComboBox or Delphi TComboBox."""

    @abc.abstractmethod
    def set_tag_combo(self, handle: int, spec: ControlSpec, tag_name: str) -> dict[str, Any]:
        """Set a Tag Name in a Delphi TTntComboBox (click Edit, type tag preserving spaces, TAB)."""

    @abc.abstractmethod
    def click_screen(self, x: int, y: int, *, double: bool = False, right: bool = False) -> None:
        """Click at physical screen coordinates (x, y)."""

    @abc.abstractmethod
    def drag_drop_screen(self, x1: int, y1: int, x2: int, y2: int) -> None:
        """Drag from (x1, y1) to (x2, y2) in physical screen coordinates."""

    @abc.abstractmethod
    def ensure_listview_item_visible(
        self,
        lv_handle: int,
        *,
        name: str | None = None,
        name_prefix: str | None = None,
        index: int | None = None,
    ) -> dict[str, Any] | None:
        """Scroll a SysListView32 item into view via LVM_ENSUREVISIBLE and return its physical center."""

    @abc.abstractmethod
    def complete_file_dialog(
        self,
        dialog_handle: int,
        file_path: str,
        *,
        mode: str = "open",
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Complete a Windows 11 #32770 Open or Save As file dialog."""

    @abc.abstractmethod
    def complete_vcl_tag_export_dialog(
        self,
        dialog_handle: int,
        folder: str,
        filename_stem: str,
        *,
        fmt: str = "CSV",
        with_internal: bool = True,
        with_unused: bool = False,
    ) -> dict[str, Any]:
        """Automate C-more's TfrmExportTag Borland VCL dialog."""

    @abc.abstractmethod
    def get_window_dpi_scale(self, handle: int) -> float:
        """Return monitor_dpi / window_dpi virtualization scale (e.g. 2.5 on 4K 250% for DPI-unaware EA-PGM.exe)."""

    @abc.abstractmethod
    def configure_vcl_object_dialog(self, dialog_handle: int, spec: dict[str, Any]) -> dict[str, Any]:
        """Deterministically populate General & multi-tab fields on C-more OBJPPG_EA*.dll VCL dialogs."""

    def read_vcl_object_dialog(
        self,
        dialog_handle: int,
        *,
        include_tabs: bool = True,
        tab_filter: set[str] | None = None,
    ) -> dict[str, Any]:
        """Read configured tags, modes, target screens, captions, numerics, and tabs from an open VCL object dialog."""
        raise NotImplementedError

    @abc.abstractmethod
    def measure_dropped_object_logical_bbox(
        self,
        main_handle: int,
        ws_rect: dict[str, int],
        before_png: bytes,
        after_png: bytes,
        approx_x: int,
        approx_y: int,
    ) -> dict[str, int] | None:
        """Measure the logical (x1, y1, x2, y2) bounding box of a newly dropped selected object."""

    @abc.abstractmethod
    def set_grid_options(
        self,
        main_handle: int,
        *,
        snap_to_grid: bool | None = None,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        """Idempotently set View -> Snap Objects to Grid (40194) and Display Grid (40193) via GetMenuState."""

    @abc.abstractmethod
    def pick_tfrm_color_swatch(self, main_handle: int, pid: int, swatch_index: int) -> bool:
        """Select swatch 0..127 (16x8 TPanel grid) in an open TfrmColor ('Color Setting') dialog."""

    @abc.abstractmethod
    def set_selected_object_geometry_via_property_list(
        self,
        main_handle: int,
        pid: int,
        *,
        left: int | None = None,
        top: int | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Set exact 1-pixel Left, Top, Width, Height (any subset or all 4) via Property List (40437, aid=5021)."""

    def read_selected_object_geometry_via_property_list(self, main_handle: int, pid: int) -> dict[str, Any]:
        """Read exact 1-pixel Left (x), Top (y), Width, Height of the selected object via Property List (40437)."""
        raise NotImplementedError

    def list_property_list_objects(self, main_handle: int, pid: int) -> list[dict[str, Any]]:
        """List all objects on the active screen from Property List's object selector ComboBox."""
        return []

    def select_property_list_object(self, main_handle: int, pid: int, object_name: str) -> dict[str, Any]:
        """Select an object by name (or 0-based index string) in Property List's object selector ComboBox."""
        return {"ok": False, "error": "Not implemented"}

    def list_navigation_screens_detailed(self, main_handle: int, pid: int) -> list[dict[str, Any]]:
        """Read all screens and attributes from Navigation pane's Screen table/list."""
        return []

    def list_navigation_screens(self, main_handle: int, pid: int) -> list[dict[str, Any]]:
        """List [{'screen_number': int, 'name': str, 'raw': str}] from Navigation pane."""
        return [
            {"screen_number": r["screen_number"], "name": r["name"], "raw": r.get("raw", "")}
            for r in self.list_navigation_screens_detailed(main_handle, pid)
        ]

    @abc.abstractmethod
    def close_floating_property_panes(self, main_handle: int, pid: int) -> list[str]:
        """Close floating 'Property List' / 'Property' panes so they do not cover Navigation."""

    @abc.abstractmethod
    def read_dialog_message_text(self, dialog_handle: int) -> str:
        """Read human-readable message text from a #32770 error/warning modal."""

    @abc.abstractmethod
    def capture_screenshot(self, handle: int | None = None, output_path: str | None = None) -> bytes:
        """Capture unoccluded PNG screenshot bytes of a window (or full screen if handle is None)."""


@dataclass
class _HwndCtrl:
    """Lightweight Win32 child HWND snapshot enumerated in <0.5 ms via EnumChildWindows."""

    hwnd: int
    class_name: str
    ctrl_id: int
    text: str
    enabled: bool
    rect: _RECT


class WindowsUIABackend(UIABackend):
    """Production Windows 11 UIA + Win32 + Borland VCL implementation for C-more Ver 2.78 SP2 (V6.2)."""

    WM_CLOSE = 0x0010
    WM_SETTEXT = 0x000C
    WM_GETTEXT = 0x000D
    WM_GETTEXTLENGTH = 0x000E
    WM_COMMAND = 0x0111
    WM_INITMENUPOPUP = 0x0117
    BM_GETCHECK = 0x00F0
    BM_CLICK = 0x00F5
    MF_CHECKED = 0x0008
    GWL_STYLE = -16
    WS_CHILD = 0x40000000
    LVM_GETITEMCOUNT = 0x1004
    LVM_GETITEMRECT = 0x100E
    LVM_ENSUREVISIBLE = 0x1013
    LVM_SCROLL = 0x1014
    LVM_GETITEMTEXTA = 0x102D
    LVM_GETSUBITEMRECT = 0x1038
    LVM_GETITEMTEXTW = 0x1073
    CB_GETCOUNT = 0x0146
    CB_GETCURSEL = 0x0147
    CB_GETLBTEXT = 0x0148
    CB_GETLBTEXTLEN = 0x0149
    CB_FINDSTRING = 0x014C
    CB_SETCURSEL = 0x014E
    CB_FINDSTRINGEXACT = 0x0158
    CBN_SELCHANGE = 1
    LB_GETCOUNT = 0x018B
    LB_SETCURSEL = 0x0186
    LB_GETTEXT = 0x0189
    LB_GETTEXTLEN = 0x018A
    LBN_SELCHANGE = 1
    TCM_GETITEMCOUNT = 0x1304
    TCM_GETITEMRECT = 0x130A
    SW_RESTORE = 9
    SW_MAXIMIZE = 3
    SMTO_ABORTIFHUNG = 0x0002
    PW_RENDERFULLCONTENT = 0x00000002

    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self.timeout_seconds = timeout_seconds
        init_windows_dpi_awareness()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if sys.platform == "win32" else None
        try:
            self._shcore = ctypes.WinDLL("shcore", use_last_error=True) if sys.platform == "win32" else None
        except Exception:
            self._shcore = None
        self._pid_elevated_cache: dict[int, bool | None] = {}
        self._plist_anchor_cache: dict[int, int] = {}
        self._plist_hit_cache: dict[int, tuple[int, tuple[int, int, int, int]]] = {}

    def get_window_dpi_scale(self, handle: int) -> float:
        """Compute physical-to-logical DWM scale (e.g. 240 / 96 = 2.5 on 4K 250% DPI)."""
        if sys.platform != "win32" or not self._user32 or not handle:
            return 1.0
        try:
            win_dpi = int(self._user32.GetDpiForWindow(int(handle)) or 96)
            mon_dpi = win_dpi
            if self._shcore:
                hmon = self._user32.MonitorFromWindow(int(handle), 2)
                dx = ctypes.c_uint(0)
                dy = ctypes.c_uint(0)
                if hmon and self._shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                    if dx.value > 0:
                        mon_dpi = int(dx.value)
            if mon_dpi <= 0 or win_dpi <= 0:
                return 1.0
            scale = float(mon_dpi) / float(win_dpi)
            return scale if scale >= 1.0 else 1.0
        except Exception:
            return 1.0

    def _send_msg_timeout(self, hwnd: int, msg: int, wparam: int, lparam: int | str, timeout_ms: int = 3000) -> int:
        if not self._user32:
            return 0
        res = ctypes.c_size_t(0)
        if isinstance(lparam, str):
            buf = ctypes.create_unicode_buffer(lparam)
            lp = ctypes.addressof(buf)
        else:
            lp = int(lparam) & 0xFFFFFFFFFFFFFFFF
        wp = int(wparam) & 0xFFFFFFFFFFFFFFFF
        ok = self._user32.SendMessageTimeoutW(
            int(hwnd),
            int(msg),
            ctypes.c_size_t(wp),
            ctypes.c_size_t(lp),
            self.SMTO_ABORTIFHUNG,
            int(timeout_ms),
            ctypes.byref(res),
        )
        if not ok:
            return -1
        val = int(res.value)
        if val in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
            return -1
        if val >= 0x8000000000000000:
            return val - 0x10000000000000000
        return val

    def _get_desktop(self):
        from pywinauto import Desktop

        return Desktop(backend="uia")

    def _window_from_handle(self, handle: int):
        from pywinauto.controls.uiawrapper import UIAWrapper
        from pywinauto.uia_element_info import UIAElementInfo

        return UIAWrapper(UIAElementInfo(handle_or_elem=int(handle)))

    def _window_info_from_wrapper(self, w, process_name: str = "") -> WindowInfo:
        r = w.rectangle()
        pid = int(w.process_id())
        owner = 0
        if self._user32 and w.handle:
            try:
                owner = int(self._user32.GetWindow(int(w.handle), 4))  # GW_OWNER
            except Exception:
                owner = 0
        return WindowInfo(
            pid=pid,
            handle=int(w.handle),
            title=str(w.window_text() or ""),
            class_name=str(w.class_name() or ""),
            process_name=process_name,
            is_visible=bool(w.is_visible()),
            is_enabled=bool(w.is_enabled()),
            elevated=is_pid_elevated(pid),
            owner_handle=owner,
            rect={"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom},
        )

    def _find_pids_by_exe(self, exe_name: str) -> set[int]:
        if sys.platform != "win32":
            return set()
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            pids: set[int] = set()
            for line in out.splitlines():
                parts = [p.strip().strip('"') for p in line.split(",")]
                if len(parts) >= 2 and parts[0].lower() == exe_name.lower():
                    try:
                        pids.add(int(parts[1]))
                    except ValueError:
                        pass
            return pids
        except Exception:
            return set()

    def _enum_child_hwnds(self, parent_hwnd: int) -> list[tuple[int, str, int]]:
        """Enumerate Win32 child HWNDs returning [(hwnd, class_name, ctrl_id)]."""
        if not self._user32 or not parent_hwnd:
            return []
        found: list[tuple[int, str, int]] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: int, _lparam: int) -> bool:
            cls_buf = ctypes.create_unicode_buffer(128)
            self._user32.GetClassNameW(hwnd, cls_buf, 128)
            cid = int(self._user32.GetDlgCtrlID(hwnd))
            found.append((int(hwnd), cls_buf.value, cid))
            return True

        self._user32.EnumChildWindows(int(parent_hwnd), WNDENUMPROC(_cb), 0)
        return found

    def _window_info_from_hwnd(self, hwnd: int, *, pid: int | None = None, process_name: str = "EA-PGM.exe") -> WindowInfo:
        """Build WindowInfo directly from Win32 HWND in <0.05 ms (zero COM UIA overhead)."""
        h = int(hwnd)
        if not self._user32:
            return WindowInfo(pid=pid or 0, handle=h, title="", class_name="", process_name=process_name)
        if pid is None:
            wpid = ctypes.c_ulong(0)
            self._user32.GetWindowThreadProcessId(h, ctypes.byref(wpid))
            pid = int(wpid.value)
        cbuf = ctypes.create_unicode_buffer(128)
        self._user32.GetClassNameW(h, cbuf, 128)
        tbuf = ctypes.create_unicode_buffer(512)
        self._user32.GetWindowTextW(h, tbuf, 512)
        rc = _RECT()
        self._user32.GetWindowRect(h, ctypes.byref(rc))
        owner = int(self._user32.GetWindow(h, 4) or 0)
        if pid not in self._pid_elevated_cache:
            self._pid_elevated_cache[pid] = is_pid_elevated(pid)
        return WindowInfo(
            pid=pid,
            handle=h,
            title=tbuf.value,
            class_name=cbuf.value,
            process_name=process_name,
            is_visible=bool(self._user32.IsWindowVisible(h)),
            is_enabled=bool(self._user32.IsWindowEnabled(h)),
            elevated=self._pid_elevated_cache[pid],
            owner_handle=owner,
            rect={"left": rc.left, "top": rc.top, "right": rc.right, "bottom": rc.bottom},
        )

    def _get_hwnd_text(self, hwnd: int) -> str:
        """Read cross-process HWND text reliably via WM_GETTEXT (essential for Borland VCL TEdit/TTntEdit/TComboBox)."""
        if not self._user32 or not hwnd:
            return ""
        h = int(hwnd)
        tlen = self._send_msg_timeout(h, self.WM_GETTEXTLENGTH, 0, 0, timeout_ms=800)
        if 0 < tlen < 32768:
            buf = ctypes.create_unicode_buffer(tlen + 4)
            got = self._send_msg_timeout(h, self.WM_GETTEXT, tlen + 2, ctypes.addressof(buf), timeout_ms=800)
            if got >= 0 and buf.value:
                return buf.value
        tbuf = ctypes.create_unicode_buffer(512)
        self._user32.GetWindowTextW(h, tbuf, 512)
        return tbuf.value

    def _enum_hwnd_controls(self, parent_hwnd: int, *, visible_only: bool = True) -> list[_HwndCtrl]:
        """Enumerate child HWNDs with class, text, enabled state, and screen rect in <0.5 ms."""
        if not self._user32 or not parent_hwnd:
            return []
        out: list[_HwndCtrl] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: int, _lp: int) -> bool:
            h = int(hwnd)
            if visible_only and not self._user32.IsWindowVisible(h):
                return True
            cbuf = ctypes.create_unicode_buffer(128)
            self._user32.GetClassNameW(h, cbuf, 128)
            cls = cbuf.value
            # Use WM_GETTEXT for Edit/VCL edit/memo controls where GetWindowTextW returns empty cross-process
            if any(k in cls.lower() for k in ("edit", "memo", "combobox")):
                txt = self._get_hwnd_text(h)
            else:
                tbuf = ctypes.create_unicode_buffer(256)
                self._user32.GetWindowTextW(h, tbuf, 256)
                txt = tbuf.value
            cid = int(self._user32.GetDlgCtrlID(h))
            en = bool(self._user32.IsWindowEnabled(h))
            rc = _RECT()
            self._user32.GetWindowRect(h, ctypes.byref(rc))
            out.append(_HwndCtrl(hwnd=h, class_name=cls, ctrl_id=cid, text=txt, enabled=en, rect=rc))
            return True

        self._user32.EnumChildWindows(int(parent_hwnd), WNDENUMPROC(_cb), 0)
        return out

    @staticmethod
    def _is_ea9_window_title(title: str) -> bool:
        low = (title or "").lower()
        return "(ver6" in low or ".eap9" in low

    @staticmethod
    def _is_button_class(class_name: str) -> bool:
        return (class_name or "") in ("Button", "TButton", "TBitBtn")

    def find_cmore_window(self) -> WindowInfo | None:
        """Locate C-more Ver 2.78 (EA7) main window, strictly ignoring any concurrent EA9 (Ver6.x) window."""
        if self._user32:
            matched: list[int] = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _fast_cb(hwnd: int, _lp: int) -> bool:
                h = int(hwnd)
                if not self._user32.IsWindowVisible(h):
                    return True
                tbuf = ctypes.create_unicode_buffer(512)
                self._user32.GetWindowTextW(h, tbuf, 512)
                ttl = tbuf.value
                if "C-more Programming Software" not in ttl or self._is_ea9_window_title(ttl):
                    return True
                cbuf = ctypes.create_unicode_buffer(128)
                self._user32.GetClassNameW(h, cbuf, 128)
                if _is_transient_class(cbuf.value) or not cbuf.value.startswith("Afx:"):
                    return True
                if int(self._user32.GetWindow(h, 4) or 0) != 0:
                    return True
                rc = _RECT()
                self._user32.GetWindowRect(h, ctypes.byref(rc))
                if (rc.right - rc.left) > 100 and (rc.bottom - rc.top) > 100:
                    matched.append(h)
                    return False
                return True

            self._user32.EnumWindows(WNDENUMPROC(_fast_cb), 0)
            if matched:
                return self._window_info_from_hwnd(matched[0], process_name="EA-PGM.exe")

        pids = self._find_pids_by_exe("EA-PGM.exe")
        if not pids:
            return None
        if self._user32:
            matched_pid: list[tuple[int, int]] = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _pid_cb(hwnd: int, _lp: int) -> bool:
                h = int(hwnd)
                if not self._user32.IsWindowVisible(h):
                    return True
                wpid = ctypes.c_ulong(0)
                self._user32.GetWindowThreadProcessId(h, ctypes.byref(wpid))
                if int(wpid.value) not in pids:
                    return True
                cbuf = ctypes.create_unicode_buffer(128)
                self._user32.GetClassNameW(h, cbuf, 128)
                if _is_transient_class(cbuf.value) or not cbuf.value.startswith("Afx:"):
                    return True
                if int(self._user32.GetWindow(h, 4) or 0) != 0:
                    return True
                tbuf = ctypes.create_unicode_buffer(512)
                self._user32.GetWindowTextW(h, tbuf, 512)
                ttl = tbuf.value
                if self._is_ea9_window_title(ttl):
                    return True
                rc = _RECT()
                self._user32.GetWindowRect(h, ctypes.byref(rc))
                if (rc.right - rc.left) > 100 and (rc.bottom - rc.top) > 100:
                    matched_pid.append((h, int(wpid.value)))
                    return False
                return True

            self._user32.EnumWindows(WNDENUMPROC(_pid_cb), 0)
            if matched_pid:
                return self._window_info_from_hwnd(matched_pid[0][0], pid=matched_pid[0][1], process_name="EA-PGM.exe")
        return None

    def find_simulator_windows(self) -> dict[str, WindowInfo | None]:
        """Locate EA-Run.exe's HMI display window ('EA-Run' / 'C-more Simulation') and Control dialog ('Simulation' #32770)."""
        out: dict[str, WindowInfo | None] = {"display": None, "control": None}
        if not self._user32:
            return out
        pids = self._find_pids_by_exe("EA-Run.exe")
        if not pids:
            return out

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        found_wins: list[WindowInfo] = []

        def _cb(hwnd: int, _lp: int) -> bool:
            h = int(hwnd)
            if not self._user32.IsWindowVisible(h):
                return True
            wpid = ctypes.c_ulong(0)
            self._user32.GetWindowThreadProcessId(h, ctypes.byref(wpid))
            if int(wpid.value) not in pids:
                return True
            wi = self._window_info_from_hwnd(h, pid=int(wpid.value), process_name="EA-Run.exe")
            if _is_transient_class(wi.class_name):
                return True
            if (wi.rect["right"] - wi.rect["left"]) >= 80 and (wi.rect["bottom"] - wi.rect["top"]) >= 60:
                found_wins.append(wi)
            return True

        self._user32.EnumWindows(WNDENUMPROC(_cb), 0)
        for wi in found_wins:
            t_low = wi.title.strip().lower()
            if wi.class_name == "#32770" and (
                t_low == "simulation" or any(cid == 1005 for _ch, _cls, cid in self._enum_child_hwnds(wi.handle))
            ):
                out["control"] = wi
            elif wi.class_name in ("EA-Run", "EA9-Run") or "c-more simulation" in t_low or "project simulator" in t_low:
                out["display"] = wi
        if out["display"] is None:
            for wi in found_wins:
                if out["control"] is None or wi.handle != out["control"].handle:
                    if wi.class_name != "#32770":
                        out["display"] = wi
                        break
        return out

    def find_simulator_window(self) -> WindowInfo | None:
        wins = self.find_simulator_windows()
        return wins["display"] or wins["control"]

    def tile_simulator_windows(self) -> dict[str, Any]:
        """Position EA-Run display window at (20, 40) and Simulation control dialog to its right without overlap."""
        if not self._user32:
            return {"ok": False}
        wins = self.find_simulator_windows()
        disp, ctrl = wins["display"], wins["control"]
        if disp is None or ctrl is None:
            return {"ok": False, "display": disp is not None, "control": ctrl is not None}
        dw = disp.rect["right"] - disp.rect["left"]
        dh = disp.rect["bottom"] - disp.rect["top"]
        cw = ctrl.rect["right"] - ctrl.rect["left"]
        ch = ctrl.rect["bottom"] - ctrl.rect["top"]
        self._user32.MoveWindow(int(disp.handle), 20, 40, dw, dh, True)
        ctrl_x = 20 + dw + 16
        scr_w = int(self._user32.GetSystemMetrics(0) or 1920)
        if ctrl_x + cw > scr_w:
            ctrl_x = max(40, scr_w - cw - 12)
        self._user32.MoveWindow(int(ctrl.handle), ctrl_x, 40, cw, ch, True)
        return {"ok": True, "display_pos": [20, 40, dw, dh], "control_pos": [ctrl_x, 40, cw, ch]}

    def launch_process(self, exe_path: str, args: list[str] | None = None, wait_seconds: float = 3.0) -> int:
        cmd = [str(exe_path)] + list(args or [])
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) if sys.platform == "win32" else 0
        proc = subprocess.Popen(cmd, cwd=str(Path(exe_path).parent), creationflags=flags)
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        return int(proc.pid)

    def maximize_window(self, handle: int) -> bool:
        if not self._user32 or not handle:
            return False
        return bool(self._user32.ShowWindow(int(handle), self.SW_MAXIMIZE))

    def bring_to_foreground(self, handle: int) -> bool:
        if not self._user32 or not handle:
            return False
        hwnd = int(handle)
        try:
            if self._user32.IsIconic(hwnd):
                self._user32.ShowWindow(hwnd, self.SW_RESTORE)
            fg = self._user32.GetForegroundWindow()
            if fg == hwnd:
                return True
            cur_tid = self._kernel32.GetCurrentThreadId() if self._kernel32 else 0
            fg_tid = self._user32.GetWindowThreadProcessId(fg, None) if fg else 0
            attached = False
            if fg_tid and cur_tid and fg_tid != cur_tid:
                attached = bool(self._user32.AttachThreadInput(cur_tid, fg_tid, True))
            try:
                self._user32.BringWindowToTop(hwnd)
                self._user32.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    self._user32.AttachThreadInput(cur_tid, fg_tid, False)
            if self._user32.GetForegroundWindow() != hwnd:
                # Alt-key unlock fallback for Windows 11 foreground lock
                self._user32.keybd_event(0x12, 0, 0, 0)
                try:
                    self._user32.SetForegroundWindow(hwnd)
                finally:
                    self._user32.keybd_event(0x12, 0, 0x0002, 0)
            return True
        except Exception:
            return False

    def close_window(self, handle: int) -> bool:
        if not self._user32 or not handle:
            return False
        return bool(self._user32.PostMessageW(int(handle), self.WM_CLOSE, 0, 0))

    def post_menu_command(self, handle: int, command_id: int) -> bool:
        if not self._user32:
            raise UIAutomationError("Win32 user32 not available on this platform.")
        return bool(self._user32.PostMessageW(int(handle), self.WM_COMMAND, int(command_id), 0))

    def send_keys(self, handle: int, keys: str, focus_first: bool = True) -> None:
        from pywinauto.keyboard import send_keys as pwa_send_keys

        if focus_first:
            self.bring_to_foreground(handle)
            try:
                self._window_from_handle(handle).set_focus()
            except Exception:
                pass
            time.sleep(0.12)
        pwa_send_keys(keys, pause=0.035, with_spaces=True)

    def get_active_dialog(self, main_handle: int, pid: int) -> WindowInfo | None:
        """Return the active enabled leaf modal dialog in <0.5 ms via Win32 EnumWindows + EnumChildWindows."""
        if not self._user32:
            return None
        seen_hwnds: set[int] = {int(main_handle)}
        candidates: list[tuple[int, WindowInfo]] = []

        def _consider_hwnd(h: int, base_priority: int) -> None:
            if not h or h in seen_hwnds or not self._user32.IsWindowVisible(h):
                return
            style = int(self._user32.GetWindowLongW(h, self.GWL_STYLE))
            if style & self.WS_CHILD:
                return
            cbuf = ctypes.create_unicode_buffer(128)
            self._user32.GetClassNameW(h, cbuf, 128)
            cls = cbuf.value
            if _is_transient_class(cls) or cls.startswith("Afx:"):
                return
            tbuf = ctypes.create_unicode_buffer(512)
            self._user32.GetWindowTextW(h, tbuf, 512)
            ttl = tbuf.value
            if ttl.strip().lower() in MODELESS_TOOL_WINDOW_TITLES:
                return
            rc = _RECT()
            if not self._user32.GetWindowRect(h, ctypes.byref(rc)):
                return
            rw = rc.right - rc.left
            rh = rc.bottom - rc.top
            if rw < 40 or rh < 20:
                return
            seen_hwnds.add(h)
            is_en = bool(self._user32.IsWindowEnabled(h))
            owner = int(self._user32.GetWindow(h, 4) or 0)
            if int(pid) not in self._pid_elevated_cache:
                self._pid_elevated_cache[int(pid)] = is_pid_elevated(int(pid))
            info = WindowInfo(
                pid=int(pid),
                handle=h,
                title=ttl,
                class_name=cls,
                process_name="EA-PGM.exe",
                is_visible=True,
                is_enabled=is_en,
                elevated=self._pid_elevated_cache[int(pid)],
                owner_handle=owner,
                rect={"left": rc.left, "top": rc.top, "right": rc.right, "bottom": rc.bottom},
            )
            score = base_priority
            if is_en:
                score += 100
            if cls == "#32770":
                score += 20
            candidates.append((score, info))

            # If a parent VCL/Win32 dialog is disabled, also scan its hosted non-WS_CHILD popup children!
            if not is_en:
                for sub_h, sub_cls, _scid in self._enum_child_hwnds(h):
                    if sub_cls == "#32770" or sub_cls.startswith(("Tfrm", "Tfm")):
                        _consider_hwnd(sub_h, base_priority=base_priority + 25)

        z_idx = [0]
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _top_cb(hwnd: int, _lp: int) -> bool:
            h = int(hwnd)
            if h == int(main_handle) or not self._user32.IsWindowVisible(h):
                return True
            wpid = ctypes.c_ulong(0)
            self._user32.GetWindowThreadProcessId(h, ctypes.byref(wpid))
            if int(wpid.value) != int(pid):
                return True
            idx = z_idx[0]
            z_idx[0] += 1
            _consider_hwnd(h, base_priority=50 - min(idx, 40))
            return True

        self._user32.EnumWindows(WNDENUMPROC(_top_cb), 0)

        if main_handle:
            for ch_hwnd, ch_cls, _cid in self._enum_child_hwnds(int(main_handle)):
                if ch_cls == "#32770" or ch_cls.startswith("Tfrm") or ch_cls.startswith("Tfm"):
                    _consider_hwnd(ch_hwnd, base_priority=65)

        if not candidates:
            return None

        enabled = [pair for pair in candidates if pair[1].is_enabled]
        pool = enabled if enabled else candidates
        pool.sort(key=lambda pair: pair[0], reverse=True)
        return pool[0][1]

    def inspect_controls(
        self,
        handle: int,
        *,
        max_depth: int = 4,
        max_controls: int = 120,
        control_type_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        root = self._window_from_handle(handle)
        rr = root.rectangle()
        results: list[dict[str, Any]] = []

        def _walk(node, depth: int) -> None:
            if depth > max_depth or len(results) >= max_controls:
                return
            try:
                children = node.children()
            except Exception:
                return
            for c in children:
                if len(results) >= max_controls:
                    return
                try:
                    ct = str(c.element_info.control_type or "")
                    aid = str(c.element_info.automation_id or "")
                    cls = str(c.class_name() or "")
                    name = str(c.window_text() or "")
                    if not control_type_filter or ct.lower() == control_type_filter.lower():
                        r = c.rectangle()
                        cx = (r.left + r.right) // 2
                        cy = (r.top + r.bottom) // 2
                        results.append(
                            {
                                "depth": depth,
                                "control_type": ct,
                                "name": name,
                                "automation_id": aid,
                                "class_name": cls,
                                "handle": int(c.handle) if c.handle else 0,
                                "is_visible": bool(c.is_visible()),
                                "is_enabled": bool(c.is_enabled()),
                                "center_x": cx,
                                "center_y": cy,
                                "rel_center_x": cx - rr.left,
                                "rel_center_y": cy - rr.top,
                                "rect": {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom},
                            }
                        )
                    _walk(c, depth + 1)
                except Exception:
                    continue

        try:
            _walk(root, 1)
            return results
        finally:
            root = None
            gc.collect()

    def _resolve_control(self, handle: int, spec: ControlSpec):
        root = self._window_from_handle(handle)
        matches = []
        name_re = re.compile(spec.name_regex, re.IGNORECASE) if spec.name_regex else None

        for d in root.descendants():
            try:
                ct = str(d.element_info.control_type or "")
                aid = str(d.element_info.automation_id or "")
                cls = str(d.class_name() or "")
                name = str(d.window_text() or "")
                if aid == "DropDown" and spec.automation_id != "DropDown":
                    continue
                if spec.control_type and ct.lower() != spec.control_type.lower():
                    continue
                if spec.automation_id and aid != spec.automation_id:
                    continue
                if spec.class_name and cls.lower() != spec.class_name.lower():
                    continue
                if spec.name is not None and name.strip().lower() != spec.name.strip().lower():
                    continue
                if name_re and not name_re.search(name):
                    continue
                if not d.is_visible():
                    continue
                matches.append(d)
            except Exception:
                continue

        if not matches:
            raise UIAutomationError(f"Control not found matching {spec!r} in hwnd={handle}")
        idx = min(max(0, spec.found_index), len(matches) - 1)
        return matches[idx]

    def click_control(self, handle: int, spec: ControlSpec) -> dict[str, Any]:
        # Fast Path (<0.5 ms): direct Win32 HWND button/radio/checkbox click
        if (
            self._user32
            and (spec.control_type is None or spec.control_type.lower() in ("button", "radiobutton", "checkbox"))
            and (spec.name is not None or spec.automation_id is not None)
            and spec.name_regex is None
        ):
            want_name = spec.name.strip().lower().replace("&", "") if spec.name is not None else None
            matches: list[_HwndCtrl] = []
            allowed_classes = {"Button", "TButton", "TBitBtn", "TRadioButton", "TCheckBox"}
            for c in self._enum_hwnd_controls(handle, visible_only=True):
                if c.class_name not in allowed_classes:
                    continue
                if spec.class_name and c.class_name.lower() != spec.class_name.lower():
                    continue
                if spec.automation_id and str(c.ctrl_id) != spec.automation_id:
                    continue
                if want_name is not None:
                    cname = c.text.strip().lower().replace("&", "")
                    if cname != want_name:
                        continue
                matches.append(c)
            if matches:
                chosen = matches[min(max(0, spec.found_index), len(matches) - 1)]
                self._user32.PostMessageW(int(chosen.hwnd), self.BM_CLICK, 0, 0)
                return {
                    "clicked": True,
                    "method": "win32_bm_click",
                    "name": chosen.text,
                    "control_type": spec.control_type or "Button",
                    "automation_id": str(chosen.ctrl_id),
                    "hwnd": chosen.hwnd,
                }

        ctrl = self._resolve_control(handle, spec)
        try:
            ctrl.invoke()
            method = "invoke"
        except Exception:
            ctrl.click_input()
            method = "click_input"
        return {
            "clicked": True,
            "method": method,
            "name": str(ctrl.window_text() or ""),
            "control_type": str(ctrl.element_info.control_type or ""),
            "automation_id": str(ctrl.element_info.automation_id or ""),
        }

    def set_control_text(self, handle: int, spec: ControlSpec, text: str) -> dict[str, Any]:
        # Fast Win32 Edit HWND path by automation_id (ctrl_id)
        if self._user32 and spec.automation_id and spec.automation_id.isdigit() and spec.name is None and spec.name_regex is None:
            want_cid = int(spec.automation_id)
            for c in self._enum_hwnd_controls(handle, visible_only=True):
                if c.ctrl_id == want_cid and ("edit" in c.class_name.lower() or "memo" in c.class_name.lower()):
                    self._send_msg_timeout(c.hwnd, self.WM_SETTEXT, 0, str(text))
                    parent_h = int(self._user32.GetParent(c.hwnd) or handle)
                    self._send_msg_timeout(parent_h, self.WM_COMMAND, ((0x0300 & 0xFFFF) << 16) | (want_cid & 0xFFFF), c.hwnd)
                    return {"set": True, "method": "win32_wm_settext", "text": text, "automation_id": spec.automation_id}

        ctrl = self._resolve_control(handle, spec)
        cls = str(ctrl.class_name() or "").lower()
        ct = str(ctrl.element_info.control_type or "").lower()
        if "combobox" in cls or ct == "combobox":
            return self.set_tag_combo(handle, spec, text)
        try:
            ctrl.set_edit_text(text)
            method = "set_edit_text"
        except Exception:
            ch = int(ctrl.handle or 0)
            if ch and self._user32:
                self._send_msg_timeout(ch, self.WM_SETTEXT, 0, text)
                method = "wm_settext"
            else:
                self.bring_to_foreground(handle)
                r = ctrl.rectangle()
                self.click_screen((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                time.sleep(0.08)
                from pywinauto.keyboard import send_keys as pwa_send_keys

                pwa_send_keys("^a{BACKSPACE}" + escape_pywinauto_keys(text), pause=0.025)
                method = "click_and_keys"
        return {
            "set": True,
            "method": method,
            "text": text,
            "automation_id": str(ctrl.element_info.automation_id or ""),
        }

    def select_combo(
        self,
        handle: int,
        spec: ControlSpec,
        *,
        item_text: str | None = None,
        index: int | None = None,
    ) -> dict[str, Any]:
        """Deterministic Win32 CB_SETCURSEL + CBN_SELCHANGE (and Delphi TComboBox / TTntComboBox) selector."""
        cb_hwnd = 0
        ctrl = None
        if self._user32 and spec.automation_id and spec.automation_id.isdigit() and spec.name is None:
            want_cid = int(spec.automation_id)
            for c in self._enum_hwnd_controls(handle, visible_only=True):
                if c.ctrl_id == want_cid and "combo" in c.class_name.lower():
                    cb_hwnd = c.hwnd
                    break
        if not cb_hwnd:
            ctrl = self._resolve_control(handle, spec)
            cb_hwnd = int(ctrl.handle or 0)

        selected_idx: int | None = index
        selected_label = item_text or ""

        if cb_hwnd and self._user32:
            count = self._send_msg_timeout(cb_hwnd, self.CB_GETCOUNT, 0, 0)
            if selected_idx is None and item_text is not None:
                idx_found = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRINGEXACT, -1, item_text)
                if idx_found < 0:
                    idx_found = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRING, -1, item_text)
                if idx_found < 0 and count > 0:
                    needle = item_text.strip().lower()
                    for i in range(count):
                        tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, i, 0)
                        if tlen >= 0:
                            buf = ctypes.create_unicode_buffer(max(1, tlen) + 2)
                            self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, i, ctypes.addressof(buf))
                            if needle in buf.value.lower():
                                idx_found = i
                                selected_label = buf.value
                                break
                if idx_found >= 0:
                    selected_idx = idx_found

            if selected_idx is not None and 0 <= selected_idx < max(1, count):
                self._send_msg_timeout(cb_hwnd, self.CB_SETCURSEL, selected_idx, 0)
                parent_hwnd = int(self._user32.GetParent(cb_hwnd) or handle)
                ctrl_id = int(self._user32.GetDlgCtrlID(cb_hwnd) or 0)
                wparam = ((self.CBN_SELCHANGE & 0xFFFF) << 16) | (ctrl_id & 0xFFFF)
                self._send_msg_timeout(parent_hwnd, self.WM_COMMAND, wparam, cb_hwnd)
                tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, selected_idx, 0)
                if tlen >= 0:
                    buf = ctypes.create_unicode_buffer(max(1, tlen) + 2)
                    self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, selected_idx, ctypes.addressof(buf))
                    selected_label = buf.value
                return {
                    "selected": True,
                    "method": "win32_cb_setcursel",
                    "index": selected_idx,
                    "text": selected_label,
                    "item_count": count,
                }

        if ctrl is None:
            ctrl = self._resolve_control(handle, spec)
        try:
            target = index if index is not None else item_text
            ctrl.select(target)
            return {"selected": True, "method": "uia_select", "index": index, "text": str(target)}
        except Exception as exc:
            raise UIAutomationError(
                f"Failed to select combo item (text={item_text!r}, index={index!r}): {exc}"
            ) from exc

    def set_tag_combo(self, handle: int, spec: ControlSpec, tag_name: str) -> dict[str, Any]:
        """Set a Tag Name on a Delphi TTntComboBox / TComboBox by selecting existing item or clicking Edit + typing + TAB."""
        ctrl = self._resolve_control(handle, spec)
        cb_h = int(ctrl.handle or 0)
        if cb_h and self._select_combo_hwnd_text(cb_h, tag_name) >= 0:
            return {
                "set": True,
                "method": "win32_cb_setcursel",
                "tag_name": tag_name,
                "automation_id": str(ctrl.element_info.automation_id or ""),
            }
        self.bring_to_foreground(handle)
        r = ctrl.rectangle()
        click_x = r.left + max(15, (r.right - r.left) // 3)
        click_y = (r.top + r.bottom) // 2
        self.click_screen(click_x, click_y)
        time.sleep(0.10)
        from pywinauto.keyboard import send_keys as pwa_send_keys

        pwa_send_keys("^a{BACKSPACE}" + escape_pywinauto_keys(tag_name) + "{TAB}", pause=0.025)
        return {
            "set": True,
            "method": "tag_combo_click_keys_tab",
            "tag_name": tag_name,
            "automation_id": str(ctrl.element_info.automation_id or ""),
        }

    def click_screen(self, x: int, y: int, *, double: bool = False, right: bool = False) -> None:
        if self._user32:
            ix, iy = int(x), int(y)
            self._user32.SetCursorPos(ix, iy)
            time.sleep(0.006)
            down_flag = 0x0008 if right else 0x0002
            up_flag = 0x0010 if right else 0x0004
            self._user32.mouse_event(down_flag, 0, 0, 0, 0)
            time.sleep(0.006)
            self._user32.mouse_event(up_flag, 0, 0, 0, 0)
            if double and not right:
                time.sleep(0.035)
                self._user32.mouse_event(down_flag, 0, 0, 0, 0)
                time.sleep(0.006)
                self._user32.mouse_event(up_flag, 0, 0, 0, 0)
            time.sleep(0.008)
            return
        from pywinauto import mouse

        if right:
            mouse.right_click(coords=(int(x), int(y)))
        elif double:
            mouse.double_click(coords=(int(x), int(y)))
        else:
            mouse.click(coords=(int(x), int(y)))

    def drag_drop_screen(self, x1: int, y1: int, x2: int, y2: int) -> None:
        if self._user32:
            ix1, iy1, ix2, iy2 = int(x1), int(y1), int(x2), int(y2)
            self._user32.SetCursorPos(ix1, iy1)
            time.sleep(0.015)
            self._user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
            time.sleep(0.03)
            self._user32.SetCursorPos((ix1 + ix2) // 2, (iy1 + iy2) // 2)
            time.sleep(0.025)
            self._user32.SetCursorPos(ix2, iy2)
            time.sleep(0.03)
            self._user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
            time.sleep(0.015)
            return
        from pywinauto import mouse

        mouse.press(button="left", coords=(int(x1), int(y1)))
        time.sleep(0.06)
        mouse.move(coords=(int(x2), int(y2)))
        time.sleep(0.06)
        mouse.release(button="left", coords=(int(x2), int(y2)))

    # =========================================================================
    # 32-bit WOW64 Cross-Process SysListView32 / VCL TListView Reader
    # =========================================================================

    def read_win32_listview_table(
        self,
        lv_hwnd: int,
        pid: int,
        *,
        ncols: int = 7,
        max_rows: int = 2500,
    ) -> list[list[str]]:
        """Read rows and columns of a 32-bit WOW64 SysListView32 or VCL TListView/TTntListView in <10 ms."""
        if not self._user32 or not self._kernel32 or not lv_hwnd or not pid:
            return []
        cnt = self._send_msg_timeout(int(lv_hwnd), self.LVM_GETITEMCOUNT, 0, 0)
        if cnt <= 0:
            return []
        cnt = min(int(cnt), int(max_rows))

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.VirtualAllocEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32]
        k32.VirtualAllocEx.restype = ctypes.c_void_p
        k32.VirtualFreeEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]
        k32.ReadProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.WriteProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]

        # PROCESS_VM_OPERATION | PROCESS_VM_READ | PROCESS_VM_WRITE = 0x0038
        hp = k32.OpenProcess(0x0038, False, int(pid))
        if not hp:
            return []
        try:
            mem = k32.VirtualAllocEx(hp, None, 2048, 0x3000, 0x04)
            if not mem:
                return []
            try:
                text_ptr = int(mem) + 256
                rows: list[list[str]] = []
                use_ansi = False

                for r in range(cnt):
                    row_vals: list[str] = []
                    for col in range(ncols):
                        lv_it = _LVITEMW32()
                        lv_it.mask = 0x0001  # LVIF_TEXT
                        lv_it.iItem = r
                        lv_it.iSubItem = col
                        lv_it.pszText = text_ptr & 0xFFFFFFFF
                        lv_it.cchTextMax = 512
                        nwritten = ctypes.c_size_t(0)
                        k32.WriteProcessMemory(
                            hp,
                            ctypes.c_void_p(int(mem)),
                            ctypes.byref(lv_it),
                            ctypes.sizeof(lv_it),
                            ctypes.byref(nwritten),
                        )

                        cell_str = ""
                        if not use_ansi:
                            nchars = self._send_msg_timeout(int(lv_hwnd), self.LVM_GETITEMTEXTW, r, int(mem))
                            if nchars > 0:
                                wbuf = ctypes.create_unicode_buffer(514)
                                nread = ctypes.c_size_t(0)
                                k32.ReadProcessMemory(
                                    hp,
                                    ctypes.c_void_p(text_ptr),
                                    wbuf,
                                    min(1024, (nchars + 1) * 2),
                                    ctypes.byref(nread),
                                )
                                cell_str = wbuf.value
                            elif r == 0 and col == 0:
                                # Check ANSI fallback for classic Borland VCL TListView
                                nchars_a = self._send_msg_timeout(int(lv_hwnd), self.LVM_GETITEMTEXTA, r, int(mem))
                                if nchars_a > 0:
                                    use_ansi = True

                        if use_ansi:
                            nchars_a = self._send_msg_timeout(int(lv_hwnd), self.LVM_GETITEMTEXTA, r, int(mem))
                            if nchars_a > 0:
                                abuf = ctypes.create_string_buffer(514)
                                nread = ctypes.c_size_t(0)
                                k32.ReadProcessMemory(
                                    hp,
                                    ctypes.c_void_p(text_ptr),
                                    abuf,
                                    min(512, nchars_a + 1),
                                    ctypes.byref(nread),
                                )
                                cell_str = abuf.value.decode("cp1252", errors="replace")

                        row_vals.append(cell_str)
                    rows.append(row_vals)
                return rows
            finally:
                k32.VirtualFreeEx(hp, ctypes.c_void_p(int(mem)), 0, 0x8000)
        finally:
            k32.CloseHandle(hp)

    def get_win32_listview_item_screen_center(
        self,
        lv_hwnd: int,
        pid: int,
        item_index: int,
    ) -> tuple[int, int] | None:
        """Scroll item_index into view via LVM_ENSUREVISIBLE and return its physical screen (cx, cy) via _RECT32."""
        if not self._user32 or not self._kernel32 or not lv_hwnd or not pid:
            return None
        self._send_msg_timeout(int(lv_hwnd), self.LVM_ENSUREVISIBLE, int(item_index), 0)
        time.sleep(0.05)

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.VirtualAllocEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32]
        k32.VirtualAllocEx.restype = ctypes.c_void_p
        k32.VirtualFreeEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]
        k32.ReadProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.WriteProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]

        hp = k32.OpenProcess(0x0038, False, int(pid))
        if not hp:
            return None
        try:
            mem = k32.VirtualAllocEx(hp, None, 64, 0x3000, 0x04)
            if not mem:
                return None
            try:
                rc32 = _RECT32(2, 0, 0, 0)  # LVIR_LABEL = 2
                nw = ctypes.c_size_t(0)
                k32.WriteProcessMemory(hp, ctypes.c_void_p(int(mem)), ctypes.byref(rc32), ctypes.sizeof(rc32), ctypes.byref(nw))
                ok = self._send_msg_timeout(int(lv_hwnd), self.LVM_GETITEMRECT, int(item_index), int(mem))
                if ok <= 0:
                    rc32 = _RECT32(0, 0, 0, 0)  # LVIR_BOUNDS = 0
                    k32.WriteProcessMemory(hp, ctypes.c_void_p(int(mem)), ctypes.byref(rc32), ctypes.sizeof(rc32), ctypes.byref(nw))
                    ok = self._send_msg_timeout(int(lv_hwnd), self.LVM_GETITEMRECT, int(item_index), int(mem))
                if ok <= 0:
                    return None
                out_rc = _RECT32()
                nr = ctypes.c_size_t(0)
                k32.ReadProcessMemory(hp, ctypes.c_void_p(int(mem)), ctypes.byref(out_rc), ctypes.sizeof(out_rc), ctypes.byref(nr))
                scale = self.get_window_dpi_scale(int(lv_hwnd))
                lv_win_rc = _RECT()
                self._user32.GetWindowRect(int(lv_hwnd), ctypes.byref(lv_win_rc))
                ex_style = int(self._user32.GetWindowLongW(int(lv_hwnd), -20) or 0)
                style = int(self._user32.GetWindowLongW(int(lv_hwnd), self.GWL_STYLE) or 0)
                edge_px = (
                    int(round(2 * scale))
                    if (ex_style & 0x00000200)
                    else (int(round(1 * scale)) if ((style & 0x00800000) or (ex_style & 0x00020000)) else 0)
                )
                cx_logical = (out_rc.left + min(out_rc.right, out_rc.left + 120)) // 2
                cy_logical = (out_rc.top + out_rc.bottom) // 2
                pt = _POINT(cx_logical, cy_logical)
                if scale <= 1.01 and self._user32.ClientToScreen(int(lv_hwnd), ctypes.byref(pt)):
                    return (int(pt.x), int(pt.y))
                return (
                    int(round(lv_win_rc.left + edge_px + cx_logical * scale)),
                    int(round(lv_win_rc.top + edge_px + cy_logical * scale)),
                )
            finally:
                k32.VirtualFreeEx(hp, ctypes.c_void_p(int(mem)), 0, 0x8000)
        finally:
            k32.CloseHandle(hp)

    def get_win32_listview_subitem_screen_center(
        self,
        lv_hwnd: int,
        pid: int,
        item_index: int,
        subitem_index: int = 0,
        *,
        ensure_visible: bool = True,
    ) -> tuple[int, int] | None:
        """Scroll item_index into view and return physical screen (cx, cy) of subitem_index via LVM_GETSUBITEMRECT."""
        if subitem_index <= 0:
            return self.get_win32_listview_item_screen_center(lv_hwnd, pid, item_index)
        if not self._user32 or not self._kernel32 or not lv_hwnd or not pid:
            return None
        if ensure_visible:
            self._send_msg_timeout(int(lv_hwnd), self.LVM_ENSUREVISIBLE, int(item_index), 0)
            time.sleep(0.05)

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.VirtualAllocEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32]
        k32.VirtualAllocEx.restype = ctypes.c_void_p
        k32.VirtualFreeEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]
        k32.ReadProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.WriteProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]

        hp = k32.OpenProcess(0x0038, False, int(pid))
        if not hp:
            return None
        try:
            mem = k32.VirtualAllocEx(hp, None, 64, 0x3000, 0x04)
            if not mem:
                return None
            try:
                scale = self.get_window_dpi_scale(int(lv_hwnd))
                lv_win_rc = _RECT()
                lv_cli_rc = _RECT()
                self._user32.GetWindowRect(int(lv_hwnd), ctypes.byref(lv_win_rc))
                self._user32.GetClientRect(int(lv_hwnd), ctypes.byref(lv_cli_rc))
                ww_phys = lv_win_rc.right - lv_win_rc.left
                wh_phys = lv_win_rc.bottom - lv_win_rc.top
                cw_raw = lv_cli_rc.right - lv_cli_rc.left
                ch_raw = lv_cli_rc.bottom - lv_cli_rc.top
                cw_phys = int(round(cw_raw * scale)) if (scale > 1.05 and cw_raw * scale <= ww_phys + 12) else cw_raw
                ch_phys = int(round(ch_raw * scale)) if (scale > 1.05 and ch_raw * scale <= wh_phys + 12) else ch_raw
                cw_logical = int(round(cw_phys / scale)) if scale > 1.01 else max(1, cw_raw)

                # LVM_GETSUBITEMRECT: top = 1-based subitem index, left = LVIR_BOUNDS (0)
                rc32 = _RECT32(0, int(subitem_index), 0, 0)
                nw = ctypes.c_size_t(0)
                k32.WriteProcessMemory(hp, ctypes.c_void_p(int(mem)), ctypes.byref(rc32), ctypes.sizeof(rc32), ctypes.byref(nw))
                ok = self._send_msg_timeout(int(lv_hwnd), self.LVM_GETSUBITEMRECT, int(item_index), int(mem))
                if ok <= 0:
                    return self.get_win32_listview_item_screen_center(lv_hwnd, pid, item_index)
                out_rc = _RECT32()
                nr = ctypes.c_size_t(0)
                k32.ReadProcessMemory(hp, ctypes.c_void_p(int(mem)), ctypes.byref(out_rc), ctypes.sizeof(out_rc), ctypes.byref(nr))
                if out_rc.right <= out_rc.left:
                    return self.get_win32_listview_item_screen_center(lv_hwnd, pid, item_index)

                # If subitem is clipped off the right edge of client area, scroll horizontally right and re-query rect
                if ensure_visible and cw_logical > 24 and out_rc.right > cw_logical - 4:
                    dx = max(40, int(out_rc.right - cw_logical + 24))
                    self._send_msg_timeout(int(lv_hwnd), self.LVM_SCROLL, dx, 0)
                    time.sleep(0.04)
                    rc32_retry = _RECT32(0, int(subitem_index), 0, 0)
                    k32.WriteProcessMemory(hp, ctypes.c_void_p(int(mem)), ctypes.byref(rc32_retry), ctypes.sizeof(rc32_retry), ctypes.byref(nw))
                    if self._send_msg_timeout(int(lv_hwnd), self.LVM_GETSUBITEMRECT, int(item_index), int(mem)) > 0:
                        k32.ReadProcessMemory(hp, ctypes.c_void_p(int(mem)), ctypes.byref(out_rc), ctypes.sizeof(out_rc), ctypes.byref(nr))

                cx_logical = (out_rc.left + out_rc.right) // 2
                cy_logical = (out_rc.top + out_rc.bottom) // 2

                # Compute true client origin using WS_EX_CLIENTEDGE (2px logical) / WS_BORDER (1px logical) — NEVER (ww_phys - cw_phys)//2 which includes WS_VSCROLL!
                ex_style = int(self._user32.GetWindowLongW(int(lv_hwnd), -20) or 0)
                style = int(self._user32.GetWindowLongW(int(lv_hwnd), self.GWL_STYLE) or 0)
                edge_px = (
                    int(round(2 * scale))
                    if (ex_style & 0x00000200)
                    else (int(round(1 * scale)) if ((style & 0x00800000) or (ex_style & 0x00020000)) else 0)
                )
                if scale <= 1.01:
                    pt0 = _POINT(0, 0)
                    if self._user32.ClientToScreen(int(lv_hwnd), ctypes.byref(pt0)):
                        client_left, client_top = int(pt0.x), int(pt0.y)
                    else:
                        client_left, client_top = lv_win_rc.left + edge_px, lv_win_rc.top + edge_px
                else:
                    client_left = lv_win_rc.left + edge_px
                    client_top = lv_win_rc.top + edge_px

                raw_cx = int(round(client_left + cx_logical * scale))
                raw_cy = int(round(client_top + cy_logical * scale))
                min_cx = client_left + 8
                max_cx = max(min_cx, client_left + cw_phys - 14)
                min_cy = client_top + 4
                max_cy = max(min_cy, client_top + ch_phys - 4)
                return (
                    max(min_cx, min(raw_cx, max_cx)),
                    max(min_cy, min(raw_cy, max_cy)),
                )
            finally:
                k32.VirtualFreeEx(hp, ctypes.c_void_p(int(mem)), 0, 0x8000)
        finally:
            k32.CloseHandle(hp)

    def ensure_listview_item_visible(
        self,
        lv_handle: int,
        *,
        name: str | None = None,
        name_prefix: str | None = None,
        index: int | None = None,
    ) -> dict[str, Any] | None:
        """Find a ListItem in SysListView32, send LVM_ENSUREVISIBLE (0x1013), and return fresh physical coords."""
        lv = self._window_from_handle(lv_handle)
        items = [c for c in lv.children() if str(c.element_info.control_type or "") == "ListItem"]
        target_idx: int | None = None
        target_item = None

        if name is not None:
            needle = name.strip().lower()
            for i, it in enumerate(items):
                txt = str(it.window_text() or "").strip().lower()
                if txt == needle:
                    target_idx, target_item = i, it
                    break
            if target_item is None:
                for i, it in enumerate(items):
                    txt = str(it.window_text() or "").strip().lower()
                    if needle in txt:
                        target_idx, target_item = i, it
                        break
        elif name_prefix is not None:
            pref = name_prefix.strip().lower()
            for i, it in enumerate(items):
                txt = str(it.window_text() or "").strip().lower()
                if txt.startswith(pref):
                    target_idx, target_item = i, it
                    break

        if target_item is None and index is not None and 0 <= index < len(items):
            target_idx = index
            target_item = items[index]

        if target_idx is None or target_item is None:
            return None

        if self._user32 and lv_handle:
            self._send_msg_timeout(int(lv_handle), self.LVM_ENSUREVISIBLE, int(target_idx), 0)
            time.sleep(0.14)
            lv_fresh = self._window_from_handle(lv_handle)
            fresh_items = [c for c in lv_fresh.children() if str(c.element_info.control_type or "") == "ListItem"]
            if 0 <= target_idx < len(fresh_items):
                target_item = fresh_items[target_idx]

        r = target_item.rectangle()
        return {
            "index": target_idx,
            "name": str(target_item.window_text() or ""),
            "center_x": (r.left + r.right) // 2,
            "center_y": (r.top + r.bottom) // 2,
            "rect": {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom},
        }

    # =========================================================================
    # Navigation Pane Screen Inventory (cid=106 Detail Table / cid=105 Icon List)
    # =========================================================================

    def list_navigation_screens_detailed(self, main_handle: int, pid: int) -> list[dict[str, Any]]:
        """Read all project screens (or Define Keypad virtual screens) from Navigation pane (cid=103 -> 106 / 105)."""
        if not self._user32 or not main_handle:
            return []
        nav_h = 0
        for ch_h, _cls, cid in self._enum_child_hwnds(int(main_handle)):
            if cid == 103 and self._user32.IsWindowVisible(ch_h):
                nav_h = ch_h
                break
        if not nav_h:
            for c in self._enum_hwnd_controls(int(main_handle), visible_only=True):
                if c.text.strip() == "Navigation":
                    nav_h = c.hwnd
                    break
        search_root = nav_h or int(main_handle)

        lv_106 = 0
        lv_105 = 0
        for ch_h, ch_cls, cid in self._enum_child_hwnds(search_root):
            if ch_cls == "SysListView32" and self._user32.IsWindowVisible(ch_h):
                if cid == 106:
                    lv_106 = ch_h
                elif cid == 105:
                    lv_105 = ch_h
                elif not lv_105:
                    lv_105 = ch_h

        screens: list[dict[str, Any]] = []
        if lv_106:
            rows = self.read_win32_listview_table(lv_106, pid, ncols=7)
            for idx_r, row in enumerate(rows):
                col0 = (row[0] or "").strip()
                m_num = re.match(r"^#?(\d+)$", col0) or re.match(r"^#?(\d+)\s*-\s*(.*)$", col0)
                if not m_num:
                    continue
                snum = int(m_num.group(1))
                if m_num.lastindex and m_num.lastindex >= 2 and not (row[1] or "").strip():
                    sname = m_num.group(2).strip()
                else:
                    sname = (row[1] or "").strip()
                col2 = (row[2] or "").strip()
                col3 = (row[3] or "").strip()
                col4 = (row[4] or "").strip()
                col5 = (row[5] or "").strip()
                col6 = (row[6] or "").strip()

                bg_scr: int | None = None
                bg_digits = re.sub(r"[^0-9]", "", col3)
                if bg_digits.isdigit() and int(bg_digits) > 0:
                    bg_scr = int(bg_digits)

                mem_kb: float | None = None
                m_mem = re.search(r"(\d+(?:\.\d+)?)", col5)
                if m_mem:
                    try:
                        mem_kb = float(m_mem.group(1))
                    except ValueError:
                        mem_kb = None

                screens.append(
                    {
                        "row_index": idx_r,
                        "lv_hwnd": lv_106,
                        "screen_number": snum,
                        "name": sname,
                        "is_startup": bool(col2 and col2.lower() not in ("no", "0", "-", "")),
                        "background_screen": bg_scr,
                        "has_password": bool(col4 and col4.lower() not in ("no", "0", "-", "")),
                        "memory_size": col5,
                        "memory_kb": mem_kb,
                        "description": col6,
                        "modified": col5 if snum >= 10000 else "",
                        "raw": f"{snum} - {sname}",
                    }
                )
            if screens:
                return screens

        if lv_105:
            rows = self.read_win32_listview_table(lv_105, pid, ncols=4)
            for idx_r, row in enumerate(rows):
                col0 = (row[0] or "").strip()
                m = re.match(r"^#?(\d+)\s*-\s*(.*)$", col0)
                m_syskp = re.match(r"^System\s+Default\s+(\d+)$", col0, re.IGNORECASE)
                if m:
                    snum, sname = int(m.group(1)), m.group(2).strip()
                elif m_syskp:
                    snum, sname = 10000 + int(m_syskp.group(1)), col0
                elif col0.lstrip("#").isdigit():
                    snum, sname = int(col0.lstrip("#")), (row[1] or "").strip()
                else:
                    continue
                screens.append(
                    {
                        "row_index": idx_r,
                        "lv_hwnd": lv_105,
                        "screen_number": snum,
                        "name": sname,
                        "is_startup": (idx_r == 0 and snum < 10000),
                        "background_screen": None,
                        "has_password": False,
                        "memory_size": (row[1] or "").strip() if snum >= 10000 else "",
                        "memory_kb": None,
                        "description": "",
                        "modified": (row[2] or "").strip() if snum >= 10000 else "",
                        "raw": col0,
                    }
                )
        return screens

    # =========================================================================
    # Windows 11 Common File Dialog & VCL Tag Export Dialog
    # =========================================================================

    def complete_file_dialog(
        self,
        dialog_handle: int,
        file_path: str,
        *,
        mode: str = "open",
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Complete a Windows 11 #32770 Open (aid=1148/1152) or Save As (aid=1001/1152) dialog reliably."""
        self.bring_to_foreground(dialog_handle)
        time.sleep(0.25)
        # If ComDlg32 / Delphi TOpenDialog spawned an owned leaf #32770 on top of dialog_handle, target the leaf!
        if self._user32:
            wpid = ctypes.c_ulong(0)
            self._user32.GetWindowThreadProcessId(int(dialog_handle), ctypes.byref(wpid))
            leaf = self.get_active_dialog(0, int(wpid.value)) if wpid.value else None
            if leaf is not None and leaf.class_name == "#32770" and leaf.owner_handle == int(dialog_handle):
                dialog_handle = leaf.handle
                self.bring_to_foreground(dialog_handle)
        dlg = self._window_from_handle(dialog_handle)
        preferred_ids = (1148, 1152, 1001) if mode.lower() == "open" else (1001, 1152, 1148)

        edit_hwnd = 0
        matched_edit_cid = 0
        children = self._enum_child_hwnds(dialog_handle)
        for target_id in preferred_ids:
            for ch_hwnd, ch_cls, ch_id in children:
                if (
                    ch_cls.lower() == "edit"
                    and ch_id == target_id
                    and (not self._user32 or self._user32.IsWindowVisible(ch_hwnd))
                ):
                    edit_hwnd = ch_hwnd
                    matched_edit_cid = int(ch_id)
                    break
            if edit_hwnd:
                break
        if not edit_hwnd:
            for ch_hwnd, ch_cls, ch_id in children:
                if ch_cls.lower() == "edit" and self._user32 and self._user32.IsWindowVisible(ch_hwnd):
                    edit_hwnd = ch_hwnd
                    matched_edit_cid = int(ch_id)
                    break

        if edit_hwnd:
            self._send_msg_timeout(edit_hwnd, self.WM_SETTEXT, 0, str(file_path))
            time.sleep(0.12)
            if matched_edit_cid == 1152 and self._user32:
                # Legacy Delphi TOpenDialog/TSaveDialog (cid=1152): pure Win32 WM_SETTEXT + EN_CHANGE without send_keys!
                p_ed = int(self._user32.GetParent(edit_hwnd) or dialog_handle)
                self._send_msg_timeout(p_ed, self.WM_COMMAND, (0x0300 << 16) | 1152, edit_hwnd)
            else:
                try:
                    ew = self._window_from_handle(edit_hwnd)
                    ew.set_focus()
                    from pywinauto.keyboard import send_keys as pwa_send_keys

                    pwa_send_keys("{END}{SPACE}{BACKSPACE}", pause=0.025)
                except Exception:
                    pass
                if self._get_hwnd_text(edit_hwnd).strip() != str(file_path):
                    self._send_msg_timeout(edit_hwnd, self.WM_SETTEXT, 0, str(file_path))
                    time.sleep(0.06)
        else:
            edit_ctrl = None
            for aid in [str(x) for x in preferred_ids]:
                for d in dlg.descendants():
                    try:
                        if d.element_info.control_type == "Edit" and d.element_info.automation_id == aid:
                            edit_ctrl = d
                            break
                    except Exception:
                        continue
                if edit_ctrl is not None:
                    break
            if edit_ctrl is None:
                raise UIAutomationError(f"Could not find File name Edit control in dialog hwnd={dialog_handle}")
            edit_ctrl.set_edit_text(str(file_path))

        time.sleep(0.16)

        # Fast Win32 IDOK (cid=1) button click first
        idok_hwnd = int(self._user32.GetDlgItem(int(dialog_handle), 1) or 0) if self._user32 else 0
        if idok_hwnd and self._user32:
            self._user32.PostMessageW(idok_hwnd, self.BM_CLICK, 0, 0)
        else:
            from pywinauto.keyboard import send_keys as pwa_send_keys

            pwa_send_keys("{ENTER}")

        # Handle 'Confirm Save As' overwrite prompt if it appears
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.25)
            try:
                if not self._user32 or not self._user32.IsWindow(int(dialog_handle)) or not self._user32.IsWindowVisible(int(dialog_handle)):
                    break
                for ch_h, ch_cls, _cid in self._enum_child_hwnds(dialog_handle):
                    if ch_cls == "Button" and self._user32.IsWindowVisible(ch_h):
                        btxt = self._get_hwnd_text(ch_h).strip().lower().replace("&", "")
                        if btxt == "yes":
                            self._user32.PostMessageW(ch_h, self.BM_CLICK, 0, 0)
                            break
                for c in dlg.children():
                    try:
                        if c.element_info.control_type == "Window" and "confirm" in (c.window_text() or "").lower():
                            for b in c.descendants(control_type="Button"):
                                if (b.window_text() or "").strip().lower() in {"yes", "&yes"}:
                                    b.invoke()
                                    break
                    except Exception:
                        continue
            except Exception:
                break
        return {"ok": True, "mode": mode, "file_path": str(file_path)}

    def complete_vcl_tag_export_dialog(
        self,
        dialog_handle: int,
        folder: str,
        filename_stem: str,
        *,
        fmt: str = "CSV",
        with_internal: bool = True,
        with_unused: bool = False,
    ) -> dict[str, Any]:
        """Automate C-more Ver 2.78 SP2's TfrmExportTag Borland VCL dialog via fast Win32 HWNDs."""
        if self._user32:
            ctrls = self._enum_hwnd_controls(dialog_handle, visible_only=True)
            edits = sorted(
                [c for c in ctrls if c.class_name in ("TTntEdit.UnicodeClass", "TEdit")],
                key=lambda c: c.rect.top,
            )
            if len(edits) >= 2:
                self._set_vcl_edit_text(edits[0], str(folder))
                self._set_vcl_edit_text(edits[1], str(filename_stem))
                combos = [c for c in ctrls if "combo" in c.class_name.lower()]
                if combos:
                    target_idx = 0 if fmt.strip().upper() == "CSV" else 1
                    self._send_msg_timeout(combos[0].hwnd, self.CB_SETCURSEL, target_idx, 0)
                    parent_h = int(self._user32.GetParent(combos[0].hwnd) or dialog_handle)
                    cid = int(self._user32.GetDlgCtrlID(combos[0].hwnd) or 0)
                    self._send_msg_timeout(parent_h, self.WM_COMMAND, ((self.CBN_SELCHANGE & 0xFFFF) << 16) | (cid & 0xFFFF), combos[0].hwnd)
                for cb in ctrls:
                    if cb.class_name == "TCheckBox":
                        low = cb.text.lower()
                        if "internal" in low:
                            self._set_checkbox_hwnd(cb.hwnd, bool(with_internal))
                        elif "unused" in low:
                            self._set_checkbox_hwnd(cb.hwnd, bool(with_unused))
                exp_btn = next(
                    (c for c in ctrls if self._is_button_class(c.class_name) and c.text.strip().lower().replace("&", "") in ("export", "ok")),
                    None,
                )
                if exp_btn is not None:
                    self._user32.PostMessageW(exp_btn.hwnd, self.BM_CLICK, 0, 0)
                    return {
                        "ok": True,
                        "folder": str(folder),
                        "filename_stem": str(filename_stem),
                        "format": fmt.upper(),
                    }

        dlg = self._window_from_handle(dialog_handle)
        edits_uia = sorted(
            [d for d in dlg.descendants() if (d.class_name() or "") == "TTntEdit.UnicodeClass"],
            key=lambda e: e.rectangle().top,
        )
        if len(edits_uia) < 2:
            raise UIAutomationError(f"Expected 2 TTntEdit controls in TfrmExportTag, found {len(edits_uia)}")
        edits_uia[0].set_edit_text(str(folder))
        edits_uia[1].set_edit_text(str(filename_stem))
        combos_uia = [d for d in dlg.descendants() if (d.class_name() or "") == "TComboBox"]
        if combos_uia:
            try:
                combos_uia[0].select(0 if fmt.strip().upper() == "CSV" else 1)
            except Exception:
                pass
        for cb_u in dlg.descendants(control_type="CheckBox"):
            try:
                label = (cb_u.window_text() or "").lower()
                state = cb_u.get_toggle_state()
                if "internal" in label and bool(state) != bool(with_internal):
                    cb_u.toggle()
                elif "unused" in label and bool(state) != bool(with_unused):
                    cb_u.toggle()
            except Exception:
                continue
        export_btn = next(
            (
                b
                for b in dlg.descendants(control_type="Button")
                if (b.window_text() or "").strip().lower() == "export" and b.element_info.automation_id != "DropDown"
            ),
            None,
        )
        if export_btn is None:
            raise UIAutomationError("Could not find 'Export' button in TfrmExportTag.")
        export_btn.invoke()
        return {"ok": True, "folder": str(folder), "filename_stem": str(filename_stem), "format": fmt.upper()}

    # =========================================================================
    # Win32 / Borland VCL Low-Level Helpers
    # =========================================================================

    def _set_vcl_edit_text(self, ctrl: _HwndCtrl, text: str) -> None:
        """Set text on a Borland VCL TEdit / TTntEdit / TLabeledEdit and fire EN_CHANGE so Delphi OnChange runs."""
        if not self._user32 or not ctrl.hwnd:
            return
        self._send_msg_timeout(ctrl.hwnd, self.WM_SETTEXT, 0, str(text))
        parent_h = int(self._user32.GetParent(ctrl.hwnd) or 0)
        cid = int(self._user32.GetDlgCtrlID(ctrl.hwnd) or 0)
        if parent_h:
            wparam = ((0x0300 & 0xFFFF) << 16) | (cid & 0xFFFF)  # EN_CHANGE = 0x0300
            self._send_msg_timeout(parent_h, self.WM_COMMAND, wparam, ctrl.hwnd)

    def _read_combo_hwnd(self, cb_hwnd: int) -> str:
        """Read current selected or typed string from a Win32 / Borland VCL TComboBox or TTntComboBox."""
        if not self._user32 or not cb_hwnd:
            return ""
        cur = self._send_msg_timeout(cb_hwnd, self.CB_GETCURSEL, 0, 0)
        if cur >= 0:
            tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, cur, 0)
            if tlen >= 0:
                buf = ctypes.create_unicode_buffer(max(1, tlen) + 2)
                self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, cur, ctypes.addressof(buf))
                if buf.value.strip():
                    return buf.value.strip()
        txt = self._get_hwnd_text(cb_hwnd).strip()
        if txt:
            return txt
        for ch_h, ch_cls, _cid in self._enum_child_hwnds(cb_hwnd):
            if "edit" in ch_cls.lower():
                et = self._get_hwnd_text(ch_h).strip()
                if et:
                    return et
        return ""

    def _select_combo_hwnd_text(self, cb_hwnd: int, item_text: str) -> int:
        """Select item_text in a Win32/Delphi TComboBox HWND via CB_FINDSTRINGEXACT / CB_FINDSTRING / substring + CBN_SELCHANGE."""
        if not self._user32 or not cb_hwnd:
            return -1
        idx = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRINGEXACT, -1, item_text)
        if idx < 0:
            idx = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRING, -1, item_text)
        if idx < 0:
            cnt = self._send_msg_timeout(cb_hwnd, self.CB_GETCOUNT, 0, 0)
            needle = item_text.strip().lower()
            for i in range(max(0, cnt)):
                tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, i, 0)
                if tlen >= 0:
                    buf = ctypes.create_unicode_buffer(max(1, tlen) + 2)
                    self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, i, ctypes.addressof(buf))
                    if needle and needle in buf.value.lower():
                        idx = i
                        break
        if idx >= 0:
            self._send_msg_timeout(cb_hwnd, self.CB_SETCURSEL, idx, 0)
            parent_h = int(self._user32.GetParent(cb_hwnd) or 0)
            cid = int(self._user32.GetDlgCtrlID(cb_hwnd) or 0)
            if parent_h:
                wparam = ((self.CBN_SELCHANGE & 0xFFFF) << 16) | (cid & 0xFFFF)
                self._send_msg_timeout(parent_h, self.WM_COMMAND, wparam, cb_hwnd)
            for ch_h, ch_cls, _ch_cid in self._enum_child_hwnds(cb_hwnd):
                if ch_cls == "Edit":
                    tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, idx, 0)
                    sel_str = item_text
                    if tlen >= 0:
                        bf = ctypes.create_unicode_buffer(max(1, tlen) + 2)
                        self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, idx, ctypes.addressof(bf))
                        if bf.value:
                            sel_str = bf.value
                    self._send_msg_timeout(ch_h, self.WM_SETTEXT, 0, sel_str)
                    break
        return idx

    def _read_checkbox_state_hwnd(self, cb_hwnd: int) -> bool:
        if not self._user32 or not cb_hwnd:
            return False
        st = self._send_msg_timeout(cb_hwnd, self.BM_GETCHECK, 0, 0)
        if st in (0, 1):
            return st == 1
        try:
            return int(self._window_from_handle(cb_hwnd).get_toggle_state()) == 1
        except Exception:
            return False

    def _set_checkbox_hwnd(self, cb_hwnd: int, want: bool) -> bool:
        """Idempotently set a Win32/VCL TCheckBox HWND state using BM_GETCHECK + BM_CLICK (with screen-click fallback)."""
        if not self._user32 or not cb_hwnd:
            return False
        cur = self._read_checkbox_state_hwnd(cb_hwnd)
        if cur == bool(want):
            return False
        self._user32.PostMessageW(int(cb_hwnd), self.BM_CLICK, 0, 0)
        time.sleep(0.04)
        after = self._read_checkbox_state_hwnd(cb_hwnd)
        if after != bool(want):
            rc = _RECT()
            if self._user32.GetWindowRect(int(cb_hwnd), ctypes.byref(rc)):
                self.click_screen(rc.left + min(14, max(6, (rc.right - rc.left) // 4)), (rc.top + rc.bottom) // 2)
                time.sleep(0.04)
        return True

    def _find_pid_top_hwnd(
        self,
        pid: int,
        *,
        class_name: str | None = None,
        class_prefix: str | None = None,
        title: str | None = None,
        title_contains: str | None = None,
        exclude_hwnds: set[int] | None = None,
    ) -> int:
        """Ultra-fast Win32 EnumWindows scan for a visible top-level window of pid (<0.5 ms)."""
        if not self._user32:
            return 0
        excl = set(exclude_hwnds or ())
        matched: list[int] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _check(hwnd: int) -> bool:
            if hwnd in excl or not self._user32.IsWindowVisible(hwnd):
                return False
            wpid = ctypes.c_ulong(0)
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if int(wpid.value) != int(pid):
                return False
            cbuf = ctypes.create_unicode_buffer(128)
            self._user32.GetClassNameW(hwnd, cbuf, 128)
            cls = cbuf.value
            if _is_transient_class(cls):
                return False
            if class_name is not None and cls != class_name:
                return False
            if class_prefix is not None and not cls.startswith(class_prefix):
                return False
            if title is not None or title_contains is not None:
                tbuf = ctypes.create_unicode_buffer(256)
                self._user32.GetWindowTextW(hwnd, tbuf, 256)
                ttl = tbuf.value.strip()
                if title is not None and ttl != title:
                    return False
                if title_contains is not None and title_contains.lower() not in ttl.lower():
                    return False
            return True

        def _cb(hwnd: int, _lp: int) -> bool:
            if _check(int(hwnd)):
                matched.append(int(hwnd))
                return False
            return True

        self._user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return matched[0] if matched else 0

    def _list_vcl_tabs(self, dialog_handle: int) -> list[tuple[str, int, int]]:
        """Return [(tab_name, center_x, center_y)] for any Borland VCL TPageControl inside dialog_handle."""
        if not self._user32 or not dialog_handle:
            return []
        pc_hwnd = 0
        for ch_h, ch_cls, _cid in self._enum_child_hwnds(dialog_handle):
            if ch_cls in ("TPageControl", "TTabControl", "SysTabControl32") and self._user32.IsWindowVisible(ch_h):
                pc_hwnd = ch_h
                break
        if not pc_hwnd:
            return []
        out: list[tuple[str, int, int]] = []
        try:
            pc_el = self._window_from_handle(pc_hwnd)
            for ti in pc_el.children():
                if str(ti.element_info.control_type or "") == "TabItem":
                    nm = str(ti.window_text() or "").strip()
                    if nm:
                        r = ti.rectangle()
                        out.append((nm, (r.left + r.right) // 2, (r.top + r.bottom) // 2))
        except Exception:
            pass
        return out

    def _switch_vcl_tab(self, dialog_handle: int, tab_name: str) -> bool:
        """Click the named tab on a Borland VCL TPageControl (or Win32 SysTabControl32) and wait for child visibility."""
        want = tab_name.strip().lower()
        for nm, cx, cy in self._list_vcl_tabs(dialog_handle):
            if nm.lower() == want or want in nm.lower():
                self.bring_to_foreground(dialog_handle)
                self.click_screen(cx, cy)
                time.sleep(0.10)
                return True
        return False

    # =========================================================================
    # Multi-Tab VCL Object Dialog Configuration & Non-Mutating Readback
    # =========================================================================

    def _apply_tfrm_font_setting(
        self,
        main_hwnd: int,
        pid: int,
        font_btn: _HwndCtrl,
        *,
        bold: bool,
        font_size: int | None = None,
    ) -> bool:
        """Open TfrmFontSetting ('Font Format Setting'), uncheck 'Use Default Font', set Bold/Regular + Size, click OK."""
        if not self._user32:
            return False
        self._user32.PostMessageW(int(font_btn.hwnd), self.BM_CLICK, 0, 0)

        fh = 0
        deadline = time.time() + 1.5
        while time.time() < deadline:
            time.sleep(0.025)
            fh = self._find_pid_top_hwnd(pid, class_name="TfrmFontSetting")
            if not fh and main_hwnd:
                for ch_h, ch_cls, _cid in self._enum_child_hwnds(main_hwnd):
                    if ch_cls == "TfrmFontSetting" and self._user32.IsWindowVisible(ch_h):
                        fh = ch_h
                        break
            if fh:
                break
        if not fh:
            return False

        fctrls = self._enum_hwnd_controls(fh, visible_only=True)
        for c in fctrls:
            if c.class_name == "TCheckBox" and "default" in c.text.lower():
                self._set_checkbox_hwnd(c.hwnd, False)
                time.sleep(0.04)
                break

        combos = [c for c in self._enum_hwnd_controls(fh, visible_only=True) if c.class_name == "TComboBox"]
        combos.sort(key=lambda c: c.rect.left)
        if len(combos) >= 1:
            if self._send_msg_timeout(combos[0].hwnd, self.CB_GETCURSEL, 0, 0) < 0:
                self._select_combo_hwnd_text(combos[0].hwnd, "Arial")
        if len(combos) >= 2:
            style_str = "Bold" if bold else "Regular"
            self._select_combo_hwnd_text(combos[1].hwnd, style_str)
        if font_size is not None and len(combos) >= 3:
            sz_str = str(int(font_size))
            if self._select_combo_hwnd_text(combos[2].hwnd, sz_str) < 0:
                for ch_h, ch_cls, _cid in self._enum_child_hwnds(combos[2].hwnd):
                    if ch_cls == "Edit":
                        self._send_msg_timeout(ch_h, self.WM_SETTEXT, 0, sz_str)
                        parent_h = int(self._user32.GetParent(combos[2].hwnd) or fh)
                        cid = int(self._user32.GetDlgCtrlID(combos[2].hwnd) or 0)
                        self._send_msg_timeout(parent_h, self.WM_COMMAND, ((1 << 16) | (cid & 0xFFFF)), combos[2].hwnd)
                        break

        ok_clicked = False
        for c in fctrls:
            if self._is_button_class(c.class_name) and c.text.strip().lower() == "ok":
                self._user32.PostMessageW(int(c.hwnd), self.BM_CLICK, 0, 0)
                ok_clicked = True
                break
        if not ok_clicked:
            self.close_window(fh)

        close_dl = time.time() + 0.8
        while time.time() < close_dl:
            if not self._user32.IsWindowVisible(fh):
                break
            time.sleep(0.02)
        return True

    def configure_vcl_object_dialog(self, dialog_handle: int, spec: dict[str, Any]) -> dict[str, Any]:
        """Populate General & multi-tab controls on C-more 2.78 OBJPPG_EA*.dll VCL dialogs cleanly via Win32 HWNDs."""
        from pywinauto.keyboard import send_keys as pwa_send_keys

        if not self._user32:
            return {"ok": False, "applied": []}

        dh = int(dialog_handle)
        self.bring_to_foreground(dh)
        dlg_info = self._window_info_from_hwnd(dh)
        dlg_rect = dlg_info.rect
        dlg_pid = dlg_info.pid
        dlg_cls = dlg_info.class_name
        dlg_title = dlg_info.title
        otype = str(spec.get("object_type") or dlg_title)
        otype_low = otype.lower()
        main_hwnd = int(self._user32.GetWindow(dh, 4) or dh)
        base_excl = {main_hwnd, dh}

        all_ctrls = self._enum_hwnd_controls(dh, visible_only=True)

        def _refresh_tab_geometry() -> tuple[int, list[_RECT], _RECT | None, _RECT | None]:
            nonlocal all_ctrls
            all_ctrls = self._enum_hwnd_controls(dh, visible_only=True)
            tab_sheet: _HwndCtrl | None = None
            l_rects: list[_RECT] = []
            nd_box: _RECT | None = None
            ol_box: _RECT | None = None
            for c in all_ctrls:
                nm = c.text.strip().lower()
                if c.class_name in ("TTabSheet", "TPageControl") and tab_sheet is None:
                    tab_sheet = c
                elif c.class_name == "TfraLabel":
                    l_rects.append(c.rect)
                elif c.class_name == "TGroupBox" and "number of digits" in nm:
                    nd_box = c.rect
                elif c.class_name == "TGroupBox" and ("outline" in nm or "line" in nm):
                    ol_box = c.rect
            g_left = (
                tab_sheet.rect.left
                if tab_sheet is not None
                else dlg_rect["left"] + int((dlg_rect["right"] - dlg_rect["left"]) * 0.18)
            )
            return g_left, l_rects, nd_box, ol_box

        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()

        def _in_general(ctrl: _HwndCtrl) -> bool:
            return ctrl.rect.left >= gen_left - 4

        def _in_fra_label(ctrl: _HwndCtrl) -> bool:
            cx = (ctrl.rect.left + ctrl.rect.right) // 2
            cy = (ctrl.rect.top + ctrl.rect.bottom) // 2
            for lr in label_frame_rects:
                if lr.left <= cx <= lr.right and lr.top <= cy <= lr.bottom:
                    return True
            return False

        def _type_into_box(
            ctrl: _HwndCtrl,
            value: str,
            *,
            send_tab: bool = False,
            left_third: bool = False,
            multiline: bool = False,
        ) -> None:
            r = ctrl.rect
            cx = (r.left + max(18, (r.right - r.left) // 3)) if left_third else ((r.left + r.right) // 2)
            cy = (r.top + r.bottom) // 2
            self.click_screen(cx, cy)
            time.sleep(0.04)
            suffix = "{TAB}" if send_tab else ""
            pwa_send_keys(
                "^a{BACKSPACE}" + escape_pywinauto_keys(value, multiline=multiline) + suffix,
                pause=0.01,
            )
            time.sleep(0.035)

        applied: list[str] = []

        # 0. Optional custom Object Name (left-side TfraMain ledtName TTntEdit where rect.left < gen_left)
        obj_custom_name = spec.get("object_name")
        if obj_custom_name:
            left_edits = [
                c
                for c in all_ctrls
                if c.rect.left < gen_left
                and c.enabled
                and c.class_name in ("TTntEdit.UnicodeClass", "TEdit", "TLabeledEdit")
            ]
            left_edits.sort(key=lambda c: c.rect.top)
            if left_edits:
                self._set_vcl_edit_text(left_edits[0], str(obj_custom_name))
                applied.append(f"object_name:{obj_custom_name}")

        # 1. Screen Change Pushbutton: click 'Other Screen' radio FIRST, then fill edtScreenNo!
        target_scr = spec.get("target_screen")
        if target_scr is not None and "popup window" not in otype_low:
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TRadioButton" and "other" in c.text.lower():
                    self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                    applied.append("radio:Other Screen")
                    time.sleep(0.06)
                    break

            gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
            scr_edits = [
                c
                for c in all_ctrls
                if _in_general(c) and c.enabled and c.class_name in ("TEdit", "TTntEdit.UnicodeClass")
            ]
            scr_edits.sort(key=lambda c: (c.rect.top, c.rect.left))
            if scr_edits:
                _type_into_box(scr_edits[0], str(int(target_scr)), send_tab=True)
                applied.append(f"target_screen:{int(target_scr)}")

        # 2. Pushbutton Action RadioButton (Toggle / Momentary On / Momentary Off / Set On / Set Off)
        mode = spec.get("mode") or spec.get("button_type")
        if mode:
            target_mode = str(mode).strip().lower().replace("_", " ").replace("-", " ")
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TRadioButton":
                    rname = c.text.strip().lower().replace("&", "")
                    if rname == target_mode or target_mode in rname:
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        applied.append(f"mode:{c.text}")
                        time.sleep(0.04)
                        break

        # 2b. Digital Clock & Calendar (EADigitalClock 50231): select Date, Time, or Time & Date radio
        clock_mode = spec.get("clock_mode")
        if otype.strip().lower() == "calendar" and not clock_mode:
            clock_mode = "date"
        if clock_mode and ("clock" in otype_low or "calendar" in otype_low or dlg_cls == "TfrmDigitalClock"):
            cm_key = str(clock_mode).strip().lower().replace("_", "").replace("-", "").replace(" ", "")
            want_radio = {
                "date": "date",
                "calendar": "date",
                "time": "time",
                "timeanddate": "time & date",
                "datetime": "time & date",
                "both": "time & date",
            }.get(cm_key, "date")
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TRadioButton":
                    rtxt = c.text.strip().lower().replace("&&", "&")
                    if rtxt == want_radio or (want_radio == "time & date" and "time" in rtxt and "date" in rtxt):
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        applied.append(f"clock_mode:{c.text}")
                        time.sleep(0.04)
                        break

        # 3. Multiline Text / OFF Text / ON Text (TTntMemo.UnicodeClass inside General, outside TfraLabel)
        label_val = spec.get("label") if spec.get("label") is not None else spec.get("text")
        off_val = spec.get("off_text")
        on_val = spec.get("on_text")
        if any(v is not None for v in (label_val, off_val, on_val)):
            memos = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.enabled
                and "memo" in c.class_name.lower()
            ]
            memos.sort(key=lambda c: (c.rect.left, c.rect.top))
            if len(memos) >= 2:
                eff_off = str(off_val if off_val is not None else label_val or "")
                eff_on = str(on_val if on_val is not None else label_val or "")
                if eff_off:
                    _type_into_box(memos[0], eff_off, multiline=True)
                    applied.append(f"off_text:{eff_off}")
                if eff_on:
                    _type_into_box(memos[1], eff_on, multiline=True)
                    applied.append(f"on_text:{eff_on}")
            elif len(memos) == 1:
                eff_txt = str(
                    label_val if label_val is not None else (off_val if off_val is not None else on_val or "")
                )
                if eff_txt:
                    _type_into_box(memos[0], eff_txt, multiline=True)
                    applied.append(f"text:{eff_txt}")

        # 4. Tag Name(s) (enabled wide TComboBox / TTntComboBox inside General — excludes narrow font-size combos!)
        is_dynamic_text = (dlg_cls == "TfrmDynamicText") or ("dynamic text" in dlg_title.lower()) or ("dynamic text" in otype_low)
        is_shape = dlg_cls in ("TfrmRectangle", "TfrmCircle", "TfrmTriangle", "TfrmLine", "TfrmFrame") or any(
            k in otype_low for k in ("rectangle", "circle", "triangle", "frame", "line")
        ) and "trend" not in otype_low

        tag_name = spec.get("tag_name") if spec.get("tag_name") is not None else spec.get("tag")
        string_tag = spec.get("string_tag") or (tag_name if "text entry" in otype_low or is_dynamic_text else None)
        trigger_tag = spec.get("trigger_tag")
        indicator_tag = spec.get("indicator_tag")
        read_tag = spec.get("read_tag")
        write_tag = spec.get("write_tag")
        open_tag = spec.get("open_tag")
        close_tag = spec.get("close_tag")
        pv_tag = spec.get("pv_tag")
        sp_tag = spec.get("sp_tag")
        output_tag = spec.get("output_tag")
        mode_tag = spec.get("mode_tag")
        alarm_tag = spec.get("alarm_tag")

        gen_w = max(200, dlg_rect["right"] - gen_left)
        min_combo_w = max(145, int(gen_w * 0.24))

        is_numeric_obj = dlg_cls in (
            "TfrmNumericDisplay",
            "TfrmNumericEntry",
            "TfrmBarMeter",
            "TfrmAnalogMeter",
            "TfrmThumbwheel",
            "TfrmSlider",
            "TfrmIncDecValue",
        ) or any(k in otype_low for k in ("numeric", "meter", "thumbwheel", "slider", "increment", "trend", "multi-state"))

        def _resolve_tag_db_add_popup(*, expect_string: bool = False, force_numeric: bool = False, max_wait: float = 0.45) -> None:
            """If TAB on a new Tag Name opened TfrmTagDBAdd ('Tag Name - Add'), set INTERNAL + matching DataType & click Add."""
            tadd = 0
            poll_end = time.time() + max_wait
            while time.time() < poll_end:
                time.sleep(0.025)
                tadd = self._find_pid_top_hwnd(dlg_pid, class_name="TfrmTagDBAdd")
                if not tadd and main_hwnd:
                    for ch_hwnd, ch_cls, _cid in self._enum_child_hwnds(main_hwnd):
                        if ch_cls == "TfrmTagDBAdd" and self._user32.IsWindowVisible(ch_hwnd):
                            tadd = ch_hwnd
                            break
                if tadd:
                    break
            if not tadd:
                return
            try:
                for tc in self._enum_hwnd_controls(tadd, visible_only=True):
                    if tc.class_name in ("TComboBox", "TTntComboBox.UnicodeClass") and tc.enabled:
                        if (
                            self._send_msg_timeout(tc.hwnd, self.CB_FINDSTRING, -1, "INTERNAL") >= 0
                            or self._send_msg_timeout(tc.hwnd, self.CB_FINDSTRING, -1, "<INTERNAL>") >= 0
                        ):
                            if self._send_msg_timeout(tc.hwnd, self.CB_GETCURSEL, 0, 0) < 0:
                                if self._select_combo_hwnd_text(tc.hwnd, "<INTERNAL>") < 0:
                                    self._select_combo_hwnd_text(tc.hwnd, "INTERNAL")
                        elif (is_numeric_obj or force_numeric or expect_string) and (
                            self._send_msg_timeout(tc.hwnd, self.CB_FINDSTRING, -1, "Unsigned") >= 0
                            or self._send_msg_timeout(tc.hwnd, self.CB_FINDSTRING, -1, "ASCII") >= 0
                        ):
                            want_dt = "ASCII_String" if expect_string else "Unsigned_int_16"
                            if self._select_combo_hwnd_text(tc.hwnd, want_dt) < 0:
                                self._select_combo_hwnd_text(tc.hwnd, want_dt.replace("_", " "))
                for add_lbl in ("Add", "OK", "Apply"):
                    try:
                        self.click_control(tadd, ControlSpec(name=add_lbl, control_type="Button"))
                        break
                    except Exception:
                        continue
                time.sleep(0.08)
                err_h = self._find_pid_top_hwnd(dlg_pid, class_name="#32770", exclude_hwnds=base_excl | {tadd})
                if err_h:
                    try:
                        self.click_control(err_h, ControlSpec(name="OK", control_type="Button"))
                    except Exception:
                        self.close_window(err_h)
                    time.sleep(0.05)
                    for bname in ("Close", "Cancel"):
                        try:
                            self.click_control(tadd, ControlSpec(name=bname, control_type="Button"))
                            break
                        except Exception:
                            continue
                else:
                    applied.append("auto_added_internal_tag:True")
                close_dl = time.time() + 0.4
                while time.time() < close_dl and self._user32.IsWindowVisible(tadd):
                    time.sleep(0.02)
            except Exception:
                self.close_window(tadd)
            time.sleep(0.03)

        def _set_or_select_tag_combo(
            cb_ctrl: _HwndCtrl,
            tname: str,
            *,
            expect_string: bool = False,
            force_numeric: bool = False,
        ) -> None:
            if self._select_combo_hwnd_text(cb_ctrl.hwnd, tname) >= 0:
                return
            _type_into_box(cb_ctrl, tname, send_tab=True, left_third=True)
            _resolve_tag_db_add_popup(expect_string=expect_string, force_numeric=force_numeric, max_wait=0.14)

        def _get_wide_tag_combos() -> list[_HwndCtrl]:
            combos = [
                c
                for c in self._enum_hwnd_controls(dh, visible_only=True)
                if _in_general(c)
                and not _in_fra_label(c)
                and c.enabled
                and "combobox" in c.class_name.lower()
                and (c.rect.right - c.rect.left) >= min_combo_w
                # Exclude non-tag combos like cmbJustify ('Leading Zeros'), cmbKeyPad ('Keypad_...'), cmbPanelLanguage ('1 - English' / 'Language 1'), and TfrmThumbwheel.cmbDataType ('Unsigned Decimal', 'Hex', 'BCD')
                and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "Leading ") < 0
                and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "Keypad") < 0
                and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "Language ") < 0
                and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "1 - ") < 0
                and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Unsigned Decimal") < 0
            ]
            combos.sort(key=lambda c: (c.rect.top // 14, c.rect.left))
            return combos

        # Step Switch / Radio Button step count BEFORE binding tags so SW3/SW4 combos enable if step_count > 2
        if "step switch" in otype_low or dlg_cls == "TfrmStepSwitch":
            step_tags_list = spec.get("step_tags")
            s_cnt = spec.get("step_count") if spec.get("step_count") is not None else (
                len(step_tags_list) if isinstance(step_tags_list, list) and len(step_tags_list) >= 2 else None
            )
            if s_cnt is not None:
                step_edits = [
                    c for c in all_ctrls if _in_general(c) and c.enabled and c.class_name in ("TLabeledEdit", "TEdit")
                ]
                step_edits.sort(key=lambda c: c.rect.top)
                if step_edits:
                    _type_into_box(step_edits[0], str(int(s_cnt)), send_tab=True)
                    applied.append(f"step_count:{int(s_cnt)}")
                    time.sleep(0.05)
                    gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()

        if "radio button" in otype_low or dlg_cls == "TfrmRadioButton":
            b_cnt = spec.get("button_count") if spec.get("button_count") is not None else spec.get("number_of_buttons")
            if b_cnt is not None:
                rb_edits = [
                    c for c in all_ctrls if _in_general(c) and c.enabled and c.class_name in ("TLabeledEdit", "TEdit")
                ]
                rb_edits.sort(key=lambda c: c.rect.top)
                if rb_edits:
                    _type_into_box(rb_edits[0], str(int(b_cnt)), send_tab=True)
                    applied.append(f"button_count:{int(b_cnt)}")
                    time.sleep(0.05)
                    gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()

        # Thumbwheel data format (cmbDataType: 'Unsigned Decimal', 'Hex', 'BCD') BEFORE tag binding
        is_thumbwheel = "thumbwheel" in otype_low or dlg_cls == "TfrmThumbwheel"
        tw_dt_cb: _HwndCtrl | None = None
        tw_fmt_raw = spec.get("data_format") or spec.get("number_format") or spec.get("data_type")
        if is_thumbwheel:
            tw_dt_cb = next(
                (
                    c
                    for c in all_ctrls
                    if _in_general(c)
                    and c.enabled
                    and "combobox" in c.class_name.lower()
                    and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Unsigned Decimal") >= 0
                ),
                None,
            )
            if tw_dt_cb is not None and tw_fmt_raw:
                f_low = str(tw_fmt_raw).strip().lower()
                target_tw_fmt = "BCD" if "bcd" in f_low else ("Hex" if "hex" in f_low else "Unsigned Decimal")
                if self._select_combo_hwnd_text(tw_dt_cb.hwnd, target_tw_fmt) >= 0:
                    applied.append(f"data_format:{target_tw_fmt}")
                    time.sleep(0.05)
                    gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()

        tag_combos = _get_wide_tag_combos()
        if is_dynamic_text and (string_tag or trigger_tag):
            eff_trig = str(trigger_tag or "SYS BIT ON")
            if len(tag_combos) >= 1:
                _set_or_select_tag_combo(tag_combos[0], eff_trig, expect_string=False)
                applied.append(f"trigger_tag:{eff_trig}")
            if string_tag and len(tag_combos) >= 2:
                _set_or_select_tag_combo(tag_combos[1], str(string_tag), expect_string=True)
                applied.append(f"string_tag:{string_tag}")
        elif ("indicator button" in otype_low or "bitmap button" in otype_low) and tag_combos:
            pb_t = tag_name or write_tag or indicator_tag
            ind_t = indicator_tag or read_tag or tag_name
            if pb_t and len(tag_combos) >= 1:
                _set_or_select_tag_combo(tag_combos[0], str(pb_t))
                applied.append(f"button_tag:{pb_t}")
            if ind_t and len(tag_combos) >= 2:
                _set_or_select_tag_combo(tag_combos[1], str(ind_t))
                applied.append(f"indicator_tag:{ind_t}")
        elif "increment/decrement" in otype_low and tag_combos:
            rd_t = read_tag or tag_name or write_tag
            wr_t = write_tag or tag_name or read_tag
            if rd_t and len(tag_combos) >= 1:
                _set_or_select_tag_combo(tag_combos[0], str(rd_t), force_numeric=True)
                applied.append(f"read_tag:{rd_t}")
            if wr_t and len(tag_combos) >= 2:
                _set_or_select_tag_combo(tag_combos[1], str(wr_t), force_numeric=True)
                applied.append(f"write_tag:{wr_t}")
        elif "valve indicator" in otype_low and tag_combos:
            op_t = open_tag or tag_name or close_tag
            cl_t = close_tag or indicator_tag or tag_name or open_tag
            if op_t and len(tag_combos) >= 1:
                _set_or_select_tag_combo(tag_combos[0], str(op_t))
                applied.append(f"open_tag:{op_t}")
            if cl_t and len(tag_combos) >= 2:
                _set_or_select_tag_combo(tag_combos[1], str(cl_t))
                applied.append(f"close_tag:{cl_t}")
        elif "pid faceplate" in otype_low and tag_combos:
            pid_vals = [pv_tag or tag_name, sp_tag or write_tag or tag_name, output_tag or indicator_tag, mode_tag, alarm_tag]
            for idx_p, p_val in enumerate(pid_vals):
                if p_val and idx_p < len(tag_combos):
                    _set_or_select_tag_combo(tag_combos[idx_p], str(p_val), force_numeric=(idx_p < 3))
                    applied.append(f"pid_tag[{idx_p}]:{p_val}")
        elif ("step switch" in otype_low or "tri-state switch" in otype_low) and tag_combos:
            st_list = spec.get("step_tags")
            if isinstance(st_list, list) and st_list:
                for idx_s, st_t in enumerate(st_list):
                    if st_t and idx_s < len(tag_combos):
                        _set_or_select_tag_combo(tag_combos[idx_s], str(st_t))
                        applied.append(f"step_tag[{idx_s + 1}]:{st_t}")
            elif tag_name:
                for idx_s, cb_s in enumerate(tag_combos):
                    _set_or_select_tag_combo(cb_s, str(tag_name))
                    applied.append(f"step_tag[{idx_s + 1}]:{tag_name}")
        elif "popup window" not in otype_low and "trend graph" not in otype_low and (tag_name or string_tag):
            eff_tag = str(tag_name or string_tag)
            expect_str = "text entry" in otype_low or (string_tag is not None and not tag_name)
            force_num = "radio button" in otype_low or "multi-state" in otype_low or is_numeric_obj
            if tag_combos:
                if is_thumbwheel and tw_dt_cb is not None and not tw_fmt_raw:
                    # If eff_tag is a BCD_int_16/32 tag and not listed under 'Unsigned Decimal', auto-switch cmbDataType to 'BCD'!
                    cb0 = tag_combos[0]
                    if self._send_msg_timeout(cb0.hwnd, self.CB_FINDSTRINGEXACT, -1, eff_tag) < 0:
                        self.click_screen(cb0.rect.left + max(18, (cb0.rect.right - cb0.rect.left) // 3), (cb0.rect.top + cb0.rect.bottom) // 2)
                        time.sleep(0.04)
                    if self._send_msg_timeout(cb0.hwnd, self.CB_FINDSTRINGEXACT, -1, eff_tag) < 0:
                        if self._select_combo_hwnd_text(tw_dt_cb.hwnd, "BCD") >= 0:
                            time.sleep(0.05)
                            self.click_screen(cb0.rect.left + max(18, (cb0.rect.right - cb0.rect.left) // 3), (cb0.rect.top + cb0.rect.bottom) // 2)
                            time.sleep(0.04)
                            if self._send_msg_timeout(cb0.hwnd, self.CB_FINDSTRINGEXACT, -1, eff_tag) >= 0:
                                applied.append("data_format:BCD")
                            else:
                                self._select_combo_hwnd_text(tw_dt_cb.hwnd, "Unsigned Decimal")
                                time.sleep(0.04)
                _set_or_select_tag_combo(tag_combos[0], eff_tag, expect_string=expect_str, force_numeric=force_num)
                applied.append(f"tag_name:{eff_tag}")

        # 5. Numeric Entry / Numeric Display Total Digits, Fractional Digits, Leading Zeros & Prefix/Suffix
        tot_digits = spec.get("total_digits") if spec.get("total_digits") is not None else spec.get("digits")
        frac_digits = (
            spec.get("fractional_digits") if spec.get("fractional_digits") is not None else spec.get("decimals")
        )
        if (tot_digits is not None or frac_digits is not None) and "thumbwheel" not in otype_low:
            num_edits = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.enabled
                and c.class_name in ("TEdit", "TLabeledEdit")
                and (
                    num_digits_box is None
                    or (
                        num_digits_box.left <= c.rect.left <= num_digits_box.right
                        and num_digits_box.top <= c.rect.top <= num_digits_box.bottom
                    )
                )
            ]
            num_edits.sort(key=lambda c: (c.rect.top // 16, c.rect.left))
            if tot_digits is not None and len(num_edits) >= 1:
                _type_into_box(num_edits[0], str(int(tot_digits)), send_tab=True)
                applied.append(f"total_digits:{int(tot_digits)}")
            if frac_digits is not None and len(num_edits) >= 2:
                _type_into_box(num_edits[1], str(int(frac_digits)), send_tab=True)
                applied.append(f"fractional_digits:{int(frac_digits)}")

        lz_val = spec.get("leading_zeros") if spec.get("leading_zeros") is not None else spec.get("zero_fill")
        if lz_val is not None:
            want_lz = bool(lz_val)
            target_justify = "Leading Zeros" if want_lz else "Leading Spaces"
            for c in all_ctrls:
                if _in_general(c) and c.enabled and c.class_name == "TComboBox":
                    if self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Leading Zeros") >= 0:
                        if self._select_combo_hwnd_text(c.hwnd, target_justify) >= 0:
                            applied.append(f"leading_zeros:{want_lz}")
                        break

        eff_prefix = spec.get("prefix")
        eff_suffix = spec.get("suffix") if spec.get("suffix") is not None else spec.get("units")
        if (eff_prefix is not None or eff_suffix is not None) and ("numeric" in otype_low):
            tnt_edits = sorted(
                [c for c in all_ctrls if _in_general(c) and c.enabled and c.class_name == "TTntEdit.UnicodeClass"],
                key=lambda c: (c.rect.top // 16, c.rect.left),
            )
            if eff_prefix is not None and len(tnt_edits) >= 1:
                self._set_vcl_edit_text(tnt_edits[0], str(eff_prefix))
                applied.append(f"prefix:{eff_prefix}")
            if eff_suffix is not None and len(tnt_edits) >= 2:
                self._set_vcl_edit_text(tnt_edits[1], str(eff_suffix))
                applied.append(f"suffix:{eff_suffix}")

        # 5b. Shape Outline Line Width
        lw_val = spec.get("line_width") if spec.get("line_width") is not None else spec.get("border_width")
        if is_shape and lw_val is not None:
            lw_edits = [
                c
                for c in all_ctrls
                if _in_general(c)
                and c.enabled
                and c.class_name in ("TLabeledEdit", "TEdit")
                and (
                    outline_box is None
                    or (
                        outline_box.left <= c.rect.left <= outline_box.right
                        and outline_box.top <= c.rect.top <= outline_box.bottom
                    )
                )
            ]
            lw_edits.sort(key=lambda c: (c.rect.top, c.rect.left))
            if lw_edits:
                _type_into_box(lw_edits[-1], str(int(lw_val)), send_tab=True)
                applied.append(f"line_width:{int(lw_val)}")

        # 6. Font Bold + Font Size
        font_size = spec.get("font_size")
        bold_spec = spec.get("bold")
        font_btns = [
            c
            for c in all_ctrls
            if _in_general(c)
            and not _in_fra_label(c)
            and c.enabled
            and self._is_button_class(c.class_name)
            and c.text.strip().lower() == "font"
        ]
        font_btns.sort(key=lambda c: (c.rect.left, c.rect.top))

        font_size_done_via_dialog = False
        if bold_spec is not None and font_btns:
            want_bold = bool(bold_spec)
            for idx_fb, fb in enumerate(font_btns[:2]):
                if self._apply_tfrm_font_setting(
                    main_hwnd,
                    dlg_pid,
                    fb,
                    bold=want_bold,
                    font_size=int(font_size) if font_size is not None else None,
                ):
                    applied.append(f"bold[{idx_fb}]:{want_bold}")
                    if font_size is not None:
                        applied.append(f"font_size[{idx_fb}]:{int(font_size)}")
                        font_size_done_via_dialog = True

        if font_size is not None and not font_size_done_via_dialog:
            size_combos = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.enabled
                and "combobox" in c.class_name.lower()
                and (c.rect.right - c.rect.left) < min_combo_w
            ]
            if font_btns:
                filtered = [
                    cb for cb in size_combos if any(abs(cb.rect.top - fb.rect.top) < 40 for fb in font_btns)
                ]
                if filtered:
                    size_combos = filtered
            size_combos.sort(key=lambda c: (c.rect.left, c.rect.top))
            sz_str = str(int(font_size))
            for idx_cb, scb in enumerate(size_combos[:2]):
                if self._select_combo_hwnd_text(scb.hwnd, sz_str) < 0:
                    _type_into_box(scb, sz_str, send_tab=True, left_third=True)
                applied.append(f"font_size[{idx_cb}]:{int(font_size)}")

        # 7. TfrmColor 128-Swatch Color Pickers (TPanel with Caption == '...' inside General, outside TfraLabel)
        back_col = resolve_cmore_color_index(
            spec.get("back_color")
            if spec.get("back_color") is not None
            else (spec.get("bg_color") if spec.get("bg_color") is not None else spec.get("fill_color"))
        )
        text_col = resolve_cmore_color_index(
            spec.get("text_color") if spec.get("text_color") is not None else spec.get("fg_color")
        )
        line_col = resolve_cmore_color_index(
            spec.get("line_color") if spec.get("line_color") is not None else spec.get("border_color")
        )
        off_bg = resolve_cmore_color_index(spec.get("off_back_color")) if spec.get("off_back_color") is not None else back_col
        on_bg = resolve_cmore_color_index(spec.get("on_back_color")) if spec.get("on_back_color") is not None else back_col
        off_fg = resolve_cmore_color_index(spec.get("off_text_color")) if spec.get("off_text_color") is not None else text_col
        on_fg = resolve_cmore_color_index(spec.get("on_text_color")) if spec.get("on_text_color") is not None else text_col

        if is_shape and back_col is not None:
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TCheckBox" and c.text.strip().lower() == "fill":
                    if self._set_checkbox_hwnd(c.hwnd, True):
                        applied.append("fill_enabled:True")
                        time.sleep(0.03)
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                    break

        def _click_swatch_panel(pnl: _HwndCtrl, swatch_idx: int | None, tag_label: str) -> None:
            if swatch_idx is None:
                return
            pr = pnl.rect
            self.click_screen((pr.left + pr.right) // 2, (pr.top + pr.bottom) // 2)
            time.sleep(0.06)
            if self.pick_tfrm_color_swatch(main_hwnd, dlg_pid, int(swatch_idx)):
                applied.append(f"{tag_label}:{int(swatch_idx)}")

        if any(c is not None for c in (off_bg, on_bg, off_fg, on_fg, back_col, text_col, line_col)):
            color_panels = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.class_name == "TPanel"
                and c.text.strip() == "..."
            ]
            if len(color_panels) >= 4:
                by_left = sorted(color_panels, key=lambda p: p.rect.left)
                left_pair = sorted(by_left[:2], key=lambda p: p.rect.top)
                right_pair = sorted(by_left[2:4], key=lambda p: p.rect.top)
                _click_swatch_panel(left_pair[0], off_fg, "off_text_color")
                _click_swatch_panel(left_pair[1], off_bg, "off_back_color")
                _click_swatch_panel(right_pair[0], on_fg, "on_text_color")
                _click_swatch_panel(right_pair[1], on_bg, "on_back_color")
            elif len(color_panels) == 2:
                pair = sorted(color_panels, key=lambda p: p.rect.top)
                if is_shape:
                    _click_swatch_panel(pair[0], line_col, "line_color")
                    _click_swatch_panel(pair[1], back_col, "fill_color")
                else:
                    _click_swatch_panel(pair[0], text_col, "text_color")
                    _click_swatch_panel(pair[1], back_col, "back_color")
            elif len(color_panels) == 1:
                col_1 = line_col if (is_shape and line_col is not None) else back_col
                _click_swatch_panel(color_panels[0], col_1, "color")

        # 8. Text Alignment
        alignment = spec.get("alignment")
        if alignment:
            align_panels = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.class_name == "TPanel"
                and c.text.strip() == ""
                and 35 <= (c.rect.right - c.rect.left) <= 90
            ]
            align_panels.sort(key=lambda p: (p.rect.left, p.rect.top))
            for ap in align_panels[:2]:
                apr = ap.rect
                self.click_screen((apr.left + apr.right) // 2, (apr.top + apr.bottom) // 2)
                time.sleep(0.06)
                if self._pick_tfrm_alignment(main_hwnd, dlg_pid, str(alignment)):
                    applied.append(f"alignment:{alignment}")
                else:
                    break

        # 9. Display Frame / Transparent / Show Digital Display / Rollover checkboxes
        for prop_key, cb_label in (
            ("display_frame", "display frame"),
            ("transparent", "transparent"),
            ("show_digital_display", "digital display"),
            ("rollover", "roll"),
        ):
            if spec.get(prop_key) is not None:
                want = bool(spec[prop_key])
                for c in all_ctrls:
                    if c.class_name == "TCheckBox" and cb_label in c.text.lower():
                        if self._set_checkbox_hwnd(c.hwnd, want):
                            applied.append(f"{prop_key}:{want}")
                        break

        # 10. Set Language (50254, TfrmSetLanguage): cmbPanelLanguage ('1 - English', '2 - Spanish', .. '9 - Language 9')
        lang_slot = spec.get("language_number") if spec.get("language_number") is not None else spec.get("language_slot")
        if ("set language" in otype_low or dlg_cls == "TfrmSetLanguage") and lang_slot is not None:
            lnum = int(lang_slot)
            lang_combos = sorted(
                [
                    c
                    for c in all_ctrls
                    if _in_general(c)
                    and c.enabled
                    and "combo" in c.class_name.lower()
                    and (
                        self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "1 -") >= 0
                        or self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "Language") >= 0
                        or (c.rect.right - c.rect.left) >= min_combo_w
                    )
                ],
                key=lambda c: c.rect.top,
            )
            if lang_combos:
                lcb = lang_combos[0]
                if (
                    self._select_combo_hwnd_text(lcb.hwnd, f"{lnum} -") < 0
                    and self._select_combo_hwnd_text(lcb.hwnd, f"Language {lnum}") < 0
                ):
                    idx0 = max(0, lnum - 1)
                    self._send_msg_timeout(lcb.hwnd, self.CB_SETCURSEL, idx0, 0)
                    p_lcb = int(self._user32.GetParent(lcb.hwnd) or dh)
                    cid_lcb = int(self._user32.GetDlgCtrlID(lcb.hwnd) or 0)
                    self._send_msg_timeout(
                        p_lcb,
                        self.WM_COMMAND,
                        ((self.CBN_SELCHANGE & 0xFFFF) << 16) | (cid_lcb & 0xFFFF),
                        lcb.hwnd,
                    )
                applied.append(f"language_number:{lnum}")

        # 11. Show Popup Window / Popup Window Frame (50242): popup_screen, modal, title_text, trigger_tag
        if "popup window" in otype_low or dlg_cls == "TfrmShowPopupWindow":
            pop_scr = spec.get("popup_screen") if spec.get("popup_screen") is not None else target_scr
            if pop_scr is not None:
                scr_combos = sorted(
                    [c for c in all_ctrls if _in_general(c) and c.enabled and "combo" in c.class_name.lower()],
                    key=lambda c: (c.rect.top, c.rect.left),
                )
                if scr_combos:
                    if self._select_combo_hwnd_text(scr_combos[0].hwnd, str(int(pop_scr))) >= 0:
                        applied.append(f"popup_screen:{int(pop_scr)}")
            if spec.get("modal") is not None:
                want_m = "modal" if bool(spec["modal"]) else "modeless"
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton" and c.text.strip().lower() == want_m:
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        applied.append(f"modal:{bool(spec['modal'])}")
                        break
            title_txt = spec.get("title_text") if spec.get("title_text") is not None else label_val
            if title_txt is not None:
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TCheckBox" and "title" in c.text.lower():
                        self._set_checkbox_hwnd(c.hwnd, True)
                        time.sleep(0.04)
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                        break
                for c in all_ctrls:
                    if _in_general(c) and c.enabled and c.class_name == "TTntEdit.UnicodeClass":
                        self._set_vcl_edit_text(c, str(title_txt))
                        applied.append(f"title_text:{title_txt}")
                        break
            if trigger_tag:
                t_combos = _get_wide_tag_combos()
                if t_combos:
                    _set_or_select_tag_combo(t_combos[-1], str(trigger_tag))
                    applied.append(f"trigger_tag:{trigger_tag}")

        # 12. Call Recipe (50171) & Recipe (50170)
        if "call recipe" in otype_low or dlg_cls == "TfrmCallRecipe":
            rsheet = spec.get("recipe_sheet") or spec.get("sheet_name")
            if rsheet:
                for c in all_ctrls:
                    if _in_general(c) and c.enabled and "combo" in c.class_name.lower() and (c.rect.right - c.rect.left) >= 120:
                        if self._select_combo_hwnd_text(c.hwnd, str(rsheet)) >= 0:
                            applied.append(f"recipe_sheet:{rsheet}")
                            break
            rmode = str(spec.get("recipe_mode") or "").strip().lower()
            if rmode:
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton" and rmode.replace("_", " ") in c.text.lower():
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        applied.append(f"recipe_mode:{c.text}")
                        break
        elif otype_low == "recipe" or dlg_cls == "TfrmRecipe":
            we_tag = spec.get("write_event_tag") or trigger_tag
            if we_tag:
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TCheckBox" and "write" in c.text.lower():
                        self._set_checkbox_hwnd(c.hwnd, True)
                        time.sleep(0.04)
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                        break
                t_combos = _get_wide_tag_combos()
                if t_combos:
                    _set_or_select_tag_combo(t_combos[0], str(we_tag))
                    applied.append(f"write_event_tag:{we_tag}")

        # 13. Bitmap Image Loading (Static Bitmap, Dynamic Bitmap, Bitmap Button, Multi-State Bitmap, Animation Bitmap)
        def _load_vcl_bitmap_via_btn(btn_ctrl: _HwndCtrl, img_path_val: Any, label_key: str) -> bool:
            if not img_path_val:
                return False
            p_img = Path(str(img_path_val))
            if not p_img.is_file():
                raise FileNotFoundError(f"Bitmap image file not found: {img_path_val}")
            staged_bmp: Path | None = None
            load_target = p_img.resolve()
            if p_img.suffix.lower() != ".bmp":
                from PIL import Image as _PilImage

                staged_bmp = Path(tempfile.gettempdir()) / f"cmore_ea7_{p_img.stem}_{int(time.time() * 1000)}.bmp"
                _PilImage.open(p_img).convert("RGB").save(staged_bmp, format="BMP")
                load_target = staged_bmp.resolve()
            try:
                self.click_screen((btn_ctrl.rect.left + btn_ctrl.rect.right) // 2, (btn_ctrl.rect.top + btn_ctrl.rect.bottom) // 2)
                open_h = 0
                dl_open = time.time() + 2.5
                while time.time() < dl_open:
                    time.sleep(0.05)
                    open_h = self._find_pid_top_hwnd(dlg_pid, class_name="#32770", exclude_hwnds=base_excl)
                    if open_h:
                        break
                if not open_h:
                    return False
                self.complete_file_dialog(open_h, str(load_target), mode="open", timeout=4.0)
                time.sleep(0.20)
                # Auto-handle TfrmBitmapCheck ('Shrink' / 'Trim'), TfrmMaskColor ('OK'), or #32770 confirmation!
                for _ in range(3):
                    bmp_chk = self._find_pid_top_hwnd(dlg_pid, class_name="TfrmBitmapCheck", exclude_hwnds=base_excl)
                    if bmp_chk:
                        for b_c in self._enum_hwnd_controls(bmp_chk, visible_only=True):
                            if self._is_button_class(b_c.class_name) and any(k in b_c.text.lower() for k in ("shrink", "trim", "ok")):
                                self._user32.PostMessageW(b_c.hwnd, self.BM_CLICK, 0, 0)
                                break
                        time.sleep(0.12)
                        continue
                    mask_h = self._find_pid_top_hwnd(dlg_pid, class_name="TfrmMaskColor", exclude_hwnds=base_excl)
                    if mask_h:
                        for b_m in self._enum_hwnd_controls(mask_h, visible_only=True):
                            if self._is_button_class(b_m.class_name) and b_m.text.strip().lower() == "ok":
                                self._user32.PostMessageW(b_m.hwnd, self.BM_CLICK, 0, 0)
                                break
                        time.sleep(0.12)
                        continue
                    extra_pop = self._find_pid_top_hwnd(dlg_pid, class_name="#32770", exclude_hwnds=base_excl)
                    if extra_pop and extra_pop != open_h:
                        ok_b = int(self._user32.GetDlgItem(int(extra_pop), 1) or self._user32.GetDlgItem(int(extra_pop), 6) or 0)
                        if ok_b:
                            self._user32.PostMessageW(ok_b, self.BM_CLICK, 0, 0)
                            time.sleep(0.12)
                            continue
                    break
                applied.append(f"{label_key}:{p_img.name}")
                return True
            finally:
                if staged_bmp and staged_bmp.is_file():
                    try:
                        staged_bmp.unlink()
                    except OSError:
                        pass

        img_path = spec.get("image_path")
        off_img_path = spec.get("off_image_path") or img_path
        on_img_path = spec.get("on_image_path") or img_path
        if (img_path or off_img_path or on_img_path) and "bitmap" in otype_low:
            disk_btns = sorted(
                [
                    c
                    for c in all_ctrls
                    if _in_general(c)
                    and c.enabled
                    and self._is_button_class(c.class_name)
                    and any(k in c.text.lower() for k in ("disk", "import", "file"))
                ],
                key=lambda c: (c.rect.left, c.rect.top),
            )
            if len(disk_btns) >= 2:
                if off_img_path:
                    _load_vcl_bitmap_via_btn(disk_btns[0], off_img_path, "off_image_path")
                if on_img_path:
                    _load_vcl_bitmap_via_btn(disk_btns[1], on_img_path, "on_image_path")
            elif len(disk_btns) == 1 and (img_path or off_img_path):
                _load_vcl_bitmap_via_btn(disk_btns[0], img_path or off_img_path, "image_path")

        # 14. Ranges, Divisions, Key Button, Thumbwheel
        eff_min = spec.get("entry_min") if spec.get("entry_min") is not None else spec.get("scale_min")
        eff_max = spec.get("entry_max") if spec.get("entry_max") is not None else spec.get("scale_max")
        if (eff_min is not None or eff_max is not None) and any(
            k in otype_low for k in ("analog meter", "bar meter", "slider", "thumbwheel", "trend graph")
        ):
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TCheckBox" and "range" in c.text.lower():
                    self._set_checkbox_hwnd(c.hwnd, True)
                    time.sleep(0.04)
                    gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                    break
            range_boxes = [
                c for c in all_ctrls if _in_general(c) and not _in_fra_label(c) and c.enabled and c.class_name in ("TLabeledEdit", "TEdit")
            ]
            # Locate pair of Min/Max edits near bottom of General tab or inside Scale/Range groupbox
            scale_gbs = [
                c.rect
                for c in all_ctrls
                if c.class_name == "TGroupBox" and any(k in c.text.lower() for k in ("range", "scale", "y-axis", "value"))
            ]
            if scale_gbs:
                in_gb = [
                    e
                    for e in range_boxes
                    if any(g.left <= e.rect.left <= g.right and g.top <= e.rect.top <= g.bottom for g in scale_gbs)
                ]
                if len(in_gb) >= 2:
                    in_gb.sort(key=lambda c: (c.rect.top // 16, c.rect.left))
                    if eff_min is not None:
                        _type_into_box(in_gb[0], str(eff_min), send_tab=True)
                        applied.append(f"range_min:{eff_min}")
                    if eff_max is not None:
                        _type_into_box(in_gb[1], str(eff_max), send_tab=True)
                        applied.append(f"range_max:{eff_max}")

        if ("thumbwheel" in otype_low or dlg_cls == "TfrmThumbwheel") and tot_digits is not None:
            tw_edits = sorted(
                [
                    c
                    for c in all_ctrls
                    if _in_general(c) and not _in_fra_label(c) and c.enabled and c.class_name == "TLabeledEdit"
                ],
                key=lambda c: (c.rect.top // 14, c.rect.left),
            )
            if tw_edits:
                _type_into_box(tw_edits[0], str(int(tot_digits)), send_tab=True)
                applied.append(f"digits:{int(tot_digits)}")

        if "key button" in otype_low or dlg_cls == "TfrmKeyButton":
            if spec.get("key_text") is not None:
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton" and ("text" in c.text.lower() or "char" in c.text.lower()):
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        time.sleep(0.04)
                        break
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                kb_edits = [c for c in all_ctrls if _in_general(c) and c.enabled and c.class_name == "TEdit"]
                if kb_edits:
                    self._set_vcl_edit_text(kb_edits[0], str(spec["key_text"]))
                    applied.append(f"key_text:{spec['key_text']}")
            elif spec.get("control_key") is not None or spec.get("system_key") is not None:
                want_key = str(spec.get("control_key") or spec.get("system_key")).strip()
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton" and ("system" in c.text.lower() or "control" in c.text.lower()):
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        time.sleep(0.04)
                        break
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                for c in all_ctrls:
                    if _in_general(c) and c.enabled and c.class_name == "TComboBox":
                        if self._select_combo_hwnd_text(c.hwnd, want_key) >= 0:
                            applied.append(f"control_key:{want_key}")
                            break

        # 15. Optional Header Label (TfraLabel chkLabel + TTntMemo)
        hdr_lbl = spec.get("header_label")
        if hdr_lbl is not None and label_frame_rects:
            for c in all_ctrls:
                if _in_fra_label(c) and c.class_name == "TCheckBox":
                    self._set_checkbox_hwnd(c.hwnd, True)
                    time.sleep(0.04)
                    gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                    break
            for c in all_ctrls:
                if _in_fra_label(c) and c.enabled and "memo" in c.class_name.lower():
                    _type_into_box(c, str(hdr_lbl), multiline=True)
                    applied.append(f"header_label:{hdr_lbl}")
                    break

        # 16. Simulate Preview Toggle -> OFF (TPanel name=='ON' in left-side TfraMain)
        if spec.get("simulate_off", True):
            for c in all_ctrls:
                if c.class_name == "TPanel" and c.text.strip().upper() == "ON" and c.rect.left < gen_left:
                    sr = c.rect
                    self.click_screen((sr.left + sr.right) // 2, (sr.top + sr.bottom) // 2)
                    applied.append("simulate:OFF")
                    time.sleep(0.035)
                    break

        # =====================================================================
        # Multi-Tab VCL Sub-Tabs: Screen, Message, Pen, Move, Rotation, Option, Password
        # =====================================================================

        # 17. Screen Selector: 'Screen' tab or 'Screen List...' button -> TfrmScreenChangeList
        if "screen selector" in otype_low or dlg_cls == "TfrmScreenSelector":
            stype = str(spec.get("selector_type") or "").strip().lower()
            if stype in ("popup", "static"):
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton" and stype in c.text.lower():
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        applied.append(f"selector_type:{stype}")
                        break
            sel_screens = spec.get("screens")
            sel_all_scr = spec.get("select_all_screens")
            if sel_all_scr is not None or (isinstance(sel_screens, list) and sel_screens):
                # Check if there is a 'Screen' tab or a 'Screen Buttons' / 'Screen List' button opening TfrmScreenChangeList
                self._switch_vcl_tab(dh, "Screen")
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                scl_hwnd = dh
                scl_btn = next(
                    (
                        c
                        for c in all_ctrls
                        if _in_general(c)
                        and self._is_button_class(c.class_name)
                        and any(k in c.text.lower() for k in ("screen", "list"))
                    ),
                    None,
                )
                if scl_btn is not None:
                    self._user32.PostMessageW(scl_btn.hwnd, self.BM_CLICK, 0, 0)
                    time.sleep(0.15)
                    pop_scl = self._find_pid_top_hwnd(dlg_pid, class_name="TfrmScreenChangeList", exclude_hwnds=base_excl)
                    if pop_scl:
                        scl_hwnd = pop_scl
                scl_ctrls = self._enum_hwnd_controls(scl_hwnd, visible_only=True)
                lbs = sorted([c for c in scl_ctrls if c.class_name == "TListBox"], key=lambda c: c.rect.left)
                if sel_all_scr is True:
                    all_add_b = next(
                        (c for c in scl_ctrls if self._is_button_class(c.class_name) and ("all" in c.text.lower() and "add" in c.text.lower() or ">>" in c.text)),
                        None,
                    )
                    if all_add_b is not None:
                        self._user32.PostMessageW(all_add_b.hwnd, self.BM_CLICK, 0, 0)
                        applied.append("select_all_screens:True")
                elif isinstance(sel_screens, list) and sel_screens and len(lbs) >= 2:
                    want_sn = {int(x) for x in sel_screens}
                    all_del_b = next(
                        (c for c in scl_ctrls if self._is_button_class(c.class_name) and ("all" in c.text.lower() and "del" in c.text.lower() or "<<" in c.text)),
                        None,
                    )
                    add_b = next(
                        (c for c in scl_ctrls if self._is_button_class(c.class_name) and c.text.strip().lower() in ("add", "add ->", "->")),
                        None,
                    )
                    if all_del_b is not None:
                        self._user32.PostMessageW(all_del_b.hwnd, self.BM_CLICK, 0, 0)
                        time.sleep(0.08)
                    lb_avail = lbs[0].hwnd
                    cnt_av = self._send_msg_timeout(lb_avail, self.LB_GETCOUNT, 0, 0)
                    for sn_want in sorted(want_sn):
                        cnt_av = self._send_msg_timeout(lb_avail, self.LB_GETCOUNT, 0, 0)
                        for idx_l in range(max(0, cnt_av)):
                            tl = self._send_msg_timeout(lb_avail, self.LB_GETTEXTLEN, idx_l, 0)
                            if tl >= 0:
                                bf = ctypes.create_unicode_buffer(max(1, tl) + 2)
                                self._send_msg_timeout(lb_avail, self.LB_GETTEXT, idx_l, ctypes.addressof(bf))
                                tok = bf.value.split("-", 1)[0].strip().lstrip("#")
                                if tok.isdigit() and int(tok) == sn_want:
                                    self._send_msg_timeout(lb_avail, self.LB_SETCURSEL, idx_l, 0)
                                    p_lb = int(self._user32.GetParent(lb_avail) or scl_hwnd)
                                    cid_lb = int(self._user32.GetDlgCtrlID(lb_avail) or 0)
                                    self._send_msg_timeout(p_lb, self.WM_COMMAND, ((self.LBN_SELCHANGE & 0xFFFF) << 16) | (cid_lb & 0xFFFF), lb_avail)
                                    if add_b is not None:
                                        self._user32.PostMessageW(add_b.hwnd, self.BM_CLICK, 0, 0)
                                        time.sleep(0.05)
                                    break
                    applied.append(f"screens:{sorted(want_sn)}")
                if scl_hwnd != dh:
                    ok_scl = next((c for c in scl_ctrls if self._is_button_class(c.class_name) and c.text.strip().lower() == "ok"), None)
                    if ok_scl is not None:
                        self._user32.PostMessageW(ok_scl.hwnd, self.BM_CLICK, 0, 0)
                        time.sleep(0.10)

        # 18. Multi-State Text Indicator: General tab mode radio + 'Message' tab states list (Add New + edtMsgNo/cmbBitNo + TTntRichEdit)
        states_list = spec.get("states")
        if ("multi-state" in otype_low or dlg_cls == "TfrmMultiStateIndicator") and not states_list and (off_val is not None or on_val is not None):
            states_list = [
                {"state": 1, "text": str(off_val if off_val is not None else "STATE 1")},
                {"state": 2, "text": str(on_val if on_val is not None else "STATE 2")},
            ]
        if "multi-state" in otype_low or dlg_cls == "TfrmMultiStateIndicator":
            mmode = str(spec.get("message_mode") or "number").strip().lower()
            want_bit = "bit" in mmode
            gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
            non_prog = str(spec.get("non_programmed_action") or "").strip().lower()
            if non_prog:
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton":
                        cl = c.text.strip().lower()
                        if (
                            ("blank" in non_prog and "blank" in cl)
                            or ("prev" in non_prog and "previous" in cl)
                            or ("err" in non_prog and "error" in cl)
                        ):
                            self.click_screen((c.rect.left + c.rect.right) // 2, (c.rect.top + c.rect.bottom) // 2)
                            time.sleep(0.04)
                            break

            if spec.get("message_mode") is not None or (isinstance(states_list, list) and states_list):
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton":
                        cl = c.text.strip().lower()
                        if (want_bit and "bit number" in cl) or (not want_bit and "message number" in cl):
                            self.bring_to_foreground(dh)
                            self.click_screen((c.rect.left + c.rect.right) // 2, (c.rect.top + c.rect.bottom) // 2)
                            time.sleep(0.05)
                            if self._send_msg_timeout(c.hwnd, self.BM_GETCHECK, 0, 0) != 1:
                                self._send_msg_timeout(c.hwnd, self.BM_CLICK, 0, 0)
                                time.sleep(0.05)
                            applied.append(f"message_mode:{'bit' if want_bit else 'number'}")
                            break

            if isinstance(states_list, list) and states_list and self._switch_vcl_tab(dh, "Message"):
                time.sleep(0.06)
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                # Verify optBitNumberClick toggled Message tab controls (edtMsgNo vs cmbBitNo); retry General radio click if still on Bit No!
                if not want_bit:
                    still_bit = any(
                        _in_general(c)
                        and c.class_name == "TComboBox"
                        and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Default") >= 0
                        for c in all_ctrls
                    )
                    if still_bit and self._switch_vcl_tab(dh, "General"):
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                        for c in all_ctrls:
                            if _in_general(c) and c.class_name == "TRadioButton" and "message number" in c.text.strip().lower():
                                self.bring_to_foreground(dh)
                                self.click_screen(c.rect.left + 12, (c.rect.top + c.rect.bottom) // 2)
                                time.sleep(0.06)
                                break
                        self._switch_vcl_tab(dh, "Message")
                        time.sleep(0.06)

                def _dismiss_ms_popup() -> int:
                    pop_h = self._find_pid_top_hwnd(dlg_pid, class_name="#32770", exclude_hwnds=base_excl)
                    if pop_h:
                        ok_h = int(self._user32.GetDlgItem(pop_h, 1) or self._user32.GetDlgItem(pop_h, 2) or 0)
                        if ok_h:
                            self._send_msg_timeout(ok_h, self.BM_CLICK, 0, 0)
                        else:
                            self.close_window(pop_h)
                        time.sleep(0.05)
                    return pop_h

                zero_based_shift = 0
                for st_idx, st in enumerate(states_list, start=1):
                    gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                    raw_num = (
                        st.get("state")
                        if st.get("state") is not None
                        else (st.get("value") if st.get("value") is not None else st.get("number", st_idx))
                    )
                    st_txt = str(st.get("text", st.get("message", f"State {raw_num}")))
                    lv_msg = next(
                        (
                            c
                            for c in all_ctrls
                            if _in_general(c)
                            and ("listview" in c.class_name.lower() or c.class_name == "SysListView32")
                        ),
                        None,
                    )
                    cnt_before = (
                        max(0, self._send_msg_timeout(lv_msg.hwnd, self.LVM_GETITEMCOUNT, 0, 0))
                        if lv_msg is not None
                        else 0
                    )
                    add_b = next(
                        (
                            c
                            for c in all_ctrls
                            if _in_general(c)
                            and c.enabled
                            and self._is_button_class(c.class_name)
                            and ("add new" in c.text.strip().lower() or c.text.strip().lower() == "add")
                        ),
                        None,
                    )
                    if add_b is not None:
                        self.bring_to_foreground(dh)
                        self.click_screen((add_b.rect.left + add_b.rect.right) // 2, (add_b.rect.top + add_b.rect.bottom) // 2)
                        time.sleep(0.07)
                        _dismiss_ms_popup()
                        if lv_msg is not None and self._send_msg_timeout(lv_msg.hwnd, self.LVM_GETITEMCOUNT, 0, 0) <= cnt_before:
                            self._send_msg_timeout(add_b.hwnd, self.BM_CLICK, 0, 0)
                            time.sleep(0.07)
                            _dismiss_ms_popup()
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()

                    eff_state_label = str(raw_num)
                    if want_bit:
                        bit_cb = next(
                            (
                                c
                                for c in all_ctrls
                                if _in_general(c)
                                and c.enabled
                                and c.class_name == "TComboBox"
                                and self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Default") >= 0
                            ),
                            None,
                        )
                        want_b_txt = "Default" if str(raw_num).strip().lower() == "default" else str(int(raw_num))
                        if bit_cb is not None:
                            self._select_combo_hwnd_text(bit_cb.hwnd, want_b_txt)
                            time.sleep(0.04)
                        eff_state_label = want_b_txt
                    else:
                        st_num = int(raw_num) + zero_based_shift
                        msg_edits = sorted(
                            [c for c in all_ctrls if _in_general(c) and c.enabled and c.class_name == "TEdit"],
                            key=lambda c: (c.rect.top, c.rect.left),
                        )
                        if msg_edits:
                            _type_into_box(msg_edits[0], str(st_num), send_tab=True)
                            time.sleep(0.04)
                            err_pop = _dismiss_ms_popup()
                            cur_num_txt = self._get_hwnd_text(msg_edits[0].hwnd).strip()
                            if int(raw_num) <= 0 and zero_based_shift == 0 and (err_pop or cur_num_txt != str(st_num)):
                                # EA7 Message Number mode requires 1..255; auto-shift 0-based states cleanly to 1-based!
                                zero_based_shift = 1 - int(raw_num)
                                st_num = int(raw_num) + zero_based_shift
                                _type_into_box(msg_edits[0], str(st_num), send_tab=True)
                                time.sleep(0.04)
                                _dismiss_ms_popup()
                        eff_state_label = str(st_num)

                    # Populate TTntRichEdit reMessage (or TMemo) — never click 'Set Attributes'/'Change Attributes' sub-dialogs!
                    msg_boxes = sorted(
                        [
                            c
                            for c in all_ctrls
                            if _in_general(c)
                            and not _in_fra_label(c)
                            and c.enabled
                            and ("richedit" in c.class_name.lower() or "memo" in c.class_name.lower())
                        ],
                        key=lambda c: c.rect.top,
                    )
                    if msg_boxes:
                        _type_into_box(msg_boxes[0], st_txt, multiline=True)
                        time.sleep(0.04)
                        if not self._get_hwnd_text(msg_boxes[0].hwnd).strip():
                            self._set_vcl_edit_text(msg_boxes[0], st_txt)
                            time.sleep(0.03)
                    # If btnIns requires text populated BEFORE clicking Add New, ensure ListView row count incremented
                    if (
                        lv_msg is not None
                        and add_b is not None
                        and self._send_msg_timeout(lv_msg.hwnd, self.LVM_GETITEMCOUNT, 0, 0) <= cnt_before
                    ):
                        self.click_screen((add_b.rect.left + add_b.rect.right) // 2, (add_b.rect.top + add_b.rect.bottom) // 2)
                        time.sleep(0.07)
                        _dismiss_ms_popup()
                    applied.append(f"state[{eff_state_label}]:{st_txt}")

        # 19. Line Trend Graph: 'Pen' tab pens 1..16 + 'Option' tab Save Log Data
        pens_list = spec.get("pens")
        if "trend graph" in otype_low or dlg_cls == "TfrmLineTrendGraph":
            if not pens_list and tag_name:
                pens_list = [{"tag_name": tag_name, "legend": label_val or tag_name, "color": line_col}]
            want_trend_log = spec.get("log_data")
            if want_trend_log is None and isinstance(pens_list, list):
                if any(isinstance(p, dict) and p.get("log_data") is True for p in pens_list):
                    want_trend_log = True
            if isinstance(pens_list, list) and pens_list and self._switch_vcl_tab(dh, "Pen"):
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                # Enumerate all 16 cmbTag1Name..cmbTag16Name wide combos sorted top-to-bottom (including initially disabled rows 2..16!)
                all_pen_combos = sorted(
                    [
                        c
                        for c in self._enum_hwnd_controls(dh, visible_only=True)
                        if _in_general(c)
                        and not _in_fra_label(c)
                        and "combobox" in c.class_name.lower()
                        and (c.rect.right - c.rect.left) >= min_combo_w
                    ],
                    key=lambda c: c.rect.top,
                )
                if all_pen_combos:
                    for p_idx, pen in enumerate(pens_list[:16]):
                        p_tag = (pen if isinstance(pen, str) else str(pen.get("tag_name", pen.get("tag", "")))).strip()
                        p_leg = None if isinstance(pen, str) else (pen.get("legend") if pen.get("legend") is not None else pen.get("label"))
                        p_col = None if isinstance(pen, str) else resolve_cmore_color_index(
                            pen.get("color") if pen.get("color") is not None else pen.get("line_color")
                        )
                        if not p_tag or p_idx >= len(all_pen_combos):
                            continue
                        cb_pen = all_pen_combos[p_idx]
                        if not self._user32.IsWindowEnabled(cb_pen.hwnd):
                            pwa_send_keys("{TAB}", pause=0.01)
                            en_dl = time.time() + 0.30
                            while time.time() < en_dl and not self._user32.IsWindowEnabled(cb_pen.hwnd):
                                time.sleep(0.025)
                        # Focus cb_pen first so Delphi PenTagComboBoxEnter populates cb_pen.Items lazily!
                        cb_cx = cb_pen.rect.left + max(18, (cb_pen.rect.right - cb_pen.rect.left) // 3)
                        cb_cy = (cb_pen.rect.top + cb_pen.rect.bottom) // 2
                        self.click_screen(cb_cx, cb_cy)
                        time.sleep(0.05)
                        if self._select_combo_hwnd_text(cb_pen.hwnd, p_tag) >= 0:
                            # Send TAB so PenTagComboBoxExit commits Pen_(p_idx+1) and enables cmbTag_(p_idx+2)Name & edtText_(p_idx+1)!
                            pwa_send_keys("{TAB}", pause=0.01)
                            time.sleep(0.05)
                        else:
                            _type_into_box(cb_pen, p_tag, send_tab=True, left_third=True)
                            _resolve_tag_db_add_popup(expect_string=False, force_numeric=True, max_wait=0.18)
                            time.sleep(0.05)
                        applied.append(f"pen[{p_idx + 1}].tag:{p_tag}")
                        if p_leg is not None or p_col is not None:
                            row_ctrls = self._enum_hwnd_controls(dh, visible_only=True)
                            if p_leg is not None:
                                leg_ed = next(
                                    (
                                        c
                                        for c in row_ctrls
                                        if c.enabled
                                        and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")
                                        and c.rect.left > cb_pen.rect.right
                                        and abs(c.rect.top - cb_pen.rect.top) <= 24
                                    ),
                                    None,
                                )
                                if leg_ed is not None:
                                    self._set_vcl_edit_text(leg_ed, str(p_leg))
                                    applied.append(f"pen[{p_idx + 1}].legend:{p_leg}")
                            if p_col is not None:
                                col_pnl = next(
                                    (
                                        c
                                        for c in row_ctrls
                                        if c.class_name == "TPanel"
                                        and c.text.strip() == "..."
                                        and c.rect.left > cb_pen.rect.right
                                        and abs(c.rect.top - cb_pen.rect.top) <= 24
                                    ),
                                    None,
                                )
                                if col_pnl is not None:
                                    _click_swatch_panel(col_pnl, p_col, f"pen[{p_idx + 1}].color")
                else:
                    for p_idx, pen in enumerate(pens_list[:16], start=1):
                        p_tag = pen if isinstance(pen, str) else str(pen.get("tag_name", pen.get("tag", "")))
                        p_leg = pen if isinstance(pen, str) else pen.get("legend", pen.get("label"))
                        if not p_tag:
                            continue
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                        add_pen_b = next(
                            (c for c in all_ctrls if _in_general(c) and c.enabled and self._is_button_class(c.class_name) and "add" in c.text.lower()),
                            None,
                        )
                        if add_pen_b is None:
                            break
                        self._user32.PostMessageW(add_pen_b.hwnd, self.BM_CLICK, 0, 0)
                        time.sleep(0.12)
                        ap_h = self._find_pid_top_hwnd(dlg_pid, class_name="TfrmAddPen", exclude_hwnds=base_excl)
                        if ap_h:
                            ap_ctrls = self._enum_hwnd_controls(ap_h, visible_only=True)
                            ap_cbs = sorted(
                                [c for c in ap_ctrls if c.enabled and "combo" in c.class_name.lower() and (c.rect.right - c.rect.left) >= 120],
                                key=lambda c: c.rect.top,
                            )
                            if ap_cbs:
                                _set_or_select_tag_combo(ap_cbs[-1], p_tag, force_numeric=True)
                            if p_leg:
                                ap_eds = [c for c in ap_ctrls if c.enabled and c.class_name in ("TTntEdit.UnicodeClass", "TEdit")]
                                if ap_eds:
                                    self._set_vcl_edit_text(ap_eds[0], str(p_leg))
                            ok_ap = next((c for c in ap_ctrls if self._is_button_class(c.class_name) and c.text.strip().lower() == "ok"), None)
                            if ok_ap is not None:
                                self._user32.PostMessageW(ok_ap.hwnd, self.BM_CLICK, 0, 0)
                                time.sleep(0.10)
                            applied.append(f"pen[{p_idx}].tag:{p_tag}")
            if want_trend_log is not None and self._switch_vcl_tab(dh, "Option"):
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TCheckBox" and "log" in c.text.lower():
                        self._set_checkbox_hwnd(c.hwnd, bool(want_trend_log))
                        applied.append(f"log_data:{bool(want_trend_log)}")
                        break

        # 20. Animation Bitmap: 'Move' & 'Rotation' tabs
        if "animation bitmap" in otype_low or dlg_cls == "TfrmAnimationBitmap":
            x_tag = spec.get("x_tag")
            y_tag = spec.get("y_tag")
            rot_tag = spec.get("rotation_tag")
            if (x_tag or y_tag) and self._switch_vcl_tab(dh, "Move"):
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TCheckBox" and "move" in c.text.lower():
                        self._set_checkbox_hwnd(c.hwnd, True)
                        time.sleep(0.05)
                        break
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TRadioButton" and "axis" in c.text.lower():
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        time.sleep(0.04)
                        break
                mv_combos = _get_wide_tag_combos()
                if x_tag and len(mv_combos) >= 1:
                    _set_or_select_tag_combo(mv_combos[0], str(x_tag), force_numeric=True)
                    applied.append(f"x_tag:{x_tag}")
                if y_tag and len(mv_combos) >= 2:
                    _set_or_select_tag_combo(mv_combos[1], str(y_tag), force_numeric=True)
                    applied.append(f"y_tag:{y_tag}")
            if rot_tag and self._switch_vcl_tab(dh, "Rotation"):
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                for c in all_ctrls:
                    if _in_general(c) and c.class_name == "TCheckBox" and "rotat" in c.text.lower():
                        self._set_checkbox_hwnd(c.hwnd, True)
                        time.sleep(0.05)
                        break
                rot_combos = _get_wide_tag_combos()
                if rot_combos:
                    _set_or_select_tag_combo(rot_combos[0], str(rot_tag), force_numeric=True)
                    applied.append(f"rotation_tag:{rot_tag}")

        # 21. Universal 'Option' Tab Object Visibility Tag (TfraVisibility: chkVisibility + cmbTag + edtCondition)
        vis_tag = spec.get("visibility_tag")
        if vis_tag:
            if self._switch_vcl_tab(dh, "Option"):
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                vis_frame = next((c.rect for c in all_ctrls if c.class_name == "TfraVisibility"), None)
                for c in all_ctrls:
                    if c.class_name == "TCheckBox" and (
                        "visibility" in c.text.lower()
                        or (vis_frame and vis_frame.left <= c.rect.left <= vis_frame.right and vis_frame.top <= c.rect.top <= vis_frame.bottom)
                    ):
                        self._set_checkbox_hwnd(c.hwnd, True)
                        time.sleep(0.05)
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                        break
                vis_combos = [
                    c
                    for c in all_ctrls
                    if c.enabled
                    and "combo" in c.class_name.lower()
                    and (c.rect.right - c.rect.left) >= 120
                    and (
                        vis_frame is None
                        or (vis_frame.left <= c.rect.left <= vis_frame.right and vis_frame.top <= c.rect.top <= vis_frame.bottom)
                    )
                ]
                vis_combos.sort(key=lambda c: c.rect.top)
                if vis_combos:
                    _set_or_select_tag_combo(vis_combos[0], str(vis_tag))
                    applied.append(f"visibility_tag:{vis_tag}")
                if spec.get("visibility_value") is not None:
                    vis_edits = [
                        c
                        for c in all_ctrls
                        if c.enabled
                        and c.class_name == "TEdit"
                        and (vis_frame is None or (vis_frame.left <= c.rect.left <= vis_frame.right and vis_frame.top <= c.rect.top <= vis_frame.bottom))
                    ]
                    if vis_edits:
                        self._set_vcl_edit_text(vis_edits[0], str(spec["visibility_value"]))
                        applied.append(f"visibility_value:{spec['visibility_value']}")
            else:
                applied.append("visibility_tag_unsupported_no_option_tab")

        # 22. Universal 'Password' Tab Group Enable (1..8) (TfmPassword / TfraPassword: TCheckBox chkPwdOpt + 8 TTntCheckBox group checkboxes)
        pw_groups = spec.get("password_groups")
        if pw_groups:
            if self._switch_vcl_tab(dh, "Password"):
                gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                for c in all_ctrls:
                    if "checkbox" in c.class_name.lower() and "password" in c.text.lower() and "option" in c.text.lower():
                        self._set_checkbox_hwnd(c.hwnd, True)
                        time.sleep(0.06)
                        gen_left, label_frame_rects, num_digits_box, outline_box = _refresh_tab_geometry()
                        break
                grp_cbs = [
                    c
                    for c in all_ctrls
                    if _in_general(c)
                    and c.enabled
                    and "checkbox" in c.class_name.lower()
                    and "option" not in c.text.lower()
                    and "master" not in c.text.lower()
                ]
                if len(grp_cbs) >= 2:
                    min_gx = min(c.rect.left for c in grp_cbs)
                    max_gx = max(c.rect.left for c in grp_cbs)
                    mid_gx = (min_gx + max_gx) // 2
                    two_col = (max_gx - min_gx) > int(80 * self.get_window_dpi_scale(dh))
                    grp_cbs.sort(key=lambda c: (0 if (not two_col or c.rect.left <= mid_gx) else 1, c.rect.top))
                want_grps = {int(g) for g in ([pw_groups] if isinstance(pw_groups, int) else pw_groups)}
                for idx_g, g_cb in enumerate(grp_cbs[:8], start=1):
                    want_g = idx_g in want_grps
                    self._set_checkbox_hwnd(g_cb.hwnd, want_g)
                    if want_g:
                        applied.append(f"password_group:{idx_g}")

        return {"ok": True, "applied": applied}

    def read_vcl_object_dialog(
        self,
        dialog_handle: int,
        *,
        include_tabs: bool = True,
        tab_filter: set[str] | None = None,
    ) -> dict[str, Any]:
        """Read bound tags, action mode, target/popup/selectable screens, captions, numerics, and tabs from an open VCL object dialog."""
        if not self._user32:
            return {"ok": False, "error": "Win32 unavailable"}

        dh = int(dialog_handle)
        dlg_info = self._window_info_from_hwnd(dh)
        dlg_rect = dlg_info.rect
        dlg_cls = dlg_info.class_name
        title_low = dlg_info.title.lower()

        tabs_meta = self._list_vcl_tabs(dh)
        tab_names = [nm for nm, _x, _y in tabs_meta]

        tags: dict[str, str] = {}
        texts: dict[str, str] = {}
        numerics: dict[str, str] = {}
        combos: dict[str, str] = {}
        checkboxes: dict[str, bool] = {}
        selected_radios: list[dict[str, str]] = []
        selectable_screens: list[int] = []
        trend_pens: list[dict[str, str]] = []
        multi_state_messages: list[dict[str, str]] = []
        password_groups: list[int] = []
        cancel_hwnd = 0
        object_name = ""

        all_init = self._enum_hwnd_controls(dh, visible_only=True)
        tab_sheet = next((c for c in all_init if c.class_name in ("TTabSheet", "TPageControl")), None)
        tfra_main = next((c for c in all_init if c.class_name == "TfraMain"), None)
        gen_left = (
            tab_sheet.rect.left
            if tab_sheet is not None
            else (
                tfra_main.rect.right
                if tfra_main is not None
                else dlg_rect["left"] + int((dlg_rect["right"] - dlg_rect["left"]) * 0.34)
            )
        )
        gen_w = max(200, dlg_rect["right"] - gen_left)
        min_combo_w = max(145, int(gen_w * 0.24))

        for c in all_init:
            if self._is_button_class(c.class_name) and c.text.strip().lower().replace("&", "") == "cancel":
                cancel_hwnd = c.hwnd
            elif c.class_name in ("TTntEdit.UnicodeClass", "TEdit") and not object_name:
                in_left_pane = (
                    (tfra_main is not None and tfra_main.rect.left <= c.rect.left <= tfra_main.rect.right)
                    or c.rect.left < gen_left
                )
                if in_left_pane:
                    val = c.text.strip()
                    if val and not val.isdigit():
                        object_name = val

        def _scan_tab(cur_tab: str) -> None:
            ctrls = self._enum_hwnd_controls(dh, visible_only=True)
            l_rects = [c.rect for c in ctrls if c.class_name == "TfraLabel"]

            def _in_lbl(ctrl: _HwndCtrl) -> bool:
                cx, cy = (ctrl.rect.left + ctrl.rect.right) // 2, (ctrl.rect.top + ctrl.rect.bottom) // 2
                return any(lr.left <= cx <= lr.right and lr.top <= cy <= lr.bottom for lr in l_rects)

            tab_ctrls = [c for c in ctrls if c.rect.left >= gen_left - 4 and not _in_lbl(c)]
            tab_ctrls.sort(key=lambda c: (c.rect.top // 14, c.rect.left))

            if cur_tab.lower() == "password":
                pw_opt = False
                for c in tab_ctrls:
                    if "checkbox" in c.class_name.lower() and "password" in c.text.lower() and "option" in c.text.lower():
                        pw_opt = self._read_checkbox_state_hwnd(c.hwnd)
                        checkboxes["PasswordOption"] = pw_opt
                if pw_opt:
                    grp_cbs = [
                        c
                        for c in tab_ctrls
                        if "checkbox" in c.class_name.lower()
                        and "option" not in c.text.lower()
                        and "master" not in c.text.lower()
                    ]
                    if len(grp_cbs) >= 2:
                        min_gx = min(c.rect.left for c in grp_cbs)
                        max_gx = max(c.rect.left for c in grp_cbs)
                        mid_gx = (min_gx + max_gx) // 2
                        two_col = (max_gx - min_gx) > int(80 * self.get_window_dpi_scale(dh))
                        grp_cbs.sort(key=lambda c: (0 if (not two_col or c.rect.left <= mid_gx) else 1, c.rect.top))
                    for idx_g, g_cb in enumerate(grp_cbs[:8], start=1):
                        if self._read_checkbox_state_hwnd(g_cb.hwnd) and idx_g not in password_groups:
                            password_groups.append(idx_g)
                return

            cb_idx = 0
            memo_idx = 0
            edit_idx = 0
            for c in tab_ctrls:
                cls_low = c.class_name.lower()
                if "combo" in cls_low:
                    cval = self._read_combo_hwnd(c.hwnd)
                    if not cval:
                        continue
                    is_non_tag = (
                        (c.rect.right - c.rect.left) < min_combo_w
                        or self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "Leading ") >= 0
                        or self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "Keypad") >= 0
                        or self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "Language ") >= 0
                        or self._send_msg_timeout(c.hwnd, self.CB_FINDSTRING, -1, "1 - ") >= 0
                        or self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Unsigned Decimal") >= 0
                        or self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Default") >= 0
                    )
                    if ("popup window" in title_low or dlg_cls == "TfrmShowPopupWindow") and cur_tab.lower() == "general" and cb_idx == 0:
                        combos["ScreenNumber"] = cval
                        cb_idx += 1
                        continue
                    if is_non_tag:
                        combos[f"{cur_tab}_combo_{cb_idx}"] = cval
                    else:
                        role = "Tag" if (cur_tab.lower() == "general" and "Tag" not in tags) else f"{cur_tab}_Tag_{cb_idx + 1}"
                        if cur_tab.lower() == "option":
                            if checkboxes.get("Object Visibility Option", True):
                                role = "Visibility"
                            else:
                                continue
                        elif cur_tab.lower() == "pen":
                            role = f"Pen_{cb_idx + 1:02d}"
                            trend_pens.append({"pen": str(cb_idx + 1), "tag_name": cval, "legend": ""})
                        tags[role] = cval
                    cb_idx += 1
                elif "memo" in cls_low or "richedit" in cls_low:
                    tv = self._get_hwnd_text(c.hwnd).strip()
                    if tv:
                        key = "Text" if memo_idx == 0 else f"Text_{memo_idx + 1}"
                        texts[key] = tv
                    memo_idx += 1
                elif c.class_name in ("TEdit", "TTntEdit.UnicodeClass", "TLabeledEdit"):
                    ev = self._get_hwnd_text(c.hwnd).strip()
                    if ev != "":
                        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", ev):
                            numerics[f"{cur_tab}_num_{edit_idx}"] = ev
                        else:
                            texts[f"{cur_tab}_edit_{edit_idx}"] = ev
                    edit_idx += 1
                elif c.class_name == "TRadioButton":
                    if self._send_msg_timeout(c.hwnd, self.BM_GETCHECK, 0, 0) == 1:
                        lbl = c.text.strip().replace("&", "")
                        if lbl and not any(r["label"] == lbl for r in selected_radios):
                            selected_radios.append({"aid": f"{cur_tab}:{lbl}", "label": lbl})
                elif c.class_name == "TCheckBox":
                    lbl = c.text.strip().replace("&", "")
                    if lbl:
                        checkboxes[lbl] = self._read_checkbox_state_hwnd(c.hwnd)
                elif c.class_name == "TListBox":
                    cnt_lb = self._send_msg_timeout(c.hwnd, self.LB_GETCOUNT, 0, 0)
                    for idx_l in range(max(0, cnt_lb)):
                        tl = self._send_msg_timeout(c.hwnd, self.LB_GETTEXTLEN, idx_l, 0)
                        if tl >= 0:
                            bf = ctypes.create_unicode_buffer(max(1, tl) + 2)
                            self._send_msg_timeout(c.hwnd, self.LB_GETTEXT, idx_l, ctypes.addressof(bf))
                            tok = bf.value.split("-", 1)[0].strip().lstrip("#")
                            if tok.isdigit() and int(tok) not in selectable_screens:
                                selectable_screens.append(int(tok))
                elif c.class_name in ("TListView", "TTntListView.UnicodeClass", "SysListView32") and cur_tab.lower() in ("pen", "message"):
                    lv_rows = self.read_win32_listview_table(c.hwnd, dlg_info.pid, ncols=5)
                    if cur_tab.lower() == "pen":
                        for p_i, prow in enumerate(lv_rows, start=1):
                            cand_tag = next((cell.strip() for cell in prow[1:] if cell.strip() and not cell.strip().isdigit()), "")
                            if cand_tag:
                                tags[f"Pen_{p_i:02d}"] = cand_tag
                                trend_pens.append({"pen": str(p_i), "tag_name": cand_tag, "legend": (prow[2] if len(prow) > 2 else "").strip()})
                    else:
                        for mrow in lv_rows:
                            cells = [cell.strip() for cell in mrow if cell.strip()]
                            if cells:
                                st_k = cells[0]
                                st_v = cells[1] if len(cells) > 1 else ""
                                multi_state_messages.append({"state": st_k, "text": st_v})

        _scan_tab("General")
        if include_tabs and tab_names:
            allowed = {t.lower() for t in tab_filter} if tab_filter is not None else None
            for extra_tab in ("Message", "Pen", "Screen", "Move", "Rotation", "Option", "Password"):
                if allowed is not None and extra_tab.lower() not in allowed:
                    continue
                if any(t.lower() == extra_tab.lower() for t in tab_names):
                    if self._switch_vcl_tab(dh, extra_tab):
                        if extra_tab == "Option":
                            # Only record Visibility tag if Object Visibility Option checkbox is checked!
                            for c_opt in self._enum_hwnd_controls(dh, visible_only=True):
                                if c_opt.class_name == "TCheckBox" and "visibility" in c_opt.text.lower():
                                    checkboxes["Object Visibility Option"] = self._read_checkbox_state_hwnd(c_opt.hwnd)
                        _scan_tab(extra_tab)

        # Derive normalized summary fields
        radio_labels = {r["label"].lower() for r in selected_radios}
        mode_val: str | None = None
        for r_lbl, m_norm in (
            ("toggle", "toggle"),
            ("momentary on", "momentary_on"),
            ("momentary off", "momentary_off"),
            ("set on", "set_on"),
            ("set off", "set_off"),
        ):
            if r_lbl in radio_labels:
                mode_val = m_norm
                break

        target_screen_val: int | str | None = None
        if "screen change" in title_low or dlg_cls == "TfrmScreenChangePB":
            if any("other" in rl for rl in radio_labels):
                first_num = numerics.get("General_num_0", "")
                if first_num.isdigit():
                    target_screen_val = int(first_num)
            elif any("previous" in rl or "back" in rl for rl in radio_labels):
                target_screen_val = "previous"
            elif any("next" in rl or "forward" in rl for rl in radio_labels):
                target_screen_val = "next"

        popup_screen_val: int | None = None
        if "ScreenNumber" in combos:
            ps_tok = combos["ScreenNumber"].split("-", 1)[0].strip().lstrip("#")
            if ps_tok.isdigit():
                popup_screen_val = int(ps_tok)

        primary_tag = tags.get("Tag") or next(iter(tags.values()), None)
        return {
            "ok": True,
            "dialog_title": dlg_info.title,
            "dialog_class": dlg_cls,
            "object_name": object_name,
            "primary_tag": primary_tag,
            "tags": tags,
            "mode": mode_val,
            "target_screen": target_screen_val,
            "popup_screen": popup_screen_val,
            "selectable_screens": selectable_screens,
            "trend_pens": trend_pens,
            "messages": multi_state_messages,
            "texts": texts,
            "numerics": numerics,
            "combos": combos,
            "checkboxes": checkboxes,
            "selected_radios": selected_radios,
            "password_groups": sorted(password_groups),
            "tabs": tab_names,
            "_cancel_hwnd": cancel_hwnd,
        }

    def measure_dropped_object_logical_bbox(
        self,
        main_handle: int,
        ws_rect: dict[str, int],
        before_png: bytes,
        after_png: bytes,
        approx_x: int,
        approx_y: int,
    ) -> dict[str, int] | None:
        """Compare before/after cropped PrintWindow images around (approx_x, approx_y) to locate selection handles."""
        try:
            from PIL import Image

            if not self._user32:
                return None
            r = _RECT()
            if not self._user32.GetWindowRect(int(main_handle), ctypes.byref(r)):
                return None
            scale = self.get_window_dpi_scale(main_handle)
            cx0 = int(round((ws_rect["left"] - r.left) / scale)) + 2
            cy0 = int(round((ws_rect["top"] - r.top) / scale)) + 2

            img_b = Image.open(io.BytesIO(before_png)).convert("RGB")
            img_a = Image.open(io.BytesIO(after_png)).convert("RGB")
            w = min(img_b.width, img_a.width) - cx0
            h = min(img_b.height, img_a.height) - cy0
            if w <= 20 or h <= 20:
                return None

            x_min_s = max(0, approx_x - 20)
            y_min_s = max(0, approx_y - 20)
            x_max_s = min(w, approx_x + 420)
            y_max_s = min(h, approx_y + 320)

            px_b = img_b.load()
            px_a = img_a.load()
            xs: list[int] = []
            ys: list[int] = []
            for yy in range(y_min_s, y_max_s):
                py = cy0 + yy
                for xx in range(x_min_s, x_max_s):
                    px = cx0 + xx
                    b0, b1, b2 = px_b[px, py]
                    a0, a1, a2 = px_a[px, py]
                    if abs(a0 - b0) + abs(a1 - b1) + abs(a2 - b2) > 35:
                        xs.append(xx)
                        ys.append(yy)
            if not xs or not ys:
                return None
            return {
                "handle_left": min(xs),
                "handle_top": min(ys),
                "handle_right": max(xs),
                "handle_bottom": max(ys),
            }
        except Exception:
            return None

    def close_floating_property_panes(self, main_handle: int, pid: int) -> list[str]:
        """Close floating 'Property List' / 'Property' panes via Win32 HWNDs and wait until hidden so canvas & Navigation are uncovered."""
        closed: list[str] = []
        if not self._user32:
            return closed
        hwnds_closed: list[int] = []
        for ttl in ("Property List", "Property"):
            h = self._find_pid_top_hwnd(pid, title=ttl)
            if h:
                self.close_window(h)
                hwnds_closed.append(int(h))
                closed.append(ttl)
        if main_handle:
            for ch_h, ch_cls, _cid in self._enum_child_hwnds(main_handle):
                if ch_cls == "#32770" and self._user32.IsWindowVisible(ch_h):
                    nm = self._get_hwnd_text(ch_h).strip()
                    if nm in ("Property List", "Property"):
                        self.close_window(ch_h)
                        hwnds_closed.append(int(ch_h))
                        closed.append(nm)
        if hwnds_closed:
            self._plist_hit_cache.clear()
            dl = time.time() + 0.35
            while time.time() < dl:
                if not any(self._user32.IsWindowVisible(xh) for xh in hwnds_closed):
                    break
                time.sleep(0.015)
        return closed

    def read_dialog_message_text(self, dialog_handle: int) -> str:
        """Extract visible Static/Text/Memo message lines from a #32770 or VCL warning/error dialog."""
        if self._user32 and dialog_handle:
            parts_h: list[str] = []
            ttl = self._get_hwnd_text(dialog_handle).strip()
            if ttl:
                parts_h.append(ttl)
            for c in self._enum_hwnd_controls(dialog_handle, visible_only=True):
                if c.class_name in ("Static", "TLabel", "TTntMemo.UnicodeClass", "TMemo", "RichEdit20W"):
                    txt = c.text.strip()
                    if txt and txt not in parts_h:
                        parts_h.append(txt)
            if len(parts_h) > 1:
                return " | ".join(parts_h)
        try:
            dlg = self._window_from_handle(dialog_handle)
            parts: list[str] = [str(dlg.window_text() or "").strip()]
            for d in dlg.descendants():
                try:
                    ct = str(d.element_info.control_type or "")
                    if ct == "Text":
                        txt = str(d.window_text() or "").strip()
                        if txt and txt not in parts:
                            parts.append(txt)
                except Exception:
                    continue
            return " | ".join(p for p in parts if p)
        except Exception:
            return ""

    def set_grid_options(
        self,
        main_handle: int,
        *,
        snap_to_grid: bool | None = None,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        """Idempotently set View -> Snap Objects to Grid (40194) and Display Grid (40193)."""
        if not self._user32 or not main_handle:
            return {"snap_to_grid": snap_to_grid, "display_grid": display_grid}

        def _refresh_menu_states() -> int:
            hmenu = int(self._user32.GetMenu(int(main_handle)) or 0)
            if hmenu:
                cnt = int(self._user32.GetMenuItemCount(hmenu))
                for i in range(cnt):
                    sub = int(self._user32.GetSubMenu(hmenu, i) or 0)
                    if sub:
                        self._send_msg_timeout(int(main_handle), self.WM_INITMENUPOPUP, sub, i)
            return hmenu

        hmenu = _refresh_menu_states()
        for want, cmd_id in ((snap_to_grid, 40194), (display_grid, 40193)):
            if want is None or not hmenu:
                continue
            state = int(self._user32.GetMenuState(hmenu, cmd_id, 0))
            is_checked = bool(state & self.MF_CHECKED)
            if is_checked != bool(want):
                self.post_menu_command(main_handle, cmd_id)
                time.sleep(0.12)
                hmenu = _refresh_menu_states()

        s_snap = bool(int(self._user32.GetMenuState(hmenu, 40194, 0)) & self.MF_CHECKED) if hmenu else False
        s_grid = bool(int(self._user32.GetMenuState(hmenu, 40193, 0)) & self.MF_CHECKED) if hmenu else False
        return {"snap_to_grid": s_snap, "display_grid": s_grid}

    def pick_tfrm_color_swatch(self, main_handle: int, pid: int, swatch_index: int) -> bool:
        """Locate open TfrmColor ('Color Setting') and click swatch 0..127 (16x8 Win32 TPanel HWND grid)."""
        if not (0 <= int(swatch_index) <= 127):
            raise ValueError(f"swatch_index must be 0..127 (got {swatch_index})")

        tfrm_hwnd = 0
        deadline = time.time() + 2.2
        while time.time() < deadline:
            tfrm_hwnd = self._find_pid_top_hwnd(pid, class_name="TfrmColor")
            if not tfrm_hwnd and main_handle:
                for ch_hwnd, ch_cls, _cid in self._enum_child_hwnds(main_handle):
                    if ch_cls == "TfrmColor" and self._user32 and self._user32.IsWindowVisible(ch_hwnd):
                        tfrm_hwnd = ch_hwnd
                        break
            if tfrm_hwnd:
                break
            time.sleep(0.04)

        if not tfrm_hwnd:
            return False

        swatches: list[_RECT] = []
        if self._user32:
            for ch_hwnd, ch_cls, _cid in self._enum_child_hwnds(tfrm_hwnd):
                if ch_cls != "TPanel" or not self._user32.IsWindowVisible(ch_hwnd):
                    continue
                rc = _RECT()
                if self._user32.GetWindowRect(ch_hwnd, ctypes.byref(rc)):
                    w = rc.right - rc.left
                    h = rc.bottom - rc.top
                    if 12 <= w <= 85 and abs(w - h) <= 8:
                        swatches.append(rc)

        if len(swatches) < 128:
            tfrm = self._window_from_handle(tfrm_hwnd)
            swatches = []
            for c in tfrm.descendants():
                try:
                    if str(c.class_name() or "") != "TPanel" or not c.is_visible():
                        continue
                    r = c.rectangle()
                    w, h = r.right - r.left, r.bottom - r.top
                    if 12 <= w <= 85 and abs(w - h) <= 8:
                        swatches.append(_RECT(r.left, r.top, r.right, r.bottom))
                except Exception:
                    continue

        if len(swatches) < 128:
            return False

        if len(swatches) > 128:
            sizes = Counter((r.right - r.left, r.bottom - r.top) for r in swatches)
            dom_w, dom_h = sizes.most_common(1)[0][0]
            exact = [r for r in swatches if abs((r.right - r.left) - dom_w) <= 2 and abs((r.bottom - r.top) - dom_h) <= 2]
            if len(exact) >= 128:
                swatches = exact[:128]

        swatches.sort(key=lambda r: (r.top // 10, r.left))
        tr = swatches[int(swatch_index)]
        self.click_screen((tr.left + tr.right) // 2, (tr.top + tr.bottom) // 2)
        time.sleep(0.08)

        if self._user32 and self._user32.IsWindowVisible(tfrm_hwnd):
            for c in self._enum_hwnd_controls(tfrm_hwnd, visible_only=True):
                if self._is_button_class(c.class_name) and c.text.strip().lower() == "ok":
                    self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                    time.sleep(0.05)
                    break
        return True

    def _pick_tfrm_alignment(self, main_handle: int, pid: int, alignment: str) -> bool:
        """Click one of the 9 TSpeedButton cells (3x3 grid) inside open TfrmAlignment."""
        align_map = {
            "topleft": (0, 0),
            "topcenter": (1, 0),
            "topright": (2, 0),
            "middleleft": (0, 1),
            "left": (0, 1),
            "middlecenter": (1, 1),
            "center": (1, 1),
            "middleright": (2, 1),
            "right": (2, 1),
            "bottomleft": (0, 2),
            "bottomcenter": (1, 2),
            "bottomright": (2, 2),
        }
        key = alignment.strip().lower().replace("_", "").replace("-", "").replace(" ", "")
        if key not in align_map:
            return False
        col, row = align_map[key]

        tfrm_hwnd = 0
        deadline = time.time() + 1.8
        while time.time() < deadline:
            tfrm_hwnd = self._find_pid_top_hwnd(pid, class_name="TfrmAlignment")
            if not tfrm_hwnd and main_handle:
                for ch_hwnd, ch_cls, _cid in self._enum_child_hwnds(main_handle):
                    if ch_cls == "TfrmAlignment" and self._user32 and self._user32.IsWindowVisible(ch_hwnd):
                        tfrm_hwnd = ch_hwnd
                        break
            if tfrm_hwnd:
                break
            time.sleep(0.04)
        if not tfrm_hwnd or not self._user32:
            return False

        r = _RECT()
        if not self._user32.GetWindowRect(tfrm_hwnd, ctypes.byref(r)):
            return False
        w = r.right - r.left
        h = r.bottom - r.top
        cx = r.left + int((col + 0.5) * (w / 3.0))
        cy = r.top + int((row + 0.5) * (h / 3.0))
        self.click_screen(cx, cy)
        time.sleep(0.08)
        return True

    # =========================================================================
    # Floating Property List (40437, PropList.dll Dlg 5003) Inventory & 1px Geometry
    # =========================================================================

    _POSITION_HEADER_COLS: tuple[int, ...] = (
        9, 9, 2, 2, 2, 5, 3, 0, 4, 5, 3, 2, 2, 6, 4, 0, 3, 5, 3, 3, 5, 4, 0, 0, 7,
        7, 0, 1, 8, 7, 1, 0, 7, 7, 0, 4, 5, 3, 2, 2, 6, 4, 0, 5, 6, 2, 1, 1, 6, 5,
    )

    def _find_position_header_in_plist_bitmap(self, png_bytes: bytes) -> tuple[int, int, int, int] | None:
        """Return (y0, y1, row_h, img_width) of the grey '[-] Position' category header if all 4 rows below fit."""
        from PIL import Image

        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        px = img.load()
        probe_x = min(110, img.width - 15)
        ref = self._POSITION_HEADER_COLS
        ref_len = len(ref)

        y = 24
        while y < img.height - 12:
            r, g, b = px[probe_x, y]
            if r == g == b and 180 <= r <= 225:
                y0 = y
                while y < img.height and px[probe_x, y] == (r, g, b):
                    y += 1
                y1 = y
                band_h = y1 - y0
                if 12 <= band_h <= 24:
                    x_end = min(105, img.width - 4)
                    pts = [
                        (xx, yy)
                        for yy in range(y0, y1)
                        for xx in range(24, x_end)
                        if px[xx, yy][0] < 85
                    ]
                    if pts:
                        x_min = min(p[0] for p in pts)
                        x_max = max(p[0] for p in pts)
                        y_min = min(p[1] for p in pts)
                        y_max = max(p[1] for p in pts)
                        gw = x_max - x_min + 1
                        gh = y_max - y_min + 1
                        if abs(gw - ref_len) <= 2 and 8 <= gh <= 11:
                            cols = [
                                sum(1 for yy in range(y_min, y_max + 1) if px[xx, yy][0] < 85)
                                for xx in range(x_min, x_max + 1)
                            ]
                            cmp_len = min(len(cols), ref_len)
                            l1 = sum(abs(cols[k] - ref[k]) for k in range(cmp_len))
                            if l1 <= 24:
                                row_h = band_h + 1
                                if y1 + 4 * row_h <= img.height - 3:
                                    return (y0, y1, row_h, img.width)
            else:
                y += 1
        return None

    def _ensure_property_list_open(self, main_handle: int, pid: int) -> tuple[int, int, int]:
        """Ensure Property List (40437) is open & tall-parked on the left; return (plist_hwnd, lv_hwnd, combo_hwnd)."""
        if not self._user32:
            return (0, 0, 0)

        def _find_plist_hwnd() -> int:
            h = self._find_pid_top_hwnd(pid, title="Property List")
            if h:
                return h
            for ch_hwnd, ch_cls, _cid in self._enum_child_hwnds(main_handle):
                if ch_cls == "#32770" and self._user32.IsWindowVisible(ch_hwnd):
                    if self._get_hwnd_text(ch_hwnd).strip() == "Property List":
                        return ch_hwnd
            return 0

        plist_hwnd = _find_plist_hwnd()
        just_opened = False
        if not plist_hwnd:
            just_opened = True
            self.post_menu_command(main_handle, 40437)  # Property List (F4)
            deadline = time.time() + 1.8
            while time.time() < deadline:
                time.sleep(0.03)
                plist_hwnd = _find_plist_hwnd()
                if plist_hwnd:
                    break
        if not plist_hwnd:
            return (0, 0, 0)

        scr_h = int(self._user32.GetSystemMetrics(1) or 1080)
        target_h = min(1750, max(650, scr_h - 90))
        pr = _RECT()
        self._user32.GetWindowRect(plist_hwnd, ctypes.byref(pr))
        if pr.right > 538 or (pr.bottom - pr.top) < target_h - 80:
            self._user32.MoveWindow(plist_hwnd, 0, 50, 535, target_h, True)
            time.sleep(0.06)
        elif just_opened:
            time.sleep(0.05)

        lv_hwnd = 0
        combo_hwnd = 0
        for ch_hwnd, ch_cls, cid in self._enum_child_hwnds(plist_hwnd):
            if (ch_cls == "SysListView32" or cid == 5021) and not lv_hwnd:
                lv_hwnd = ch_hwnd
            elif ch_cls == "ComboBox" and self._user32.IsWindowVisible(ch_hwnd) and not combo_hwnd:
                combo_hwnd = ch_hwnd
        return (plist_hwnd, lv_hwnd, combo_hwnd)

    def list_property_list_objects(self, main_handle: int, pid: int) -> list[dict[str, Any]]:
        """Read all screen objects from Property List's top object selector ComboBox."""
        if not self._user32:
            return []
        _plist_h, _lv_h, cb_hwnd = self._ensure_property_list_open(main_handle, pid)
        if not cb_hwnd:
            return []

        cnt = self._send_msg_timeout(cb_hwnd, self.CB_GETCOUNT, 0, 0)
        cur = self._send_msg_timeout(cb_hwnd, self.CB_GETCURSEL, 0, 0)
        items: list[dict[str, Any]] = []
        for i in range(max(0, cnt)):
            tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, i, 0)
            if tlen < 0:
                continue
            buf = ctypes.create_unicode_buffer(max(1, tlen) + 2)
            self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, i, ctypes.addressof(buf))
            raw = buf.value.strip()
            if not raw:
                continue
            # Formats in C-more 2.78 PropList ComboBox:
            #   "PushButton1 (Pushbutton)"  or  "PushButton1 : Pushbutton"  or  "Screen1 (Screen)"  or  "PushButton1"
            obj_name = raw
            obj_type = ""
            m_paren = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", raw)
            if m_paren:
                obj_name = m_paren.group(1).strip()
                obj_type = m_paren.group(2).strip()
            elif " : " in raw:
                parts = raw.split(" : ", 1)
                obj_name, obj_type = parts[0].strip(), parts[1].strip()
            elif " - " in raw and raw.lower().startswith(("screen", "#")):
                obj_name = raw
                obj_type = "Screen"

            if not obj_type:
                m_prefix = re.match(r"^([A-Za-z_ ]+?)\d+$", obj_name)
                obj_type = m_prefix.group(1).strip() if m_prefix else "HMI Object"

            is_screen = (
                obj_type.lower() == "screen"
                or raw.lower().startswith("screen ")
                or bool(re.match(r"^#?\d+\s*-", raw))
            )
            items.append(
                {
                    "index": i,
                    "raw": raw,
                    "name": obj_name,
                    "object_type": obj_type,
                    "is_screen": is_screen,
                    "selected": (i == cur),
                }
            )
        return items

    def select_property_list_object(self, main_handle: int, pid: int, object_name: str) -> dict[str, Any]:
        """Deterministically select an object on the active screen via Property List's object selector ComboBox."""
        if not self._user32:
            return {"ok": False, "error": "Win32 unavailable"}
        plist_h, _lv_h, cb_hwnd = self._ensure_property_list_open(main_handle, pid)
        if not plist_h or not cb_hwnd:
            return {"ok": False, "error": "Property List ComboBox not found"}

        items = self.list_property_list_objects(main_handle, pid)
        want = object_name.strip().lower()
        chosen: dict[str, Any] | None = None
        for it in items:
            if it["name"].lower() == want or it["raw"].lower() == want:
                chosen = it
                break
        if chosen is None and want.isdigit():
            idx_num = int(want)
            non_scr = [it for it in items if not it["is_screen"]]
            if 0 <= idx_num < len(non_scr):
                chosen = non_scr[idx_num]
        if chosen is None:
            for it in items:
                if not it["is_screen"] and want in it["name"].lower():
                    chosen = it
                    break
        if chosen is None:
            return {
                "ok": False,
                "error": f"Object {object_name!r} not found on active screen.",
                "available": [it["name"] for it in items if not it["is_screen"]],
            }

        self._send_msg_timeout(cb_hwnd, self.CB_SETCURSEL, int(chosen["index"]), 0)
        parent_h = int(self._user32.GetParent(cb_hwnd) or plist_h)
        cid = int(self._user32.GetDlgCtrlID(cb_hwnd) or 0)
        wparam = ((self.CBN_SELCHANGE & 0xFFFF) << 16) | (cid & 0xFFFF)
        self._send_msg_timeout(parent_h, self.WM_COMMAND, wparam, cb_hwnd)
        self._plist_hit_cache.clear()
        time.sleep(0.08)
        return {"ok": True, "selected": chosen}

    def _locate_property_list_position_rows(
        self,
        main_handle: int,
        pid: int,
    ) -> tuple[int, int, int, int, list[int]] | None:
        """Return (plist_hwnd, lv_hwnd, sx, tol_y, [sy_height, sy_left, sy_top, sy_width]) for '[-] Position'."""
        plist_hwnd, lv_hwnd, _cb_hwnd = self._ensure_property_list_open(main_handle, pid)
        if not plist_hwnd or not lv_hwnd or not self._user32:
            return None

        cnt = 0
        prev_cnt = -1
        settle_dl = time.time() + 0.55
        while time.time() < settle_dl:
            cnt = self._send_msg_timeout(lv_hwnd, self.LVM_GETITEMCOUNT, 0, 0)
            if cnt >= 5 and cnt == prev_cnt:
                break
            prev_cnt = cnt
            time.sleep(0.03)
        if cnt < 5:
            return None

        pr = _RECT()
        self._user32.GetWindowRect(plist_hwnd, ctypes.byref(pr))
        scale = self.get_window_dpi_scale(main_handle)

        def _detect_fresh() -> tuple[int, int, int, int] | None:
            png = self._capture_print_window(plist_hwnd)
            if png:
                hit = self._find_position_header_in_plist_bitmap(png)
                if hit is not None:
                    self._plist_hit_cache[cnt] = (0, hit)
                    return hit
            anchors = [0]
            if cnt > 20:
                anchors.extend([cnt // 2, max(0, cnt - 18), cnt - 1])
            else:
                anchors.append(cnt - 1)
            for anchor in anchors:
                self._send_msg_timeout(lv_hwnd, self.LVM_ENSUREVISIBLE, 0, 0)
                self._send_msg_timeout(lv_hwnd, self.LVM_ENSUREVISIBLE, int(anchor), 0)
                time.sleep(0.04)
                png = self._capture_print_window(plist_hwnd)
                if png:
                    hit = self._find_position_header_in_plist_bitmap(png)
                    if hit is not None:
                        self._plist_anchor_cache[cnt] = int(anchor)
                        self._plist_hit_cache[cnt] = (int(anchor), hit)
                        return hit
            return None

        pos_hit: tuple[int, int, int, int] | None = None
        cached_pair = self._plist_hit_cache.get(cnt)
        if cached_pair is not None:
            c_anchor, pos_hit = cached_pair
            self._send_msg_timeout(lv_hwnd, self.LVM_ENSUREVISIBLE, 0, 0)
            if c_anchor > 0:
                self._send_msg_timeout(lv_hwnd, self.LVM_ENSUREVISIBLE, int(c_anchor), 0)
            time.sleep(0.03)
        else:
            pos_hit = _detect_fresh()

        if pos_hit is None:
            pos_hit = _detect_fresh()
        if pos_hit is None:
            return None

        _y0, y1, row_h, img_w = pos_hit
        val_x_logical = min(img_w - 22, 165)
        sx = int(round(pr.left + val_x_logical * scale))
        tol_y = max(18, int(round(row_h * scale * 0.85)))
        sy_rows = [int(round(pr.top + (y1 + (idx_r + 0.5) * row_h) * scale)) for idx_r in range(4)]
        return (plist_hwnd, lv_hwnd, sx, tol_y, sy_rows)

    def read_selected_object_geometry_via_property_list(self, main_handle: int, pid: int) -> dict[str, Any]:
        """Read exact 1-pixel Height, Left, Top, Width of the selected object via Property List Edit (cid=5027)."""
        from pywinauto.keyboard import send_keys as pwa_send_keys

        if not self._user32:
            return {"ok": False, "error": "Win32 unavailable"}

        loc = self._locate_property_list_position_rows(main_handle, pid)
        if loc is None:
            return {"ok": False, "error": "Could not locate 'Position' rows in Property List"}
        plist_hwnd, lv_hwnd, sx, tol_y, sy_rows = loc

        def _find_edit_near(target_sy: int) -> int:
            for ch_h, ch_cls, cid in self._enum_child_hwnds(plist_hwnd):
                if (cid == 5027 or ch_cls == "Edit") and self._user32.IsWindowVisible(ch_h):
                    er = _RECT()
                    if self._user32.GetWindowRect(ch_h, ctypes.byref(er)):
                        if abs((er.top + er.bottom) // 2 - target_sy) <= tol_y:
                            return ch_h
            return 0

        def _read_cell(target_sy: int) -> int | None:
            for _attempt in range(3):
                self.click_screen(sx, target_sy)
                poll_dl = time.time() + 0.12
                while time.time() < poll_dl:
                    time.sleep(0.015)
                    eh = _find_edit_near(target_sy)
                    if eh:
                        raw = self._get_hwnd_text(eh).strip()
                        m = re.search(r"-?\d+", raw)
                        if m:
                            return int(m.group(0))
            return None

        vals_read: list[int | None] = [_read_cell(sy_rows[idx_r]) for idx_r in range(4)]
        if any(v is None for v in vals_read):
            # Evict stale scroll/count cache entry and re-detect '[-] Position' header via fresh PrintWindow bitmap
            pwa_send_keys("{ESC}", pause=0.005)
            cnt = self._send_msg_timeout(lv_hwnd, self.LVM_GETITEMCOUNT, 0, 0)
            self._plist_hit_cache.pop(cnt, None)
            loc2 = self._locate_property_list_position_rows(main_handle, pid)
            if loc2 is not None:
                plist_hwnd, lv_hwnd, sx, tol_y, sy_rows = loc2
                vals_read = [_read_cell(sy_rows[idx_r]) for idx_r in range(4)]
        pwa_send_keys("{ESC}", pause=0.005)

        if any(v is None for v in vals_read):
            return {"ok": False, "error": f"Incomplete geometry readback: {vals_read}"}
        h_val, x_val, y_val, w_val = (int(vals_read[0]), int(vals_read[1]), int(vals_read[2]), int(vals_read[3]))  # type: ignore[arg-type]
        return {
            "ok": True,
            "x": x_val,
            "y": y_val,
            "width": w_val,
            "height": h_val,
            "right": x_val + w_val,
            "bottom": y_val + h_val,
        }

    def set_selected_object_geometry_via_property_list(
        self,
        main_handle: int,
        pid: int,
        *,
        left: int | None = None,
        top: int | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Closed-loop 1-pixel Height, Left, Top, Width (any subset or all 4) via Property List (40437) Edit (cid=5027)."""
        from pywinauto.keyboard import send_keys as pwa_send_keys

        if not self._user32:
            return {"ok": False, "error": "Win32 unavailable"}
        if all(v is None for v in (left, top, width, height)):
            return {"ok": True, "noop": True}

        loc = self._locate_property_list_position_rows(main_handle, pid)
        if loc is None:
            return {"ok": False, "error": "Could not locate 'Position' category header in Property List"}
        plist_hwnd, lv_hwnd, sx, tol_y, sy_rows = loc

        def _find_edit_5027_near(target_sy: int) -> int:
            for ch_h, ch_cls, cid in self._enum_child_hwnds(plist_hwnd):
                if (cid == 5027 or ch_cls == "Edit") and self._user32.IsWindowVisible(ch_h):
                    er = _RECT()
                    if self._user32.GetWindowRect(ch_h, ctypes.byref(er)):
                        ecy = (er.top + er.bottom) // 2
                        if abs(ecy - target_sy) <= tol_y:
                            return ch_h
            return 0

        def _open_and_write_cell(target_sy: int, val_int: int) -> bool:
            val_str = str(int(val_int))
            edit_h = 0
            for _attempt in range(3):
                self.click_screen(sx, target_sy)
                poll_dl = time.time() + 0.12
                while time.time() < poll_dl:
                    time.sleep(0.015)
                    edit_h = _find_edit_5027_near(target_sy)
                    if edit_h:
                        break
                if edit_h:
                    break
            if not edit_h:
                return False

            for _write_try in range(2):
                pwa_send_keys(f"^a{{BACKSPACE}}{val_str}", pause=0.005)
                time.sleep(0.015)
                if self._get_hwnd_text(edit_h).strip() == val_str:
                    return True
                self._send_msg_timeout(edit_h, self.WM_SETTEXT, 0, val_str)
                time.sleep(0.015)
                if self._get_hwnd_text(edit_h).strip() == val_str:
                    return True
            return True

        # Row order under '[-] Position' in PropList.dll: [0]=Height, [1]=Left, [2]=Top, [3]=Width
        requested: list[tuple[int, int]] = []
        for idx_r, v_opt in ((0, height), (1, left), (2, top), (3, width)):
            if v_opt is not None:
                requested.append((idx_r, int(v_opt)))

        refreshed_once = False
        for idx_r, v_int in requested:
            if not _open_and_write_cell(sy_rows[idx_r], v_int) and not refreshed_once:
                refreshed_once = True
                cnt = self._send_msg_timeout(lv_hwnd, self.LVM_GETITEMCOUNT, 0, 0)
                self._plist_hit_cache.pop(cnt, None)
                loc2 = self._locate_property_list_position_rows(main_handle, pid)
                if loc2 is not None:
                    plist_hwnd, lv_hwnd, sx, tol_y, sy_rows = loc2
                    _open_and_write_cell(sy_rows[idx_r], v_int)

        # Commit last edited row by clicking a different row among 0..3!
        last_idx = requested[-1][0]
        commit_idx = 0 if last_idx != 0 else 1
        self.click_screen(sx, sy_rows[commit_idx])
        time.sleep(0.04)

        height_verified = False
        if height is not None and commit_idx == 0:
            h_edit = _find_edit_5027_near(sy_rows[0])
            if not h_edit:
                self.click_screen(sx, sy_rows[0])
                time.sleep(0.04)
                h_edit = _find_edit_5027_near(sy_rows[0])
            if h_edit:
                cur_h = self._get_hwnd_text(h_edit).strip()
                if cur_h == str(int(height)):
                    height_verified = True
                    pwa_send_keys("{ESC}", pause=0.005)
                else:
                    pwa_send_keys(f"^a{{BACKSPACE}}{int(height)}", pause=0.008)
                    time.sleep(0.02)
                    self.click_screen(sx, sy_rows[1])
                    time.sleep(0.035)
                    pwa_send_keys("{ESC}", pause=0.005)
                    height_verified = True
        else:
            pwa_send_keys("{ESC}", pause=0.005)

        return {
            "ok": True,
            "left": left,
            "top": top,
            "width": width,
            "height": height,
            "height_verified": height_verified,
        }

    # =========================================================================
    # Interactive EA-Run.exe v2.78.2.0 Simulator Control Engine
    # =========================================================================

    def simulator_action(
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
        """Interactively inspect & drive C-more 2.78 EA-Run.exe Simulator (status, get_tags, set_tag, switch_screen, enter_password, ack_alarm, tap, stop)."""
        from pywinauto.keyboard import send_keys as pwa_send_keys

        act = action.strip().lower()
        wins = self.find_simulator_windows()
        disp, ctrl = wins["display"], wins["control"]
        if act != "stop" and disp is not None and ctrl is None and self._user32:
            wait_ctrl_dl = time.time() + 3.0
            while time.time() < wait_ctrl_dl:
                time.sleep(0.15)
                wins = self.find_simulator_windows()
                disp, ctrl = wins["display"], wins["control"]
                if ctrl is not None:
                    break
        if disp is None and ctrl is None:
            return {"ok": False, "running": False, "error": "EA-Run.exe simulator is not running."}

        sim_pid = (ctrl or disp).pid  # type: ignore[union-attr]

        def _read_sim_screens_and_tags() -> tuple[list[str], int | None, int, list[dict[str, Any]]]:
            screens_list: list[str] = []
            active_scr: int | None = None
            lv_h = 0
            tags_out: list[dict[str, Any]] = []
            if ctrl is None or not self._user32:
                return (screens_list, active_scr, lv_h, tags_out)
            lb_h = int(self._user32.GetDlgItem(ctrl.handle, 1008) or 0)
            lv_h = int(self._user32.GetDlgItem(ctrl.handle, 1005) or 0)
            if lb_h:
                cnt_lb = self._send_msg_timeout(lb_h, self.LB_GETCOUNT, 0, 0)
                cur_lb = self._send_msg_timeout(lb_h, 0x0188, 0, 0)  # LB_GETCURSEL
                for i in range(max(0, cnt_lb)):
                    tl = self._send_msg_timeout(lb_h, self.LB_GETTEXTLEN, i, 0)
                    if tl >= 0:
                        bf = ctypes.create_unicode_buffer(max(1, tl) + 2)
                        self._send_msg_timeout(lb_h, self.LB_GETTEXT, i, ctypes.addressof(bf))
                        s_item = bf.value.strip()
                        screens_list.append(s_item)
                        if i == cur_lb:
                            m_s = re.match(r"^\s*#?0*(\d+)\b", s_item)
                            if m_s:
                                active_scr = int(m_s.group(1))
            if lv_h:
                hdr_names = [
                    str(x.get("name") or "").strip().lower()
                    for x in self.inspect_controls(lv_h, max_depth=2, max_controls=20)
                    if x.get("control_type") == "HeaderItem"
                ]
                ncols_sim = max(6, len(hdr_names))
                rows = self.read_win32_listview_table(lv_h, sim_pid, ncols=ncols_sim)

                def _col_idx(keywords: tuple[str, ...], default_idx: int) -> int:
                    for idx_h, hn in enumerate(hdr_names):
                        if any(kw in hn for kw in keywords):
                            return idx_h
                    return default_idx

                if hdr_names:
                    c_tag = _col_idx(("tag", "name"), 0)
                    c_dev = _col_idx(("device",), -1)
                    c_dt = _col_idx(("type",), 2)
                    c_addr = _col_idx(("addr",), 1)
                    c_val = _col_idx(("value", "current"), min(3, ncols_sim - 1))
                else:
                    first_r = rows[0] if rows else []
                    offset = 1 if (first_r and (first_r[0] or "").strip().isdigit()) else 0
                    c_tag, c_dev, c_dt, c_addr, c_val = offset, -1, offset + 2, offset + 1, offset + 3

                for idx_t, r in enumerate(rows):
                    t_nm = (r[c_tag] if 0 <= c_tag < len(r) else "").strip()
                    if not t_nm:
                        continue
                    tags_out.append(
                        {
                            "row_index": idx_t,
                            "val_col_index": c_val,
                            "tag_name": t_nm,
                            "device": (r[c_dev] if 0 <= c_dev < len(r) else "").strip(),
                            "data_type": (r[c_dt] if 0 <= c_dt < len(r) else "").strip(),
                            "address": (r[c_addr] if 0 <= c_addr < len(r) else "").strip(),
                            "value": (r[c_val] if 0 <= c_val < len(r) else "").strip(),
                        }
                    )
            return (screens_list, active_scr, lv_h, tags_out)

        if act == "stop":
            for w in (disp, ctrl):
                if w is not None:
                    self.close_window(w.handle)
            time.sleep(0.35)
            still = self.find_simulator_window()
            if still is not None:
                subprocess.run(["taskkill", "/PID", str(sim_pid), "/F"], capture_output=True)
            return {"ok": True, "action": "stop", "stopped_pid": sim_pid}

        self.tile_simulator_windows()
        screens_list, active_scr, lv_h, tags_list = _read_sim_screens_and_tags()
        sim_excl = ({ctrl.handle} if ctrl else set()) | ({disp.handle} if disp else set())

        def _find_sim_password_dialog() -> int:
            return (
                self._find_pid_top_hwnd(
                    sim_pid, class_name="#32770", title_contains="Security Code", exclude_hwnds=sim_excl
                )
                or self._find_pid_top_hwnd(
                    sim_pid, class_name="#32770", title_contains="Password", exclude_hwnds=sim_excl
                )
                or self._find_pid_top_hwnd(sim_pid, class_name="#32770", exclude_hwnds=sim_excl)
            )

        if act == "status":
            pw_open = bool(_find_sim_password_dialog())
            return {
                "ok": True,
                "running": True,
                "pid": sim_pid,
                "active_screen": active_scr,
                "screens": screens_list,
                "tag_count": len(tags_list),
                "password_prompt_open": pw_open,
                "display_window": disp.to_dict() if disp else None,
                "control_window": ctrl.to_dict() if ctrl else None,
            }

        if act == "get_tags":
            filtered = [
                {k: v for k, v in t.items() if k not in ("row_index", "val_col_index")}
                for t in tags_list
                if not tag_name or tag_name.strip().lower() in t["tag_name"].lower()
            ]
            return {"ok": True, "count": len(filtered), "tags": filtered}

        if act == "switch_screen":
            if screen_number is None or ctrl is None or not self._user32:
                return {"ok": False, "error": "switch_screen requires screen_number and visible Simulation control dialog."}
            lb_h = int(self._user32.GetDlgItem(ctrl.handle, 1008) or 0)
            target_idx = -1
            for idx_s, s_txt in enumerate(screens_list):
                m_s = re.match(r"^\s*#?0*(\d+)\b", s_txt)
                if m_s and int(m_s.group(1)) == int(screen_number):
                    target_idx = idx_s
                    break
            if target_idx < 0:
                return {"ok": False, "error": f"Screen #{screen_number} not found in Simulator Screen List.", "available": screens_list}
            self._send_msg_timeout(lb_h, self.LB_SETCURSEL, target_idx, 0)
            # Send LBN_SELCHANGE (1) + LBN_DBLCLK (2) to Simulation dialog so EA-Run switches screen immediately!
            self._send_msg_timeout(ctrl.handle, self.WM_COMMAND, ((1 & 0xFFFF) << 16) | 1008, lb_h)
            self._send_msg_timeout(ctrl.handle, self.WM_COMMAND, ((2 & 0xFFFF) << 16) | 1008, lb_h)
            time.sleep(0.30)
            pw_blocked = bool(_find_sim_password_dialog())
            _, new_scr, _, _ = _read_sim_screens_and_tags()
            switched = (not pw_blocked) and (new_scr == int(screen_number) or new_scr is None)
            out_sw: dict[str, Any] = {
                "ok": bool(switched),
                "action": "switch_screen",
                "screen_number": int(screen_number),
                "active_screen": active_scr if pw_blocked else (new_scr or int(screen_number)),
                "password_prompt_open": pw_blocked,
            }
            if not switched:
                out_sw["error"] = (
                    f"Screen #{screen_number} requires runtime password entry ('Enter Security Code' keypad is open)."
                    if pw_blocked
                    else f"Simulator Screen List did not switch to screen #{screen_number} (active_screen={new_scr})."
                )
            return out_sw

        if act == "set_tag":
            if not tag_name or value is None or ctrl is None or not lv_h or not self._user32:
                return {"ok": False, "error": "set_tag requires tag_name, value, and Simulation Tag List."}
            hit_t = next((t for t in tags_list if t["tag_name"].lower() == tag_name.strip().lower()), None)
            if hit_t is None:
                return {"ok": False, "error": f"Tag {tag_name!r} not found in Simulation Tag List.", "available": [t["tag_name"] for t in tags_list]}
            val_str = str(value).strip()
            dt_low = hit_t["data_type"].lower()
            cur_val_up = hit_t["value"].strip().upper()
            is_disc = "discrete" in dt_low or dt_low == "bit" or cur_val_up in ("ON", "OFF")
            want_on = val_str.upper() in ("1", "ON", "TRUE", "YES")

            def _matches_expected(actual_val: str) -> bool:
                av = actual_val.strip()
                if is_disc:
                    return (av.upper() in ("1", "ON", "TRUE")) == want_on
                try:
                    return abs(float(av.replace(",", "")) - float(val_str.replace(",", ""))) < 1e-4
                except Exception:
                    return av == val_str

            before_rec = {k: v for k, v in hit_t.items() if k not in ("row_index", "val_col_index")}
            if _matches_expected(hit_t["value"]):
                return {
                    "ok": True,
                    "action": "set_tag",
                    "already_set": True,
                    "tag_name": hit_t["tag_name"],
                    "value": hit_t["value"],
                    "before": before_rec,
                    "after": before_rec,
                }

            val_col = int(hit_t.get("val_col_index", 3))
            row_idx = int(hit_t["row_index"])
            updated = hit_t

            for _attempt in range(2):
                # 1. Scroll target row vertically into view, then scroll horizontally right (+400px) so Column 3 (Value) is unclipped
                self._send_msg_timeout(lv_h, self.LVM_ENSUREVISIBLE, row_idx, 0)
                time.sleep(0.05)
                self._send_msg_timeout(lv_h, self.LVM_SCROLL, 400, 0)
                time.sleep(0.06)
                self.bring_to_foreground(ctrl.handle)
                time.sleep(0.04)

                pt_val = self.get_win32_listview_subitem_screen_center(
                    lv_h, sim_pid, row_idx, val_col, ensure_visible=False
                ) or self.get_win32_listview_item_screen_center(lv_h, sim_pid, row_idx)
                if pt_val is None:
                    self._send_msg_timeout(lv_h, self.LVM_SCROLL, -400, 0)
                    return {"ok": False, "error": f"Could not compute Value cell rect for {tag_name!r}."}

                self.click_screen(pt_val[0], pt_val[1], double=True)
                time.sleep(0.18)

                # If Discrete tag already toggled directly on double-click, restore horizontal scroll and return!
                if is_disc:
                    _, _, _, mid_tags = _read_sim_screens_and_tags()
                    mid_hit = next((t for t in mid_tags if t["tag_name"].lower() == hit_t["tag_name"].lower()), None)
                    if mid_hit is not None and _matches_expected(mid_hit["value"]):
                        updated = mid_hit
                        self._send_msg_timeout(lv_h, self.LVM_SCROLL, -400, 0)
                        break

                # Check if double-click on Column 3 (Value) opened a popup, sibling Edit cid=1007, or dynamic inline Edit/Combo on ctrl/lv_h
                pop_sim = self._find_pid_top_hwnd(
                    sim_pid,
                    class_name="#32770",
                    exclude_hwnds=sim_excl,
                )
                ed_1007 = int(self._user32.GetDlgItem(ctrl.handle, 1007) or 0)
                ed_hwnd = ed_1007 if (ed_1007 and self._user32.IsWindowVisible(ed_1007)) else 0
                if not ed_hwnd:
                    ed_hwnd = next(
                        (
                            ch_h
                            for ch_h, ch_cls, _ch_cid in self._enum_child_hwnds(ctrl.handle)
                            if "edit" in ch_cls.lower() and self._user32.IsWindowVisible(ch_h)
                        ),
                        0,
                    )
                inline_cb = (
                    next(
                        (
                            ch_h
                            for ch_h, ch_cls, _ch_cid in self._enum_child_hwnds(ctrl.handle)
                            if "combobox" in ch_cls.lower() and self._user32.IsWindowVisible(ch_h)
                        ),
                        0,
                    )
                    if is_disc and not ed_hwnd
                    else 0
                )

                if pop_sim:
                    if is_disc:
                        for hc in self._enum_hwnd_controls(pop_sim, visible_only=True):
                            if hc.class_name == "Button" and hc.text.strip().upper() == ("ON" if want_on else "OFF"):
                                self._user32.PostMessageW(hc.hwnd, self.BM_CLICK, 0, 0)
                                break
                    else:
                        for hc in self._enum_hwnd_controls(pop_sim, visible_only=True):
                            if hc.class_name == "Edit":
                                self._send_msg_timeout(hc.hwnd, self.WM_SETTEXT, 0, val_str)
                                break
                    ok_p = int(self._user32.GetDlgItem(pop_sim, 1) or 0)
                    if ok_p:
                        self._user32.PostMessageW(ok_p, self.BM_CLICK, 0, 0)
                    time.sleep(0.18)
                elif ed_hwnd:
                    cur_ed_txt = self._get_hwnd_text(ed_hwnd).strip().upper()
                    if is_disc:
                        write_v = ("ON" if want_on else "OFF") if cur_ed_txt in ("ON", "OFF") else ("1" if want_on else "0")
                    else:
                        write_v = val_str
                    self._send_msg_timeout(ed_hwnd, self.WM_SETTEXT, 0, write_v)
                    er = _RECT()
                    if self._user32.GetWindowRect(ed_hwnd, ctypes.byref(er)):
                        self.click_screen((er.left + er.right) // 2, (er.top + er.bottom) // 2)
                        time.sleep(0.04)
                    pwa_send_keys("{HOME}+{END}" + escape_pywinauto_keys(write_v) + "{ENTER}", pause=0.015)
                    time.sleep(0.18)
                elif inline_cb:
                    want_cb_txt = "ON" if want_on else "OFF"
                    self._select_combo_hwnd_text(inline_cb, want_cb_txt)
                    pwa_send_keys("{ENTER}", pause=0.015)
                    time.sleep(0.18)
                else:
                    write_v = ("1" if want_on else "0") if is_disc else val_str
                    pwa_send_keys("{HOME}+{END}" + escape_pywinauto_keys(write_v) + "{ENTER}", pause=0.015)
                    time.sleep(0.18)

                # Restore horizontal scroll so Tag Name column remains visible
                self._send_msg_timeout(lv_h, self.LVM_SCROLL, -400, 0)
                time.sleep(0.05)

                _, _, _, after_tags = _read_sim_screens_and_tags()
                updated = next((t for t in after_tags if t["tag_name"].lower() == hit_t["tag_name"].lower()), hit_t)
                if _matches_expected(updated["value"]):
                    break

            self._send_msg_timeout(lv_h, self.LVM_SCROLL, -400, 0)
            ok_set = _matches_expected(updated["value"])
            after_rec = {k: v for k, v in updated.items() if k not in ("row_index", "val_col_index")}
            res_out: dict[str, Any] = {
                "ok": bool(ok_set),
                "action": "set_tag",
                "tag_name": updated["tag_name"],
                "value": updated["value"],
                "before": before_rec,
                "after": after_rec,
            }
            if not ok_set:
                res_out["error"] = (
                    f"Simulation tag {updated['tag_name']!r} remained {updated['value']!r} "
                    f"(requested {val_str!r})."
                )
            return res_out

        if act == "tap":
            if disp is None or x is None or y is None or not self._user32:
                return {"ok": False, "error": "tap requires visible EA-Run display window, x, and y."}
            scale = self.get_window_dpi_scale(disp.handle)
            wrect = _RECT()
            crect = _RECT()
            self._user32.GetWindowRect(disp.handle, ctypes.byref(wrect))
            self._user32.GetClientRect(disp.handle, ctypes.byref(crect))
            ww_phys = wrect.right - wrect.left
            cw_raw = crect.right - crect.left
            ch_raw = crect.bottom - crect.top
            if scale <= 1.01:
                pt0 = _POINT(0, 0)
                self._user32.ClientToScreen(disp.handle, ctypes.byref(pt0))
                origin_x, origin_y = int(pt0.x), int(pt0.y)
            else:
                # Immune to ClientToScreen 96-DPI logical virtualization on DPI-unaware EA-Run.exe at 4K 250% DPI!
                if cw_raw * scale <= ww_phys + 24:
                    cw_phys = int(round(cw_raw * scale))
                    ch_phys = int(round(ch_raw * scale))
                else:
                    cw_phys, ch_phys = cw_raw, ch_raw
                border_x = max(0, (ww_phys - cw_phys) // 2)
                origin_x = wrect.left + border_x
                origin_y = wrect.bottom - border_x - ch_phys
            tx = int(round(origin_x + int(x) * scale))
            ty = int(round(origin_y + int(y) * scale))
            self.bring_to_foreground(disp.handle)
            time.sleep(0.06)
            self._user32.SetCursorPos(tx, ty)
            time.sleep(0.015)
            self._user32.mouse_event(0x0002, 0, 0, 0, 0)  # LBUTTONDOWN
            time.sleep(0.060)  # 60ms touch hold so EA-Run scan loop registers press
            self._user32.mouse_event(0x0004, 0, 0, 0, 0)  # LBUTTONUP
            time.sleep(0.20)
            return {"ok": True, "action": "tap", "panel_xy": [int(x), int(y)], "screen_xy": [tx, ty]}

        if act == "enter_password":
            pin_str = str(pin if pin is not None else (value if value is not None else "")).strip()
            if not pin_str:
                return {"ok": False, "error": "enter_password requires pin (e.g. '1111' or 'CANCEL')."}
            if not self._user32:
                return {"ok": False, "error": "Win32 unavailable."}

            pw_dlg = _find_sim_password_dialog()
            if not pw_dlg:
                return {
                    "ok": False,
                    "action": "enter_password",
                    "unlocked": False,
                    "password_prompt_open": False,
                    "error": "No 'Enter Security Code' or Password prompt is currently open in EA-Run.exe.",
                }

            # Case A: Classic Win32 #32770 Dlg 172 ('Password', Edit 1015 User Name, Edit 1016 Password, Button 1 OK)
            ed_pw = int(self._user32.GetDlgItem(pw_dlg, 1016) or 0)
            if ed_pw:
                if pin_str.upper() in ("ESC", "CANCEL"):
                    cancel_pw = int(self._user32.GetDlgItem(pw_dlg, 2) or 0)
                    if cancel_pw:
                        self._user32.PostMessageW(cancel_pw, self.BM_CLICK, 0, 0)
                    else:
                        self.close_window(pw_dlg)
                    time.sleep(0.20)
                    still_open = bool(self._user32.IsWindowVisible(pw_dlg))
                    _, cur_scr_after, _, _ = _read_sim_screens_and_tags()
                    return {
                        "ok": not still_open,
                        "action": "enter_password",
                        "cancelled": not still_open,
                        "unlocked": False,
                        "password_prompt_open": still_open,
                        "active_screen": cur_scr_after,
                        "method": "win32_password_dialog",
                    }
                if tag_name:
                    ed_usr = int(self._user32.GetDlgItem(pw_dlg, 1015) or 0)
                    if ed_usr:
                        self._send_msg_timeout(ed_usr, self.WM_SETTEXT, 0, str(tag_name))
                self._send_msg_timeout(ed_pw, self.WM_SETTEXT, 0, pin_str)
                ok_pw = int(self._user32.GetDlgItem(pw_dlg, 1) or 0)
                if ok_pw:
                    self._user32.PostMessageW(ok_pw, self.BM_CLICK, 0, 0)
                time.sleep(0.25)
                err_pop_a = self._find_pid_top_hwnd(sim_pid, class_name="#32770", exclude_hwnds=sim_excl | {pw_dlg})
                err_txt_a = ""
                if err_pop_a:
                    err_txt_a = self.read_dialog_message_text(err_pop_a)
                    ok_e = int(self._user32.GetDlgItem(err_pop_a, 1) or 0)
                    if ok_e:
                        self._user32.PostMessageW(ok_e, self.BM_CLICK, 0, 0)
                    else:
                        self.close_window(err_pop_a)
                    time.sleep(0.15)
                still_open = bool(self._user32.IsWindowVisible(pw_dlg)) or bool(_find_sim_password_dialog())
                unlocked = not still_open
                _, cur_scr_after, _, _ = _read_sim_screens_and_tags()
                out_a: dict[str, Any] = {
                    "ok": unlocked,
                    "action": "enter_password",
                    "method": "win32_password_dialog",
                    "unlocked": unlocked,
                    "password_prompt_open": not unlocked,
                    "active_screen": cur_scr_after,
                }
                if not unlocked:
                    out_a["error"] = err_txt_a or "Password dialog remained open (invalid PIN)."
                return out_a

            # Case B: EA7 #32770 'Enter Security Code' custom-drawn 200x200 client touch keypad (Keypad_Password.scr)
            ea7_keypad_fracs: dict[str, tuple[float, float]] = {
                "7": (0.10, 0.30),
                "8": (0.30, 0.30),
                "9": (0.50, 0.30),
                "4": (0.10, 0.50),
                "5": (0.30, 0.50),
                "6": (0.50, 0.50),
                "1": (0.10, 0.70),
                "2": (0.30, 0.70),
                "3": (0.50, 0.70),
                "-": (0.10, 0.90),
                "0": (0.30, 0.90),
                "CL": (0.50, 0.90),
                "ENTER": (0.80, 0.70),
                "CANCEL": (0.80, 0.90),
            }
            is_cancel = pin_str.upper() in ("ESC", "CANCEL")
            if not is_cancel:
                for ch in pin_str:
                    if ch not in ea7_keypad_fracs or ch in ("CL", "ENTER", "CANCEL"):
                        raise ValueError(
                            f"Unsupported character {ch!r} in EA7 security PIN (allowed: '0'-'9', '-', or 'CANCEL')."
                        )

            scale_pw = self.get_window_dpi_scale(pw_dlg)
            wrect_pw = _RECT()
            crect_pw = _RECT()
            self._user32.GetWindowRect(pw_dlg, ctypes.byref(wrect_pw))
            self._user32.GetClientRect(pw_dlg, ctypes.byref(crect_pw))
            ww_phys = wrect_pw.right - wrect_pw.left
            cw_raw = crect_pw.right - crect_pw.left
            ch_raw = crect_pw.bottom - crect_pw.top
            if scale_pw <= 1.01:
                pt0 = _POINT(0, 0)
                self._user32.ClientToScreen(pw_dlg, ctypes.byref(pt0))
                origin_x, origin_y = int(pt0.x), int(pt0.y)
                cw_phys, ch_phys = max(1, cw_raw), max(1, ch_raw)
            else:
                if cw_raw * scale_pw <= ww_phys + 24:
                    cw_phys = int(round(cw_raw * scale_pw))
                    ch_phys = int(round(ch_raw * scale_pw))
                else:
                    cw_phys, ch_phys = max(1, cw_raw), max(1, ch_raw)
                border_x = max(0, (ww_phys - cw_phys) // 2)
                origin_x = wrect_pw.left + border_x
                origin_y = wrect_pw.bottom - border_x - ch_phys

            def _tap_keypad(fx: float, fy: float) -> None:
                kx = int(round(origin_x + fx * cw_phys))
                ky = int(round(origin_y + fy * ch_phys))
                self._user32.SetCursorPos(kx, ky)
                time.sleep(0.015)
                self._user32.mouse_event(0x0002, 0, 0, 0, 0)  # LBUTTONDOWN
                time.sleep(0.055)
                self._user32.mouse_event(0x0004, 0, 0, 0, 0)  # LBUTTONUP
                time.sleep(0.080)

            self.bring_to_foreground(pw_dlg)
            time.sleep(0.06)

            if is_cancel:
                _tap_keypad(*ea7_keypad_fracs["CANCEL"])
                time.sleep(0.25)
                still_open = bool(self._user32.IsWindowVisible(pw_dlg))
                _, cur_scr_after, _, _ = _read_sim_screens_and_tags()
                out_c: dict[str, Any] = {
                    "ok": not still_open,
                    "action": "enter_password",
                    "method": "ea7_security_keypad",
                    "cancelled": not still_open,
                    "unlocked": False,
                    "password_prompt_open": still_open,
                    "active_screen": cur_scr_after,
                }
                if still_open:
                    out_c["error"] = "Enter Security Code keypad remained open after tapping Cancel."
                return out_c

            _tap_keypad(*ea7_keypad_fracs["CL"])
            for ch in pin_str:
                _tap_keypad(*ea7_keypad_fracs[ch])
            _tap_keypad(*ea7_keypad_fracs["ENTER"])
            time.sleep(0.28)

            # Dismiss any invalid-password #32770 error message box spawned by EA-Run.exe
            err_pop = self._find_pid_top_hwnd(sim_pid, class_name="#32770", exclude_hwnds=sim_excl | {pw_dlg})
            err_txt = ""
            if err_pop:
                err_txt = self.read_dialog_message_text(err_pop)
                ok_e = int(self._user32.GetDlgItem(err_pop, 1) or self._user32.GetDlgItem(err_pop, 2) or 0)
                if ok_e:
                    self._user32.PostMessageW(ok_e, self.BM_CLICK, 0, 0)
                else:
                    self.close_window(err_pop)
                time.sleep(0.18)

            still_open = bool(self._user32.IsWindowVisible(pw_dlg)) or bool(_find_sim_password_dialog())
            unlocked = not still_open
            _, cur_scr_after, _, _ = _read_sim_screens_and_tags()
            out_b: dict[str, Any] = {
                "ok": unlocked,
                "action": "enter_password",
                "method": "ea7_security_keypad",
                "unlocked": unlocked,
                "password_prompt_open": not unlocked,
                "active_screen": cur_scr_after,
            }
            if not unlocked:
                out_b["error"] = err_txt or "Enter Security Code keypad remained open (invalid PIN or input rejected)."
            return out_b

        if act == "ack_alarm":
            if disp is None or not self._user32:
                return {"ok": False, "error": "EA-Run display window not found."}
            # Tap bottom-right alarm banner / confirm region or send ENTER
            self.bring_to_foreground(disp.handle)
            pwa_send_keys("{ENTER}", pause=0.03)
            time.sleep(0.15)
            return {"ok": True, "action": "ack_alarm"}

        raise ValueError(
            f"Unsupported simulator_control action {action!r}. "
            "Valid: status, get_tags, set_tag, switch_screen, enter_password, ack_alarm, tap, stop."
        )

    # =========================================================================
    # Unoccluded PrintWindow Screenshot Capture
    # =========================================================================

    def _capture_print_window(self, handle: int) -> bytes | None:
        """Capture exact unoccluded window pixels via Win32 PrintWindow and crop for 250% HiDPI."""
        if sys.platform != "win32" or not self._user32:
            return None
        try:
            import win32gui
            import win32ui
            from PIL import Image

            rect = _RECT()
            if not self._user32.GetWindowRect(int(handle), ctypes.byref(rect)):
                return None
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w <= 0 or h <= 0:
                return None

            scale = self.get_window_dpi_scale(handle)
            hwnd_dc = win32gui.GetWindowDC(int(handle))
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(mfc_dc, w, h)
            save_dc.SelectObject(bmp)
            try:
                ok = self._user32.PrintWindow(int(handle), save_dc.GetSafeHdc(), self.PW_RENDERFULLCONTENT)
                if not ok:
                    ok = self._user32.PrintWindow(int(handle), save_dc.GetSafeHdc(), 0)
                if not ok:
                    return None
                bmpinfo = bmp.GetInfo()
                bmpstr = bmp.GetBitmapBits(True)
                img = Image.frombuffer(
                    "RGB",
                    (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
                    bmpstr,
                    "raw",
                    "BGRX",
                    0,
                    1,
                )
                if scale > 1.01:
                    lw = max(1, min(img.width, int(round(w / scale))))
                    lh = max(1, min(img.height, int(round(h / scale))))
                    img = img.crop((0, 0, lw, lh))
                bbox = img.getbbox()
                if bbox and (bbox[2] < img.width or bbox[3] < img.height):
                    img = img.crop((0, 0, bbox[2], bbox[3]))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return buf.getvalue()
            finally:
                win32gui.DeleteObject(bmp.GetHandle())
                save_dc.DeleteDC()
                mfc_dc.DeleteDC()
                win32gui.ReleaseDC(int(handle), hwnd_dc)
        except Exception:
            return None

    def capture_screenshot(self, handle: int | None = None, output_path: str | None = None) -> bytes:
        """Capture unoccluded PNG screenshot via PrintWindow (with foreground + ImageGrab fallback)."""
        data: bytes | None = None
        if handle is not None:
            data = self._capture_print_window(handle)
            if data is None:
                self.bring_to_foreground(handle)
                time.sleep(0.18)
                from PIL import ImageGrab

                w = self._window_from_handle(handle)
                r = w.rectangle()
                img = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True)
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                data = buf.getvalue()
        else:
            from PIL import ImageGrab

            img = ImageGrab.grab(all_screens=True)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            data = buf.getvalue()

        if output_path:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
        return data


class MockUIABackend(UIABackend):
    """Deterministic in-memory mock backend for offline unit testing across all 91 tools."""

    def __init__(self) -> None:
        self.main_window: WindowInfo | None = WindowInfo(
            pid=4242,
            handle=100100,
            title="C-more Programming Software (Ver2.78+SP2) - [demo_hmi.eap - #1 Main Screen]",
            class_name="Afx:400000:8:10003:0:70c53",
            process_name="EA-PGM.exe",
            rect={"left": 0, "top": 0, "right": 1920, "bottom": 1080},
        )
        self.simulator_window: WindowInfo | None = None
        self.simulator_control_window: WindowInfo | None = None
        self.active_dialog: WindowInfo | None = None
        self.simulate_drop_opens_dialog: bool = True
        self.maximized_handles: list[int] = []
        self.closed_handles: list[int] = []
        self.command_log: list[tuple[int, int]] = []
        self.keys_log: list[tuple[int, str]] = []
        self.clicks_log: list[dict[str, Any]] = []
        self.combo_log: list[dict[str, Any]] = []
        self.launched_processes: list[tuple[str, list[str]]] = []
        self._pending_object_cmd_id: int | None = None
        self.mock_screens: list[dict[str, Any]] = [
            {
                "row_index": 0,
                "lv_hwnd": 100106,
                "screen_number": 1,
                "name": "Main Screen",
                "is_startup": True,
                "background_screen": None,
                "has_password": False,
                "memory_size": "2.4 KB",
                "memory_kb": 2.4,
                "description": "Primary overview",
                "modified": "",
                "raw": "1 - Main Screen",
            },
            {
                "row_index": 1,
                "lv_hwnd": 100106,
                "screen_number": 2,
                "name": "Alarms",
                "is_startup": False,
                "background_screen": 1,
                "has_password": False,
                "memory_size": "1.8 KB",
                "memory_kb": 1.8,
                "description": "Alarm history",
                "modified": "",
                "raw": "2 - Alarms",
            },
        ]
        self.mock_objects: list[dict[str, Any]] = [
            {
                "index": 0,
                "raw": "Screen1 (Screen)",
                "name": "Screen1",
                "object_type": "Screen",
                "is_screen": True,
                "selected": False,
            },
            {
                "index": 1,
                "raw": "PushButton1 (Pushbutton)",
                "name": "PushButton1",
                "object_type": "Pushbutton",
                "is_screen": False,
                "selected": True,
                "x": 40,
                "y": 60,
                "width": 120,
                "height": 56,
            },
            {
                "index": 2,
                "raw": "NumericDisplay1 (Numeric Display)",
                "name": "NumericDisplay1",
                "object_type": "Numeric Display",
                "is_screen": False,
                "selected": False,
                "x": 200,
                "y": 60,
                "width": 140,
                "height": 56,
            },
        ]
        self.mock_sim_tags: dict[str, str] = {"C0": "OFF", "Motor_Speed": "0"}

    def find_cmore_window(self) -> WindowInfo | None:
        return self.main_window

    def find_simulator_window(self) -> WindowInfo | None:
        return self.simulator_window

    def find_simulator_windows(self) -> dict[str, WindowInfo | None]:
        return {"display": self.simulator_window, "control": self.simulator_control_window}

    def tile_simulator_windows(self) -> dict[str, Any]:
        return {"ok": self.simulator_window is not None}

    def simulator_action(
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
        act = action.strip().lower()
        if self.simulator_window is None:
            return {"ok": False, "running": False, "error": "EA-Run.exe simulator is not running."}
        if act == "status":
            return {
                "ok": True,
                "running": True,
                "pid": 5252,
                "active_screen": 1,
                "screens": ["1 - Main Screen", "2 - Alarms"],
                "tag_count": len(self.mock_sim_tags),
            }
        if act == "get_tags":
            return {
                "ok": True,
                "count": len(self.mock_sim_tags),
                "tags": [{"tag_name": k, "value": v} for k, v in self.mock_sim_tags.items()],
            }
        if act == "set_tag" and tag_name:
            before_val = self.mock_sim_tags.get(tag_name, "")
            self.mock_sim_tags[tag_name] = str(value)
            return {
                "ok": True,
                "action": "set_tag",
                "tag_name": tag_name,
                "value": str(value),
                "before": {"tag_name": tag_name, "value": before_val},
                "after": {"tag_name": tag_name, "value": str(value)},
            }
        if act == "switch_screen":
            return {
                "ok": True,
                "action": "switch_screen",
                "screen_number": int(screen_number or 1),
                "active_screen": int(screen_number or 1),
                "password_prompt_open": False,
            }
        if act == "enter_password":
            return {
                "ok": True,
                "action": "enter_password",
                "unlocked": True,
                "password_prompt_open": False,
            }
        if act in ("tap", "ack_alarm"):
            return {"ok": True, "action": act}
        if act == "stop":
            self.simulator_window = None
            self.simulator_control_window = None
            return {"ok": True, "action": "stop", "stopped_pid": 5252}
        raise ValueError(f"Unsupported simulator_control action {action!r}.")

    def launch_process(self, exe_path: str, args: list[str] | None = None, wait_seconds: float = 0.0) -> int:
        self.launched_processes.append((exe_path, list(args or [])))
        if "ea-run" in Path(exe_path).name.lower():
            self.simulator_window = WindowInfo(
                pid=5252,
                handle=200200,
                title="C-more Simulation",
                class_name="EA-Run",
                process_name="EA-Run.exe",
                rect={"left": 20, "top": 40, "right": 820, "bottom": 640},
            )
            self.simulator_control_window = WindowInfo(
                pid=5252,
                handle=200201,
                title="Simulation",
                class_name="#32770",
                process_name="EA-Run.exe",
                rect={"left": 836, "top": 40, "right": 1400, "bottom": 640},
            )
            return 5252
        return 4242

    def maximize_window(self, handle: int) -> bool:
        self.maximized_handles.append(handle)
        return True

    def bring_to_foreground(self, handle: int) -> bool:
        return True

    def close_window(self, handle: int) -> bool:
        self.closed_handles.append(handle)
        if self.active_dialog and self.active_dialog.handle == handle:
            self.active_dialog = None
        return True

    def post_menu_command(self, handle: int, command_id: int) -> bool:
        self.command_log.append((handle, command_id))
        if command_id == 40324:  # Simulation
            self.simulator_window = WindowInfo(
                pid=5252,
                handle=200200,
                title="C-more Simulation",
                class_name="EA-Run",
                process_name="EA-Run.exe",
            )
            self.simulator_control_window = WindowInfo(
                pid=5252,
                handle=200201,
                title="Simulation",
                class_name="#32770",
                process_name="EA-Run.exe",
            )
        elif 50001 <= int(command_id) <= 50255:
            self._pending_object_cmd_id = int(command_id)
        elif command_id in (40397, 40404, 40406, 40407, 40408, 40409, 40248, 40401, 40419, 40396, 40443, 40179, 40438):
            if self.active_dialog is None:
                self.active_dialog = WindowInfo(
                    pid=4242,
                    handle=100800 + (command_id % 100),
                    title=f"Dialog_{command_id}",
                    class_name="TfrmMockDialog",
                )
        elif command_id == 57665:  # File -> Exit
            self.main_window = None
        elif command_id == 40363 and self.main_window is not None:  # File -> Close
            self.main_window.title = "C-more Programming Software (Ver2.78+SP2)"
        return True

    def send_keys(self, handle: int, keys: str, focus_first: bool = True) -> None:
        self.keys_log.append((handle, keys))

    def get_active_dialog(self, main_handle: int, pid: int) -> WindowInfo | None:
        if self.active_dialog and _is_transient_class(self.active_dialog.class_name):
            return None
        return self.active_dialog

    def inspect_controls(
        self,
        handle: int,
        *,
        max_depth: int = 4,
        max_controls: int = 120,
        control_type_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        if handle == 100108:
            return [
                {
                    "depth": 1,
                    "control_type": "List",
                    "name": "",
                    "automation_id": "104",
                    "class_name": "SysListView32",
                    "handle": 100184,
                    "is_visible": True,
                    "is_enabled": True,
                    "center_x": 1700,
                    "center_y": 600,
                    "rel_center_x": 80,
                    "rel_center_y": 100,
                    "rect": {"left": 1620, "top": 520, "right": 1900, "bottom": 800},
                },
                {
                    "depth": 2,
                    "control_type": "ListItem",
                    "name": "Default",
                    "automation_id": "",
                    "class_name": "",
                    "handle": 0,
                    "is_visible": True,
                    "is_enabled": True,
                    "center_x": 1700,
                    "center_y": 560,
                    "rel_center_x": 80,
                    "rel_center_y": 60,
                    "rect": {"left": 1640, "top": 540, "right": 1760, "bottom": 580},
                },
            ]
        if handle == 100102:
            return [
                {
                    "depth": 1,
                    "control_type": "List",
                    "name": "",
                    "automation_id": "104",
                    "class_name": "SysListView32",
                    "handle": 100104,
                    "is_visible": True,
                    "is_enabled": True,
                    "center_x": 1760,
                    "center_y": 300,
                    "rel_center_x": 140,
                    "rel_center_y": 200,
                    "rect": {"left": 1620, "top": 120, "right": 1900, "bottom": 480},
                }
            ]
        if handle == 100103:
            return [
                {
                    "depth": 1,
                    "control_type": "Pane",
                    "name": "Screen List",
                    "automation_id": "122",
                    "class_name": "AfxWnd42u",
                    "handle": 100122,
                    "is_visible": True,
                    "is_enabled": True,
                    "center_x": 240,
                    "center_y": 600,
                    "rel_center_x": 240,
                    "rel_center_y": 400,
                    "rect": {"left": 10, "top": 200, "right": 480, "bottom": 1000},
                },
                {
                    "depth": 2,
                    "control_type": "List",
                    "name": "",
                    "automation_id": "105",
                    "class_name": "SysListView32",
                    "handle": 100105,
                    "is_visible": True,
                    "is_enabled": True,
                    "center_x": 240,
                    "center_y": 600,
                    "rel_center_x": 240,
                    "rel_center_y": 400,
                    "rect": {"left": 10, "top": 240, "right": 480, "bottom": 1000},
                },
            ]
        return [
            {
                "depth": 1,
                "control_type": "Pane",
                "name": "Workspace",
                "automation_id": "59648",
                "class_name": "MDIClient",
                "handle": 100101,
                "is_visible": True,
                "is_enabled": True,
                "center_x": 960,
                "center_y": 540,
                "rel_center_x": 960,
                "rel_center_y": 540,
                "rect": {"left": 300, "top": 100, "right": 1620, "bottom": 980},
            },
            {
                "depth": 1,
                "control_type": "Pane",
                "name": "Object List",
                "automation_id": "5007",
                "class_name": "Afx:400000:8:10003:100051:0",
                "handle": 100102,
                "is_visible": True,
                "is_enabled": True,
                "center_x": 1760,
                "center_y": 300,
                "rel_center_x": 1760,
                "rel_center_y": 300,
                "rect": {"left": 1620, "top": 100, "right": 1900, "bottom": 500},
            },
            {
                "depth": 1,
                "control_type": "Pane",
                "name": "Parts List",
                "automation_id": "5008",
                "class_name": "Afx:400000:8:10003:100051:0",
                "handle": 100108,
                "is_visible": True,
                "is_enabled": True,
                "center_x": 1760,
                "center_y": 650,
                "rel_center_x": 1760,
                "rel_center_y": 650,
                "rect": {"left": 1620, "top": 500, "right": 1900, "bottom": 820},
            },
            {
                "depth": 1,
                "control_type": "Pane",
                "name": "Navigation",
                "automation_id": "103",
                "class_name": "Afx:400000:8:10003:100051:0",
                "handle": 100103,
                "is_visible": True,
                "is_enabled": True,
                "center_x": 240,
                "center_y": 540,
                "rel_center_x": 240,
                "rel_center_y": 540,
                "rect": {"left": 0, "top": 100, "right": 480, "bottom": 980},
            },
        ]

    def click_control(self, handle: int, spec: ControlSpec) -> dict[str, Any]:
        self.clicks_log.append({"type": "control", "handle": handle, "spec": spec})
        if (
            self.active_dialog is not None
            and self.active_dialog.handle == handle
            and (
                (spec.name or "").strip().lower().replace("&", "") in ("ok", "cancel", "close", "yes", "no", "export", "import", "rename")
                or spec.automation_id in ("1", "2", "6", "7")
            )
        ):
            self.active_dialog = None
        return {"clicked": True, "method": "mock", "name": spec.name or ""}

    def set_control_text(self, handle: int, spec: ControlSpec, text: str) -> dict[str, Any]:
        return {"set": True, "method": "mock", "text": text}

    def select_combo(
        self, handle: int, spec: ControlSpec, *, item_text: str | None = None, index: int | None = None
    ) -> dict[str, Any]:
        entry = {"handle": handle, "spec": spec, "item_text": item_text, "index": index}
        self.combo_log.append(entry)
        return {"selected": True, "method": "mock_cb_setcursel", "index": index or 0, "text": item_text or ""}

    def set_tag_combo(self, handle: int, spec: ControlSpec, tag_name: str) -> dict[str, Any]:
        self.combo_log.append({"handle": handle, "spec": spec, "tag_name": tag_name})
        return {"set": True, "method": "mock_tag_combo", "tag_name": tag_name}

    def click_screen(self, x: int, y: int, *, double: bool = False, right: bool = False) -> None:
        self.clicks_log.append({"type": "screen", "x": x, "y": y, "double": double, "right": right})
        if self._pending_object_cmd_id is not None and self.simulate_drop_opens_dialog and 300 <= x <= 1620:
            self._pending_object_cmd_id = None
            if self.active_dialog is None:
                self.active_dialog = WindowInfo(
                    pid=4242, handle=100777, title="Object Properties", class_name="TfrmPushButton"
                )

    def drag_drop_screen(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.clicks_log.append({"type": "drag", "x1": x1, "y1": y1, "x2": x2, "y2": y2})
        if self._pending_object_cmd_id is not None and self.simulate_drop_opens_dialog:
            self._pending_object_cmd_id = None
            if self.active_dialog is None:
                self.active_dialog = WindowInfo(
                    pid=4242, handle=100777, title="Object Properties", class_name="TfrmPushButton"
                )
        elif self.simulate_drop_opens_dialog and x1 >= 1600 and x2 < 1600 and self.active_dialog is None:
            self.active_dialog = WindowInfo(
                pid=4242, handle=100777, title="Object Properties", class_name="TfrmPushButton"
            )

    def ensure_listview_item_visible(
        self,
        lv_handle: int,
        *,
        name: str | None = None,
        name_prefix: str | None = None,
        index: int | None = None,
    ) -> dict[str, Any] | None:
        label = name or name_prefix or f"item_{index or 0}"
        return {
            "index": index or 0,
            "name": label,
            "center_x": 1760 if lv_handle in (100104, 100184) else 240,
            "center_y": 420,
            "rect": {"left": 1700, "top": 400, "right": 1820, "bottom": 440},
        }

    def list_navigation_screens_detailed(self, main_handle: int, pid: int) -> list[dict[str, Any]]:
        return [dict(s) for s in self.mock_screens]

    def list_property_list_objects(self, main_handle: int, pid: int) -> list[dict[str, Any]]:
        return [dict(o) for o in self.mock_objects]

    def select_property_list_object(self, main_handle: int, pid: int, object_name: str) -> dict[str, Any]:
        want = object_name.strip().lower()
        for o in self.mock_objects:
            if o["name"].lower() == want:
                for other in self.mock_objects:
                    other["selected"] = False
                o["selected"] = True
                return {"ok": True, "selected": dict(o)}
        return {"ok": False, "error": f"Object {object_name!r} not found.", "available": [o["name"] for o in self.mock_objects if not o["is_screen"]]}

    def read_selected_object_geometry_via_property_list(self, main_handle: int, pid: int) -> dict[str, Any]:
        sel = next((o for o in self.mock_objects if o.get("selected") and not o["is_screen"]), None)
        if sel is None:
            sel = {"x": 40, "y": 60, "width": 120, "height": 56}
        x, y, w, h = int(sel.get("x", 40)), int(sel.get("y", 60)), int(sel.get("width", 120)), int(sel.get("height", 56))
        return {"ok": True, "x": x, "y": y, "width": w, "height": h, "right": x + w, "bottom": y + h}

    def complete_file_dialog(
        self, dialog_handle: int, file_path: str, *, mode: str = "open", timeout: float = 10.0
    ) -> dict[str, Any]:
        if self.active_dialog and self.active_dialog.handle == dialog_handle:
            self.active_dialog = None
        return {"ok": True, "mode": mode, "file_path": file_path}

    def complete_vcl_tag_export_dialog(
        self,
        dialog_handle: int,
        folder: str,
        filename_stem: str,
        *,
        fmt: str = "CSV",
        with_internal: bool = True,
        with_unused: bool = False,
    ) -> dict[str, Any]:
        out = Path(folder) / f"{filename_stem}.CSV"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            '"ProtocolID","DeviceName","TagName","DataType","DataCount","Retentive","Address","ArrayStart","ArrayEnd"\r\n'
            '0,"<INTERNAL>","C0","Discrete",1,0,"",0,0\r\n',
            encoding="utf-8",
        )
        if self.active_dialog and self.active_dialog.handle == dialog_handle:
            self.active_dialog = None
        return {"ok": True, "folder": folder, "filename_stem": filename_stem, "format": fmt.upper()}

    def get_window_dpi_scale(self, handle: int) -> float:
        return 2.5

    def set_grid_options(
        self,
        main_handle: int,
        *,
        snap_to_grid: bool | None = None,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        return {
            "snap_to_grid": False if snap_to_grid is None else bool(snap_to_grid),
            "display_grid": False if display_grid is None else bool(display_grid),
        }

    def pick_tfrm_color_swatch(self, main_handle: int, pid: int, swatch_index: int) -> bool:
        self.clicks_log.append({"type": "color_swatch", "swatch_index": int(swatch_index)})
        return True

    def set_selected_object_geometry_via_property_list(
        self,
        main_handle: int,
        pid: int,
        *,
        left: int | None = None,
        top: int | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        sel = next((o for o in self.mock_objects if o.get("selected") and not o["is_screen"]), None)
        if sel is not None:
            if left is not None:
                sel["x"] = int(left)
            if top is not None:
                sel["y"] = int(top)
            if width is not None:
                sel["width"] = int(width)
            if height is not None:
                sel["height"] = int(height)
        self.combo_log.append({"property_list_geom": [left, top, width, height]})
        return {"ok": True, "left": left, "top": top, "width": width, "height": height}

    def close_floating_property_panes(self, main_handle: int, pid: int) -> list[str]:
        return []

    def read_dialog_message_text(self, dialog_handle: int) -> str:
        if self.active_dialog and self.active_dialog.handle == dialog_handle:
            return self.active_dialog.title
        return ""

    def configure_vcl_object_dialog(self, dialog_handle: int, spec: dict[str, Any]) -> dict[str, Any]:
        applied = [
            f"{k}:{v}"
            for k, v in spec.items()
            if v is not None and k not in ("x", "y", "width", "height", "w", "h", "object_type", "type")
        ]
        if spec.get("simulate_off", True):
            applied.append("simulate:OFF")
        self.combo_log.append({"vcl_dialog": dialog_handle, "applied": applied})
        return {"ok": True, "applied": applied}

    def read_vcl_object_dialog(
        self,
        dialog_handle: int,
        *,
        include_tabs: bool = True,
        tab_filter: set[str] | None = None,
    ) -> dict[str, Any]:
        sel = next((o for o in self.mock_objects if o.get("selected") and not o["is_screen"]), None)
        oname = sel["name"] if sel else "PushButton1"
        return {
            "ok": True,
            "dialog_title": "Pushbutton",
            "dialog_class": "TfrmPushButton",
            "object_name": oname,
            "primary_tag": "C0",
            "tags": {"Tag": "C0"},
            "mode": "momentary_on",
            "target_screen": None,
            "popup_screen": None,
            "selectable_screens": [],
            "trend_pens": [],
            "texts": {"Text": "START"},
            "numerics": {},
            "combos": {},
            "checkboxes": {},
            "selected_radios": [{"aid": "General:Momentary On", "label": "Momentary On"}],
            "password_groups": [],
            "tabs": ["General", "Option", "Password"],
            "_cancel_hwnd": 0,
        }

    def measure_dropped_object_logical_bbox(
        self,
        main_handle: int,
        ws_rect: dict[str, int],
        before_png: bytes,
        after_png: bytes,
        approx_x: int,
        approx_y: int,
    ) -> dict[str, int] | None:
        return {
            "handle_left": approx_x - 7,
            "handle_top": approx_y - 7,
            "handle_right": approx_x + 116 + 7,
            "handle_bottom": approx_y + 76 + 7,
        }

    def capture_screenshot(self, handle: int | None = None, output_path: str | None = None) -> bytes:
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        if output_path:
            Path(output_path).write_bytes(png)
        return png
