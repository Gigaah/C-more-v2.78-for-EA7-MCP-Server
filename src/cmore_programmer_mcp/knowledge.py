"""Domain knowledge base for AutomationDirect C-more Programming Software Ver 2.78 SP2 (EA7 Series)."""

from __future__ import annotations

import configparser
from pathlib import Path
from typing import Any

# =============================================================================
# 12 C-more EA7 Panel Models & Screen Resolutions (Verified from HMIType.ini)
# =============================================================================

CMORE_PANEL_MODELS: dict[str, dict[str, Any]] = {
    "EA7-S6M-R": {
        "series": "EA7",
        "hmi_type_id": 0,
        "size_inches": 5.7,
        "display": "STN Grayscale (16 shades, Base Features)",
        "width": 320,
        "height": 240,
        "orientations": ["Landscape"],
        "ethernet": False,
        "ethernet_ports": 0,
        "usb": True,
        "serial_ports": 1,
        "audio": False,
        "storage": ["CF1", "USB"],
    },
    "EA7-S6M": {
        "series": "EA7",
        "hmi_type_id": 2,
        "size_inches": 5.7,
        "display": "STN Grayscale (16 shades, Full Features)",
        "width": 320,
        "height": 240,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 1,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-S6C-R": {
        "series": "EA7",
        "hmi_type_id": 1,
        "size_inches": 5.7,
        "display": "STN Color (256 colors, Base Features)",
        "width": 320,
        "height": 240,
        "orientations": ["Landscape"],
        "ethernet": False,
        "ethernet_ports": 0,
        "usb": True,
        "serial_ports": 1,
        "audio": False,
        "storage": ["CF1", "USB"],
    },
    "EA7-S6C": {
        "series": "EA7",
        "hmi_type_id": 3,
        "size_inches": 5.7,
        "display": "STN Color (256 colors, Full Features)",
        "width": 320,
        "height": 240,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 1,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-T6CL-R": {
        "series": "EA7",
        "hmi_type_id": 1,
        "size_inches": 5.7,
        "display": "TFT Color LED Backlight (65,536 colors, Base Features)",
        "width": 320,
        "height": 240,
        "orientations": ["Landscape"],
        "ethernet": False,
        "ethernet_ports": 0,
        "usb": True,
        "serial_ports": 1,
        "audio": False,
        "storage": ["CF1", "USB"],
    },
    "EA7-T6CL": {
        "series": "EA7",
        "hmi_type_id": 4,
        "size_inches": 5.7,
        "display": "TFT Color LED Backlight (65,536 colors, Full Features)",
        "width": 320,
        "height": 240,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 1,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-T6C": {
        "series": "EA7",
        "hmi_type_id": 4,
        "size_inches": 5.7,
        "display": "TFT Color (65,536 colors, Full Features)",
        "width": 320,
        "height": 240,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 1,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-T8C": {
        "series": "EA7",
        "hmi_type_id": 5,
        "size_inches": 8.4,
        "display": "TFT Color (65,536 colors, Full Features)",
        "width": 640,
        "height": 480,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 1,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-T10C": {
        "series": "EA7",
        "hmi_type_id": 6,
        "size_inches": 10.4,
        "display": "TFT Color (65,536 colors, Full Features)",
        "width": 640,
        "height": 480,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 1,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-T12C": {
        "series": "EA7",
        "hmi_type_id": 7,
        "size_inches": 12.1,
        "display": "TFT Color (65,536 colors, Full Features, EA-ECOM CF1 Slot Capable)",
        "width": 800,
        "height": 600,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 2,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-T15C": {
        "series": "EA7",
        "hmi_type_id": 8,
        "size_inches": 15.0,
        "display": "TFT Color XGA (65,536 colors, Full Features, EA-ECOM CF1 Slot Capable)",
        "width": 1024,
        "height": 768,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 2,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
    "EA7-T15C(VGA)": {
        "series": "EA7",
        "hmi_type_id": 9,
        "size_inches": 15.0,
        "display": "TFT Color VGA (65,536 colors, Full Features)",
        "width": 640,
        "height": 480,
        "orientations": ["Landscape"],
        "ethernet": True,
        "ethernet_ports": 1,
        "usb": True,
        "serial_ports": 3,
        "audio": True,
        "storage": ["CF1", "CF2", "USB"],
    },
}

# =============================================================================
# C-more v2.78 SP2 PLC Protocols (Verified from Driver\DEVICE.INI)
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
        "notes": "Native Do-more / BRX built-in memory Ethernet protocol (UDP 28784). Recommended for BRX PLCs in C-more 2.78.",
    },
    2500: {
        "protocol_id": 2500,
        "name": "AutomationDirect Do-more Serial",
        "driver": "ADC_MX_Serial",
        "transport": "Serial",
        "default_port": None,
        "notes": "Native Do-more / BRX Serial protocol (RS-232/RS-485).",
    },
    212: {
        "protocol_id": 212,
        "name": "AutomationDirect Productivity Series Ethernet",
        "driver": "Borg_Modbus_TCP",
        "transport": "Ethernet",
        "default_port": 502,
        "notes": "AutomationDirect Productivity3000 / Productivity Series Ethernet tag-based Modbus TCP.",
    },
    201: {
        "protocol_id": 201,
        "name": "AutomationDirect Productivity Series Serial",
        "driver": "Borg_Modbus_RTU",
        "transport": "Serial",
        "default_port": None,
        "notes": "AutomationDirect Productivity3000 / Productivity Series Serial.",
    },
    211: {
        "protocol_id": 211,
        "name": "Modbus TCP/IP",
        "driver": "Modbus_TCP",
        "transport": "Ethernet",
        "default_port": 502,
        "notes": "Standard Modbus TCP/IP (1-origin addressing: 0xxxx, 1xxxx, 3xxxx, 4xxxx). Used for CLICK Ethernet PLCs in C-more 2.78.",
    },
    200: {
        "protocol_id": 200,
        "name": "Modbus RTU",
        "driver": "Modbus_RTU",
        "transport": "Serial",
        "default_port": None,
        "notes": "Standard Modbus RTU over RS-232/RS-485 (1-origin addressing).",
    },
    107: {
        "protocol_id": 107,
        "name": "AutomationDirect CLICK (Modbus) Serial",
        "driver": "Modbus_RTU",
        "transport": "Serial",
        "default_port": None,
        "notes": "Native CLICK PLC symbolic addressing (X001, Y001, C1, DS1, DD1, DF1, TXT1) over RS-232/RS-485.",
    },
    111: {
        "protocol_id": 111,
        "name": "AutomationDirect ECOM Ethernet",
        "driver": "DirectLogic_ECOM",
        "transport": "Ethernet",
        "default_port": 28784,
        "notes": "DirectLOGIC 05/06/205/405 & Do-more DL-memory ECOM Ethernet.",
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
    102: {
        "protocol_id": 102,
        "name": "AutomationDirect DirectLOGIC Modbus",
        "driver": "DirectLogic_CCM3",
        "transport": "Serial",
        "default_port": None,
        "notes": "DirectLOGIC Modbus serial protocol.",
    },
    409: {
        "protocol_id": 409,
        "name": "Allen-Bradley EtherNet/IP Client (Control/CompactLogix Tag-Based)",
        "driver": "EIP_TagBase",
        "transport": "Ethernet",
        "default_port": 44818,
        "notes": "ControlLogix / CompactLogix / FlexLogix native symbolic tag-based EtherNet/IP (.L5K/.L5X).",
    },
    407: {
        "protocol_id": 407,
        "name": "Allen-Bradley EtherNet/IP Client (SLC5/05 / ENI)",
        "driver": "EIP_Pccc",
        "transport": "Ethernet",
        "default_port": 44818,
        "notes": "SLC 5/05 & 1761-NET-ENI PCCC over EtherNet/IP.",
    },
    408: {
        "protocol_id": 408,
        "name": "Allen-Bradley EtherNet/IP Client (MicroLogix 1100/1400)",
        "driver": "EIP_Pccc",
        "transport": "Ethernet",
        "default_port": 44818,
        "notes": "MicroLogix 1100 / 1400 PCCC over EtherNet/IP.",
    },
    405: {
        "protocol_id": 405,
        "name": "Allen-Bradley DF1 Full Duplex (Control/CompactLogix Tag-Based)",
        "driver": "DF1_TagBase",
        "transport": "Serial",
        "default_port": None,
        "notes": "ControlLogix / CompactLogix tag-based DF1 Full Duplex serial.",
    },
    406: {
        "protocol_id": 406,
        "name": "Allen-Bradley DF1 Half Duplex (Control/CompactLogix Tag-Based)",
        "driver": "DF1_TagBase",
        "transport": "Serial",
        "default_port": None,
        "notes": "ControlLogix / CompactLogix tag-based DF1 Half Duplex serial.",
    },
    400: {
        "protocol_id": 400,
        "name": "Allen-Bradley DF1 Full Duplex (SLC500 / MicroLogix)",
        "driver": "AB_DF1_Full",
        "transport": "Serial",
        "default_port": None,
        "notes": "SLC 500 & MicroLogix DF1 Full Duplex serial.",
    },
    401: {
        "protocol_id": 401,
        "name": "Allen-Bradley DF1 Half Duplex (SLC500 / MicroLogix)",
        "driver": "AB_DF1_Half",
        "transport": "Serial",
        "default_port": None,
        "notes": "SLC 500 & MicroLogix DF1 Half Duplex serial.",
    },
    402: {
        "protocol_id": 402,
        "name": "Allen-Bradley PLC-5 DF1 Full Duplex",
        "driver": "AB_PLC5_DF1_Full",
        "transport": "Serial",
        "default_port": None,
        "notes": "PLC-5 DF1 Full Duplex serial.",
    },
    403: {
        "protocol_id": 403,
        "name": "Allen-Bradley DH485",
        "driver": "AB_DH485",
        "transport": "Serial",
        "default_port": None,
        "notes": "SLC 500 / MicroLogix DH485 serial.",
    },
    600: {
        "protocol_id": 600,
        "name": "GE SRTP Ethernet (90-30 / 90-70 / VersaMax)",
        "driver": "GE_9030SNPX",
        "transport": "Ethernet",
        "default_port": 18245,
        "notes": "GE Fanuc 90-30 / 90-70 / VersaMax Ethernet.",
    },
    707: {
        "protocol_id": 707,
        "name": "Mitsubishi Q/QnA Ethernet",
        "driver": "NPLC_MelsecQnAEther",
        "transport": "Ethernet",
        "default_port": 5007,
        "notes": "Mitsubishi MELSEC Q / QnA Ethernet.",
    },
    700: {
        "protocol_id": 700,
        "name": "Mitsubishi FX Direct",
        "driver": "MELSEC_FX",
        "transport": "Serial",
        "default_port": None,
        "notes": "Mitsubishi MELSEC FX CPU direct serial.",
    },
    803: {
        "protocol_id": 803,
        "name": "Omron FINS Ethernet (CS/CJ)",
        "driver": "NPLC_SysmacEther",
        "transport": "Ethernet",
        "default_port": 9600,
        "notes": "Omron SYSMAC CS1 / CJ1 FINS Ethernet.",
    },
    800: {
        "protocol_id": 800,
        "name": "Omron Host Link (C200 / CQM1)",
        "driver": "SYSMAC_HostLink",
        "transport": "Serial",
        "default_port": None,
        "notes": "Omron Host Link serial.",
    },
    902: {
        "protocol_id": 902,
        "name": "Siemens S7 Ethernet (ISO over TCP)",
        "driver": "SiemensEthernet",
        "transport": "Ethernet",
        "default_port": 102,
        "notes": "Siemens S7-200/300/400 Ethernet.",
    },
    1000: {
        "protocol_id": 1000,
        "name": "Generic EtherNet/IP",
        "driver": "EthernetIP",
        "transport": "Ethernet",
        "default_port": 44818,
        "notes": "Generic EtherNet/IP Server I/O messaging.",
    },
}

