<#
.SYNOPSIS
    Windows 11 Installer for C-more Programming Software Ver 2.78 SP2 MCP Server.
.DESCRIPTION
    6-stage interactive installer compatible with stock Windows 11 PowerShell 5.1 and PowerShell 7+.
    Shows dependency checks and stages upfront, verifies Windows 11 and C-more Ver 2.78 SP2
    (EA-PGM.exe PE version + EA-Run.exe Simulator + Driver\DEVICE.INI + UAC VirtualStore + UIPI
    RUNASADMIN flags), automatically acquires missing prerequisites (VC++ Runtime and Python 3.12
    via winget or direct official HTTPS fallback) with explicit user permission, installs the
    isolated environment, safely merges AI client MCP configs, creates Start Menu shortcuts, and
    runs a live end-to-end MCP stdio self-test scorecard.
#>
[CmdletBinding()]
param(
    [string]$SourceRoot = "",
    [string]$InstallDir = "",
    [string]$PanelIp = "",
    [string]$PlcIp = "",
    [switch]$Unattended
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {}

if (-not $SourceRoot -or -not (Test-Path $SourceRoot)) {
    $SourceRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
}

$AutomationDirectUrl = "https://www.automationdirect.com/c-more/software"
$PythonFallbackUrl   = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
$VcRedistFallbackUrl = "https://aka.ms/vs/17/release/vc_redist.x64.exe"

$TempLogPath = Join-Path $env:TEMP ("CmoreMCP_Install_" + (Get-Date -Format "yyyyMMdd_HHmmss") + ".log")
try { Start-Transcript -Path $TempLogPath -Force | Out-Null } catch {}

# ---------------------------------------------------------------------------
# Console UI Helpers (matches Do-more Designer MCP V4.3 conventions)
# ---------------------------------------------------------------------------

function Write-Banner {
    param([string]$Title)
    Write-Host ""
    Write-Host "========================================================================" -ForegroundColor Cyan
    Write-Host "  $Title" -ForegroundColor Cyan
    Write-Host "========================================================================" -ForegroundColor Cyan
}

function Write-Stage {
    param([int]$Number, [int]$Total, [string]$Name)
    Write-Host ""
    Write-Host "------------------------------------------------------------------------" -ForegroundColor DarkCyan
    Write-Host ("  STAGE {0}/{1}: {2}" -f $Number, $Total, $Name) -ForegroundColor White
    Write-Host "------------------------------------------------------------------------" -ForegroundColor DarkCyan
}

function Write-Ok   { param([string]$Msg) Write-Host "  [OK]   $Msg" -ForegroundColor Green }
function Write-Warn { param([string]$Msg) Write-Host "  [WARN] $Msg" -ForegroundColor Yellow }
function Write-Fail { param([string]$Msg) Write-Host "  [FAIL] $Msg" -ForegroundColor Red }
function Write-Info { param([string]$Msg) Write-Host "  [*]    $Msg" -ForegroundColor Gray }

function Ask-YesNo {
    param(
        [string]$Prompt,
        [bool]$DefaultYes = $true
    )
    if ($Unattended) { return $DefaultYes }
    while ($true) {
        Write-Host "  $Prompt [" -NoNewline
        if ($DefaultYes) {
            Write-Host "Y" -ForegroundColor Green -NoNewline
            Write-Host "/n]: " -NoNewline
        } else {
            Write-Host "y/" -NoNewline
            Write-Host "N" -ForegroundColor Green -NoNewline
            Write-Host "]: " -NoNewline
        }
        $ans = Read-Host
        if ([string]::IsNullOrWhiteSpace($ans)) { return $DefaultYes }
        $norm = $ans.Trim().ToLower()
        if ($norm -in @("y", "yes")) { return $true }
        if ($norm -in @("n", "no"))  { return $false }
        Write-Host "  Please enter Y or N." -ForegroundColor Yellow
    }
}

function Ask-Value {
    param(
        [string]$Prompt,
        [string]$Default = "",
        [string]$Suffix = ""
    )
    if ($Unattended) { return $Default }
    if ($Default -ne "") {
        Write-Host "  $Prompt [" -NoNewline
        Write-Host $Default -ForegroundColor Green -NoNewline
        if ($Suffix -ne "") {
            Write-Host "] $Suffix`: " -NoNewline
        } else {
            Write-Host "]: " -NoNewline
        }
    } else {
        if ($Suffix -ne "") {
            Write-Host "  $Prompt $Suffix`: " -NoNewline
        } else {
            Write-Host "  $Prompt`: " -NoNewline
        }
    }
    $ans = Read-Host
    if ([string]::IsNullOrWhiteSpace($ans)) { return $Default }
    return $ans.Trim()
}

function Refresh-SessionPath {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath    = [Environment]::GetEnvironmentVariable("Path", "User")
    $combined = @()
    if ($machinePath) { $combined += $machinePath }
    if ($userPath)    { $combined += $userPath }
    $env:Path = ($combined -join ";")
}

function Get-Windows11Info {
    $regPath = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    $props = Get-ItemProperty -Path $regPath -ErrorAction SilentlyContinue
    $buildNum = [Environment]::OSVersion.Version.Build
    if ($props -and $props.CurrentBuildNumber) {
        try { $buildNum = [int]$props.CurrentBuildNumber } catch {}
    }
    $displayVer = if ($props -and $props.DisplayVersion) { $props.DisplayVersion } else { "" }
    $ubr = if ($props -and $null -ne $props.UBR) { $props.UBR } else { 0 }
    $isWin11 = ($buildNum -ge 22000)
    $label = if ($isWin11) {
        "Windows 11 $displayVer (Build $buildNum.$ubr)"
    } elseif ($buildNum -ge 10240) {
        "Windows 10 $displayVer (Build $buildNum.$ubr)"
    } else {
        "Windows (Build $buildNum)"
    }
    return @{
        IsWindows11 = $isWin11
        Build       = $buildNum
        Label       = $label.Trim()
        Is64Bit     = [Environment]::Is64BitOperatingSystem
        Arch        = $env:PROCESSOR_ARCHITECTURE
        PSVersion   = $PSVersionTable.PSVersion.ToString()
    }
}

function Get-ExeVersionString {
    param([string]$ExePath)
    if (-not (Test-Path $ExePath)) { return $null }
    try {
        $vi = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($ExePath)
        return ("{0}.{1}.{2}.{3}" -f $vi.FileMajorPart, $vi.FileMinorPart, $vi.FileBuildPart, $vi.FilePrivatePart)
    } catch {
        return $null
    }
}

function Test-RunAsAdminLayer {
    param([string]$ExePath)
    if (-not $ExePath) { return $false }
    $norm = $ExePath.ToLower()
    foreach ($k in @(
        "HKCU:\Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers",
        "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"
    )) {
        if (Test-Path $k) {
            try {
                $item = Get-ItemProperty -Path $k -ErrorAction SilentlyContinue
                foreach ($p in $item.PSObject.Properties) {
                    if ($p.Name.ToLower() -eq $norm -and ($p.Value -as [string]) -match "RUNASADMIN") {
                        return $true
                    }
                }
            } catch {}
        }
    }
    return $false
}

function Find-CmoreSoftware {
    param([string]$CustomExePath = "")
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($CustomExePath -and (Test-Path $CustomExePath)) { $candidates.Add($CustomExePath) }
    foreach ($p in @(
        "C:\Program Files (x86)\AutomationDirect\C-more\EA-PGM.exe",
        "C:\Program Files\AutomationDirect\C-more\EA-PGM.exe",
        "C:\AutomationDirect\C-more\EA-PGM.exe",
        "C:\C-more\EA-PGM.exe"
    )) {
        if (Test-Path $p) { $candidates.Add($p) }
    }

    $bestExe = if ($candidates.Count -gt 0) { $candidates[0] } else { $null }
    $bestVer = if ($bestExe) { Get-ExeVersionString -ExePath $bestExe } else { $null }
    $instDir = if ($bestExe) { Split-Path -Parent $bestExe } else { $null }

    $companions = @{}
    if ($instDir) {
        $companions["EA-Run.exe"]       = Test-Path (Join-Path $instDir "EA-Run.exe")
        $companions["EA-Recovery.exe"]  = Test-Path (Join-Path $instDir "EA-Recovery.exe")
        $companions["HMIType.ini"]      = Test-Path (Join-Path $instDir "HMIType.ini")
        $companions["EA_.ini"]          = Test-Path (Join-Path $instDir "EA_.ini")
        $companions["Driver\DEVICE.INI"]= Test-Path (Join-Path $instDir "Driver\DEVICE.INI")
    }

    $vsProj = if ($env:LOCALAPPDATA) {
        $candVs = Join-Path $env:LOCALAPPDATA "VirtualStore\Program Files (x86)\AutomationDirect\C-more\Project"
        if (Test-Path $candVs) { $candVs } else { $null }
    } else { $null }

    return @{
        Found           = ($null -ne $bestExe)
        ExePath         = $bestExe
        Version         = $bestVer
        Is278Family     = ($null -ne $bestVer -and $bestVer -match "^2\.78(\.|$)")
        InstallDir      = $instDir
        VirtualStoreDir = $vsProj
        Companions      = $companions
        RunAsAdminLayer = (Test-RunAsAdminLayer -ExePath $bestExe)
    }
}

function Find-RealPython {
    $candidates = New-Object System.Collections.Generic.List[string]
    $pyLauncher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            foreach ($verTag in @("-3.12", "-3.11", "-3.13", "-3.10", "-3")) {
                $out = & $pyLauncher.Source $verTag -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path $out.Trim())) { $candidates.Add($out.Trim()) }
            }
        } catch {} finally { $ErrorActionPreference = $prevEap }
    }
    foreach ($cmdName in @("python.exe", "python3.exe")) {
        Get-Command $cmdName -All -ErrorAction SilentlyContinue | ForEach-Object {
            if ($_.Source) { $candidates.Add($_.Source) }
        }
    }
    foreach ($g in @("$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "C:\Python3*\python.exe", "C:\Program Files\Python3*\python.exe")) {
        Get-Item -Path $g -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $candidates.Add($_.FullName) }
    }

    $seen = @{}
    foreach ($exe in $candidates) {
        $norm = $exe.ToLower()
        if ($seen.ContainsKey($norm)) { continue }
        $seen[$norm] = $true
        if ($norm -like "*\microsoft\windowsapps\*") { continue }
        if (-not (Test-Path $exe)) { continue }
        try {
            $probe = & $exe -c "import sys, venv; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $probe -match "^(\d+)\.(\d+)\.(\d+)") {
                if ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -ge 10) {
                    return @{ Found = $true; ExePath = $exe; Version = $probe.Trim() }
                }
            }
        } catch {}
    }
    return @{ Found = $false; ExePath = $null; Version = $null }
}

