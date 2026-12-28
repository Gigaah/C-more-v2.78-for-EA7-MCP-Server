"""Offline C-more v2.78 SP2 CSV Database Engines & HMI Screen Layout Blueprint Generator.

Verified against EA-PGM.exe Ver 2.78 SP2 actual CSV export format:
  Header: "ProtocolID","DeviceName","TagName","DataType","DataCount","Retentive","Address","ArrayStart","ArrayEnd"
  Row:    0,"<INTERNAL>","C0","Discrete",1,0,"",0,0

Also provides:
  - Do-more Designer Element Documentation CSV -> C-more Tag Name Database CSV bridge
    (supports Do-more Ethernet 2510, Do-more Serial 2500, and Modbus TCP 211; rejects EA9-only 2511/2501 with guidance)
  - Case-insensitive & PLC alias DataType normalization ('FLOAT_PT_32', 'REAL', 'BOOL', 'DINT', 'STRING')
  - Message Database CSV parser/generator
  - Event Manager Database CSV generator with ergonomic aliases
  - Grid-aligned HMI Screen Layout Blueprint generator for all 12 EA7 panels (Landscape 320x240 .. 1024x768)
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .knowledge import (
    CMORE_DATA_TYPES,
    CMORE_HMI_OBJECTS,
    CMORE_PANEL_MODELS,
    CMORE_PROTOCOLS,
    DOMORE_BLOCK_TO_CMORE_TYPE,
    EA9_ONLY_PROTOCOLS,
    normalize_cmore_data_type,
    resolve_hmi_object_type,
)

# Exact 9-column header verified from C-more Ver 2.78 SP2 Export Tag Name Database
TAG_CSV_HEADERS = [
    "ProtocolID",
    "DeviceName",
    "TagName",
    "DataType",
    "DataCount",
    "Retentive",
    "Address",
    "ArrayStart",
    "ArrayEnd",
]

MESSAGE_CSV_HEADERS = [
    "MessageNumber",
    "MessageText",
    "TextColor",
    "BackColor",
    "Font",
    "FontSize",
    "Bold",
]

EVENT_CSV_HEADERS = [
    "EventName",
    "TriggerType",
    "TagName",
    "Condition",
    "Value",
    "ActionType",
    "ActionTarget",
    "MessageNumber",
    "AlarmEnabled",
    "LogEnabled",
]

_TAG_NAME_INVALID_RE = re.compile(r'["\r\n\t]')
_DOMORE_ADDR_RE = re.compile(r"^([A-Za-z]+)(\d+)(?::([A-Za-z0-9]+))?(?:\.([A-Za-z0-9_]+))?$")


@dataclass
class CmoreTagRecord:
    """Single row in a C-more v2.78 SP2 Tag Name Database CSV."""

    protocol_id: int = 0
    device_name: str = "<INTERNAL>"
    tag_name: str = ""
    data_type: str = "Discrete"
    data_count: int = 1
    retentive: int = 0
    address: str = ""
    array_start: int = 0
    array_end: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol_id": self.protocol_id,
            "device_name": self.device_name,
            "tag_name": self.tag_name,
            "data_type": self.data_type,
            "data_count": self.data_count,
            "retentive": self.retentive,
            "address": self.address,
            "array_start": self.array_start,
            "array_end": self.array_end,
        }


@dataclass
class CmoreMessageRecord:
    """Single row in a C-more Message Database CSV."""

    message_number: int
    message_text: str
    text_color: str = "Black"
    back_color: str = "White"
    font: str = "Arial"
    font_size: int = 12
    bold: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_number": self.message_number,
            "message_text": self.message_text,
            "text_color": self.text_color,
            "back_color": self.back_color,
            "font": self.font,
            "font_size": self.font_size,
            "bold": self.bold,
        }


@dataclass
class CmoreEventRecord:
    """Single row in a C-more Event Manager Database CSV."""

    event_name: str
    trigger_type: str = "Tag"  # Tag, Time, Screen
    tag_name: str = ""
    condition: str = "=="  # ==, !=, >, >=, <, <=, ON, OFF
    value: str = "1"
    action_type: str = "Alarm"  # Alarm, ScreenChange, TagCopy, Sound, Mail
    action_target: str = ""
    message_number: int = 0
    alarm_enabled: int = 1
    log_enabled: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_name": self.event_name,
            "trigger_type": self.trigger_type,
            "tag_name": self.tag_name,
            "condition": self.condition,
            "value": self.value,
            "action_type": self.action_type,
            "action_target": self.action_target,
            "message_number": self.message_number,
            "alarm_enabled": self.alarm_enabled,
            "log_enabled": self.log_enabled,
        }


@dataclass
class TagValidationResult:
    """Validation report for a C-more Tag Name Database."""

    valid: bool = True
    tag_count: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "tag_count": self.tag_count,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


# =============================================================================
# Tag Name Database CSV
# =============================================================================


def _coerce_tag_record(item: CmoreTagRecord | dict[str, Any]) -> CmoreTagRecord:
    if isinstance(item, CmoreTagRecord):
        norm_dt = normalize_cmore_data_type(item.data_type)
        if norm_dt == item.data_type:
            return item
        return CmoreTagRecord(
            protocol_id=item.protocol_id,
            device_name=item.device_name,
            tag_name=item.tag_name,
            data_type=norm_dt,
            data_count=item.data_count,
            retentive=item.retentive,
            address=item.address,
            array_start=item.array_start,
            array_end=item.array_end,
        )
    proto = int(item.get("protocol_id", item.get("ProtocolID", 0)) or 0)
    dev = str(
        item.get(
            "device_name",
            item.get("DeviceName", "<INTERNAL>" if proto == 0 else "DEV001"),
        )
    )
    tname = str(item.get("tag_name", item.get("TagName", item.get("name", ""))))
    dtype = normalize_cmore_data_type(
        item.get("data_type", item.get("DataType", item.get("type", "Discrete")))
    )
    default_cnt = int(CMORE_DATA_TYPES.get(dtype, {}).get("default_count", 1))
    raw_cnt = item.get("data_count", item.get("DataCount"))
    dcnt = int(raw_cnt) if raw_cnt is not None else default_cnt
    ret = int(bool(item.get("retentive", item.get("Retentive", 0))))
    addr = str(item.get("address", item.get("Address", "")))
    arr_s = int(item.get("array_start", item.get("ArrayStart", 0)) or 0)
    arr_e = int(item.get("array_end", item.get("ArrayEnd", 0)) or 0)
    return CmoreTagRecord(
        protocol_id=proto,
        device_name=dev,
        tag_name=tname,
        data_type=dtype,
        data_count=dcnt,
        retentive=ret,
        address=addr,
        array_start=arr_s,
        array_end=arr_e,
    )


def _format_cmore_tag_row(rec: CmoreTagRecord) -> str:
    """Format a tag record matching C-more v2.78 SP2's exact quoting style."""

    def _q(val: str) -> str:
        return '"' + val.replace('"', '""') + '"'

    return (
        f"{int(rec.protocol_id)},"
        f"{_q(rec.device_name)},"
        f"{_q(rec.tag_name)},"
        f"{_q(rec.data_type)},"
        f"{int(rec.data_count)},"
        f"{int(rec.retentive)},"
        f"{_q(rec.address)},"
        f"{int(rec.array_start)},"
        f"{int(rec.array_end)}"
    )


