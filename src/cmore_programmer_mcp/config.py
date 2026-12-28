"""Configuration and Windows 11 auto-discovery for C-more Programming Software Ver 2.78 SP2 (EA7 Series)."""

from __future__ import annotations

import ctypes
import os
import platform as _platform
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class CmoreInstallation(BaseModel):
    """Discovered paths and runtime info for C-more Ver 2.78 SP2 on Windows 11."""

    platform: str = Field(default_factory=_platform.system)
    os_release: str = Field(default_factory=_platform.release)
    is_windows: bool = Field(default_factory=lambda: sys.platform == "win32")
    install_dir: str | None = None
    ea_pgm_exe: str | None = None
    ea_pgm_version: str | None = None
    ea_run_exe: str | None = None
    ea_run_version: str | None = None
    ea_recovery_exe: str | None = None
    projects_dir: str | None = None
    virtualstore_dir: str | None = None
    virtualstore_projects_dir: str | None = None
    driver_dir: str | None = None
    device_ini: str | None = None
    protocol_format_ini: str | None = None
    hmi_type_ini: str | None = None
    ea_ini: str | None = None
    object_list_dir: str | None = None
    help_chm: str | None = None
    docs_pdf: str | None = None
    firmware_dir: str | None = None
    process_elevated: bool | None = None
    discovery_notes: list[str] = Field(default_factory=list)


class ServerConfig(BaseModel):
    """Top-level configuration for the C-more Programmer MCP server."""

    target_version: str = "2.78.2"
    ea_pgm_exe: str | None = None
    ea_run_exe: str | None = None
    install_dir: str | None = None
    projects_dir: str | None = None
    default_panel_ip: str | None = None
    default_plc_ip: str | None = None
    backup_root: str | None = None
    audit_log_path: str | None = None
    require_live_panel_confirmation: bool = True
    auto_backup_before_write: bool = True
    read_only_mode: bool = False
    uia_timeout_seconds: float = 15.0
    uia_backend: str = "auto"

    @classmethod
    def from_env(cls) -> ServerConfig:
        """Load server configuration from environment variables."""

        def _env_bool(name: str, default: bool) -> bool:
            raw = os.environ.get(name)
            if raw is None:
                return default
            return raw.strip().lower() in {"1", "true", "yes", "on"}

        def _env_float(name: str, default: float) -> float:
            raw = os.environ.get(name)
            if raw is None:
                return default
            try:
                return float(raw.strip())
            except ValueError:
                return default

        home_cfg = Path.home() / ".cmore-programmer-mcp"
        return cls(
            target_version=os.environ.get("CMORE_TARGET_VERSION", "2.78.2"),
            ea_pgm_exe=os.environ.get("CMORE_EXE_PATH") or None,
            ea_run_exe=os.environ.get("CMORE_SIM_EXE_PATH") or None,
            install_dir=os.environ.get("CMORE_INSTALL_DIR") or None,
            projects_dir=os.environ.get("CMORE_PROJECTS_DIR") or None,
            default_panel_ip=os.environ.get("CMORE_PANEL_IP") or None,
            default_plc_ip=os.environ.get("BRX_PLC_IP") or os.environ.get("CMORE_PLC_IP") or None,
            backup_root=os.environ.get("CMORE_BACKUP_DIR", str(home_cfg / "backups")),
            audit_log_path=os.environ.get("CMORE_AUDIT_LOG", str(home_cfg / "audit.jsonl")),
            require_live_panel_confirmation=_env_bool("CMORE_REQUIRE_CONFIRM", True),
            auto_backup_before_write=_env_bool("CMORE_AUTO_BACKUP", True),
            read_only_mode=_env_bool("CMORE_READONLY", False),
            uia_timeout_seconds=_env_float("CMORE_UIA_TIMEOUT", 15.0),
            uia_backend=os.environ.get("CMORE_UIA_BACKEND", "auto"),
        )


def is_process_elevated() -> bool | None:
    """Return True if running elevated (Administrator) on Windows, else False/None."""
    if sys.platform != "win32":
        return None
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return None


