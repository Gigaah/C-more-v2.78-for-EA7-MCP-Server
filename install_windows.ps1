<#
.SYNOPSIS
    One-click Windows 11 installer for C-more Programming Software Ver 2.78 SP2 MCP Server.
.DESCRIPTION
    1. Verifies Python 3.10+ on Windows 11 (rejecting Microsoft Store alias stubs)
    2. Creates an isolated .venv and installs cmore-programmer-mcp
    3. Runs cmore-mcp-verify & cmore-mcp-doctor
    4. Optionally merges Antigravity ~/.gemini/config/mcp_config.json (UTF-8 no BOM)
#>
param(
    [string]$PanelIp = "",
    [string]$PlcIp = "",
    [switch]$ConfigureAntigravity,
    [switch]$UseHttpBridge
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoRoot

Write-Host "=== C-more Programming Software Ver 2.78 SP2 MCP Server - Windows 11 Installer ===" -ForegroundColor Cyan

$PythonExe = $null
foreach ($cand in @("py.exe", "python.exe", "python3.exe")) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    try {
        if ($cand -eq "py.exe") {
            $resolved = & $cmd.Source -3 -c "import sys; print(sys.executable)" 2>$null
        } else {
            $resolved = $cmd.Source
        }
        if ($resolved -and ($resolved.ToLower() -notlike "*\microsoft\windowsapps\*")) {
            $ver = & $resolved -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
            if ($ver -match "^3\.(\d+)" -and [int]$Matches[1] -ge 10) {
                $PythonExe = $resolved.Trim()
                Write-Host "[OK] Found Python $ver ($PythonExe)" -ForegroundColor Green
                break
            }
        }
    } catch {}
}
if (-not $PythonExe) {
    throw "Python 3.10+ not found. Double-click C-more-2.78SP2-MCP-InstallerV6.2.cmd to auto-install Python 3.12."
}

$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "[*] Creating virtual environment at $VenvDir ..." -ForegroundColor Yellow
    & $PythonExe -m venv $VenvDir
}

Write-Host "[*] Upgrading pip and installing cmore-programmer-mcp..." -ForegroundColor Yellow
& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -e "."

Write-Host "`n[*] Running cmore-mcp-verify & cmore-mcp-doctor..." -ForegroundColor Cyan
& $VenvPython -m cmore_programmer_mcp.installer_verify
& $VenvPython -m cmore_programmer_mcp.doctor

if ($ConfigureAntigravity) {
    $AgyCfgPath = Join-Path $env:USERPROFILE ".gemini\config\mcp_config.json"
    $MergeArgs = @(
        "-m", "cmore_programmer_mcp.installer_verify",
        "--merge-client-config", $AgyCfgPath,
        "--python-exe", $VenvPython
    )
    if ($UseHttpBridge) {
        $MergeArgs += @("--http-url", "http://127.0.0.1:8766/mcp")
    } else {
        if ($PanelIp -ne "") { $MergeArgs += @("--panel-ip", $PanelIp) }
        if ($PlcIp -ne "")   { $MergeArgs += @("--plc-ip", $PlcIp) }
    }
    & $VenvPython @MergeArgs | Out-Null
    Write-Host "`n[OK] Updated Antigravity MCP config at: $AgyCfgPath" -ForegroundColor Green
}

Write-Host "`n=== Installation Complete ===" -ForegroundColor Green
