# C-more v2.78 for EA7 MCP Server for Antigravity

Production Windows 11 **Model Context Protocol (MCP)** server (`v5.1.0` — **41 tools, 4 resources, 3 prompts**) for automating **AutomationDirect C-more Programming Software Ver 2.78 SP2** (`EA-PGM.exe` v2.78.2.0 & `EA-Run.exe` Project Simulator) across **C-more EA7 Series Touch Panels** (`EA7-S6M`, `EA7-S6C`, `EA7-T6C`, `EA7-T8C`, `EA7-T10C`, `EA7-T12C`, `EA7-T15C`) in **Google Antigravity**, Claude Desktop, and Cursor.

Designed as the companion HMI automation server to **Do-more Designer MCP**, enabling AI agents to convert PLC tags, import Tag/Message/Event CSV databases, configure screens, and build pixel-accurate industrial EA7 HMI screens end-to-end.

---

## One-Click Windows 11 Installation (`V5.1`)

Double-click the single-file self-extracting installer in [`dist/`](dist/) (runs as a standard Windows user — **zero UAC elevation required**):

- **Installer:** [`dist/C-more-2.78SP2-MCP-InstallerV5.1.cmd`](dist/C-more-2.78SP2-MCP-InstallerV5.1.cmd) (`152,304` bytes)
- **SHA-256:** `92df9e179159abafd7c19b12c228a85c4bad58f7bf532814a376c521f70f15de`
- **Revision & Checksum History:** [`dist/C-more-2.78SP2-MCP-InstallerV5.1-Revision-Notes--And-SHA256-Hashes.txt`](dist/C-more-2.78SP2-MCP-InstallerV5.1-Revision-Notes--And-SHA256-Hashes.txt)

Verify integrity in Windows PowerShell:
```powershell
Get-FileHash .\dist\C-more-2.78SP2-MCP-InstallerV5.1.cmd -Algorithm SHA256
```

The 6-stage `SmartInstaller.ps1` wizard automatically:
1. Verifies Windows 11 (64-bit, Build 22000+) and connectivity / offline wheels.
2. Detects `EA-PGM.exe` (`v2.78.2.0`), `EA-Run.exe` (Simulator), `Driver\DEVICE.INI`, UAC `VirtualStore` projects, and UIPI `RUNASADMIN` state.
3. Acquires missing Visual C++ Runtime and Python 3.12 prerequisites (with explicit permission).
4. Builds an isolated `.venv` virtual environment (`mcp`, `pydantic`, `pillow`, `pywinauto`, `pywin32`, `comtypes`).
5. Safely merges `cmore-programmer` into your **Antigravity** (`mcp_config.json`), Claude Desktop, or Cursor config (UTF-8 without BOM, timestamped backup, preserving sibling servers such as `domore-designer-brx`).
6. Executes a live MCP stdio JSON-RPC handshake self-test (`cmore-mcp-verify`) across all **41 tools, 4 resources, and 3 prompts**.

---

## Core Capabilities

### 1. Hybrid CSV-First Tag/Message/Event Engine & Do-more PLC Bridge
- **Verified 9-Column C-more v2.78 SP2 Tag CSV Engine** (`cmore_generate_tag_csv`, `cmore_parse_tag_csv`, `cmore_validate_tags`, `cmore_import_tag_database`, `cmore_export_tag_database`):
  `"ProtocolID","DeviceName","TagName","DataType","DataCount","Retentive","Address","ArrayStart","ArrayEnd"`
- **Do-more Designer -> C-more Tag Bridge** (`cmore_convert_domore_tags`): Converts Do-more Designer Element Documentation CSVs (`*_EXPORT_CMORE.csv`, automatically skipping `// SCHEMA-NAME` struct blocks and resuming on `// NICKNAMES`) directly into C-more Tag CSVs for **Do-more Ethernet (`2510`)**, **Do-more Serial (`2500`)**, or **Modbus TCP/IP (`211`)**.
- **Message & Event Manager Databases** (`cmore_generate_message_csv`, `cmore_parse_message_csv`, `cmore_generate_event_csv`) and **EA7 Screen Layout Blueprint Planner** (`cmore_plan_screen_layout`, `320x240` through `1024x768`).

