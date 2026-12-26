"""Domain knowledge base for AutomationDirect C-more Programming Software Ver 2.78 SP2 (EA7)."""

from __future__ import annotations

import configparser
from pathlib import Path
from typing import Any

# =============================================================================
# C-more EA7 Panel Models & Screen Resolutions
# =============================================================================

CMORE_PANEL_MODELS: dict[str, dict[str, Any]] = {
    "EA7-S6M-R": {
        "series": "EA7",
        "size_inches": 6.0,
        "display": "STN Grayscale (15 shades)",
        "width": 320,
        "height": 240,
        "ethernet": False,
        "usb": True,
        "serial_ports": 1,
        "audio": False,
    },
    "EA7-S6M": {
        "series": "EA7",
        "size_inches": 6.0,
        "display": "STN Grayscale (15 shades)",
        "width": 320,
        "height": 240,
        "ethernet": True,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
    },
    "EA7-S6C-R": {
        "series": "EA7",
        "size_inches": 6.0,
        "display": "STN Color (256 colors)",
        "width": 320,
        "height": 240,
        "ethernet": False,
        "usb": True,
        "serial_ports": 1,
        "audio": False,
    },
    "EA7-S6C": {
        "series": "EA7",
        "size_inches": 6.0,
        "display": "STN Color (256 colors)",
        "width": 320,
        "height": 240,
        "ethernet": True,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
    },
    "EA7-T6C": {
        "series": "EA7",
        "size_inches": 6.0,
        "display": "TFT Color (65,536 colors)",
        "width": 320,
        "height": 240,
        "ethernet": True,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
    },
    "EA7-T8C": {
        "series": "EA7",
        "size_inches": 8.0,
        "display": "TFT Color (65,536 colors)",
        "width": 640,
        "height": 480,
        "ethernet": True,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
    },
    "EA7-T10C": {
        "series": "EA7",
        "size_inches": 10.4,
        "display": "TFT Color (65,536 colors)",
        "width": 640,
        "height": 480,
        "ethernet": True,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
    },
    "EA7-T12C": {
        "series": "EA7",
        "size_inches": 12.1,
        "display": "TFT Color (65,536 colors)",
        "width": 800,
        "height": 600,
        "ethernet": True,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
    },
    "EA7-T15C": {
        "series": "EA7",
        "size_inches": 15.0,
        "display": "TFT Color (65,536 colors)",
        "width": 1024,
        "height": 768,
        "ethernet": True,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
    },
}

# =============================================================================
# C-more v2.78 SP2 PLC Protocols (verified from Driver\DEVICE.INI & TEMPLATE*.ini)
# =============================================================================

