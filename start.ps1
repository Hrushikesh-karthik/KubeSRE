<#
.SYNOPSIS
  Sets up and runs KubeSRE (dashboard + watcher) on Windows.

.DESCRIPTION
  1. Finds Python 3.12+ (sie-sdk needs it) and creates .venv
  2. Installs requirements.txt
  3. Checks .env has SIE_API_KEY and GROQ_API_KEY
  4. Checks kubectl, starts minikube if the cluster is not reachable
  5. Creates the sre-lab namespace if missing
  6. Opens the dashboard and the watcher in two windows

.EXAMPLE
  .\start.ps1               # setup (if needed) and run
  .\start.ps1 -Reset        # also clear demo deployments, dashboard history and audit log, then run
  .\start.ps1 -SetupOnly    # install and check everything, do not start the app
  .\start.ps1 -Stop         # stop the dashboard and watcher windows started by this script
#>

param(
    [switch]$Reset,
    [switch]$SetupOnly,
    [switch]$Stop
)

# "Continue" on purpose: Windows PowerShell 5.1 turns native-command stderr into
# terminating errors under "Stop". Every native call below checks $LASTEXITCODE.
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

$Namespace = "sre-lab"
$VenvDir   = Join-Path $PSScriptRoot ".venv"
$VenvPy    = Join-Path $VenvDir "Scripts\python.exe"
$PidFile   = Join-Path $PSScriptRoot ".kubesre.pids"

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Ok($msg)   { Write-Host "    OK  $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "    !!  $msg" -ForegroundColor Yellow }
function Fail($msg) { Write-Host "`nERROR: $msg" -ForegroundColor Red; exit 1 }

# ---------------------------------------------------------------- Stop mode
if ($Stop) {
    Step "Stopping KubeSRE"
    if (Test-Path $PidFile) {
        foreach ($id in (Get-Content $PidFile)) {
            if ($id -match '^\d+$') {
                Stop-Process -Id ([int]$id) -Force -ErrorAction SilentlyContinue
            }
        }
        Remove-Item $PidFile -Force
        Ok "Stopped dashboard and watcher"
    } else {
        Warn "No PID file found. Close the dashboard and watcher windows manually."
    }
    exit 0
}

# ---------------------------------------------------------------- Python
Step "Looking for Python 3.12+"

function Test-PythonCmd($exe, $extraArgs) {
    try {
        $out = & $exe @extraArgs -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $parts = $out.Trim().Split('.')
        if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 12)) {
            return $out.Trim()
        }
    } catch { }
    return $null
}

if (-not (Test-Path $VenvPy)) {
    $candidates = @(
        @{ Exe = "py";        Args = @("-3.12") },
        @{ Exe = "py";        Args = @("-3.13") },
        @{ Exe = "python";    Args = @() },
        @{ Exe = "python3";   Args = @() },
        @{ Exe = (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"); Args = @() },
        @{ Exe = (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"); Args = @() }
    )
    $found = $null
    foreach ($c in $candidates) {
        if (-not (Get-Command $c.Exe -ErrorAction SilentlyContinue) -and -not (Test-Path $c.Exe)) { continue }
        $ver = Test-PythonCmd $c.Exe $c.Args
        if ($ver) { $found = $c; Ok "Using $($c.Exe) $($c.Args -join ' ') (Python $ver)"; break }
    }
    if (-not $found) {
        Fail "Python 3.12 or newer not found. sie-sdk requires it. Install from https://www.python.org/downloads/ and re-run."
    }

    Step "Creating virtual environment (.venv)"
    & $found.Exe @($found.Args) -m venv $VenvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPy)) { Fail "Could not create .venv" }
    Ok ".venv created"
} else {
    $ver = Test-PythonCmd $VenvPy @()
    if (-not $ver) {
        Fail ".venv uses a Python older than 3.12. Delete the .venv folder and re-run."
    }
    Ok ".venv already exists (Python $ver)"
}

# ---------------------------------------------------------------- Dependencies
Step "Installing dependencies"
& $VenvPy -m pip install --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Warn "pip upgrade failed, continuing" }
& $VenvPy -m pip install --quiet -r requirements.txt
if ($LASTEXITCODE -ne 0) { Fail "pip install -r requirements.txt failed" }
Ok "Dependencies installed"

& $VenvPy -c "import sie_sdk, fastmcp, kubernetes, groq, flask, numpy, dotenv" 2>$null
if ($LASTEXITCODE -ne 0) { Fail "A required package failed to import. Re-run, or check pip output above." }
Ok "All packages import correctly"

# ---------------------------------------------------------------- .env
Step "Checking .env"
$envFile = Join-Path $PSScriptRoot ".env"
if (-not (Test-Path $envFile)) {
    @"
SIE_API_KEY=
GROQ_API_KEY=
"@ | Set-Content -Path $envFile -Encoding ASCII
    Fail ".env was missing. I created a template. Fill in SIE_API_KEY and GROQ_API_KEY, then re-run."
}

$envMap = @{}
foreach ($line in (Get-Content $envFile)) {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$') {
        $envMap[$Matches[1]] = $Matches[2].Trim('"').Trim("'")
    }
}
foreach ($key in "SIE_API_KEY", "GROQ_API_KEY") {
    if (-not $envMap.ContainsKey($key) -or [string]::IsNullOrWhiteSpace($envMap[$key])) {
        Fail "$key is empty in .env. Add it and re-run."
    }
    Ok "$key is set"
}