function Install-VcRedistAuto {
    Write-Info "Acquiring Microsoft Visual C++ 2015-2022 Redistributable (x64)..."
    $winget = Get-Command "winget.exe" -ErrorAction SilentlyContinue
    if ($winget) {
        & $winget.Source install --id Microsoft.VCRedist.2015+.x64 -e --source winget --silent --accept-package-agreements --accept-source-agreements
        if (Test-Path "$env:SystemRoot\System32\vcruntime140.dll") {
            Write-Ok "Visual C++ Redistributable installed via winget."
            return $true
        }
    }
    $tmpExe = Join-Path $env:TEMP "vc_redist.x64.exe"
    Invoke-WebRequest -Uri $VcRedistFallbackUrl -OutFile $tmpExe -UseBasicParsing
    $proc = Start-Process -FilePath $tmpExe -ArgumentList "/install", "/passive", "/norestart" -Wait -PassThru
    Remove-Item $tmpExe -Force -ErrorAction SilentlyContinue
    return (Test-Path "$env:SystemRoot\System32\vcruntime140.dll")
}

function Install-PythonAuto {
    Write-Info "Acquiring official Python 3.12 (64-bit)..."
    $winget = Get-Command "winget.exe" -ErrorAction SilentlyContinue
    if ($winget) {
        & $winget.Source install --id Python.Python.3.12 -e --source winget --scope user --accept-package-agreements --accept-source-agreements
        Refresh-SessionPath
        $check = Find-RealPython
        if ($check.Found) {
            Write-Ok "Python $($check.Version) installed via winget ($($check.ExePath))."
            return $check
        }
    }
    $tmpPy = Join-Path $env:TEMP "python-3.12.8-amd64.exe"
    Invoke-WebRequest -Uri $PythonFallbackUrl -OutFile $tmpPy -UseBasicParsing
    $proc = Start-Process -FilePath $tmpPy -ArgumentList "/passive", "InstallAllUsers=0", "PrependPath=1", "Include_pip=1", "Include_launcher=1", "Include_test=0" -Wait -PassThru
    Remove-Item $tmpPy -Force -ErrorAction SilentlyContinue
    if ($proc.ExitCode -ne 0) { throw "Python 3.12 installer exited with code $($proc.ExitCode)." }
    Refresh-SessionPath
    $check = Find-RealPython
    if (-not $check.Found) { throw "Python 3.12 installed, but could not locate python.exe automatically." }
    Write-Ok "Python $($check.Version) installed at $($check.ExePath)."
    return $check
}