def get_windows_file_version(exe_path: Path) -> str | None:
    """Read PE FileVersion from a Windows executable using version.dll."""
    if sys.platform != "win32" or not exe_path.is_file():
        return None
    try:
        version_dll = ctypes.WinDLL("version", use_last_error=True)
        path_str = str(exe_path)
        size = version_dll.GetFileVersionInfoSizeW(path_str, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(path_str, 0, size, buf):
            return None
        val_ptr = ctypes.c_void_p()
        val_len = ctypes.c_uint()
        if not version_dll.VerQueryValueW(
            buf, "\\", ctypes.byref(val_ptr), ctypes.byref(val_len)
        ):
            return None

        class VSFixedFileInfo(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.c_uint32),
                ("dwStrucVersion", ctypes.c_uint32),
                ("dwFileVersionMS", ctypes.c_uint32),
                ("dwFileVersionLS", ctypes.c_uint32),
                ("dwProductVersionMS", ctypes.c_uint32),
                ("dwProductVersionLS", ctypes.c_uint32),
                ("dwFileFlagsMask", ctypes.c_uint32),
                ("dwFileFlags", ctypes.c_uint32),
                ("dwFileOS", ctypes.c_uint32),
                ("dwFileType", ctypes.c_uint32),
                ("dwFileSubtype", ctypes.c_uint32),
                ("dwFileDateMS", ctypes.c_uint32),
                ("dwFileDateLS", ctypes.c_uint32),
            ]

        info = ctypes.cast(val_ptr, ctypes.POINTER(VSFixedFileInfo)).contents
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        build = (info.dwFileVersionLS >> 16) & 0xFFFF
        rev = info.dwFileVersionLS & 0xFFFF
        return f"{major}.{minor}.{build}.{rev}"
    except Exception:
        return None


def discover_cmore_installation(config: ServerConfig | None = None) -> CmoreInstallation:
    """Locate C-more Programming Software Ver 2.78 SP2 executables, drivers, and project dirs."""
    cfg = config or ServerConfig.from_env()
    inst = CmoreInstallation(process_elevated=is_process_elevated())
    notes: list[str] = []

    explicit_dirs: list[Path] = []
    if cfg.ea_pgm_exe:
        explicit_dirs.append(Path(cfg.ea_pgm_exe).parent)
    if cfg.install_dir:
        explicit_dirs.append(Path(cfg.install_dir))

    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    auto_dirs: list[Path] = [
        Path(pf86) / "AutomationDirect" / "C-more",
        Path(pf) / "AutomationDirect" / "C-more",
        Path(r"C:\AutomationDirect\C-more"),
        Path(r"C:\C-more"),
    ]

    install_dir: Path | None = None
    for cand in explicit_dirs:
        if (cand / "EA-PGM.exe").is_file():
            install_dir = cand
            break

    if install_dir is None:
        for cand in auto_dirs:
            exe_cand = cand / "EA-PGM.exe"
            if exe_cand.is_file():
                ver_cand = get_windows_file_version(exe_cand)
                # Never mistake an EA9 Ver 6.x installation for EA7 Ver 2.78 SP2 during auto-discovery!
                if ver_cand and ver_cand.startswith("6."):
                    continue
                install_dir = cand
                break

    if install_dir:
        inst.install_dir = str(install_dir)
        ea_pgm = install_dir / "EA-PGM.exe"
        inst.ea_pgm_exe = str(ea_pgm)
        inst.ea_pgm_version = get_windows_file_version(ea_pgm)
        if inst.ea_pgm_version and not inst.ea_pgm_version.startswith("2.78"):
            notes.append(
                f"Detected EA-PGM.exe version {inst.ea_pgm_version}; "
                f"target version is {cfg.target_version} (Ver 2.78 SP2)."
            )

        ea_run = install_dir / "EA-Run.exe"
        if ea_run.is_file():
            inst.ea_run_exe = str(ea_run)
            inst.ea_run_version = get_windows_file_version(ea_run)

        ea_rec = install_dir / "EA-Recovery.exe"
        if ea_rec.is_file():
            inst.ea_recovery_exe = str(ea_rec)

        proj_dir = install_dir / "Project"
        if proj_dir.is_dir():
            inst.projects_dir = str(proj_dir)

        drv_dir = install_dir / "Driver"
        if drv_dir.is_dir():
            inst.driver_dir = str(drv_dir)
            if (drv_dir / "DEVICE.INI").is_file():
                inst.device_ini = str(drv_dir / "DEVICE.INI")
            if (drv_dir / "ProtocolFormat.ini").is_file():
                inst.protocol_format_ini = str(drv_dir / "ProtocolFormat.ini")

        if (install_dir / "HMIType.ini").is_file():
            inst.hmi_type_ini = str(install_dir / "HMIType.ini")
        if (install_dir / "EA_.ini").is_file():
            inst.ea_ini = str(install_dir / "EA_.ini")

        obj_dir = install_dir / "ObjectList"
        if obj_dir.is_dir():
            inst.object_list_dir = str(obj_dir)

        if (install_dir / "EA-HELP.chm").is_file():
            inst.help_chm = str(install_dir / "EA-HELP.chm")
        if (install_dir / "EA-DOCS.pdf").is_file():
            inst.docs_pdf = str(install_dir / "EA-DOCS.pdf")
        if (install_dir / "Firmware").is_dir():
            inst.firmware_dir = str(install_dir / "Firmware")
    else:
        notes.append(
            "EA-PGM.exe not found in default AutomationDirect C-more paths. "
            "Set CMORE_EXE_PATH or CMORE_INSTALL_DIR."
        )

    # Check Windows UAC VirtualStore where standard-user C-more 2.78 writes projects/logs
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        vs_base = Path(local_app) / "VirtualStore" / "Program Files (x86)" / "AutomationDirect" / "C-more"
        if vs_base.is_dir():
            inst.virtualstore_dir = str(vs_base)
            vs_proj = vs_base / "Project"
            if vs_proj.is_dir():
                inst.virtualstore_projects_dir = str(vs_proj)
                notes.append(
                    "Detected Windows UAC VirtualStore C-more Project directory; "
                    "standard-user saves under Program Files redirect here."
                )

    if cfg.projects_dir and Path(cfg.projects_dir).is_dir():
        inst.projects_dir = cfg.projects_dir

    inst.discovery_notes = notes
    return inst


