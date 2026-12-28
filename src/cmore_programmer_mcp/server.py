"""Windows 11 MCP Server for AutomationDirect C-more Programming Software Ver 2.78 SP2 (EA7 Series Panels — V6.2)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP, Image
from pydantic import BaseModel, ConfigDict, Field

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
from .cmore_xls_recipe import (
    convert_l5k_tags_to_cmore,
    convert_plc_tags_to_cmore,
    generate_address_book_xls,
    generate_event_xls,
    generate_message_xls,
    generate_recipe_csv,
    parse_address_book_xls,
    parse_event_xls,
    parse_language_xls,
    parse_message_xls,
    parse_recipe_csv,
    update_language_xls,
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
You are connected to the C-more Programming Software Ver 2.78 SP2 (EA7 Series Panels) MCP Server V6.2 on Windows 11 (91 tools, 4 resources, 3 prompts).

Core Workflows & Architecture (Verified on EA-PGM.exe Ver 2.78.2.0 & EA-Run.exe Ver 2.78.2.0):
1. INSPECT, CREATE, PROTECT & CLOSE `.eap` PROJECTS ATOMICALLY:
   - Call `cmore_discover_environment` and `cmore_get_state` first.
   - Use `cmore_create_project` to create a brand-new `.eap` project (Landscape EA7 panels `EA7-S6M` .. `EA7-T15C`), `cmore_configure_panel_manager` for DEV001/panel settings, `cmore_manage_plc_devices` for multi-PLC Ethernet/Serial devices (`DEV002+`), `cmore_configure_panel_network` for Port 1 & Dual-Ethernet `CF1 SLOT` (`EA-ECOM`)/Web/FTP/SMTP/Remote Access, `cmore_configure_passwords` for Password Groups 1..8, `cmore_configure_languages` for Languages 1..9, `cmore_configure_clock_and_protection` for Clock Source/Alarm Log Protection/Auto-Save, `cmore_configure_custom_keypad` for EA7's 6 virtual keypads (`40403`), `cmore_save_protected_project` for OEM read-only `.eap` copies, and `cmore_close_project` for zero-touch project close or IDE exit.
2. HYBRID CSV + BIFF8 `.XLS` + UTF-16 RECIPE + IN-PLACE TAG CRUD WORKFLOW:
   - Tag Name Database supports both bulk 9-column CSV (`cmore_generate_tag_csv`, `cmore_validate_tags`, `cmore_import_tag_database`, `cmore_export_tag_database`) AND live in-place CRUD via `cmore_manage_tags` (`list`, `add`, `edit`, `rename` — auto-updating every bound HMI object across all screens — `delete`, `delete_unused`).
   - Event Manager, Message Database, Address Book, and Language Edit in C-more 2.78 require binary BIFF8 `.XLS` workbooks! Use `cmore_generate_event_xls` + `cmore_import_event_manager` (`Simple(Alarm)` or 10-action `All`), `cmore_generate_message_xls` + `cmore_import_message_database`, `cmore_generate_address_book_xls` + `cmore_import_address_book`, and `cmore_export_language_edit` + `cmore_update_language_xls` + `cmore_import_language_edit` (12-column `Key1..Key3, Language1..Language9` schema).
   - Recipe Sheets use UTF-16LE tab-delimited `!Tag:Type` `.csv` files (`cmore_generate_recipe_csv`, `cmore_import_recipe_sheet`, `cmore_export_recipe_sheet`, `cmore_manage_recipe_sheets`).
   - PLC-TO-HMI BRIDGES: Use `cmore_convert_domore_tags` (`2510` Do-more Ethernet or `2500` Do-more Serial), `cmore_convert_plc_tags` (CLICK Serial `107` or 1-origin Modbus TCP `211`, Productivity `212`/`201`, Modbus `211`/`200`), or `cmore_convert_l5k_tags` (Rockwell ControlLogix/CompactLogix `.L5K`/`.L5X`/Tag CSV `409`/`405`/`406`).
3. SCREEN INVENTORY, DEEP VCL OBJECT PROPERTY READBACK, CROSS-REFERENCE & 1PX ALIGNMENT:
   - Use `cmore_list_screens`, `cmore_manage_screen` (`new`, `duplicate`, `delete`, `copy`, `paste`), `cmore_list_screen_objects`, `cmore_inspect_screen_objects` (1px geometry readback + overlap detection), `cmore_inspect_object_properties` (read-only VCL dialog inspection of bound PLC tags, modes, target screens, captions, pens, visibility, and password groups), `cmore_inspect_cross_reference_and_flow`, `cmore_modify_screen_object`, `cmore_arrange_screen_objects` (including 1px arithmetic `distribute_horizontally`/`distribute_vertically`), and `cmore_manage_libraries`.
   - `cmore_place_objects_batch` configures all 51 real EA7 HMI objects zero-touch (rejecting EA9-only `QR` and `Alarm List` with clear guidance; use `Call Alarm Screen` on EA7).
4. INTERACTIVE `EA-Run.exe` SIMULATOR, PROJECT AUDIT & LIVE PANEL SAFETY:
   - Launch `EA-Run.exe` with `cmore_launch_simulator`, drive via `cmore_simulator_control` (`status`, `get_tags`, `set_tag`, `switch_screen`, `enter_password`, `ack_alarm`, `tap`, `stop`), and capture screenshots with `cmore_screenshot(target='simulator' | 'simulator_tags')`.
   - Audit project health with `cmore_audit_project`, `cmore_inspect_cross_reference_and_flow`, `cmore_get_project_diagnostics`, `cmore_configure_data_logging`, and `cmore_inspect_data_logging` (EA7 `CF1`/`CF2`/`USB` storage).
   - Live physical panel state-changing actions (`cmore_transfer_to_panel`, `cmore_read_from_panel`, state-changing `cmore_panel_command`) require `confirm_live_panel=True` (`panel.information` is read-only).
""".strip()


class _FlexItemModel(BaseModel):
    """Base Pydantic schema exposing typed properties in MCP JSON Schema while preserving all alias keys."""

    model_config = ConfigDict(extra="allow")


class TagItemInput(_FlexItemModel):
    protocol_id: int | None = Field(
        default=None,
        description="EA7 ProtocolID (0 for <INTERNAL>, 2510 Do-more Ethernet, 2500 Do-more Serial, 212 Productivity Ethernet, 107 CLICK Serial, 211 Modbus TCP, 409 Logix EtherNet/IP Tag-Based).",
    )
    device_name: str | None = Field(
        default=None,
        description="Device name ('<INTERNAL>' when protocol_id=0, or PLC device such as 'DEV001').",
    )
    tag_name: str | None = Field(default=None, description="Unique C-more tag name (<= 32 chars, e.g. 'Motor_Speed').")
    data_type: str | None = Field(
        default=None,
        description=(
            "C-more 2.78 DataType (case-insensitive; e.g. 'Discrete', 'Signed_int_16', 'Unsigned_int_16', "
            "'Signed_int_32', 'Unsigned_int_32', 'Floating_PT_32', 'BCD_int_16', 'BCD_int_32', 'ASCII_String')."
        ),
    )
    address: str | None = Field(default=None, description="PLC memory address (empty for <INTERNAL>, e.g. 'Y0', 'D10', '400001').")
    data_count: int | None = Field(default=None, description="Element/character count (1 for numeric/discrete; string length for ASCII_String).")
    retentive: int | bool | None = Field(default=None, description="Retentive flag (0/False or 1/True).")
    array_start: int | None = Field(default=None, description="Array start index (default 0).")
    array_end: int | None = Field(default=None, description="Array end index (default 0).")


class MessageItemInput(_FlexItemModel):
    message_number: int | None = Field(default=None, description="1-based Message ID (1..9999). Aliases: 'msg_id', 'number', 'id'.")
    text: str | None = Field(default=None, description="Language 1 message text. Aliases: 'message_text', 'String1'.")
    text_color: int | str | None = Field(default=None, description="Text color swatch (0..127), '#RRGGBB', or color name (e.g. 'white', 'red').")
    back_color: int | str | None = Field(default=None, description="Background color swatch (0..127), '#RRGGBB', or color name (e.g. 'red', 'black').")
    font_size: int | None = Field(default=None, description="Font size in points (default 12).")
    bold: bool | None = Field(default=None, description="Bold font style.")
    log: bool | None = Field(default=None, description="Enable Message Logging to CF1/CF2/USB.")
    String2: str | None = Field(default=None, description="Optional Language 2 message translation (String2..String9 supported).")


