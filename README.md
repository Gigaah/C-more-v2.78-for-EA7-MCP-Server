# C-more v2.78 for EA7 MCP Server

Production Windows 11 **Model Context Protocol (MCP)** server (`v6.2.0` — **91 tools, 4 resources, 3 prompts**) for automating **AutomationDirect C-more Programming Software Ver 2.78 SP2** (`EA-PGM.exe` `v2.78.2.0` & `EA-Run.exe` Project Simulator) across all **12 C-more EA7 Series Touch Panels** (`EA7-S6M-R`, `EA7-S6M`, `EA7-S6C-R`, `EA7-S6C`, `EA7-T6CL-R`, `EA7-T6CL`, `EA7-T6C`, `EA7-T8C`, `EA7-T10C`, `EA7-T12C`, `EA7-T15C`, `EA7-T15C(VGA)`) in **Google Antigravity**, Claude Desktop, and Cursor.

`V6.2` delivers **100% zero-touch operation across all 91 MCP tools and 4 knowledge resources** (full feature parity with the **C-more 6.8 EA9 MCP Server (`v2.5.0`)**), engineered natively for C-more 2.78 SP2's `.eap` projects, direct Win32 object creation commands (`50001..50255`), Borland Delphi VCL (`OBJPPG_EA*.dll`) multi-tab property dialogs, floating `PropList.dll` 1-pixel `Property List`, BIFF8 `.XLS` & UTF-16LE Recipe Sheet databases, `CF1`/`CF2`/`USB` data logging, and interactive `EA-Run.exe` simulation.

Coexists cleanly alongside **`cmore-ea9-programmer`** (C-more 6.8 EA9, port `8767`) and **`domore-designer-brx`** using dedicated install directory `%LOCALAPPDATA%\C-more-Programmer-MCP`, MCP server key `cmore-programmer`, and HTTP bridge port `8766`.

---

## One-Click Windows 11 Installation (`V6.2`)

Double-click the single-file self-extracting installer in [`dist/`](dist/) (runs as a standard Windows user — **zero UAC elevation required**):

- **Installer:** [`dist/C-more-2.78SP2-MCP-InstallerV6.2.cmd`](dist/C-more-2.78SP2-MCP-InstallerV6.2.cmd)
- **Revision & Checksum History:** [`dist/C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt`](dist/C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt)

Verify integrity in Windows PowerShell:
```powershell
Get-FileHash .\dist\C-more-2.78SP2-MCP-InstallerV6.2.cmd -Algorithm SHA256
```

The 6-stage `SmartInstaller.ps1` wizard automatically:
1. Verifies Windows 11 (64-bit, Build 22000+) and connectivity / offline wheels.
2. Detects `C-more\EA-PGM.exe` (`v2.78.2.0`), `EA-Run.exe` (Simulator), `EA-Recovery.exe`, `HMIType.ini`, `EA_.ini`, `Driver\DEVICE.INI`, UAC `VirtualStore` projects, and UIPI `RUNASADMIN` state.
3. Acquires missing Visual C++ Runtime and Python 3.12 prerequisites (with explicit permission).
4. Builds an isolated `.venv` virtual environment (`mcp`, `pydantic`, `pillow`, `xlrd`, `xlwt`, `pywinauto`, `pywin32`, `comtypes`).
5. Safely merges `cmore-programmer` into your **Antigravity** (`mcp_config.json`), Claude Desktop, or Cursor config (UTF-8 without BOM, timestamped backup, preserving sibling servers such as `cmore-ea9-programmer` and `domore-designer-brx`).
6. Executes a live MCP stdio JSON-RPC handshake self-test (`cmore-mcp-verify`) across all **91 tools, 4 resources, and 3 prompts**.

---

## Core Capabilities (`V6.2` — 91 Tools, 91/91 Zero-Touch Live Verified)

### 1. Hybrid CSV + BIFF8 `.XLS` + UTF-16LE Recipe Engines, Live Tag CRUD & Expanded PLC Tag Bridges
- **Verified 9-Column C-more 2.78 SP2 Tag CSV Engine & Live Tag DB CRUD** (`cmore_generate_tag_csv`, `cmore_parse_tag_csv`, `cmore_validate_tags`, `cmore_import_tag_database`, `cmore_export_tag_database`, `cmore_manage_tags`):
  `"ProtocolID","DeviceName","TagName","DataType","DataCount","Retentive","Address","ArrayStart","ArrayEnd"` — plus direct in-place `list`/`add`/`edit`/`rename` (auto-propagating tag renames across all bound HMI objects via `TfrmTagDBWarning`!)/`delete`/`delete_unused` in `Tag Name Database` (`40397`, `TfrmTagDB`).