def generate_tag_csv(
    tags: list[CmoreTagRecord | dict[str, Any]],
    output_path: str | Path | None = None,
) -> str:
    """Generate a C-more v2.78 SP2 Tag Name Database CSV string (and optionally write to disk)."""
    lines = [",".join(f'"{h}"' for h in TAG_CSV_HEADERS)]
    for item in tags:
        rec = _coerce_tag_record(item)
        lines.append(_format_cmore_tag_row(rec))

    content = "\r\n".join(lines) + "\r\n"
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(content.encode("utf-8"))
    return content


def parse_tag_csv(csv_text_or_path: str | Path) -> list[CmoreTagRecord]:
    """Parse a C-more v2.78 SP2 Tag Name Database CSV from text or file path."""
    if isinstance(csv_text_or_path, Path) or (
        isinstance(csv_text_or_path, str)
        and "\n" not in csv_text_or_path
        and Path(csv_text_or_path).is_file()
    ):
        text = Path(csv_text_or_path).read_text(encoding="utf-8-sig", errors="replace")
    else:
        text = str(csv_text_or_path)

    reader = csv.DictReader(io.StringIO(text))
    records: list[CmoreTagRecord] = []
    for row in reader:
        if not row:
            continue
        norm = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        tag_name = norm.get("TagName", "")
        if not tag_name:
            continue
        records.append(
            CmoreTagRecord(
                protocol_id=int(norm.get("ProtocolID") or 0),
                device_name=norm.get("DeviceName") or "<INTERNAL>",
                tag_name=tag_name,
                data_type=normalize_cmore_data_type(norm.get("DataType") or "Discrete"),
                data_count=int(norm.get("DataCount") or 1),
                retentive=int(norm.get("Retentive") or 0),
                address=norm.get("Address") or "",
                array_start=int(norm.get("ArrayStart") or 0),
                array_end=int(norm.get("ArrayEnd") or 0),
            )
        )
    return records