class EventActionInput(_FlexItemModel):
    action_type: str | None = Field(
        default=None,
        description=(
            "EA7 Event Action Type (case-insensitive, 10 supported actions): 'Alarm', 'Tag', 'TagCopy' ('Tag Copy'), "
            "'Sound' ('Beep'), 'ScreenCapture', 'Mail', 'FTP', 'Backlight' ('Backlight Off'), "
            "'ScreenChange', or 'MessageBox' ('PopupMessage'). Note: 'Math' is EA9-only."
        ),
    )
    text: str | None = Field(default=None, description="Alarm or PopupMessage text.")
    back_color: int | str | None = Field(default=None, description="Alarm background color (swatch 0..127, hex, or name; EA7 red=16).")
    text_color: int | str | None = Field(default=None, description="Alarm text color (swatch 0..127, hex, or name).")
    tag_name: str | None = Field(default=None, description="Target write tag name for 'Tag' or 'Tag Copy' action.")
    tag_data_type: str | None = Field(default=None, description="Target tag data type code ('D', 'U16', 'S16', 'U32', 'S32', 'F32', 'STR').")
    write_value: str | int | float | None = Field(default=None, description="Constant value to write for 'Tag' action.")
    screen_change: int | None = Field(default=None, description="Destination screen number (1..999) for 'ScreenChange' action.")


class EventItemInput(_FlexItemModel):
    event_name: str | None = Field(default=None, description="Event name (<= 32 chars). Alias: 'name'.")
    tag_name: str | None = Field(default=None, description="Trigger tag name. Aliases: 'trigger_tag', 'tag'.")
    data_type: str | None = Field(default=None, description="Trigger tag data type ('Discrete'/'D', 'Unsigned_int_16'/'U16', 'Floating_PT_32'/'F32', etc.).")
    alarm_state: str | None = Field(default=None, description="Trigger condition ('ON', 'OFF', 'INSIDE', 'OUTSIDE').")
    alarm_text: str | None = Field(default=None, description="Alarm banner/history message text (`mode='simple'`). Aliases: 'alarm_message', 'text'.")
    limit_min: int | float | None = Field(default=None, description="Lower threshold for INSIDE/OUTSIDE numeric triggers.")
    limit_max: int | float | None = Field(default=None, description="Upper threshold for INSIDE/OUTSIDE numeric triggers.")
    back_color: int | str | None = Field(default=None, description="Alarm background color (swatch 0..127, hex, or name; EA7 red=16).")
    text_color: int | str | None = Field(default=None, description="Alarm foreground color (swatch 0..127, hex, or name).")
    confirmation: bool | None = Field(default=None, description="Require operator confirmation/acknowledge.")
    log: bool | None = Field(default=None, description="Log event occurrence to CF1/CF2/USB Alarm Log.")
    actions: list[EventActionInput] | None = Field(default=None, description="Multi-action list when generating Event XLS with `mode='all'`.")


class AddressBookEntryInput(_FlexItemModel):
    name: str | None = Field(default=None, description="Recipient name (mail) or FTP ServerName (ftp).")
    email: str | None = Field(default=None, description="Non-empty recipient e-mail address when `book_type='mail'`. Aliases: 'MailAddress', 'to'.")
    ip_address: str | None = Field(default=None, description="Non-empty FTP server IP/hostname when `book_type='ftp'`. Aliases: 'ip', 'server_ip', 'ServerAddress'.")
    port: int | None = Field(default=None, description="FTP port (default 21).")
    path: str | None = Field(default=None, description="Remote FTP folder path. Aliases: 'folder', 'remote_path', 'Path'.")
    username: str | None = Field(default=None, description="FTP login username. Aliases: 'user', 'ID', or non-numeric 'id'.")
    password: str | None = Field(default=None, description="FTP login password.")
    ssl: str | bool | None = Field(default=None, description="FTP SSL mode ('NONE', 'IMPLICIT', 'EXPLICIT').")


class LanguageTranslationInput(_FlexItemModel):
    Key1: str | None = Field(default=None, description="Screen/section key from exported EA7 Language Edit XLS (e.g. '1 - Main Screen').")
    Key2: str | None = Field(default=None, description="Object name key from exported EA7 Language Edit XLS (e.g. 'PushButton1').")
    Key3: str | None = Field(default=None, description="Property key from exported EA7 Language Edit XLS (e.g. 'OFF Text').")
    Key4: str | int | None = Field(default=None, description="Optional 1-based row index (or Key4 if editing a 13-col file).")
    Language1: str | None = Field(default=None, description="Language 1 text.")
    Language2: str | None = Field(default=None, description="Language 2 translated text.")
    Language3: str | None = Field(default=None, description="Language 3 translated text (Language1..Language9 supported).")


class RecipeColumnInput(_FlexItemModel):
    tag_name: str | None = Field(default=None, description="Tag name bound to this recipe column (e.g. 'TARGET_TEMP'). Alias: 'tag'.")
    data_type: str | None = Field(default=None, description="C-more 2.78 DataType (e.g. 'Unsigned_int_16', 'Floating_PT_32', 'ASCII_String').")
    string_length: int | None = Field(default=None, description="Character length for ASCII_String columns (default 16).")


class RecipeRowInput(_FlexItemModel):
    name: str | None = Field(default=None, description="Recipe data set / row name (e.g. 'Grade_A'). Alias: 'recipe_name'.")
    values: dict[str, Any] | list[Any] | None = Field(
        default=None,
        description="Column values as a tag-keyed dict ({'TARGET_TEMP': 385}) or positional list (['ABS-Black', 385, 12.5]).",
    )