- **Native BIFF8 `.XLS` Database Engines & Live Import/Export**:
  - **Event Manager Database** (`cmore_generate_event_xls`, `cmore_parse_event_xls`, `cmore_import_event_manager`, `cmore_export_event_manager`) supporting both `Simple(Alarm)` (30 columns, `ExportEventManagerSimple.ini`) and full `All` multi-action events (26 columns, `ExportEventManager.ini`, across all 10 EA7 event action types: `Alarm`, `Tag`, `TagCopy`, `Mail`, `Sound`, `ScreenChange`, `ScreenCapture`, `FTP`, `MessageBox`, `Backlight`).
  - **Message Database** (`cmore_generate_message_xls`, `cmore_parse_message_xls`, `cmore_import_message_database`, `cmore_export_message_database` across Languages `1..9`).
  - **Multi-Language & Address Book `.XLS`** (`cmore_export_language_edit`, `cmore_parse_language_xls`, `cmore_update_language_xls`, `cmore_import_language_edit` using C-more 2.78's native 12-column `Key1..Key3` + `Language1..Language9` schema; `cmore_generate_address_book_xls`, `cmore_parse_address_book_xls`, `cmore_import_address_book`, `cmore_export_address_book` for `(Mail)<stem>.XLS` & `(FTP)<stem>.XLS`).
- **Unicode UTF-16LE Recipe Sheet Engine & Live CRUD** (`cmore_generate_recipe_csv`, `cmore_parse_recipe_csv`, `cmore_import_recipe_sheet` `40440`, `cmore_export_recipe_sheet` `40441`, `cmore_manage_recipe_sheets` `40401`).
- **Expanded PLC-to-HMI Tag Bridges across 28 Verified EA7 Protocols**:
  - **Do-more Designer -> C-more EA7** (`cmore_convert_domore_tags`): Converts Do-more Element Documentation & `*_EXPORT_CMORE.csv` exports into EA7 Tag CSVs for **Do-more Ethernet (`2510`)**, **Do-more Serial (`2500`)**, or **Modbus TCP/IP (`211`)**.
  - **CLICK / Productivity Series / Modbus -> C-more EA7** (`cmore_convert_plc_tags`): Native CLICK Koyo Serial (`107`) or 1-origin Modbus TCP/RTU (`211`/`200`) address translation.
  - **Allen-Bradley / Rockwell Studio 5000 -> C-more EA7** (`cmore_convert_l5k_tags`): Converts `.L5K`, `.L5X` XML, and RSLogix 5000 Tag CSV exports into EA7 Tag CSVs for **Control/CompactLogix EtherNet/IP (`409`)** or DF1 (`401`/`400`), expanding custom `DATATYPE` UDTs, `TIMER`/`COUNTER`/`CONTROL`/`PID`, 1D arrays, `ALIAS` targets, and `Program:<Prog>.<Tag>` tags.
- **Atomic Project, Protected OEM Copy, Panel Manager, Network & `CF1`/`CF2`/`USB` Data Logging**: `cmore_create_project` (`40290`), `cmore_save_protected_project` (`40292`), `cmore_close_project` (`40363`/`57665`), `cmore_import_project_data` (`40297`), `cmore_configure_panel_manager` (`40404`), `cmore_manage_plc_devices`, `cmore_configure_panel_network` (`40409`: `General`, `Ethernet Port`, `CF1 SLOT (EA-ECOM)` Port 2, `DNS`, `Web`, `FTP`, `Email`, `Remote Access`), `cmore_configure_passwords` (`40406`), `cmore_configure_languages` (`40407`), `cmore_configure_clock_and_protection`, `cmore_configure_data_logging` (`Compact FLASH1`/`Compact FLASH2`/`USB`), and `cmore_inspect_data_logging`.

### 2. Direct Win32 + Borland VCL Multi-Tab Object Placement, 1-Pixel Geometry & Screen/Object CRUD
- **Per-Monitor V2 DPI Awareness & Unoccluded Screenshots**: Computes real monitor virtualization scale (`240 / 96 = 2.5x` on 4K 250% displays) plus cropped `PrintWindow(PW_RENDERFULLCONTENT)` PNG capture (`cmore_screenshot`) and batch screen image export (`cmore_export_screen_images`, `40296`).
- **Direct Object Creation & Multi-Tab VCL Widgets across all 51 Active EA7 Objects (`cmore_place_objects_batch`)**:
  - Dispatches native Win32 creation `WM_COMMAND`s (`50001..50255`, with automatic `Parts List` drag fallback) and configures Borland VCL (`OBJPPG_EA*.dll`) dialogs across `General`, `Message`, `Pen`, `Display`, `Move`, `Rotation`, `Option`, and `Password` tabs — including `Pushbutton`, `Indicator Light`, `Switch`, `Radio Button`, `Step Switch`, `Tri-State Switch`, `Thumbwheel`, `Numeric Entry`, `Numeric Display`, `Analog Meter`, `Bar Meter`, `Circle Meter`, `Slider`, `Multi-State Text Indicator`, `Line Trend Graph` (pens `1..16` + `log_data`), `PID Faceplate` (`Bar`/`Trend`), `Digital Clock` / `Calendar`, `Alarm Screen` / `Alarm History`, `Call Recipe`, `Popup Window Frame`, `Screen Selector`, `Set Language`, `visibility_tag`, and `password_groups`.
  - **Full 128-Swatch `TfrmColor` Palette & Typography**: Supports swatch indices `0..127`, named industrial colors (`dos_blue`=`51`, `red`=`16`, `button_grey`=`10`, `green`=`32`, `yellow`=`24`, `tan`=`31`, `silver`=`12`, `off_white`=`14`, `white`=`15`, `black`=`0`, `dark_grey`=`7`), `#RRGGBB` hex, multiline `\n` captions, `bold: true` (`TfrmFontSetting`), `font_size`, `TfrmAlignment` 3x3 alignment, and `leading_zeros` / `zero_fill`.
- **1-Pixel Geometry, Non-Mutating Property Readback & Existing-Object CRUD**: `cmore_list_screens`, `cmore_manage_screen` (`new`/`duplicate`/`delete`/`copy`/`paste`), `cmore_list_screen_objects`, `cmore_inspect_screen_objects` (1px geometry + overlap/out-of-bounds checker), `cmore_inspect_object_properties`, `cmore_modify_screen_object`, `cmore_arrange_screen_objects` (including 1px arithmetic `distribute_horizontally`/`distribute_vertically`), `cmore_manage_libraries`, and `cmore_configure_custom_keypad` (`#10001..#10005`).
- **Per-Tag Cross-Reference, Navigation Flow Graph & Full Project Audit**: `cmore_inspect_cross_reference_and_flow` (`TagName -> [{screen_number, object_name, object_type, property}]` + directed screen navigation graph & BFS `orphan_screens`), `cmore_get_project_diagnostics` (`40419` + `40396` + `40443`), and `cmore_audit_project`.
- **Actionable EA7 Capability Guards**: Fails fast with clear EA7-specific guidance when given EA9-only inputs (`QR`, `Alarm List`, dead 2.78 stubs `Print Screen`/`Call Ladder`, `Math` event action, `EventTagCombination`, symbolic/Micro800 protocols `2511`/`2501`/`113`/`415`/`413`, `portrait=True`, `EA9-*` models, `.eap9` projects, or design-time `lock`/`unlock`/`hide`/`show`).

### 3. Interactive `EA-Run.exe` Simulator Control & Industrial Safety Interlocks
- **Interactive Simulator Automation** (`cmore_launch_simulator` + `cmore_simulator_control`): Automatically confirms `"Simulate"`, tiles `C-more Simulation` (`EA-Run`) and `Simulation` (`#32770` Tag/Screen List) side-by-side without overlap, reads and writes simulated tag values (`get_tags`, `set_tag`), switches screens (`switch_screen`), enters PINs (`enter_password`), acknowledges alarms (`ack_alarm`), taps logical `(x, y)` panel coordinates (`tap`), and cleanly stops `EA-Run.exe` (`stop`).
- All live physical EA7 panel commands (`cmore_transfer_to_panel`, `cmore_read_from_panel`, `cmore_panel_command`) require explicit `confirm_live_panel=True`.
- Automatic timestamped backups before project/CSV writes and JSONL audit logging (`~/.cmore-programmer-mcp/audit.jsonl`).

---

## Repository Structure

```text
├── dist/
│   ├── C-more-2.78SP2-MCP-InstallerV6.2.cmd
│   └── C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt
├── src/cmore_programmer_mcp/
│   ├── server.py             # FastMCP server (91 tools, 4 resources, 3 prompts, HTTP port 8766)
│   ├── cmore_controller.py   # High-level EA-PGM.exe v2.78.2.0 & EA-Run.exe orchestration
│   ├── win_uia.py            # Win11 4K HiDPI Win32 + Borland VCL + PropList.dll + Simulator engine
│   ├── cmore_csv.py          # 9-col Tag CSV, Do-more bridge & EA7 Landscape layout planner
│   ├── cmore_xls_recipe.py   # BIFF8 .XLS, UTF-16LE Recipe, Rockwell L5K/L5X & CLICK/Productivity bridges
│   ├── knowledge.py          # 12 EA7 models, 28 protocols, 51 HMI objects (cmd_id 50001..50255), 128 colors
│   ├── safety.py             # Live-panel confirmation interlocks, backups & JSONL audit log
│   ├── config.py             # C-more v2.78 SP2 discovery, PE version reader & UAC VirtualStore lookup
│   ├── doctor.py             # CLI diagnostics (`cmore-mcp-doctor`)
│   └── installer_verify.py   # Live stdio self-test & UTF-8 no-BOM config merger (`cmore-mcp-verify`)
├── scripts/
│   ├── SmartInstaller.ps1    # 6-stage Windows 11 PowerShell 5.1/7+ interactive installer
│   └── build_installer_bundle.py  # Deterministic single-file .cmd builder & SHA-256 verifier
├── configs/                  # Example Antigravity (stdio & HTTP bridge) and Claude configs
├── tests/                    # 25 pytest unit & bundle-integrity tests
├── INSTALL.bat               # Local folder installer entry point
├── START_HERE.txt            # Windows 11 quick-start guide
├── CHANGELOG.md              # Release history (V1.0 -> V6.1)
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

---

## Revision History (`V1.0` -> `V6.1`)

- **`V6.1` (`v6.1.0` — 2026-12-28) — `91 / 91` Zero-Touch Live Verification Hardening:**
  - Resolved all 7 findings from the live 91-tool `EA7-T12C` (`800x600`, 4K @ 250% HiDPI) audit so all 91 tools operate 100% zero-touch: top-to-bottom `TComboBox` sorting & zero-leak `#32770` error handling in `cmore_configure_plc_to_panel`; ComDlg32 `cid=1152` + `Dlg 5069` screen/database selection in `cmore_import_project_data`; `LVM_GETSUBITEMRECT` Column 3 `Value` editing & DPI-virtualization-proof 60 ms `tap` hold in `cmore_simulator_control`; verified `Dlg 333` (`1311`/`1312`/`1314`), `Dlg 5021` (`1322` + `Rename`), and `Dlg 5022` (`1314`) control IDs in `cmore_manage_screen` & `cmore_configure_screen`; pre-drop floating `Property List` closure on `800x600`+ panels, `TfrmSetLanguage` slot selection, and `TfrmLineTrendGraph` lazy-focus multi-pen binding in `cmore_place_objects_batch`; deterministic 1px alignment & `Property List` scroll cache validation in `cmore_arrange_screen_objects`; and `SAFETY INTERLOCK` enforcement in `cmore_read_from_panel`.
- **`V6.0` (`v6.0.0` — 2026-12-27) — Full 91-Tool Parity with C-more 6.8 EA9 MCP `v2.5.0` (`41` -> `91` Tools):**
  - Expanded from `41` to **`91` MCP tools** (1:1 tool-name parity with `cmore-ea9-programmer` `v2.5.0`) across all **12 EA7 panel models** (`HMIType.ini`), **28 PLC protocols** (`Driver\DEVICE.INI`), and **51 active EA7 HMI object types**, verified end-to-end across **62/62 live zero-touch steps** on `EA-PGM.exe` `v2.78.2.0` & `EA-Run.exe` `v2.78.2.0`.
  - Added native BIFF8 `.XLS` offline + live Import/Export engines for **Event Manager** (`30`-col `Simple(Alarm)` & `26`-col `All` across all 10 EA7 actions), **Message Database** (`String1..String9`), **Address Book** (`(Mail)<stem>.XLS` & `(FTP)<stem>.XLS`), and **Language Edit** (12-col `Key1..Key3` + `Language1..9`), plus UTF-16LE **Recipe Sheet** `.csv` Import/Export/CRUD (`40440`/`40441`/`40401`).
  - Added **CLICK / Productivity / Modbus** (`cmore_convert_plc_tags`) and **Rockwell Studio 5000 `.L5K`/`.L5X`/Tag CSV -> Protocol `409`** (`cmore_convert_l5k_tags`) tag bridges alongside Do-more (`2510`/`2500`/`211`).
  - Added atomic `cmore_create_project`, `cmore_save_protected_project`, `cmore_close_project`, `cmore_import_project_data`, `cmore_configure_panel_manager`, `cmore_manage_plc_devices`, `cmore_configure_panel_network` (including `CF1 SLOT (EA-ECOM)` Port 2), `cmore_configure_passwords`, `cmore_configure_languages`, `cmore_configure_clock_and_protection`, `cmore_configure_data_logging` & `cmore_inspect_data_logging` (`Compact FLASH1`/`Compact FLASH2`/`USB`), and `cmore_configure_custom_keypad` (`#10001..#10005`).
  - Added direct Win32 object creation (`50001..50255`) + multi-tab Borland VCL dialog configuration & non-mutating property readback (`cmore_inspect_object_properties`), `cmore_list_screens`, `cmore_manage_screen`, `cmore_list_screen_objects`, `cmore_inspect_screen_objects`, `cmore_modify_screen_object`, `cmore_arrange_screen_objects` (including 1px arithmetic `distribute_horizontally`/`distribute_vertically`), `cmore_export_screen_images`, `cmore_manage_libraries`, live `cmore_manage_tags` CRUD/rename, `cmore_get_project_diagnostics`, `cmore_inspect_cross_reference_and_flow`, `cmore_audit_project`, interactive `cmore_simulator_control`, and actionable EA7 capability guards.
- **`V5.1` (`v5.1.0` — 2026-12-25):** Closed-loop `Height` commit on `Property List` (`40437`, `cid=5027`), bold typography (`TfrmFontSetting`), `leading_zeros` / `zero_fill`, ~4x Win32 HWND batch placement speedup, and fail-fast pre-GUI validation (`41` tools).
- **`V5.0` (`v5.0.0` — 2026-12-25):** 1-pixel `Property List` geometry, `cmore_set_grid_options`, `cmore_clear_screen`, full 128-swatch `TfrmColor` palette, multiline `\n` captions, and `already_open` launch guard (`39` -> `41` tools).
- **`V4.1` (`v4.1.0` — 2026-12-25):** `Parts List` (`5008`) `Default` drag, `Dynamic Text` dual-tag support, and post-`OK` error-modal recovery.
- **`V4.0` (`v4.0.0` — 2026-12-25):** General-tab Borland VCL DFM scoping, 250% HiDPI scaled canvas drops, and cropped `PrintWindow` PNG screenshots.
- **`V3.0` (`v3.0.0` — 2026-12-25):** `MDIClient` (`59648`) + `Object List` (`5007`) depth-1 lookup, `LVM_ENSUREVISIBLE` screen switching, and `THintWindow` exclusion.
- **`V2.0` (`v2.0.0` — 2026-12-25):** Resolved 15 live EA7-T8C field findings and expanded from `35` -> `39` tools.
- **`V1.0` (`v1.0.0` — 2026-12-25):** Initial Windows 11 MCP server (`35` tools) and self-extracting `.cmd` Smart Installer.

Full release notes & SHA-256 checksum history: [`CHANGELOG.md`](CHANGELOG.md) and [`dist/C-more-2.78SP2-MCP-InstallerV6.1-Revision-Notes--And-SHA256-Hashes.txt`](dist/C-more-2.78SP2-MCP-InstallerV6.1-Revision-Notes--And-SHA256-Hashes.txt).

## License

MIT — see [`LICENSE`](LICENSE).
