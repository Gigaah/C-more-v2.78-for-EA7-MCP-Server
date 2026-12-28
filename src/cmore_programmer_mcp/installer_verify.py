"""Post-install verification, Windows 11 / C-more 2.78 SP2 checks, and safe AI client config merger.

Invoked automatically at Stage 6 of the Windows 11 Guided Smart Installer (and usable standalone via
`cmore-mcp-verify` or `python -m cmore_programmer_mcp.installer_verify`).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import platform
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .config import ServerConfig, discover_cmore_installation, is_process_elevated

AUTOMATIONDIRECT_CMORE_URL = "https://www.automationdirect.com/c-more/software"
EXPECTED_TOOL_COUNT = 91
EXPECTED_RESOURCE_COUNT = 4
EXPECTED_PROMPT_COUNT = 3


def evaluate_windows_version(
    *,
    system_name: str | None = None,
    version_str: str | None = None,
) -> dict[str, Any]:
    """Evaluate whether the host OS meets the Windows 11 target (build >= 22000)."""
    sys_name = system_name if system_name is not None else platform.system()
    ver_str = version_str if version_str is not None else platform.version()

    if sys_name.lower() != "windows":
        return {
            "name": "windows_version",
            "status": "warn",
            "os": f"{sys_name} {ver_str}",
            "build": None,
            "is_windows_11": False,
            "message": (
                f"Running on {sys_name} (non-Windows). Offline CSV/XLS/Recipe/tag/layout tools work here, "
                "while C-more EA-PGM.exe UI automation requires Windows 11."
            ),
        }

    parts = [int(x) for x in re.findall(r"\d+", ver_str)]
    major = parts[0] if len(parts) >= 1 else 0
    build = parts[2] if len(parts) >= 3 else (parts[-1] if parts else 0)

    if major >= 10 and build >= 22000:
        return {
            "name": "windows_version",
            "status": "pass",
            "os": f"Windows 11 (Build {build})",
            "build": build,
            "is_windows_11": True,
            "message": f"Windows 11 Build {build} verified.",
        }
    if major >= 10 and build >= 10240:
        return {
            "name": "windows_version",
            "status": "warn",
            "os": f"Windows 10 (Build {build})",
            "build": build,
            "is_windows_11": False,
            "message": f"Windows 10 Build {build} detected; Windows 11 (Build 22000+) is recommended.",
        }
    return {
        "name": "windows_version",
        "status": "fail",
        "os": f"Windows ({ver_str})",
        "build": build,
        "is_windows_11": False,
        "message": f"Unsupported Windows version ({ver_str}). Windows 11 (Build 22000+) is required.",
    }


def evaluate_cmore_version(
    detected_version: str | None,
    *,
    ea_pgm_exe: str | None = None,
    target_version: str = "2.78.2",
) -> dict[str, Any]:
    """Classify discovered EA-PGM.exe PE file version against Ver 2.78 SP2 (2.78.2.0)."""
    if not ea_pgm_exe:
        return {
            "name": "cmore_software",
            "status": "warn",
            "detected_version": None,
            "target_version": target_version,
            "ea_pgm_exe": None,
            "message": (
                f"C-more Programming Software Ver 2.78 SP2 (EA-PGM.exe) was not found. "
                f"Install from {AUTOMATIONDIRECT_CMORE_URL} or set CMORE_EXE_PATH."
            ),
        }

    if not detected_version:
        return {
            "name": "cmore_software",
            "status": "warn",
            "detected_version": None,
            "target_version": target_version,
            "ea_pgm_exe": ea_pgm_exe,
            "message": f"Found EA-PGM.exe at {ea_pgm_exe}, but PE FileVersion could not be read.",
        }

    norm = detected_version.strip()
    parts = [int(x) for x in re.findall(r"\d+", norm)]
    maj_min = tuple(parts[:2]) if len(parts) >= 2 else (0, 0)
    if maj_min == (2, 78):
        return {
            "name": "cmore_software",
            "status": "pass",
            "detected_version": norm,
            "target_version": target_version,
            "ea_pgm_exe": ea_pgm_exe,
            "message": f"C-more Programming Software Ver 2.78 SP2 verified (v{norm}) at {ea_pgm_exe}.",
        }
    return {
        "name": "cmore_software",
        "status": "warn",
        "detected_version": norm,
        "target_version": target_version,
        "ea_pgm_exe": ea_pgm_exe,
        "message": f"C-more v{norm} detected at {ea_pgm_exe} (target: Ver 2.78 SP2 / 2.78.2.0).",
    }


def check_python_dependencies() -> dict[str, Any]:
    """Verify all required Python, BIFF8 XLS, and Windows 11 UIA packages import cleanly."""
    required = [
        ("mcp", "mcp.server.fastmcp"),
        ("pydantic", "pydantic"),
        ("pillow", "PIL.Image"),
        ("xlrd", "xlrd"),
        ("xlwt", "xlwt"),
        ("cmore_programmer_mcp", "cmore_programmer_mcp.server"),
    ]
    if sys.platform == "win32":
        required.extend(
            [
                ("pywinauto", "pywinauto"),
                ("pywin32", "win32gui"),
                ("comtypes", "comtypes"),
            ]
        )

    installed: dict[str, str] = {}
    missing: list[str] = []
    for label, mod_name in required:
        try:
            mod = importlib.import_module(mod_name)
            top = importlib.import_module(mod_name.split(".")[0])
            ver = getattr(top, "__version__", getattr(mod, "__version__", "ok"))
            installed[label] = str(ver)
        except Exception as exc:
            missing.append(f"{label} ({exc})")

    status = "pass" if not missing else "fail"
    return {
        "name": "python_dependencies",
        "status": status,
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "installed": installed,
        "missing": missing,
        "message": (
            f"All {len(installed)} required Python packages verified."
            if status == "pass"
            else f"Missing or broken Python packages: {', '.join(missing)}"
        ),
    }


def check_cmore_runasadmin(ea_pgm_exe: str | None) -> dict[str, Any]:
    """Check Windows AppCompatFlags Registry for RUNASADMIN compatibility layer on EA-PGM.exe."""
    if sys.platform != "win32" or not ea_pgm_exe:
        return {"run_as_admin_flagged": False, "details": None}
    try:
        import winreg

        norm_target = str(Path(ea_pgm_exe)).lower()
        for hive, subkey in [
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"),
        ]:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    idx = 0
                    while True:
                        try:
                            val_name, val_data, _ = winreg.EnumValue(key, idx)
                            idx += 1
                        except OSError:
                            break
                        if val_name.lower() == norm_target and "runasadmin" in str(val_data).lower():
                            return {"run_as_admin_flagged": True, "details": f"AppCompatFlags={val_data!r}"}
            except OSError:
                continue
    except Exception:
        pass
    return {"run_as_admin_flagged": False, "details": None}


async def _run_mcp_stdio_selftest_async(timeout_seconds: float = 20.0) -> dict[str, Any]:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "cmore_programmer_mcp.server"],
    )

    async def _probe() -> dict[str, Any]:
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init = await session.initialize()
                tools_resp = await session.list_tools()
                res_resp = await session.list_resources()
                prompts_resp = await session.list_prompts()

                panel = await session.call_tool("cmore_lookup_panel_models", {"model": "EA7-T10C"})
                val = await session.call_tool(
                    "cmore_validate_tags",
                    {
                        "tags": [
                            {
                                "protocol_id": 2510,
                                "device_name": "DEV001",
                                "tag_name": "Motor_Run",
                                "data_type": "Discrete",
                                "address": "Y0",
                            }
                        ]
                    },
                )
                panel_data = json.loads(panel.content[0].text)
                val_data = json.loads(val.content[0].text)

                tool_count = len(tools_resp.tools)
                res_count = len(res_resp.resources)
                prompt_count = len(prompts_resp.prompts)
                ok = (
                    tool_count == EXPECTED_TOOL_COUNT
                    and res_count == EXPECTED_RESOURCE_COUNT
                    and prompt_count == EXPECTED_PROMPT_COUNT
                    and not panel.isError
                    and not val.isError
                    and panel_data.get("width") == 640
                    and val_data.get("valid") is True
                )
                return {
                    "name": "mcp_stdio_selftest",
                    "status": "pass" if ok else "fail",
                    "server_name": init.serverInfo.name,
                    "tools": tool_count,
                    "resources": res_count,
                    "prompts": prompt_count,
                    "message": (
                        f"Live MCP stdio handshake PASSED: {tool_count} tools, "
                        f"{res_count} resources, {prompt_count} prompts verified."
                        if ok
                        else f"MCP self-test mismatch: tools={tool_count} (expected {EXPECTED_TOOL_COUNT}), resources={res_count}, prompts={prompt_count}."
                    ),
                }

    return await asyncio.wait_for(_probe(), timeout=timeout_seconds)


def run_live_mcp_selftest(timeout_seconds: float = 20.0) -> dict[str, Any]:
    """Spawn the MCP server over real stdio and verify JSON-RPC initialization + tool execution."""
    try:
        return asyncio.run(_run_mcp_stdio_selftest_async(timeout_seconds=timeout_seconds))
    except Exception as exc:
        return {
            "name": "mcp_stdio_selftest",
            "status": "fail",
            "message": f"Live MCP stdio self-test failed: {exc}",
        }


def merge_mcp_client_config(
    config_path: str | Path,
    *,
    server_name: str = "cmore-programmer",
    entry: dict[str, Any],
    backup: bool = True,
) -> dict[str, Any]:
    """Safely merge an MCP server entry into an AI client JSON config (UTF-8 without BOM)."""
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    backup_path: str | None = None
    data: dict[str, Any] = {}
    if path.is_file():
        if backup:
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            bkp = path.with_name(f"{path.name}.{ts}.bak")
            shutil.copy2(path, bkp)
            backup_path = str(bkp)
        raw_text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
        if raw_text:
            try:
                loaded = json.loads(raw_text)
                if isinstance(loaded, dict):
                    data = loaded
            except json.JSONDecodeError:
                data = {}

    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers

    servers[server_name] = entry
    rendered = json.dumps(data, indent=2) + "\n"
    path.write_bytes(rendered.encode("utf-8"))
    return {
        "updated": True,
        "config_path": str(path),
        "backup_path": backup_path,
        "server_name": server_name,
        "entry": entry,
    }


def run_full_verification(
    *,
    ea_pgm_exe: str | None = None,
    panel_ip: str | None = None,
    plc_ip: str | None = None,
    skip_selftest: bool = False,
) -> dict[str, Any]:
    """Run complete post-install readiness verification and return structured scorecard."""
    cfg = ServerConfig.from_env()
    if ea_pgm_exe:
        cfg.ea_pgm_exe = ea_pgm_exe
    if panel_ip:
        cfg.default_panel_ip = panel_ip
    if plc_ip:
        cfg.default_plc_ip = plc_ip

    install = discover_cmore_installation(cfg)
    checks: list[dict[str, Any]] = [
        evaluate_windows_version(),
        check_python_dependencies(),
        evaluate_cmore_version(install.ea_pgm_version, ea_pgm_exe=install.ea_pgm_exe),
    ]

    companions = {
        "EA-Run.exe (Simulator)": install.ea_run_exe,
        "EA-Recovery.exe": install.ea_recovery_exe,
        "HMIType.ini": install.hmi_type_ini,
        "EA_.ini": install.ea_ini,
        "Driver\\DEVICE.INI": install.device_ini,
        "Projects Dir": install.projects_dir,
        "VirtualStore Projects": install.virtualstore_projects_dir,
    }
    found = {k: v for k, v in companions.items() if v}
    checks.append(
        {
            "name": "cmore_companions",
            "status": "pass" if install.ea_run_exe and install.device_ini else "warn",
            "found": found,
            "missing": [k for k, v in companions.items() if not v],
            "message": f"Found {len(found)}/{len(companions)} C-more Ver 2.78 SP2 companion tools/INIs.",
        }
    )

    uipi = check_cmore_runasadmin(install.ea_pgm_exe)
    checks.append(
        {
            "name": "uipi_alignment",
            "status": "warn" if uipi["run_as_admin_flagged"] else "pass",
            "process_elevated": is_process_elevated(),
            **uipi,
            "message": (
                "EA-PGM.exe has RUNASADMIN flag; use Elevated HTTP Bridge (port 8766)."
                if uipi["run_as_admin_flagged"]
                else "Standard unelevated UIPI alignment verified."
            ),
        }
    )

    if not skip_selftest:
        checks.append(run_live_mcp_selftest())

    failed = [c for c in checks if c["status"] == "fail"]
    warned = [c for c in checks if c["status"] == "warn"]
    return {
        "ok": len(failed) == 0,
        "summary": {
            "passed": sum(1 for c in checks if c["status"] == "pass"),
            "warnings": len(warned),
            "failed": len(failed),
        },
        "checks": checks,
    }


def _print_scorecard(report: dict[str, Any]) -> None:
    print("\n=== C-more Ver 2.78 SP2 (EA7) MCP Readiness Scorecard ===")
    for chk in report["checks"]:
        tag = {"pass": "[PASS]", "warn": "[WARN]", "fail": "[FAIL]"}.get(chk["status"], "[INFO]")
        print(f"  {tag:6s} {chk['name']:22s} : {chk['message']}")
    s = report["summary"]
    print(f"  Summary: {s['passed']} passed, {s['warnings']} warnings, {s['failed']} failed\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify C-more Ver 2.78 SP2 MCP Server installation.")
    parser.add_argument("--ea-pgm-exe", default=None, help="Explicit path to EA-PGM.exe")
    parser.add_argument("--panel-ip", default=None, help="Default C-more EA7 HMI panel IP")
    parser.add_argument("--plc-ip", default=None, help="Default BRX/Do-more PLC IP")
    parser.add_argument("--skip-selftest", action="store_true", help="Skip live stdio handshake test")
    parser.add_argument("--json-out", default=None, help="Write JSON scorecard report to this file")
    parser.add_argument("--merge-client-config", default=None, help="Merge MCP config into JSON file")
    parser.add_argument("--server-name", default="cmore-programmer", help="MCP server key name")
    parser.add_argument("--python-exe", default=sys.executable, help="Python executable for stdio entry")
    parser.add_argument("--http-url", default=None, help="Configure Streamable HTTP URL instead of stdio")
    args = parser.parse_args(argv)

    if args.merge_client_config:
        if args.http_url:
            entry: dict[str, Any] = {"url": args.http_url}
        else:
            env: dict[str, str] = {
                "CMORE_REQUIRE_CONFIRM": "true",
                "CMORE_AUTO_BACKUP": "true",
            }
            if args.panel_ip:
                env["CMORE_PANEL_IP"] = args.panel_ip
            if args.plc_ip:
                env["BRX_PLC_IP"] = args.plc_ip
            if args.ea_pgm_exe:
                env["CMORE_EXE_PATH"] = args.ea_pgm_exe
            entry = {
                "command": args.python_exe,
                "args": ["-m", "cmore_programmer_mcp.server"],
                "env": env,
            }
        res = merge_mcp_client_config(args.merge_client_config, server_name=args.server_name, entry=entry)
        print(json.dumps(res, indent=2))
        return 0

    report = run_full_verification(
        ea_pgm_exe=args.ea_pgm_exe,
        panel_ip=args.panel_ip,
        plc_ip=args.plc_ip,
        skip_selftest=args.skip_selftest,
    )
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    _print_scorecard(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
