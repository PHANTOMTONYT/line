# Line installer for Windows 10/11. One step:  powershell -ExecutionPolicy Bypass -File install.ps1
# It makes the Python environments, installs the packages, creates .env, builds the web app (if Node is installed),
# puts a "Line" shortcut on the Desktop and starts Line. Safe to run again.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Find-Python {
    foreach ($c in @(@('py','-3.11'), @('py','-3.12'), @('python'))) {
        try {
            $v = & $c[0] $c[1..($c.Length-1)] -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and [version]$v -ge [version]'3.11') { return ,$c }
        } catch {}
    }
    return $null
}

Step 'Checking Python 3.11 or newer'
$py = Find-Python
if (-not $py) { throw 'Python 3.11+ was not found. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH") and run this again.' }
$pyExe = $py[0]; $pyArgs = @(); if ($py.Length -gt 1) { $pyArgs = $py[1..($py.Length-1)] }

Step 'Backend environment (about 2 minutes the first time)'
if (-not (Test-Path 'backend\.venv\Scripts\python.exe')) { & $pyExe @pyArgs -m venv backend\.venv }
& backend\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& backend\.venv\Scripts\python.exe -m pip install --quiet -r backend\requirements.txt

Step 'Desktop app environment (the Line bar and the round orb)'
if (-not (Test-Path 'desktop\.venv\Scripts\python.exe')) { & $pyExe @pyArgs -m venv desktop\.venv }
& desktop\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& desktop\.venv\Scripts\python.exe -m pip install --quiet -r desktop\requirements.txt

Step 'Browser for the browser agent (Playwright Chromium, about 170 MB)'
& backend\.venv\Scripts\python.exe -m playwright install chromium

Step 'Settings file'
if (-not (Test-Path '.env')) { Copy-Item '.env.example' '.env'; Write-Host 'Created .env. You will paste your keys inside the app (You > API keys); nothing to edit by hand.' }
else { Write-Host '.env already exists, left as it is.' }

Step 'Web app'
if (Test-Path 'web\dist\index.html') { Write-Host 'Already built.' }
elseif (Get-Command npm -ErrorAction SilentlyContinue) { Push-Location web; npm install --no-audit --no-fund --silent; npm run build --silent; Pop-Location }
else { Write-Host 'Node.js is not installed, so the full web app was skipped. The Line bar and every voice command still work. Install Node 20+ and run this again to add it.' }

Step 'Desktop shortcut'
& powershell -ExecutionPolicy Bypass -File desktop\install_shortcuts.ps1

Step 'Starting Line'
Start-Process -FilePath 'desktop\.venv\Scripts\pythonw.exe' -ArgumentList ('"' + (Join-Path $root 'desktop\launch_line.pyw') + '"') -WorkingDirectory $root
Write-Host 'Waiting for Line to start...'
for ($i = 0; $i -lt 30; $i++) { try { Invoke-WebRequest http://127.0.0.1:8080/health -UseBasicParsing -TimeoutSec 2 | Out-Null; break } catch { Start-Sleep 1 } }
Start-Process 'http://localhost:8080/app2/#you'     # You > API keys: where you paste your keys (all optional)
Write-Host "`nLine is starting. Look for the bar at the top right of your screen, then say or type:" -ForegroundColor Green
Write-Host '    Hey Line, open YouTube, GitHub and Maps, and open the calculator' -ForegroundColor Green
Write-Host 'Next time, double-click "Line" on your Desktop.'
