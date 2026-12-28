# Changelog — C-more v2.78 for EA7 MCP Server

All notable changes and verified installer SHA-256 checksums across releases (`V1.0` -> `V6.2`).
For the pure-ASCII Windows release checksum log (including `V6.2` installer and embedded payload SHA-256 hashes), see [`dist/C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt`](dist/C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt).

---

## [V6.2] (`v6.2.0`) — 2026-12-28
- **Installer:** [`dist/C-more-2.78SP2-MCP-InstallerV6.2.cmd`](dist/C-more-2.78SP2-MCP-InstallerV6.2.cmd)
- **Checksums & Revision Log:** [`dist/C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt`](dist/C-more-2.78SP2-MCP-InstallerV6.2-Revision-Notes--And-SHA256-Hashes.txt)

### Fixed & Hardened (`91 / 91` MCP Tools — Strict 100.0% Zero-Touch Live Verified on `EA-PGM.exe` & `EA-Run.exe` `v2.78.2.0` @ 4K 250% HiDPI)
1. **`cmore_simulator_control` — `set_tag` 250%-HiDPI Scrollbar Fix, Strict Readback Verification & EA7 `Keypad_Password.scr` Touch Keypad:**
   - Fixed `get_win32_listview_subitem_screen_center()` to compute true client origin via `WS_EX_CLIENTEDGE` / `WS_BORDER` instead of `(ww_phys - cw_phys) // 2` (which included the 42 px `WS_VSCROLL` scrollbar at 250% DPI), clamped click `cx` strictly left of `WS_VSCROLL`, added `LVM_SCROLL` (`+400` / `-400`) horizontal scrolling for Column 3 (`Value`), and verified readback before setting `"ok": True` (returning `"before"`, `"after"`, and `"error"` on mismatch).
   - Added binary-verified EA7 `Keypad_Password.scr` (`200 x 200` logical client pixel touch keypad) automation for `#32770` `Enter Security Code` in `enter_password` (`CL`, `0..9`, `-`, `Enter`, `Cancel`), `password_prompt_open` detection in `switch_screen` and `status`, plus `TTntCheckBox.UnicodeClass` & `BS_AUTOCHECKBOX` Password-group checkbox detection across `Screen Option` (`cmore_configure_screen`) and VCL object `Password` tabs.
2. **`cmore_place_objects_batch` & `cmore_inspect_object_properties` — `Thumbwheel` & `Multi-State Indicator`:**
   - Excluded `TfrmThumbwheel.cmbDataType` (`'Unsigned Decimal'`, `'Hex'`, `'BCD'`) from `_get_wide_tag_combos()` and `read_vcl_object_dialog()` so `cmbTag` (`Top=220`) is always bound and read back accurately, with automatic `BCD` format selection for `BCD_int_16`/`32` tags.
   - Fixed `TfrmMultiStateIndicator` (`Message` tab): clicks `optBitNumber` / `optMsgNumber` reliably on `General`, clicks `btnIns` (`'Add New'`), populates `edtMsgNo` / `cmbBitNo` and `TTntRichEdit.UnicodeClass` (`reMessage`), avoids triggering `'Set Attributes'` / `'Change Attributes'` sub-dialogs, and reads back `messages` in `read_vcl_object_dialog()`.
3. **`cmore_get_project_diagnostics` & `cmore_audit_project` — Authoritative Tag Counts & Memory Breakdown Columns:**
   - Populated `tag_counts` directly from `_inspect_tag_database_inventory()` (`total_user_tags`, `used_user_tags`, `unused_user_tags`, `unused_tag_names`).
   - Fixed EA7 `Project Memory` (`40443`) `SysListView32` `[No., Item, Size]` column parsing in `runtime_memory.breakdown`.
4. **`cmore_inspect_ui` & `cmore_ui_action` — `EA-Run.exe` Simulator Target Support:**
   - Added `_resolve_ui_target_window()` supporting `target='simulator'` / `'simulator_display'`, `'simulator_tags'` / `'simulator_control'`, and `'simulator_dialog'` across both `cmore_inspect_ui` and `cmore_ui_action`.