def list_cmore_projects(
    config: ServerConfig | None = None,
    extra_dirs: list[str] | None = None,
    include_ea9_projects: bool = False,
) -> list[dict[str, Any]]:
    """List C-more .eap project files across install Project/, VirtualStore, Public/User Documents, and extra_dirs."""
    inst = discover_cmore_installation(config)
    search_dirs: list[tuple[str, Path]] = []

    if extra_dirs:
        for d in extra_dirs:
            p = Path(d)
            if p.is_dir():
                search_dirs.append(("custom", p))
    if inst.virtualstore_projects_dir:
        search_dirs.append(("virtualstore", Path(inst.virtualstore_projects_dir)))
    if inst.projects_dir:
        search_dirs.append(("program_files", Path(inst.projects_dir)))

    pub = os.environ.get("PUBLIC", r"C:\Users\Public")
    for pub_sub in (
        Path(pub) / "Documents" / "AutomationDirect" / "C-more",
        Path(pub) / "Documents" / "C-more",
    ):
        if pub_sub.is_dir():
            search_dirs.append(("public_documents", pub_sub))

    docs = Path.home() / "Documents"
    if docs.is_dir():
        for doc_sub in (docs / "AutomationDirect" / "C-more", docs / "C-more"):
            if doc_sub.is_dir():
                search_dirs.append(("user_cmore_documents", doc_sub))
        search_dirs.append(("documents", docs))

    exts = ("*.eap", "*.eap9") if include_ea9_projects else ("*.eap",)
    seen: set[str] = set()
    results: list[dict[str, Any]] = []
    for source, root in search_dirs:
        for ext in exts:
            pattern = ext if source == "documents" else f"**/{ext}"
            try:
                for fp in sorted(root.glob(pattern)):
                    if not fp.is_file():
                        continue
                    key = str(fp.resolve()).lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    st = fp.stat()
                    results.append(
                        {
                            "name": fp.name,
                            "path": str(fp),
                            "extension": fp.suffix.lower(),
                            "series": "EA9" if fp.suffix.lower() == ".eap9" else "EA7",
                            "source": source,
                            "size_bytes": st.st_size,
                            "modified_epoch": st.st_mtime,
                            "is_sample": fp.name.lower().startswith("sample_"),
                        }
                    )
            except OSError:
                continue
    return results
