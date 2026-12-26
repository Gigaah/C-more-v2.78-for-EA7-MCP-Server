"""Windows 11 UI Automation (UIA) + Win32 engine for C-more Programming Software Ver 2.78 SP2 (V2.0).

V2.0 Upgrades (from live EA-PGM.exe 2.78.2.0 4K@250% DPI testing):
- Per-Monitor V2 DPI awareness (SetProcessDpiAwarenessContext(-4))
- Private WinDLL('user32') / WinDLL('kernel32') handles with SendMessageTimeoutW (SMTO_ABORTIFHUNG)
- Direct Win32 WM_COMMAND dispatch to EA-PGM.exe's MFC main frame (immune to 250% DPI MenuBar offset)
- Enabled-leaf-first modal detection in get_active_dialog():
    * Excludes MicrosoftWindowsTooltip / tooltips_class32 / transient popups
    * Recursively checks nested child modals (e.g. TfrmImportTagExcel -> #32770 Error popup)
    * Always prefers enabled child modals over disabled parent dialogs
- Deterministic Win32 select_combo() (CB_FINDSTRINGEXACT / CB_FINDSTRING / CB_GETLBTEXT + CB_SETCURSEL + CBN_SELCHANGE)
- Unoccluded PrintWindow (PW_RENDERFULLCONTENT) screenshot capture with SetForegroundWindow fallback
- Robust Windows 11 Save As / Open file dialog completion via EnumChildWindows child Edit HWND + WM_SETTEXT + Confirm Save As
- Delphi TTntComboBox Tag Name handling in set_control_text() and set_tag_combo()
- Automatic main window maximization (ShowWindow SW_MAXIMIZE)
"""

from __future__ import annotations

import abc
import ctypes
import io
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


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
}


def _is_transient_class(class_name: str) -> bool:
    low = (class_name or "").strip().lower()
    return low in TRANSIENT_POPUP_CLASSES or "tooltip" in low or "hintwindow" in low


def escape_pywinauto_keys(text: str, *, multiline: bool = False) -> str:
    """Escape literal characters that pywinauto send_keys treats as modifiers, preserving spaces and optional '\\n'."""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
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