---

## [V6.1] (`v6.1.0`) — 2026-12-28
- **Installer:** `dist/C-more-2.78SP2-MCP-InstallerV6.1.cmd` (`328,338` bytes)
- **Installer SHA-256:** `9b3a2cd0e3b044d3c0b570aea5fcebdc8412d7829d3ea6463a32adf36b4bc037`
- **Embedded Payload SHA-256:** `28593d28ff72676cb39c5d650474727829a8e4bbef0aaa1a9271df0457940e72`

### Fixed & Hardened (`91 / 91` MCP Tools — 100% Zero-Touch Live Verified on `EA-PGM.exe` & `EA-Run.exe` `v2.78.2.0` @ 4K 250% HiDPI)
1. **`cmore_configure_plc_to_panel` — VCL `TComboBox` Top-to-Bottom Row Order & Zero-Leak Error Modal Guard:**
   - Sorted visible `TComboBox` HWNDs strictly by `rect.top` ascending on both `Panel to PLC` (`row 0` = `cboCurScr` Word) and `PLC to Panel` (`row 0` = `cboSwitchScr` Word, `row 1` = `cboBeeper` Discrete `buzzer_tag`, `row 6` = `cboStartScrSaver` Discrete `backlight_tag`), fixing Delphi's reverse Z-order enumeration and `Error TAG-002` datatype mismatch.
   - Hardened `_confirm_dialog_ok_and_wait_closed()` to check `IsWindowVisible(dlg_handle)` directly and detect, dismiss, and report any owned `#32770` error popup (`TAG-002`, `GUI-093`, etc.) while cancelling `TfrmPLCPanel` cleanly (`active_dialog: null`, `main_window.is_enabled: true`).
2. **`cmore_import_project_data` — ComDlg32 `cid=1152` `Open` Dialog & `EA-PGM Dlg 5069` Full Automation:**
   - Added `cid=1152` (`TOpenDialog`/ComDlg32 filename `Edit`) detection on the initial `#32770` `Open` dialog (`40297`) with fail-fast error reporting if no source `.eap` is selected.
   - Automated `EA-PGM Dlg 5069` (`Import Project Data`): checks `Screen Data` (`cid=1444`), selects all or specified screens in `LBS_MULTIPLESEL` `ListBox` (`cid=1308`, `LB_SETSEL`), checks `Tag Name`, `Message`, `Event`, `Address Book`, and `Recipe` Database checkboxes (`cids 1708..1714`), and confirms post-import popups.
3. **`cmore_simulator_control` — `set_tag` SubItem Column 3 (`Value`) & 4K HiDPI First-Click `tap`:**
   - Added `get_win32_listview_subitem_screen_center()` (`LVM_GETSUBITEMRECT`) so `set_tag` double-clicks Column 3 (`Value`) in `EA-Run.exe`'s `SysListView32` (`cid=1005`) and commits Discrete toggles and inline `Edit` numeric/string values reliably.
   - Replaced `ClientToScreen` (which suffers 96-DPI logical virtualization drift on DPI-unaware `EA-Run.exe` at 250% HiDPI) with exact physical frame-border geometry (`GetWindowRect` + `GetClientRect`) and a 60 ms `LBUTTONDOWN` -> `LBUTTONUP` touch hold so buttons actuate on the very first `tap`.
4. **`cmore_manage_screen` & `cmore_configure_screen` — Verified `New Screen` (`Dlg 333`), `Rename Screen` (`Dlg 5021`) & `Screen Option` (`Dlg 5022`) IDs:**
   - Targeted `cid=1311` (`Screen Number`), `cid=1312` (`Screen Name`), and `cid=1314` (`Screen Description`) directly in `New Screen` (`40173`).
   - Focused the Navigation screen item before `Screen -> Rename` (`40218`), targeted `cid=1322` (`To -> Screen Name`) + `cid=1` (`Rename` button) in `Dlg 5021`, and routed `description` updates to `Screen Option` (`40223`) `General` tab `cid=1314`.