function New-WindowsShortcut {
    param(
        [string]$ShortcutPath,
        [string]$TargetPath,
        [string]$Arguments = "",
        [string]$WorkingDirectory = "",
        [string]$Description = "",
        [switch]$RunAsAdmin
    )
    $parent = Split-Path -Parent $ShortcutPath
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $ws = New-Object -ComObject WScript.Shell
    $sc = $ws.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $TargetPath
    if ($Arguments)        { $sc.Arguments = $Arguments }
    if ($WorkingDirectory) { $sc.WorkingDirectory = $WorkingDirectory }
    if ($Description)      { $sc.Description = $Description }
    $sc.Save()

    if ($RunAsAdmin -and (Test-Path $ShortcutPath)) {
        $bytes = [System.IO.File]::ReadAllBytes($ShortcutPath)
        $bytes[21] = $bytes[21] -bor 0x20
        [System.IO.File]::WriteAllBytes($ShortcutPath, $bytes)
    }
}

# ===========================================================================
# STAGE 0: UPFRONT REQUIREMENTS & STAGES BRIEFING
# ===========================================================================

Clear-Host
Write-Banner "C-more Programming Software Ver 2.78 SP2 MCP Server - Installer V6.0"

Write-Host ""
Write-Host "  Welcome! This installer sets up everything needed for your AI" -ForegroundColor White
Write-Host "  assistant to automate AutomationDirect C-more EA7 HMI projects" -ForegroundColor White
Write-Host "  using C-more Programming Software Ver 2.78 SP2 on Windows 11." -ForegroundColor White
Write-Host ""
Write-Host "  Dependency Checks:" -ForegroundColor Yellow
Write-Host "    * Windows 11 (64-bit, Build 22000+)" -ForegroundColor Gray
Write-Host "    * C-more Programming Software Ver 2.78 SP2 (EA-PGM.exe)" -ForegroundColor Gray
Write-Host "    * Python 3.10+" -ForegroundColor Gray
Write-Host "    * Visual C++ Runtime" -ForegroundColor Gray
Write-Host "    * Internet access for Python packages (or local 'wheels\' folder)" -ForegroundColor Gray
Write-Host ""
Write-Host "  INSTALLATION STAGES:" -ForegroundColor Yellow
Write-Host "    [1/6] Verify Windows 11 OS build, 64-bit environment & connectivity" -ForegroundColor Gray
Write-Host "    [2/6] Detect & verify C-more Ver 2.78 SP2, Simulator, Drivers & UIPI" -ForegroundColor Gray
Write-Host "    [3/6] Check & auto-acquire missing prerequisites (VC++ / Python 3.12)" -ForegroundColor Gray
Write-Host "    [4/6] Setup preferences (install path, Panel/PLC IPs, AI clients)" -ForegroundColor Gray
Write-Host "    [5/6] Create isolated .venv, install packages & configure AI clients" -ForegroundColor Gray
Write-Host "    [6/6] Run live MCP handshake self-test & final readiness scorecard" -ForegroundColor Gray
Write-Host ""