### 2. High-Speed 1-Pixel Visual Fidelity Engine (4K @ 250% HiDPI Verified)
- **Per-Monitor V2 DPI Awareness & DWM Scale Math**: Automatically computes real monitor-to-window virtualization scale (`240 / 96 = 2.5x` on 4K 250% displays) for DPI-unaware 32-bit `EA-PGM.exe`, plus unoccluded cropped `PrintWindow(PW_RENDERFULLCONTENT)` screenshots (`cmore_screenshot`).
- **Closed-Loop 1-Pixel Object Placement (`cmore_place_objects_batch`)**:
  - Disables `Snap Objects to Grid` (`40194`) via `WM_INITMENUPOPUP` + `GetMenuState(MF_CHECKED)` (`cmore_set_grid_options`).
  - Selects object types in `Object List` (`5007`), drags `Default` from `Parts List` (`5008`), configures Borland VCL `Tfrm*` dialogs via `<1 ms` native Win32 HWNDs (`~3.5–4.5s/object`), and sets closed-loop `Height`, `Left`, `Top`, `Width` verified via the live in-place `Edit` HWND (`cid=5027`) in `Property List` (`40437`).
  - **Full 128-Swatch `TfrmColor` Palette**: Supports swatch indices `0..127`, named industrial colors (`dos_blue`=`51`, `red`=`16`, `button_grey`=`10`, `green`=`32`, `yellow`=`24`, `tan`=`31`, `silver`=`12`, `off_white`=`14`, `white`=`15`, `black`=`0`, `dark_grey`=`7`), and `#RRGGBB` hex across 1-state, 2-state (`OFF`/`ON`), and shape (`Fill` + `Outline`) objects.
  - **Typography & Numeric Formatting**: Multiline `\n` captions in `TTntMemo`, `bold: true` via `TfrmFontSetting` (`Font Format Setting`), `font_size`, `TfrmAlignment` 3×3 alignment, `leading_zeros` / `zero_fill` (`cmbJustify`), `Simulate=OFF`, and fail-fast `<1 ms` pre-GUI validation.
- **Screen Management**: `cmore_switch_screen`, `cmore_new_screen`, `cmore_clear_screen`, `cmore_configure_screen` (rename, 128-swatch `background_color`, and `View` tab `background_screen` template overlay), and `cmore_configure_plc_to_panel` (`Setup -> PLC <-> Panel`).

### 3. Industrial Safety Interlocks
- Safe offline validation in **C-more Project Simulator** (`EA-Run.exe` via `cmore_launch_simulator`).
- All live physical panel commands (`cmore_transfer_to_panel`, `cmore_read_from_panel`, `cmore_panel_command` reboot/memory clear/firmware update) require explicit `confirm_live_panel=True`.
- Automatic timestamped backups before project/CSV writes and JSONL audit logging (`~/.cmore-programmer-mcp/audit.jsonl`).

---

## Repository Structure

```text
├── dist/
│   ├── C-more-2.78SP2-MCP-InstallerV5.1.cmd
│   └── C-more-2.78SP2-MCP-InstallerV5.1-Revision-Notes--And-SHA256-Hashes.txt
├── src/cmore_programmer_mcp/
│   ├── server.py             # FastMCP server (41 tools, 4 resources, 3 prompts)
│   ├── cmore_controller.py   # High-level EA-PGM.exe & EA-Run.exe orchestration
│   ├── win_uia.py            # Win11 4K HiDPI Win32 HWND + UIA automation engine
│   ├── cmore_csv.py          # 9-col Tag CSV, Do-more bridge, Message & Event CSVs
│   ├── knowledge.py          # EA7 models, protocols, 52 HMI objects, 128-color map, WM_COMMAND IDs
│   ├── safety.py             # Live-panel confirmation interlocks, backups & JSONL audit log
│   ├── config.py             # EA-PGM discovery, PE version reader & UAC VirtualStore lookup
│   ├── doctor.py             # CLI diagnostics (`cmore-mcp-doctor`)
│   └── installer_verify.py   # Live stdio self-test & UTF-8 no-BOM config merger (`cmore-mcp-verify`)
├── scripts/
│   ├── SmartInstaller.ps1    # 6-stage Windows 11 PowerShell 5.1/7+ interactive installer
│   └── build_installer_bundle.py  # Deterministic single-file .cmd builder & SHA-256 verifier
├── configs/                  # Example Antigravity (stdio & HTTP bridge) and Claude configs
├── tests/                    # 22 pytest unit & bundle-integrity tests
├── INSTALL.bat               # Local folder installer entry point
├── START_HERE.txt            # Windows 11 quick-start guide
├── CHANGELOG.md              # Release history (V1.0 -> V5.1)
└── LICENSE                   # MIT License
```

---

## Developer Quick Start

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -m cmore_programmer_mcp.installer_verify
```

To rebuild the single-file self-extracting `.cmd` installer after making changes:
```powershell
.\.venv\Scripts\python.exe scripts\build_installer_bundle.py
```

## License

MIT — see [`LICENSE`](LICENSE).