class HmiObjectPlacementInput(_FlexItemModel):
    object_type: str | None = Field(
        default=None,
        description="EA7 HMI object type (51 placeable objects, e.g. 'Pushbutton', 'Indicator Button', 'Numeric Display', 'Numeric Entry', 'Multi-State Text Indicator', 'Line Trend Graph', 'Static Bitmap', 'Call Alarm Screen', 'Calendar'). Alias: 'type'.",
    )
    object_name: str | None = Field(default=None, description="Optional custom EA7 object name in left preview pane (e.g. 'BTN_START').")
    x: int | None = Field(default=None, description="Left pixel coordinate on panel canvas.")
    y: int | None = Field(default=None, description="Top pixel coordinate on panel canvas.")
    width: int | None = Field(default=None, description="Object width in pixels. Alias: 'w'.")
    height: int | None = Field(default=None, description="Object height in pixels. Alias: 'h'.")
    mode: str | None = Field(
        default=None,
        description="Pushbutton / Switch action mode ('Momentary On', 'Momentary Off', 'Toggle', 'Set On', 'Set Off'). Alias: 'button_type'.",
    )
    target_screen: int | None = Field(
        default=None,
        description="Destination screen number (1..999) for 'Screen Change Pushbutton' or 'Show Popup Window'.",
    )
    popup_screen: int | None = Field(default=None, description="Popup screen number (1..999) for 'Show Popup Window' / 'Popup Window Frame'.")
    title_text: str | None = Field(default=None, description="Window title bar caption for 'Show Popup Window'.")
    modal: bool | None = Field(default=None, description="Enable modal popup behavior for 'Show Popup Window'.")
    language_number: int | None = Field(default=None, description="Target Language slot (1..9) for 'Set Language' button.")
    tag_name: str | None = Field(default=None, description="Primary PLC or <INTERNAL> tag name. Alias: 'tag'.")
    indicator_tag: str | None = Field(default=None, description="Secondary indicator/lamp tag (Indicator Button, Bitmap Button, Valve Indicator).")
    string_tag: str | None = Field(default=None, description="ASCII_String tag (Dynamic Text, Text Entry).")
    trigger_tag: str | None = Field(default=None, description="Trigger tag (Dynamic Text, Show Popup Window).")
    read_tag: str | None = Field(default=None, description="Read tag for 'Increment/Decrement Value'.")
    write_tag: str | None = Field(default=None, description="Write tag for 'Increment/Decrement Value'.")
    open_tag: str | None = Field(default=None, description="Open state tag for 'Valve Indicator'.")
    close_tag: str | None = Field(default=None, description="Close state tag for 'Valve Indicator'.")
    sp_tag: str | None = Field(default=None, description="Setpoint (SP) tag for 'PID Faceplate Bar Meter' / 'PID Faceplate Trend Graph'.")
    pv_tag: str | None = Field(default=None, description="Process Variable (PV) tag for PID Faceplate widgets.")
    output_tag: str | None = Field(default=None, description="Output (CV) tag for PID Faceplate widgets.")
    mode_tag: str | None = Field(default=None, description="Auto/Manual Mode tag for PID Faceplate widgets.")
    alarm_tag: str | None = Field(default=None, description="Alarm tag for PID Faceplate widgets.")
    label: str | None = Field(default=None, description="Text / caption (supports '\\n' multiline). Alias: 'text'.")
    off_text: str | None = Field(default=None, description="OFF state text (supports '\\n' multiline).")
    on_text: str | None = Field(default=None, description="ON state text (supports '\\n' multiline).")
    total_digits: int | None = Field(default=None, description="Total display digits for Numeric Display / Numeric Entry. Alias: 'digits'.")
    fractional_digits: int | None = Field(default=None, description="Fractional decimal places for Numeric Display / Numeric Entry. Alias: 'decimals'.")
    leading_zeros: bool | None = Field(default=None, description="Pad numeric display with leading zeros. Alias: 'zero_fill'.")
    alignment: str | None = Field(default=None, description="Text alignment ('left', 'center', 'right', 'top_left', 'bottom_right', etc.).")
    display_frame: bool | None = Field(default=None, description="Show or hide object border frame.")
    transparent: bool | None = Field(default=None, description="Enable transparent text/object background.")
    line_width: int | None = Field(default=None, description="Shape border / line thickness in pixels. Alias: 'border_width'.")
    fill_color: int | str | None = Field(default=None, description="Fill color swatch (0..127), '#RRGGBB', or name ('dos_blue', 'green', 'red', 'gray', etc.).")
    back_color: int | str | None = Field(default=None, description="Background color swatch (0..127), '#RRGGBB', or name. Alias: 'bg_color'.")
    text_color: int | str | None = Field(default=None, description="Foreground/text color swatch (0..127), '#RRGGBB', or name. Alias: 'fg_color'.")
    line_color: int | str | None = Field(default=None, description="Border/line color swatch (0..127), '#RRGGBB', or name.")
    border_color: int | str | None = Field(default=None, description="Frame/bezel border color swatch (0..127), '#RRGGBB', or name.")
    off_back_color: int | str | None = Field(default=None, description="OFF state background color swatch, '#RRGGBB', or name.")
    on_back_color: int | str | None = Field(default=None, description="ON state background color swatch, '#RRGGBB', or name.")
    off_text_color: int | str | None = Field(default=None, description="OFF state text color swatch, '#RRGGBB', or name.")
    on_text_color: int | str | None = Field(default=None, description="ON state text color swatch, '#RRGGBB', or name.")
    font_size: int | None = Field(default=None, description="Font size in points (e.g. 9, 10, 12, 14, 18, 24).")
    bold: bool | None = Field(default=None, description="Enable bold font via Font Format Setting.")
    image_path: str | None = Field(default=None, description="Disk image file path (.png/.bmp/.jpg) for Static Bitmap, Bitmap Button, or Dynamic Bitmap.")
    off_image_path: str | None = Field(default=None, description="OFF state image file path for Bitmap Button / Dynamic Bitmap.")
    on_image_path: str | None = Field(default=None, description="ON state image file path for Bitmap Button / Dynamic Bitmap.")
    clock_mode: str | None = Field(default=None, description="Digital Clock mode ('time', 'date', or 'time_and_date').")
    states: list[dict[str, Any]] | None = Field(
        default=None,
        description="Multi-State Text Indicator states (e.g. [{'state': 0, 'text': 'IDLE'}, {'state': 1, 'text': 'RUNNING'}]).",
    )
    message_mode: str | None = Field(default=None, description="Multi-State Text Indicator trigger mode ('number' or 'bit').")
    pens: list[dict[str, Any]] | None = Field(
        default=None,
        description="Line Trend Graph pens 1..16 (e.g. [{'tag_name': 'OVEN_TEMP', 'legend': 'Oven Temp', 'log_data': True}]).",
    )
    scale_min: int | float | None = Field(default=None, description="Minimum Y-axis scale value for 'Line Trend Graph' or Meters.")
    scale_max: int | float | None = Field(default=None, description="Maximum Y-axis scale value for 'Line Trend Graph' or Meters.")
    log_data: bool | None = Field(default=None, description="Enable CF1/CF2/USB data logging on 'Line Trend Graph'.")
    recipe_sheet: str | None = Field(default=None, description="Target Recipe Sheet name for 'Call Recipe' / 'Recipe' button. Alias: 'sheet_name'.")
    recipe_mode: str | None = Field(default=None, description="Recipe button mode for 'Call Recipe' object.")
    write_event_tag: str | None = Field(default=None, description="Optional write completion event tag for Recipe objects.")
    visibility_tag: str | None = Field(default=None, description="Option-tab Object Visibility discrete/numeric tag.")
    visibility_value: int | str | None = Field(default=None, description="Comparison value when visibility_tag uses numeric comparison.")
    password_groups: list[int] | None = Field(default=None, description="Password-tab allowed group numbers (1..8).")
    language_slot: int | None = Field(default=None, description="Alias for 'language_number' (1..9) on 'Set Language' button.")
    header_label: str | None = Field(default=None, description="Optional Label groupbox caption for Meters, Sliders, Numeric Entry, Switches, and Thumbwheel.")
    entry_min: int | float | None = Field(default=None, description="Minimum range value for 'Slider', 'Analog Meter', 'Bar Meter', or 'Thumbwheel'.")
    entry_max: int | float | None = Field(default=None, description="Maximum range value for 'Slider', 'Analog Meter', 'Bar Meter', or 'Thumbwheel'.")
    prefix: str | None = Field(default=None, description="Display prefix string on 'Numeric Entry' / 'Numeric Display'.")
    suffix: str | None = Field(default=None, description="Engineering units / display suffix string on 'Numeric Entry' / 'Numeric Display'.")
    units: str | None = Field(default=None, description="Alias for 'suffix' engineering units on Numeric widgets.")
    show_digital_display: bool | None = Field(default=None, description="Enable digital numeric readout on 'Analog Meter' or 'Slider'.")
    digits: int | None = Field(default=None, description="Wheel count / total digits for 'Thumbwheel' or Numeric widgets.")
    rollover: bool | None = Field(default=None, description="Enable digit rollover on 'Thumbwheel' or 'Increment/Decrement Value'.")
    button_count: int | None = Field(default=None, description="Number of buttons (2..16) on 'Radio Button'.")
    step_count: int | None = Field(default=None, description="Number of steps (2..4) on 'Step Switch'.")
    step_tags: list[str] | None = Field(default=None, description="Per-step PLC tag names for 'Step Switch' or 'Tri-State Switch'.")
    key_text: str | None = Field(default=None, description="Literal character/number string sent by 'Key Button'.")
    control_key: str | None = Field(default=None, description="Control/System key sent by 'Key Button' (e.g. 'Enter', 'BS', 'CLR', 'ESC').")
    system_key: str | None = Field(default=None, description="System key sent by 'Key Button'.")
    selector_type: str | None = Field(default=None, description="'Screen Selector' display style ('popup' or 'static').")
    screens: list[int] | None = Field(default=None, description="Selectable destination screen numbers (e.g. [1, 2, 3]) for 'Screen Selector'.")
    select_all_screens: bool | None = Field(default=None, description="Include all project screens in 'Screen Selector'.")
    x_tag: str | None = Field(default=None, description="Horizontal X-axis movement tag for 'Animation Bitmap'.")
    y_tag: str | None = Field(default=None, description="Vertical Y-axis movement tag for 'Animation Bitmap'.")
    rotation_tag: str | None = Field(default=None, description="Rotation angle tag for 'Animation Bitmap'.")


class PasswordGroupInput(_FlexItemModel):
    group: int | None = Field(default=None, description="Password group slot number (1..8). Aliases: 'group_number', 'slot'.")
    name: str | None = Field(default=None, description="Group display name (<= 20 chars, e.g. 'Supervisor'; empty string clears slot).")
    password: str | int | None = Field(default=None, description="Static numeric PIN digits (e.g. '1234' or 1234). Alias: 'pin'.")
    password_tag: str | None = Field(default=None, description="Optional PLC tag providing dynamic numeric password instead of static PIN. Alias: 'tag_name'.")
    enabled: bool | None = Field(default=None, description="Set False to clear/disable this password group slot.")


class LanguageSlotInput(_FlexItemModel):
    slot: int | None = Field(default=None, description="Language slot number (1..9). Alias: 'language_number'.")
    name: str | None = Field(default=None, description="Language display name (e.g. 'English', 'Spanish').")
    system_language: str | None = Field(
        default=None,
        description="C-more 2.78 System Language combo name (e.g. 'English', 'Spanish', 'French', 'German', 'Italian'; regional locales normalize automatically).",
    )
    font: str | None = Field(default=None, description="Default font family for this language (e.g. 'Arial', 'Tahoma').")


def _dump_item(item: Any) -> Any:
    if isinstance(item, BaseModel):
        dumped = item.model_dump(exclude_unset=True)
        if "actions" in dumped and isinstance(dumped["actions"], list):
            dumped["actions"] = [_dump_item(a) for a in dumped["actions"]]
        return dumped
    return item


def _dump_list(items: list[Any] | None) -> list[Any]:
    if not items:
        return []
    return [_dump_item(x) for x in items]