if (-not (Ask-YesNo -Prompt "Ready to begin installation?" -DefaultYes $true)) {
    Write-Host "`n  Installation cancelled by user. No changes were made." -ForegroundColor Yellow
    try { Stop-Transcript | Out-Null } catch {}
    exit 0
}

# ===========================================================================
# STAGE 1: WINDOWS 11 & ENVIRONMENT VERIFICATION
# ===========================================================================

Write-Stage -Number 1 -Total 6 -Name "Windows 11 & System Verification"

$winInfo = Get-Windows11Info
if ($winInfo.IsWindows11) {
    Write-Ok "Operating System : $($winInfo.Label)"
} elseif ($winInfo.Build -ge 10240) {
    Write-Warn "Operating System : $($winInfo.Label) (Windows 11 Build 22000+ is recommended)"
    if (-not (Ask-YesNo -Prompt "Continue on Windows 10?" -DefaultYes $true)) { exit 1 }
} else {
    Write-Fail "Unsupported OS   : $($winInfo.Label). Windows 11 is required."
    exit 1
}
Write-Ok "Architecture     : 64-bit=$($winInfo.Is64Bit) ($($winInfo.Arch)) | PowerShell $($winInfo.PSVersion)"

$LocalWheelsDir = Join-Path $SourceRoot "wheels"
$UseOfflineWheels = (Test-Path $LocalWheelsDir) -and ((Get-ChildItem -Path $LocalWheelsDir -Filter "*.whl" -ErrorAction SilentlyContinue).Count -gt 0)
if ($UseOfflineWheels) {
    Write-Ok "Offline wheel cache detected at $LocalWheelsDir."
} else {
    $netOk = $false
    try {
        $resp = Invoke-WebRequest -Uri "https://pypi.org/simple/" -Method Head -TimeoutSec 8 -UseBasicParsing -ErrorAction Stop
        $netOk = ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    } catch { $netOk = $false }
    if ($netOk) {
        Write-Ok "Internet / PyPI  : Reachable (HTTPS 443)."
    } else {
        Write-Warn "Could not reach pypi.org right now. Package downloads require internet or a 'wheels\' folder."
        if (-not (Ask-YesNo -Prompt "Continue anyway?" -DefaultYes $false)) { exit 1 }
    }
}