5. **`cmore_place_objects_batch` — Right-Side Canvas Occlusion Guard (`800x600`+), `Set Language` & `Line Trend Graph` Multi-Pen:**
   - Closed floating `Property List` (`40437`) before each object's canvas drop so right-side drops (`x >= 446` on `800x600` / `1024x768` panels) are never intercepted.
   - Fixed `TfrmSetLanguage` `cmbPanelLanguage` (`"1 - English"`, `"2 - Spanish"`) slot selection + `CBN_SELCHANGE` notification.
   - Fixed `TfrmLineTrendGraph` multi-pen binding across `cmbTag1Name..cmbTag16Name` by focusing each row first (triggering Delphi `PenTagComboBoxEnter` lazy tag-list population) followed by `{TAB}` (triggering `PenTagComboBoxExit` to commit and enable the next pen row and legend edit).
6. **`cmore_arrange_screen_objects` — Deterministic 1px Alignment & `Property List` Cache Validation:**
   - Replayed cached scroll anchors for all `Property List` item counts (`cnt <= 20` and `cnt > 20`), cleared `_plist_hit_cache` on object/pane switches, retried fresh bitmap header detection whenever any of the 4 `Position` cells returns `None`, and added exact 1px `Property List` execution for `align_*` and `same_*`.
7. **`cmore_read_from_panel` — Live Panel Safety Interlock Alignment:**
   - Added `"file.read_from_panel"` (`40445`) to `LIVE_PANEL_MUTATION_COMMANDS` so `cmore_read_from_panel(confirm_live_panel=False)` enforces `SAFETY INTERLOCK` consistently with its schema documentation and `cmore_transfer_to_panel`.

---

## [V6.0] (`v6.0.0`) — 2026-12-27
- **Installer:** `dist/C-more-2.78SP2-MCP-InstallerV6.0.cmd` (`313,542` bytes)
- **Installer SHA-256:** `cb4bd6f75a1603bbacdd6b1bdea3409a4a606e481c260d27574278c1d5862764`
- **Embedded Payload SHA-256:** `6e8f5b1888c309499ad49b0f4c6375204a3706677aeabb6dd52f4f5f11b0327d`