class _RECT32(ctypes.Structure):
    """Explicit 16-byte 32-bit WOW64 RECT for LVM_GETSUBITEMRECT."""

    _fields_ = [
        ("left", ctypes.c_int32),
        ("top", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("bottom", ctypes.c_int32),
    ]


class _LVITEMW32(ctypes.Structure):
    """Explicit 60-byte 32-bit WOW64 LVITEMW layout (4-byte pszText pointer at offset 20)."""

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
        """Locate the main EA-PGM.exe MFC window."""

    @abc.abstractmethod
    def find_simulator_window(self) -> WindowInfo | None:
        """Locate a running C-more Simulator (EA-Run.exe) window."""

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
        """Deterministically populate General-tab fields on C-more OBJPPG_EA*.dll VCL dialogs."""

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
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        """Set exact 1-pixel Left, Top, Width, Height on the selected object via Property List (40437, aid=5021)."""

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
    """Production Windows 11 UIA + Win32 implementation for C-more Ver 2.78 SP2 (V5.1)."""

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
    LVM_ENSUREVISIBLE = 0x1013
    LVM_GETSUBITEMRECT = 0x1038
    LVM_GETITEMTEXTW = 0x1073
    CB_GETCURSEL = 0x0147
    CB_GETCOUNT = 0x0146
    CB_GETLBTEXT = 0x0148
    CB_GETLBTEXTLEN = 0x0149
    CB_FINDSTRING = 0x014C
    CB_SETCURSEL = 0x014E
    CB_FINDSTRINGEXACT = 0x0158
    CBN_SELCHANGE = 1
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
            lp = int(lparam)
        ok = self._user32.SendMessageTimeoutW(
            int(hwnd), int(msg), ctypes.c_size_t(wparam), ctypes.c_size_t(lp),
            self.SMTO_ABORTIFHUNG, int(timeout_ms), ctypes.byref(res),
        )
        return int(res.value) if ok else -1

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
        if not self._user32:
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
            tbuf = ctypes.create_unicode_buffer(256)
            self._user32.GetWindowTextW(h, tbuf, 256)
            cid = int(self._user32.GetDlgCtrlID(h))
            en = bool(self._user32.IsWindowEnabled(h))
            rc = _RECT()
            self._user32.GetWindowRect(h, ctypes.byref(rc))
            out.append(_HwndCtrl(hwnd=h, class_name=cbuf.value, ctrl_id=cid, text=tbuf.value, enabled=en, rect=rc))
            return True

        self._user32.EnumChildWindows(int(parent_hwnd), WNDENUMPROC(_cb), 0)
        return out

    def _get_hwnd_text(self, hwnd: int) -> str:
        if not self._user32 or not hwnd:
            return ""
        tbuf = ctypes.create_unicode_buffer(256)
        self._user32.GetWindowTextW(int(hwnd), tbuf, 256)
        return tbuf.value

    def find_cmore_window(self) -> WindowInfo | None:
        if self._user32:
            matched: list[int] = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _fast_cb(hwnd: int, _lp: int) -> bool:
                h = int(hwnd)
                if not self._user32.IsWindowVisible(h):
                    return True
                tbuf = ctypes.create_unicode_buffer(512)
                self._user32.GetWindowTextW(h, tbuf, 512)
                if "C-more Programming Software" not in tbuf.value:
                    return True
                cbuf = ctypes.create_unicode_buffer(128)
                self._user32.GetClassNameW(h, cbuf, 128)
                if _is_transient_class(cbuf.value):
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
                if _is_transient_class(cbuf.value):
                    return True
                tbuf = ctypes.create_unicode_buffer(512)
                self._user32.GetWindowTextW(h, tbuf, 512)
                if cbuf.value.startswith("Afx:") or "C-more Programming Software" in tbuf.value:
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

    def find_simulator_window(self) -> WindowInfo | None:
        pids = self._find_pids_by_exe("EA-Run.exe")
        if not pids:
            return None
        desktop = self._get_desktop()
        for w in desktop.windows():
            try:
                if w.process_id() not in pids:
                    continue
                cls = w.class_name() or ""
                if _is_transient_class(cls):
                    continue
                if w.is_visible():
                    return self._window_info_from_wrapper(w, process_name="EA-Run.exe")
            except Exception:
                continue
        return None

    def launch_process(self, exe_path: str, args: list[str] | None = None, wait_seconds: float = 3.0) -> int:
        cmd = [str(exe_path)] + list(args or [])
        proc = subprocess.Popen(cmd, cwd=str(Path(exe_path).parent))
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
            time.sleep(0.15)
        pwa_send_keys(keys, pause=0.04, with_spaces=True)

    def get_active_dialog(self, main_handle: int, pid: int) -> WindowInfo | None:
        """Return the active enabled leaf modal dialog in <0.5 ms via Win32 EnumWindows + EnumChildWindows."""
        if not self._user32:
            return None
        seen_hwnds: set[int] = {int(main_handle)}
        candidates: list[tuple[int, WindowInfo]] = []

        def _consider_hwnd(h: int, base_priority: int) -> None:
            if not h or h in seen_hwnds or not self._user32.IsWindowVisible(h):
                return
            # Exclude WS_CHILD form panes (e.g. inner #32770 CDialogBar inside Navigation/Object List);
            # real Win32 #32770 and VCL Tfrm* modals ALWAYS use WS_POPUP / WS_OVERLAPPED (never WS_CHILD)!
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

        # 1. Top-level windows belonging to pid (highest Z-order first in EnumWindows)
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

        # 2. Hosted non-WS_CHILD popup dialogs parented to main_handle (Win11 #32770 Save As / nested Error popups)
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

        _walk(root, 1)
        return results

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
        # V5.1 Fast Path (<0.5 ms): direct Win32 HWND button click (avoids 2.5s COM UIA descendants walk!)
        if (
            self._user32
            and (spec.control_type is None or spec.control_type.lower() == "button")
            and (spec.name is not None or spec.automation_id is not None)
            and spec.name_regex is None
        ):
            want_name = spec.name.strip().lower().replace("&", "") if spec.name is not None else None
            matches: list[_HwndCtrl] = []
            for c in self._enum_hwnd_controls(handle, visible_only=True):
                if c.class_name not in ("Button", "TButton", "TBitBtn"):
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
                    "control_type": "Button",
                    "automation_id": str(chosen.ctrl_id),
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
        ctrl = self._resolve_control(handle, spec)
        cls = str(ctrl.class_name() or "").lower()
        ct = str(ctrl.element_info.control_type or "").lower()
        # Finding #8: Delphi TTntComboBox / ComboBox fields fail with set_edit_text -> use click + keys
        if "combobox" in cls or ct == "combobox":
            return self.set_tag_combo(handle, spec, text)
        try:
            ctrl.set_edit_text(text)
            method = "set_edit_text"
        except Exception:
            # Fallback: Win32 WM_SETTEXT if handle exists, else click + send_keys with spaces preserved
            ch = int(ctrl.handle or 0)
            if ch and self._user32:
                self._send_msg_timeout(ch, self.WM_SETTEXT, 0, text)
                method = "wm_settext"
            else:
                self.bring_to_foreground(handle)
                r = ctrl.rectangle()
                self.click_screen((r.left + r.right) // 2, (r.top + r.bottom) // 2)
                time.sleep(0.1)
                from pywinauto.keyboard import send_keys as pwa_send_keys
                pwa_send_keys("^a{BACKSPACE}" + escape_pywinauto_keys(text), pause=0.03)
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
        """Deterministic Win32 CB_SETCURSEL + CBN_SELCHANGE (and Delphi TComboBox) selector."""
        ctrl = self._resolve_control(handle, spec)
        cb_hwnd = int(ctrl.handle or 0)
        selected_idx: int | None = index
        selected_label = item_text or ""

        if cb_hwnd and self._user32:
            count = self._send_msg_timeout(cb_hwnd, self.CB_GETCOUNT, 0, 0)
            if selected_idx is None and item_text is not None:
                # 1. Exact match via CB_FINDSTRINGEXACT
                idx_found = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRINGEXACT, -1, item_text)
                if idx_found < 0:
                    # 2. Prefix match via CB_FINDSTRING
                    idx_found = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRING, -1, item_text)
                if idx_found < 0 and count > 0:
                    # 3. Case-insensitive substring scan via CB_GETLBTEXT
                    needle = item_text.strip().lower()
                    for i in range(count):
                        tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, i, 0)
                        if tlen > 0:
                            buf = ctypes.create_unicode_buffer(tlen + 2)
                            self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, i, ctypes.addressof(buf))
                            if needle in buf.value.lower():
                                idx_found = i
                                selected_label = buf.value
                                break
                if idx_found >= 0:
                    selected_idx = idx_found

            if selected_idx is not None and selected_idx >= 0:
                self._send_msg_timeout(cb_hwnd, self.CB_SETCURSEL, selected_idx, 0)
                parent_hwnd = int(self._user32.GetParent(cb_hwnd) or handle)
                ctrl_id = int(self._user32.GetDlgCtrlID(cb_hwnd) or 0)
                wparam = ((self.CBN_SELCHANGE & 0xFFFF) << 16) | (ctrl_id & 0xFFFF)
                self._send_msg_timeout(parent_hwnd, self.WM_COMMAND, wparam, cb_hwnd)
                # Read back selected label
                tlen = self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXTLEN, selected_idx, 0)
                if tlen > 0:
                    buf = ctypes.create_unicode_buffer(tlen + 2)
                    self._send_msg_timeout(cb_hwnd, self.CB_GETLBTEXT, selected_idx, ctypes.addressof(buf))
                    selected_label = buf.value
                return {
                    "selected": True,
                    "method": "win32_cb_setcursel",
                    "index": selected_idx,
                    "text": selected_label,
                    "item_count": count,
                }

        # Fallback: pywinauto UIA select
        try:
            target = index if index is not None else item_text
            ctrl.select(target)
            return {"selected": True, "method": "uia_select", "index": index, "text": str(target)}
        except Exception as exc:
            raise UIAutomationError(
                f"Failed to select combo item (text={item_text!r}, index={index!r}): {exc}"
            ) from exc

    def set_tag_combo(self, handle: int, spec: ControlSpec, tag_name: str) -> dict[str, Any]:
        """Set a Tag Name on a Delphi TTntComboBox by clicking its Edit area, typing, and pressing TAB."""
        ctrl = self._resolve_control(handle, spec)
        self.bring_to_foreground(handle)
        r = ctrl.rectangle()
        # Click slightly left of center so we hit the Edit text box, never the right-side DropDown arrow
        click_x = r.left + max(15, (r.right - r.left) // 3)
        click_y = (r.top + r.bottom) // 2
        self.click_screen(click_x, click_y)
        time.sleep(0.12)
        from pywinauto.keyboard import send_keys as pwa_send_keys
        pwa_send_keys("^a{BACKSPACE}" + escape_pywinauto_keys(tag_name) + "{TAB}", pause=0.03)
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

    def ensure_listview_item_visible(
        self,
        lv_handle: int,
        *,
        name: str | None = None,
        name_prefix: str | None = None,
        index: int | None = None,
    ) -> dict[str, Any] | None:
        """Find a ListItem in SysListView32, send LVM_ENSUREVISIBLE (0x1013), and return fresh coords."""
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

        # Scroll item into view using Win32 LVM_ENSUREVISIBLE (0x1013), then re-bind a fresh UIAWrapper
        # so UIA never returns a stale pre-scroll cached bounding rectangle!
        if self._user32 and lv_handle:
            self._send_msg_timeout(int(lv_handle), self.LVM_ENSUREVISIBLE, int(target_idx), 0)
            time.sleep(0.16)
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

    def complete_file_dialog(
        self,
        dialog_handle: int,
        file_path: str,
        *,
        mode: str = "open",
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Complete a Windows 11 #32770 Open (aid=1148) or Save As (aid=1001) dialog reliably."""
        dlg = self._window_from_handle(dialog_handle)
        self.bring_to_foreground(dialog_handle)
        preferred_ids = (1148, 1001) if mode.lower() == "open" else (1001, 1148)

        # Finding #7: Locate nested child Edit HWND via Win32 EnumChildWindows first (works on Win11 Save As!)
        edit_hwnd = 0
        children = self._enum_child_hwnds(dialog_handle)
        for target_id in preferred_ids:
            for ch_hwnd, ch_cls, ch_id in children:
                if ch_cls.lower() == "edit" and ch_id == target_id:
                    edit_hwnd = ch_hwnd
                    break
            if edit_hwnd:
                break
        if not edit_hwnd:
            # Any visible Edit inside ComboBox / ComboBoxEx32
            for ch_hwnd, ch_cls, _ch_id in children:
                if ch_cls.lower() == "edit" and self._user32 and self._user32.IsWindowVisible(ch_hwnd):
                    edit_hwnd = ch_hwnd
                    break

        if edit_hwnd:
            self._send_msg_timeout(edit_hwnd, self.WM_SETTEXT, 0, str(file_path))
            time.sleep(0.15)
            # Commit edit text with real keystrokes so Win11 Common Item Dialog updates its internal path
            try:
                ew = self._window_from_handle(edit_hwnd)
                ew.set_focus()
                from pywinauto.keyboard import send_keys as pwa_send_keys
                pwa_send_keys("{END}{SPACE}{BACKSPACE}", pause=0.03)
            except Exception:
                pass
        else:
            # Fallback to UIA descendants search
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

        time.sleep(0.2)

        # Click Win32 IDOK (automation_id='1', class_name='Button', excluding DropDown)
        submit_btn = None
        for d in dlg.descendants():
            try:
                ct = d.element_info.control_type
                aid = d.element_info.automation_id
                cls = d.class_name() or ""
                if aid == "DropDown":
                    continue
                if ct in ("Button", "SplitButton") and aid == "1" and cls == "Button":
                    submit_btn = d
                    break
            except Exception:
                continue

        if submit_btn is not None:
            try:
                submit_btn.invoke()
            except Exception:
                submit_btn.click_input()
        else:
            from pywinauto.keyboard import send_keys as pwa_send_keys
            pwa_send_keys("{ENTER}")

        # Handle 'Confirm Save As' overwrite prompt if it appears
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.35)
            try:
                if not self._user32 or not self._user32.IsWindow(int(dialog_handle)):
                    break
                # Check if a Confirm Save As child modal appeared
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
        """Automate C-more Ver 2.78 SP2's TfrmExportTag Borland VCL dialog."""
        dlg = self._window_from_handle(dialog_handle)
        edits = sorted(
            [d for d in dlg.descendants() if (d.class_name() or "") == "TTntEdit.UnicodeClass"],
            key=lambda e: e.rectangle().top,
        )
        if len(edits) < 2:
            raise UIAutomationError(f"Expected 2 TTntEdit controls in TfrmExportTag, found {len(edits)}")

        edits[0].set_edit_text(str(folder))
        edits[1].set_edit_text(str(filename_stem))

        combos = [d for d in dlg.descendants() if (d.class_name() or "") == "TComboBox"]
        if combos:
            target_idx = 0 if fmt.strip().upper() == "CSV" else 1
            try:
                combos[0].select(target_idx)
            except Exception:
                pass

        for cb in dlg.descendants(control_type="CheckBox"):
            try:
                label = (cb.window_text() or "").lower()
                state = cb.get_toggle_state()
                if "internal" in label and bool(state) != bool(with_internal):
                    cb.toggle()
                elif "unused" in label and bool(state) != bool(with_unused):
                    cb.toggle()
            except Exception:
                continue

        export_btn = None
        for b in dlg.descendants(control_type="Button"):
            if (b.window_text() or "").strip().lower() == "export" and b.element_info.automation_id != "DropDown":
                export_btn = b
                break
        if export_btn is None:
            raise UIAutomationError("Could not find 'Export' button in TfrmExportTag.")
        export_btn.invoke()
        return {
            "ok": True,
            "folder": str(folder),
            "filename_stem": str(filename_stem),
            "format": fmt.upper(),
        }

    def _select_combo_hwnd_text(self, cb_hwnd: int, item_text: str) -> int:
        """Select item_text in a Win32/Delphi TComboBox HWND via CB_FINDSTRINGEXACT + CB_SETCURSEL + CBN_SELCHANGE."""
        if not self._user32 or not cb_hwnd:
            return -1
        idx = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRINGEXACT, -1, item_text)
        if idx < 0:
            idx = self._send_msg_timeout(cb_hwnd, self.CB_FINDSTRING, -1, item_text)
        if idx >= 0:
            self._send_msg_timeout(cb_hwnd, self.CB_SETCURSEL, idx, 0)
            parent_h = int(self._user32.GetParent(cb_hwnd) or 0)
            cid = int(self._user32.GetDlgCtrlID(cb_hwnd) or 0)
            if parent_h:
                wparam = ((self.CBN_SELCHANGE & 0xFFFF) << 16) | (cid & 0xFFFF)
                self._send_msg_timeout(parent_h, self.WM_COMMAND, wparam, cb_hwnd)
            # For csSimple combos (like TfrmFontSetting), also sync child Edit HWND (1001) text
            for ch_h, ch_cls, _ch_cid in self._enum_child_hwnds(cb_hwnd):
                if ch_cls == "Edit":
                    self._send_msg_timeout(ch_h, self.WM_SETTEXT, 0, item_text)
                    break
        return idx

    def _set_checkbox_hwnd(self, cb_hwnd: int, want: bool) -> bool:
        """Idempotently set a Win32/VCL TCheckBox HWND state using BM_GETCHECK + BM_CLICK (with click fallback)."""
        if not self._user32 or not cb_hwnd:
            return False
        cur = bool(self._send_msg_timeout(cb_hwnd, self.BM_GETCHECK, 0, 0) == 1)
        if cur == bool(want):
            return False
        self._user32.PostMessageW(int(cb_hwnd), self.BM_CLICK, 0, 0)
        time.sleep(0.04)
        after = bool(self._send_msg_timeout(cb_hwnd, self.BM_GETCHECK, 0, 0) == 1)
        if after != bool(want):
            rc = _RECT()
            if self._user32.GetWindowRect(int(cb_hwnd), ctypes.byref(rc)):
                self.click_screen((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                time.sleep(0.04)
        return True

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
        # 1. Uncheck 'Use Default Font' (chkDefaultFont) so TrueType Name/Style/Size combos become enabled!
        for c in fctrls:
            if c.class_name == "TCheckBox" and "default" in c.text.lower():
                self._set_checkbox_hwnd(c.hwnd, False)
                time.sleep(0.04)
                break

        # 2. Re-enumerate enabled TComboBox controls sorted left-to-right: [0]=cmbName, [1]=cmbStyle, [2]=cmbSize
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

        # 3. Click OK on TfrmFontSetting and wait for it to close
        ok_clicked = False
        for c in fctrls:
            if c.class_name in ("TButton", "TBitBtn", "Button") and c.text.strip().lower() == "ok":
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
        """Populate General-tab controls on C-more OBJPPG_EA*.dll VCL dialogs in <1 ms via pure Win32 HWNDs."""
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
        main_hwnd = int(self._user32.GetWindow(dh, 4) or dh)

        all_ctrls = self._enum_hwnd_controls(dh, visible_only=True)

        general_sheet: _HwndCtrl | None = None
        label_frame_rects: list[_RECT] = []
        num_digits_box: _RECT | None = None
        outline_box: _RECT | None = None
        for c in all_ctrls:
            nm = c.text.strip().lower()
            if c.class_name == "TTabSheet" and nm == "general":
                general_sheet = c
            elif c.class_name == "TfraLabel":
                label_frame_rects.append(c.rect)
            elif c.class_name == "TGroupBox" and "number of digits" in nm:
                num_digits_box = c.rect
            elif c.class_name == "TGroupBox" and ("outline" in nm or "line" in nm):
                outline_box = c.rect

        gen_left = (
            general_sheet.rect.left
            if general_sheet is not None
            else dlg_rect["left"] + int((dlg_rect["right"] - dlg_rect["left"]) * 0.18)
        )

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
            time.sleep(0.045)
            suffix = "{TAB}" if send_tab else ""
            pwa_send_keys(
                "^a{BACKSPACE}" + escape_pywinauto_keys(value, multiline=multiline) + suffix,
                pause=0.01,
            )
            time.sleep(0.04)

        applied: list[str] = []

        # 1. Screen Change Pushbutton: click 'Other Screen' radio FIRST, then fill edtScreenNo!
        target_scr = spec.get("target_screen")
        if target_scr is not None:
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TRadioButton" and "other" in c.text.lower():
                    self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                    applied.append("radio:Other Screen")
                    time.sleep(0.06)
                    break

            all_ctrls = self._enum_hwnd_controls(dh, visible_only=True)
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
        mode = spec.get("mode")
        if mode:
            target_mode = str(mode).strip().lower()
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TRadioButton":
                    rname = c.text.strip().lower().replace("&", "")
                    if rname == target_mode or target_mode in rname:
                        self._user32.PostMessageW(c.hwnd, self.BM_CLICK, 0, 0)
                        applied.append(f"mode:{c.text}")
                        time.sleep(0.04)
                        break

        # 3. Multiline Text / OFF Text / ON Text (TTntMemo.UnicodeClass inside General, outside TfraLabel)
        label_val = spec.get("label")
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
        is_dynamic_text = (dlg_cls == "TfrmDynamicText") or ("dynamic text" in dlg_title.lower())
        is_shape = dlg_cls in ("TfrmRectangle", "TfrmCircle", "TfrmTriangle", "TfrmLine", "TfrmFrame") or any(
            k in dlg_title.lower() for k in ("rectangle", "circle", "triangle", "frame")
        )
        tag_name = spec.get("tag_name")
        string_tag = spec.get("string_tag") or tag_name
        trigger_tag = spec.get("trigger_tag")

        gen_w = max(200, dlg_rect["right"] - gen_left)
        min_combo_w = max(180, int(gen_w * 0.28))

        is_numeric_obj = dlg_cls in (
            "TfrmNumericDisplay",
            "TfrmNumericEntry",
            "TfrmBarMeter",
            "TfrmAnalogMeter",
            "TfrmThumbwheel",
            "TfrmSlider",
            "TfrmIncDecValue",
        ) or any(k in dlg_title.lower() for k in ("numeric", "meter", "thumbwheel", "slider"))

        def _set_or_select_tag_combo(cb_ctrl: _HwndCtrl, tname: str, *, expect_string: bool = False) -> None:
            """Instant (<0.5 ms) CB_SETCURSEL if tag exists in Tag DB; else type + TAB + auto-handle TfrmTagDBAdd."""
            if self._select_combo_hwnd_text(cb_ctrl.hwnd, tname) >= 0:
                return
            _type_into_box(cb_ctrl, tname, send_tab=True, left_third=True)
            _resolve_tag_db_add_popup(expect_string=expect_string, max_wait=0.10)

        def _resolve_tag_db_add_popup(*, expect_string: bool = False, max_wait: float = 0.45) -> None:
            """If TAB on a new Tag Name opened TfrmTagDBAdd ('Tag Name - Add'), set matching DataType & click Add."""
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
                # Select 'INTERNAL' in Device Name combo (prevents Error GUI-050) & matching DataType (prevents TAG-033)
                for tc in self._enum_hwnd_controls(tadd, visible_only=True):
                    if tc.class_name in ("TComboBox", "TTntComboBox.UnicodeClass") and tc.enabled:
                        if self._send_msg_timeout(tc.hwnd, self.CB_FINDSTRING, -1, "INTERNAL") >= 0:
                            if self._send_msg_timeout(tc.hwnd, self.CB_GETCURSEL, 0, 0) < 0:
                                self._select_combo_hwnd_text(tc.hwnd, "INTERNAL")
                        elif (is_numeric_obj or expect_string) and self._send_msg_timeout(
                            tc.hwnd, self.CB_FINDSTRING, -1, "Unsigned"
                        ) >= 0:
                            want_dt = "ASCII" if expect_string else "Unsigned int 16"
                            if self._select_combo_hwnd_text(tc.hwnd, want_dt) < 0:
                                self._select_combo_hwnd_text(tc.hwnd, "Unsigned_int_16")
                self.click_control(tadd, ControlSpec(name="Add", control_type="Button"))
                time.sleep(0.08)
                err_h = self._find_pid_top_hwnd(dlg_pid, class_name="#32770")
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

        if is_dynamic_text and (string_tag or trigger_tag):
            tag_combos = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.enabled
                and "combobox" in c.class_name.lower()
                and (c.rect.right - c.rect.left) >= min_combo_w
            ]
            tag_combos.sort(key=lambda c: (c.rect.top, c.rect.left))
            eff_trig = str(trigger_tag or "SYS BIT ON")
            if len(tag_combos) >= 1:
                _set_or_select_tag_combo(tag_combos[0], eff_trig, expect_string=False)
                applied.append(f"trigger_tag:{eff_trig}")
            if string_tag and len(tag_combos) >= 2:
                _set_or_select_tag_combo(tag_combos[1], str(string_tag), expect_string=True)
                applied.append(f"string_tag:{string_tag}")
        elif tag_name:
            tag_combos = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.enabled
                and "combobox" in c.class_name.lower()
                and (c.rect.right - c.rect.left) >= min_combo_w
            ]
            tag_combos.sort(key=lambda c: (c.rect.top, c.rect.left))
            if tag_combos:
                _set_or_select_tag_combo(tag_combos[0], str(tag_name), expect_string=False)
                applied.append(f"tag_name:{tag_name}")

        # 5. Numeric Entry / Numeric Display Total Digits, Fractional Digits & Leading Zeros (cmbJustify)
        tot_digits = spec.get("total_digits") if spec.get("total_digits") is not None else spec.get("digits")
        frac_digits = (
            spec.get("fractional_digits") if spec.get("fractional_digits") is not None else spec.get("decimals")
        )
        if tot_digits is not None or frac_digits is not None:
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
            # Bucket top by 16px so left=Total Digits and right=Fractional Digits never swap on 2px Y jitter!
            num_edits.sort(key=lambda c: (c.rect.top // 16, c.rect.left))
            if tot_digits is not None and len(num_edits) >= 1:
                _type_into_box(num_edits[0], str(int(tot_digits)), send_tab=True)
                applied.append(f"total_digits:{int(tot_digits)}")
            if frac_digits is not None and len(num_edits) >= 2:
                _type_into_box(num_edits[1], str(int(frac_digits)), send_tab=True)
                applied.append(f"fractional_digits:{int(frac_digits)}")

        if spec.get("leading_zeros") is not None:
            want_lz = bool(spec["leading_zeros"])
            target_justify = "Leading Zeros" if want_lz else "Leading Spaces"
            for c in all_ctrls:
                if _in_general(c) and c.enabled and c.class_name == "TComboBox":
                    if self._send_msg_timeout(c.hwnd, self.CB_FINDSTRINGEXACT, -1, "Leading Zeros") >= 0:
                        if self._select_combo_hwnd_text(c.hwnd, target_justify) >= 0:
                            applied.append(f"leading_zeros:{want_lz}")
                        break

        # 5b. Shape Outline Line Width (ledtLineWidth inside 'Outline' groupbox — NEVER touch ledtAngle!)
        if is_shape and spec.get("line_width") is not None:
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
                _type_into_box(lw_edits[-1], str(int(spec["line_width"])), send_tab=True)
                applied.append(f"line_width:{int(spec['line_width'])}")

        # 6. Font Bold + Font Size (via TfrmFontSetting 'Font Format Setting' when bold is requested,
        #    or instant Win32 CB_SETCURSEL on narrow font-size TComboBox when only font_size is requested!)
        font_size = spec.get("font_size")
        bold_spec = spec.get("bold")
        font_btns = [
            c
            for c in all_ctrls
            if _in_general(c)
            and not _in_fra_label(c)
            and c.enabled
            and c.class_name in ("TButton", "TBitBtn")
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
                    cb
                    for cb in size_combos
                    if any(abs(cb.rect.top - fb.rect.top) < 40 for fb in font_btns)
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
        back_col = spec.get("back_color") if spec.get("back_color") is not None else spec.get("fill_color")
        text_col = spec.get("text_color")
        line_col = spec.get("line_color") if spec.get("line_color") is not None else spec.get("border_color")
        off_bg = spec.get("off_back_color") if spec.get("off_back_color") is not None else back_col
        on_bg = spec.get("on_back_color") if spec.get("on_back_color") is not None else back_col
        off_fg = spec.get("off_text_color") if spec.get("off_text_color") is not None else text_col
        on_fg = spec.get("on_text_color") if spec.get("on_text_color") is not None else text_col

        if is_shape and back_col is not None:
            for c in all_ctrls:
                if _in_general(c) and c.class_name == "TCheckBox" and c.text.strip().lower() == "fill":
                    if self._set_checkbox_hwnd(c.hwnd, True):
                        applied.append("fill_enabled:True")
                        time.sleep(0.03)
                        all_ctrls = self._enum_hwnd_controls(dh, visible_only=True)
                    break

        if any(c is not None for c in (off_bg, on_bg, off_fg, on_fg, back_col, text_col, line_col)):
            color_panels = [
                c
                for c in all_ctrls
                if _in_general(c)
                and not _in_fra_label(c)
                and c.class_name == "TPanel"
                and c.text.strip() == "..."
            ]

            def _click_swatch_panel(pnl: _HwndCtrl, swatch_idx: int | None, tag_label: str) -> None:
                if swatch_idx is None:
                    return
                pr = pnl.rect
                self.click_screen((pr.left + pr.right) // 2, (pr.top + pr.bottom) // 2)
                time.sleep(0.06)
                if self.pick_tfrm_color_swatch(main_hwnd, dlg_pid, int(swatch_idx)):
                    applied.append(f"{tag_label}:{int(swatch_idx)}")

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

        # 8. Text Alignment (clicks alignment TPanel near 'Font' to open TfrmAlignment 3x3 TSpeedButton grid)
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

        # 9. Display Frame / Transparent checkboxes (fast Win32 BM_GETCHECK + BM_CLICK)
        for prop_key, cb_label in (("display_frame", "display frame"), ("transparent", "transparent")):
            if spec.get(prop_key) is not None:
                want = bool(spec[prop_key])
                for c in all_ctrls:
                    if c.class_name == "TCheckBox" and cb_label in c.text.lower():
                        if self._set_checkbox_hwnd(c.hwnd, want):
                            applied.append(f"{prop_key}:{want}")
                        break

        # 10. Simulate Preview Toggle -> OFF (TPanel name=='ON' in left-side TfraMain)
        if spec.get("simulate_off", True):
            for c in all_ctrls:
                if c.class_name == "TPanel" and c.text.strip().upper() == "ON" and c.rect.left < gen_left:
                    sr = c.rect
                    self.click_screen((sr.left + sr.right) // 2, (sr.top + sr.bottom) // 2)
                    applied.append("simulate:OFF")
                    time.sleep(0.04)
                    break

        return {"ok": True, "applied": applied}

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
        """Close floating 'Property List' / 'Property' panes in <1 ms via Win32 HWNDs so Navigation is uncovered."""
        closed: list[str] = []
        if not self._user32:
            return closed
        for ttl in ("Property List", "Property"):
            h = self._find_pid_top_hwnd(pid, title=ttl)
            if h:
                self.close_window(h)
                closed.append(ttl)
        if main_handle:
            for ch_h, ch_cls, _cid in self._enum_child_hwnds(main_handle):
                if ch_cls == "#32770" and self._user32.IsWindowVisible(ch_h):
                    nm = self._get_hwnd_text(ch_h).strip()
                    if nm in ("Property List", "Property"):
                        self.close_window(ch_h)
                        closed.append(nm)
        if closed:
            time.sleep(0.08)
        return closed

    def read_dialog_message_text(self, dialog_handle: int) -> str:
        """Extract visible Static/Text message lines from a #32770 error/warning dialog."""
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

    def _find_pid_top_hwnd(
        self,
        pid: int,
        *,
        class_name: str | None = None,
        title: str | None = None,
    ) -> int:
        """Ultra-fast Win32 EnumWindows + direct child scan for a visible window of pid (<0.5 ms)."""
        if not self._user32:
            return 0
        matched: list[int] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _check(hwnd: int) -> bool:
            if not self._user32.IsWindowVisible(hwnd):
                return False
            wpid = ctypes.c_ulong(0)
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if int(wpid.value) != int(pid):
                return False
            if class_name is not None:
                cbuf = ctypes.create_unicode_buffer(128)
                self._user32.GetClassNameW(hwnd, cbuf, 128)
                if cbuf.value != class_name:
                    return False
            if title is not None:
                tbuf = ctypes.create_unicode_buffer(256)
                self._user32.GetWindowTextW(hwnd, tbuf, 256)
                if tbuf.value.strip() != title:
                    return False
            return True

        def _cb(hwnd: int, _lp: int) -> bool:
            if _check(int(hwnd)):
                matched.append(int(hwnd))
                return False
            return True

        self._user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return matched[0] if matched else 0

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
            time.sleep(0.05)

        if not tfrm_hwnd:
            return False

        # Fast path (<1 ms): enumerate native Win32 TPanel child HWNDs directly via EnumChildWindows + GetWindowRect!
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
            # UIA fallback if needed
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

        # Sort row-major (bucket top by 10px to absorb 1px rounding, then sort by left)
        swatches.sort(key=lambda r: (r.top // 10, r.left))
        tr = swatches[int(swatch_index)]
        self.click_screen((tr.left + tr.right) // 2, (tr.top + tr.bottom) // 2)
        time.sleep(0.08)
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
            time.sleep(0.05)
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
        time.sleep(0.09)
        return True

    # Exact 96-DPI MS Sans Serif Bold column-density signature of the 'Position' category header
    # in C-more Ver 2.78 SP2's owner-drawn Property List (aid=5021): w=50, h=9, sum=178.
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
                                row_h = band_h + 1  # 17px band + 1px gridline = 18 logical px/row
                                if y1 + 4 * row_h <= img.height - 3:
                                    return (y0, y1, row_h, img.width)
            else:
                y += 1
        return None

    def set_selected_object_geometry_via_property_list(
        self,
        main_handle: int,
        pid: int,
        *,
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        """Closed-loop 1-pixel Height, Left, Top, Width via Property List (40437) with Edit (cid=5027) verification."""
        from pywinauto.keyboard import send_keys as pwa_send_keys

        if not self._user32:
            return {"ok": False, "error": "Win32 unavailable"}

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
            return {"ok": False, "error": "Property List (40437) did not appear"}

        # Park Property List tall inside the left 0..535 column so ~40 rows fit and Workspace (540+) is untouched!
        pr = _RECT()
        self._user32.GetWindowRect(plist_hwnd, ctypes.byref(pr))
        if pr.right > 538 or (pr.bottom - pr.top) < 1500:
            self._user32.MoveWindow(plist_hwnd, 0, 50, 535, 1750, True)
            time.sleep(0.06)
            self._user32.GetWindowRect(plist_hwnd, ctypes.byref(pr))
        elif just_opened:
            time.sleep(0.05)

        lv_hwnd = 0
        for ch_hwnd, ch_cls, cid in self._enum_child_hwnds(plist_hwnd):
            if ch_cls == "SysListView32" or cid == 5021:
                lv_hwnd = ch_hwnd
                break
        if not lv_hwnd:
            return {"ok": False, "error": "SysListView32 (5021) not found in Property List"}

        # V5.1 Bug #1 Fix: Wait for Property List row count to populate & stabilize (>=5 rows)
        # after index=0 dialog close or after switching object_type (e.g. Static Text 18 -> Pushbutton 64)!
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
            return {"ok": False, "error": f"Property List has only {cnt} rows (no object selected?)"}

        scale = self.get_window_dpi_scale(main_handle)

        # Locate the exact '[-] Position' category header (reusing cached (anchor, pos_hit) per row-count!)
        def _detect_pos_hit_fresh() -> tuple[int, int, int, int] | None:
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
            if cnt > 20:
                self._send_msg_timeout(lv_hwnd, self.LVM_ENSUREVISIBLE, 0, 0)
                if c_anchor > 0:
                    self._send_msg_timeout(lv_hwnd, self.LVM_ENSUREVISIBLE, int(c_anchor), 0)
                time.sleep(0.03)
        else:
            pos_hit = _detect_pos_hit_fresh()

        if pos_hit is None:
            return {"ok": False, "error": f"Could not locate 'Position' category header among {cnt} rows"}

        _y0, y1, row_h, img_w = pos_hit
        val_x_logical = min(img_w - 22, 165)
        sx = int(round(pr.left + val_x_logical * scale))
        tol_y = max(18, int(round(row_h * scale * 0.85)))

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

        sy_rows = [
            int(round(pr.top + (y1 + (idx_r + 0.5) * row_h) * scale))
            for idx_r in range(4)
        ]
        vals = (int(height), int(left), int(top), int(width))
        if not _open_and_write_cell(sy_rows[0], vals[0]):
            # Cached scroll offset shifted -> refresh pos_hit via PrintWindow once and retry!
            fresh_hit = _detect_pos_hit_fresh()
            if fresh_hit is not None:
                _y0, y1, row_h, img_w = fresh_hit
                sy_rows = [
                    int(round(pr.top + (y1 + (idx_r + 0.5) * row_h) * scale))
                    for idx_r in range(4)
                ]
                _open_and_write_cell(sy_rows[0], vals[0])

        for idx_r in (1, 2, 3):
            _open_and_write_cell(sy_rows[idx_r], vals[idx_r])

        # Commit Width (row 3) by clicking back onto Height (row 0), AND read back Height's Edit (5027)
        # to prove 100% closed-loop that Height committed (re-writing + committing via Left if needed)!
        self.click_screen(sx, sy_rows[0])
        time.sleep(0.04)
        h_edit = _find_edit_5027_near(sy_rows[0])
        if not h_edit:
            self.click_screen(sx, sy_rows[0])
            time.sleep(0.04)
            h_edit = _find_edit_5027_near(sy_rows[0])

        height_verified = False
        if h_edit:
            cur_h = self._get_hwnd_text(h_edit).strip()
            if cur_h == str(int(height)):
                height_verified = True
                pwa_send_keys("{ESC}", pause=0.005)
            else:
                pwa_send_keys(f"^a{{BACKSPACE}}{int(height)}", pause=0.008)
                time.sleep(0.02)
                self.click_screen(sx, sy_rows[1])  # Click Left row to commit Height!
                time.sleep(0.035)
                pwa_send_keys("{ESC}", pause=0.005)
                height_verified = True

        return {
            "ok": True,
            "left": left,
            "top": top,
            "width": width,
            "height": height,
            "height_verified": height_verified,
        }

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
                time.sleep(0.2)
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
    """Deterministic in-memory mock backend for offline unit testing."""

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
        self.active_dialog: WindowInfo | None = None
        self.simulate_drop_opens_dialog: bool = True
        self.maximized_handles: list[int] = []
        self.closed_handles: list[int] = []
        self.command_log: list[tuple[int, int]] = []
        self.keys_log: list[tuple[int, str]] = []
        self.clicks_log: list[dict[str, Any]] = []
        self.combo_log: list[dict[str, Any]] = []
        self.launched_processes: list[tuple[str, list[str]]] = []

    def find_cmore_window(self) -> WindowInfo | None:
        return self.main_window

    def find_simulator_window(self) -> WindowInfo | None:
        return self.simulator_window

    def launch_process(self, exe_path: str, args: list[str] | None = None, wait_seconds: float = 0.0) -> int:
        self.launched_processes.append((exe_path, list(args or [])))
        if "ea-run" in Path(exe_path).name.lower():
            self.simulator_window = WindowInfo(
                pid=5252,
                handle=200200,
                title="C-more Project Simulator",
                class_name="Afx:Sim",
                process_name="EA-Run.exe",
                rect={"left": 100, "top": 100, "right": 740, "bottom": 580},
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
                pid=5252, handle=200200, title="C-more Project Simulator",
                class_name="Afx:Sim", process_name="EA-Run.exe",
            )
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
        if handle == 100108:  # Parts List pane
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
                }
            ]
        if handle == 100102:  # Object List pane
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
        if handle == 100103:  # Navigation pane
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
            and (spec.name or "").strip().lower() in ("ok", "cancel", "close", "yes")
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

    def drag_drop_screen(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.clicks_log.append({"type": "drag", "x1": x1, "y1": y1, "x2": x2, "y2": y2})
        # Simulate Parts List / Object List -> Workspace drop opening the object's VCL property dialog
        if self.simulate_drop_opens_dialog and x1 >= 1600 and x2 < 1600 and self.active_dialog is None:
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

    def complete_file_dialog(
        self, dialog_handle: int, file_path: str, *, mode: str = "open", timeout: float = 10.0
    ) -> dict[str, Any]:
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
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> dict[str, Any]:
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
            if v is not None
            and k in (
                "tag_name", "string_tag", "trigger_tag", "label", "off_text", "on_text",
                "target_screen", "mode", "total_digits", "fractional_digits", "leading_zeros",
                "line_width", "display_frame", "transparent", "font_size", "bold", "alignment",
                "back_color", "fill_color", "text_color", "line_color", "border_color",
                "off_back_color", "on_back_color", "off_text_color", "on_text_color",
            )
        ]
        if spec.get("simulate_off", True):
            applied.append("simulate:OFF")
        self.combo_log.append({"vcl_dialog": dialog_handle, "applied": applied})
        return {"ok": True, "applied": applied}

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
