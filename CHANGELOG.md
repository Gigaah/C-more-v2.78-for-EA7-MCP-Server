# Changelog — C-more v2.78 for EA7 MCP Server for Antigravity

All notable changes and verified installer SHA-256 checksums across releases (`V1.0` -> `V5.1`).
For the pure-ASCII Windows release checksum log, see [`dist/C-more-2.78SP2-MCP-InstallerV5.1-Revision-Notes--And-SHA256-Hashes.txt`](dist/C-more-2.78SP2-MCP-InstallerV5.1-Revision-Notes--And-SHA256-Hashes.txt).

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