### Added (Full 91-Tool Parity with C-more 6.8 EA9 MCP `v2.5.0` — `41` -> `91` Tools)
- **50 New MCP Tools (`91` Total Tools, `4` Resources, `3` Prompts)** achieving complete 1:1 tool-name parity with `cmore-ea9-programmer` (`v2.5.0`) tailored specifically to AutomationDirect C-more Ver 2.78 SP2 (`EA-PGM.exe` `v2.78.2.0` & `EA-Run.exe` `v2.78.2.0`) and all **12 EA7 Series Touch Panels** (`HMIType.ini`):
  - **Project Lifecycle & OEM Deployment:** `cmore_create_project` (`40290`), `cmore_save_protected_project` (`40292`), `cmore_close_project` (`40363` / `57665`), and `cmore_import_project_data` (`40297`).
  - **Panel & Project Setup Subsystems:** `cmore_configure_panel_manager` (`40404`), `cmore_manage_plc_devices` (`list`/`add`/`configure`/`rename`/`delete` across Serial & Ethernet), `cmore_configure_panel_network` (`40409`: `General` `Save settings to Project` + `Panel Name`, `Ethernet Port`, `CF1 SLOT (EA-ECOM)` Port 2, `DNS`, `Web`, `FTP`, `Email`, `Remote Access`), `cmore_configure_passwords` (`40406` Groups `1..8`), `cmore_configure_languages` (`40407` 2-column Slots `1..9`), `cmore_configure_clock_and_protection` (`40248`, `40408`, `40438`), `cmore_configure_data_logging` & `cmore_inspect_data_logging` (EA7 `Compact FLASH1` `CF1` / `Compact FLASH2` `CF2` / `USB` storage with seamless `SD1` -> `CF1` / `SD2` -> `CF2` aliasing), and `cmore_configure_custom_keypad` (`40403` `#10001..#10005` virtual keypads).
  - **Native BIFF8 `.XLS` Database Engines & Live Import/Export:**
    - **Event Manager Database** (`cmore_generate_event_xls`, `cmore_parse_event_xls`, `cmore_import_event_manager`, `cmore_export_event_manager`) supporting 30-column `Simple(Alarm)` (`ExportEventManagerSimple.ini`, case-sensitive `'Outside'`/`'Range'` `AlarmState` and `'B16'`/`'B32'`/`'A'` `TagDataType`) and 26-column `All` multi-action events (`ExportEventManager.ini`, Row 0 headers + Rows 2..11 action legends + Row 12+ data across all 10 EA7 event actions).
    - **Message Database** (`cmore_generate_message_xls`, `cmore_parse_message_xls`, `cmore_import_message_database`, `cmore_export_message_database` across `String1..String9`).
    - **Address Book Database** (`cmore_generate_address_book_xls`, `cmore_parse_address_book_xls`, `cmore_import_address_book`, `cmore_export_address_book` for `(Mail)<stem>.XLS` & `(FTP)<stem>.XLS`).
    - **Multi-Language Edit Database** (`cmore_export_language_edit`, `cmore_parse_language_xls`, `cmore_update_language_xls`, `cmore_import_language_edit` using C-more 2.78's native 12-column `Key1..Key3` + `Language1..Language9` schema).
  - **UTF-16LE Recipe Sheet Engine & Live CRUD:** `cmore_generate_recipe_csv`, `cmore_parse_recipe_csv`, `cmore_import_recipe_sheet` (`40440`), `cmore_export_recipe_sheet` (`40441`), and `cmore_manage_recipe_sheets` (`40401` `list`/`rename`/`delete`).
  - **Expanded PLC-to-HMI Tag Bridges across 28 EA7 Protocols:** `cmore_convert_plc_tags` (AutomationDirect CLICK `107`/`211`, Productivity `211`, Generic Modbus `211`/`200`) and `cmore_convert_l5k_tags` (Rockwell Studio 5000 `.L5K`/`.L5X`/Tag CSV -> EA7 EtherNet/IP Protocol `409` or DF1 `401`/`400` with UDT/TIMER/COUNTER/1D-array expansion).
  - **Screen & Multi-Tab Borland VCL Object Inspection/CRUD:** `cmore_list_screens`, `cmore_manage_screen` (`new`/`duplicate`/`delete`/`copy`/`paste`), `cmore_list_screen_objects`, `cmore_inspect_screen_objects` (1px geometry + foreground overlap & bounds checker), `cmore_inspect_object_properties` (non-mutating multi-tab VCL dialog readback), `cmore_modify_screen_object` (`select`/`move`/`resize`/`geometry`/`edit`/`delete`/`duplicate`/`bring_to_front`/`send_to_back`/`bring_forward`/`send_backward`), `cmore_arrange_screen_objects` (align, match size, group/ungroup, `copy_to_screen`, and 1-pixel arithmetic `distribute_horizontally`/`distribute_vertically`), `cmore_export_screen_images` (`40296`), and `cmore_manage_libraries` (`sound`/`graphic`/`object`/`screen`).
  - **Live Tag DB CRUD, Cross-Reference, Diagnostics & Interactive Simulator:** `cmore_manage_tags` (`list`/`add`/`edit`/`rename` with automatic bound-widget propagation/`delete`/`delete_unused`), `cmore_get_project_diagnostics` (`40419` + `40396` + `40443`), `cmore_inspect_cross_reference_and_flow` (per-tag cross-reference + BFS `orphan_screens` navigation graph), `cmore_audit_project`, and `cmore_simulator_control` (`status`/`get_tags`/`set_tag`/`switch_screen`/`enter_password`/`ack_alarm`/`tap`/`stop`).

### Fixed & Hardened (`62 / 62` Live Zero-Touch Verification Steps Passed on `EA-PGM.exe` & `EA-Run.exe` `v2.78.2.0`)
- Direct Win32 object creation (`50001..50255`) with automatic `Parts List` drag fallback and full multi-tab Borland VCL (`OBJPPG_EA*.dll`) configuration across all **51 active EA7 HMI object types**.
- Actionable EA7 `ValueError` capability guards on EA9-only inputs (`QR`, `Alarm List`, disabled 2.78 stubs `Print Screen`/`Call Ladder`, `Math` event action, `EventTagCombination`, symbolic/Micro800 protocols `2511`/`2501`/`113`/`415`/`413`, `portrait=True`, `EA9-*` models, `.eap9` projects, and design-time `lock`/`unlock`/`hide`/`show`).
- Strict unowned `Afx:*` main-frame filtering in `find_cmore_window()` and simultaneous coexistence guard ignoring any concurrent C-more EA9 (`Ver6.x` / `.eap9`) IDE windows.
- Leaf ComDlg32 / Delphi `TOpenDialog` (`Edit cid=1152`) pure Win32 `WM_SETTEXT` + `EN_CHANGE` + `BM_CLICK` completion, `LVS_OWNERDRAWFIXED | LVS_OWNERDATA` `TfrmTagDB` handling, and dual-window `EA-Run.exe` (`C-more Simulation` + `#32770` `Simulation`) synchronization and non-overlapping tiling.

---

## [V5.1] (`v5.1.0`) — 2026-12-25
- **Installer:** `dist/C-more-2.78SP2-MCP-InstallerV5.1.cmd` (`152,304` bytes)
- **Installer SHA-256:** `92df9e179159abafd7c19b12c228a85c4bad58f7bf532814a376c521f70f15de`
- **Embedded Payload SHA-256:** `6c3c3fe6cfc842765ccaa69bdbe95dcbbfe28040721b3772b1c5656911b09ef3`

### Fixed & Added
- **Closed-Loop `Height` Commit (`Property List` `40437`):** Added row-count stabilization polling plus closed-loop verification against the live in-place `Edit` HWND (`cid=5027`) and final `GetWindowTextW` readback on `Height`, fixing missed `Height` commits on `index=0` and immediately after `object_type` switches.
- **Bold Typography (`TfrmFontSetting`):** Automated `Font` -> `Font Format Setting` -> uncheck `Use Default Font` -> `Bold` / `Regular` in `cmbStyle` + `font_size` in `cmbSize` -> `OK` across 1-state and 2-state objects.
- **Leading Zeros / Zero Fill (`leading_zeros` / `zero_fill`):** Automated `Display Format` `cmbJustify` (`"Leading Zeros"` vs `"Leading Spaces"`) on `Numeric Entry` and `Numeric Display`, and fixed left/right sorting on `Total Digits` vs `Fractional Digits`.
- **~4x Batch Placement Speedup (`~4.5s/obj`):** Replaced COM UIA `desktop.windows()` / `dlg.descendants()` traversals with `<1 ms` native Win32 `EnumWindows` / `EnumChildWindows` + `PostMessageW(BM_CLICK)`, direct Win32 `SetCursorPos`/`mouse_event`, `<0.5 ms` `CB_SETCURSEL` existing-tag selection, `Parts List[0]` same-type caching, and `Property List` `"Position"` row caching.
- **`Rectangle` & `Indicator Light` Enhancements:** Scoped `line_width` strictly to `TfrmRectangle`'s `Outline` groupbox and verified full 2-state `Indicator Light` styling.
- **Fail-Fast Pre-GUI Validation & Aliases:** Rejects missing/unknown `object_type` and missing `tag_name` in `<1 ms` before opening any GUI dialog, while accepting `type`, `tag`, `w`, `h`, `zero_fill`, `fg_color`, `bg_color`, and `border_width` aliases.

---

## [V5.0] (`v5.0.0`) — 2026-12-25
- **Installer SHA-256:** `d958f4733b57257b2386bd1bcdb7719a8356d0ba41711cd56825e679291f1942` (`140,830` bytes)
- **Embedded Payload SHA-256:** `e44e14dfeb083ae4ecd946da064e9fc859487cf36ad4a445e422ce921acef502`
- Added `cmore_clear_screen` and `cmore_set_grid_options` (**39 -> 41 tools**), 1-pixel `Property List` (`40437`) geometry, full 128-swatch `TfrmColor` palette resolver & picker (`dos_blue`=`51`, `red`=`16`, `button_grey`=`10`, `green`=`32`, `yellow`=`24`, `tan`=`31`, `#RRGGBB`), multiline `\n` captions in `TTntMemo`, `Simulate=OFF`, screen background color & background template screen preview, and already-open `.eap` deadlock guard.

## [V4.1] (`v4.1.0`) — 2026-12-25
- **Installer SHA-256:** `17592eeb150097a482b44ccd58d280a0ce512f6e1767839f78f82c71fd8fb963` (`126,538` bytes)
- **Embedded Payload SHA-256:** `c2cf65074afe24239a807a26146d8b06a41acee5585545e29c1a72dc2b0f262a`
- Fixed `Object List` scroll misses by dragging index `0` (`Default`) from `Parts List` (`5008`), added `Dynamic Text` dual-tag (`trigger_tag` + `string_tag`) support, and added post-`OK` error-modal / stuck-dialog recovery.

## [V4.0] (`v4.0.0`) — 2026-12-25
- **Installer SHA-256:** `0db9c3336d517ac0bebb0ac5a0658c02d5399306f2123b42008a913083f58d20` (`121,292` bytes)
- **Embedded Payload SHA-256:** `bb97b3642fe82cf396a6fb9480dab668002edac81e6b1304e2ea986093c8653b`
- Scoped Borland VCL DFM control lookups strictly to the `General` tab, added 250% HiDPI scaled canvas drops (`2.5x`), and cropped `PrintWindow` HiDPI screenshots cleanly.

## [V3.0] (`v3.0.0`) — 2026-12-25
- **Installer SHA-256:** `1a40ff5269aeb5246bbc4822e3c7a1e79b2dd3712b10474f3affdd69fbbd764a` (`114,006` bytes)
- **Embedded Payload SHA-256:** `2ae67e603198da40e919a5864424e896c54f0aa3471ed1ed6f99c180d372482c`
- Added `SysListView32` `LVM_ENSUREVISIBLE` scrolling on `Object List` (`5007`) and `Navigation` `Screen List` (`105`), excluded Delphi `THintWindow` tooltips, and fixed Do-more `// NICKNAMES` CSV resume parsing.

## [V2.0] (`v2.0.0`) — 2026-12-25
- **Installer SHA-256:** `225939e537b889946209f1fd67154c74ebbce8a0d370d6c391a1415553694730` (`109,510` bytes)
- **Embedded Payload SHA-256:** `02b56e9eb937d38aa571e8a54dd5f331d59e8c8bcac52958c9d7e5c6fba06147`
- Resolved 15 live EA7-T8C field findings and expanded from 35 -> 39 tools (`cmore_place_objects_batch`, `cmore_switch_screen`, `cmore_configure_screen`, `cmore_configure_plc_to_panel`).

## [V1.0] (`v1.0.0`) — 2026-12-25
- **Installer SHA-256:** `90f264dc19ae8685f8c8213b39402b62dd1146b9f2b6196ff01f38a82b690a17` (`94,550` bytes)
- **Embedded Payload SHA-256:** `ffaa854600d739eb5d645dba86c660c79c36388a37a0d5d160029fe736487738`
- Initial Windows 11 MCP server (35 tools, 4 resources, 3 prompts) and self-extracting `.cmd` Smart Installer.
