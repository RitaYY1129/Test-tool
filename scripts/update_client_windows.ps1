$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).ProviderPath
$client = Join-Path $root 'client'
$release = Join-Path $root 'release-react/blue-workspace-preview/TestPilotAI-win32-x64'
$resources = Join-Path $release 'resources'
$exe = Join-Path $release 'TestPilotAI.exe'
$python = Join-Path $root '.venv-1/Scripts/python.exe'
$asar = Join-Path $client 'node_modules/@electron/asar/bin/asar.mjs'
$workspaceMarker = Join-Path $resources 'workspace-engine.enabled'

if (!(Test-Path -LiteralPath $exe -PathType Leaf) -or !(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw '找不到当前桌面版或工作区 Python。'
}
if (Get-Process TestPilotAI -ErrorAction SilentlyContinue | Where-Object Path -eq $exe) {
    throw '请关闭当前桌面版后再更新资源。'
}
& $python -c 'import jsonschema, pymodbus'
if ($LASTEXITCODE -ne 0) { throw '请先安装项目 Python 依赖。' }

Push-Location -LiteralPath $client
try {
    npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw '前端构建失败。' }
} finally {
    Pop-Location
}

$staging = Join-Path $client ('build/update-' + [guid]::NewGuid().ToString('N'))
$appSource = Join-Path $staging 'app'
$desktopSource = Join-Path $appSource 'desktop'
New-Item -ItemType Directory -Path $desktopSource -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $client 'package.json') -Destination $appSource
foreach ($file in 'main.cjs', 'host.cjs', 'preload.cjs') {
    Copy-Item -LiteralPath (Join-Path $client "desktop/$file") -Destination $desktopSource
}
$newAsar = Join-Path $staging 'app.asar'
node $asar pack $appSource $newAsar
if ($LASTEXITCODE -ne 0) { throw 'Electron 资源构建失败。' }

$assets = Join-Path $resources 'dist'
Get-ChildItem -LiteralPath (Join-Path $client 'dist/assets') -File | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $assets ('assets/' + $_.Name)) -Force
}
$newIndex = Join-Path $staging 'index.html'
Copy-Item -LiteralPath (Join-Path $client 'dist/index.html') -Destination $newIndex
$asarPath = Join-Path $resources 'app.asar'
$nextAsar = Join-Path $resources ('app-' + [guid]::NewGuid().ToString('N') + '.next')
Copy-Item -LiteralPath $newAsar -Destination $nextAsar
[IO.File]::Replace($nextAsar, $asarPath, (Join-Path $staging 'previous-app.asar'))
[IO.File]::WriteAllText($workspaceMarker, '1')
[IO.File]::Move($newIndex, (Join-Path $assets 'index.html'), $true)
Write-Output "已更新 $exe"