def validate_tags(tags: list[CmoreTagRecord | dict[str, Any]]) -> TagValidationResult:
    """Validate C-more v2.78 SP2 Tag Name Database records before import."""
    res = TagValidationResult(tag_count=len(tags))
    seen_names: set[str] = set()

    for idx, item in enumerate(tags, start=1):
        rec = _coerce_tag_record(item)

        if not rec.tag_name.strip():
            res.errors.append(f"Row {idx}: TagName is empty.")
        else:
            if len(rec.tag_name) > 64:
                res.warnings.append(
                    f"Row {idx} ({rec.tag_name!r}): TagName exceeds 64 characters; C-more 2.78 may truncate."
                )
            if _TAG_NAME_INVALID_RE.search(rec.tag_name):
                res.errors.append(f"Row {idx} ({rec.tag_name!r}): TagName contains illegal characters.")
            key = rec.tag_name.strip().lower()
            if key in seen_names:
                res.errors.append(f"Row {idx}: Duplicate TagName {rec.tag_name!r}.")
            seen_names.add(key)

        if rec.data_type not in CMORE_DATA_TYPES:
            res.errors.append(
                f"Row {idx} ({rec.tag_name!r}): Unknown DataType {rec.data_type!r}. "
                f"Valid: {', '.join(sorted(CMORE_DATA_TYPES))}."
            )

        if rec.data_type == "ASCII_String" and (rec.data_count < 1 or rec.data_count > 128):
            res.errors.append(
                f"Row {idx} ({rec.tag_name!r}): ASCII_String DataCount must be 1..128 (got {rec.data_count})."
            )
        elif rec.data_type != "ASCII_String" and rec.data_count < 1:
            res.errors.append(f"Row {idx} ({rec.tag_name!r}): DataCount must be >= 1.")

        if rec.retentive not in (0, 1):
            res.errors.append(f"Row {idx} ({rec.tag_name!r}): Retentive must be 0 or 1.")

        if rec.protocol_id == 0:
            if rec.device_name != "<INTERNAL>":
                res.warnings.append(
                    f"Row {idx} ({rec.tag_name!r}): ProtocolID=0 normally uses DeviceName='<INTERNAL>'."
                )
        else:
            if rec.protocol_id in EA9_ONLY_PROTOCOLS:
                res.errors.append(f"Row {idx} ({rec.tag_name!r}): {EA9_ONLY_PROTOCOLS[rec.protocol_id]}")
            if not rec.device_name or rec.device_name == "<INTERNAL>":
                res.errors.append(
                    f"Row {idx} ({rec.tag_name!r}): External ProtocolID={rec.protocol_id} requires a PLC DeviceName (e.g. 'DEV001')."
                )
            if not rec.address.strip():
                res.errors.append(
                    f"Row {idx} ({rec.tag_name!r}): External PLC tag requires a non-empty Address."
                )
            if rec.protocol_id not in CMORE_PROTOCOLS and rec.protocol_id not in EA9_ONLY_PROTOCOLS:
                res.warnings.append(
                    f"Row {idx} ({rec.tag_name!r}): ProtocolID={rec.protocol_id} is not in built-in catalog; verify Driver\\DEVICE.INI."
                )

        if rec.array_end < rec.array_start:
            res.errors.append(
                f"Row {idx} ({rec.tag_name!r}): ArrayEnd ({rec.array_end}) < ArrayStart ({rec.array_start})."
            )

    res.valid = len(res.errors) == 0
    return res


