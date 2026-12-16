param(
    [string]$PortableDir = "dist\RGB_Laser_Monitor",
    [string]$SetupName = "RGB_Laser_Monitor_Setup.exe"
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path ".").Path
$portable = if ([IO.Path]::IsPathRooted($PortableDir)) { $PortableDir } else { Join-Path $root $PortableDir }
$dist = Join-Path $root "dist"
$payload = Join-Path $dist "payload.zip"
$setup = Join-Path $dist $SetupName
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"

if (-not (Test-Path $portable)) { throw "便携目录不存在，请先运行 build_portable.ps1" }
if (Test-Path $payload) { Remove-Item -Force $payload }
Write-Host "压缩 payload.zip..."
# Compress-Archive 在 Tcl 字体上会触发 ACL 写错误；用 Windows 自带 bsdtar
& "$env:WINDIR\System32\tar.exe" -a -cf $payload -C $portable .
if ($LASTEXITCODE -ne 0) { throw "tar failed: $LASTEXITCODE" }

Write-Host "编译安装 exe（内嵌 payload）..."
if (Test-Path $setup) { Remove-Item -Force $setup }
& $csc /nologo /target:winexe /r:System.Windows.Forms.dll /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /resource:"$payload",payload.zip /out:"$setup" (Join-Path $root "packaging\installer.cs")
if ($LASTEXITCODE -ne 0) { throw "csc failed: $LASTEXITCODE" }
if (-not (Test-Path $setup)) { throw "安装 exe 未生成: $setup" }
$size = (Get-Item $setup).Length
Write-Host ("安装包完成: {0}  ({1:N1} MB)" -f $setup, ($size / 1MB))
