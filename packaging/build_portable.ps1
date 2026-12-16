param(
    [string]$OutDir = "dist\RGB_Laser_Monitor"
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path ".").Path
$app = Join-Path $root "窗台小圃光谱仪新软件\LittleGardenSpectrometer_win_v0.2.3\LittleGardenSpectrometer_win_v0.2.3"
$sysPy = "D:\Users\linrunyuan\AppData\Local\Programs\Python\Python314"
$out = Join-Path $root $OutDir
$runtime = Join-Path $out "runtime"
$my = Join-Path $out "MySoftware"

if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force $runtime, $my | Out-Null

Write-Host "复制 Image2Spectrum 运行库..."
foreach ($item in @("app", "DLLs", "Lib", "site-packages")) {
    Copy-Item -Recurse -Force (Join-Path $app $item) (Join-Path $runtime $item)
}
foreach ($file in @("python314.dll", "python3.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")) {
    Copy-Item -Force (Join-Path $app $file) (Join-Path $runtime $file)
}
Copy-Item -Force (Join-Path $sysPy "python.exe") (Join-Path $runtime "python.exe")
Copy-Item -Force (Join-Path $sysPy "pythonw.exe") (Join-Path $runtime "pythonw.exe")

# matplotlib 默认 TkAgg 需要 tkinter/Tcl；窗台运行库本身没有，必须从系统 Python 补
Write-Host "复制 Tkinter/Tcl..."
foreach ($file in @("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll")) {
    Copy-Item -Force (Join-Path $sysPy "DLLs\$file") (Join-Path $runtime "DLLs\$file")
}
Copy-Item -Recurse -Force (Join-Path $sysPy "Lib\tkinter") (Join-Path $runtime "Lib\tkinter")
Copy-Item -Recurse -Force (Join-Path $sysPy "tcl") (Join-Path $runtime "tcl")

Write-Host "复制 MySoftware..."
# 复制代码/配置，但排除运行期临时目录和无法复制的 i2s_live_*
$robolog = Join-Path $root "_scratch\robocopy_mysoftware.log"
New-Item -ItemType Directory -Force (Split-Path $robolog) | Out-Null
robocopy (Join-Path $root "MySoftware") $my /E /XD "i2s_live_*" "__pycache__" /XF "*.pyc" /R:1 /W:1 /NFL /NDL /NJH /NJS /NP > $robolog
if ($LASTEXITCODE -ge 8) { Get-Content $robolog; throw "robocopy MySoftware failed: $LASTEXITCODE" }

# 便携 runtime 的 site-packages 已带 cv2/colour；删掉 MySoftware 里重复的大文件
foreach ($p in @("part2\vendor\cv2", "part2\vendor\colour")) {
    $full = Join-Path $my $p
    if (Test-Path $full) { Remove-Item -Recurse -Force $full }
}
# 清除旧的运行期子目录
foreach ($p in @("part2\i2s_live_52zslgdq", "part2\i2s_live_mvb4wlwn", "sample_data\image2spectrum")) {
    $full = Join-Path $my $p
    if (Test-Path $full) { Remove-Item -Recurse -Force $full -ErrorAction SilentlyContinue }
}

Write-Host "编译启动 exe..."
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /r:System.Windows.Forms.dll /out:"$out\RGB_Laser_Monitor.exe" (Join-Path $root "packaging\launcher.cs")
if ($LASTEXITCODE -ne 0) { throw "csc failed: $LASTEXITCODE" }

$size = (Get-ChildItem $out -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("便携目录完成: {0}  ({1:N1} MB)" -f $out, ($size / 1MB))
