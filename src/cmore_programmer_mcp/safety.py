"""Industrial safety guardrails, pre-write backups, and audit logging for C-more HMI operations."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ServerConfig


class SafetyViolationError(RuntimeError):
    """Raised when a live-HMI-panel or destructive operation is blocked by safety policy."""


class SafetyManager:
    """Enforces confirmation locks, read-only mode, backups, and JSONL audit logs."""

    SIMULATOR_TARGETS = {"simulator", "ea-run", "earun", "127.0.0.1", "localhost", "::1"}

    def __init__(self, config: ServerConfig) -> None:
        self.config = config
        self.require_live_panel_confirmation = config.require_live_panel_confirmation
        self.auto_backup_before_write = config.auto_backup_before_write
        self.read_only_mode = config.read_only_mode
        self.backup_root = Path(
            config.backup_root or (Path.home() / ".cmore-programmer-mcp" / "backups")
        )
        self.audit_log_path = Path(
            config.audit_log_path or (Path.home() / ".cmore-programmer-mcp" / "audit.jsonl")
        )

    def is_simulator_target(self, target: str | None) -> bool:
        """Return True if the target clearly refers to the local C-more Simulator (EA-Run.exe)."""
        if not target:
            return False
        norm = target.strip().lower()
        return norm in self.SIMULATOR_TARGETS or "sim" in norm

    def check_write_allowed(
        self,
        action: str,
        *,
        target: str | None = None,
        confirm_live_panel: bool = False,
        is_live_panel_action: bool = True,
    ) -> None:
        """Verify that an operation is allowed under the current safety policy."""
        if self.read_only_mode:
            self.record_audit(
                action,
                target=target,
                status="blocked_readonly",
                details={"confirm_live_panel": confirm_live_panel},
            )
            raise SafetyViolationError(
                f"Operation '{action}' blocked: MCP server is in READ-ONLY mode "
                "(disable via cmore_configure_safety or unset CMORE_READONLY)."
            )

        if (
            is_live_panel_action
            and self.require_live_panel_confirmation
            and not confirm_live_panel
            and not self.is_simulator_target(target)
        ):
            self.record_audit(
                action,
                target=target,
                status="blocked_needs_confirmation",
                details={"reason": "confirm_live_panel is False"},
            )
            raise SafetyViolationError(
                f"SAFETY INTERLOCK: '{action}' affects a live C-more HMI panel (target={target!r}). "
                "Test in C-more Project Simulator (EA-Run.exe) first, verify machine/operator safety, "
                "and re-invoke with confirm_live_panel=True to proceed."
            )

    def backup_file(self, file_path: str | Path, reason: str = "pre_write") -> str | None:
        """Create a timestamped backup copy of an existing .eap/.csv/.ini file."""
        if not self.auto_backup_before_write:
            return None
        src = Path(file_path)
        if not src.is_file():
            return None

        self.backup_root.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_reason = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in reason)
        dst = self.backup_root / f"{src.stem}__{ts}__{safe_reason}{src.suffix}"
        shutil.copy2(src, dst)
        self.record_audit(
            "backup_file",
            target=str(src),
            status="ok",
            details={"backup_path": str(dst), "reason": reason},
        )
        return str(dst)

    def record_audit(
        self,
        action: str,
        *,
        target: str | None = None,
        status: str = "ok",
        details: dict[str, Any] | None = None,
    ) -> None:
        """Append a structured JSONL audit event."""
        try:
            self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "action": action,
                "target": target,
                "status": status,
                "details": details or {},
            }
            with self.audit_log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, default=str) + "\n")
        except OSError:
            pass

    def get_status(self) -> dict[str, Any]:
        """Return current safety configuration and audit entry count."""
        audit_entries = 0
        if self.audit_log_path.is_file():
            try:
                with self.audit_log_path.open("r", encoding="utf-8") as fh:
                    audit_entries = sum(1 for _ in fh)
            except OSError:
                audit_entries = -1
        return {
            "read_only_mode": self.read_only_mode,
            "require_live_panel_confirmation": self.require_live_panel_confirmation,
            "auto_backup_before_write": self.auto_backup_before_write,
            "backup_root": str(self.backup_root),
            "audit_log_path": str(self.audit_log_path),
            "audit_entries": audit_entries,
        }