# =============================================================================
# Do-more Designer Element Doc -> C-more Tag Name Database Bridge
# =============================================================================


def infer_cmore_type_from_domore_element(element: str) -> tuple[str, int]:
    """Infer (DataType, DataCount) for a Do-more/BRX element like 'X0', 'C10', 'V100', 'D0', 'R5', 'SS0'."""
    elem = element.strip().upper()
    m = _DOMORE_ADDR_RE.match(elem)
    if not m:
        return ("Unsigned_int_16", 1)
    prefix, _num, cast, field_name = m.groups()

    if field_name:
        if field_name in {"DONE", "ENABLED", "RESET", "UP", "DOWN", "ZERO", "INRANGE"}:
            return ("Discrete", 1)
        if field_name in {"ACC", "PRESET", "TIME"}:
            return ("Signed_int_32", 1)

    if cast:
        c_up = cast.upper()
        if c_up.startswith("R"):
            return ("Floating_PT_32", 1)
        if c_up.startswith("SD"):
            return ("Signed_int_32", 1)
        if c_up.startswith("UD"):
            return ("Unsigned_int_32", 1)
        if c_up.startswith("S"):
            return ("Signed_int_16", 1)
        if c_up.startswith("U"):
            return ("Unsigned_int_16", 1)
        if c_up.isdigit():
            return ("Discrete", 1)

    dtype = DOMORE_BLOCK_TO_CMORE_TYPE.get(prefix, "Unsigned_int_16")
    if dtype == "ASCII_String":
        return ("ASCII_String", 64 if prefix == "SS" else 128)
    return (dtype, 1)


_DOMORE_SCHEMA_TYPES = {
    "TIMER",
    "COUNTER",
    "PID",
    "DRUM",
    "RAMP/SOAK",
    "DATE/TIME",
    "TASK",
    "PROGRAM",
    "DEVICE",
    "STRING",
    "STAGE",
    "STRUCT",
}


