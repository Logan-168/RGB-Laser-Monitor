# RGB Laser Monitor

三路 RGB 激光控制 + CIE 1931（2°）色度实时监测软件。

GitHub 仓库：<https://github.com/Logan-168/RGB-Laser-Monitor>

## 功能

- 通过 Arduino 串口控制 R/G/B 三路激光 PWM（0–255）；
- 通过 USB-ZH 光谱仪相机采集光谱，实时计算 CIE 1931 的 X、Y、Z 与色度坐标 x、y；
- 显示 CIE 1931 马蹄图、完整光谱曲线和 R/G/B 主峰；
- 支持按名称自动寻找 USB-ZH 相机，不主动打开非目标虚拟摄像头；
- 支持原始 IIR 光谱显示、曝光调节及过曝提示；
- 支持点击谱峰、输入标准波长进行像素级波长校准；
- 支持两种激光输出模式：
  - **直驱模式**：滑块值直接作为 PWM；
  - **人眼匹配模式**：滑块满量程按 R:G:B = 255:68:26 映射，用于混合到接近 D65 白点。

本实验三支激光的中心波长约为 R=650 nm、G=520 nm、B=450 nm。人眼匹配模式的 255:68:26 是固定的
PWM 映射，用于接近 D65 白点；它不等同于由 CIE 颜色匹配函数解出的光谱强度比，实际使用时应结合
相机响应和激光功率进行验证或微调。

## 目录

```text
MySoftware/
  combined_monitor.py          主程序
  user_config.json             相机/标定/曝光配置
  part1/
    laser_controller.py        Arduino 串口控制
    RGB_Laser_Control/         Arduino 固件
  part2/
    monitor.py                 光谱监听、色度计算与界面
    colorimetry.py             CIE 1931 计算
    camera_source.py           OpenCV 相机与采样
    camera_names.py            DirectShow 相机名枚举
    image2spectrum_source.py   Image2Spectrum worker 封装
    image2spectrum_worker.py   Image2Spectrum 后台采集与 CSV 输出
packaging/
  build_portable.ps1           构建 Windows 便携运行目录
  build_installer.ps1          构建 Windows 安装包
  launcher.cs / installer.cs   启动器与安装器
```

## 运行依赖

Python 3.14（Windows 64 位）下需要：

```bash
pip install -r requirements.txt
```

主采集流程还依赖窗台小圃新版 `Image2Spectrum` 编译模块：

```text
app/ 与 site-packages/ 由窗台运行库提供
```

该第三方模块/运行库不包含在本仓库中，需要单独准备。没有该模块时，可使用 CSV 监听或 mock 模式查看界面。

## 快速运行

```bash
python MySoftware/combined_monitor.py --source image2spectrum
```

演示模式（不需要相机和 Arduino）：

```bash
python MySoftware/combined_monitor.py --source image2spectrum --mock --simulate
```

## 相机选择

程序按 DirectShow 设备名优先选择 `USB-ZH`，只打开选中的相机，不主动探测非目标虚拟摄像头。成功选择的序号会写入数据目录的 `ui_settings.json`。

## 波长校准

1. 运行程序并看到光谱；
2. 点击“校准”；
3. 点击谱峰，输入该谱峰的标准波长；
4. 重复添加多个点（建议至少 3 个，覆盖蓝/绿/红）；
5. 点击“完成”保存并应用。

校准使用原始像素坐标，保存到 `MySoftware/user_config.json` 的 `calibration_pixels`。

## 打包

`dist/`、`backup/` 和 `MySoftware/part2/vendor/` 不纳入 Git 仓库。Windows 安装包最大约 180 MB，超过 GitHub 普通单文件限制，本仓库不包含安装包；需要时可在 GitHub Releases 中单独上传。

## 许可证

本项目采用 MIT License，详见 [LICENSE](LICENSE)。