def create_server(
    config: ServerConfig | None = None,
    *,
    uia_backend: UIABackend | None = None,
    host: str = "127.0.0.1",
    port: int = 8766,
) -> FastMCP:
    """Create and wire the C-more Programming Software Ver 2.78 SP2 (EA7 Series) FastMCP server."""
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
        """Discover C-more Ver 2.78 SP2 (EA7) paths (EA-PGM.exe, EA-Run.exe, EA-Recovery.exe, HMIType.ini, EA_.ini, Driver\\DEVICE.INI, VirtualStore) and safety status."""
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
    def cmore_list_projects(
        extra_dirs: list[str] | None = None,
        include_ea9_projects: bool = False,
    ) -> dict[str, Any]:
        """List C-more EA7 (.eap) projects across Program Files, UAC VirtualStore, Public/User Documents, and optional extra_dirs."""
        projects = list_cmore_projects(cfg, extra_dirs=extra_dirs, include_ea9_projects=include_ea9_projects)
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
        """Update runtime safety guardrails for the C-more 2.78 SP2 MCP server."""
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
        """Look up all 12 C-more EA7 panel models (EA7-S6M .. EA7-T15C), pixel resolutions, color depth, CF/USB/Ethernet specs."""
        if model:
            key = model.strip().upper()
            if key in CMORE_PANEL_MODELS:
                return {"model": key, **CMORE_PANEL_MODELS[key]}
            matches = {k: v for k, v in CMORE_PANEL_MODELS.items() if key in k}
            return {"query": model, "matches": matches}
        return {"count": len(CMORE_PANEL_MODELS), "models": CMORE_PANEL_MODELS}

    @mcp.tool()
    def cmore_lookup_protocols(include_device_ini: bool = False) -> dict[str, Any]:
        """List C-more v2.78 SP2 PLC protocols (Do-more Ethernet 2510, Do-more Serial 2500, Productivity 212/201, CLICK Serial 107, Modbus TCP 211, Logix EtherNet/IP 409, etc.)."""
        out: dict[str, Any] = {"builtin_protocols": CMORE_PROTOCOLS}
        if include_device_ini:
            inst = discover_cmore_installation(cfg)
            if inst.device_ini:
                out["device_ini_path"] = inst.device_ini
                out["device_ini_protocols"] = parse_device_ini(inst.device_ini)
        return out

    @mcp.tool()
    def cmore_lookup_hmi_objects(query: str = "", category: str = "") -> dict[str, Any]:
        """Search the 51 placeable C-more v2.78 SP2 (EA7) HMI object types and their direct Win32 creation cmd_ids (50001..50255)."""
        matches = search_hmi_objects(query=query, category=category)
        return {"count": len(matches), "objects": matches}

    @mcp.tool()
    def cmore_parse_tag_csv(csv_text_or_path: str) -> dict[str, Any]:
        """Parse a C-more v2.78 SP2 Tag Name Database CSV (file path or raw CSV text) into structured records."""
        tags = parse_tag_csv(csv_text_or_path)
        return {"count": len(tags), "tags": [t.to_dict() for t in tags]}

    @mcp.tool()
    def cmore_generate_tag_csv(
        tags: list[TagItemInput],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate a validated C-more v2.78 SP2 Tag Name Database CSV (exact 9-column schema; normalizes DataType names case-insensitively)."""
        raw_tags = _dump_list(tags)
        val = validate_tags(raw_tags)
        if output_path:
            safety.check_write_allowed("cmore_generate_tag_csv", target=output_path, is_live_panel_action=False)
            safety.backup_file(output_path, reason="pre_tag_csv")
        csv_text = generate_tag_csv(raw_tags, output_path=output_path)
        return {
            "ok": val.valid,
            "output_path": output_path,
            "validation": val.to_dict(),
            "csv_text": csv_text if len(csv_text) <= 8000 else csv_text[:8000] + "\n...<truncated>",
        }

    @mcp.tool()
    def cmore_validate_tags(tags: list[TagItemInput]) -> dict[str, Any]:
        """Validate C-more v2.78 SP2 Tag Name Database records (case-insensitive types, duplicates, EA7 protocol IDs, addresses, string lengths)."""
        return validate_tags(_dump_list(tags)).to_dict()

    @mcp.tool()
    def cmore_convert_domore_tags(
        domore_csv_text_or_path: str,
        device_name: str = "DEV001",
        protocol_id: int = 2510,
        include_unnamed: bool = False,
        output_csv_path: str | None = None,
    ) -> dict[str, Any]:
        """PLC-to-HMI Bridge: Convert Do-more Designer Element Documentation CSV into a C-more v2.78 SP2 Tag CSV (Protocol 2510 Ethernet or 2500 Serial)."""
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
        messages: list[MessageItemInput],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate a C-more Message Database CSV. Note: For live C-more 2.78 import (40298), prefer `cmore_generate_message_xls` + `cmore_import_message_database`."""
        raw_msgs = _dump_list(messages)
        if output_path:
            safety.check_write_allowed("cmore_generate_message_csv", target=output_path, is_live_panel_action=False)
            safety.backup_file(output_path, reason="pre_message_csv")
        warnings: list[str] = []
        csv_text = generate_message_csv(raw_msgs, output_path=output_path, warnings_out=warnings)
        return {
            "ok": True,
            "count": len(raw_msgs),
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
        events: list[EventItemInput],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate a C-more Event Manager CSV. Note: For live C-more 2.78 import (40442), prefer `cmore_generate_event_xls` + `cmore_import_event_manager`."""
        raw_events = _dump_list(events)
        if output_path:
            safety.check_write_allowed("cmore_generate_event_csv", target=output_path, is_live_panel_action=False)
            safety.backup_file(output_path, reason="pre_event_csv")
        csv_text = generate_event_csv(raw_events, output_path=output_path)
        return {"ok": True, "count": len(raw_events), "output_path": output_path, "csv_text": csv_text}

    @mcp.tool()
    def cmore_plan_screen_layout(
        panel_model: str,
        screen_name: str,
        objects: list[HmiObjectPlacementInput],
        portrait: bool = False,
        header_height: int = 44,
        footer_height: int = 52,
        margin: int = 12,
        gap: int = 10,
        grid_snap: int = 4,
    ) -> dict[str, Any]:
        """Compute a clean, grid-aligned, non-overlapping HMI screen layout plan for any C-more EA7 panel (Landscape only; portrait=True raises a clear EA7 error)."""
        return generate_screen_layout_plan(
            panel_model=panel_model,
            screen_name=screen_name,
            objects=_dump_list(objects),
            portrait=portrait,
            header_height=header_height,
            footer_height=footer_height,
            margin=margin,
            gap=gap,
            grid_snap=grid_snap,
        )

    # =========================================================================
    # GROUP C: C-more 2.78 IDE Lifecycle, Project & Database Automation
    # =========================================================================

    @mcp.tool()
    def cmore_get_state() -> dict[str, Any]:
        """Get live state of EA-PGM.exe Ver 2.78 SP2 (running, .eap project name, active screen, active modal dialog, EA-Run.exe Simulator)."""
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
        """Open File -> Start a Project wizard in EA-PGM.exe Ver 2.78 SP2 (WM_COMMAND 40290)."""
        return controller.new_project()

    @mcp.tool()
    def cmore_open_project(project_path: str) -> dict[str, Any]:
        """Open an existing .eap project file in the running EA-PGM.exe Ver 2.78 SP2 instance."""
        return controller.open_project(project_path)

    @mcp.tool()
    def cmore_save_project(target_path: str | None = None) -> dict[str, Any]:
        """Save the active C-more EA7 project (.eap), or Save Project As when target_path is provided."""
        return controller.save_project(target_path=target_path)

    @mcp.tool()
    def cmore_export_tag_database(
        output_csv_path: str,
        with_internal: bool = True,
        with_unused: bool = True,
    ) -> dict[str, Any]:
        """Export the active C-more EA7 project's Tag Name Database to CSV (`with_unused=True` by default so freshly imported tags are included)."""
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
        """Switch the active screen in EA-PGM.exe Ver 2.78 SP2 to screen_number (1..999)."""
        return controller.switch_screen(screen_number)

    @mcp.tool()
    def cmore_configure_screen(
        screen_number: int | None = None,
        name: str | None = None,
        background_screen: int | None = None,
        background_color: int | str | None = None,
        description: str | None = None,
        password_groups: list[int] | None = None,
    ) -> dict[str, Any]:
        """Configure EA7 screen name, description, background_color (TfrmColor swatch 0..127, hex, or 'dos_blue'/'black'), background_screen, and optional screen password_groups (1..8)."""
        return controller.configure_screen(
            screen_number=screen_number,
            name=name,
            background_screen=background_screen,
            background_color=background_color,
            description=description,
            password_groups=password_groups,
        )

    @mcp.tool()
    def cmore_clear_screen(screen_number: int | None = None) -> dict[str, Any]:
        """Delete all objects on an EA7 screen cleanly (Select All + Delete) so the screen can be rebuilt from scratch."""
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
        """Automate Setup -> PLC <-> Panel (WM_COMMAND 40320, VCL TfrmPLCPanel) across Panel-to-PLC and PLC-to-Panel tabs."""
        return controller.configure_plc_to_panel(
            current_screen_tag=current_screen_tag,
            switch_screen_tag=switch_screen_tag,
            backlight_tag=backlight_tag,
            buzzer_tag=buzzer_tag,
        )

    @mcp.tool()
    def cmore_place_objects_batch(
        objects: list[HmiObjectPlacementInput],
        screen_number: int | None = None,
        dry_run: bool = False,
        disable_snap_to_grid: bool = True,
        display_grid: bool | None = None,
    ) -> dict[str, Any]:
        """Place, style (TfrmColor 0..127 swatches, multiline '\\n', font_size, bold, zero_fill, image_path, multi-tag & multi-tab VCL states/pens/visibility_tag/password_groups, Simulate=OFF), and closed-loop 1px position/size all 51 EA7 HMI objects."""
        return controller.place_objects_batch(
            objects=_dump_list(objects),
            screen_number=screen_number,
            dry_run=dry_run,
            disable_snap_to_grid=disable_snap_to_grid,
            display_grid=display_grid,
        )

    @mcp.tool()
    def cmore_open_database(database: str = "tag_name") -> dict[str, Any]:
        """Open a C-more 2.78 Database dialog: tag_name, message, event_manager, address_book, recipe, define_keypad."""
        key = f"database.{database.strip().lower()}"
        return controller.run_menu_command(key)

    @mcp.tool()
    def cmore_open_setup(dialog: str = "panel_manager") -> dict[str, Any]:
        """Open a C-more 2.78 Setup dialog: panel_manager, plc_to_panel, touch_panel_network, configure_password, language, clock_source, alarm_log_protection."""
        key = f"setup.{dialog.strip().lower()}"
        return controller.run_menu_command(key)

    @mcp.tool()
    def cmore_open_tool(tool: str = "tag_cross_reference") -> dict[str, Any]:
        """Open a C-more 2.78 Tool dialog: tag_cross_reference, project_memory, screen_library, object_library, graphic_library, sound_library."""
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
        """List all verified EA-PGM.exe Ver 2.78 SP2 (EA7) Win32 WM_COMMAND names and IDs."""
        p = prefix.strip().lower()
        cmds = {k: v for k, v in CMORE_MENU_COMMANDS.items() if not p or k.startswith(p)}
        return {"count": len(cmds), "commands": cmds}

    # =========================================================================
    # GROUP D: Simulator, Live Panel (Safety-Gated) & Generic UIA/Screenshots
    # =========================================================================

    @mcp.tool()
    def cmore_launch_simulator(project_path: str | None = None) -> dict[str, Any]:
        """Launch C-more 2.78 Project Simulator (EA-Run.exe, WM_COMMAND 40324) and auto-tile Display + Tag List windows."""
        return controller.launch_simulator(project_path=project_path)

    @mcp.tool()
    def cmore_transfer_to_panel(
        panel_ip: str | None = None,
        confirm_live_panel: bool = False,
    ) -> dict[str, Any]:
        """Open File -> Project Transfer (Send Project to EA7 Panel). Requires confirm_live_panel=True."""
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
        """Open File -> Read From EA7 Panel. Requires confirm_live_panel=True."""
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
        """Execute a live EA7 Panel menu command. `information` is read-only; state-changing actions (`display_screen`, `reboot`, `adjust_clock`, `memory_clear`, `data_maintenance`, `update_firmware`, `change_ip_name`, `factory_reset`, `web_server`, `ftp_server`) require `confirm_live_panel=True`."""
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
        """Inspect UIA controls of EA-PGM.exe ('auto', 'main', 'dialog') or live EA-Run.exe Simulator ('simulator' / 'simulator_display', 'simulator_tags' / 'simulator_control', 'simulator_dialog')."""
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
        """Perform a UI action on EA-PGM.exe ('auto', 'main', 'dialog') or EA-Run.exe ('simulator', 'simulator_tags', 'simulator_dialog'): click, set_text, select_combo, set_tag_combo, send_keys, click_xy, double_click_xy, right_click_xy, drag_drop."""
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
        """Capture an unoccluded PNG screenshot of EA-PGM.exe ('main'), active modal ('dialog'), live EA-Run HMI display ('simulator' / 'simulator_display'), Simulation Tag List window ('simulator_control' / 'simulator_tags'), or full desktop ('screen')."""
        png = controller.screenshot(target=target, output_path=output_path)
        return Image(data=png, format="png")

    # =========================================================================
    # GROUP E (V6.0): Offline BIFF8 .XLS, UTF-16 Recipe & PLC Tag Bridge Tools
    # =========================================================================

    @mcp.tool()
    def cmore_convert_plc_tags(
        plc_csv_text_or_path: str,
        plc_family: str = "auto",
        device_name: str = "DEV001",
        protocol_id: int | None = None,
        include_unnamed: bool = False,
        output_csv_path: str | None = None,
    ) -> dict[str, Any]:
        """PLC-to-HMI Bridge: Convert CLICK (107 Serial or 211 1-origin Modbus TCP), Productivity Series (212/201), or Modbus (211/200) Tag CSV exports into a C-more v2.78 SP2 Tag CSV."""
        if output_csv_path:
            safety.check_write_allowed("cmore_convert_plc_tags", target=output_csv_path, is_live_panel_action=False)
            safety.backup_file(output_csv_path, reason="pre_plc_tag_bridge")
        return convert_plc_tags_to_cmore(
            plc_csv_text_or_path,
            plc_family=plc_family,
            device_name=device_name,
            protocol_id=protocol_id,
            include_unnamed=include_unnamed,
            output_csv_path=output_csv_path,
        )

    @mcp.tool()
    def cmore_generate_event_xls(
        events: list[EventItemInput],
        output_path: str,
        mode: str = "simple",
    ) -> dict[str, Any]:
        """Generate a native C-more v2.78 SP2 BIFF8 `.XLS` Event Manager Database (`mode='simple'` alarm rows or `mode='all'` 10-action multi-action events)."""
        safety.check_write_allowed("cmore_generate_event_xls", target=output_path, is_live_panel_action=False)
        safety.backup_file(output_path, reason="pre_event_xls")
        return generate_event_xls(_dump_list(events), output_path=output_path, mode=mode)

    @mcp.tool()
    def cmore_parse_event_xls(xls_path: str) -> dict[str, Any]:
        """Parse a C-more v2.78 SP2 Event Manager `.XLS` file (auto-detecting `Simple(Alarm)` vs `All` multi-action format)."""
        return parse_event_xls(xls_path)

    @mcp.tool()
    def cmore_generate_message_xls(
        messages: list[MessageItemInput],
        output_path: str,
    ) -> dict[str, Any]:
        """Generate a native C-more v2.78 SP2 BIFF8 `.XLS` Message Database (`sheet='Message'`, 19 columns, Languages 1..9)."""
        safety.check_write_allowed("cmore_generate_message_xls", target=output_path, is_live_panel_action=False)
        safety.backup_file(output_path, reason="pre_message_xls")
        return generate_message_xls(_dump_list(messages), output_path=output_path)

    @mcp.tool()
    def cmore_parse_message_xls(xls_path: str) -> dict[str, Any]:
        """Parse a C-more v2.78 SP2 Message Database `.XLS` file (`sheet='Message'`)."""
        return parse_message_xls(xls_path)

    @mcp.tool()
    def cmore_generate_address_book_xls(
        entries: list[AddressBookEntryInput],
        output_path: str,
        book_type: str = "mail",
    ) -> dict[str, Any]:
        """Generate a C-more v2.78 SP2 Address Book `.XLS` (`book_type='mail'` -> `MailAddrBook` or `'ftp'` -> `FTPAddrBook`)."""
        safety.check_write_allowed("cmore_generate_address_book_xls", target=output_path, is_live_panel_action=False)
        safety.backup_file(output_path, reason="pre_addr_xls")
        return generate_address_book_xls(_dump_list(entries), output_path=output_path, book_type=book_type)

    @mcp.tool()
    def cmore_parse_address_book_xls(xls_path: str) -> dict[str, Any]:
        """Parse a C-more v2.78 SP2 MailAddrBook or FTPAddrBook `.XLS` file."""
        return parse_address_book_xls(xls_path)

    @mcp.tool()
    def cmore_parse_language_xls(xls_path: str) -> dict[str, Any]:
        """Parse an exported C-more v2.78 SP2 `Language Edit` `.XLS` file (`sheet='Lang'`, 12-column `Key1..Key3, Language1..Language9`)."""
        return parse_language_xls(xls_path)

    @mcp.tool()
    def cmore_update_language_xls(
        source_xls_path: str,
        translations: list[LanguageTranslationInput],
        output_xls_path: str | None = None,
    ) -> dict[str, Any]:
        """Update `Language1..Language9` translations in an exported EA7 `Language Edit` `.XLS` while preserving `Key1..Key3`."""
        target = output_xls_path or source_xls_path
        safety.check_write_allowed("cmore_update_language_xls", target=target, is_live_panel_action=False)
        safety.backup_file(target, reason="pre_lang_xls")
        return update_language_xls(source_xls_path, translations=_dump_list(translations), output_xls_path=output_xls_path)

    @mcp.tool()
    def cmore_generate_recipe_csv(
        columns: list[RecipeColumnInput | str],
        rows: list[RecipeRowInput | list[Any]],
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Generate a native C-more v2.78 SP2 UTF-16LE tab-delimited Recipe Sheet `.csv` (`!Tag:Type` headers)."""
        if output_path:
            safety.check_write_allowed("cmore_generate_recipe_csv", target=output_path, is_live_panel_action=False)
            safety.backup_file(output_path, reason="pre_recipe_csv")
        return generate_recipe_csv(columns=_dump_list(columns), rows=_dump_list(rows), output_path=output_path)

    @mcp.tool()
    def cmore_parse_recipe_csv(csv_path_or_text: str) -> dict[str, Any]:
        """Parse a C-more v2.78 SP2 UTF-16 tab-delimited Recipe Sheet `.csv` into structured columns and rows."""
        return parse_recipe_csv(csv_path_or_text)

    # =========================================================================
    # GROUP F (V6.0): Live Project/Panel Setup, DB XLS/Recipe Sync, Screen/Object CRUD & Simulator Control
    # =========================================================================

    @mcp.tool()
    def cmore_create_project(
        project_name: str,
        save_dir: str,
        panel_model: str = "EA7-T8C",
        orientation: str = "Landscape (Default)",
        plc_protocol: str = "Do-more Ethernet",
        plc_ip: str | None = None,
        plc_port: int | None = None,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Atomically create and save a brand-new `.eap` project via Start a Project (40290) + optional Panel Manager PLC IP/port setup."""
        return controller.create_project(
            project_name=project_name,
            save_dir=save_dir,
            panel_model=panel_model,
            orientation=orientation,
            plc_protocol=plc_protocol,
            plc_ip=plc_ip,
            plc_port=plc_port,
            overwrite=overwrite,
        )

    @mcp.tool()
    def cmore_configure_panel_manager(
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
        """Automate Setup -> Panel Manager (40404) for EA7 panel model/startup/screensaver/language and DEV001 PLC protocol/IP/port."""
        return controller.configure_panel_manager(
            panel_model=panel_model,
            start_screen=start_screen,
            screen_saver_minutes=screen_saver_minutes,
            default_language=default_language,
            device_name=device_name,
            plc_protocol=plc_protocol,
            plc_ip=plc_ip,
            plc_port=plc_port,
            poll_time_ms=poll_time_ms,
        )

    @mcp.tool()
    def cmore_configure_panel_network(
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
        """Automate Setup -> Panel Network (40409, VCL TfrmNetwork) across Panel Name, Port 1 & CF1 SLOT Port 2 (EA-ECOM), DNS, Web Server, FTP, Email SMTP, and Remote Access."""
        return controller.configure_panel_network(
            panel_name=panel_name,
            ethernet_port=ethernet_port,
            use_dhcp=use_dhcp,
            ip_address=ip_address,
            subnet_mask=subnet_mask,
            gateway=gateway,
            dns_preferred=dns_preferred,
            port2_use_dhcp=port2_use_dhcp,
            port2_ip_address=port2_ip_address,
            port2_subnet_mask=port2_subnet_mask,
            web_server_enabled=web_server_enabled,
            web_port=web_port,
            web_https=web_https,
            ftp_enabled=ftp_enabled,
            ftp_port=ftp_port,
            smtp_server=smtp_server,
            smtp_port=smtp_port,
            email_from=email_from,
            remote_access_enabled=remote_access_enabled,
        )

    @mcp.tool()
    def cmore_export_event_manager(output_xls_path: str, mode: str = "simple") -> dict[str, Any]:
        """Export Event Manager Database from live EA-PGM.exe to `.XLS` (`mode='simple'` or `mode='all'`) and parse events."""
        return controller.export_event_manager(output_xls_path=output_xls_path, mode=mode)

    @mcp.tool()
    def cmore_import_event_manager(
        xls_path: str,
        mode: str = "simple",
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Import a binary `.XLS` Event Manager Database (`mode='simple'` or `mode='all'`) into the active EA7 project (40442)."""
        return controller.import_event_manager(xls_path=xls_path, mode=mode, overwrite=overwrite)

    @mcp.tool()
    def cmore_export_message_database(output_xls_path: str) -> dict[str, Any]:
        """Export Message Database from live EA-PGM.exe to `.XLS` (`sheet='Message'`) and return parsed messages."""
        return controller.export_message_database(output_xls_path=output_xls_path)

    @mcp.tool()
    def cmore_import_message_database(
        xls_path: str,
        contain_header_row: bool = True,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Import a binary `.XLS` Message Database into the active EA7 project (40298)."""
        return controller.import_message_database(
            xls_path=xls_path,
            contain_header_row=contain_header_row,
            overwrite=overwrite,
        )

    @mcp.tool()
    def cmore_export_recipe_sheet(
        output_csv_path: str,
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        """Export a Recipe Sheet from C-more 2.78 via File -> Export -> Recipe Sheet (40441) to a UTF-16 `.csv` file."""
        return controller.export_recipe_sheet(output_csv_path=output_csv_path, sheet_name=sheet_name)

    @mcp.tool()
    def cmore_import_recipe_sheet(csv_path: str, sheet_name: str | None = None) -> dict[str, Any]:
        """Import a UTF-16 Recipe Sheet `.csv` into C-more 2.78 Recipe Database (40440 / 40401)."""
        return controller.import_recipe_sheet(csv_path=csv_path, sheet_name=sheet_name)

    @mcp.tool()
    def cmore_export_address_book(output_xls_path: str) -> dict[str, Any]:
        """Export E-mail (`(Mail)<stem>.XLS`) and FTP (`(FTP)<stem>.XLS`) Address Books from live EA-PGM.exe (40374)."""
        return controller.export_address_book(output_xls_path=output_xls_path)

    @mcp.tool()
    def cmore_import_address_book(
        xls_path: str,
        book_type: str | None = None,
        contain_header_row: bool = True,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Import a MailAddrBook or FTPAddrBook `.XLS` into the active EA7 project (40367)."""
        return controller.import_address_book(
            xls_path=xls_path,
            book_type=book_type,
            contain_header_row=contain_header_row,
            overwrite=overwrite,
        )

    @mcp.tool()
    def cmore_export_language_edit(output_xls_path: str) -> dict[str, Any]:
        """Export Multi-Language `Language Edit` `.XLS` (`sheet='Lang'`, 12 columns `Key1..Key3, Language1..Language9`) from live EA-PGM.exe (40376)."""
        return controller.export_language_edit(output_xls_path=output_xls_path)

    @mcp.tool()
    def cmore_import_language_edit(xls_path: str, contain_header_row: bool = True) -> dict[str, Any]:
        """Import an updated `Language Edit` `.XLS` (`sheet='Lang'`) into the active EA7 project (40369)."""
        return controller.import_language_edit(xls_path=xls_path, contain_header_row=contain_header_row)

    @mcp.tool()
    def cmore_list_screens() -> dict[str, Any]:
        """List all HMI screens in the active EA7 project (`screen_number`, `name`, `is_startup`, `background_screen`, `has_password`, `memory_kb`, `description`)."""
        return controller.list_screens()

    @mcp.tool()
    def cmore_manage_screen(
        action: str,
        screen_number: int | None = None,
        name: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Atomically create (`new`, honoring explicit `screen_number` and `description`), `duplicate` (copy+paste), `delete`, `copy`, or `paste` an HMI screen."""
        return controller.manage_screen(
            action=action,
            screen_number=screen_number,
            name=name,
            description=description,
        )

    @mcp.tool()
    def cmore_list_screen_objects(screen_number: int | None = None) -> dict[str, Any]:
        """List all existing HMI objects (`name`, `object_type`, `selected`) on a screen via C-more 2.78 `Property List`."""
        return controller.list_screen_objects(screen_number=screen_number)

    @mcp.tool()
    def cmore_modify_screen_object(
        object_name: str,
        screen_number: int | None = None,
        action: str = "select",
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Select an existing object by name (`PushButton1`, etc.) and `resize`/`move` (1px), `edit` VCL properties, `delete`, `duplicate` (copy+paste), or reorder (`bring_to_front`/`send_to_back`). Note: design-time `lock`/`hide` are EA9-only."""
        return controller.modify_screen_object(
            object_name=object_name,
            screen_number=screen_number,
            action=action,
            x=x,
            y=y,
            width=width,
            height=height,
            properties=properties,
        )

    @mcp.tool()
    def cmore_export_screen_images(
        output_dir: str,
        folder_name: str = "ScreenImages",
        image_format: str = "BMP",
        all_screens: bool = True,
        with_object_names: bool = False,
    ) -> dict[str, Any]:
        """Batch export screen PNG/BMP/JPG images for documentation or visual verification (File -> Export -> Screen Image 40296)."""
        return controller.export_screen_images(
            output_dir=output_dir,
            folder_name=folder_name,
            image_format=image_format,
            all_screens=all_screens,
            with_object_names=with_object_names,
        )

    @mcp.tool()
    def cmore_get_project_diagnostics(
        project_info: bool = True,
        tag_counts: bool = True,
        runtime_memory: bool = True,
        update_project_info: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Read (and optionally update) Project Information (40419), Tag Cross Reference counts (40396), and Project Memory usage (40443)."""
        return controller.get_project_diagnostics(
            project_info=project_info,
            tag_counts=tag_counts,
            runtime_memory=runtime_memory,
            update_project_info=update_project_info,
        )

    @mcp.tool()
    def cmore_inspect_data_logging(close_after: bool = True) -> dict[str, Any]:
        """Inspect EA7 Data Logging storage targets (`CF1`, `CF2`, `USB`, Header Row) in Setup -> Panel Manager (40404)."""
        return controller.inspect_data_logging(close_after=close_after)

    @mcp.tool()
    def cmore_import_project_data(
        source_project_path: str,
        auto_complete: bool = True,
        select_all: bool = True,
        screen_numbers: list[int] | None = None,
        databases: list[str] | None = None,
    ) -> dict[str, Any]:
        """Import reusable screens and databases from another `.eap` project via File -> Import -> Project Data (40297)."""
        return controller.import_project_data(
            source_project_path=source_project_path,
            auto_complete=auto_complete,
            select_all=select_all,
            screen_numbers=screen_numbers,
            databases=databases,
        )

    @mcp.tool()
    def cmore_simulator_control(
        action: str = "status",
        tag_name: str | None = None,
        value: str | int | float | None = None,
        screen_number: int | None = None,
        x: int | None = None,
        y: int | None = None,
        pin: str | None = None,
    ) -> dict[str, Any]:
        """Interactively control live `EA-Run.exe` C-more 2.78 Simulator (`status`, `get_tags`, `set_tag`, `switch_screen`, `enter_password`, `ack_alarm`, `tap`, `stop`)."""
        return controller.simulator_control(
            action=action,
            tag_name=tag_name,
            value=value,
            screen_number=screen_number,
            x=x,
            y=y,
            pin=pin,
        )

    # =========================================================================
    # GROUP G (V6.0): Passwords, Multi-PLC, Languages, Clock/Protection, Logging,
    #                 Recipe Sheet CRUD, Geometry/Overlap Inspection, Alignment,
    #                 Libraries, Project Audit & Clean Close/Exit
    # =========================================================================

    @mcp.tool()
    def cmore_configure_passwords(
        groups: list[PasswordGroupInput] | None = None,
        keypad_type: str | None = None,
        clear_unspecified: bool = False,
    ) -> dict[str, Any]:
        """Automate Setup -> Configure Password (40406, VCL TfrmPrjAt_Password) for Password Groups 1..8 (static PIN or PLC Tag)."""
        return controller.configure_passwords(
            groups=_dump_list(groups) if groups is not None else None,
            keypad_type=keypad_type,
            clear_unspecified=clear_unspecified,
        )

    @mcp.tool()
    def cmore_manage_plc_devices(
        action: str = "list",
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
        """List, add (`DEV002+` on Ethernet or Serial), configure, rename, or delete PLC devices in Setup -> Panel Manager (40404)."""
        return controller.manage_plc_devices(
            action=action,
            device_name=device_name,
            port=port,
            plc_protocol=plc_protocol,
            plc_ip=plc_ip,
            plc_port=plc_port,
            poll_time_ms=poll_time_ms,
            baud_rate=baud_rate,
            parity=parity,
            stop_bits=stop_bits,
            station_number=station_number,
            new_name=new_name,
        )

    @mcp.tool()
    def cmore_configure_languages(
        languages: list[LanguageSlotInput] | None = None,
        default_language: int | None = None,
    ) -> dict[str, Any]:
        """Automate Setup -> Language (40407, VCL TfrmSetup2_Language) for Language Slots 1..9 (`name`, `system_language`, `font`) and optional startup `default_language`."""
        return controller.configure_languages(
            languages=_dump_list(languages) if languages is not None else None,
            default_language=default_language,
        )

    @mcp.tool()
    def cmore_configure_clock_and_protection(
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
        """Automate Setup -> Clock Source (40248: Internal/External PLC tags), Alarm Log Protection (40408), and File -> Project Property / Auto Save (40438)."""
        return controller.configure_clock_and_protection(
            clock_source=clock_source,
            synchronize_schedule=synchronize_schedule,
            year_tag=year_tag,
            month_tag=month_tag,
            day_tag=day_tag,
            week_tag=week_tag,
            hour_tag=hour_tag,
            minute_tag=minute_tag,
            second_tag=second_tag,
            alarm_protection_enabled=alarm_protection_enabled,
            alarm_protection_groups=alarm_protection_groups,
            auto_save_enabled=auto_save_enabled,
            auto_save_minutes=auto_save_minutes,
            backup_save_enabled=backup_save_enabled,
            backup_path=backup_path,
        )

    @mcp.tool()
    def cmore_configure_data_logging(
        alarm_save_to: str | None = None,
        message_save_to: str | None = None,
        capture_save_to: str | None = None,
        add_header_row: bool | None = None,
        save_sd1: bool | None = None,
        save_sd2: bool | None = None,
        save_usb: bool | None = None,
        enable_all: bool | None = None,
    ) -> dict[str, Any]:
        """Configure EA7 Data Logging storage targets (`CF1`, `CF2`, `USB` + Header Row; `SD1`/`SD2` aliases map automatically to `CF1`/`CF2`) in Setup -> Panel Manager (40404)."""
        return controller.configure_data_logging(
            alarm_save_to=alarm_save_to,
            message_save_to=message_save_to,
            capture_save_to=capture_save_to,
            add_header_row=add_header_row,
            save_sd1=save_sd1,
            save_sd2=save_sd2,
            save_usb=save_usb,
            enable_all=enable_all,
        )

    @mcp.tool()
    def cmore_manage_recipe_sheets(
        action: str = "list",
        sheet_name: str | None = None,
        new_name: str | None = None,
    ) -> dict[str, Any]:
        """List, delete, or rename Recipe Sheets inside Database -> Recipe (40401, VCL TfrmRecipeView)."""
        return controller.manage_recipe_sheets(
            action=action,
            sheet_name=sheet_name,
            new_name=new_name,
        )

    @mcp.tool()
    def cmore_inspect_screen_objects(
        screen_number: int | None = None,
        include_geometry: bool = True,
        panel_width: int | None = None,
        panel_height: int | None = None,
    ) -> dict[str, Any]:
        """Inspect all objects on a screen with 1-pixel bounding-box geometry (`x`, `y`, `width`, `height`, `right`, `bottom`) and overlap/bounds analysis."""
        return controller.inspect_screen_objects(
            screen_number=screen_number,
            include_geometry=include_geometry,
            panel_width=panel_width,
            panel_height=panel_height,
        )

    @mcp.tool()
    def cmore_arrange_screen_objects(
        action: str,
        object_names: list[str] | None = None,
        screen_number: int | None = None,
        target_screen: int | None = None,
    ) -> dict[str, Any]:
        """Multi-select objects and align (`align_left`/`align_right`/`align_top`/`align_bottom`/`align_center`/`align_middle`), 1px distribute (`distribute_horizontally`/`distribute_vertically`), match size (`same_size`/`same_width`/`same_height`), `group`/`ungroup`, z-order, or `copy_to_screen`."""
        return controller.arrange_screen_objects(
            action=action,
            object_names=object_names,
            screen_number=screen_number,
            target_screen=target_screen,
        )

    @mcp.tool()
    def cmore_manage_libraries(
        library_type: str = "sound",
        action: str = "list",
        file_path: str | None = None,
        part_name: str | None = None,
        x: int = 80,
        y: int = 80,
    ) -> dict[str, Any]:
        """List, import, export, or place items from C-more 2.78 `sound` (40254), `graphic` (40253), `object` (40252), or `screen` (40251) libraries."""
        return controller.manage_libraries(
            library_type=library_type,
            action=action,
            file_path=file_path,
            part_name=part_name,
            x=x,
            y=y,
        )

    @mcp.tool()
    def cmore_audit_project(check_geometry: bool = False) -> dict[str, Any]:
        """Run a comprehensive EA7 project audit: screen inventory & startup/background links, broken references, unused user tags, project memory, and optional screen overlap scan."""
        return controller.audit_project(check_geometry=check_geometry)

    @mcp.tool()
    def cmore_close_project(
        save_changes: bool = False,
        exit_app: bool = False,
        stop_simulator: bool = False,
    ) -> dict[str, Any]:
        """Cleanly close the active `.eap` project (40363) or exit `EA-PGM.exe` (57665), optionally stopping `EA-Run.exe` and handling 'Save changes?' prompts zero-touch."""
        return controller.close_project(
            save_changes=save_changes,
            exit_app=exit_app,
            stop_simulator=stop_simulator,
        )

    # =========================================================================
    # GROUP H (V6.0): Deep VCL Object Property Inspection, Live Tag CRUD & Rename,
    #                 Per-Tag Cross-Reference & Navigation Flow Graph,
    #                 Protected OEM Project Save, Custom Keypads & Rockwell L5K/L5X Bridge
    # =========================================================================

    @mcp.tool()
    def cmore_inspect_object_properties(
        object_name: str,
        screen_number: int | None = None,
        include_tabs: bool = True,
        include_geometry: bool = True,
    ) -> dict[str, Any]:
        """Read back bound PLC/Internal tags, button action mode, target/popup/selectable screens, captions, numeric values, trend pens, visibility, and password groups of an EA7 HMI object (read-only)."""
        return controller.inspect_object_properties(
            object_name=object_name,
            screen_number=screen_number,
            include_tabs=include_tabs,
            include_geometry=include_geometry,
        )

    @mcp.tool()
    def cmore_manage_tags(
        action: str = "list",
        tag_name: str | None = None,
        new_name: str | None = None,
        device_name: str = "<INTERNAL>",
        data_type: str = "Discrete",
        address: str | None = None,
        data_count: int = 1,
        retentive: bool = False,
        include_internal: bool = True,
        include_system_tags: bool = False,
        filter_device: str | None = None,
        used_only: bool | None = None,
        keep_tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Perform live Tag Name Database (40397, VCL TfrmTagDB) CRUD (`list`, `add`, `edit`, `rename` — auto-updating all bound HMI objects across screens — `delete`, `delete_unused`)."""
        return controller.manage_tags(
            action=action,
            tag_name=tag_name,
            new_name=new_name,
            device_name=device_name,
            data_type=data_type,
            address=address,
            data_count=data_count,
            retentive=retentive,
            include_internal=include_internal,
            include_system_tags=include_system_tags,
            filter_device=filter_device,
            used_only=used_only,
            keep_tags=keep_tags,
        )

    @mcp.tool()
    def cmore_inspect_cross_reference_and_flow(
        screen_number: int | None = None,
        tag_filter: str | None = None,
        include_events: bool = True,
    ) -> dict[str, Any]:
        """Build a per-tag cross-reference map (`TagName -> [{screen_number, object_name, object_type, property}]`) and directed screen navigation flow graph with orphan screen detection."""
        return controller.inspect_cross_reference_and_flow(
            screen_number=screen_number,
            tag_filter=tag_filter,
            include_events=include_events,
        )

    @mcp.tool()
    def cmore_save_protected_project(
        target_path: str,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Save a read-only OEM panel-deployment `.eap` copy via File -> Save Project As Protected Copy... (40292)."""
        return controller.save_protected_project(
            target_path=target_path,
            overwrite=overwrite,
        )

    @mcp.tool()
    def cmore_configure_custom_keypad(
        action: str = "list",
        keypad_number: int | None = None,
        keypad_name: str | None = None,
        background_color: int | str | None = None,
        exit_keypad_mode: bool | None = None,
        return_screen: int = 1,
    ) -> dict[str, Any]:
        """List, select, customize background color, or exit EA7's 6 built-in virtual keypads via Database -> Define Keypad (40403)."""
        return controller.configure_custom_keypad(
            action=action,
            keypad_number=keypad_number,
            keypad_name=keypad_name,
            background_color=background_color,
            exit_keypad_mode=exit_keypad_mode,
            return_screen=return_screen,
        )

    @mcp.tool()
    def cmore_convert_l5k_tags(
        l5k_text_or_path: str,
        device_name: str = "DEV001",
        protocol_id: int = 409,
        program_filter: str | None = None,
        include_program_tags: bool = True,
        expand_structures: bool = True,
        max_array_elements: int = 16,
        output_csv_path: str | None = None,
    ) -> dict[str, Any]:
        """Convert Allen-Bradley / Rockwell Studio 5000 / RSLogix 5000 (`.L5K`, `.L5X`, Tag CSV) exports into a validated C-more v2.78 SP2 Tag CSV (Protocols `409`, `405`, `406`)."""
        if output_csv_path:
            safety.check_write_allowed("cmore_convert_l5k_tags", target=output_csv_path, is_live_panel_action=False)
            safety.backup_file(output_csv_path, reason="pre_l5k_tag_bridge")
        return convert_l5k_tags_to_cmore(
            l5k_text_or_path=l5k_text_or_path,
            device_name=device_name,
            protocol_id=protocol_id,
            program_filter=program_filter,
            include_program_tags=include_program_tags,
            expand_structures=expand_structures,
            max_array_elements=max_array_elements,
            output_csv_path=output_csv_path,
        )

    # =========================================================================
    # MCP Resources
    # =========================================================================

    @mcp.resource("cmore://knowledge/panels")
    def resource_panels() -> str:
        """12 C-more EA7 panel models and resolutions."""
        return json.dumps(CMORE_PANEL_MODELS, indent=2)

    @mcp.resource("cmore://knowledge/protocols")
    def resource_protocols() -> str:
        """28 C-more v2.78 SP2 (EA7) PLC protocols and data types."""
        return json.dumps(
            {"protocols": CMORE_PROTOCOLS, "data_types": CMORE_DATA_TYPES},
            indent=2,
        )

    @mcp.resource("cmore://knowledge/objects")
    def resource_objects() -> str:
        """51 placeable C-more v2.78 SP2 (EA7) HMI object types with direct Win32 creation cmd_ids."""
        return json.dumps(CMORE_HMI_OBJECTS, indent=2)

    @mcp.resource("cmore://knowledge/menu-commands")
    def resource_menu_commands() -> str:
        """Verified Win32 WM_COMMAND IDs and keyboard shortcuts for EA-PGM.exe Ver 2.78 SP2 (EA7)."""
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
        """Guided workflow to bridge a Do-more BRX PLC project into a C-more Ver 2.78 SP2 (.eap) HMI project."""
        return (
            f"Build a C-more Ver 2.78 SP2 (EA7) HMI project for panel {panel_model} connected to a Do-more/BRX PLC at {plc_ip}:\n"
            "1. Call `cmore_discover_environment` and `cmore_get_state`.\n"
            f"2. Convert the Do-more Element Documentation CSV ({domore_doc_csv or '<provide path>'}) using "
            "`cmore_convert_domore_tags` with protocol_id=2510 (Do-more Ethernet) and device_name='DEV001'.\n"
            f"3. Launch EA-PGM.exe (`cmore_launch`), atomically create the project via `cmore_create_project` ({panel_model}, plc_ip='{plc_ip}'), "
            "and import the generated Tag CSV (`cmore_import_tag_database`).\n"
            f"4. Plan screens with `cmore_plan_screen_layout(panel_model='{panel_model}', ...)`, place objects via "
            "`cmore_place_objects_batch`, audit with `cmore_audit_project`, and test in `cmore_launch_simulator`."
        )

    @mcp.prompt()
    def setup_alarms_and_events(alarm_tags: str = "Alarm_EStop, Alarm_OverTemp") -> str:
        """Guided workflow to generate and import BIFF8 .XLS Message & Event Manager databases for C-more 2.78 alarms."""
        return (
            f"Configure C-more Ver 2.78 SP2 (EA7) alarms for tags: {alarm_tags}.\n"
            "1. Generate numbered BIFF8 `.XLS` alarm messages with `cmore_generate_message_xls` and import via `cmore_import_message_database`.\n"
            "2. Generate BIFF8 `.XLS` Event Manager alarm triggers with `cmore_generate_event_xls` and import via `cmore_import_event_manager`.\n"
            "3. Place a `Call Alarm Screen` object via `cmore_place_objects_batch` and verify in `cmore_launch_simulator`."
        )

    @mcp.prompt()
    def build_hmi_screen_layout(panel_model: str = "EA7-T8C", screen_name: str = "Main Overview") -> str:
        """Guided workflow to design a grid-aligned C-more EA7 HMI screen."""
        return (
            f"Design C-more Ver 2.78 SP2 (EA7) HMI screen '{screen_name}' for {panel_model}:\n"
            f"1. Call `cmore_lookup_panel_models('{panel_model}')` and `cmore_lookup_hmi_objects()`.\n"
            "2. Call `cmore_plan_screen_layout` to calculate clean, non-overlapping object placements.\n"
            "3. Create/configure the screen (`cmore_manage_screen(action='new', ...)`, `cmore_configure_screen`), "
            "place objects (`cmore_place_objects_batch`), verify geometry (`cmore_inspect_screen_objects`), and capture `cmore_screenshot`."
        )

    return mcp


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for cmore-programmer-mcp."""
    parser = argparse.ArgumentParser(
        description="C-more Programming Software Ver 2.78 SP2 (EA7 Series) MCP Server"
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host")
    parser.add_argument("--port", type=int, default=8766, help="HTTP bind port (default: 8766)")
    args = parser.parse_args(argv)

    server = create_server(host=args.host, port=args.port)
    logger.info("Starting C-more Programming Software Ver 2.78 SP2 (EA7) MCP Server (%s)", args.transport)
    server.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