def convert_domore_doc_csv_to_cmore_tags(
    domore_csv_text_or_path: str | Path,
    *,
    device_name: str = "DEV001",
    protocol_id: int = 2510,
    include_unnamed: bool = False,
    output_csv_path: str | Path | None = None,
) -> dict[str, Any]:
    """Convert a Do-more Designer Element Doc CSV or *_EXPORT_CMORE.csv into a C-more v2.78 SP2 Tag CSV.

    Supports Do-more Built-in Memory Ethernet (`2510`), Do-more Serial (`2500`), and Modbus TCP (`211`).
    Raises a clear `ValueError` if an EA9-only symbolic protocol (`2511`/`2501`) is requested.
    """
    if int(protocol_id) in EA9_ONLY_PROTOCOLS:
        raise ValueError(EA9_ONLY_PROTOCOLS[int(protocol_id)])

    if isinstance(domore_csv_text_or_path, Path) or (
        isinstance(domore_csv_text_or_path, str)
        and "\n" not in domore_csv_text_or_path
        and Path(domore_csv_text_or_path).is_file()
    ):
        text = Path(domore_csv_text_or_path).read_text(encoding="utf-8-sig", errors="replace")
    else:
        text = str(domore_csv_text_or_path)

    rows = list(csv.reader(io.StringIO(text)))
    tags: list[CmoreTagRecord] = []
    skipped: list[str] = []
    skipped_schema_rows = 0
    used_names: set[str] = set()
    in_schema_block = False
    schema_fields_remaining = 0

    for row in rows:
        if not row or not row[0].strip():
            continue
        col0 = row[0].strip()

        if col0.startswith("//"):
            upper_c0 = col0.upper()
            if "SCHEMA-NAME" in upper_c0 or "PUBLIC-FIELD-NAME" in upper_c0:
                in_schema_block = True
            elif any(tok in upper_c0 for tok in ("NICKNAME", "ELEMENT", "TAG", "ADDRESS", "MEMORY", "DATA")):
                in_schema_block = False
                schema_fields_remaining = 0
            skipped_schema_rows += 1
            continue

        if schema_fields_remaining > 0:
            schema_fields_remaining -= 1
            skipped_schema_rows += 1
            continue

        col1 = row[1].strip() if len(row) > 1 else ""
        if (
            in_schema_block
            and col1.isdigit()
            and (col0.upper() in _DOMORE_SCHEMA_TYPES or not _DOMORE_ADDR_RE.match(col0))
        ):
            schema_fields_remaining = int(col1)
            skipped_schema_rows += 1
            continue

        col0_is_addr = bool(_DOMORE_ADDR_RE.match(col0))
        col1_is_addr = bool(_DOMORE_ADDR_RE.match(col1))

        if in_schema_block and not col0_is_addr and not col1_is_addr:
            skipped_schema_rows += 1
            continue
        in_schema_block = False

        if col0.lower() in {"element", "address", "name", "nickname"} and col1.lower() in {
            "nickname",
            "element",
            "address",
            "extra info",
            "type",
            "",
        }:
            skipped_schema_rows += 1
            continue

        if not col0_is_addr and col1_is_addr:
            nickname, elem = col0, col1
        else:
            elem, nickname = col0, col1

        if not nickname and not include_unnamed:
            skipped.append(elem)
            continue

        tag_name = nickname or elem
        base_name = tag_name
        suffix = 1
        while tag_name.lower() in used_names:
            suffix += 1
            tag_name = f"{base_name}_{suffix}"
        used_names.add(tag_name.lower())

        dtype, dcount = infer_cmore_type_from_domore_element(elem)
        tags.append(
            CmoreTagRecord(
                protocol_id=int(protocol_id),
                device_name=device_name,
                tag_name=tag_name,
                data_type=dtype,
                data_count=dcount,
                retentive=0,
                address=elem.upper(),
                array_start=0,
                array_end=0,
            )
        )

    validation = validate_tags(tags)
    csv_text = generate_tag_csv(tags, output_path=output_csv_path)
    return {
        "ok": validation.valid,
        "protocol_id": int(protocol_id),
        "device_name": device_name,
        "converted_count": len(tags),
        "skipped_count": len(skipped),
        "skipped_schema_rows": skipped_schema_rows,
        "output_csv_path": str(output_csv_path) if output_csv_path else None,
        "validation": validation.to_dict(),
        "tags": [t.to_dict() for t in tags],
        "csv_preview": "\n".join(csv_text.splitlines()[:15]),
    }


# =============================================================================
# Message Database CSV
# =============================================================================


