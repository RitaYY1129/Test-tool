param(
    [string]$OutputDirectory = "release"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

python -m pip install -e ".[desktop]"
python -m pip install pyinstaller

$targetRoot = Join-Path $projectRoot $OutputDirectory
$targetDirectory = Join-Path $targetRoot "TestPilotAI"

# A release is replaced in place.  This deliberately keeps exactly one
# user-facing installation directory and prevents old versions accumulating.
if (Test-Path -LiteralPath $targetDirectory) {
    Remove-Item -LiteralPath $targetDirectory -Recurse -Force
}

$buildPython = (Get-Command python -CommandType Application -ErrorAction Stop).Source
$uiWorkspace = (Resolve-Path -LiteralPath "docs/UI自动化工作台原型.html").Path
$originalPath = $env:Path
try {
    # 打包依赖已安装在 Python 环境中，避免从宿主工具的 PATH 收入不兼容的系统 DLL。
    $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
    & $buildPython -m PyInstaller `
      --noconfirm `
      --clean `
      --windowed `
      --name TestPilotAI `
      --paths src `
      --add-data "$uiWorkspace;docs" `
      --distpath $targetRoot `
      --workpath build-pyinstaller `
      src/testpilot/main.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 构建失败（退出码 $LASTEXITCODE）"
    }
} finally {
    $env:Path = $originalPath
}

Copy-Item -LiteralPath "README.md" -Destination $targetDirectory
Copy-Item -LiteralPath "docs\user-guide.md" -Destination $targetDirectory
Write-Host "Build complete: $targetDirectory"