# ===========================================================================
# STAGE 2: C-MORE VER 2.78 SP2 DETECTION & VERSION CHECK
# ===========================================================================

Write-Stage -Number 2 -Total 6 -Name "C-more Ver 2.78 SP2 Detection & Version Check"

$cmore = Find-CmoreSoftware
$showStatus = $true
while ($true) {
    if ($showStatus) {
        if ($cmore.Found) {
            if ($cmore.Is278Family) {
                Write-Ok "C-more Software  : v$($cmore.Version) verified (Ver 2.78 SP2)"
                Write-Ok "Executable Path  : $($cmore.ExePath)"
            } else {
                Write-Warn "C-more Software  : v$($cmore.Version) found at $($cmore.ExePath) (expected 2.78.2.0)"
            }
            if ($cmore.VirtualStoreDir) { Write-Ok "VirtualStore Dir : $($cmore.VirtualStoreDir)" }
            $compSummary = ($cmore.Companions.GetEnumerator() | ForEach-Object {
                if ($_.Value) { "$($_.Key)=OK" } else { "$($_.Key)=Missing" }
            }) -join ", "
            Write-Info "Companion Tools  : $compSummary"
            if ($cmore.RunAsAdminLayer) {
                Write-Warn "UIPI Notice      : EA-PGM.exe has 'Run as administrator' enabled!"
            } else {
                Write-Ok "UIPI Alignment   : Standard unelevated mode (no RUNASADMIN block detected)."
            }
            if ($cmore.Is278Family -or $Unattended) { break }
        } else {
            Write-Warn "C-more Ver 2.78 SP2 (EA-PGM.exe) was NOT found in standard paths."
            if ($Unattended) { break }
        }
    }
    $showStatus = $false

    $defaultOpt = if ($cmore.Found) { "1" } else { "2" }
    Write-Host ""
    Write-Host "  Options:" -ForegroundColor Yellow
    Write-Host "    [1] Continue installing MCP Server now" -ForegroundColor $(if ($defaultOpt -eq "1") { "Green" } else { "Gray" })
    Write-Host "    [2] Open AutomationDirect C-more software download page" -ForegroundColor $(if ($defaultOpt -eq "2") { "Green" } else { "Gray" })
    Write-Host "    [3] Re-scan for EA-PGM.exe" -ForegroundColor Gray
    Write-Host "    [4] Specify a custom EA-PGM.exe path manually" -ForegroundColor Gray
    Write-Host "    [5] Abort Installation" -ForegroundColor Gray

    $choice = Ask-Value -Prompt "Choose [1/2/3/4/5]" -Default $defaultOpt -Suffix "(Enter for default)"
    if ($choice -eq "1") { break }
    elseif ($choice -eq "2") { Start-Process $AutomationDirectUrl; continue }
    elseif ($choice -eq "3") { $cmore = Find-CmoreSoftware; $showStatus = $true; continue }
    elseif ($choice -eq "4") { $custom = Ask-Value -Prompt "Full path to EA-PGM.exe"; $cmore = Find-CmoreSoftware -CustomExePath $custom; $showStatus = $true; continue }
    elseif ($choice -eq "5") { try { Stop-Transcript | Out-Null } catch {}; exit 0 }
}

# ===========================================================================
# STAGE 3: AUTOMATIC PREREQUISITE CHECK & ACQUISITION (VC++ & PYTHON 3.12)
# ===========================================================================

Write-Stage -Number 3 -Total 6 -Name "Automatic Prerequisite Check & Acquisition"

if ((Test-Path "$env:SystemRoot\System32\vcruntime140.dll") -and (Test-Path "$env:SystemRoot\System32\vcruntime140_1.dll")) {
    Write-Ok "Visual C++ Runtime : Present (vcruntime140.dll verified)."
} else {
    Write-Warn "Visual C++ 2015-2022 Redistributable (x64) is missing."
    if (Ask-YesNo -Prompt "Automatically download and install Microsoft Visual C++ Runtime now?" -DefaultYes $true) {
        Install-VcRedistAuto | Out-Null
    }
}

$pyInfo = Find-RealPython
if ($pyInfo.Found) {
    Write-Ok "Python Runtime     : Python $($pyInfo.Version) verified ($($pyInfo.ExePath))"
} else {
    Write-Warn "No genuine Python 3.10+ installation was found."
    if (Ask-YesNo -Prompt "Automatically download and install official Python 3.12 (64-bit) now?" -DefaultYes $true) {
        $pyInfo = Install-PythonAuto
    } else {
        Write-Fail "Python 3.10+ is required to run the C-more Programmer MCP Server."
        exit 1
    }
}