CMORE_PROTOCOLS: dict[int, dict[str, Any]] = {
    0: {
        "protocol_id": 0,
        "name": "Internal",
        "driver": "INTERNAL",
        "transport": "Internal",
        "default_port": None,
        "notes": "C-more internal tags (DeviceName='<INTERNAL>').",
    },
    2510: {
        "protocol_id": 2510,
        "name": "AutomationDirect Do-more Ethernet",
        "driver": "ADC_MX_Ethernet",
        "transport": "Ethernet",
        "default_port": 28784,
        "notes": "Native Do-more / BRX Ethernet protocol (UDP 28784). Recommended for BRX PLCs.",
    },
    2500: {
        "protocol_id": 2500,
        "name": "AutomationDirect Do-more Serial",
        "driver": "ADC_MX_Serial",
        "transport": "Serial",
        "default_port": None,
        "notes": "Native Do-more / BRX Serial protocol (RS-232/RS-485).",
    },
    211: {
        "protocol_id": 211,
        "name": "Modbus TCP/IP",
        "driver": "Modbus_TCP",
        "transport": "Ethernet",
        "default_port": 502,
        "notes": "Standard Modbus TCP/IP (1-origin addressing: 0xxxx, 1xxxx, 3xxxx, 4xxxx).",
    },
    200: {
        "protocol_id": 200,
        "name": "Modbus RTU",
        "driver": "Modbus_RTU",
        "transport": "Serial",
        "default_port": None,
        "notes": "Standard Modbus RTU over RS-232/RS-485.",
    },
    111: {
        "protocol_id": 111,
        "name": "AutomationDirect ECOM Ethernet",
        "driver": "DirectLogic_ECOM",
        "transport": "Ethernet",
        "default_port": 28784,
        "notes": "DirectLOGIC / Do-more DL-memory ECOM Ethernet.",
    },
    100: {
        "protocol_id": 100,
        "name": "AutomationDirect K-Sequence",
        "driver": "DirectLogic_KSeq",
        "transport": "Serial",
        "default_port": None,
        "notes": "DirectLOGIC K-Sequence serial protocol.",
    },
    101: {
        "protocol_id": 101,
        "name": "AutomationDirect DirectNET",
        "driver": "DirectLogic_CCM2",
        "transport": "Serial",
        "default_port": None,
        "notes": "DirectLOGIC DirectNET serial protocol.",
    },
    409: {
        "protocol_id": 409,
        "name": "Allen-Bradley EtherNet/IP Client (Tag-Based)",
        "driver": "EIP_TagBase",
        "transport": "Ethernet",
        "default_port": 44818,
        "notes": "ControlLogix / CompactLogix native tag-based EtherNet/IP.",
    },
    1000: {
        "protocol_id": 1000,
        "name": "Generic EtherNet/IP",
        "driver": "EthernetIP",
        "transport": "Ethernet",
        "default_port": 44818,
        "notes": "Generic EtherNet/IP I/O messaging.",
    },
    902: {
        "protocol_id": 902,
        "name": "Siemens S7 Ethernet (ISO over TCP)",
        "driver": "SiemensEthernet",
        "transport": "Ethernet",
        "default_port": 102,
        "notes": "Siemens S7-200/300/400 Ethernet.",
    },
}

# =============================================================================
# C-more Tag Name Database Data Types (Verified from EA-PGM.exe 2.78 SP2 CSV export)
# =============================================================================

CMORE_DATA_TYPES: dict[str, dict[str, Any]] = {
    "Discrete": {"bits": 1, "signed": False, "category": "bit", "default_count": 1},
    "BCD_int_16": {"bits": 16, "signed": False, "category": "integer", "default_count": 1},
    "BCD_int_32": {"bits": 32, "signed": False, "category": "integer", "default_count": 1},
    "Unsigned_int_16": {"bits": 16, "signed": False, "category": "integer", "default_count": 1},
    "Unsigned_int_32": {"bits": 32, "signed": False, "category": "integer", "default_count": 1},
    "Signed_int_16": {"bits": 16, "signed": True, "category": "integer", "default_count": 1},
    "Signed_int_32": {"bits": 32, "signed": True, "category": "integer", "default_count": 1},
    "Floating_PT_32": {"bits": 32, "signed": True, "category": "float", "default_count": 1},
    "ASCII_String": {"bits": 8, "signed": False, "category": "string", "default_count": 16},
}

# Mapping from Do-more / BRX memory block prefix to default C-more DataType
DOMORE_BLOCK_TO_CMORE_TYPE: dict[str, str] = {
    "X": "Discrete",
    "Y": "Discrete",
    "C": "Discrete",
    "ST": "Discrete",
    "MI": "Discrete",
    "MC": "Discrete",
    "DLX": "Discrete",
    "DLY": "Discrete",
    "DLC": "Discrete",
    "GX": "Discrete",
    "GY": "Discrete",
    "V": "Unsigned_int_16",
    "N": "Signed_int_16",
    "WX": "Signed_int_16",
    "WY": "Signed_int_16",
    "MHR": "Signed_int_16",
    "MIR": "Signed_int_16",
    "DLV": "Unsigned_int_16",
    "D": "Signed_int_32",
    "DST": "Signed_int_32",
    "SDT": "Signed_int_32",
    "R": "Floating_PT_32",
    "RX": "Floating_PT_32",
    "RY": "Floating_PT_32",
    "SS": "ASCII_String",
    "SL": "ASCII_String",
}

