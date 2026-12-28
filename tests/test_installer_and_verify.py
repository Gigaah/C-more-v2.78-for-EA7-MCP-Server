"""Tests for Windows 11 installer verification, client config merging, and single-file .cmd bundle."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

from cmore_programmer_mcp.installer_verify import (
    evaluate_cmore_version,
    evaluate_windows_version,
    merge_mcp_client_config,
)


def test_evaluate_windows_version() -> None:
    assert evaluate_windows_version(system_name="Windows", version_str="10.0.22631")["status"] == "pass"
    assert evaluate_windows_version(system_name="Windows", version_str="10.0.19045")["status"] == "warn"
    assert evaluate_windows_version(system_name="Linux", version_str="6.8")["status"] == "warn"


def test_evaluate_cmore_version() -> None:
    ok = evaluate_cmore_version("2.78.2.0", ea_pgm_exe=r"C:\Program Files (x86)\AutomationDirect\C-more\EA-PGM.exe")
    assert ok["status"] == "pass"
    missing = evaluate_cmore_version(None, ea_pgm_exe=None)
    assert missing["status"] == "warn"


def test_merge_mcp_client_config_preserves_existing_and_no_bom(tmp_path: Path) -> None:
    cfg = tmp_path / "mcp_config.json"
    cfg.write_text(
        json.dumps({"mcpServers": {"domore-designer-brx": {"command": "python"}}}, indent=2),
        encoding="utf-8",
    )
    res = merge_mcp_client_config(
        cfg,
        server_name="cmore-programmer",
        entry={"command": r"C:\venv\python.exe", "args": ["-m", "cmore_programmer_mcp.server"]},
    )
    assert res["updated"] is True
    assert res["backup_path"] is not None
    raw = cfg.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")  # strictly UTF-8 without BOM
    loaded = json.loads(raw.decode("utf-8"))
    assert "domore-designer-brx" in loaded["mcpServers"]
    assert "cmore-programmer" in loaded["mcpServers"]


def test_single_file_cmd_bundle_integrity(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo_root / "scripts"))
    import build_installer_bundle as bib

    out = bib.build_all(repo_root, dist_dir=tmp_path)
    assert out["version"] == "V6.0"
    cmd_path = Path(out["single_file_installer"]["path"])
    notes_path = Path(out["revision_notes_and_hashes_file"])

    assert cmd_path.is_file()
    assert notes_path.is_file()
    assert list(tmp_path.glob("*.zip")) == []  # no standalone .zip

    # Pure ASCII + CRLF verification
    cmd_bytes = cmd_path.read_bytes()
    cmd_text = cmd_bytes.decode("ascii")
    assert "\r\n" in cmd_text
    assert cmd_text.count(bib.PAYLOAD_BEGIN) == 1
    assert cmd_text.count(bib.PAYLOAD_END) == 1

    # Extract embedded payload and verify SHA-256 + contents
    b64_part = cmd_text.split(bib.PAYLOAD_BEGIN, 1)[1].split(bib.PAYLOAD_END, 1)[0]
    zip_bytes = base64.b64decode("".join(b64_part.splitlines()))
    payload_sha = hashlib.sha256(zip_bytes).hexdigest()
    assert payload_sha == out["single_file_installer"]["embedded_payload_sha256"]

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "INSTALL.bat" in names
        assert "START_HERE.txt" in names
        assert "CHANGELOG.md" in names
        assert "LICENSE" in names
        assert "scripts/SmartInstaller.ps1" in names
        assert "src/cmore_programmer_mcp/server.py" in names
        assert "src/cmore_programmer_mcp/cmore_xls_recipe.py" in names

    # Verify revision notes contain exact SHA-256 hashes and are pure ASCII + CRLF
    notes_bytes = notes_path.read_bytes()
    notes_text = notes_bytes.decode("ascii")
    assert out["single_file_installer"]["sha256"] in notes_text
    assert payload_sha in notes_text