# ===========================================================================
# STAGE 4: CONFIGURATION PREFERENCES
# ===========================================================================

Write-Stage -Number 4 -Total 6 -Name "Configuration Preferences"
Write-Host "  (Options shown in " -ForegroundColor Gray -NoNewline
Write-Host "green" -ForegroundColor Green -NoNewline
Write-Host " are defaults - press Enter to accept them.)" -ForegroundColor Gray
Write-Host ""

$DefaultInstallDir = if ($InstallDir -ne "") { $InstallDir } else { Join-Path $env:LOCALAPPDATA "C-more-Programmer-MCP" }
$TargetDir = Ask-Value -Prompt "Install directory" -Default $DefaultInstallDir -Suffix "(press Enter for default)"

$TargetPanelIp = Ask-Value -Prompt "Default C-more HMI Panel IP (optional, press Enter to skip)" -Default $PanelIp
$TargetPlcIp   = Ask-Value -Prompt "Default BRX / Do-more PLC IP (optional, press Enter to skip)" -Default $PlcIp

$RecommendHttp = $cmore.RunAsAdminLayer
$UseHttpBridge = Ask-YesNo -Prompt "Use Elevated Streamable HTTP Bridge (http://127.0.0.1:8766/mcp) instead of standard stdio?" -DefaultYes $RecommendHttp

$AgyConfigPath    = Join-Path $env:USERPROFILE ".gemini\config\mcp_config.json"
$ClaudeConfigPath = Join-Path $env:APPDATA "Claude\claude_desktop_config.json"
$CursorConfigPath = Join-Path $env:USERPROFILE ".cursor\mcp.json"

$ConfigureAgy    = Ask-YesNo -Prompt "Auto-configure Antigravity MCP ($AgyConfigPath)?" -DefaultYes $true
$ConfigureClaude = Ask-YesNo -Prompt "Auto-configure Claude Desktop MCP ($ClaudeConfigPath)?" -DefaultYes (Test-Path (Split-Path -Parent $ClaudeConfigPath))
$ConfigureCursor = Ask-YesNo -Prompt "Auto-configure Cursor MCP ($CursorConfigPath)?" -DefaultYes (Test-Path (Split-Path -Parent $CursorConfigPath))
$CreateShortcuts = Ask-YesNo -Prompt "Create Start Menu shortcuts (Verify, HTTP Bridge, Install Folder)?" -DefaultYes $true

# ===========================================================================
# STAGE 5: INSTALL FILES, ISOLATED VENV, DEPENDENCIES & CLIENT CONFIGS
# ===========================================================================

Write-Stage -Number 5 -Total 6 -Name "Installing MCP Server & Dependencies"

$SrcNorm = (Resolve-Path $SourceRoot).Path.TrimEnd("\")
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
$DstNorm = (Resolve-Path $TargetDir).Path.TrimEnd("\")
$VenvDir    = Join-Path $TargetDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if (Test-Path $VenvPython) {
    Write-Ok "Existing installation detected at $TargetDir - performing in-place upgrade/repair."
}

# Stop running cmore_programmer_mcp processes so .venv upgrades cleanly
try {
    $targetVenvPrefix = $VenvDir.ToLower()
    $activeMcp = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $cmdLine = if ($_.CommandLine) { $_.CommandLine.ToLower() } else { "" }
        $exePath = if ($_.ExecutablePath) { $_.ExecutablePath.ToLower() } else { "" }
        ($cmdLine -like "*cmore_programmer_mcp*") -or ($exePath -like "$targetVenvPrefix*")
    })
    if ($activeMcp.Count -gt 0) {
        if (Ask-YesNo -Prompt "Stop $($activeMcp.Count) running C-more MCP server process(es) so upgrade can proceed cleanly?" -DefaultYes $true) {
            foreach ($proc in $activeMcp) { try { Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue } catch {} }
            Start-Sleep -Milliseconds 600
        }
    }
} catch {}

if ($SrcNorm.ToLower() -ne $DstNorm.ToLower()) {
    Write-Info "Copying MCP Server files to $TargetDir ..."
    foreach ($item in @(
        "pyproject.toml", "README.md", "CHANGELOG.md", "LICENSE", "START_HERE.txt",
        "INSTALL.bat", "install_windows.ps1", "start_server.bat", "start_http_bridge.ps1",
        "src", "configs", "scripts", "tests"
    )) {
        $srcPath = Join-Path $SourceRoot $item
        if (Test-Path $srcPath) {
            $dstPath = Join-Path $TargetDir $item
            if (Test-Path $dstPath) { Remove-Item -Path $dstPath -Recurse -Force -ErrorAction SilentlyContinue }
            Copy-Item -Path $srcPath -Destination $dstPath -Recurse -Force
        }
    }
}