def generate_message_csv(
    messages: list[CmoreMessageRecord | dict[str, Any]],
    output_path: str | Path | None = None,
    *,
    warnings_out: list[str] | None = None,
) -> str:
    """Generate a C-more Message Database CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_NONNUMERIC, lineterminator="\r\n")
    writer.writerow(MESSAGE_CSV_HEADERS)
    for idx, item in enumerate(messages, start=1):
        if isinstance(item, CmoreMessageRecord):
            rec = item
        else:
            msg_num = (
                item.get("message_number")
                if item.get("message_number") is not None
                else item.get("MessageNumber")
                if item.get("MessageNumber") is not None
                else item.get("number")
                if item.get("number") is not None
                else item.get("num")
                if item.get("num") is not None
                else item.get("id", idx)
            )
            msg_txt = None
            for k in ("message_text", "MessageText", "text", "Text", "message", "Message"):
                if k in item and item[k] is not None:
                    msg_txt = str(item[k])
                    break
            if msg_txt is None:
                msg_txt = ""
            if not msg_txt.strip() and warnings_out is not None:
                warnings_out.append(
                    f"Row {idx} (MessageNumber={msg_num}): MessageText is empty "
                    "(pass 'message_text' or 'text')."
                )
            rec = CmoreMessageRecord(
                message_number=int(msg_num),
                message_text=msg_txt,
                text_color=str(item.get("text_color", item.get("TextColor", "Black"))),
                back_color=str(item.get("back_color", item.get("BackColor", "White"))),
                font=str(item.get("font", item.get("Font", "Arial"))),
                font_size=int(item.get("font_size", item.get("FontSize", 12))),
                bold=int(item.get("bold", item.get("Bold", 0))),
            )
        writer.writerow(
            [
                rec.message_number,
                rec.message_text,
                rec.text_color,
                rec.back_color,
                rec.font,
                rec.font_size,
                rec.bold,
            ]
        )
    content = buf.getvalue()
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(content.encode("utf-8"))
    return content


def parse_message_csv(csv_text_or_path: str | Path) -> list[CmoreMessageRecord]:
    """Parse a C-more Message Database CSV."""
    if isinstance(csv_text_or_path, Path) or (
        isinstance(csv_text_or_path, str)
        and "\n" not in csv_text_or_path
        and Path(csv_text_or_path).is_file()
    ):
        text = Path(csv_text_or_path).read_text(encoding="utf-8-sig", errors="replace")
    else:
        text = str(csv_text_or_path)

    reader = csv.DictReader(io.StringIO(text))
    records: list[CmoreMessageRecord] = []
    for row in reader:
        norm = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        if not norm.get("MessageNumber"):
            continue
        records.append(
            CmoreMessageRecord(
                message_number=int(norm["MessageNumber"]),
                message_text=norm.get("MessageText", ""),
                text_color=norm.get("TextColor", "Black"),
                back_color=norm.get("BackColor", "White"),
                font=norm.get("Font", "Arial"),
                font_size=int(norm.get("FontSize") or 12),
                bold=int(norm.get("Bold") or 0),
            )
        )
    return records


# =============================================================================
# Event Manager Database CSV
# =============================================================================


def generate_event_csv(
    events: list[CmoreEventRecord | dict[str, Any]],
    output_path: str | Path | None = None,
) -> str:
    """Generate a C-more Event Manager Database CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_NONNUMERIC, lineterminator="\r\n")
    writer.writerow(EVENT_CSV_HEADERS)
    for idx, item in enumerate(events, start=1):
        if isinstance(item, CmoreEventRecord):
            rec = item
        else:
            ev_name = str(
                item.get("event_name", item.get("EventName", item.get("name", f"Event_{idx}")))
            )
            trig_type = str(item.get("trigger_type", item.get("TriggerType", "Tag")))
            t_name = str(
                item.get(
                    "tag_name",
                    item.get("TagName", item.get("trigger_tag", item.get("tag", ""))),
                )
            )
            if trig_type.strip().lower() == "tag" and not t_name.strip():
                raise ValueError(
                    f"Event[{idx}] ({ev_name!r}) requires a non-empty 'tag_name' (or alias 'trigger_tag'/'tag')."
                )
            act_target = str(
                item.get(
                    "action_target",
                    item.get(
                        "ActionTarget",
                        item.get(
                            "alarm_message",
                            item.get("alarm_text", item.get("message", item.get("text", ""))),
                        ),
                    ),
                )
            )
            rec = CmoreEventRecord(
                event_name=ev_name,
                trigger_type=trig_type,
                tag_name=t_name,
                condition=str(item.get("condition", item.get("Condition", "=="))),
                value=str(item.get("value", item.get("Value", "1"))),
                action_type=str(item.get("action_type", item.get("ActionType", "Alarm"))),
                action_target=act_target,
                message_number=int(item.get("message_number", item.get("MessageNumber", 0)) or 0),
                alarm_enabled=int(item.get("alarm_enabled", item.get("AlarmEnabled", 1))),
                log_enabled=int(item.get("log_enabled", item.get("LogEnabled", 1))),
            )
        writer.writerow(
            [
                rec.event_name,
                rec.trigger_type,
                rec.tag_name,
                rec.condition,
                rec.value,
                rec.action_type,
                rec.action_target,
                rec.message_number,
                rec.alarm_enabled,
                rec.log_enabled,
            ]
        )
    content = buf.getvalue()
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(content.encode("utf-8"))
    return content