# Protocols added in C-more EA9 v6.x that do NOT exist in C-more 2.78 SP2 Driver\DEVICE.INI
EA9_ONLY_PROTOCOLS: dict[int, str] = {
    2511: (
        "ProtocolID 2511 (Do-more Symbolic Ethernet) is an EA9-only (v6.x) driver and is not supported in "
        "C-more 2.78 SP2 for EA7. Use protocol_id=2510 (AutomationDirect Do-more Built-in Memory Ethernet) instead."
    ),
    2501: (
        "ProtocolID 2501 (Do-more Symbolic Serial) is an EA9-only (v6.x) driver and is not supported in "
        "C-more 2.78 SP2 for EA7. Use protocol_id=2500 (AutomationDirect Do-more Built-in Memory Serial) instead."
    ),
    113: (
        "ProtocolID 113 (CLICK Ethernet native symbolic driver) is an EA9-only (v6.x) driver introduced after C-more 2.78 SP2. "
        "For CLICK Ethernet PLCs on EA7, use protocol_id=211 (Modbus TCP/IP — cmore_convert_plc_tags automatically "
        "translates X/Y/C/DS/DD/DF/TXT to 1-origin 6-digit Modbus addresses), or protocol_id=107 for CLICK Serial."
    ),
    415: (
        "ProtocolID 415 (Allen-Bradley Micro800 EtherNet/IP Symbolic) is an EA9-only (v6.x) driver and is not "
        "supported in C-more 2.78 SP2 for EA7. Use Modbus TCP/IP (protocol_id=211) for Micro800 Ethernet, or "
        "protocol_id=409 for ControlLogix/CompactLogix Tag-Based EtherNet/IP."
    ),
    413: (
        "ProtocolID 413 (Allen-Bradley Micro800 DF1 Serial Symbolic) is an EA9-only (v6.x) driver and is not "
        "supported in C-more 2.78 SP2 for EA7. Use Modbus RTU (protocol_id=200) for Micro800 Serial, or "
        "protocol_id=405/406 for ControlLogix/CompactLogix Tag-Based DF1."
    ),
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

_DATA_TYPE_ALIASES: dict[str, str] = {
    "discrete": "Discrete",
    "bit": "Discrete",
    "bool": "Discrete",
    "boolean": "Discrete",
    "d": "Discrete",
    "bcd_int_16": "BCD_int_16",
    "bcd16": "BCD_int_16",
    "bcd_16": "BCD_int_16",
    "b16": "BCD_int_16",
    "bcd": "BCD_int_16",
    "bcd_int_32": "BCD_int_32",
    "bcd32": "BCD_int_32",
    "bcd_32": "BCD_int_32",
    "b32": "BCD_int_32",
    "unsigned_int_16": "Unsigned_int_16",
    "uint16": "Unsigned_int_16",
    "uint": "Unsigned_int_16",
    "u16": "Unsigned_int_16",
    "us16": "Unsigned_int_16",
    "word": "Unsigned_int_16",
    "unsigned_16": "Unsigned_int_16",
    "unsigned_int_32": "Unsigned_int_32",
    "uint32": "Unsigned_int_32",
    "udint": "Unsigned_int_32",
    "u32": "Unsigned_int_32",
    "us32": "Unsigned_int_32",
    "dword": "Unsigned_int_32",
    "unsigned_32": "Unsigned_int_32",
    "signed_int_16": "Signed_int_16",
    "int16": "Signed_int_16",
    "int": "Signed_int_16",
    "sint": "Signed_int_16",
    "s16": "Signed_int_16",
    "short": "Signed_int_16",
    "signed_16": "Signed_int_16",
    "signed_int_32": "Signed_int_32",
    "int32": "Signed_int_32",
    "dint": "Signed_int_32",
    "s32": "Signed_int_32",
    "sd": "Signed_int_32",
    "long": "Signed_int_32",
    "signed_32": "Signed_int_32",
    "floating_pt_32": "Floating_PT_32",
    "float_pt_32": "Floating_PT_32",
    "float32": "Floating_PT_32",
    "float": "Floating_PT_32",
    "real": "Floating_PT_32",
    "f32": "Floating_PT_32",
    "floating_point": "Floating_PT_32",
    "floating_point_32": "Floating_PT_32",
    "ascii_string": "ASCII_String",
    "string": "ASCII_String",
    "str": "ASCII_String",
    "ascii": "ASCII_String",
    "text": "ASCII_String",
}


def normalize_cmore_data_type(raw_dtype: str | None) -> str:
    """Normalize case-insensitive C-more or PLC data type names ('FLOAT_PT_32', 'REAL', 'BOOL', 'DINT') to exact C-more DataType."""
    if raw_dtype is None:
        return "Discrete"
    s = str(raw_dtype).strip()
    if not s:
        return "Discrete"
    if s in CMORE_DATA_TYPES:
        return s
    key = s.lower().replace("-", "_").replace(" ", "_")
    return _DATA_TYPE_ALIASES.get(key, s)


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
# 51 Placeable C-more v2.78 SP2 HMI Object Types (Verified from EA_.ini [CTRLTOOLBOX*])
# =============================================================================

CMORE_HMI_OBJECTS: dict[str, dict[str, Any]] = {
    "Pushbutton": {"cmd_id": 50010, "dll": "EAPushButton.dll", "category": "Button", "default_w": 80, "default_h": 50},
    "Indicator Button": {"cmd_id": 50020, "dll": "EAIndicatorButton.dll", "category": "Button", "default_w": 100, "default_h": 60},
    "Bitmap Button": {"cmd_id": 50140, "dll": "EABitmapButton.dll", "category": "Button", "default_w": 80, "default_h": 60},
    "Radio Button": {"cmd_id": 50012, "dll": "EARadioButton.dll", "category": "Button", "default_w": 120, "default_h": 80},
    "Switch": {"cmd_id": 50011, "dll": "EASwitch.dll", "category": "Button", "default_w": 60, "default_h": 60},
    "Tri-State Switch": {"cmd_id": 50022, "dll": "EATriStateSwitch.dll", "category": "Button", "default_w": 70, "default_h": 70},
    "Step Switch": {"cmd_id": 50021, "dll": "EAStepSwitch.dll", "category": "Button", "default_w": 70, "default_h": 70},
    "Key Button": {"cmd_id": 50030, "dll": "EAKeyButton.dll", "category": "Button", "default_w": 60, "default_h": 40},
    "Indicator Light": {"cmd_id": 50040, "dll": "EAIndicatorLight.dll", "category": "Indicator", "default_w": 50, "default_h": 50},
    "Multi-State Indicator": {"cmd_id": 50060, "dll": "EAMultiStateIndicator.dll", "category": "Indicator", "default_w": 100, "default_h": 50},
    "Valve Indicator": {"cmd_id": 50041, "dll": "EAValveIndicator.dll", "category": "Indicator", "default_w": 60, "default_h": 60},
    "Numeric Display": {"cmd_id": 50050, "dll": "EANumericDisplay.dll", "category": "Entry/Display", "default_w": 110, "default_h": 40},
    "Numeric Entry": {"cmd_id": 50070, "dll": "EANumericEntry.dll", "category": "Entry/Display", "default_w": 110, "default_h": 40},
    "Increment/Decrement Value": {"cmd_id": 50071, "dll": "EAIncDecValue.dll", "category": "Entry/Display", "default_w": 100, "default_h": 50},
    "Increment/Decrement Hour": {"cmd_id": 50250, "dll": "EAIncDecHour.dll", "category": "Entry/Display", "default_w": 100, "default_h": 50},
    "Text Entry": {"cmd_id": 50220, "dll": "EATextEntry.dll", "category": "Entry/Display", "default_w": 150, "default_h": 40},
    "Thumbwheel": {"cmd_id": 50080, "dll": "EAThumbwheel.dll", "category": "Entry/Display", "default_w": 120, "default_h": 60},
    "Slider": {"cmd_id": 50090, "dll": "EASlider.dll", "category": "Entry/Display", "default_w": 160, "default_h": 50},
    "Bar Meter": {"cmd_id": 50120, "dll": "EABarMeter.dll", "category": "Meters/Graphs", "default_w": 60, "default_h": 150},
    "Analog Meter": {"cmd_id": 50110, "dll": "EAAnalogMeter.dll", "category": "Meters/Graphs", "default_w": 140, "default_h": 120},
    "Line Trend Graph": {"cmd_id": 50101, "dll": "EALineTrendGraph.dll", "category": "Meters/Graphs", "default_w": 300, "default_h": 180},
    "PID Bar Meter": {"cmd_id": 50130, "dll": "EAPIDBarMeter.dll", "category": "Meters/Graphs", "default_w": 120, "default_h": 180},
    "PID Trend Graph": {"cmd_id": 50131, "dll": "EAPIDTrendGraph.dll", "category": "Meters/Graphs", "default_w": 300, "default_h": 180},
    "Static Text": {"cmd_id": 50190, "dll": "EAStaticText.dll", "category": "Text", "default_w": 120, "default_h": 30},
    "Dynamic Text": {"cmd_id": 50202, "dll": "EADynamicText.dll", "category": "Text", "default_w": 150, "default_h": 35},
    "Lookup Text": {"cmd_id": 50201, "dll": "EALookupText.dll", "category": "Text", "default_w": 160, "default_h": 40},
    "Triggered Text": {"cmd_id": 50200, "dll": "EATriggeredText.dll", "category": "Text", "default_w": 160, "default_h": 40},
    "Image Text": {"cmd_id": 50210, "dll": "EAImageText.dll", "category": "Text", "default_w": 140, "default_h": 40},
    "Static Bitmap": {"cmd_id": 50150, "dll": "EAStaticBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Dynamic Bitmap": {"cmd_id": 50151, "dll": "EADynamicBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Multi-State Bitmap": {"cmd_id": 50152, "dll": "EAMultiStateBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Animation Bitmap": {"cmd_id": 50153, "dll": "EAAnimationBitmap.dll", "category": "Bitmap", "default_w": 80, "default_h": 80},
    "Alarm Message": {"cmd_id": 50181, "dll": "EAAlarmMessage.dll", "category": "Alarm", "default_w": 280, "default_h": 120},
    "Alarm History": {"cmd_id": 50180, "dll": "EAAlarmHistory.dll", "category": "Alarm", "default_w": 120, "default_h": 60},
    "Screen Change Pushbutton": {"cmd_id": 50240, "dll": "EAChangeScreen.dll", "category": "Screen", "default_w": 100, "default_h": 45},
    "Screen Selector": {"cmd_id": 50241, "dll": "EAScreenSelector.dll", "category": "Screen", "default_w": 140, "default_h": 45},
    "Show Popup Window": {"cmd_id": 50242, "dll": "EAShowPopupWindow.dll", "category": "Screen", "default_w": 110, "default_h": 45},
    "Recipe": {"cmd_id": 50170, "dll": "EARecipe.dll", "category": "Recipe", "default_w": 100, "default_h": 50},
    "Call Recipe": {"cmd_id": 50171, "dll": "EACallRecipe.dll", "category": "Recipe", "default_w": 100, "default_h": 50},
    "Analog Clock": {"cmd_id": 50230, "dll": "EAAnalogClock.dll", "category": "Clock", "default_w": 100, "default_h": 100},
    "Digital Clock": {"cmd_id": 50231, "dll": "EADigitalClock.dll", "category": "Clock", "default_w": 140, "default_h": 35},
    "Calendar": {"cmd_id": 50231, "dll": "EADigitalClock.dll", "category": "Clock", "default_w": 160, "default_h": 35},
    "Line": {"cmd_id": 50001, "dll": "EALine.dll", "category": "Shape", "default_w": 100, "default_h": 4},
    "Rectangle": {"cmd_id": 50002, "dll": "EARectangle.dll", "category": "Shape", "default_w": 120, "default_h": 80},
    "Circle": {"cmd_id": 50003, "dll": "EACircle.dll", "category": "Shape", "default_w": 80, "default_h": 80},
    "Triangle": {"cmd_id": 50004, "dll": "EATriangle.dll", "category": "Shape", "default_w": 80, "default_h": 80},
    "Frame": {"cmd_id": 50005, "dll": "EAFrame.dll", "category": "Shape", "default_w": 200, "default_h": 140},
    "Activate Screen Saver": {"cmd_id": 50251, "dll": "EAActiveScreenSaver.dll", "category": "System", "default_w": 90, "default_h": 40},
    "Adjust Contrast": {"cmd_id": 50252, "dll": "EAAdjustContrast.dll", "category": "System", "default_w": 90, "default_h": 40},
    "Set Language": {"cmd_id": 50254, "dll": "EASetLanguage.dll", "category": "System", "default_w": 100, "default_h": 40},
    "Volume Control": {"cmd_id": 50255, "dll": "EAVolumeControl.dll", "category": "System", "default_w": 100, "default_h": 40},
}

_EA9_ONLY_HMI_OBJECTS: dict[str, str] = {
    "qr": (
        "'QR' (50155) is an EA9-only (v6.x) object and does not exist in C-more 2.78 SP2 for EA7. "
        "Use 'Static Text', 'Dynamic Text', or 'Static Bitmap' instead."
    ),
    "qr_code": (
        "'QR' (50155) is an EA9-only (v6.x) object and does not exist in C-more 2.78 SP2 for EA7. "
        "Use 'Static Text', 'Dynamic Text', or 'Static Bitmap' instead."
    ),
    "qrcode": (
        "'QR' (50155) is an EA9-only (v6.x) object and does not exist in C-more 2.78 SP2 for EA7. "
        "Use 'Static Text', 'Dynamic Text', or 'Static Bitmap' instead."
    ),
    "alarm_list": (
        "'Alarm List' (50182) is an EA9-only (v6.x) object and does not exist in C-more 2.78 SP2 for EA7. "
        "Use 'Alarm Message' (50181, embedded active/historical alarm viewer) or 'Alarm History' (50180, Call Alarm Screen button) instead."
    ),
    "alarmlist": (
        "'Alarm List' (50182) is an EA9-only (v6.x) object and does not exist in C-more 2.78 SP2 for EA7. "
        "Use 'Alarm Message' (50181, embedded active/historical alarm viewer) or 'Alarm History' (50180, Call Alarm Screen button) instead."
    ),
    "print_screen": (
        "'Print Screen' (50253) is a disabled unimplemented stub in C-more 2.78 SP2 (EA-PGM.exe has no EAPrintScreen.dll). "
        "Use an Event Manager 'ScreenCapture' action instead."
    ),
    "printscreen": (
        "'Print Screen' (50253) is a disabled unimplemented stub in C-more 2.78 SP2 (EA-PGM.exe has no EAPrintScreen.dll). "
        "Use an Event Manager 'ScreenCapture' action instead."
    ),
    "call_ladder": (
        "'Call Ladder' (50256) is a disabled unimplemented stub in C-more 2.78 SP2 (EA-PGM.exe has no EACallLadder.dll)."
    ),
    "callladder": (
        "'Call Ladder' (50256) is a disabled unimplemented stub in C-more 2.78 SP2 (EA-PGM.exe has no EACallLadder.dll)."
    ),
}

# =============================================================================
# Verified Win32 WM_COMMAND Menu IDs for EA-PGM.exe Ver 2.78 SP2 (Menu 129)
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
    "file.auto_save_and_backup": 40438,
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
    "view.toolbar.view": 40201,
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
    "tool.runtime_memory": 40443,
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
    # Database (Verified 2.78 SP2 IDs: 40397..40399!)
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
    "setup.panel_network": 40409,
    # Panel (Live HMI Panel Operations — safety-gated!)
    "panel.information": 40423,
    "panel.display_screen": 40235,
    "panel.reboot": 40236,
    "panel.adjust_clock": 40238,
    "panel.memory_clear": 40237,
    "panel.data_maintenance": 40240,
    "panel.update_firmware": 40244,
    # Window
    "window.cascade": 57650,
    "window.tile": 57651,
}

# Commands affecting a live physical C-more panel or reading/overwriting IDE state from a live panel (panel.information 40423 is read-only)
LIVE_PANEL_MUTATION_COMMANDS: set[str] = {
    "file.project_transfer",
    "file.read_from_panel",
    "panel.display_screen",
    "panel.reboot",
    "panel.adjust_clock",
    "panel.memory_clear",
    "panel.data_maintenance",
    "panel.update_firmware",
    "panel.change_ip_name",
    "panel.factory_reset",
    "panel.reset_web_server",
    "panel.web_server",
    "panel.ftp_server",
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

# =============================================================================
# Verified C-more v2.78 SP2 TfrmColor 128-Swatch Palette (16 cols x 8 rows, 0..127)
# CRITICAL: Keep EA7's row order (16=red, 24=yellow, 31=tan, 32=green, 40=cyan, 48=navy, 51=dos_blue)!
# =============================================================================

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
    "light_grey": 12,
    "light_gray": 12,
    "off_white": 14,
    "white": 15,
    "red": 16,
    "bright_red": 16,
    "orange": 20,
    "amber": 20,
    "yellow": 24,
    "bright_yellow": 24,
    "pale_yellow": 31,
    "tan": 31,
    "green": 32,
    "bright_green": 32,
    "cyan": 40,
    "aqua": 40,
    "teal": 42,
    "navy": 48,
    "dark_blue": 48,
    "dos_blue": 51,
    "blue": 51,
    "magenta": 56,
    "purple": 56,
    "maroon": 64,
    "dark_green": 80,
}

_SWATCH_RGB_ANCHORS: list[tuple[int, tuple[int, int, int]]] = [
    (0, (0, 0, 0)),
    (7, (128, 128, 128)),
    (10, (160, 160, 160)),
    (12, (198, 195, 198)),
    (14, (234, 234, 234)),
    (15, (255, 255, 255)),
    (16, (255, 0, 0)),
    (20, (255, 128, 0)),
    (24, (255, 255, 0)),
    (31, (248, 244, 168)),
    (32, (0, 243, 0)),
    (40, (0, 255, 255)),
    (48, (0, 0, 128)),
    (51, (0, 0, 170)),
    (56, (255, 0, 255)),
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
    """Search the 51 C-more v2.78 SP2 HMI object types by name, DLL, or category."""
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
# Note: 'Screen Selector' and 'Calendar' do NOT require a Tag Name; 'Line Trend Graph' accepts `pens` or `tag_name`.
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
}

_HMI_OBJECT_ALIASES: dict[str, str] = {
    "pushbutton": "Pushbutton",
    "push_button": "Pushbutton",
    "button": "Pushbutton",
    "indicatorlight": "Indicator Light",
    "indicator_light": "Indicator Light",
    "pilotlight": "Indicator Light",
    "pilot_light": "Indicator Light",
    "indicatorbutton": "Indicator Button",
    "indicator_button": "Indicator Button",
    "bitmapbutton": "Bitmap Button",
    "bitmap_button": "Bitmap Button",
    "radiobutton": "Radio Button",
    "radio_button": "Radio Button",
    "tristateswitch": "Tri-State Switch",
    "tri_state_switch": "Tri-State Switch",
    "stepswitch": "Step Switch",
    "step_switch": "Step Switch",
    "keybutton": "Key Button",
    "key_button": "Key Button",
    "numericentry": "Numeric Entry",
    "numeric_entry": "Numeric Entry",
    "numericdisplay": "Numeric Display",
    "numeric_display": "Numeric Display",
    "incdecvalue": "Increment/Decrement Value",
    "inc_dec_value": "Increment/Decrement Value",
    "increment_decrement_value": "Increment/Decrement Value",
    "incdechour": "Increment/Decrement Hour",
    "inc_dec_hour": "Increment/Decrement Hour",
    "statictext": "Static Text",
    "static_text": "Static Text",
    "dynamictext": "Dynamic Text",
    "dynamic_text": "Dynamic Text",
    "lookuptext": "Lookup Text",
    "lookup_text": "Lookup Text",
    "triggeredtext": "Triggered Text",
    "triggered_text": "Triggered Text",
    "imagetext": "Image Text",
    "image_text": "Image Text",
    "bitmaptext": "Image Text",
    "bitmap_text": "Image Text",
    "textentry": "Text Entry",
    "text_entry": "Text Entry",
    "screenchangepushbutton": "Screen Change Pushbutton",
    "screen_change_pushbutton": "Screen Change Pushbutton",
    "screenchangebutton": "Screen Change Pushbutton",
    "screen_change_button": "Screen Change Pushbutton",
    "changescreenpushbutton": "Screen Change Pushbutton",
    "change_screen_pushbutton": "Screen Change Pushbutton",
    "screenselector": "Screen Selector",
    "screen_selector": "Screen Selector",
    "showpopupwindow": "Show Popup Window",
    "show_popup_window": "Show Popup Window",
    "popupwindowframe": "Show Popup Window",
    "popup_window_frame": "Show Popup Window",
    "popupwindow": "Show Popup Window",
    "popup_window": "Show Popup Window",
    "multistateindicator": "Multi-State Indicator",
    "multi_state_indicator": "Multi-State Indicator",
    "multistatetextindicator": "Multi-State Indicator",
    "multi_state_text_indicator": "Multi-State Indicator",
    "barmeter": "Bar Meter",
    "bar_meter": "Bar Meter",
    "barcirclemeter": "Bar Meter",
    "bar_circle_meter": "Bar Meter",
    "analogmeter": "Analog Meter",
    "analog_meter": "Analog Meter",
    "linetrendgraph": "Line Trend Graph",
    "line_trend_graph": "Line Trend Graph",
    "pidbarmeter": "PID Bar Meter",
    "pid_bar_meter": "PID Bar Meter",
    "pidfaceplatebarmeter": "PID Bar Meter",
    "pid_faceplate_bar_meter": "PID Bar Meter",
    "pidtrendgraph": "PID Trend Graph",
    "pid_trend_graph": "PID Trend Graph",
    "pidfaceplatetrendgraph": "PID Trend Graph",
    "pid_faceplate_trend_graph": "PID Trend Graph",
    "alarmhistory": "Alarm History",
    "alarm_history": "Alarm History",
    "callalarmscreen": "Alarm History",
    "call_alarm_screen": "Alarm History",
    "alarmmessage": "Alarm Message",
    "alarm_message": "Alarm Message",
    "adjustcontrast": "Adjust Contrast",
    "adjust_contrast": "Adjust Contrast",
    "adjustdisplay": "Adjust Contrast",
    "adjust_display": "Adjust Contrast",
    "callrecipe": "Call Recipe",
    "call_recipe": "Call Recipe",
    "setlanguage": "Set Language",
    "set_language": "Set Language",
    "volumecontrol": "Volume Control",
    "volume_control": "Volume Control",
    "digitalclock": "Digital Clock",
    "digital_clock": "Digital Clock",
    "analogclock": "Analog Clock",
    "analog_clock": "Analog Clock",
    "calendar": "Calendar",
    "rect": "Rectangle",
}


def resolve_hmi_object_type(raw_type: Any, *, index: int | None = None) -> str:
    """Resolve and validate an HMI object_type against the 51 C-more v2.78 SP2 objects (fail-fast pre-GUI)."""
    prefix = f"Object[{index}]: " if index is not None else ""
    if raw_type is None or not str(raw_type).strip():
        raise ValueError(
            f"{prefix}Missing required 'object_type' (or alias 'type'). "
            f"Valid examples: 'Pushbutton', 'Numeric Entry', 'Numeric Display', 'Static Text', "
            f"'Dynamic Text', 'Indicator Light', 'Rectangle', 'Screen Change Pushbutton'."
        )
    s = str(raw_type).strip()
    norm = s.lower().replace("-", "_").replace(" ", "_")
    compact = norm.replace("_", "")

    if norm in _EA9_ONLY_HMI_OBJECTS:
        raise ValueError(f"{prefix}{_EA9_ONLY_HMI_OBJECTS[norm]}")
    if compact in _EA9_ONLY_HMI_OBJECTS:
        raise ValueError(f"{prefix}{_EA9_ONLY_HMI_OBJECTS[compact]}")

    # Exact case-insensitive match first
    for canonical in CMORE_HMI_OBJECTS:
        if canonical.lower() == s.lower():
            return canonical
    # Normalized alias lookup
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
        f"Call cmore_lookup_hmi_objects() to list all 51 supported C-more 2.78 SP2 object types."
    )