try { Get-ChildItem -Path $TargetDir -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue } catch {}
Write-Ok "Package files installed at $TargetDir"

if (-not (Test-Path $VenvPython)) {
    Write-Info "Creating isolated Python virtual environment (.venv)..."
    & $pyInfo.ExePath -m venv $VenvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPython)) { throw "Failed to create .venv at $VenvDir." }
}

& $VenvPython -m ensurepip --upgrade 2>$null | Out-Null
if (-not $UseOfflineWheels) {
    & $VenvPython -m pip install --upgrade pip wheel setuptools --retries 5 --timeout 60 --quiet
}

Push-Location $TargetDir
try {
    if ($UseOfflineWheels) {
        & $VenvPython -m pip install --no-index --find-links (Join-Path $TargetDir "wheels") -e "."
    } else {
        Write-Info "Installing cmore-programmer-mcp (mcp, pydantic, pillow, xlrd, xlwt, pywinauto, pywin32, comtypes)..."
        & $VenvPython -m pip install --retries 5 --timeout 60 -e "."
    }
    if ($LASTEXITCODE -ne 0) { throw "pip install failed with exit code $LASTEXITCODE." }
} finally { Pop-Location }
Write-Ok "Installed cmore-programmer-mcp and Windows 11 automation packages."

$pywin32Post = Join-Path $VenvDir "Scripts\pywin32_postinstall.py"
if (Test-Path $pywin32Post) {
    try { & $VenvPython $pywin32Post -install -silent 2>$null | Out-Null } catch {}
}

$clientTargets = @()
if ($ConfigureAgy)    { $clientTargets += @{ Name = "Antigravity";    Path = $AgyConfigPath } }
if ($ConfigureClaude) { $clientTargets += @{ Name = "Claude Desktop"; Path = $ClaudeConfigPath } }
if ($ConfigureCursor) { $clientTargets += @{ Name = "Cursor";         Path = $CursorConfigPath } }

foreach ($ct in $clientTargets) {
    $mergeArgs = @("-m", "cmore_programmer_mcp.installer_verify", "--merge-client-config", $ct.Path, "--python-exe", $VenvPython)
    if ($UseHttpBridge) {
        $mergeArgs += @("--http-url", "http://127.0.0.1:8766/mcp")
    } else {
        if ($TargetPanelIp -ne "") { $mergeArgs += @("--panel-ip", $TargetPanelIp) }
        if ($TargetPlcIp -ne "")   { $mergeArgs += @("--plc-ip", $TargetPlcIp) }
        if ($cmore.Found -and $cmore.ExePath) { $mergeArgs += @("--ea-pgm-exe", $cmore.ExePath) }
    }
    & $VenvPython @mergeArgs | Out-Null
    if ($LASTEXITCODE -eq 0) { Write-Ok "Configured $($ct.Name): $($ct.Path)" }
    else { Write-Warn "Could not update $($ct.Name) config automatically." }
}

