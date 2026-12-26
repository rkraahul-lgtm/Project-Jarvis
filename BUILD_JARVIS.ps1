# BUILD_JARVIS.ps1 - builds Jarvis (x64) and its setup file. Run it in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\BUILD_JARVIS.ps1
# It writes only inside this folder. It downloads the voice models once (about 120 MB, and 75 MB for listening).
param([string]$PythonExe = "")
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
Start-Transcript -Path "$Here\build-log.txt" -Force | Out-Null

function Find-X64Python {
  foreach ($c in @($PythonExe, "$env:LOCALAPPDATA\Programs\Python\Python313-x64\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "C:\Program Files\Python313\python.exe")) {
    if ($c -and (Test-Path $c)) {
      $plat = & $c -c "import sysconfig,sys;print(sysconfig.get_platform(),sys.version_info[1])"
      if ($plat -match "win-amd64 13") { return $c }
    }
  }
}
$py = Find-X64Python
if (-not $py) { throw "x64 Python 3.13 not found. Install it from python.org, or pass it with -PythonExe." }
Write-Host "Using x64 Python: $py"
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe","C:\Program Files (x86)\Inno Setup 6\ISCC.exe","C:\Program Files\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found. Install it from jrsoftware.org, then run again." }

# 1) everything needed is in the folder
foreach ($p in @("app\static\index.html","app\static\jarvis.js","app\static\hand\vision.js","globe\jarvis-hand.js","assets\jarvis.ico","upstream\open-skydive-main\src\openskydive")) {
  if (-not (Test-Path "$Here\$p")) { throw "Missing: $p" }
}
$ProgressPreference = "SilentlyContinue"
New-Item -ItemType Directory -Force "$Here\models\kokoro" | Out-Null
$from = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
foreach ($f in @(@("kokoro-v1.0.int8.onnx","6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb"), @("voices-v1.0.bin","bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"))) {
  $file = "$Here\models\kokoro\$($f[0])"
  if (-not (Test-Path $file)) { Write-Host "Getting $($f[0]) ..."; Invoke-WebRequest "$from/$($f[0])" -OutFile $file -UseBasicParsing }
  if ((Get-FileHash $file -Algorithm SHA256).Hash -ne $f[1]) { throw "$($f[0]) is damaged. Delete it and run this again." }
}

# 2) a clean place for the parts
$venv = "$Here\.buildenv"; $vpy = "$venv\Scripts\python.exe"
if (-not (Test-Path $vpy)) { & $py -m venv $venv }
& $vpy -m pip install --upgrade pip
& $vpy -m pip install --only-binary=:all: -r "$Here\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "pip install failed. See build-log.txt" }
& $vpy -c "import comtypes.client as c; c.GetModule('UIAutomationCore.dll'); import comtypes.gen.UIAutomationClient; print('UI Automation wrapper ready')"
if ($LASTEXITCODE -ne 0) { Write-Warning "UI Automation wrapper could not be made. Click-by-name will be off." }

# 3) check the parts before packing
$env:PYTHONPATH = "$Here\app;$Here\upstream\open-skydive-main\src"; $env:PYTHONIOENCODING = "utf-8"
if (-not (Test-Path "$Here\models\kokoro\ready\list.json")) { & $vpy -B -c "from pathlib import Path; from skydive_studio import butler_voice as b; b.prepare(Path(r'$Here\models\kokoro'))" }
if (-not (Test-Path "$Here\models\whisper")) { & $vpy -B -c "from faster_whisper import WhisperModel; WhisperModel('tiny.en', device='cpu', download_root=r'$Here\models\whisper')" }
& $vpy -B -m skydive_studio.selfcheck
$checked = $LASTEXITCODE
$env:PYTHONPATH = $null; $env:PYTHONIOENCODING = $null
if ($checked -ne 0) { throw "The self-check failed. No setup file was made. See build-log.txt" }

# 4) pack
Remove-Item "$Here\dist","$Here\build","$Here\installer-output" -Recurse -Force -ErrorAction SilentlyContinue
Push-Location $Here
& $vpy -m PyInstaller --noconfirm --clean --distpath "$Here\dist" --workpath "$Here\build" "$Here\Jarvis.spec"
$packed = $LASTEXITCODE
Pop-Location
if ($packed -ne 0 -or -not (Test-Path "$Here\dist\Jarvis\Jarvis.exe")) { throw "Packing failed. See build-log.txt" }
$bytes = [System.IO.File]::ReadAllBytes("$Here\dist\Jarvis\Jarvis.exe")
if ([BitConverter]::ToUInt16($bytes, [BitConverter]::ToInt32($bytes,0x3C)+4) -ne 0x8664) { throw "Jarvis.exe is not x64" }

# 5) the finished program checks itself, in a temporary data folder
$report = "$Here\selftest.txt"
Remove-Item $report -Force -ErrorAction SilentlyContinue
$env:JARVIS_HOME = Join-Path $env:TEMP ("jarvis-check-" + [guid]::NewGuid().ToString("N").Substring(0,8))
$t = Start-Process "$Here\dist\Jarvis\Jarvis.exe" -ArgumentList @("--selftest", "`"$report`"") -PassThru
if (-not $t.WaitForExit(180000)) { $t.Kill() }
$env:JARVIS_HOME = $null
if (-not (Test-Path $report)) { throw "The finished program did not report. See build-log.txt" }
Get-Content $report | Write-Host
if (-not (Select-String -Path $report -Pattern "FINISHED PROGRAM PASSED" -Quiet)) { throw "The finished program failed its check. See build-log.txt" }

# 6) the setup file
& $iscc "$Here\installer\Jarvis.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Write-Host "Done. The setup file is in: $Here\installer-output" -ForegroundColor Green
Stop-Transcript | Out-Null