# ---------------------------------------------------------------- Kubernetes
Step "Checking Kubernetes"
if (-not (Get-Command kubectl -ErrorAction SilentlyContinue)) {
    Fail "kubectl not found. Install it: https://kubernetes.io/docs/tasks/tools/"
}

$null = & kubectl cluster-info 2>&1
if ($LASTEXITCODE -ne 0) {
    if (Get-Command minikube -ErrorAction SilentlyContinue) {
        Warn "Cluster not reachable. Starting minikube (this can take a few minutes)..."
        & minikube start
        if ($LASTEXITCODE -ne 0) { Fail "minikube start failed. Make sure Docker Desktop is running." }
        $null = & kubectl cluster-info 2>&1
        if ($LASTEXITCODE -ne 0) { Fail "Cluster still not reachable after minikube start." }
    } else {
        Fail "Cluster not reachable and minikube is not installed."
    }
}
Ok "Cluster reachable"

$null = & kubectl get namespace $Namespace 2>&1
if ($LASTEXITCODE -ne 0) {
    & kubectl create namespace $Namespace | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "Could not create namespace $Namespace" }
    Ok "Namespace $Namespace created"
} else {
    Ok "Namespace $Namespace exists"
}

# ---------------------------------------------------------------- Reset
if ($Reset) {
    Step "Resetting demo state"
    & kubectl delete deployment crashloop-demo oomkilled-demo failedscheduling-demo imagepull-demo `
        -n $Namespace --ignore-not-found | Out-Null
    Remove-Item "dashboard_investigations.json", "dashboard_approvals.json" -ErrorAction SilentlyContinue
    if (Test-Path "remediation_audit.jsonl") {
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        Move-Item "remediation_audit.jsonl" "remediation_audit.$stamp.jsonl" -Force
        Ok "Audit log archived as remediation_audit.$stamp.jsonl"
    }
    Ok "Demo deployments and dashboard history cleared"
}

if ($SetupOnly) {
    Write-Host "`nSetup complete. Run .\start.ps1 to start the app." -ForegroundColor Green
    exit 0
}

# ---------------------------------------------------------------- Run
Step "Starting KubeSRE"

# Stop anything left over from a previous run
if (Test-Path $PidFile) {
    foreach ($id in (Get-Content $PidFile)) {
        if ($id -match '^\d+$') { Stop-Process -Id ([int]$id) -Force -ErrorAction SilentlyContinue }
    }
    Remove-Item $PidFile -Force
}

# Refuse to start if port 5001 is taken by something else
$portBusy = Get-NetTCPConnection -LocalPort 5001 -State Listen -ErrorAction SilentlyContinue
if ($portBusy) {
    Fail "Port 5001 is already in use (PID $($portBusy[0].OwningProcess)). Stop it or run .\start.ps1 -Stop."
}

$dash = Start-Process -FilePath $VenvPy -ArgumentList "dashboard.py" `
    -WorkingDirectory $PSScriptRoot -PassThru
Ok "Dashboard started (PID $($dash.Id))"

# Wait until the dashboard answers
$up = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest -Uri "http://localhost:5001/api/stats" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $up = $true; break }
    } catch { }
}
if (-not $up) { Warn "Dashboard did not answer in 30s. Check its window for errors." }
else { Ok "Dashboard is responding" }

$watch = Start-Process -FilePath $VenvPy -ArgumentList "watch_loop.py" `
    -WorkingDirectory $PSScriptRoot -PassThru
Ok "Watcher started (PID $($watch.Id))"

"$($dash.Id)`n$($watch.Id)" | Set-Content $PidFile -Encoding ASCII

Start-Process "http://localhost:5001"

Write-Host @"

KubeSRE is running.
  Dashboard : http://localhost:5001
  Watcher   : polls $Namespace every 30s

Break something to see it work:
  .\setup_scenarios.ps1 -Scenario crashloop
  .\setup_scenarios.ps1 -Scenario oomkilled
  .\setup_scenarios.ps1 -Scenario failedscheduling
  .\setup_scenarios.ps1 -Scenario clean       (run between scenarios)

Stop everything:  .\start.ps1 -Stop
Fresh start:      .\start.ps1 -Reset
"@ -ForegroundColor Green