# =============================================================================
# 52 C-more HMI Object Types (verified from C-more\EA*.dll & ObjectList\*.inf)
# =============================================================================

CMORE_HMI_OBJECTS: dict[str, dict[str, Any]] = {
    "Pushbutton": {"dll": "EAPushButton.dll", "category": "Button", "default_w": 80, "default_h": 50},
    "Indicator Button": {"dll": "EAIndicatorButton.dll", "category": "Button", "default_w": 100, "default_h": 60},
    "Bitmap Button": {"dll": "EABitmapButton.dll", "category": "Button", "default_w": 80, "default_h": 60},
    "Radio Button": {"dll": "EARadioButton.dll", "category": "Button", "default_w": 120, "default_h": 80},
    "Switch": {"dll": "EASwitch.dll", "category": "Button", "default_w": 60, "default_h": 60},
    "Tri-State Switch": {"dll": "EATriStateSwitch.dll", "category": "Button", "default_w": 70, "default_h": 70},
    "Step Switch": {"dll": "EAStepSwitch.dll", "category": "Button", "default_w": 70, "default_h": 70},
    "Key Button": {"dll": "EAKeyButton.dll", "category": "Button", "default_w": 60, "default_h": 40},
    "Indicator Light": {"dll": "EAIndicatorLight.dll", "category": "Indicator", "default_w": 50, "default_h": 50},
    "Multi-State Indicator": {"dll": "EAMultiStateIndicator.dll", "category": "Indicator", "default_w": 100, "default_h": 50},
    "Valve Indicator": {"dll": "EAValveIndicator.dll", "category": "Indicator", "default_w": 60, "default_h": 60},
    "Numeric Display": {"dll": "EANumericDisplay.dll", "category": "Entry/Display", "default_w": 110, "default_h": 40},
    "Numeric Entry": {"dll": "EANumericEntry.dll", "category": "Entry/Display", "default_w": 110, "default_h": 40},
    "Increment/Decrement Value": {"dll": "EAIncDecValue.dll", "category": "Entry/Display", "default_w": 100, "default_h": 50},
    "Increment/Decrement Hour": {"dll": "EAIncDecHour.dll", "category": "Entry/Display", "default_w": 100, "default_h": 50},
    "Text Entry": {"dll": "EATextEntry.dll", "category": "Entry/Display", "default_w": 150, "default_h": 40},
    "Thumbwheel": {"dll": "EAThumbwheel.dll", "category": "Entry/Display", "default_w": 120, "default_h": 60},
    "Slider": {"dll": "EASlider.dll", "category": "Entry/Display", "default_w": 160, "default_h": 50},
    "Bar Meter": {"dll": "EABarMeter.dll", "category": "Meters/Graphs", "default_w": 60, "default_h": 150},
    "Analog Meter": {"dll": "EAAnalogMeter.dll", "category": "Meters/Graphs", "default_w": 140, "default_h": 120},
    "Line Trend Graph": {"dll": "EALineTrendGraph.dll", "category": "Meters/Graphs", "default_w": 300, "default_h": 180},
    "PID Bar Meter": {"dll": "EAPIDBarMeter.dll", "category": "Meters/Graphs", "default_w": 120, "default_h": 180},
    "PID Trend Graph": {"dll": "EAPIDTrendGraph.dll", "category": "Meters/Graphs", "default_w": 300, "default_h": 180},
    "Static Text": {"dll": "EAStaticText.dll", "category": "Text", "default_w": 120, "default_h": 30},
    "Dynamic Text": {"dll": "EADynamicText.dll", "category": "Text", "default_w": 150, "default_h": 35},
    "Lookup Text": {"dll": "EALookupText.dll", "category": "Text", "default_w": 160, "default_h": 40},
    "Triggered Text": {"dll": "EATriggeredText.dll", "category": "Text", "default_w": 160, "default_h": 40},
    "Image Text": {"dll": "EAImageText.dll", "category": "Text", "default_w": 140, "default_h": 40},
    "Static Bitmap": {"dll": "EAStaticBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Dynamic Bitmap": {"dll": "EADynamicBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Multi-State Bitmap": {"dll": "EAMultiStateBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Animation Bitmap": {"dll": "EAAnimationBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Alarm Message": {"dll": "EAAlarmMessage.dll", "category": "Alarm", "default_w": 280, "default_h": 120},
    "Alarm History": {"dll": "EAAlarmHistory.dll", "category": "Alarm", "default_w": 320, "default_h": 160},
    "Screen Change Pushbutton": {"dll": "EAChangeScreen.dll", "category": "Screen", "default_w": 100, "default_h": 45},
    "Screen Selector": {"dll": "EAScreenSelector.dll", "category": "Screen", "default_w": 140, "default_h": 45},
    "Show Popup Window": {"dll": "EAShowPopupWindow.dll", "category": "Screen", "default_w": 110, "default_h": 45},
    "Recipe": {"dll": "EARecipe.dll", "category": "Recipe", "default_w": 100, "default_h": 50},
    "Call Recipe": {"dll": "EACallRecipe.dll", "category": "Recipe", "default_w": 100, "default_h": 50},
    "Analog Clock": {"dll": "EAAnalogClock.dll", "category": "Clock", "default_w": 100, "default_h": 100},
    "Digital Clock": {"dll": "EADigitalClock.dll", "category": "Clock", "default_w": 140, "default_h": 35},
    "Line": {"dll": "EALine.dll", "category": "Shape", "default_w": 100, "default_h": 4},
    "Rectangle": {"dll": "EARectangle.dll", "category": "Shape", "default_w": 120, "default_h": 80},
    "Circle": {"dll": "EACircle.dll", "category": "Shape", "default_w": 80, "default_h": 80},
    "Triangle": {"dll": "EATriangle.dll", "category": "Shape", "default_w": 80, "default_h": 80},
    "Frame": {"dll": "EAFrame.dll", "category": "Shape", "default_w": 200, "default_h": 140},
    "Activate Screen Saver": {"dll": "EAActiveScreenSaver.dll", "category": "System", "default_w": 90, "default_h": 40},
    "Adjust Contrast": {"dll": "EAAdjustContrast.dll", "category": "System", "default_w": 90, "default_h": 40},
    "Set Language": {"dll": "EASetLanguage.dll", "category": "System", "default_w": 100, "default_h": 40},
    "Volume Control": {"dll": "EAVolumeControl.dll", "category": "System", "default_w": 100, "default_h": 40},
    "Print Screen": {"dll": "EAPrint.dll", "category": "System", "default_w": 90, "default_h": 40},
    "Call Ladder": {"dll": "EACallLadder.dll", "category": "System", "default_w": 100, "default_h": 40},
}

# =============================================================================
# Verified Win32 WM_COMMAND Menu IDs for EA-PGM.exe Ver 2.78 SP2
# =============================================================================

CMORE_MENU_COMMANDS: dict[str, int] = {
    # File
    "file.start_project": 40290,
    "file.open_project": 40362,
    "file.close_project": 40363,
    "file.read_from_panel": 40445,
    "file.save_project": 40364,
    "file.save_project_as": 40365,
    "file.save_project_protected": 40292,
    "file.import.tag_database": 40366,
    "file.import.message_database": 40298,
    "file.import.address_book": 40367,
    "file.import.language_edit": 40369,
    "file.import.event_manager": 40442,
    "file.import.project_data": 40297,
    "file.import.library": 40370,
    "file.import.recipe_sheet": 40440,
    "file.export.tag_database": 40371,
    "file.export.message_database": 40372,
    "file.export.address_book": 40374,
    "file.export.language_edit": 40376,
    "file.export.event_manager": 40439,
    "file.export.screen_image": 40296,
    "file.export.library": 40377,
    "file.export.recipe_sheet": 40441,
    "file.simulation": 40324,
    "file.project_transfer": 40302,
    "file.project_information": 40419,
    "file.project_option": 40438,
    "file.exit": 57665,
    # Edit
    "edit.undo": 57643,
    "edit.redo": 57644,
    "edit.cut": 57635,
    "edit.copy": 57634,
    "edit.paste": 57637,
    "edit.select_all": 57642,
    "edit.delete": 40011,
    "edit.edit_object": 40179,
    "edit.align.left": 40183,
    "edit.align.vertical_center": 40184,
    "edit.align.right": 40185,
    "edit.align.top": 40186,
    "edit.align.horizontal_center": 40187,
    "edit.align.bottom": 40188,
    "edit.align.same_size": 40189,
    "edit.align.same_height": 40190,
    "edit.align.same_width": 40191,
    "edit.order.bring_to_front": 40305,
    "edit.order.send_to_back": 40306,
    "edit.order.bring_forward": 40350,
    "edit.order.send_backward": 40351,
    "edit.group": 40352,
    "edit.ungroup": 40353,
    # View
    "view.grid_size": 40196,
    "view.display_grid": 40193,
    "view.snap_to_grid": 40194,
    "view.zoom": 40195,
    "view.window.navigation": 40213,
    "view.window.object_list": 40214,
    "view.window.parts_list": 40282,
    "view.window.object_help": 40283,
    "view.window.property_window": 40257,
    "view.window.property_list": 40437,
    # Tool
    "tool.tag_cross_reference": 40396,
    "tool.project_memory": 40443,
    "tool.screen_library": 40251,
    "tool.object_library": 40252,
    "tool.graphic_library": 40253,
    "tool.sound_library": 40254,
    "tool.option": 40446,
    # Screen
    "screen.new": 40173,
    "screen.delete": 40219,
    "screen.rename": 40218,
    "screen.copy": 40359,
    "screen.paste": 40360,
    "screen.option": 40223,
    # Database
    "database.tag_name": 40397,
    "database.message": 40398,
    "database.event_manager": 40399,
    "database.address_book": 40414,
    "database.recipe": 40401,
    "database.define_keypad": 40403,
    # Setup
    "setup.panel_manager": 40404,
    "setup.configure_password": 40406,
    "setup.language": 40407,
    "setup.clock_source": 40248,
    "setup.plc_to_panel": 40320,
    "setup.alarm_log_protection": 40408,
    "setup.touch_panel_network": 40409,
    # Panel (Live HMI Panel Operations — safety-gated!)
    "panel.information": 40423,
    "panel.display_screen": 40235,
    "panel.reboot": 40236,
    "panel.adjust_clock": 40238,
    "panel.memory_clear": 40237,
    "panel.data_maintenance": 40240,
    "panel.update_firmware": 40244,
}

CMORE_SHORTCUTS: dict[str, str] = {
    "Open Project": "Ctrl+O",
    "Save Project": "Ctrl+S",
    "Project Transfer": "Ctrl+T",
    "New Screen": "Ctrl+N",
    "Edit Selected Object": "Ctrl+E",
    "Property List": "F4",
    "Undo": "Ctrl+Z",
    "Redo": "Ctrl+Y",
    "Select All": "Ctrl+A",
    "Delete": "Del",
}

# Verified C-more v2.78 SP2 TfrmColor 128-swatch palette indices (16 cols x 8 rows, 0..127)
CMORE_NAMED_COLORS: dict[str, int] = {
    "black": 0,
    "dark_grey": 7,
    "dark_gray": 7,
    "grey": 10,
    "gray": 10,
    "button_grey": 10,
    "button_gray": 10,
    "silver": 12,
    "panel_grey": 12,
    "off_white": 14,
    "white": 15,
    "red": 16,
    "bright_red": 16,
    "orange": 20,
    "yellow": 24,
    "bright_yellow": 24,
    "pale_yellow": 31,
    "tan": 31,
    "green": 32,
    "bright_green": 32,
    "cyan": 40,
    "navy": 48,
    "dos_blue": 51,
    "blue": 51,
}

_SWATCH_RGB_ANCHORS: list[tuple[int, tuple[int, int, int]]] = [
    (0, (0, 0, 0)),
    (7, (128, 128, 128)),
    (10, (160, 160, 160)),
    (12, (198, 195, 198)),
    (14, (234, 234, 234)),
    (15, (255, 255, 255)),
    (16, (255, 0, 0)),
    (24, (255, 255, 0)),
    (31, (248, 244, 168)),
    (32, (0, 243, 0)),
    (40, (0, 255, 255)),
    (48, (0, 0, 128)),
    (51, (0, 0, 170)),
]


def resolve_cmore_color_index(color: int | str | None) -> int | None:
    """Resolve an integer swatch (0..127), named color ('dos_blue', 'red'), or '#RRGGBB' hex to 0..127."""
    if color is None:
        return None
    if isinstance(color, bool):
        return None
    if isinstance(color, int):
        if 0 <= color <= 127:
            return color
        raise ValueError(f"C-more TfrmColor swatch index must be 0..127 (got {color}).")
    raw = str(color).strip()
    if not raw:
        return None
    if raw.isdigit():
        val = int(raw)
        if 0 <= val <= 127:
            return val
        raise ValueError(f"C-more TfrmColor swatch index must be 0..127 (got {val}).")
    norm = raw.lower().replace("-", "_").replace(" ", "_")
    if norm in CMORE_NAMED_COLORS:
        return CMORE_NAMED_COLORS[norm]
    hex_str = raw.lstrip("#")
    if len(hex_str) == 6:
        try:
            r = int(hex_str[0:2], 16)
            g = int(hex_str[2:4], 16)
            b = int(hex_str[4:6], 16)
            best_idx = min(
                _SWATCH_RGB_ANCHORS,
                key=lambda item: (item[1][0] - r) ** 2 + (item[1][1] - g) ** 2 + (item[1][2] - b) ** 2,
            )[0]
            return best_idx
        except ValueError:
            pass
    raise ValueError(
        f"Unrecognized C-more color {color!r}. Pass swatch int 0..127, hex '#RRGGBB', "
        f"or named color ({', '.join(sorted(CMORE_NAMED_COLORS))})."
    )


def parse_device_ini(device_ini_path: str | Path) -> dict[int, str]:
    """Parse C-more Driver\\DEVICE.INI [Names] section into {protocol_id: driver_name}."""
    p = Path(device_ini_path)
    if not p.is_file():
        return {}
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.read(p, encoding="latin-1")
    out: dict[int, str] = {}
    if parser.has_section("Names"):
        for k, v in parser.items("Names"):
            try:
                out[int(k.strip())] = v.strip()
            except ValueError:
                continue
    return out


def search_hmi_objects(query: str = "", category: str = "") -> list[dict[str, Any]]:
    """Search the 52 C-more v2.78 SP2 HMI object types by name, DLL, or category."""
    q = query.strip().lower()
    cat = category.strip().lower()
    results: list[dict[str, Any]] = []
    for name, info in CMORE_HMI_OBJECTS.items():
        if cat and info["category"].lower() != cat:
            continue
        if q and q not in name.lower() and q not in info["dll"].lower() and q not in info["category"].lower():
            continue
        results.append({"name": name, **info})
    return results


# C-more HMI object types whose property dialog requires a Tag Name before OK succeeds
TAG_REQUIRED_HMI_OBJECTS: set[str] = {
    "Pushbutton",
    "Indicator Button",
    "Bitmap Button",
    "Radio Button",
    "Switch",
    "Tri-State Switch",
    "Step Switch",
    "Indicator Light",
    "Multi-State Indicator",
    "Valve Indicator",
    "Numeric Display",
    "Numeric Entry",
    "Increment/Decrement Value",
    "Increment/Decrement Hour",
    "Text Entry",
    "Thumbwheel",
    "Slider",
    "Bar Meter",
    "Analog Meter",
    "Line Trend Graph",
    "PID Bar Meter",
    "PID Trend Graph",
    "Dynamic Text",
    "Lookup Text",
    "Triggered Text",
    "Image Text",
    "Dynamic Bitmap",
    "Multi-State Bitmap",
    "Animation Bitmap",
    "Screen Selector",
}

_HMI_OBJECT_ALIASES: dict[str, str] = {
    "pushbutton": "Pushbutton",
    "push_button": "Pushbutton",
    "button": "Pushbutton",
    "indicatorlight": "Indicator Light",
    "indicator_light": "Indicator Light",
    "pilotlight": "Indicator Light",
    "pilot_light": "Indicator Light",
    "numericentry": "Numeric Entry",
    "numeric_entry": "Numeric Entry",
    "numericdisplay": "Numeric Display",
    "numeric_display": "Numeric Display",
    "statictext": "Static Text",
    "static_text": "Static Text",
    "dynamictext": "Dynamic Text",
    "dynamic_text": "Dynamic Text",
    "lookuptext": "Lookup Text",
    "lookup_text": "Lookup Text",
    "textentry": "Text Entry",
    "text_entry": "Text Entry",
    "screenchangepushbutton": "Screen Change Pushbutton",
    "screen_change_pushbutton": "Screen Change Pushbutton",
    "screenchangebutton": "Screen Change Pushbutton",
    "screen_change_button": "Screen Change Pushbutton",
    "changescreenpushbutton": "Screen Change Pushbutton",
    "change_screen_pushbutton": "Screen Change Pushbutton",
    "multistateindicator": "Multi-State Indicator",
    "multi_state_indicator": "Multi-State Indicator",
    "barmeter": "Bar Meter",
    "bar_meter": "Bar Meter",
    "analogmeter": "Analog Meter",
    "analog_meter": "Analog Meter",
    "linetrendgraph": "Line Trend Graph",
    "line_trend_graph": "Line Trend Graph",
    "rect": "Rectangle",
}


def resolve_hmi_object_type(raw_type: Any, *, index: int | None = None) -> str:
    """Resolve and validate an HMI object_type against the 52 C-more v2.78 SP2 objects (fail-fast pre-GUI)."""
    prefix = f"Object[{index}]: " if index is not None else ""
    if raw_type is None or not str(raw_type).strip():
        raise ValueError(
            f"{prefix}Missing required 'object_type' (or alias 'type'). "
            f"Valid examples: 'Pushbutton', 'Numeric Entry', 'Numeric Display', 'Static Text', "
            f"'Dynamic Text', 'Indicator Light', 'Rectangle', 'Screen Change Pushbutton'."
        )
    s = str(raw_type).strip()
    # Exact case-insensitive match first
    for canonical in CMORE_HMI_OBJECTS:
        if canonical.lower() == s.lower():
            return canonical
    # Normalized alias lookup
    norm = s.lower().replace("-", "_").replace(" ", "_")
    compact = norm.replace("_", "")
    if norm in _HMI_OBJECT_ALIASES:
        return _HMI_OBJECT_ALIASES[norm]
    if compact in _HMI_OBJECT_ALIASES:
        return _HMI_OBJECT_ALIASES[compact]
    for canonical in CMORE_HMI_OBJECTS:
        if canonical.lower().replace("-", "").replace(" ", "").replace("/", "") == compact.replace("/", ""):
            return canonical
    suggestions = [c for c in CMORE_HMI_OBJECTS if s.lower() in c.lower()][:5]
    hint = f" Did you mean: {', '.join(repr(x) for x in suggestions)}?" if suggestions else ""
    raise ValueError(
        f"{prefix}Unrecognized C-more object_type {raw_type!r}.{hint} "
        f"Call cmore_lookup_hmi_objects() to list all 52 supported object types."
    )