# =============================================================================
# HMI Screen Layout Blueprint Generator
# =============================================================================


def generate_screen_layout_plan(
    panel_model: str,
    screen_name: str,
    objects: list[dict[str, Any]],
    *,
    portrait: bool = False,
    header_height: int = 44,
    footer_height: int = 52,
    margin: int = 12,
    gap: int = 10,
    grid_snap: int = 4,
) -> dict[str, Any]:
    """Compute a clean, non-overlapping grid-aligned HMI layout for any C-more EA7 panel."""
    norm_model = panel_model.strip().upper()
    spec = CMORE_PANEL_MODELS.get(norm_model)
    if not spec:
        raise ValueError(
            f"Unknown EA7 panel_model {panel_model!r}. Valid models: {', '.join(CMORE_PANEL_MODELS)}."
        )
    if portrait:
        raise ValueError(
            f"C-more EA7 panels ({norm_model}) are Landscape-only in C-more Ver 2.78 SP2 "
            f"(portrait=True is only supported on EA9 panels in C-more Ver 6.8)."
        )
    w, h = int(spec["width"]), int(spec["height"])

    def _snap(val: int) -> int:
        return max(0, (val // grid_snap) * grid_snap)

    work_top = header_height + margin
    work_bottom = h - footer_height - margin
    work_left = margin
    work_right = w - margin

    placements: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []

    cursor_x = work_left
    cursor_y = work_top
    row_height = 0

    for idx, obj in enumerate(objects):
        raw_type = obj.get("object_type", obj.get("type", "Pushbutton"))
        try:
            obj_type = resolve_hmi_object_type(raw_type)
        except ValueError:
            obj_type = str(raw_type)
        defaults = CMORE_HMI_OBJECTS.get(obj_type, {"default_w": 100, "default_h": 50, "category": "Custom"})
        ow = _snap(int(obj.get("width", obj.get("w", defaults["default_w"]))))
        oh = _snap(int(obj.get("height", obj.get("h", defaults["default_h"]))))

        if cursor_x + ow > work_right and cursor_x > work_left:
            cursor_x = work_left
            cursor_y = _snap(cursor_y + row_height + gap)
            row_height = 0

        placed = {
            "index": idx,
            "object_type": obj_type,
            "label": str(obj.get("label", f"{obj_type}_{idx + 1}")),
            "tag_name": str(obj.get("tag_name", obj.get("tag", ""))),
            "x": cursor_x,
            "y": cursor_y,
            "width": ow,
            "height": oh,
            "center_x": cursor_x + ow // 2,
            "center_y": cursor_y + oh // 2,
        }

        if cursor_y + oh > work_bottom:
            overflow.append(placed)
        else:
            placements.append(placed)

        cursor_x = _snap(cursor_x + ow + gap)
        row_height = max(row_height, oh)

    return {
        "panel_model": norm_model,
        "orientation": "Landscape",
        "resolution": {"width": w, "height": h},
        "screen_name": screen_name,
        "header_rect": {"x": 0, "y": 0, "width": w, "height": header_height},
        "footer_rect": {"x": 0, "y": h - footer_height, "width": w, "height": footer_height},
        "placed_count": len(placements),
        "overflow_count": len(overflow),
        "placements": placements,
        "overflow": overflow,
    }
