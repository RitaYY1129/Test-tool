param(
    [string]$OutputDirectory = "release-react",
    [string]$Python
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
    $localPython = Join-Path $root ".venv-1/Scripts/python.exe"
    $Python = if (Test-Path -LiteralPath $localPython) { $localPython } else { (Get-Command python -CommandType Application).Source }
}
$Python = (Resolve-Path -LiteralPath $Python).Path
$client = Join-Path $root "client"
$axeScript = Join-Path $client 'node_modules/axe-core/axe.min.js'
$axeLicense = Join-Path $client 'node_modules/axe-core/LICENSE'
$staging = Join-Path $client ("build/desktop-" + [guid]::NewGuid().ToString("N"))
$destination = Join-Path $root $OutputDirectory
New-Item -ItemType Directory -Path $staging -Force | Out-Null

Push-Location -LiteralPath $client
try {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
} finally {
    Pop-Location
}

Push-Location -LiteralPath $root
try {
    $savedPath = $env:Path
    try {
        # 只从系统目录解析系统 DLL，避免把宿主程序的同名依赖带进打包产物。
        $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
        & $Python -m PyInstaller --noconfirm --console --name engine --paths src --exclude-module PySide6 `
            --add-data "${axeScript}:testpilot/resources" `
            --add-data "${axeLicense}:testpilot/resources/axe-core" `
            --add-data "src/testpilot/engines/ego_replay.mjs:testpilot/engines" `
            --distpath $staging --workpath (Join-Path $staging "work") --specpath $staging src/testpilot/web.py
        if ($LASTEXITCODE -ne 0) { throw "Python 执行服务构建失败" }
    } finally {
        $env:Path = $savedPath
    }

    node (Join-Path $client "desktop/package.cjs") (Join-Path $staging "engine") $destination
    if ($LASTEXITCODE -ne 0) { throw "Electron 打包失败" }
} finally {
    Pop-Location
}
