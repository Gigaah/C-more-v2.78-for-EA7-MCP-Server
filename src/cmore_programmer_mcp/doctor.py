"""Diagnostic CLI (`cmore-mcp-doctor`) for C-more Programming Software Ver 2.78 SP2 MCP Server."""

from __future__ import annotations

import json
import sys

from .config import ServerConfig, discover_cmore_installation, list_cmore_projects
from .safety import SafetyManager


def main() -> int:
    cfg = ServerConfig.from_env()
    inst = discover_cmore_installation(cfg)
    safety = SafetyManager(cfg)
    projects = list_cmore_projects(cfg)

    report = {
        "installation": inst.model_dump(),
        "safety": safety.get_status(),
        "discovered_project_count": len(projects),
        "sample_projects": [p["name"] for p in projects[:10]],
        "python_version": sys.version,
    }
    print(json.dumps(report, indent=2))
    return 0 if inst.ea_pgm_exe else 1


if __name__ == "__main__":
    raise SystemExit(main())