if ($CreateShortcuts) {
    $smFolder = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\C-more Programmer MCP"
    $venvPySafe = $VenvPython.Replace("'", "''")
    New-WindowsShortcut `
        -ShortcutPath (Join-Path $smFolder "Test & Verify C-more MCP Server.lnk") `
        -TargetPath "powershell.exe" `
        -Arguments "-NoExit -NoProfile -ExecutionPolicy Bypass -Command `"& '$venvPySafe' -m cmore_programmer_mcp.installer_verify; & '$venvPySafe' -m cmore_programmer_mcp.doctor`"" `
        -WorkingDirectory $TargetDir `
        -Description "Verify C-more Ver 2.78 SP2 MCP Server readiness"

    New-WindowsShortcut `
        -ShortcutPath (Join-Path $smFolder "C-more MCP Elevated HTTP Bridge (Optional - Admin).lnk") `
        -TargetPath "powershell.exe" `
        -Arguments "-NoExit -NoProfile -ExecutionPolicy Bypass -File `"$TargetDir\start_http_bridge.ps1`"" `
        -WorkingDirectory $TargetDir `
        -Description "Optional: Start elevated Streamable HTTP MCP bridge on http://127.0.0.1:8766/mcp" `
        -RunAsAdmin

    New-WindowsShortcut `
        -ShortcutPath (Join-Path $smFolder "Open C-more MCP Folder.lnk") `
        -TargetPath "explorer.exe" `
        -Arguments "`"$TargetDir`"" `
        -WorkingDirectory $TargetDir `
        -Description "Open C-more Programmer MCP installation folder"

    Write-Ok "Created Start Menu shortcuts in: $smFolder"
}

# ===========================================================================
# STAGE 6: END-TO-END POST-INSTALL SELF-TEST & READINESS SCORECARD
# ===========================================================================

Write-Stage -Number 6 -Total 6 -Name "Post-Install Verification"

$ReportPath = Join-Path $TargetDir "install_report.json"
$verifyArgs = @("-m", "cmore_programmer_mcp.installer_verify", "--json-out", $ReportPath)
if ($cmore.Found -and $cmore.ExePath) { $verifyArgs += @("--ea-pgm-exe", $cmore.ExePath) }
if ($TargetPanelIp -ne "") { $verifyArgs += @("--panel-ip", $TargetPanelIp) }
if ($TargetPlcIp -ne "")   { $verifyArgs += @("--plc-ip", $TargetPlcIp) }

Write-Info "Running live MCP stdio handshake (91 tools / 4 resources / 3 prompts) & system verification..."
& $VenvPython @verifyArgs
$VerifyExit = $LASTEXITCODE

$FinalLogPath = Join-Path $TargetDir "install_log.txt"

if ($VerifyExit -eq 0) {
    Write-Host ""
    Write-Host '========================================================================' -ForegroundColor Green
    Write-Host '   ___ _   _ ____ _____  _    _     _' -ForegroundColor Green
    Write-Host '  |_ _| \ | / ___|_   _|/ \  | |   | |' -ForegroundColor Green
    Write-Host '   | ||  \| \___ \ | | / _ \ | |   | |' -ForegroundColor Green
    Write-Host '   | || |\  |___) || |/ ___ \| |___| |___' -ForegroundColor Green
    Write-Host '  |___|_| \_|____/ |_/_/   \_\_____|_____|' -ForegroundColor Green
    Write-Host ''
    Write-Host '   ____  _   _  ____ ____ _____ _____ ____  _____ ____  _' -ForegroundColor Green
    Write-Host '  / ___|| | | |/ ___/ ___| ____| ____|  _ \| ____|  _ \| |' -ForegroundColor Green
    Write-Host '  \___ \| | | | |  | |   |  _| |  _| | | | |  _| | | | | |' -ForegroundColor Green
    Write-Host '   ___) | |_| | |__| |___| |___| |___| |_| | |___| |_| |_|' -ForegroundColor Green
    Write-Host '  |____/ \___/ \____\____|_____|_____|____/|_____|____/(_)' -ForegroundColor Green
    Write-Host '========================================================================' -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host '========================================================================' -ForegroundColor Red
    Write-Host '  !!!  INSTALL FINISHED WITH ERRORS - ACTION REQUIRED  !!!' -ForegroundColor Red
    Write-Host '========================================================================' -ForegroundColor Red
}

Write-Host ""
Write-Host "  Install Folder  : $TargetDir" -ForegroundColor White
Write-Host "  JSON Scorecard  : $ReportPath" -ForegroundColor White
Write-Host "  Install Log     : $FinalLogPath" -ForegroundColor White
Write-Host ""
Write-Host "  HOW THE MCP SERVER RUNS:" -ForegroundColor Yellow
if ($UseHttpBridge) {
    Write-Host "    * Mode: Elevated HTTP Bridge (http://127.0.0.1:8766/mcp)." -ForegroundColor White
    Write-Host "    * Start via Start Menu -> 'C-more MCP Elevated HTTP Bridge (Optional - Admin)'." -ForegroundColor White
} else {
    Write-Host "    * Mode: Standard Direct (stdio) - AUTOMATICALLY MANAGED by your AI client." -ForegroundColor White
    Write-Host "    * Antigravity (or Claude/Cursor) starts and stops it automatically." -ForegroundColor White
}
Write-Host ""
Write-Host "  NEXT STEPS:" -ForegroundColor Cyan
Write-Host "    1. Restart Antigravity (or Claude Desktop / Cursor) to activate 'cmore-programmer'." -ForegroundColor White
Write-Host "    2. Keep C-more Ver 2.78 SP2 (EA-PGM.exe) running normally (unelevated)." -ForegroundColor White
Write-Host "    3. Test HMI screens in C-more Project Simulator (EA-Run.exe) before transferring to a live panel." -ForegroundColor White
Write-Host ""

try { Stop-Transcript | Out-Null } catch {}
try { Copy-Item -Path $TempLogPath -Destination $FinalLogPath -Force -ErrorAction SilentlyContinue } catch {}

if ($VerifyExit -ne 0) { exit 1 }
exit 0
