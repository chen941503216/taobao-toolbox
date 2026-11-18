#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$OutputDir,
    [string]$PythonDir,
    [string]$EmbedZip,
    [string]$SitePackagesDir,
    [string]$Version = '0.7.5',
    [switch]$Zip
)
$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $OutputDir) { $OutputDir = Join-Path $RepoRoot 'dist' }
$OutputDir = [System.IO.Path]::GetFullPath($OutputDir)
if (-not $PythonDir) {
    $PythonDir = & py -3.11 -c 'import sys; print(sys.base_prefix)'
    if ($LASTEXITCODE -ne 0) { throw '请提供 -PythonDir：带 Tk 的独立 Python 3.11 安装目录。' }
}
$BuildPython = Join-Path $PythonDir 'python.exe'
if (-not (Test-Path $BuildPython -PathType Leaf)) { throw 'PythonDir 中缺少 python.exe。' }
$PythonDir = (Resolve-Path -LiteralPath $PythonDir).Path
$BuildPython = Join-Path $PythonDir 'python.exe'
& $BuildPython -c 'import sys,struct; assert sys.version_info[:2] == (3,11) and struct.calcsize(chr(80)) == 8'
if ($LASTEXITCODE -ne 0) { throw '构建需要独立 Python 3.11 x64。' }
if (-not $SitePackagesDir) {
    $SitePackagesDir = Join-Path $RepoRoot '.venv\Lib\site-packages'
    if (-not (Test-Path $SitePackagesDir -PathType Container)) {
        $SitePackagesDir = Join-Path $PythonDir 'Lib\site-packages'
    }
}
$SitePackagesDir = (Resolve-Path -LiteralPath $SitePackagesDir).Path
if ($EmbedZip) { $EmbedZip = (Resolve-Path -LiteralPath $EmbedZip).Path }
$BundleDir = Join-Path $OutputDir "taobao-toolbox-win64-v$Version"
$Arguments = @('-m', 'toolbox.bundle_manifest', 'build', '--repo', $RepoRoot, '--bundle', $BundleDir,
               '--python-dir', $PythonDir, '--site-packages', $SitePackagesDir, '--version', $Version)
if ($EmbedZip) { $Arguments += @('--embed-zip', $EmbedZip) }
Push-Location $RepoRoot
try {
    # 白名单工具执行复制、生成 BUILD_INFO.json、verify_bundle_directory 自校验。
    & $BuildPython @Arguments
    if ($LASTEXITCODE -ne 0) { throw '白名单构建/完整性校验失败。' }
    $RuntimePython = Join-Path $BundleDir 'runtime\python\python.exe'
    Push-Location $BundleDir
    try {
        & $RuntimePython -B -E -s -c 'import sys,struct; assert sys.version_info[:2] == (3,11) and struct.calcsize(chr(80)) == 8'
        if ($LASTEXITCODE -ne 0) { throw '包内运行时必须为 Python 3.11 x64。' }
        & $RuntimePython -B -E -s -m toolbox.core.env_check
        if ($LASTEXITCODE -ne 0) { throw '包内运行时自检失败，请检查依赖、OCR 模型、系统 Edge 与目录权限。' }
        & $RuntimePython -B -E -s -m toolbox.bundle_manifest verify --bundle $BundleDir
        if ($LASTEXITCODE -ne 0) { throw '构建后校验失败。' }
    } finally { Pop-Location }
    if ($Zip) {
        $ZipPath = "$BundleDir.zip"
        if (Test-Path $ZipPath) { throw 'ZIP 已存在，不覆盖历史产物。' }
        Compress-Archive -LiteralPath $BundleDir -DestinationPath $ZipPath
    }
    Write-Host "构建完成：$BundleDir"
} finally { Pop-Location }
