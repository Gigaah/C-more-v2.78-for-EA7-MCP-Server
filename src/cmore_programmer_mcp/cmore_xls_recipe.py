"""Offline C-more v2.78 SP2 (EA7 Series) Binary .XLS (BIFF8), UTF-16 Recipe Sheet & PLC Tag Bridge Engines.

Every schema in this module was forensically verified against AutomationDirect C-more Programming Software
Ver 2.78 SP2 (`EA-PGM.exe` v2.78.2.0, `ImportExport.dll`, `Dialog2.dll`, `RecipeSheet.dll`, `ExportEventManager.ini`,
`ExportEventManagerSimple.ini`, `Driver\\DEVICE.INI`, and `L5KPreDefine.txt`):
  1. Event Manager Database `.XLS` (`sheet='EventMgr'`, BIFF8 OLE2 via 32-bit `Microsoft.Jet.OLEDB.4.0` + `xlwt`/`xlrd`):
     - `Simple(Alarm)` format (31 columns, `_DO NOT MODIFY THIS ROW_` + `'*'*256` on cols 14..30,
       EA7 `TfrmColor` swatch 16 = Red default, 3 trailing blank rows + `End Of Record (DO NOT MODIFY THIS ROW)`).
     - `All` multi-action format (23 columns `EventNo, EventType, EventName, Field1..Field20`, rows 1..3 trigger legend
       `EventTag`/`EventDate`/`EventScreen`, row 4 `_DO NOT MODIFY THIS ROW_` + `'*'*256`, rows 5..14 10-action legend
       `Alarm`, `Tag`, `TagCopy`, `Sound`, `ScreenCapture` [2 fields: `ScreenNumber`, `SaveFileName`], `Mail`, `FTP`,
       `Backlight`, `ScreenChange`, `MessageBox` — rejects EA9-only `Math` and `EventTagCombination` cleanly).
  2. Message Database `.XLS` (`sheet='Message'`, 19 columns `MsgID..String9`, row 1 sentinel `_DO NOT MODIFY THIS ROW_`).
  3. Address Book `.XLS` (`MailAddrBook` 4-col `(Mail)<stem>.XLS` & `FTPAddrBook` 8-col `(FTP)<stem>.XLS`).
  4. Multi-Language `Language Edit` `.XLS` (`sheet='Lang'`, 12 native C-more 2.78 columns `Key1..Key3, Language1..Language9`;
     also supports 13-col `Key4` files when present, updating in-place via 32-bit Jet OLEDB).
  5. Recipe Sheet Unicode `.CSV` (UTF-16LE with BOM `\\xff\\xfe`, tab-delimited `\\t`, `!TagName[:Type]` header row).
  6. CLICK (`107` Serial / `211` 1-origin Modbus TCP), Productivity Series (`212`/`201`), Modbus (`211`/`200`), and
     Allen-Bradley Studio 5000 / RSLogix 5000 `.L5K`/`.L5X`/Tag CSV (`409`/`405`/`406`) -> C-more 2.78 Tag CSV bridges.
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import xlrd
import xlwt

from .cmore_csv import CmoreTagRecord, generate_tag_csv, validate_tags
from .knowledge import EA9_ONLY_PROTOCOLS, resolve_cmore_color_index

# =============================================================================
# TagDataType Short Codes in Event Manager .XLS (Verified from ExportEventManager.ini)
# =============================================================================

CMORE_TO_EVENT_DTYPE: dict[str, str] = {
    "DISCRETE": "D",
    "D": "D",
    "BIT": "D",
    "BOOL": "D",
    "BCD_INT_16": "B16",
    "BCD16": "B16",
    "B16": "B16",
    "BCD_INT_32": "B32",
    "BCD32": "B32",
    "B32": "B32",
    "UNSIGNED_INT_16": "U16",
    "U16": "U16",
    "US16": "U16",
    "UNSIGNED_INT_32": "U32",
    "U32": "U32",
    "US32": "U32",
    "SIGNED_INT_16": "S16",
    "S16": "S16",
    "SIGNED_INT_32": "S32",
    "S32": "S32",
    "FLOATING_PT_32": "F32",
    "FLOAT_PT_32": "F32",
    "F32": "F32",
    "FLOAT": "F32",
    "REAL": "F32",
    "ASCII_STRING": "A",
    "STR": "A",
    "STRING": "A",
    "A": "A",
}

EVENT_TAG_WRITE_DATA_TYPE: dict[str, str] = {
    "D": "Discrete",
    "B16": "BCD",
    "B32": "BCD",
    "BCD16": "BCD",
    "BCD32": "BCD",
    "U16": "Unsigned Decimal",
    "U32": "Unsigned Decimal",
    "S16": "Signed Decimal",
    "S32": "Signed Decimal",
    "F32": "Floating Point",
    "A": "Ascii String",
    "STR": "Ascii String",
}

_EVENT_ALARM_STATE_ALIASES: dict[str, str] = {
    "ON": "ON",
    "1": "ON",
    "TRUE": "ON",
    "OFF": "OFF",
    "0": "OFF",
    "FALSE": "OFF",
    "OUTSIDE": "Outside",
    "OUT_OF_RANGE": "Outside",
    "OUTOFRANGE": "Outside",
    "RANGE": "Range",
    "IN_RANGE": "Range",
    "INRANGE": "Range",
    "BETWEEN": "Range",
    "WITHIN": "Range",
    "INSIDE": "Range",
    "=": "=",
    "==": "=",
    "EQ": "=",
    "<>": "<>",
    "!=": "<>",
    "NE": "<>",
    "<": "<",
    "LT": "<",
    ">": ">",
    "GT": ">",
    "<=": "<=",
    "LE": "<=",
    ">=": ">=",
    "GE": ">=",
}


def normalize_event_tag_dtype(raw: str | None) -> str:
    """Normalize a C-more or short data type name to C-more 2.78 EventMgr code ('D', 'U16', 'S16', 'U32', 'S32', 'F32', 'B16', 'B32', 'A')."""
    if not raw:
        return "D"
    key = str(raw).strip().upper().replace(" ", "_").replace("-", "_")
    return CMORE_TO_EVENT_DTYPE.get(key, str(raw).strip().upper())


def normalize_event_alarm_state(raw: str | None) -> str:
    """Normalize an Event Manager AlarmState to exact case-sensitive C-more 2.78 ImportExport.dll tokens ('ON', 'OFF', 'Outside', 'Range', '=', '<>', '<', '>', '<=', '>=')."""
    if not raw or not str(raw).strip():
        return "ON"
    s = str(raw).strip()
    key = s.upper().replace(" ", "_").replace("-", "_")
    return _EVENT_ALARM_STATE_ALIASES.get(key, s)


def _bool_str(val: Any, default: bool = False) -> str:
    if val is None:
        return "True" if default else "False"
    if isinstance(val, bool):
        return "True" if val else "False"
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return "True"
    if s in ("0", "false", "no", "off"):
        return "False"
    return "True" if default else "False"


def _as_bool(val: Any, default: bool = False) -> bool:
    return _bool_str(val, default=default) == "True"


_SYSWOW64_POWERSHELL = r"C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe"

_JET_WRITER_PS1 = r'''
param([string]$SpecJsonPath)
$ErrorActionPreference = 'Stop'
$raw = [System.IO.File]::ReadAllText($SpecJsonPath, [System.Text.Encoding]::UTF8)
$spec = ConvertFrom-Json $raw
$outPath = [string]$spec.output_path
if (Test-Path $outPath) { Remove-Item -Path $outPath -Force }
$cs = 'Provider=Microsoft.Jet.OLEDB.4.0;Data Source=' + $outPath + ';Extended Properties="Excel 8.0;HDR=YES;"'
$conn = New-Object System.Data.OleDb.OleDbConnection($cs)
$conn.Open()
try {
    $colDefs = New-Object System.Collections.Generic.List[string]
    $colNames = New-Object System.Collections.Generic.List[string]
    $paramHolders = New-Object System.Collections.Generic.List[string]
    foreach ($c in $spec.columns) {
        $cn = [string]$c.name
        $ct = [string]$c.sql_type
        $colDefs.Add("[$cn] $ct")
        $colNames.Add("[$cn]")
        $paramHolders.Add("?")
    }
    $tbl = [string]$spec.sheet_name
    $createCmd = $conn.CreateCommand()
    $createCmd.CommandText = "CREATE TABLE [$tbl] (" + ($colDefs -join ", ") + ")"
    [void]$createCmd.ExecuteNonQuery()

    $insertSql = "INSERT INTO [$tbl] (" + ($colNames -join ", ") + ") VALUES (" + ($paramHolders -join ", ") + ")"
    foreach ($row in $spec.rows) {
        $insCmd = $conn.CreateCommand()
        $insCmd.CommandText = $insertSql
        for ($i = 0; $i -lt $spec.columns.Count; $i++) {
            $val = $row[$i]
            $ct = [string]$spec.columns[$i].sql_type
            $p = $insCmd.CreateParameter()
            if ($null -eq $val -or ($ct -eq 'DOUBLE' -and [string]$val -eq '')) {
                $p.Value = [System.DBNull]::Value
            } elseif ($ct -eq 'BIT') {
                $p.DbType = [System.Data.DbType]::Boolean
                $p.Value = [bool]$val
            } elseif ($ct -eq 'DOUBLE') {
                $p.DbType = [System.Data.DbType]::Double
                $p.Value = [double]$val
            } else {
                $s = [string]$val
                if ($s -eq '') {
                    $p.Value = [System.DBNull]::Value
                } else {
                    $p.DbType = [System.Data.DbType]::String
                    $p.Value = $s
                }
            }
            [void]$insCmd.Parameters.Add($p)
        }
        [void]$insCmd.ExecuteNonQuery()
    }
} finally {
    $conn.Close()
}
'''


def _write_workbook_jet_or_xlwt(
    *,
    sheet_name: str,
    columns: list[tuple[str, str]],
    rows: list[list[Any]],
    output_path: Path,
) -> str:
    """Write a native C-more 2.78 BIFF8 `.XLS` using 32-bit `Microsoft.Jet.OLEDB.4.0` on Windows (with `xlwt` fallback)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32" and Path(_SYSWOW64_POWERSHELL).is_file():
        spec_payload = {
            "output_path": str(output_path),
            "sheet_name": sheet_name,
            "columns": [{"name": cn, "sql_type": st} for cn, st in columns],
            "rows": rows,
        }
        with tempfile.TemporaryDirectory(prefix="cmore_ea7_jet_") as tmp_d:
            td = Path(tmp_d)
            ps1_file = td / "write_jet.ps1"
            json_file = td / "spec.json"
            ps1_file.write_text(_JET_WRITER_PS1, encoding="utf-8")
            json_file.write_text(json.dumps(spec_payload), encoding="utf-8")
            proc = subprocess.run(
                [
                    _SYSWOW64_POWERSHELL,
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1_file),
                    str(json_file),
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if proc.returncode == 0 and output_path.is_file() and output_path.stat().st_size > 0:
                return "jet_oledb_4.0"

    wb = xlwt.Workbook()
    ws = wb.add_sheet(sheet_name)
    for c_idx, (cn, _) in enumerate(columns):
        ws.write(0, c_idx, cn)
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, val in enumerate(row):
            if val is not None and val != "":
                ws.write(r_idx, c_idx, val)
    wb.save(str(output_path))
    return "xlwt"


def _write_biff8_xls(
    output_path: str | Path,
    sheet_name: str,
    headers: list[str],
    rows: list[list[Any]],
) -> Path:
    """Convenience BIFF8 `.XLS` table writer taking a header list (defaulting each column to MEMO)."""
    out_p = Path(output_path)
    _write_workbook_jet_or_xlwt(
        sheet_name=sheet_name,
        columns=[(h, "MEMO") for h in headers],
        rows=rows,
        output_path=out_p,
    )
    return out_p


def _color_str(val: Any, default: int = 0) -> str:
    if val is None or str(val).strip() == "":
        return str(default)
    idx = resolve_cmore_color_index(val)
    return str(default if idx is None else idx)


# =============================================================================
# 1. Event Manager Database .XLS (C-more 2.78 SP2 Simple(Alarm) & All Formats)
#    Note: EA7 TfrmColor Red swatch = 16 (not 112!), 10 actions (no Math),
#    3 trigger types (EventTag, EventDate, EventScreen — no EventTagCombination),
#    and ScreenCapture has 2 fields (ScreenNumber, SaveFileName).
# =============================================================================

EVENT_SIMPLE_HEADERS: list[str] = [
    "EventNo",
    "EventName",
    "TagName",
    "TagDataType",
    "AlarmState",
    "LimitMin",
    "LimitMax",
    "Week",
    "StartTime",
    "EndTime",
    "AllDayEvent",
    "EveryHour",
    "EveryMin",
    "Valid",
    "Text1",
    "Text2",
    "Text3",
    "Text4",
    "Text5",
    "Text6",
    "Text7",
    "Text8",
    "Text9",
    "Log",
    "Confirmation",
    "AlarmSave",
    "AlarmDisplay",
    "AlarmTextColor",
    "AlarmBackColor",
    "AlarmTextBlink",
    "AlarmBackBlink",
]

# C-more 2.78 Event Manager All .XLS uses 26 columns (EventNo..WhenScreenIs + Field1..Field10), verified against live EA-PGM.exe 2.78 exports
EVENT_ALL_HEADERS: list[str] = [
    "EventNo",
    "EventType",
    "EventName",
    "TagName",
    "TagDataType",
    "AlarmState",
    "LimitMin",
    "LimitMax",
    "Week",
    "StartTime",
    "EndTime",
    "AllDayEvent",
    "EveryHour",
    "EveryMin",
    "ScreenNumber",
    "WhenScreenIs",
] + [f"Field{i}" for i in range(1, 11)]
EVENT_EOR_SENTINEL = "End Of Record (DO NOT MODIFY THIS ROW)"
EVENT_DO_NOT_MODIFY = "_DO NOT MODIFY THIS ROW_"
_STARS_256 = "*" * 256

_EVENT_ACTION_TYPE_ALIASES: dict[str, str] = {
    "alarm": "Alarm",
    "tag": "Tag",
    "tag_write": "Tag",
    "writetag": "Tag",
    "write_tag": "Tag",
    "tagcopy": "TagCopy",
    "tag_copy": "TagCopy",
    "copy_tag": "TagCopy",
    "sound": "Sound",
    "audio": "Sound",
    "beep": "Sound",
    "buzzer": "Sound",
    "screencapture": "ScreenCapture",
    "screen_capture": "ScreenCapture",
    "capture": "ScreenCapture",
    "mail": "Mail",
    "email": "Mail",
    "e_mail": "Mail",
    "ftp": "FTP",
    "backlight": "Backlight",
    "backlight_off": "Backlight",
    "backlightoff": "Backlight",
    "screenchange": "ScreenChange",
    "screen_change": "ScreenChange",
    "change_screen": "ScreenChange",
    "messagebox": "MessageBox",
    "message_box": "MessageBox",
    "popupmessage": "MessageBox",
    "popup_message": "MessageBox",
    "popup": "MessageBox",
}

VALID_EVENT_ACTION_TYPES: tuple[str, ...] = (
    "Alarm",
    "Tag",
    "TagCopy",
    "Sound",
    "ScreenCapture",
    "Mail",
    "FTP",
    "Backlight",
    "ScreenChange",
    "MessageBox",
)


def normalize_event_action_type(raw_action: Any) -> str:
    """Normalize and validate a C-more 2.78 SP2 Event Manager action_type across all 10 supported EA7 action types."""
    if raw_action is None or not str(raw_action).strip():
        return "Alarm"
    s = str(raw_action).strip()
    if s.lower() == "math":
        raise ValueError(
            "Event Manager action_type 'Math' is an EA9 v6.x-only action and does not exist in "
            "C-more 2.78 SP2 for EA7. Valid C-more 2.78 action types: "
            + ", ".join(VALID_EVENT_ACTION_TYPES)
            + "."
        )
    if s in VALID_EVENT_ACTION_TYPES:
        return s
    key = s.lower().replace("-", "_").replace(" ", "_")
    if key in _EVENT_ACTION_TYPE_ALIASES:
        return _EVENT_ACTION_TYPE_ALIASES[key]
    raise ValueError(
        f"Unrecognized C-more 2.78 Event Manager action_type {raw_action!r}. "
        f"Valid action_type values: {', '.join(VALID_EVENT_ACTION_TYPES)}."
    )


class _GridCollector:
    """In-memory 2D cell collector mirroring `ws.write(r, c, val)` for `_write_workbook_jet_or_xlwt`."""

    def __init__(self, ncols: int) -> None:
        self.ncols = ncols
        self._cells: dict[tuple[int, int], Any] = {}
        self.max_row = 0

    def write(self, r: int, c: int, val: Any) -> None:
        if c < self.ncols:
            self._cells[(r, c)] = val
            if r > self.max_row:
                self.max_row = r

    def to_data_rows(self) -> list[list[Any]]:
        rows: list[list[Any]] = []
        for r in range(1, self.max_row + 1):
            rows.append([self._cells.get((r, c), None) for c in range(self.ncols)])
        return rows


def _write_event_all_legend_rows_ea7(ws: _GridCollector) -> None:
    for c, h in enumerate(EVENT_ALL_HEADERS):
        ws.write(0, c, h)

    # Row 1: _DO NOT MODIFY THIS ROW_ + '*'*256 on cols 3..11 and 13..21 (exact C-more 2.78 SP2 layout)
    ws.write(1, 0, EVENT_DO_NOT_MODIFY)
    for c in list(range(3, 12)) + list(range(13, 22)):
        ws.write(1, c, _STARS_256)

    # Rows 2..11: 10 C-more 2.78 Action schema rows (matching live EA-PGM.exe 2.78 All export)
    action_legends: list[tuple[int, str, list[str]]] = [
        (
            2,
            "Alarm",
            [
                "Valid",
                "Text1",
                "Text2",
                "Text3",
                "Text4",
                "Text5",
                "Text6",
                "Text7",
                "Text8",
                "Text9",
                "Log",
                "Confirmation",
                "AlarmSave",
                "AlarmDisplay",
                "AlarmTextColor",
                "AlarmBackColor",
                "AlarmTextBlink",
                "AlarmBackBlink",
            ],
        ),
        (3, "Tag", ["Valid", "TagName", "TagDataType", "WriteState", "WriteValue", "DataType", "ByteSwap"]),
        (
            4,
            "TagCopy",
            ["Valid", "SrcTagName", "SrcTagDataType", "DstTagName", "DstTagDataType", "SrcByteSwap", "DstByteSwap"],
        ),
        (5, "Sound", ["Valid", "SoundFile", "SoundRepeat"]),
        (6, "ScreenCapture", ["Valid", "ScreenNumber", "SaveFileName"]),
        (
            7,
            "Mail",
            ["Valid", "SendAddress"]
            + [f"Title{i}" for i in range(1, 10)]
            + [f"Message{i}" for i in range(1, 10)]
            + ["AttachedFileInfo"],
        ),
        (8, "FTP", ["Valid", "SendAddress", "SendFileInfo"]),
        (9, "Backlight", ["Valid", "Backlight"]),
        (10, "ScreenChange", ["Valid", "ScreenChange"]),
        (
            11,
            "MessageBox",
            ["Valid", "Icon"] + [f"Title{i}" for i in range(1, 10)] + [f"Text{i}" for i in range(1, 10)],
        ),
    ]
    for r_idx, act_type, fields in action_legends:
        ws.write(r_idx, 1, act_type)
        for offset, fname in enumerate(fields, start=2):
            ws.write(r_idx, offset, fname)


def generate_event_xls(
    events: list[dict[str, Any]],
    output_path: str | Path,
    *,
    mode: str = "simple",
) -> dict[str, Any]:
    """Generate a C-more v2.78 SP2 binary `.XLS` Event Manager Database (`mode='simple'` or `mode='all'`)."""
    norm_mode = mode.strip().lower()
    if norm_mode not in ("simple", "all"):
        raise ValueError(f"mode must be 'simple' or 'all' (got {mode!r}).")

    out = Path(output_path)
    if out.suffix.lower() != ".xls":
        out = out.with_suffix(".XLS")
    out.parent.mkdir(parents=True, exist_ok=True)

    headers = EVENT_SIMPLE_HEADERS if norm_mode == "simple" else EVENT_ALL_HEADERS
    ws = _GridCollector(len(headers))
    # EA7 Red swatch index in TfrmColor is 16 (white=15, black=0, silver=12)
    ea7_default_alarm_bg = 16

    if norm_mode == "simple":
        for c, h in enumerate(EVENT_SIMPLE_HEADERS):
            ws.write(0, c, h)
        ws.write(1, 0, EVENT_DO_NOT_MODIFY)
        for c in range(14, 31):
            ws.write(1, c, _STARS_256)

        row_cursor = 2
        for idx, ev in enumerate(events, start=1):
            ev_no = str(ev.get("event_no", ev.get("EventNo", idx)))
            ev_name = str(ev.get("event_name", ev.get("EventName", ev.get("name", ev.get("Name", f"Alarm_{idx}")))))
            tag_name = str(
                ev.get("tag_name", ev.get("TagName", ev.get("trigger_tag", ev.get("tag", ""))))
            )
            if not (ev.get("week") or ev.get("Week")) and not tag_name.strip():
                raise ValueError(
                    f"Event[{idx}] ({ev_name!r}): Simple(Alarm) event requires 'tag_name' (or alias 'trigger_tag'/'tag') or a scheduled 'week'."
                )
            dtype = normalize_event_tag_dtype(ev.get("tag_data_type", ev.get("TagDataType", ev.get("data_type", "D"))))
            alarm_state = normalize_event_alarm_state(ev.get("alarm_state", ev.get("AlarmState", ev.get("state", "ON"))))
            limit_min = str(ev.get("limit_min", ev.get("LimitMin", "0")))
            limit_max = str(ev.get("limit_max", ev.get("LimitMax", "0")))

            txt1 = str(
                ev.get(
                    "alarm_text",
                    ev.get(
                        "alarm_message",
                        ev.get("message", ev.get("text", ev.get("Text1", ev.get("message_text", ev_name)))),
                    ),
                )
            )
            ws.write(row_cursor, 0, ev_no)
            ws.write(row_cursor, 1, ev_name)
            if tag_name:
                ws.write(row_cursor, 2, tag_name)
                ws.write(row_cursor, 3, dtype)
                ws.write(row_cursor, 4, alarm_state)
                ws.write(row_cursor, 5, limit_min)
                ws.write(row_cursor, 6, limit_max)
            if ev.get("week") or ev.get("Week"):
                ws.write(row_cursor, 7, str(ev.get("week", ev.get("Week", ""))))
                ws.write(row_cursor, 8, str(ev.get("start_time", ev.get("StartTime", "0:00"))))
                ws.write(row_cursor, 9, str(ev.get("end_time", ev.get("EndTime", "23:59"))))
                ws.write(row_cursor, 10, _bool_str(ev.get("all_day_event", ev.get("AllDayEvent")), False))
                ws.write(row_cursor, 11, str(ev.get("every_hour", ev.get("EveryHour", "0"))))
                ws.write(row_cursor, 12, str(ev.get("every_min", ev.get("EveryMin", "5"))))

            ws.write(row_cursor, 13, _bool_str(ev.get("valid", ev.get("Valid")), True))
            ws.write(row_cursor, 14, txt1)
            for lang_i in range(2, 10):
                t_val = ev.get(f"text{lang_i}", ev.get(f"Text{lang_i}"))
                if t_val:
                    ws.write(row_cursor, 13 + lang_i, str(t_val))
            ws.write(row_cursor, 23, _bool_str(ev.get("log", ev.get("Log", ev.get("log_enabled"))), True))
            ws.write(row_cursor, 24, _bool_str(ev.get("confirmation", ev.get("Confirmation")), False))
            ws.write(row_cursor, 25, _bool_str(ev.get("alarm_save", ev.get("AlarmSave")), False))
            ws.write(row_cursor, 26, _bool_str(ev.get("alarm_display", ev.get("AlarmDisplay")), True))
            ws.write(row_cursor, 27, _color_str(ev.get("text_color", ev.get("AlarmTextColor")), 0))
            ws.write(row_cursor, 28, _color_str(ev.get("back_color", ev.get("AlarmBackColor")), ea7_default_alarm_bg))
            ws.write(row_cursor, 29, _bool_str(ev.get("text_blink", ev.get("AlarmTextBlink")), False))
            ws.write(row_cursor, 30, _bool_str(ev.get("back_blink", ev.get("AlarmBackBlink")), False))
            row_cursor += 1

        ws.write(row_cursor + 3, 0, EVENT_EOR_SENTINEL)
    else:
        _write_event_all_legend_rows_ea7(ws)
        row_cursor = 12
        for idx, ev in enumerate(events, start=1):
            ev_num = int(ev.get("event_no", ev.get("EventNo", idx)))
            ev_type = str(ev.get("event_type", ev.get("EventType", "EventTag")))
            if ev_type == "EventTagCombination":
                raise ValueError(
                    "EventType 'EventTagCombination' (multi-tag AND/OR trigger) is an EA9 v6.x-only feature "
                    "and is not supported in C-more 2.78 SP2 for EA7. Valid event_type values: 'EventTag', 'EventDate', 'EventScreen'."
                )
            ev_name = str(ev.get("event_name", ev.get("EventName", ev.get("name", ev.get("Name", f"Event_{ev_num}")))))

            ws.write(row_cursor, 0, f"{ev_num}-00")
            ws.write(row_cursor, 1, ev_type)
            ws.write(row_cursor, 2, ev_name)

            if ev_type == "EventScreen":
                ws.write(row_cursor, 14, str(ev.get("screen_number", ev.get("ScreenNumber", 1))))
                ws.write(row_cursor, 15, str(ev.get("when_screen_is", ev.get("WhenScreenIs", "Opened"))))
            elif ev_type == "EventDate":
                ws.write(
                    row_cursor,
                    8,
                    str(ev.get("week", ev.get("Week", "SUN,MON,TUE,WED,THU,FRI,SAT"))),
                )
                ws.write(row_cursor, 9, str(ev.get("start_time", ev.get("StartTime", "0:00"))))
                ws.write(row_cursor, 10, str(ev.get("end_time", ev.get("EndTime", "23:59"))))
                ws.write(row_cursor, 11, _bool_str(ev.get("all_day_event", ev.get("AllDayEvent")), True))
                ws.write(row_cursor, 12, str(ev.get("every_hour", ev.get("EveryHour", 0))))
                ws.write(row_cursor, 13, str(ev.get("every_min", ev.get("EveryMin", 5))))
            else:
                ev_tag = str(
                    ev.get("tag_name", ev.get("TagName", ev.get("trigger_tag", ev.get("tag", "SYS BIT ON"))))
                )
                ws.write(row_cursor, 3, ev_tag)
                ws.write(
                    row_cursor,
                    4,
                    normalize_event_tag_dtype(ev.get("tag_data_type", ev.get("TagDataType", ev.get("data_type", "D")))),
                )
                ws.write(row_cursor, 5, normalize_event_alarm_state(ev.get("alarm_state", ev.get("AlarmState", "ON"))))
                ws.write(row_cursor, 6, str(ev.get("limit_min", ev.get("LimitMin", "0"))))
                ws.write(row_cursor, 7, str(ev.get("limit_max", ev.get("LimitMax", "0"))))
            row_cursor += 1

            actions = list(ev.get("actions") or [])
            if not actions and any(ev.get(k) for k in ("alarm_text", "alarm_message", "message", "text", "Text1")):
                actions = [
                    {
                        "action_type": "Alarm",
                        "text": ev.get(
                            "alarm_text",
                            ev.get("alarm_message", ev.get("message", ev.get("text", ev.get("Text1", ev_name)))),
                        ),
                        "log": ev.get("log", True),
                        "confirmation": ev.get("confirmation", False),
                        "text_color": ev.get("text_color", 0),
                        "back_color": ev.get("back_color", ea7_default_alarm_bg),
                        "text_blink": ev.get("text_blink", False),
                        "back_blink": ev.get("back_blink", False),
                    }
                ]

            for act_idx, act in enumerate(actions, start=1):
                atype = normalize_event_action_type(act.get("action_type", act.get("type", "Alarm")))
                ws.write(row_cursor, 0, f"{ev_num}-{act_idx:02d}")
                ws.write(row_cursor, 1, atype)
                ws.write(row_cursor, 2, _bool_str(act.get("valid", True), True))

                if atype == "Alarm":
                    ws.write(
                        row_cursor,
                        3,
                        str(
                            act.get(
                                "text",
                                act.get("alarm_text", act.get("alarm_message", act.get("message", act.get("Text1", ev_name)))),
                            )
                        ),
                    )
                    for li in range(2, 10):
                        tv = act.get(f"text{li}", act.get(f"Text{li}"))
                        if tv:
                            ws.write(row_cursor, 2 + li, str(tv))
                    ws.write(row_cursor, 12, _bool_str(act.get("log", True), True))
                    ws.write(row_cursor, 13, _bool_str(act.get("confirmation", False), False))
                    ws.write(row_cursor, 14, _bool_str(act.get("alarm_save", False), False))
                    ws.write(row_cursor, 15, _bool_str(act.get("alarm_display", True), True))
                    ws.write(row_cursor, 16, _color_str(act.get("text_color"), 0))
                    ws.write(row_cursor, 17, _color_str(act.get("back_color"), ea7_default_alarm_bg))
                    ws.write(row_cursor, 18, _bool_str(act.get("text_blink", False), False))
                    ws.write(row_cursor, 19, _bool_str(act.get("back_blink", False), False))
                elif atype == "Tag":
                    tdt = normalize_event_tag_dtype(act.get("tag_data_type", act.get("data_type", "D")))
                    ws.write(row_cursor, 3, str(act.get("tag_name", act.get("tag", "SYS CF1 EJECT"))))
                    ws.write(row_cursor, 4, tdt)
                    ws.write(row_cursor, 5, str(act.get("write_state", "ON")).upper())
                    ws.write(row_cursor, 6, str(act.get("write_value", act.get("value", "0"))))
                    ws.write(
                        row_cursor,
                        7,
                        str(act.get("format_type", EVENT_TAG_WRITE_DATA_TYPE.get(tdt, "Discrete"))),
                    )
                    ws.write(row_cursor, 8, _bool_str(act.get("byte_swap", False), False))
                elif atype == "TagCopy":
                    ws.write(row_cursor, 3, str(act.get("src_tag_name", act.get("source_tag", ""))))
                    ws.write(row_cursor, 4, normalize_event_tag_dtype(act.get("src_tag_data_type", "U16")))
                    ws.write(row_cursor, 5, str(act.get("dst_tag_name", act.get("dest_tag", ""))))
                    ws.write(row_cursor, 6, normalize_event_tag_dtype(act.get("dst_tag_data_type", "U16")))
                    ws.write(row_cursor, 7, _bool_str(act.get("src_byte_swap", False), False))
                    ws.write(row_cursor, 8, _bool_str(act.get("dst_byte_swap", False), False))
                elif atype == "Sound":
                    ws.write(row_cursor, 3, str(act.get("sound_file", "")))
                    ws.write(row_cursor, 4, str(act.get("sound_repeat", act.get("repeat", 1))))
                elif atype == "ScreenCapture":
                    # Verified ExportEventManager.ini [ScreenCapture]: Valid, ScreenNumber, SaveFileName (no CaptureQuality!)
                    ws.write(row_cursor, 3, str(act.get("screen_number", 1)))
                    ws.write(row_cursor, 4, str(act.get("save_file_name", "FileName.jpg")))
                elif atype == "ScreenChange":
                    ws.write(row_cursor, 3, str(act.get("screen_change", act.get("screen_number", "Power Up Screen"))))
                elif atype == "Backlight":
                    act_raw = str(act.get("action_type", "")).lower()
                    default_bl = "OFF" if "off" in act_raw else "ON"
                    ws.write(row_cursor, 3, str(act.get("backlight", default_bl)).upper())
                elif atype == "MessageBox":
                    ws.write(row_cursor, 3, str(act.get("icon", "INFORMATION")).upper())
                    ws.write(row_cursor, 4, str(act.get("title", act.get("title1", "Notice"))))
                    ws.write(row_cursor, 13, str(act.get("text", act.get("text1", ""))))
                elif atype == "Mail":
                    ws.write(row_cursor, 3, str(act.get("send_address", "No.1")))
                    ws.write(row_cursor, 4, str(act.get("subject", act.get("title1", ""))))
                    ws.write(row_cursor, 13, str(act.get("message", act.get("message1", ""))))
                    ws.write(row_cursor, 22, str(act.get("attached_file_info", "")))
                elif atype == "FTP":
                    ws.write(row_cursor, 3, str(act.get("send_address", "No.1")))
                    ws.write(row_cursor, 4, str(act.get("send_file_info", "Log Message of Message Database")))

                row_cursor += 1

        ws.write(row_cursor + 3, 0, EVENT_EOR_SENTINEL)

    engine = _write_workbook_jet_or_xlwt(
        sheet_name="EventMgr",
        columns=[(h, "MEMO") for h in headers],
        rows=ws.to_data_rows(),
        output_path=out,
    )
    return {
        "ok": True,
        "mode": norm_mode,
        "engine": engine,
        "event_count": len(events),
        "output_path": str(out),
        "size_bytes": out.stat().st_size,
    }


def parse_event_xls(xls_path: str | Path) -> dict[str, Any]:
    """Parse a C-more v2.78 SP2 Event Manager `.XLS` file (auto-detecting `Simple(Alarm)` vs `All` format)."""
    p = Path(xls_path)
    if not p.is_file():
        raise FileNotFoundError(f"Event Manager .XLS file not found: {xls_path}")

    book = xlrd.open_workbook(str(p), logfile=io.StringIO())
    sheet = book.sheet_by_name("EventMgr") if "EventMgr" in book.sheet_names() else book.sheet_by_index(0)
    headers = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
    is_all = len(headers) >= 3 and headers[1] == "EventType"

    events: list[dict[str, Any]] = []
    if not is_all:
        for r in range(2, sheet.nrows):
            ev_no = str(sheet.cell_value(r, 0)).strip()
            if not ev_no or ev_no.startswith(EVENT_DO_NOT_MODIFY) or ev_no.startswith("End Of Record"):
                continue
            row_vals = {
                headers[c]: str(sheet.cell_value(r, c))
                for c in range(min(len(headers), sheet.ncols))
                if str(sheet.cell_value(r, c)) != ""
            }
            events.append(
                {
                    "event_no": ev_no,
                    "event_name": row_vals.get("EventName", ""),
                    "tag_name": row_vals.get("TagName", ""),
                    "tag_data_type": row_vals.get("TagDataType", ""),
                    "alarm_state": row_vals.get("AlarmState", ""),
                    "limit_min": row_vals.get("LimitMin", "0"),
                    "limit_max": row_vals.get("LimitMax", "0"),
                    "valid": _as_bool(row_vals.get("Valid", "True"), True),
                    "alarm_text": row_vals.get("Text1", ""),
                    "log": _as_bool(row_vals.get("Log", "True"), True),
                    "confirmation": _as_bool(row_vals.get("Confirmation", "False"), False),
                    "text_color": int(float(row_vals.get("AlarmTextColor", "0") or 0)),
                    "back_color": int(float(row_vals.get("AlarmBackColor", "0") or 0)),
                    "raw": row_vals,
                }
            )
    else:
        current_ev: dict[str, Any] | None = None
        for r in range(1, sheet.nrows):
            c0 = str(sheet.cell_value(r, 0)).strip()
            if not c0 or c0.startswith(EVENT_DO_NOT_MODIFY) or c0.startswith("End Of Record"):
                continue
            if not re.match(r"^\d+-\d+$", c0):
                continue
            c1 = str(sheet.cell_value(r, 1)).strip()
            if c0.endswith("-00"):
                if current_ev is not None:
                    events.append(current_ev)
                ev_num_str = c0.split("-", 1)[0]
                current_ev = {
                    "event_no": int(ev_num_str) if ev_num_str.isdigit() else ev_num_str,
                    "event_type": c1,
                    "event_name": str(sheet.cell_value(r, 2)),
                    "actions": [],
                }
                if c1 == "EventTag":
                    current_ev["tag_name"] = str(sheet.cell_value(r, 3))
                    current_ev["tag_data_type"] = str(sheet.cell_value(r, 4))
                    current_ev["alarm_state"] = str(sheet.cell_value(r, 5))
                    current_ev["limit_min"] = str(sheet.cell_value(r, 6))
                    current_ev["limit_max"] = str(sheet.cell_value(r, 7))
                elif c1 == "EventScreen":
                    current_ev["screen_number"] = str(sheet.cell_value(r, 14))
                    current_ev["when_screen_is"] = str(sheet.cell_value(r, 15))
                elif c1 == "EventDate":
                    current_ev["week"] = str(sheet.cell_value(r, 8))
                    current_ev["start_time"] = str(sheet.cell_value(r, 9)).strip()
                    current_ev["end_time"] = str(sheet.cell_value(r, 10)).strip()
            elif current_ev is not None:
                fields = [str(sheet.cell_value(r, c)) for c in range(3, sheet.ncols)]
                act_rec: dict[str, Any] = {
                    "step": c0,
                    "action_type": c1,
                    "valid": _as_bool(sheet.cell_value(r, 2), True),
                }
                if c1 == "Alarm":
                    act_rec["text"] = fields[0] if len(fields) > 0 else ""
                    act_rec["log"] = _as_bool(fields[9] if len(fields) > 9 else "True", True)
                    act_rec["confirmation"] = _as_bool(fields[10] if len(fields) > 10 else "False", False)
                elif c1 == "Tag":
                    act_rec["tag_name"] = fields[0] if len(fields) > 0 else ""
                    act_rec["tag_data_type"] = fields[1] if len(fields) > 1 else ""
                    act_rec["write_state"] = fields[2] if len(fields) > 2 else ""
                    act_rec["write_value"] = fields[3] if len(fields) > 3 else ""
                elif c1 == "ScreenChange":
                    act_rec["screen_change"] = fields[0] if len(fields) > 0 else ""
                elif c1 == "Sound":
                    act_rec["sound_file"] = fields[0] if len(fields) > 0 else ""
                    act_rec["sound_repeat"] = fields[1] if len(fields) > 1 else "1"
                elif c1 == "ScreenCapture":
                    act_rec["screen_number"] = fields[0] if len(fields) > 0 else ""
                    act_rec["save_file_name"] = fields[1] if len(fields) > 1 else ""
                elif c1 == "Backlight":
                    act_rec["backlight"] = fields[0] if len(fields) > 0 else ""
                elif c1 == "MessageBox":
                    act_rec["icon"] = fields[0] if len(fields) > 0 else ""
                    act_rec["title"] = fields[1] if len(fields) > 1 else ""
                    act_rec["text"] = fields[10] if len(fields) > 10 else ""
                else:
                    act_rec["fields"] = [f for f in fields if f != ""]
                current_ev["actions"].append(act_rec)
        if current_ev is not None:
            events.append(current_ev)

    return {
        "ok": True,
        "mode": "all" if is_all else "simple",
        "sheet_name": sheet.name,
        "count": len(events),
        "events": events,
    }


# =============================================================================
# 2. Message Database .XLS (`sheet='Message'`, 19 Columns — Verified ImportExport.dll)
# =============================================================================

MESSAGE_XLS_HEADERS: list[str] = [
    "MsgID",
    "TextForeColor",
    "TextForeBlink",
    "TextBackColor",
    "TextBackBlink",
    "TextSize",
    "Log",
    "Sound",
    "SoundFile",
    "SoundRepeat",
    "String1",
    "String2",
    "String3",
    "String4",
    "String5",
    "String6",
    "String7",
    "String8",
    "String9",
]


def generate_message_xls(
    messages: list[dict[str, Any]],
    output_path: str | Path,
) -> dict[str, Any]:
    """Generate a C-more v2.78 SP2 binary `.XLS` Message Database (`sheet='Message'`)."""
    out = Path(output_path)
    if out.suffix.lower() != ".xls":
        out = out.with_suffix(".XLS")
    out.parent.mkdir(parents=True, exist_ok=True)

    ws = _GridCollector(len(MESSAGE_XLS_HEADERS))
    for c, h in enumerate(MESSAGE_XLS_HEADERS):
        ws.write(0, c, h)

    for bcol in (2, 4, 6, 7):
        ws.write(1, bcol, False)
    ws.write(1, 10, EVENT_DO_NOT_MODIFY + ("*" * (256 - len(EVENT_DO_NOT_MODIFY))))
    for scol in range(11, 19):
        ws.write(1, scol, _STARS_256)

    for idx, msg in enumerate(messages, start=1):
        r = idx + 1
        msg_id = int(
            msg.get(
                "msg_id",
                msg.get("MsgID", msg.get("message_number", msg.get("number", msg.get("id", idx)))),
            )
        )
        fore_col = int(_color_str(msg.get("text_color", msg.get("TextForeColor")), 0))
        back_col = int(_color_str(msg.get("back_color", msg.get("TextBackColor")), 15))
        fore_blink = _as_bool(msg.get("text_blink", msg.get("TextForeBlink")), False)
        back_blink = _as_bool(msg.get("back_blink", msg.get("TextBackBlink")), False)
        text_size = int(msg.get("font_size", msg.get("text_size", msg.get("TextSize", 12))))
        log_flag = _as_bool(msg.get("log", msg.get("Log")), False)
        snd_flag = _as_bool(msg.get("sound", msg.get("Sound")), False)
        snd_file = str(msg.get("sound_file", msg.get("SoundFile", "")))
        snd_rep = int(msg.get("sound_repeat", msg.get("SoundRepeat", 1 if snd_flag else 0)))
        str1 = str(
            msg.get(
                "text",
                msg.get("message_text", msg.get("String1", msg.get("message", ""))),
            )
        )

        ws.write(r, 0, msg_id)
        ws.write(r, 1, fore_col)
        ws.write(r, 2, fore_blink)
        ws.write(r, 3, back_col)
        ws.write(r, 4, back_blink)
        ws.write(r, 5, text_size)
        ws.write(r, 6, log_flag)
        ws.write(r, 7, snd_flag)
        ws.write(r, 8, snd_file)
        ws.write(r, 9, snd_rep if (snd_flag or snd_file) else 0)
        ws.write(r, 10, str1)
        for li in range(2, 10):
            s_val = msg.get(f"string{li}", msg.get(f"String{li}", msg.get(f"language{li}", "")))
            if s_val:
                ws.write(r, 9 + li, str(s_val))

    msg_col_types = [
        ("MsgID", "DOUBLE"),
        ("TextForeColor", "DOUBLE"),
        ("TextForeBlink", "BIT"),
        ("TextBackColor", "DOUBLE"),
        ("TextBackBlink", "BIT"),
        ("TextSize", "DOUBLE"),
        ("Log", "BIT"),
        ("Sound", "BIT"),
        ("SoundFile", "MEMO"),
        ("SoundRepeat", "DOUBLE"),
    ] + [(f"String{i}", "MEMO") for i in range(1, 10)]
    engine = _write_workbook_jet_or_xlwt(
        sheet_name="Message",
        columns=msg_col_types,
        rows=ws.to_data_rows(),
        output_path=out,
    )
    return {
        "ok": True,
        "engine": engine,
        "count": len(messages),
        "output_path": str(out),
        "size_bytes": out.stat().st_size,
    }


def parse_message_xls(xls_path: str | Path) -> dict[str, Any]:
    """Parse a C-more v2.78 SP2 Message Database `.XLS` file (`sheet='Message'`)."""
    p = Path(xls_path)
    if not p.is_file():
        raise FileNotFoundError(f"Message Database .XLS file not found: {xls_path}")

    book = xlrd.open_workbook(str(p), logfile=io.StringIO())
    sheet = book.sheet_by_name("Message") if "Message" in book.sheet_names() else book.sheet_by_index(0)
    messages: list[dict[str, Any]] = []
    for r in range(2, sheet.nrows):
        raw_id = sheet.cell_value(r, 0)
        if raw_id == "" or str(raw_id).startswith(EVENT_DO_NOT_MODIFY):
            continue
        msg_id = int(float(raw_id))
        s1 = str(sheet.cell_value(r, 10)) if sheet.ncols > 10 else ""
        if s1.startswith(EVENT_DO_NOT_MODIFY):
            continue
        langs = {
            f"String{li}": str(sheet.cell_value(r, 9 + li))
            for li in range(2, 10)
            if (9 + li) < sheet.ncols and str(sheet.cell_value(r, 9 + li)) != ""
        }
        messages.append(
            {
                "msg_id": msg_id,
                "text": s1,
                "text_color": int(float(sheet.cell_value(r, 1) or 0)),
                "text_blink": bool(sheet.cell_value(r, 2)),
                "back_color": int(float(sheet.cell_value(r, 3) or 0)),
                "back_blink": bool(sheet.cell_value(r, 4)),
                "font_size": int(float(sheet.cell_value(r, 5) or 12)),
                "log": bool(sheet.cell_value(r, 6)),
                "sound": bool(sheet.cell_value(r, 7)),
                "sound_file": str(sheet.cell_value(r, 8)),
                "sound_repeat": int(float(sheet.cell_value(r, 9) or 0)),
                **langs,
            }
        )
    return {"ok": True, "sheet_name": sheet.name, "count": len(messages), "messages": messages}


# =============================================================================
# 3. Address Book (`MailAddrBook` & `FTPAddrBook`) & Language Edit (`Lang`) .XLS
# =============================================================================

MAIL_ADDR_HEADERS = ["MailAddrID", "Name", "MailAddress", "Language"]
FTP_ADDR_HEADERS = ["FTPAddrID", "ServerName", "ServerAddress", "Path", "PASV", "Anonymous", "ID", "Password"]


def generate_address_book_xls(
    entries: list[dict[str, Any]],
    output_path: str | Path,
    *,
    book_type: str = "mail",
) -> dict[str, Any]:
    """Generate a C-more v2.78 SP2 Address Book `.XLS` (`book_type='mail'` -> `MailAddrBook` or `'ftp'` -> `FTPAddrBook`)."""
    btype = book_type.strip().lower()
    if btype not in ("mail", "ftp"):
        raise ValueError(f"book_type must be 'mail' or 'ftp' (got {book_type!r}).")

    out = Path(output_path)
    if out.suffix.lower() != ".xls":
        out = out.with_suffix(".XLS")
    out.parent.mkdir(parents=True, exist_ok=True)

    if btype == "mail":
        sheet_nm = "MailAddrBook"
        cols = [("MailAddrID", "DOUBLE"), ("Name", "MEMO"), ("MailAddress", "MEMO"), ("Language", "DOUBLE")]
        ws = _GridCollector(len(cols))
        for idx, item in enumerate(entries, start=1):
            raw_id = item.get("MailAddrID", item.get("mail_addr_id", item.get("id", idx)))
            try:
                mail_id = int(raw_id)
            except (TypeError, ValueError):
                mail_id = idx
            mail_addr = str(
                item.get(
                    "mail_address",
                    item.get(
                        "email",
                        item.get(
                            "mail",
                            item.get("to", item.get("recipient", item.get("address", item.get("MailAddress", "")))),
                        ),
                    ),
                )
            ).strip()
            if not mail_addr:
                raise ValueError(
                    f"MailAddrBook entry[{idx}] requires a non-empty 'mail_address' (or alias 'email'/'address'/'to'). Got keys: {sorted(item.keys())}"
                )
            ws.write(idx, 0, mail_id)
            ws.write(idx, 1, str(item.get("name", item.get("Name", f"Contact{idx}"))))
            ws.write(idx, 2, mail_addr)
            ws.write(idx, 3, int(item.get("language", item.get("Language", 0))))
    else:
        sheet_nm = "FTPAddrBook"
        cols = [
            ("FTPAddrID", "DOUBLE"),
            ("ServerName", "MEMO"),
            ("ServerAddress", "MEMO"),
            ("Path", "MEMO"),
            ("PASV", "BIT"),
            ("Anonymous", "BIT"),
            ("ID", "MEMO"),
            ("Password", "MEMO"),
        ]
        ws = _GridCollector(len(cols))
        for idx, item in enumerate(entries, start=1):
            raw_ftp_id = item.get("FTPAddrID", item.get("ftp_addr_id"))
            raw_generic_id = item.get("id")
            ftp_id = idx
            inferred_user_from_id: str | None = None
            if raw_ftp_id is not None:
                try:
                    ftp_id = int(raw_ftp_id)
                except (TypeError, ValueError):
                    ftp_id = idx
            elif raw_generic_id is not None:
                if isinstance(raw_generic_id, (int, float)) or str(raw_generic_id).strip().isdigit():
                    ftp_id = int(raw_generic_id)
                else:
                    inferred_user_from_id = str(raw_generic_id)

            ftp_user = item.get("username", item.get("user", item.get("ID", inferred_user_from_id or "")))
            srv_addr = str(
                item.get(
                    "server_address",
                    item.get(
                        "ip_address",
                        item.get(
                            "ip",
                            item.get(
                                "server_ip",
                                item.get("hostname", item.get("host", item.get("address", item.get("ServerAddress", "")))),
                            ),
                        ),
                    ),
                )
            ).strip()
            if not srv_addr:
                raise ValueError(
                    f"FTPAddrBook entry[{idx}] requires a non-empty 'server_address' (or alias 'ip_address'/'ip'/'host'/'address'). Got keys: {sorted(item.keys())}"
                )
            ftp_path = str(
                item.get(
                    "path",
                    item.get(
                        "Path",
                        item.get("folder", item.get("remote_path", item.get("directory", item.get("dir", "/")))),
                    ),
                )
            )
            ws.write(idx, 0, ftp_id)
            ws.write(idx, 1, str(item.get("server_name", item.get("name", item.get("ServerName", f"FTPServer{idx}")))))
            ws.write(idx, 2, srv_addr)
            ws.write(idx, 3, ftp_path)
            ws.write(idx, 4, _as_bool(item.get("pasv", item.get("PASV", True)), True))
            ws.write(idx, 5, _as_bool(item.get("anonymous", item.get("Anonymous", False)), False))
            ws.write(idx, 6, str(ftp_user))
            ws.write(idx, 7, str(item.get("password", item.get("Password", ""))))

    engine = _write_workbook_jet_or_xlwt(
        sheet_name=sheet_nm,
        columns=cols,
        rows=ws.to_data_rows(),
        output_path=out,
    )
    return {"ok": True, "engine": engine, "book_type": btype, "count": len(entries), "output_path": str(out)}


def parse_address_book_xls(xls_path: str | Path) -> dict[str, Any]:
    """Parse a C-more MailAddrBook or FTPAddrBook `.XLS` file."""
    p = Path(xls_path)
    if not p.is_file():
        raise FileNotFoundError(f"Address Book .XLS file not found: {xls_path}")
    book = xlrd.open_workbook(str(p), logfile=io.StringIO())
    sheet = book.sheet_by_index(0)
    headers = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
    rows: list[dict[str, Any]] = []
    for r in range(1, sheet.nrows):
        if str(sheet.cell_value(r, 0)).strip() == "":
            continue
        rec = {headers[c]: sheet.cell_value(r, c) for c in range(min(len(headers), sheet.ncols))}
        rows.append(rec)
    return {
        "ok": True,
        "sheet_name": sheet.name,
        "book_type": "ftp" if "FTP" in sheet.name.upper() else "mail",
        "count": len(rows),
        "entries": rows,
    }


def parse_language_xls(xls_path: str | Path) -> dict[str, Any]:
    """Parse a C-more v2.78 SP2 `Language Edit` `.XLS` file (`sheet='Lang'`, 12 cols `Key1..Key3, Language1..9`, or 13 cols with `Key4`)."""
    p = Path(xls_path)
    if not p.is_file():
        raise FileNotFoundError(f"Language Edit .XLS file not found: {xls_path}")
    book = xlrd.open_workbook(str(p), logfile=io.StringIO())
    sheet = book.sheet_by_name("Lang") if "Lang" in book.sheet_names() else book.sheet_by_index(0)
    headers = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
    records: list[dict[str, Any]] = []
    for r in range(1, sheet.nrows):
        k1 = str(sheet.cell_value(r, 0))
        if k1.startswith(EVENT_DO_NOT_MODIFY) or "DO NOT MODIFY" in k1:
            continue
        rec = {headers[c]: str(sheet.cell_value(r, c)) for c in range(min(len(headers), sheet.ncols))}
        if any(rec.values()):
            rec.setdefault("row_index", len(records) + 1)
            records.append(rec)
    return {
        "ok": True,
        "sheet_name": sheet.name,
        "columns": headers,
        "has_key4": "Key4" in headers,
        "count": len(records),
        "records": records,
        "rows": records,
    }


def update_language_xls(
    source_xls_path: str | Path,
    translations: list[dict[str, Any]],
    output_xls_path: str | Path | None = None,
) -> dict[str, Any]:
    """Update `Language1..Language9` rows in an exported C-more 2.78 `Language Edit` `.XLS` while preserving `Key1..Key3` (and `Key4` if present)."""
    src = Path(source_xls_path)
    if not src.is_file():
        raise FileNotFoundError(f"Source Language Edit .XLS not found: {source_xls_path}")
    out = Path(output_xls_path) if output_xls_path else src

    book = xlrd.open_workbook(str(src), logfile=io.StringIO())
    sheet = book.sheet_by_name("Lang") if "Lang" in book.sheet_names() else book.sheet_by_index(0)
    headers = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
    has_key4 = "Key4" in headers

    by_key4: dict[str, dict[str, Any]] = {}
    by_row_index: dict[int, dict[str, Any]] = {}
    by_tuple: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_lang1: dict[str, dict[str, Any]] = {}

    for tr in translations:
        raw_k4 = tr.get("Key4") if tr.get("Key4") is not None else tr.get("key4")
        if raw_k4 is not None and str(raw_k4).strip():
            s_k4 = str(raw_k4).strip()
            by_key4[s_k4.zfill(10)] = tr
            by_key4[s_k4] = tr
            if s_k4.isdigit():
                by_row_index[int(s_k4)] = tr
        if tr.get("row_index") is not None and str(tr.get("row_index")).isdigit():
            by_row_index[int(tr["row_index"])] = tr
        if any(k in tr for k in ("Key1", "key1")):
            kt = (
                str(tr.get("Key1", tr.get("key1", ""))),
                str(tr.get("Key2", tr.get("key2", ""))),
                str(tr.get("Key3", tr.get("key3", ""))),
            )
            by_tuple[kt] = tr
        if tr.get("match_text") or tr.get("Language1"):
            mtxt = str(tr.get("match_text") or tr.get("Language1"))
            by_lang1[mtxt] = tr

    ws = _GridCollector(len(headers))
    updated_rows = 0
    inplace_updates: list[dict[str, Any]] = []
    rec_idx = 0

    for r in range(1, sheet.nrows):
        vals = [str(sheet.cell_value(r, c)) for c in range(len(headers))]
        k1 = vals[0] if len(vals) > 0 else ""
        if k1.startswith(EVENT_DO_NOT_MODIFY) or "DO NOT MODIFY" in k1:
            ws.write(r, 0, k1 or EVENT_DO_NOT_MODIFY)
            for c in range(3, min(12, len(headers))):
                ws.write(r, c, vals[c] or _STARS_256)
            continue

        rec_idx += 1
        k2 = vals[1] if len(vals) > 1 else ""
        k3 = vals[2] if len(vals) > 2 else ""
        l1 = vals[3] if len(vals) > 3 else ""
        k4 = vals[12] if (has_key4 and len(vals) > 12) else ""

        match = None
        if has_key4 and k4:
            match = by_key4.get(k4) or by_key4.get(k4.zfill(10))
        if match is None:
            match = by_tuple.get((k1, k2, k3))
        if match is None and not has_key4:
            match = by_row_index.get(rec_idx)
        if match is None:
            match = by_lang1.get(l1)

        changed = False
        col_changes: dict[str, str] = {}
        if match is not None:
            for lang_idx in range(1, 10):
                for cand_key in (f"Language{lang_idx}", f"language{lang_idx}", f"lang{lang_idx}"):
                    if cand_key in match and match[cand_key] is not None:
                        col_idx = 2 + lang_idx
                        if col_idx < len(vals):
                            new_val = str(match[cand_key])
                            vals[col_idx] = new_val
                            col_changes[f"Language{lang_idx}"] = new_val
                            changed = True
                        break
            if changed:
                updated_rows += 1

        if col_changes:
            inplace_updates.append({"Key1": k1, "Key2": k2, "Key3": k3, "Key4": k4, "cols": col_changes})

        for c, v in enumerate(vals):
            if v != "":
                ws.write(r, c, v)

    out.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32" and Path(_SYSWOW64_POWERSHELL).is_file() and inplace_updates:
        try:
            if src.resolve() != out.resolve():
                shutil.copy2(src, out)
            ps_inplace = r'''
param([string]$SpecPath)
$ErrorActionPreference = 'Stop'
$spec = ConvertFrom-Json ([System.IO.File]::ReadAllText($SpecPath, [System.Text.Encoding]::UTF8))
$cs = 'Provider=Microsoft.Jet.OLEDB.4.0;Data Source=' + $spec.xls_path + ';Extended Properties="Excel 8.0;HDR=YES;"'
$conn = New-Object System.Data.OleDb.OleDbConnection($cs)
$conn.Open()
try {
    foreach ($u in $spec.updates) {
        $sets = New-Object System.Collections.Generic.List[string]
        $vals = New-Object System.Collections.Generic.List[string]
        foreach ($prop in $u.cols.PSObject.Properties) {
            $sets.Add("[$($prop.Name)] = ?")
            $vals.Add([string]$prop.Value)
        }
        $cmd = $conn.CreateCommand()
        if ($spec.has_key4 -and [string]$u.Key4 -ne '') {
            $cmd.CommandText = "UPDATE [Lang$] SET " + ($sets -join ", ") + " WHERE [Key4] = ?"
            foreach ($v in $vals) {
                $p = $cmd.Parameters.Add("?", [System.Data.OleDb.OleDbType]::LongVarWChar)
                $p.Value = $v
            }
            $pk = $cmd.Parameters.Add("?", [System.Data.OleDb.OleDbType]::VarWChar, 255)
            $pk.Value = [string]$u.Key4
        } else {
            $cmd.CommandText = "UPDATE [Lang$] SET " + ($sets -join ", ") + " WHERE [Key1] = ? AND [Key2] = ? AND [Key3] = ?"
            foreach ($v in $vals) {
                $p = $cmd.Parameters.Add("?", [System.Data.OleDb.OleDbType]::LongVarWChar)
                $p.Value = $v
            }
            foreach ($kv in @([string]$u.Key1, [string]$u.Key2, [string]$u.Key3)) {
                $pk = $cmd.Parameters.Add("?", [System.Data.OleDb.OleDbType]::LongVarWChar)
                $pk.Value = $kv
            }
        }
        [void]$cmd.ExecuteNonQuery()
    }
} finally {
    $conn.Close()
}
'''
            with tempfile.TemporaryDirectory(prefix="cmore_ea7_lang_upd_") as td:
                td_p = Path(td)
                ps1_p = td_p / "upd_lang.ps1"
                js_p = td_p / "upd_spec.json"
                ps1_p.write_text(ps_inplace, encoding="utf-8")
                js_p.write_text(
                    json.dumps(
                        {"xls_path": str(out), "has_key4": has_key4, "updates": inplace_updates},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                proc = subprocess.run(
                    [
                        _SYSWOW64_POWERSHELL,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ps1_p),
                        str(js_p),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if proc.returncode == 0:
                    return {
                        "ok": True,
                        "engine": "jet_oledb_inplace_biff8",
                        "updated_rows": updated_rows,
                        "updated_count": updated_rows,
                        "total_rows": rec_idx,
                        "output_path": str(out),
                    }
        except Exception:
            pass

    engine = _write_workbook_jet_or_xlwt(
        sheet_name="Lang",
        columns=[(h, "MEMO") for h in headers],
        rows=ws.to_data_rows(),
        output_path=out,
    )
    return {
        "ok": True,
        "engine": engine,
        "updated_rows": updated_rows,
        "updated_count": updated_rows,
        "total_rows": rec_idx,
        "output_path": str(out),
    }


# =============================================================================
# 4. Unicode Recipe Sheet `.CSV` (UTF-16LE + BOM, Tab-Delimited, `!Tag:Type`)
#    Verified from C-more 2.78 RecipeSheet.dll (:F32, :B32, :B16, :U32, :U16, :S32, :S16)
# =============================================================================

_RECIPE_TYPE_MAP: dict[str, str] = {
    "ASCII_STRING": "A",
    "STRING": "A",
    "STR": "A",
    "A": "A",
    "AB": "AB",
    "UNSIGNED_INT_16": "U16",
    "UNSIGNED_INT_32": "U32",
    "U16": "U16",
    "U32": "U32",
    "U": "U16",
    "UD": "U32",
    "SIGNED_INT_16": "S16",
    "SIGNED_INT_32": "S32",
    "S16": "S16",
    "S32": "S32",
    "S": "S16",
    "SD": "S32",
    "BCD_INT_16": "B16",
    "BCD_INT_32": "B32",
    "BCD16": "B16",
    "BCD32": "B32",
    "B16": "B16",
    "B32": "B32",
    "B": "B16",
    "BD": "B32",
    "FLOATING_PT_32": "F32",
    "FLOAT_PT_32": "F32",
    "F32": "F32",
    "F32E": "F32E",
    "FLOAT": "F32",
    "REAL": "F32",
    "F": "F32",
    "DISCRETE": "D",
    "BIT": "D",
    "BOOL": "D",
    "D": "D",
}


def generate_recipe_csv(
    columns: list[dict[str, Any] | str],
    rows: list[dict[str, Any] | list[Any] | tuple[Any, ...]],
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Generate a C-more v2.78 SP2 UTF-16LE tab-delimited Recipe Sheet `.csv` file."""
    col_specs: list[tuple[str, str]] = []
    for col in columns:
        if isinstance(col, str):
            raw = col.lstrip("!")
            if ":" in raw:
                tname, tcode = raw.rsplit(":", 1)
                col_specs.append((tname.strip(), _RECIPE_TYPE_MAP.get(tcode.strip().upper(), tcode.strip().upper())))
            else:
                col_specs.append((raw.strip(), ""))
        else:
            tname = str(col.get("tag_name", col.get("name", ""))).lstrip("!").strip()
            raw_dt = str(col.get("data_type", col.get("type", ""))).strip()
            tcode = _RECIPE_TYPE_MAP.get(raw_dt.upper().replace(" ", "_"), raw_dt.upper()) if raw_dt else ""
            col_specs.append((tname, tcode))

    header_cells = [""] + [f"!{tn}:{tc}" if tc else f"!{tn}" for tn, tc in col_specs]
    lines = ["\t".join(header_cells)]

    for r_idx, row in enumerate(rows, start=1):
        if isinstance(row, (list, tuple)):
            if len(row) == len(col_specs) + 1:
                rname = str(row[0])
                vals: Any = list(row[1:])
            else:
                rname = f"Recipe{r_idx}"
                vals = list(row)
            row_ci: dict[str, Any] = {}
        else:
            rname = str(row.get("name", row.get("recipe_name", row.get("row_name", f"Recipe{r_idx}"))))
            vals = row.get("values")
            src_map = vals if isinstance(vals, dict) else row
            row_ci = {str(k).lstrip("!").lower(): v for k, v in src_map.items()}

        rname_cell = rname if rname.startswith("'") else f"'{rname}"
        cells = [rname_cell]
        for c_idx, (tn, tc) in enumerate(col_specs):
            if isinstance(vals, list):
                v = vals[c_idx] if c_idx < len(vals) else ""
            elif isinstance(vals, dict):
                v = vals.get(tn, row_ci.get(tn.lower(), ""))
            else:
                v = row.get(tn, row_ci.get(tn.lower(), "")) if isinstance(row, dict) else ""

            if v is None or v == "":
                cells.append("")
            elif tc == "A" or (isinstance(v, str) and not re.match(r"^-?\d+(\.\d+)?$", v.strip())):
                sv = str(v)
                cells.append(sv if sv.startswith("'") else f"'{sv}")
            else:
                cells.append(str(v))
        lines.append("\t".join(cells))

    text = "\r\n".join(lines) + "\r\n"
    encoded = text.encode("utf-16")
    if output_path is not None:
        out = Path(output_path)
        if not out.suffix:
            out = out.with_suffix(".csv")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(encoded)
    return {
        "ok": True,
        "column_count": len(col_specs),
        "row_count": len(rows),
        "output_path": str(output_path) if output_path else None,
        "preview": text,
    }


def parse_recipe_csv(csv_path_or_text: str | Path) -> dict[str, Any]:
    """Parse a C-more v2.78 SP2 UTF-16 tab-delimited Recipe Sheet `.csv` file."""
    if isinstance(csv_path_or_text, Path) or (
        isinstance(csv_path_or_text, str)
        and "\n" not in csv_path_or_text
        and Path(csv_path_or_text).is_file()
    ):
        raw = Path(csv_path_or_text).read_bytes()
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16")
        else:
            text = raw.decode("utf-8-sig", errors="replace")
    else:
        text = str(csv_path_or_text)

    lines = [ln for ln in text.splitlines() if ln.strip() != ""]
    if not lines:
        return {"ok": True, "columns": [], "column_count": 0, "rows": [], "row_count": 0}

    delim = "\t" if "\t" in lines[0] else ","
    reader = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
    hdr = reader[0]
    columns: list[dict[str, str]] = []
    for cell in hdr[1:]:
        clean = cell.strip().lstrip("!")
        if ":" in clean:
            tn, tc = clean.rsplit(":", 1)
        else:
            tn, tc = clean, ""
        columns.append({"tag_name": tn, "type_code": tc})

    parsed_rows: list[dict[str, Any]] = []
    for rcells in reader[1:]:
        if not any(c.strip() for c in rcells):
            continue
        rname = rcells[0].strip()
        if rname.startswith("'"):
            rname = rname[1:]
        values: dict[str, Any] = {}
        for idx, col_meta in enumerate(columns, start=1):
            raw_v = rcells[idx].strip() if idx < len(rcells) else ""
            if raw_v.startswith("'"):
                values[col_meta["tag_name"]] = raw_v[1:]
            elif re.match(r"^-?\d+$", raw_v):
                values[col_meta["tag_name"]] = int(raw_v)
            elif re.match(r"^-?\d+\.\d+$", raw_v):
                values[col_meta["tag_name"]] = float(raw_v)
            else:
                values[col_meta["tag_name"]] = raw_v
        parsed_rows.append({"name": rname, "values": values})

    return {
        "ok": True,
        "columns": columns,
        "column_count": len(columns),
        "row_count": len(parsed_rows),
        "rows": parsed_rows,
    }


# =============================================================================
# 5. Expanded PLC Tag CSV Bridges (CLICK, Productivity Series, Generic Modbus)
# =============================================================================

_CLICK_PREFIX_TO_CMORE: dict[str, tuple[str, int]] = {
    "X": ("Discrete", 1),
    "Y": ("Discrete", 1),
    "C": ("Discrete", 1),
    "T": ("Discrete", 1),
    "CT": ("Discrete", 1),
    "SC": ("Discrete", 1),
    "DS": ("Signed_int_16", 1),
    "DD": ("Signed_int_32", 1),
    "DH": ("Unsigned_int_16", 1),
    "DF": ("Floating_PT_32", 1),
    "XD": ("Unsigned_int_16", 1),
    "YD": ("Unsigned_int_16", 1),
    "TD": ("Signed_int_16", 1),
    "CTD": ("Signed_int_32", 1),
    "SD": ("Signed_int_16", 1),
    "TXT": ("ASCII_String", 16),
}

_CLICK_ADDR_RE = re.compile(r"^(CTD|TXT|CT|SC|DS|DD|DH|DF|XD|YD|TD|SD|X|Y|C|T)(\d+)$", re.IGNORECASE)


def click_address_to_modbus_1origin(address: str) -> str:
    """Translate an AutomationDirect CLICK symbolic address ('X001', 'Y001', 'C1', 'DS1', 'DD1', 'DF1', 'TXT1') to 6-digit 1-origin Modbus addressing for ProtocolID 200/211."""
    m = _CLICK_ADDR_RE.match(address.strip())
    if not m:
        return address.strip()
    pref = m.group(1).upper()
    num = int(m.group(2))
    if pref == "X":
        slot, pt = divmod(num, 100)
        offset = (slot * 32 + pt) if slot >= 1 else pt
        return f"{100000 + max(1, offset):06d}"
    if pref == "Y":
        slot, pt = divmod(num, 100)
        offset = (slot * 32 + pt) if slot >= 1 else pt
        return f"{8192 + max(1, offset):06d}"
    if pref == "C":
        return f"{16384 + max(1, num):06d}"
    if pref == "T":
        return f"{145056 + max(1, num):06d}"
    if pref == "CT":
        return f"{149152 + max(1, num):06d}"
    if pref == "SC":
        return f"{161440 + max(1, num):06d}"
    if pref == "DS":
        return f"{400000 + max(1, num):06d}"
    if pref == "DD":
        return f"{416385 + (max(1, num) - 1) * 2:06d}"
    if pref == "DH":
        return f"{424576 + max(1, num):06d}"
    if pref == "DF":
        return f"{428673 + (max(1, num) - 1) * 2:06d}"
    if pref == "XD":
        return f"{357345 + max(0, num) * 2:06d}"
    if pref == "YD":
        return f"{457857 + max(0, num) * 2:06d}"
    if pref == "TD":
        return f"{445056 + max(1, num):06d}"
    if pref == "CTD":
        return f"{449153 + (max(1, num) - 1) * 2:06d}"
    if pref == "SD":
        return f"{361440 + max(1, num):06d}"
    if pref == "TXT":
        return f"{436864 + (max(1, num) + 1) // 2:06d}"
    return address.strip()


def _infer_plc_tag_type(raw_type: str, address: str) -> tuple[str, int]:
    rt = (raw_type or "").strip().upper()
    addr_up = (address or "").strip().upper()

    if rt in ("BO", "BOOLEAN") or addr_up.startswith(("C-", "DI-", "DO-", "MST-", "SBR-")):
        if rt in ("", "BO", "BOOLEAN", "BOOL", "BIT", "DISCRETE"):
            return ("Discrete", 1)
    if rt in ("F32", "FLOAT32", "REAL32") or addr_up.startswith(("F-", "F32-")):
        return ("Floating_PT_32", 1)
    if rt in ("STR", "STRG") or addr_up.startswith("STR-"):
        return ("ASCII_String", 32)
    if rt in ("U32", "UI32", "UDINT", "DWORD") or addr_up.startswith(("UI32-", "U32-")):
        return ("Unsigned_int_32", 1)
    if rt in ("S32", "SI32", "I32") or addr_up.startswith(("SI32-", "S32-")):
        return ("Signed_int_32", 1)
    if rt in ("U16", "UI16", "U8", "UI8", "USINT", "BYTE") or addr_up.startswith(("UI16-", "U16-", "UI8-")):
        return ("Unsigned_int_16", 1)
    if rt in ("S16", "SI16", "I16", "S8", "SI8", "SINT") or addr_up.startswith(("SI16-", "S16-")):
        return ("Signed_int_16", 1)

    if rt:
        if any(k in rt for k in ("FLOAT", "REAL", "FP", "32-BIT FLOAT")):
            return ("Floating_PT_32", 1)
        if any(k in rt for k in ("STRING", "ASCII", "TEXT", "CHAR")):
            return ("ASCII_String", 32)
        if any(k in rt for k in ("BOOL", "BIT", "DISCRETE", "COIL", "CONTACT")):
            return ("Discrete", 1)
        if "BCD" in rt and "32" in rt:
            return ("BCD_int_32", 1)
        if "BCD" in rt:
            return ("BCD_int_16", 1)
        if ("UNSIGNED" in rt or rt.startswith("U")) and "32" in rt:
            return ("Unsigned_int_32", 1)
        if "32" in rt or "DINT" in rt or "LONG" in rt or "INT32" in rt:
            return ("Signed_int_32", 1)
        if "UNSIGNED" in rt or "UINT" in rt or "WORD" in rt or "HEX" in rt:
            return ("Unsigned_int_16", 1)
        if "INT" in rt or "16" in rt:
            return ("Signed_int_16", 1)

    m_click = _CLICK_ADDR_RE.match(address.strip())
    if m_click:
        return _CLICK_PREFIX_TO_CMORE.get(m_click.group(1).upper(), ("Signed_int_16", 1))

    addr_digits = re.sub(r"\D", "", address)
    if addr_digits:
        if address.strip().startswith(("0", "1")):
            return ("Discrete", 1)
        return ("Unsigned_int_16", 1)
    return ("Signed_int_16", 1)


def convert_plc_tags_to_cmore(
    plc_csv_text_or_path: str | Path,
    *,
    plc_family: str = "auto",
    device_name: str = "DEV001",
    protocol_id: int | None = None,
    include_unnamed: bool = False,
    output_csv_path: str | Path | None = None,
) -> dict[str, Any]:
    """Convert CLICK (`107` Serial / `211` Modbus TCP), Productivity Series (`212`/`201`), or Modbus (`211`/`200`) Tag CSV exports into a C-more v2.78 SP2 Tag CSV."""
    if protocol_id is not None and int(protocol_id) in EA9_ONLY_PROTOCOLS:
        raise ValueError(EA9_ONLY_PROTOCOLS[int(protocol_id)])

    if isinstance(plc_csv_text_or_path, Path) or (
        isinstance(plc_csv_text_or_path, str)
        and "\n" not in plc_csv_text_or_path
        and Path(plc_csv_text_or_path).is_file()
    ):
        text = Path(plc_csv_text_or_path).read_text(encoding="utf-8-sig", errors="replace")
    else:
        text = str(plc_csv_text_or_path)

    fam = plc_family.strip().lower()
    if fam not in ("auto", "click", "productivity", "modbus"):
        raise ValueError(f"plc_family must be 'auto', 'click', 'productivity', or 'modbus' (got {plc_family!r}).")

    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(("//", "#"))]
    if not lines:
        return {"ok": True, "converted_count": 0, "tags": []}

    reader = list(csv.reader(io.StringIO("\n".join(lines))))
    header = [h.strip() for h in reader[0]]
    h_low = [h.lower() for h in header]

    if fam == "auto":
        joined = " ".join(h_low)
        if "tag id" in joined or "system id" in joined or any("p1" in x or "p2" in x or "p3" in x for x in h_low):
            fam = "productivity"
        elif any(_CLICK_ADDR_RE.match(r[0].strip()) for r in reader[1:6] if r):
            fam = "click"
        elif "modbus" in joined:
            fam = "modbus"
        else:
            fam = "click"

    eff_proto = protocol_id
    if eff_proto is None:
        eff_proto = {"click": 211, "productivity": 212, "modbus": 211}[fam]

    def _find_col(*candidates: str) -> int | None:
        for cand in candidates:
            for idx_c, hv in enumerate(h_low):
                if cand == hv or cand in hv:
                    return idx_c
        return None

    addr_col = _find_col("address", "modbus address", "element", "memory", "system id", "tag id")
    name_col = _find_col("nickname", "tag name", "tagname", "name", "symbol")
    type_col = _find_col("data type", "datatype", "type")

    has_header = any(x is not None for x in (addr_col, name_col, type_col))
    data_rows = reader[1:] if has_header else reader
    if addr_col is None:
        addr_col = 0
    if name_col is None:
        name_col = 1 if len(header) > 1 else 0

    tags: list[CmoreTagRecord] = []
    used_names: set[str] = set()
    skipped = 0

    for row in data_rows:
        if not row or not any(c.strip() for c in row):
            continue
        raw_addr = row[addr_col].strip() if addr_col < len(row) else ""
        raw_name = row[name_col].strip() if name_col < len(row) else ""
        raw_dt = row[type_col].strip() if (type_col is not None and type_col < len(row)) else ""

        if fam == "productivity" and not raw_addr and raw_name:
            raw_addr = raw_name
        if not raw_addr:
            skipped += 1
            continue
        if not raw_name and not include_unnamed:
            skipped += 1
            continue

        tag_name = raw_name or raw_addr
        base = tag_name
        sfx = 1
        while tag_name.lower() in used_names:
            sfx += 1
            tag_name = f"{base}_{sfx}"
        used_names.add(tag_name.lower())

        dtype, dcount = _infer_plc_tag_type(raw_dt, raw_addr)
        out_addr = (
            click_address_to_modbus_1origin(raw_addr)
            if int(eff_proto) in (200, 211) and _CLICK_ADDR_RE.match(raw_addr)
            else raw_addr
        )
        tags.append(
            CmoreTagRecord(
                protocol_id=int(eff_proto),
                device_name=device_name,
                tag_name=tag_name,
                data_type=dtype,
                data_count=dcount,
                retentive=0,
                address=out_addr,
                array_start=0,
                array_end=0,
            )
        )

    val = validate_tags(tags)
    csv_text = generate_tag_csv(tags, output_path=output_csv_path)
    return {
        "ok": val.valid,
        "plc_family": fam,
        "protocol_id": int(eff_proto),
        "device_name": device_name,
        "converted_count": len(tags),
        "skipped_count": skipped,
        "output_csv_path": str(output_csv_path) if output_csv_path else None,
        "validation": val.to_dict(),
        "tags": [t.to_dict() for t in tags],
        "csv_preview": "\n".join(csv_text.splitlines()[:15]),
    }


# =============================================================================
# 6. Allen-Bradley / Rockwell .L5K, .L5X & RSLogix 5000 Tag Bridge (Protocols 409/405/406)
# =============================================================================

_AB_ATOMIC_TYPES: dict[str, tuple[str, int]] = {
    "BOOL": ("Discrete", 1),
    "BIT": ("Discrete", 1),
    "SINT": ("Signed_int_16", 1),
    "INT": ("Signed_int_16", 1),
    "USINT": ("Unsigned_int_16", 1),
    "UINT": ("Unsigned_int_16", 1),
    "BYTE": ("Unsigned_int_16", 1),
    "WORD": ("Unsigned_int_16", 1),
    "DINT": ("Signed_int_32", 1),
    "UDINT": ("Unsigned_int_32", 1),
    "DWORD": ("Unsigned_int_32", 1),
    "REAL": ("Floating_PT_32", 1),
    "LREAL": ("Floating_PT_32", 1),
    "STRING": ("ASCII_String", 82),
}

_AB_BUILTIN_STRUCTS: dict[str, list[tuple[str, str, int]]] = {
    "TIMER": [
        ("PRE", "DINT", 0),
        ("ACC", "DINT", 0),
        ("EN", "BOOL", 0),
        ("TT", "BOOL", 0),
        ("DN", "BOOL", 0),
    ],
    "COUNTER": [
        ("PRE", "DINT", 0),
        ("ACC", "DINT", 0),
        ("CU", "BOOL", 0),
        ("CD", "BOOL", 0),
        ("DN", "BOOL", 0),
    ],
    "CONTROL": [
        ("LEN", "DINT", 0),
        ("POS", "DINT", 0),
        ("EN", "BOOL", 0),
        ("DN", "BOOL", 0),
        ("ER", "BOOL", 0),
    ],
    "PID": [
        ("SP", "REAL", 0),
        ("PV", "REAL", 0),
        ("CV", "REAL", 0),
        ("SO", "REAL", 0),
        ("SWM", "BOOL", 0),
        ("MO", "BOOL", 0),
    ],
}

_AB_UNSUPPORTED_SYSTEM_TYPES: set[str] = {
    "MESSAGE",
    "MOTION_GROUP",
    "AXIS_CIP_DRIVE",
    "AXIS_SERVO",
    "AXIS_SERVO_DRIVE",
    "AXIS_VIRTUAL",
    "AXIS_GENERIC",
    "CAM",
    "CAM_PROFILE",
    "COORDINATE_SYSTEM",
    "ALARM_ANALOG",
    "ALARM_DIGITAL",
}


def _sanitize_cmore_ab_tag_name(raw_name: str, used_lower: set[str], max_len: int = 32) -> str:
    cleaned = re.sub(r"^Program:", "", raw_name.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_") or "AB_TAG"
    if len(cleaned) > max_len:
        parts = cleaned.split("_")
        suffix = "_" + "_".join(parts[-2:]) if len(parts) >= 3 else ("_" + parts[-1] if len(parts) >= 2 else "")
        if len(suffix) >= max_len - 4:
            cleaned = cleaned[:max_len]
        else:
            cleaned = cleaned[: max_len - len(suffix)].rstrip("_") + suffix
    candidate = cleaned[:max_len]
    idx = 1
    while candidate.lower() in used_lower:
        idx += 1
        sfx = f"_{idx}"
        candidate = f"{cleaned[: max_len - len(sfx)]}{sfx}"
    used_lower.add(candidate.lower())
    return candidate


def _strip_l5k_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_quote = False
    while i < n:
        ch = text[i]
        if in_quote:
            out.append(ch)
            if ch == "$":
                if i + 1 < n:
                    out.append(text[i + 1])
                    i += 2
                    continue
            elif ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            out.append(ch)
            i += 1
        elif ch == "(" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*)", i + 2)
            i = n if end < 0 else (end + 2)
            out.append(" ")
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl < 0 else nl
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _split_l5k_statements(block_body: str) -> list[str]:
    stmts: list[str] = []
    cur: list[str] = []
    depth_paren = 0
    depth_brack = 0
    in_quote = False
    i = 0
    n = len(block_body)
    while i < n:
        ch = block_body[i]
        if in_quote:
            cur.append(ch)
            if ch == "$" and i + 1 < n:
                cur.append(block_body[i + 1])
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            cur.append(ch)
        elif ch == "(":
            depth_paren += 1
            cur.append(ch)
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
            cur.append(ch)
        elif ch == "[":
            depth_brack += 1
            cur.append(ch)
        elif ch == "]":
            depth_brack = max(0, depth_brack - 1)
            cur.append(ch)
        elif ch == ";" and depth_paren == 0 and depth_brack == 0:
            s = "".join(cur).strip()
            if s:
                stmts.append(s)
            cur = []
        else:
            cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        stmts.append(tail)
    return stmts


def convert_l5k_tags_to_cmore(
    l5k_text_or_path: str | Path,
    *,
    device_name: str = "DEV001",
    protocol_id: int = 409,
    program_filter: str | None = None,
    include_program_tags: bool = True,
    expand_structures: bool = True,
    max_array_elements: int = 16,
    output_csv_path: str | Path | None = None,
) -> dict[str, Any]:
    """Convert Rockwell Studio 5000 / RSLogix 5000 (.L5K, .L5X, Tag CSV) exports into a C-more v2.78 SP2 Tag CSV (Protocols 409/405/406).

    Rejects EA9-only Micro800 symbolic protocols (`415`, `413`) with clear EA7 guidance.
    """
    if int(protocol_id) in EA9_ONLY_PROTOCOLS:
        raise ValueError(EA9_ONLY_PROTOCOLS[int(protocol_id)])

    if isinstance(l5k_text_or_path, Path) or (
        isinstance(l5k_text_or_path, str)
        and "\n" not in l5k_text_or_path
        and "<" not in l5k_text_or_path
        and Path(l5k_text_or_path).is_file()
    ):
        raw_bytes = Path(l5k_text_or_path).read_bytes()
        if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw_bytes.decode("utf-16", errors="replace")
        else:
            text = raw_bytes.decode("utf-8-sig", errors="replace")
    else:
        text = str(l5k_text_or_path)

    stripped = text.lstrip()
    if not stripped:
        return {"ok": True, "source_format": "empty", "protocol_id": int(protocol_id), "converted_count": 0, "tags": []}

    custom_strings: dict[str, int] = {}
    udt_defs: dict[str, list[tuple[str, str, int]]] = dict(_AB_BUILTIN_STRUCTS)
    raw_tags: list[tuple[str, str, str, list[int], str]] = []
    source_format = "l5k"

    if stripped.startswith("<"):
        import xml.etree.ElementTree as ET

        source_format = "l5x"
        root = ET.fromstring(stripped)

        def _lname(tag_s: str) -> str:
            return tag_s.rsplit("}", 1)[-1] if "}" in tag_s else tag_s

        for dt_el in root.iter():
            if _lname(dt_el.tag) != "DataType":
                continue
            dt_name = (dt_el.attrib.get("Name") or "").strip()
            if not dt_name:
                continue
            fam = (dt_el.attrib.get("Family") or "").strip().lower()
            members: list[tuple[str, str, int]] = []
            str_dim = 0
            for m_el in dt_el.iter():
                if _lname(m_el.tag) != "Member":
                    continue
                if (m_el.attrib.get("Hidden") or "").strip().lower() == "true":
                    continue
                m_name = (m_el.attrib.get("Name") or "").strip()
                m_dt = (m_el.attrib.get("DataType") or "").strip()
                if not m_name or not m_dt or m_name.upper().startswith("ZZZZZZZZZZ"):
                    continue
                m_dim_raw = (m_el.attrib.get("Dimension") or "0").strip()
                m_dim = int(m_dim_raw.split()[0]) if m_dim_raw.split()[0].isdigit() else 0
                if m_name.upper() == "DATA" and m_dt.upper() == "SINT" and m_dim > 0:
                    str_dim = m_dim
                members.append((m_name, m_dt, m_dim))
            if fam == "stringfamily" or (str_dim > 0 and any(m[0].upper() == "LEN" for m in members)):
                custom_strings[dt_name.upper()] = max(1, min(128, str_dim or 82))
            elif members:
                udt_defs[dt_name.upper()] = members

        def _collect_l5x_tags(tags_parent: Any, scope_prog: str) -> None:
            for ch in list(tags_parent):
                if _lname(ch.tag) != "Tag":
                    continue
                t_name = (ch.attrib.get("Name") or "").strip()
                if not t_name:
                    continue
                t_type = (ch.attrib.get("TagType") or "Base").strip().lower()
                dt_s = (ch.attrib.get("DataType") or "").strip()
                alias_for = (ch.attrib.get("AliasFor") or "").strip() if t_type == "alias" else ""
                dims_raw = (ch.attrib.get("Dimensions") or "").strip()
                dims = [int(tok) for tok in re.split(r"[\s,]+", dims_raw) if tok.isdigit() and int(tok) > 0]
                raw_tags.append((scope_prog, t_name, dt_s, dims, alias_for))

        for ctrl_el in root.iter():
            if _lname(ctrl_el.tag) == "Controller":
                for sub in list(ctrl_el):
                    if _lname(sub.tag) == "Tags":
                        _collect_l5x_tags(sub, "")
                    elif _lname(sub.tag) == "Programs":
                        for prog_el in list(sub):
                            if _lname(prog_el.tag) == "Program":
                                p_name = (prog_el.attrib.get("Name") or "").strip()
                                for p_sub in list(prog_el):
                                    if _lname(p_sub.tag) == "Tags":
                                        _collect_l5x_tags(p_sub, p_name)
    elif re.search(r"\b(CONTROLLER|TAG|DATATYPE|PROGRAM)\b", stripped) and (
        "END_TAG" in stripped or "END_CONTROLLER" in stripped or "END_DATATYPE" in stripped
    ):
        source_format = "l5k"
        clean_l5k = _strip_l5k_comments(stripped)

        for m_dt in re.finditer(
            r"\bDATATYPE\s+([A-Za-z_][A-Za-z0-9_]*)\b(?:\s*\([^)]*\))?(.*?)\bEND_DATATYPE\b",
            clean_l5k,
            flags=re.DOTALL | re.IGNORECASE,
        ):
            udt_name = m_dt.group(1).strip()
            body = m_dt.group(2)
            members = []
            str_dim = 0
            for stmt in _split_l5k_statements(body):
                head = stmt.split("(", 1)[0].split(":=", 1)[0].strip()
                m_bit = re.match(
                    r"^BIT\s+([A-Za-z_][A-Za-z0-9_]*)\s+[A-Za-z_][A-Za-z0-9_]*\s*:\s*\d+",
                    head,
                    re.IGNORECASE,
                )
                if m_bit:
                    m_nm = m_bit.group(1)
                    if not m_nm.upper().startswith("ZZZZZZZZZZ"):
                        members.append((m_nm, "BOOL", 0))
                    continue
                m_mem = re.match(
                    r"^([A-Za-z_][A-Za-z0-9_]*)\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s*\[([\d,\s]+)\])?",
                    head,
                )
                if not m_mem:
                    continue
                m_type_s, m_nm, m_dim_s = m_mem.group(1), m_mem.group(2), m_mem.group(3) or ""
                if m_nm.upper().startswith("ZZZZZZZZZZ"):
                    continue
                dims_m = [int(x) for x in re.split(r"[\s,]+", m_dim_s) if x.isdigit()]
                dim0 = dims_m[0] if dims_m else 0
                if m_nm.upper() == "DATA" and m_type_s.upper() == "SINT" and dim0 > 0:
                    str_dim = dim0
                members.append((m_nm, m_type_s, dim0))
            if str_dim > 0 and any(m[0].upper() == "LEN" for m in members):
                custom_strings[udt_name.upper()] = max(1, min(128, str_dim))
            elif members:
                udt_defs[udt_name.upper()] = members

        def _parse_l5k_tag_block(tag_body: str, scope_prog: str) -> None:
            for stmt in _split_l5k_statements(tag_body):
                head = stmt.split(":=", 1)[0].split("(", 1)[0].strip()
                m_alias = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s+OF\s+([^\s(;]+)", head, re.IGNORECASE)
                if m_alias:
                    raw_tags.append((scope_prog, m_alias.group(1), "", [], m_alias.group(2).strip()))
                    continue
                m_base = re.match(
                    r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z_][A-Za-z0-9_]*)(?:\s*\[([\d,\s]+)\])?",
                    head,
                )
                if m_base:
                    dims_b = [int(x) for x in re.split(r"[\s,]+", m_base.group(3) or "") if x.isdigit() and int(x) > 0]
                    raw_tags.append((scope_prog, m_base.group(1), m_base.group(2), dims_b, ""))

        prog_spans: list[tuple[int, int]] = []
        for m_prog in re.finditer(
            r"\bPROGRAM\s+([A-Za-z_][A-Za-z0-9_]*)\b(?:\s*\([^)]*\))?(.*?)\bEND_PROGRAM\b",
            clean_l5k,
            flags=re.DOTALL | re.IGNORECASE,
        ):
            prog_name = m_prog.group(1).strip()
            prog_body = m_prog.group(2)
            prog_spans.append((m_prog.start(), m_prog.end()))
            for m_ptag in re.finditer(r"\bTAG\b(.*?)\bEND_TAG\b", prog_body, flags=re.DOTALL | re.IGNORECASE):
                _parse_l5k_tag_block(m_ptag.group(1), prog_name)

        masked_chars = list(clean_l5k)
        for s_idx, e_idx in prog_spans:
            for k in range(s_idx, e_idx):
                masked_chars[k] = " "
        controller_only = "".join(masked_chars)
        for m_ctag in re.finditer(r"\bTAG\b(.*?)\bEND_TAG\b", controller_only, flags=re.DOTALL | re.IGNORECASE):
            _parse_l5k_tag_block(m_ctag.group(1), "")
    else:
        source_format = "rockwell_csv"
        lines_csv = [
            ln
            for ln in stripped.splitlines()
            if ln.strip() and not ln.lstrip().lower().startswith(("remark,", "//", "#"))
        ]
        if lines_csv and re.match(r"^\d+(\.\d+)?$", lines_csv[0].strip().strip('"')):
            lines_csv = lines_csv[1:]
        rows_csv = list(csv.reader(io.StringIO("\n".join(lines_csv))))
        if rows_csv:
            hdr = [c.strip().lower() for c in rows_csv[0]]
            if "type" in hdr and "name" in hdr and ("datatype" in hdr or "data type" in hdr):
                c_type = hdr.index("type")
                c_scope = hdr.index("scope") if "scope" in hdr else -1
                c_name = hdr.index("name")
                c_dt = hdr.index("datatype") if "datatype" in hdr else hdr.index("data type")
                c_spec = hdr.index("specifier") if "specifier" in hdr else -1
                for r in rows_csv[1:]:
                    if len(r) <= max(c_type, c_name):
                        continue
                    row_kind = r[c_type].strip().upper()
                    if row_kind not in ("TAG", "ALIAS"):
                        continue
                    sc = r[c_scope].strip() if 0 <= c_scope < len(r) else ""
                    nm = r[c_name].strip()
                    dt_raw = r[c_dt].strip() if 0 <= c_dt < len(r) else ""
                    spec = r[c_spec].strip() if 0 <= c_spec < len(r) else ""
                    m_arr = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\[([\d,\s]+)\]$", dt_raw)
                    dims_c: list[int] = []
                    if m_arr:
                        dt_raw = m_arr.group(1)
                        dims_c = [int(x) for x in re.split(r"[\s,]+", m_arr.group(2)) if x.isdigit() and int(x) > 0]
                    alias_c = spec if row_kind == "ALIAS" else ""
                    raw_tags.append((sc, nm, dt_raw, dims_c, alias_c))

    base_types: dict[str, str] = {}
    for sc, nm, dt_s, _dims, _al in raw_tags:
        if dt_s:
            key_full = f"{sc}.{nm}".lower() if sc else nm.lower()
            base_types[key_full] = dt_s
            base_types[nm.lower()] = dt_s

    tags: list[CmoreTagRecord] = []
    used_names: set[str] = set()
    skipped = 0
    cap_elems = max(1, int(max_array_elements))
    prog_flt = program_filter.strip().lower() if program_filter else None

    def _emit_leaf(cmore_name_seed: str, plc_addr: str, leaf_dt_upper: str) -> bool:
        if leaf_dt_upper in custom_strings:
            cm_dt, cm_cnt = ("ASCII_String", custom_strings[leaf_dt_upper])
        elif leaf_dt_upper in _AB_ATOMIC_TYPES:
            cm_dt, cm_cnt = _AB_ATOMIC_TYPES[leaf_dt_upper]
        else:
            return False
        t_name = _sanitize_cmore_ab_tag_name(cmore_name_seed, used_names)
        tags.append(
            CmoreTagRecord(
                protocol_id=int(protocol_id),
                device_name=device_name,
                tag_name=t_name,
                data_type=cm_dt,
                data_count=cm_cnt,
                retentive=0,
                address=plc_addr,
                array_start=0,
                array_end=0,
            )
        )
        return True

    def _expand_type(name_seed: str, addr_prefix: str, dt_upper: str, depth: int = 0) -> int:
        if dt_upper in _AB_ATOMIC_TYPES or dt_upper in custom_strings:
            return 1 if _emit_leaf(name_seed, addr_prefix, dt_upper) else 0
        if not expand_structures or depth >= 3 or dt_upper in _AB_UNSUPPORTED_SYSTEM_TYPES:
            return 0
        members = udt_defs.get(dt_upper)
        if not members:
            return 0
        added = 0
        for m_nm, m_dt, m_dim in members:
            m_dt_up = m_dt.strip().upper()
            if m_dim > 0 and not (m_nm.upper() == "DATA" and m_dt_up == "SINT"):
                for idx_m in range(min(m_dim, cap_elems)):
                    added += _expand_type(
                        f"{name_seed}_{m_nm}_{idx_m}",
                        f"{addr_prefix}.{m_nm}[{idx_m}]",
                        m_dt_up,
                        depth + 1,
                    )
            else:
                added += _expand_type(
                    f"{name_seed}_{m_nm}",
                    f"{addr_prefix}.{m_nm}",
                    m_dt_up,
                    depth + 1,
                )
        return added

    for sc, nm, dt_s, dims, alias_for in raw_tags:
        if sc:
            if not include_program_tags:
                skipped += 1
                continue
            if prog_flt and sc.lower() != prog_flt:
                skipped += 1
                continue

        eff_dt = dt_s.strip().upper()
        if not eff_dt and alias_for:
            root_target = alias_for.split("[", 1)[0].split(".", 1)[0].lower()
            if re.search(r"\.\d+$", alias_for):
                eff_dt = "BOOL"
            elif f"{sc}.{root_target}".lower() in base_types and "." not in alias_for:
                eff_dt = base_types[f"{sc}.{root_target}".lower()].upper()
            elif root_target in base_types and "." not in alias_for:
                eff_dt = base_types[root_target].upper()

        if not eff_dt or eff_dt in _AB_UNSUPPORTED_SYSTEM_TYPES:
            skipped += 1
            continue

        addr_base = f"Program:{sc}.{nm}" if sc else nm
        seed_base = f"{sc}_{nm}" if sc else nm

        if dims:
            emitted = 0
            for idx_a in range(min(dims[0], cap_elems)):
                emitted += _expand_type(f"{seed_base}_{idx_a}", f"{addr_base}[{idx_a}]", eff_dt, 0)
            if emitted == 0:
                skipped += 1
        else:
            emitted = _expand_type(seed_base, addr_base, eff_dt, 0)
            if emitted == 0:
                skipped += 1

    val = validate_tags(tags)
    csv_text = generate_tag_csv(tags, output_path=output_csv_path)
    return {
        "ok": val.valid,
        "source_format": source_format,
        "protocol_id": int(protocol_id),
        "device_name": device_name,
        "converted_count": len(tags),
        "skipped_count": skipped,
        "udt_count": max(0, len(udt_defs) - len(_AB_BUILTIN_STRUCTS)),
        "custom_string_types": custom_strings,
        "output_csv_path": str(output_csv_path) if output_csv_path else None,
        "validation": val.to_dict(),
        "tags": [t.to_dict() for t in tags],
        "csv_preview": "\n".join(csv_text.splitlines()[:15]),
    }
