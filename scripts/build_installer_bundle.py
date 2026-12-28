"""Build self-contained Windows 11 V6.2 single-file installer and revision/SHA-256 history into dist/.

Matches the exact Do-more Designer MCP & C-more EA9 MCP packaging conventions:
  1. dist/C-more-2.78SP2-MCP-InstallerV6.2.cmd
     Single-file self-extracting Windows 11 installer (pure ASCII + CRLF,
     SHA-256 verified embedded payload, launches scripts/SmartInstaller.ps1 directly).
  2. dist/C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt
     Complete revision notes history and SHA-256 hashes (pure ASCII + CRLF).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import textwrap
import zipfile
from pathlib import Path

RELEASE_VERSION = "V6.2"
PACKAGE_VERSION = "6.2.0"
PAYLOAD_BEGIN = ":::CMORE_PAYLOAD_ZIP_BEGIN:::"
PAYLOAD_END = ":::CMORE_PAYLOAD_ZIP_END:::"

SINGLE_FILE_FILENAME = f"C-more-2.78SP2-MCP-Installer{RELEASE_VERSION}.cmd"
REVISION_NOTES_FILENAME = (
    f"C-more-2.78SP2-MCP-Installer{RELEASE_VERSION}-Revision-Notes--And-SHA256-Hashes.txt"
)

LEGACY_DIST_FILENAMES = {
    "C-more-2.78SP2-MCP-InstallerV6.1.cmd",
    "C-more-2.78SP2-MCP-InstallerV6.1-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV6.0.cmd",
    "C-more-2.78SP2-MCP-InstallerV6.0-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV5.1.cmd",
    "C-more-2.78SP2-MCP-InstallerV5.1-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV5.0.cmd",
    "C-more-2.78SP2-MCP-InstallerV5.0-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV4.1.cmd",
    "C-more-2.78SP2-MCP-InstallerV4.1-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV4.0.cmd",
    "C-more-2.78SP2-MCP-InstallerV4.0-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV3.0.cmd",
    "C-more-2.78SP2-MCP-InstallerV3.0-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV2.0.cmd",
    "C-more-2.78SP2-MCP-InstallerV2.0-Revision-Notes--And-SHA256-Hashes.txt",
    "C-more-2.78SP2-MCP-InstallerV1.0.cmd",
    "C-more-2.78SP2-MCP-InstallerV1.0-Revision-Notes--And-SHA256-Hashes.txt",
}

# Files that MUST have Windows CRLF (\r\n) line endings inside the bundle
CRLF_SUFFIXES = {".bat", ".cmd", ".ps1", ".txt"}

INCLUDE_FILES = [
    "INSTALL.bat",
    "START_HERE.txt",
    "README.md",
    "CHANGELOG.md",
    "LICENSE",
    "pyproject.toml",
    "install_windows.ps1",
    "start_server.bat",
    "start_http_bridge.ps1",
]
INCLUDE_DIRS = [
    "src",
    "configs",
    "scripts",
    "tests",
]

EXCLUDED_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "dist",
    "build",
}


def _should_exclude(path: Path) -> bool:
    for part in path.parts:
        if part in EXCLUDED_NAMES or part.endswith(".egg-info"):
            return True
    if path.suffix in {".pyc", ".pyo"}:
        return True
    return False


def _normalize_bytes(path: Path) -> bytes:
    raw = path.read_bytes()
    if path.suffix.lower() in CRLF_SUFFIXES:
        text = raw.decode("utf-8")
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
        return text.encode("utf-8")
    return raw


def _collect_release_files(repo_root: Path, wheels_dir: Path | None = None) -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    for rel in INCLUDE_FILES:
        p = repo_root / rel
        if not p.is_file():
            raise FileNotFoundError(f"Required release file missing: {p}")
        files.append((p, rel))

    for dname in INCLUDE_DIRS:
        dpath = repo_root / dname
        if not dpath.is_dir():
            continue
        for child in sorted(dpath.rglob("*")):
            if child.is_file() and not _should_exclude(child.relative_to(repo_root)):
                arcname = child.relative_to(repo_root).as_posix()
                files.append((child, arcname))

    if wheels_dir and wheels_dir.is_dir():
        for whl in sorted(wheels_dir.glob("*.whl")):
            files.append((whl, f"wheels/{whl.name}"))

    return files


def build_zip_payload_bytes(
    repo_root: Path,
    *,
    wheels_dir: Path | None = None,
) -> tuple[bytes, str, list[str]]:
    """Build deterministic in-memory ZIP payload (no standalone .zip written to disk)."""
    entries = _collect_release_files(repo_root, wheels_dir=wheels_dir)
    archived_names: list[str] = []
    buf = io.BytesIO()

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for src_path, arcname in entries:
            data = _normalize_bytes(src_path)
            zi = zipfile.ZipInfo(arcname, date_time=(2026, 12, 28, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, data)
            archived_names.append(arcname)

    zip_bytes = buf.getvalue()
    sha256_hex = hashlib.sha256(zip_bytes).hexdigest()
    return zip_bytes, sha256_hex, archived_names


def build_single_file_cmd_from_bytes(
    zip_bytes: bytes,
    zip_sha256: str,
    output_cmd: Path,
) -> tuple[Path, str]:
    """Generate a single-file self-extracting Windows 11 .cmd installer embedding zip_bytes."""
    actual_sha = hashlib.sha256(zip_bytes).hexdigest()
    if actual_sha != zip_sha256:
        raise ValueError(f"Payload SHA-256 mismatch: {actual_sha} != {zip_sha256}")

    b64_payload = base64.b64encode(zip_bytes).decode("ascii")
    wrapped_b64 = "\r\n".join(textwrap.wrap(b64_payload, 76))

    # Split marker strings inside PS command so exact markers appear ONLY once at the payload section
    ps_begin_expr = f"'{PAYLOAD_BEGIN[:14]}' + '{PAYLOAD_BEGIN[14:]}'"
    ps_end_expr = f"'{PAYLOAD_END[:14]}' + '{PAYLOAD_END[14:]}'"

    # Inline PowerShell 5.1 & 7+ extractor: zero double quotes, zero '%', zero pipes, pure ASCII.
    ps_extract_cmd = (
        "$ErrorActionPreference='Stop';"
        "Add-Type -AssemblyName System.IO.Compression.FileSystem;"
        "$self=$env:CMORE_SELF_FILE;"
        "$exp=$env:CMORE_EXPECTED_SHA256;"
        "$stage=Join-Path $env:TEMP ('CmoreMCP_Stage_' + $PID);"
        "[void](New-Item -ItemType Directory -Force -Path $stage);"
        "try{"
        f"Write-Host 'Extracting C-more Ver 2.78 SP2 MCP Installer ({RELEASE_VERSION})...' -ForegroundColor Cyan;"
        "$lines=[System.IO.File]::ReadAllLines($self);"
        "$in=$false;"
        "$sb=New-Object System.Text.StringBuilder;"
        f"$mBegin={ps_begin_expr};"
        f"$mEnd={ps_end_expr};"
        "foreach($l in $lines){"
        "if($l -eq $mBegin){$in=$true;continue}"
        "if($l -eq $mEnd){break}"
        "if($in){[void]$sb.Append($l)}"
        "}"
        "$bytes=[System.Convert]::FromBase64String($sb.ToString());"
        "$sha=[System.Security.Cryptography.SHA256]::Create();"
        "$hash=([System.BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-','').ToLower();"
        "$sha.Dispose();"
        "if($hash -ne $exp){throw ('Installer integrity check failed! Expected ' + $exp + ', got ' + $hash)}"
        "$zipPath=Join-Path $stage 'payload.zip';"
        "$srcDir=Join-Path $stage 'bundle';"
        "[System.IO.File]::WriteAllBytes($zipPath,$bytes);"
        "[System.IO.Compression.ZipFile]::ExtractToDirectory($zipPath,$srcDir);"
        "$installer=Join-Path $srcDir 'scripts\\SmartInstaller.ps1';"
        "try{Unblock-File -Path $installer -ErrorAction SilentlyContinue}catch{};"
        "& $installer -SourceRoot $srcDir;"
        "exit $LASTEXITCODE"
        "}finally{"
        "Remove-Item -Path $stage -Recurse -Force -ErrorAction SilentlyContinue"
        "}"
    )

    header_lines = [
        "@echo off",
        f"title C-more Programming Software Ver 2.78 SP2 MCP Server - Installer {RELEASE_VERSION}",
        "setlocal EnableExtensions",
        'set "CMORE_SELF_FILE=%~f0"',
        f'set "CMORE_EXPECTED_SHA256={zip_sha256}"',
        "echo.",
        f"echo C-more Programming Software Ver 2.78 SP2 MCP Server - Installer {RELEASE_VERSION}",
        "echo Verifying package integrity and starting installer...",
        "echo.",
        f'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "{ps_extract_cmd}"',
        'set "CMORE_EXIT=%ERRORLEVEL%"',
        "echo.",
        'if "%CMORE_EXIT%"=="0" (',
        "    echo Installation finished. Press any key to close this window...",
        ") else (",
        "    echo Installer exited with code %CMORE_EXIT%. Review messages above, then press any key to close...",
        ")",
        "pause >nul",
        "exit /b %CMORE_EXIT%",
        "",
        PAYLOAD_BEGIN,
    ]

    full_text = "\r\n".join(header_lines) + "\r\n" + wrapped_b64 + "\r\n" + PAYLOAD_END + "\r\n"
    full_bytes = full_text.encode("ascii")
    output_cmd.parent.mkdir(parents=True, exist_ok=True)
    output_cmd.write_bytes(full_bytes)
    cmd_sha = hashlib.sha256(full_bytes).hexdigest()
    return output_cmd, cmd_sha


def format_revision_notes_and_hashes(
    *,
    cmd_sha256: str,
    cmd_size_bytes: int,
    payload_sha256: str,
    payload_size_bytes: int,
    bundled_file_count: int,
) -> str:
    """Build pure-ASCII CRLF revision notes & SHA-256 hash history matching Do-more V4.3 style."""
    lines = [
        "================================================================================",
        "C-MORE PROGRAMMING SOFTWARE VER 2.78 SP2 MCP SERVER (WINDOWS 11)",
        f"INSTALLER {RELEASE_VERSION} -- REVISION NOTES HISTORY & SHA-256 HASHES",
        "================================================================================",
        "Release Date      : 2026-12-28",
        f"Current Version   : {RELEASE_VERSION} (Package v{PACKAGE_VERSION} -- 91 Tools, 4 Resources, 3 Prompts)",
        f"Installer File    : {SINGLE_FILE_FILENAME}",
        "Privilege Model   : Standard User (Medium Integrity / Zero UAC Elevation Required)",
        "Target Platform   : Windows 11 (64-bit) + AutomationDirect C-more Ver 2.78 SP2",
        "================================================================================",
        "",
        f"CURRENT RELEASE ({RELEASE_VERSION}) SHA-256 CHECKSUMS",
        "----------------------------------------",
        f"{cmd_sha256}  {SINGLE_FILE_FILENAME}",
        f"  File Size                  : {cmd_size_bytes:,} bytes",
        f"  Embedded Payload SHA-256   : {payload_sha256}",
        f"  Embedded Payload Size      : {payload_size_bytes:,} bytes ({bundled_file_count} bundled files)",
        "",
        "Windows PowerShell Verification Command:",
        f"  Get-FileHash .\\{SINGLE_FILE_FILENAME} -Algorithm SHA256",
        "",
        "Packaging Note (V1.0+):",
        "  No separate .zip archive is generated because the single-file self-extracting",
        f"  installer ({SINGLE_FILE_FILENAME}) already embeds and SHA-256",
        "  verifies the complete archive automatically before launching SmartInstaller.ps1.",
        "",
        "================================================================================",
        f"COMPLETE REVISION HISTORY & PRIOR VERSION SHA-256 HASHES ({RELEASE_VERSION} -> V1.0)",
        "================================================================================",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 6.2 (2026-12-28) -- Strict 100.0% Zero-Touch HiDPI & VCL Surgical Hardening",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        f"  * {SINGLE_FILE_FILENAME} ({cmd_size_bytes:,} bytes)",
        f"      SHA-256          : {cmd_sha256}",
        f"      Embedded Payload : {payload_sha256}",
        f"  * {REVISION_NOTES_FILENAME}",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V6.2 (All 4 Live End-to-End Audit Patches Applied -- 91/91 Zero-Touch):",
        "  1. [HIGH] cmore_simulator_control set_tag 250% HiDPI Scrollbar Fix & Security Keypad:",
        "     - Fixed get_win32_listview_subitem_screen_center() to compute true client",
        "       origin via WS_EX_CLIENTEDGE / WS_BORDER instead of (ww_phys - cw_phys)//2",
        "       (which included the 42px WS_VSCROLL scrollbar), clamped cx left of the",
        "       vertical scrollbar, added LVM_SCROLL (+400/-400) horizontal scrolling,",
        "       and verified readback before returning ok=True (with before/after values).",
        "     - Added binary-verified EA7 Keypad_Password.scr (200x200 logical client",
        "       rect) touch-keypad automation for #32770 'Enter Security Code' in",
        "       enter_password, plus password_prompt_open detection in switch_screen.",
        "  2. [MEDIUM] cmore_place_objects_batch Thumbwheel & Multi-State Indicator:",
        "     - Excluded TfrmThumbwheel.cmbDataType ('Unsigned Decimal', 'Hex', 'BCD')",
        "       from _get_wide_tag_combos() and read_vcl_object_dialog() so cmbTag is",
        "       always targeted accurately, with automatic BCD format selection.",
        "     - Fixed TfrmMultiStateIndicator ('Message' tab): toggles General tab",
        "       optBitNumber / optMsgNumber reliably, clicks btnIns ('Add New'),",
        "       populates edtMsgNo / cmbBitNo and TTntRichEdit reMessage without",
        "       triggering 'Set Attributes' / 'Change Attributes' sub-dialogs.",
        "  3. [LOW] cmore_get_project_diagnostics & cmore_audit_project Data Accuracy:",
        "     - Populated tag_counts directly from _inspect_tag_database_inventory()",
        "       (total_user_tags, used_user_tags, unused_user_tags, unused_tag_names).",
        "     - Fixed Project Memory (40443) SysListView32 [No., Item, Size] column",
        "       alignment in runtime_memory.breakdown.",
        "  4. [LOW] cmore_inspect_ui & cmore_ui_action Simulator Target Support:",
        "     - Added _resolve_ui_target_window() supporting 'simulator' /",
        "       'simulator_display', 'simulator_tags' / 'simulator_control', and",
        "       'simulator_dialog' across both cmore_inspect_ui and cmore_ui_action.",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 6.1 (2026-12-28) -- 91/91 Zero-Touch Live Verification Hardening",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV6.1.cmd (328,338 bytes)",
        "      SHA-256          : 9b3a2cd0e3b044d3c0b570aea5fcebdc8412d7829d3ea6463a32adf36b4bc037",
        "      Embedded Payload : 28593d28ff72676cb39c5d650474727829a8e4bbef0aaa1a9271df0457940e72",
        "  * C-more-2.78SP2-MCP-InstallerV6.1-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V6.1 (All 7 Live 91-Tool Audit Findings Resolved -- 91/91 Zero-Touch):",
        "  1. [P0] cmore_configure_plc_to_panel VCL TComboBox Order & Error Modal Guard:",
        "     - Sorted visible TComboBox HWNDs strictly by rect.top ascending on both",
        "       'Panel to PLC' (row 0 cboCurScr) and 'PLC to Panel' (row 0 cboSwitchScr,",
        "       row 1 cboBeeper [buzzer_tag], row 6 cboStartScrSaver [backlight_tag]),",
        "       eliminating reverse Delphi Z-order datatype mismatches (Error TAG-002).",
        "     - Hardened _confirm_dialog_ok_and_wait_closed() to check IsWindowVisible()",
        "       directly on dlg_handle and detect/dismiss/report owned #32770 error",
        "       popups while cancelling TfrmPLCPanel cleanly with zero modal leaks.",
        "  2. [P0] cmore_import_project_data ComDlg32 cid=1152 & Dlg 5069 Automation:",
        "     - Added Edit cid=1152 detection on the initial #32770 Open dialog (40297)",
        "       and fail-fast validation when no source .eap is selected.",
        "     - Automated EA-PGM Dlg 5069 ('Import Project Data'): checks Screen Data",
        "       (cid=1444), selects all or filtered screens via LBS_MULTIPLESEL ListBox",
        "       LB_SETSEL (cid=1308), checks Tag/Message/Event/AddressBook/Recipe DB",
        "       checkboxes (cids 1708..1714), and confirms post-import popups.",
        "  3. [P1] cmore_simulator_control set_tag SubItem Column 3 & 4K HiDPI Tap Hold:",
        "     - Added get_win32_listview_subitem_screen_center() via LVM_GETSUBITEMRECT",
        "       so set_tag double-clicks Column 3 ('Value') in EA-Run SysListView32",
        "       (cid=1005) and drives inline Edit / Discrete toggles deterministically.",
        "     - Eliminated ClientToScreen 96-DPI virtualization drift on DPI-unaware",
        "       EA-Run.exe at 4K 250% HiDPI and added a 60ms LBUTTONDOWN->LBUTTONUP",
        "       touch hold so HMI buttons actuate reliably on the very first tap.",
        "  4. [P1] cmore_manage_screen & cmore_configure_screen Verified Control IDs:",
        "     - Targeted EA-PGM Dlg 333 ('New Screen', 40173) exact Edit IDs: cid=1311",
        "       (Screen Number), cid=1312 (Screen Name), and cid=1314 (Description).",
        "     - Targeted EA-PGM Dlg 5021 ('Rename Screen', 40218) cid=1322 (To Screen",
        "       Name) + cid=1 ('Rename' button) after focusing Navigation, and routed",
        "       description updates to Screen Option (40223) General tab cid=1314.",
        "  5. [P1] cmore_place_objects_batch Canvas Occlusion, Set Language & Multi-Pen:",
        "     - Closed floating Property List (40437) prior to each object's canvas drop",
        "       so right-side drops on 800x600 / 1024x768 panels are never intercepted.",
        "     - Fixed TfrmSetLanguage cmbPanelLanguage ('1 - English', '2 - Spanish')",
        "       slot selection + CBN_SELCHANGE notification.",
        "     - Fixed TfrmLineTrendGraph multi-pen binding across cmbTag1Name..16Name by",
        "       focusing each row first (firing PenTagComboBoxEnter lazy item load)",
        "       followed by TAB (firing PenTagComboBoxExit to enable the next pen row).",
        "  6. [P2] cmore_arrange_screen_objects 1px Alignment & Property List Cache:",
        "     - Applied deterministic scroll replay for all item counts in Property List",
        "       _locate_property_list_position_rows(), invalidated cache on object/pane",
        "       switches, retried fresh header scan if any of the 4 Position cells read",
        "       None, and added exact 1px Property List execution for align_* & same_*.",
        "  7. [P2] cmore_read_from_panel Safety Interlock Alignment:",
        "     - Added 'file.read_from_panel' (40445) to LIVE_PANEL_MUTATION_COMMANDS so",
        "       cmore_read_from_panel(confirm_live_panel=False) enforces SAFETY INTERLOCK",
        "       consistently with its tool schema and cmore_transfer_to_panel.",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 6.0 (2026-12-27) -- Full 91-Tool Parity with C-more 6.8 EA9 MCP v2.5.0",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV6.0.cmd (313,542 bytes)",
        "      SHA-256          : cb4bd6f75a1603bbacdd6b1bdea3409a4a606e481c260d27574278c1d5862764",
        "      Embedded Payload : 6e8f5b1888c309499ad49b0f4c6375204a3706677aeabb6dd52f4f5f11b0327d",
        "  * C-more-2.78SP2-MCP-InstallerV6.0-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V6.0 (41 -> 91 Tools, 100% Live Zero-Touch Verified on EA-PGM & EA-Run v2.78.2.0):",
        "  1. [P0] Full 91-Tool Parity Tailored to C-more Ver 2.78 SP2 (EA7 Series):",
        "     - Expanded from 41 to 91 MCP tools (matching cmore-ea9-programmer v2.5.0",
        "       tool names 1:1) across all 12 EA7 touch panels (HMIType.ini), 28 PLC",
        "       protocols (Driver\\DEVICE.INI), and 51 active EA7 HMI object types.",
        "     - Coexists cleanly alongside cmore-ea9-programmer (port 8767) and",
        "       domore-designer-brx using %LOCALAPPDATA%\\C-more-Programmer-MCP, MCP key",
        "       'cmore-programmer', HTTP port 8766, and strict Afx:* / Ver6.x window",
        "       isolation.",
        "  2. [P0] Native BIFF8 .XLS, UTF-16LE Recipe Sheet & Expanded PLC Tag Bridges:",
        "     - Event Manager .XLS engine & live Import/Export (40442/40439) for both",
        "       30-column Simple(Alarm) and 26-column All multi-action events across all",
        "       10 EA7 event actions (Alarm, Tag, TagCopy, Mail, Sound, ScreenChange,",
        "       ScreenCapture, FTP, MessageBox, Backlight).",
        "     - Message Database .XLS (40298/40372), Address Book Mail & FTP .XLS",
        "       (40367/40374), and native 12-column (Key1..Key3 + Language1..9) Language",
        "       Edit .XLS (40369/40376) offline + live round-trip tools.",
        "     - UTF-16LE tab-delimited Recipe Sheet .csv engine & live Import/Export/CRUD",
        "       (40440/40441/40401) with leaf ComDlg32 / Delphi TOpenDialog (cid=1152)",
        "       Win32 automation.",
        "     - Added CLICK/Productivity/Modbus (cmore_convert_plc_tags) and Rockwell",
        "       Studio 5000 .L5K/.L5X/Tag CSV -> Protocol 409 (cmore_convert_l5k_tags)",
        "       bridges alongside Do-more Ethernet 2510 / Serial 2500.",
        "  3. [P0] Atomic Project, Setup, Multi-PLC & CF1/CF2/USB Data Logging:",
        "     - Added cmore_create_project (40290), cmore_save_protected_project (40292),",
        "       cmore_close_project (40363/57665), cmore_import_project_data (40297),",
        "       cmore_configure_panel_manager (40404), cmore_manage_plc_devices,",
        "       cmore_configure_panel_network (40409: General, Ethernet, CF1 EA-ECOM,",
        "       DNS, Web, FTP, Email, Remote Access), cmore_configure_passwords (40406),",
        "       cmore_configure_languages (40407), cmore_configure_clock_and_protection,",
        "       cmore_configure_data_logging & cmore_inspect_data_logging (Compact FLASH1",
        "       CF1 / Compact FLASH2 CF2 / USB), and cmore_configure_custom_keypad (40403).",
        "  4. [P0] Direct Win32 Object Creation (50001..50255), Multi-Tab VCL Readback,",
        "          Live Tag DB CRUD, Cross-Reference, Project Audit & Interactive Simulator:",
        "     - Upgraded cmore_place_objects_batch to direct Win32 creation commands",
        "       (50001..50255) + multi-tab Borland VCL configuration across all 51 EA7",
        "       objects (Line Trend Graph pens 1..16, Multi-State Text, Meters, Sliders,",
        "       PID Faceplate, Popup Window Frame, Call Recipe, visibility_tag, passwords).",
        "     - Added cmore_list_screens, cmore_manage_screen, cmore_list_screen_objects,",
        "       cmore_inspect_screen_objects, cmore_inspect_object_properties,",
        "       cmore_modify_screen_object, cmore_arrange_screen_objects (including 1px",
        "       arithmetic distribute), cmore_export_screen_images, cmore_manage_libraries,",
        "       cmore_manage_tags (list/add/edit/rename/delete/delete_unused),",
        "       cmore_get_project_diagnostics, cmore_inspect_cross_reference_and_flow,",
        "       cmore_audit_project, and interactive cmore_simulator_control on EA-Run.exe.",
        "     - Actionable EA7 ValueError guards on EA9-only inputs (QR, Alarm List, dead",
        "       stubs Print Screen/Call Ladder, Math event action, EventTagCombination,",
        "       symbolic/Micro800 protocols 2511/2501/113/415/413, portrait=True, EA9-*",
        "       models, .eap9 projects, and design-time lock/unlock/hide/show).",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 5.1 (2026-12-25) -- Closed-Loop Height, Bold/Zero-Fill & Win32 Speedup",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV5.1.cmd (152,304 bytes)",
        "      SHA-256          : 92df9e179159abafd7c19b12c228a85c4bad58f7bf532814a376c521f70f15de",
        "      Embedded Payload : 6c3c3fe6cfc842765ccaa69bdbe95dcbbfe28040721b3772b1c5656911b09ef3",
        "  * C-more-2.78SP2-MCP-InstallerV5.1-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V5.1 (All 6 Dense-Screen Bugfixes, Styling & Speed Requests Resolved):",
        "  1. [P0] Closed-Loop Height Commit on index=0 & After object_type Switches:",
        "     - Added row-count stabilization wait on Property List (40437, aid=5021)",
        "       and closed-loop verification against the live in-place Edit HWND",
        "       (cid=5027) on every row (re-clicking when Click 1 activates the floating",
        "       Property List pane), plus final GetWindowTextW readback verification on",
        "       Height so index=0 and post-switch objects always commit exact Height.",
        "  2. [P0] Bold Font Support via TfrmFontSetting ('Font Format Setting'):",
        "     - Automated 'Font' button -> TfrmFontSetting -> uncheck 'Use Default Font'",
        "       (chkDefaultFont) -> select 'Bold'/'Regular' in cmbStyle + font_size in",
        "       cmbSize -> OK across 1-state and 2-state (OFF/ON) objects.",
        "  3. [P1] Leading Zeros / Zero Fill (leading_zeros / zero_fill) on Numeric Objects:",
        "     - Automated General-tab Display Format cmbJustify selection ('Leading Zeros'",
        "       vs 'Leading Spaces') via Win32 CB_FINDSTRINGEXACT + CB_SETCURSEL +",
        "       WM_COMMAND(CBN_SELCHANGE) on TfrmNumericEntry & TfrmNumericDisplay,",
        "       and fixed 2px Y-jitter left/right sorting on Total vs Fractional Digits.",
        "  4. [P0] Multi-X Batch Placement Speedup (Pure Win32 HWND Engine & Caching):",
        "     - Replaced 1.8s-2.5s COM UIA desktop.windows() / dlg.descendants() walks in",
        "       find_cmore_window(), get_active_dialog(), click_control(), and",
        "       configure_vcl_object_dialog() with <1 ms native Win32 EnumWindows /",
        "       EnumChildWindows + PostMessageW(BM_CLICK).",
        "     - Cached Object List selection & Parts List[0] ('Default') coordinates across",
        "       consecutive objects of the same object_type and cached Property List",
        "       scroll anchors while keeping Property List open across the batch.",
        "  5. [P1] Confirmed & Enhanced Rectangle + Indicator Light Styling:",
        "     - Verified Rectangle fill_color, line_color, optional line_width, and 1px",
        "       geometry, plus full 2-state Indicator Light styling (tag_name, off_text,",
        "       on_text, 4 swatches, font_size, bold, simulate=OFF, 1px geometry).",
        "  6. [P1] Fail-Fast Pre-GUI Validation & Ergonomic Key Aliases:",
        "     - Added <1 ms pre-GUI validation rejecting missing/unrecognized object_type",
        "       and missing tag_name on tag-bound objects before opening any dialog, while",
        "       accepting type/tag/w/h/zero_fill/fg_color/bg_color/border_width aliases.",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 5.0 (2026-12-25) -- 1-Pixel Property List, 128-Swatch Palette & Multiline",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV5.0.cmd (140,830 bytes)",
        "      SHA-256          : d958f4733b57257b2386bd1bcdb7719a8356d0ba41711cd56825e679291f1942",
        "      Embedded Payload : e44e14dfeb083ae4ecd946da064e9fc859487cf36ad4a445e422ce921acef502",
        "  * C-more-2.78SP2-MCP-InstallerV5.0-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V5.0 (Exact Visual Fidelity Spec Implemented & Verified on 4K 250%):",
        "  1. [P0] Exact 1-Pixel Object Geometry & Grid Control (Zero Crushed Slivers):",
        "     - Added cmore_set_grid_options (View -> Snap Objects to Grid 40194 &",
        "       Display Grid 40193) using WM_INITMENUPOPUP + GetMenuState(MF_CHECKED).",
        "     - Replaced pixel-diff resize-handle dragging in cmore_place_objects_batch",
        "       with deterministic 1-pixel Height, Left, Top, Width entry under the",
        "       '[-] Position' category header of Property List (WM_COMMAND 40437,",
        "       aid=5021), parked at x=0..535 and auto-closed on batch completion.",
        "  2. [P0] Full 128-Swatch TfrmColor Palette, Font Size, Bold, Alignment & Simulate:",
        "     - Added resolve_cmore_color_index() supporting int 0..127, named industrial",
        "       colors (dos_blue=51, red=16, button_grey=10, green=32, yellow=24, tan=31,",
        "       silver=12, off_white=14, white=15, black=0, dark_grey=7), and #RRGGBB.",
        "     - Automated native Win32 TPanel HWND swatch picking inside TfrmColor across",
        "       2-state (off_text_color, off_back_color, on_text_color, on_back_color),",
        "       1-state (text_color, back_color), and shape ('Fill' + line_color,",
        "       fill_color) dialogs, plus font_size, bold, TfrmAlignment 3x3 alignment,",
        "       and left-pane Simulate preview toggle -> 'OFF'.",
        "  3. [P1] Multiline '\\n' Captions in TTntMemo:",
        "     - Upgraded escape_pywinauto_keys(..., multiline=True) to translate '\\n' ->",
        "       '{ENTER}' inside General-tab TTntMemo controls for 2-line and 3-line",
        "       industrial button and static text labels.",
        "  4. [P1] Screen Background Color, Background Template Screen & Navigation:",
        "     - Upgraded cmore_configure_screen(background_color=..., background_screen=N)",
        "       to pick swatch 0..127 via General aid='1316' -> TfrmColor, enable 'View'",
        "       tab Background Screen (CheckBox aid='1291' + Edit aid='1311'), and",
        "       enable Navigation CheckBox aid='1189'.",
        "  5. [P1] New cmore_clear_screen Tool & Already-Open Project Launch Guard:",
        "     - Added cmore_clear_screen (Select All 57642 + Delete 40011) for clean",
        "       in-place screen rebuilds (39 -> 41 tools).",
        "     - Added already_open guard in cmore_launch(project_path=...) to prevent",
        "       EA-PGM.exe's 2% 'Project Reading' deadlock when re-opening active .eap.",
        "     - Excluded modeless tool panes ('Property List', 'Navigation', etc.) from",
        "       get_active_dialog() so modeless '#32770' panes never shadow modal checks.",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 4.1 (2026-12-25) -- Parts List Drag, Dynamic Text Dual-Tag & Error Guard",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV4.1.cmd (126,538 bytes)",
        "      SHA-256          : 17592eeb150097a482b44ccd58d280a0ce512f6e1767839f78f82c71fd8fb963",
        "      Embedded Payload : c2cf65074afe24239a807a26146d8b06a41acee5585545e29c1a72dc2b0f262a",
        "  * C-more-2.78SP2-MCP-InstallerV4.1-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V4.1 (All V4 Retest Findings Resolved & Torture-Tested on 4K 250%):",
        "  1. [P0] Fixed Object List Scroll Misses via Parts List (5008) 'Default' Drag:",
        "     - Re-bound fresh UIAWrapper after LVM_ENSUREVISIBLE (0x1013) so UIA never",
        "       returns stale pre-scroll ListItem coordinates.",
        "     - Switched cmore_place_objects_batch to click the object type in Object",
        "       List (5007) and drag index 0 ('Default', never scrolls!) from Parts List",
        "       (5008) onto Workspace.",
        "     - Required positive Property-dialog opening proof (with 1 automatic retry),",
        "       eliminating false-positive ok=True when no dialog opened.",
        "  2. [P0] Dynamic Text Dual-Tag Support & Stuck-Dialog / Error-Modal Guard:",
        "     - Populated both Trigger Tag (defaulting to 'SYS BIT ON') and String Tag",
        "       (string_tag / tag_name) in TfrmDynamicText, eliminating Error TAG-044.",
        "     - Added post-OK error-modal & stuck-dialog guard: captures #32770 /",
        "       Tag-Add validation messages, dismisses popups, clicks Cancel on the",
        "       stuck property dialog, and keeps subsequent batch items clean.",
        "  3. [P1] Floating Property List Closure, Compact Static Text & Handle Resize:",
        "     - Closed floating 'Property List' / 'Property' panes before switch_screen",
        "       and batch placement so Navigation (left=0..545) is never occluded.",
        "     - Auto-defaulted display_frame=False on compact Static Text (height <= 36)",
        "       so 24px header banners never clip text inside the 20px 3D bevel.",
        "     - Computed resize handle drag from actual grid-snapped top-left",
        "       (handle_left + 3) and handle center (handle_right - 3).",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 4.0 (2026-12-25) -- Round 3 Pixel-Perfect 4K Batch Placement & Screenshot",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV4.0.cmd (121,292 bytes)",
        "      SHA-256          : 0db9c3336d517ac0bebb0ac5a0658c02d5399306f2123b42008a913083f58d20",
        "      Embedded Payload : bb97b3642fe82cf396a6fb9480dab668002edac81e6b1304e2ea986093c8653b",
        "  * C-more-2.78SP2-MCP-InstallerV4.0-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V4.0 (All 3 Final V3 Retest Polish Items Resolved & Live-Verified):",
        "  1. [P0] Deterministic General-Tab VCL Object Property Dialog Configuration:",
        "     - Decoded Borland VCL DFM schemas across OBJPPG_EA*.dll and scoped all",
        "       control lookups strictly to 'General' TTabSheet (excluding left-side",
        "       TfraMain preview controls and TfraLabel disabled header memos).",
        "     - Pushbutton / Indicator Light / Switch: sets left/right TTntMemo",
        "       (OffTextMemo & OnTextMemo), wide Tag Name ComboBox, and Action RadioButton",
        "       (Toggle / Momentary On / Momentary Off / Set On / Set Off).",
        "     - Screen Change Pushbutton: selects 'Other Screen' RadioButton first, fills",
        "       edtScreenNo (TEdit) + TAB, and sets TextMemo button label.",
        "     - Static Text: populates General TTntMemo (and optional display_frame /",
        "       transparent checkboxes); Numeric Entry/Display & Dynamic Text: populates",
        "       wide Tag Name ComboBox and optional total_digits / fractional_digits.",
        "  2. [P0] True 250% HiDPI Scaled Canvas Drop & Exact (Width, Height) Handle Resize:",
        "     - Computed real DWM virtualization scale via shcore.GetDpiForMonitor /",
        "       user32.GetDpiForWindow (240 / 96 = 2.5x on 4K 250% DPI).",
        "     - Anchored drops by top-left logical (x, y) * scale + 2px MDIClient border,",
        "       and automatically measured & dragged the bottom-right selection handle to",
        "       exact requested (width, height).",
        "  3. [P2] Crisp Full-Frame PrintWindow Cropping at 250% HiDPI (cmore_screenshot):",
        "     - Cropped PrintWindow bitmaps to logical (width / scale, height / scale)",
        "       and trimmed Win11 maximized-border overhang (1552x824 crisp full-frame",
        "       PNG instead of 1552x832 inside a 3880x2080 black canvas).",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 3.0 (2026-12-25) -- Round 2 Live Retest Fixes (SysListView32, THintWindow)",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV3.0.cmd (114,006 bytes)",
        "      SHA-256          : 1a40ff5269aeb5246bbc4822e3c7a1e79b2dd3712b10474f3affdd69fbbd764a",
        "      Embedded Payload : 2ae67e603198da40e919a5864424e896c54f0aa3471ed1ed6f99c180d372482c",
        "  * C-more-2.78SP2-MCP-InstallerV3.0-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V3.0 (All 6 Live V2 Retest Findings Resolved):",
        "  1. [P0] Fixed cmore_place_objects_batch Workspace (59648) & Object List (5007) Lookup:",
        "     - Switched to direct depth=1 child lookup (class_name='MDIClient' aid='59648'",
        "       and Pane aid='5007'), avoiding depth-first cap truncation and depth=3",
        "       AfxFrameOrView42u ambiguity.",
        "     - Added Win32 LVM_ENSUREVISIBLE (0x1013) on Object List SysListView32 (aid='104')",
        "       so every HMI object type scrolls into view before dragging to Workspace.",
        "  2. [P0] Fixed cmore_switch_screen via Navigation Screen List SysListView32 (105):",
        "     - Located depth=1 Navigation (103) -> Screen List (122) -> SysListView32 (105),",
        "       called LVM_ENSUREVISIBLE (0x1013) for Screens 4..999, and double-clicked",
        "       the matching '<N> - ' ListItem to activate the target screen.",
        "  3. [P1] Verified TfrmPLCPanel Closure in cmore_configure_plc_to_panel:",
        "     - Added _confirm_dialog_ok_and_wait_closed() with physical OK button click",
        "       and {ENTER} retries until TfrmPLCPanel closes cleanly.",
        "  4. [P1] Excluded Delphi THintWindow Tooltips in get_active_dialog():",
        "     - Added 'THintWindow' (and '*hintwindow*') to transient popup exclusions.",
        "  5. [P1] Fixed cmore_configure_screen Background Screen Control Resolution:",
        "     - Toggled Background Screen CheckBox when present and supported both",
        "       ComboBox and Edit/Spinner controls inside Screen Option (WM_COMMAND 40223).",
        "  6. [P2] Fixed Do-more *_EXPORT_CMORE.csv '// NICKNAMES' Resume Parsing:",
        "     - Resumed normal element parsing on '// NICKNAMES' and supported both",
        "       (Element, Nickname) and (Nickname, Element) row layouts.",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 2.0 (2026-12-25) -- Round 1 Live EA7 Panel Findings (15 Fixes, 39 Tools)",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV2.0.cmd (109,510 bytes)",
        "      SHA-256          : 225939e537b889946209f1fd67154c74ebbce8a0d370d6c391a1415553694730",
        "      Embedded Payload : 02b56e9eb937d38aa571e8a54dd5f331d59e8c8bcac52958c9d7e5c6fba06147",
        "  * C-more-2.78SP2-MCP-InstallerV2.0-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V2.0 (All 15 Live EA7-T8C Field Findings Resolved):",
        "  1. [P0] Enabled-Leaf-First Modal Detection & Tooltip Filtering (get_active_dialog):",
        "     - Excluded MicrosoftWindowsTooltip / tooltips_class32 / transient popups.",
        "     - Added recursive nested child Window scanning (TfrmImportTagExcel -> #32770)",
        "       and prioritized enabled leaf modals over disabled parent dialogs.",
        "  2. [P0] Deterministic Win32 ComboBox Selection (action='select_combo'):",
        "     - Added Win32 CB_FINDSTRINGEXACT / CB_FINDSTRING / CB_GETLBTEXT +",
        "       CB_SETCURSEL + WM_COMMAND(CBN_SELCHANGE) selector for Step 1 HMI Type,",
        "       PLC Protocol, and Delphi TComboBox dropdowns.",
        "  3. [P0] Windows 11 Save As File Dialog Fix (cmore_save_project):",
        "     - Used Win32 EnumChildWindows to locate nested Edit HWNDs (1001/1148),",
        "       WM_SETTEXT + keystroke commit, IDOK click, and Confirm Save As 'Yes'.",
        "  4. [P1] Unoccluded Window Screenshots (cmore_screenshot):",
        "     - Switched to Win32 PrintWindow(PW_RENDERFULLCONTENT) with",
        "       SetForegroundWindow / BringWindowToTop fallback.",
        "  5. [P1] Do-more *_EXPORT_CMORE.csv Schema Skipping & Message CSV Aliases:",
        "     - cmore_convert_domore_tags now skips '// SCHEMA-NAME', '// PUBLIC-FIELD-NAME',",
        "       and struct schema blocks (TIMER, COUNTER, PID, etc.).",
        "     - cmore_generate_message_csv accepts 'text'/'Text'/'message'/'message_text'",
        "       aliases and emits explicit warnings on empty MessageText rows.",
        "  6. [P1] Atomic Tag Import/Export, Delphi TTntComboBox & Simulator Confirmation:",
        "     - cmore_import_tag_database atomically drives Browse -> Open -> Device -> Import.",
        "     - cmore_export_tag_database dismisses completion popups and closes TfrmExportTag.",
        "     - Added action='set_tag_combo' (and TTntComboBox handling in set_text).",
        "     - cmore_launch_simulator automatically clicks OK on the 'Simulate' dialog",
        "       and waits for EA-Run.exe.",
        "  7. [P1/P2] 4 New High-Leverage HMI Automation Tools (35 -> 39 Tools) + Maximize:",
        "     - cmore_launch now maximizes EA-PGM.exe by default (maximize=True).",
        "     - Added cmore_place_objects_batch (single-loop batch object placement).",
        "     - Added cmore_switch_screen & cmore_configure_screen (Rename & Screen Option).",
        "     - Added cmore_configure_plc_to_panel (automates Setup -> PLC <-> Panel).",
        "",
        "--------------------------------------------------------------------------------",
        "VERSION 1.0 (2026-12-25) -- Initial MCP Server (35 Tools) & Win11 Installer",
        "--------------------------------------------------------------------------------",
        "File Names & SHA-256 Hashes:",
        "  * C-more-2.78SP2-MCP-InstallerV1.0.cmd (94,550 bytes)",
        "      SHA-256          : 90f264dc19ae8685f8c8213b39402b62dd1146b9f2b6196ff01f38a82b690a17",
        "      Embedded Payload : ffaa854600d739eb5d645dba86c660c79c36388a37a0d5d160029fe736487738",
        "  * C-more-2.78SP2-MCP-InstallerV1.0-Revision-Notes--And-SHA256-Hashes.txt",
        "  * Standalone .zip    : Not generated (single-file .cmd only)",
        "",
        "Changes in V1.0:",
        "  1. Hybrid CSV-First Tag/Message/Event Engine & Do-more PLC Tag Bridge:",
        "     - Verified exact 9-column C-more Ver 2.78 SP2 Tag Name Database CSV format",
        '       ("ProtocolID","DeviceName","TagName","DataType","DataCount","Retentive",',
        '        "Address","ArrayStart","ArrayEnd") against live EA-PGM.exe exports.',
        "     - Built cmore_convert_domore_tags to convert Do-more Designer Element",
        "       Documentation CSVs directly into C-more Tag CSVs for Do-more Ethernet",
        "       (Protocol 2510), Do-more Serial (Protocol 2500), or Modbus TCP (211).",
        "     - Added Message Database CSV, Event Manager CSV, and grid-aligned EA7",
        "       Screen Layout Blueprint Planner (320x240 through 1024x768).",
        "  2. Windows 11 4K @ 250% HiDPI UIA/Win32 Engine (Lessons from Do-more V4.3):",
        "     - Enabled Per-Monitor-V2 DPI awareness (SetProcessDpiAwarenessContext(-4)),",
        "       private WinDLL('user32')/WinDLL('kernel32') handles, and direct Win32",
        "       WM_COMMAND dispatch for 70+ verified EA-PGM.exe Ver 2.78 SP2 menu IDs.",
        "     - Added dual top-level + depth-1 UIA child Window modal detection for",
        "       Borland VCL dialogs (TfrmExportTag, TTntEdit.UnicodeClass, TComboBox)",
        "       and Windows 11 hosted '#32770' Common Item file dialogs.",
        "     - Excluded ComboBox 'DropDown' arrows named 'Open' and prioritized Win32",
        "       IDOK (automation_id='1', class_name='Button') on Open/Save As dialogs.",
        "     - Added automatic Windows UAC VirtualStore project discovery alongside",
        "       Program Files (x86)\\AutomationDirect\\C-more\\Project.",
        "  3. Safety Interlocks, Simulator & Single-File Windows 11 Installer:",
        "     - Integrated C-more Project Simulator (EA-Run.exe), pre-write file backups,",
        "       JSONL audit logging, and confirm_live_panel=True interlocks on all live",
        "       HMI panel transfers, reboots, memory clears, and firmware updates.",
        "     - Built 6-stage standard-user Windows 11 PowerShell 5.1 self-extracting",
        "       installer with automatic VC++/Python 3.12 acquisition, EA-PGM.exe PE",
        "       version & UIPI checks, bright-green defaults, safe UTF-8 no-BOM AI",
        "       client MCP config merging, Start Menu shortcuts, live stdio handshake",
        "       self-test scorecard, and ASCII 'INSTALL SUCCEEDED!' banner.",
        "================================================================================",
        "",
    ]
    return "\r\n".join(lines)


def build_all(
    repo_root: Path,
    dist_dir: Path | None = None,
    *,
    wheels_dir: Path | None = None,
) -> dict[str, object]:
    """Build single-file .cmd self-extracting installer and revision-notes + SHA-256 .txt."""
    out_dir = dist_dir or (repo_root / "dist")
    out_dir.mkdir(parents=True, exist_ok=True)

    for legacy_name in LEGACY_DIST_FILENAMES:
        legacy_path = out_dir / legacy_name
        if legacy_path.is_file():
            legacy_path.unlink()
    for stale_zip in out_dir.glob("*.zip"):
        stale_zip.unlink()

    zip_bytes, payload_sha, entries = build_zip_payload_bytes(
        repo_root, wheels_dir=wheels_dir
    )
    cmd_path, cmd_sha = build_single_file_cmd_from_bytes(
        zip_bytes, payload_sha, out_dir / SINGLE_FILE_FILENAME
    )

    notes_path = out_dir / REVISION_NOTES_FILENAME
    notes_text = format_revision_notes_and_hashes(
        cmd_sha256=cmd_sha,
        cmd_size_bytes=cmd_path.stat().st_size,
        payload_sha256=payload_sha,
        payload_size_bytes=len(zip_bytes),
        bundled_file_count=len(entries),
    )
    notes_path.write_bytes(notes_text.encode("ascii"))

    return {
        "version": RELEASE_VERSION,
        "dist_dir": str(out_dir),
        "single_file_installer": {
            "path": str(cmd_path),
            "size_bytes": cmd_path.stat().st_size,
            "sha256": cmd_sha,
            "embedded_payload_sha256": payload_sha,
            "embedded_payload_size_bytes": len(zip_bytes),
            "file_count": len(entries),
        },
        "revision_notes_and_hashes_file": str(notes_path),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build Windows 11 single-file V6.2 installer and revision/SHA-256 history for C-more Ver 2.78 SP2 MCP."
    )
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Path to cmore-programmer-mcp repository root.",
    )
    parser.add_argument("--dist-dir", default=None, help="Output directory (default: <repo>/dist).")
    parser.add_argument("--wheels-dir", default=None, help="Optional offline wheels directory.")
    args = parser.parse_args(argv)

    result = build_all(
        Path(args.repo_root),
        Path(args.dist_dir) if args.dist_dir else None,
        wheels_dir=Path(args.wheels_dir) if args.wheels_dir else None,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
