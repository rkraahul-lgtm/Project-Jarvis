# SETUP_GODS_EYE.ps1 - sets up the live globe for Jarvis, once. Needs the internet and about 1 GB on the disk.
#   powershell -ExecutionPolicy Bypass -File .\SETUP_GODS_EYE.ps1
# It downloads God's Eye View by Bilawal Sidhu (MIT), gets a private copy of Node 24 from nodejs.org, and builds the globe.
param([string]$Zip = "", [string]$Target = "")
$ErrorActionPreference = "Stop"; $ProgressPreference = "SilentlyContinue"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Target) { $Target = Join-Path $Here "gods-eye" }
Start-Transcript -Path "$Here\globe-setup-log.txt" -Force | Out-Null
New-Item -ItemType Directory -Force $Target | Out-Null
if (-not $Zip) {
  $Zip = Join-Path $Target "gods-eye-view-main.zip"
  if (-not (Test-Path -LiteralPath $Zip)) { Write-Host "Getting God's Eye View ..."; Invoke-WebRequest "https://github.com/bilawalsidhu/gods-eye-view/archive/refs/heads/main.zip" -OutFile $Zip -UseBasicParsing }
}

# 1) Node 24, private to this folder
$node = Get-ChildItem -LiteralPath $Target -Filter "node-v24*" -Directory -ErrorAction SilentlyContinue | Where-Object { Test-Path -LiteralPath "$($_.FullName)\node.exe" } | Select-Object -First 1
if (-not $node) {
  $arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64" -or $env:PROCESSOR_ARCHITEW6432 -eq "ARM64") { "arm64" } else { "x64" }
  $base = "https://nodejs.org/dist/latest-v24.x"
  $line = (Invoke-WebRequest "$base/SHASUMS256.txt" -UseBasicParsing).Content -split "`n" | Where-Object { $_ -match "node-v24\.[\d.]+-win-$arch\.zip\s*$" } | Select-Object -First 1
  if (-not $line) { throw "Node 24 for $arch was not found on nodejs.org." }
  $sum, $name = $line.Trim() -split "\s+"
  $file = Join-Path $Target $name
  Write-Host "Getting $name ..."
  Invoke-WebRequest "$base/$name" -OutFile $file -UseBasicParsing
  if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $sum) { throw "The Node file is damaged. Run this again." }
  Expand-Archive -LiteralPath $file -DestinationPath $Target -Force
  $node = Get-Item -LiteralPath (Join-Path $Target ($name -replace "\.zip$",""))
}
$nodeExe = "$($node.FullName)\node.exe"
$npm = "$($node.FullName)\node_modules\npm\bin\npm-cli.js"
Write-Host "Node: $(& $nodeExe --version)"

# 2) God's Eye itself
$gev = Join-Path $Target "gods-eye-view-main"
if (-not (Test-Path -LiteralPath "$gev\package.json")) { Write-Host "Unpacking God's Eye ..."; Expand-Archive -LiteralPath $Zip -DestinationPath $Target -Force }
if (-not (Test-Path -LiteralPath "$gev\package.json")) { throw "God's Eye was not found inside the zip." }
Copy-Item "$Here\globe\jarvis-hand.js" "$gev\public\jarvis-head.js" -Force
$html = [IO.File]::ReadAllText("$gev\index.html")
if ($html -notmatch "jarvis-head") { [IO.File]::WriteAllText("$gev\index.html", $html.Replace("</body>", "<script src=`"/jarvis-head.js`"></script></body>")) }

# 3) build it. The name of the folder has a space, so every path is given in quotes.
$env:Path = "$($node.FullName);$env:Path"; $env:PUPPETEER_SKIP_DOWNLOAD = "1"
Push-Location -LiteralPath $gev
$ErrorActionPreference = "Continue"
& $nodeExe "$npm" ci --no-audit --no-fund; $a = $LASTEXITCODE
if ($a -eq 0) { & $nodeExe "node_modules\vite\bin\vite.js" build; $a = $LASTEXITCODE }
$ErrorActionPreference = "Stop"
Pop-Location
if ($a -ne 0 -or -not (Test-Path -LiteralPath "$gev\dist\index.html")) { throw "God's Eye could not be built. See globe-setup-log.txt" }

# 4) tell Jarvis where it is
$data = "$env:LOCALAPPDATA\Jarvis\data"
New-Item -ItemType Directory -Force $data | Out-Null
$json = @{ dir = $gev; node = $nodeExe } | ConvertTo-Json
[IO.File]::WriteAllText("$data\globe.json", $json)
Write-Host "Done. Tell Jarvis: show flights over Delhi." -ForegroundColor Green
Stop-Transcript | Out-Null
