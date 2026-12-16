三路 RGB 激光控制 + CIE 1931 实时色度监测（part1 + part2 整合版）
====================================================================

版本 1.11
上一版完整备份：..\backup\MySoftware1.10

【这个程序做什么】
在同一个窗口里完成两件事：
  1. 通过 Arduino 串口控制 R、G、B 三路激光的 PWM 强度（0~255）；
  2. **直接打开光谱仪相机**，实时计算 CIE 1931（2°）的 X、Y、Z 和
     色度坐标 x、y，显示标准马蹄图、光谱曲线和数值。

从 1.4 开始，默认不再需要先打开“窗台小圃”软件、也不再需要手动点
“开始自动保存”。程序自己采集、自己计算，并可自己写 CSV 留档。
原来的 CSV 监听模式仍然保留，作为相机不可用时的后备。

【安装包（1.11）】
  安装文件：
      dist\RGB_Laser_Monitor_Setup.exe
  目标电脑不需要安装 Python，也不需要安装窗台小圃。
  双击安装包后：
    * 程序安装到 %LOCALAPPDATA%\Programs\RGB_Laser_Monitor；
    * 在桌面创建“RGB激光光谱仪”快捷方式；
    * 自动启动程序。
  安装包内含：
    * 窗台自带 Python 3.14 运行库、Image2Spectrum 编译模块和依赖；
    * MySoftware 全部代码、user_config.json；
    * 启动 exe、后台 worker。
  默认数据目录：
      %USERPROFILE%\Documents\RGB_Laser_Monitor\测量光谱
  不再使用桌面的“窗台小圃光谱仪数据”目录。
  注意：目标电脑首次运行仍需插入光谱仪相机和 Arduino；安装包只
  解决 Python/窗台模块/依赖问题，不会自动装相机驱动。

界面布局：
  * 左上：CIE 1931 标准色度图 + 当前色点（不保留历史轨迹）；
  * 右上：光谱曲线、R/G/B 三路激光峰值与 counts；
  * 右中：X、Y、Z、x、y 数值；
  * 底部：R/G/B 滑块、常用颜色按钮、串口连接区；
  * 最底部：数据源、文件/相机状态、数据龄、帧号、解析耗时。

【文件结构】
  combined_monitor.py          整合版主程序，运行这个
  README.txt                   本说明

  part1\
    RGB_Laser_Control\
      RGB_Laser_Control.ino    Arduino 程序（推荐直接在 Arduino IDE 打开上传）
    新建 文本文档.txt          原始 Arduino 代码（内容与 .ino 相同）
    laser_controller.py        电脑端串口控制模块

  part2\
    monitor.py                 CSV 监听版（原 part2 程序）
    colorimetry.py             光谱解析、XYZ/xy、标准色度图
    camera_source.py           独立相机采集（OpenCV，不依赖窗台小圃）
    camera_names.py            DirectShow 相机名枚举，排除 vivo/虚拟摄像头
    camera_choice.json         上次成功打开的相机序号（自动生成/可手改）
    image2spectrum_worker.py   无界面调用新版窗台 Image2Spectrum 的后台 worker
    image2spectrum_source.py   worker 的 CSV 监听包装，供主界面使用
    README.txt                 part2 单独版说明
    vendor\colour\             colour-science 0.4.7
    vendor\serial\             pyserial 3.5
    vendor\cv2\                OpenCV 5.0.0（相机采集）
    vendor\*-LICENSE/说明      第三方库的许可证/来源说明

  sample_data\                 合成三路激光光谱，仅用于演示/自检
  example_combined.png         整合界面示例图
  启动光谱监测.bat             一键启动正式模式（后台 Image2Spectrum）
  启动示例模式.bat             一键启动 mock 演示，不需要相机/Arduino

【第一次使用（按顺序）】
  1. 上传 Arduino 程序
     用 Arduino IDE 打开
         part1\RGB_Laser_Control\RGB_Laser_Control.ino
     选择板子型号和端口，点“上传”。
     接线：D9 = R，D10 = G，D11 = B（PWM 输出），串口 9600。
     上传完成后，关闭 Arduino IDE 的“串口监视器”，否则电脑端打不开串口。
     （原始代码同样保存在 part1\新建 文本文档.txt）

  2. 接好光谱仪相机
     把光谱仪的 USB 相机插到电脑。
     Image2Spectrum 后台模式会先枚举 DirectShow 相机名，跳过
     “vivo办公套件摄像头”等虚拟/手机投屏设备，优先选择 USB-ZH。
     并读取桌面上窗台小圃的 default_config.json：
         camera_id / 曝光 / YUY2 / ROI 390~690 / 波长标定点
     不会把笔记本自带的 640×480 摄像头误当成光谱仪。

  3. 关闭旧的采集软件
     运行本程序前，请关闭“窗台小圃”软件和其他占用相机的程序，
     否则相机可能打不开。

  4. 启动整合程序
     推荐直接双击 MySoftware 文件夹里的：
         启动光谱监测.bat
     它会在后台调用新版窗台的 Image2Spectrum 模块，不打开窗台界面。
     也可以在命令行执行：
         python combined_monitor.py --source image2spectrum
     旧版直接 OpenCV 相机模式仍保留：
         python combined_monitor.py --source camera

  5. 连接 Arduino
     把 Arduino 插到电脑 USB。
     * 程序启动时会自动检测 USB/Arduino 串口并连接；
     * 如果没连上，点底部“刷新”，程序会把检测到的 USB 串口填进
       “串口”框，再点“连接”；
     * 也可以直接在“串口”框输入 COM 号（例如 COM5），按回车或点“连接”。
     打开串口后 Arduino 会复位，程序会等约 2 秒再发命令，这是正常的。

  6. 控制激光并观察色度
     拖动 R/G/B 滑块，或点“全灭 / 白 / 红 / 绿 / 蓝”。
     左边的色点、右边的光谱和 XYZ 数值会随光谱实时更新。
     只显示当前点，不保留历史轨迹。

【Image2Spectrum 后台模式（1.8）】
  这是目前推荐、也是“一键启动”使用的模式：
    * 用户只运行 combined_monitor，**不需要打开窗台小圃界面/EXE**；
    * 程序在后台启动 part2\image2spectrum_worker.py，由它 import
      新版窗台的 app\image2spectrum.cp314-win_amd64.pyd；
    * worker 把光谱写成 CSV，主程序监听并显示；Flet/asyncio 不进入
      主界面进程，worker 卡住/崩溃不会拖死激光控制；
    * 仍然依赖新版窗台的 app/ 和 site-packages/ 目录；路径找不到时，
      可用 --app-root 指定；
    * 没有仪器时可用合成光谱验证整条链路：
          python combined_monitor.py --source image2spectrum --mock --no-save --simulate
      或直接双击“启动示例模式.bat”。

  一键启动：
      双击 启动光谱监测.bat
    它等价于：
          python combined_monitor.py --source image2spectrum
    Image2Spectrum 模式的光谱 CSV 写到：
          <光谱文件夹>\image2spectrum\i2s_*.csv
    不再直接写标准测量文件夹，避免界面启动时读到旧的 auto_*.csv
    而显示一条不会变化的历史光谱；worker.log 也在该子目录里。

  相机名/虚拟摄像头：
    * worker 启动前会枚举 DirectShow 名称，跳过“vivo办公套件摄像头”、
      手机投屏/虚拟摄像头，优先选择 USB-ZH 光谱仪；
    * 如果只剩虚拟摄像头，程序会明确报错，而不是测到手机画面。
    * 波长标定以 MySoftware\user_config.json 为准；不存在才退回
      default_config.json。修改 user_config 后重启程序生效。
    * worker 会显式调用 generate_wavelength_array() 生成 1920 点波长
      数组，并用 averageif_380_780_1nm() 取 1 nm 平均/辐照修正后的
      光谱，避免波长数组初始全 0 导致峰位错误。

【相机模式说明】
  * 程序优先读 MySoftware\user_config.json，不需要窗台小圃的界面；
  * 相机采集在后台线程，界面保持响应；
  * 光谱处理按旧版 V0.3 的 Module_Spectrometer.vb 移植：
      - 每列 B/G/R 在 ROI 内求和后再除以 ROI 高度；
      - SpecArray 帧间上升/下降速度 0.3；
      - AddFilter 正向 + 反向 IIR，KFilter=0.8；
      - 显示前减去 AverageBGNoise=2.2，乘当前配置的辐照系数，
        再限制到 MaxV=800；
  * 显示完整的 380~780 nm 连续谱，不再做波段门控/锁峰；
  * 波长使用 MySoftware\user_config.json 的标定点（旧版 V0.3 的
    270~1200 线性映射不适合当前已标定的硬件）；
  * 默认每 0.5 s 把当前光谱写成一张新的 CSV 到
    “窗台小圃光谱仪数据\测量光谱”：
        auto_YYYYMMDD_HHMMSSmmm_(380.0-780.0nm).csv
    只有检测到有效信号时才写，避免全黑帧刷出一堆空文件；
  * 相机模式的 counts 是相机像素的原始强度（0~765 量级），和窗台小圃
    保存的归一化 counts 数值尺度可能不同；x、y 色度坐标不受整体缩放影响；
  * 不想写 CSV 就加 --no-save；
  * 启动时用 DirectShow 读取相机名称，自动排除
    “vivo办公套件摄像头”、手机投屏、虚拟摄像头等，默认优先
    USB-ZH 光谱仪（当前 DirectShow 序号 0）；
  * 优先打开上次成功使用的相机序号（part2\camera_choice.json），
    但名称属于虚拟摄像头时会跳过；第一次运行用
    default_config.json 的 camera_id（默认 0）；
  * 如果 USB-ZH 被 vivo 办公套件占用，程序**不会**回退到 vivo，
    而是提示“请先退出 vivo 办公套件”，避免测到手机投屏画面；
  * 也可以显式指定：python combined_monitor.py --camera 0/1/2
    （显式指定时才允许打开虚拟摄像头）；

【相机不可用时】
  程序会自动回退到 CSV 监听模式，界面底部会显示
      “数据源：CSV 监听：...（相机不可用）”
  这时可以：
    * 检查相机 USB/驱动/是否被其他软件占用；
    * 或者按原来的方式打开窗台小圃自动保存，再用 --source csv；
    * 只用合成数据看界面：
          python combined_monitor.py --source csv --folder sample_data
          python combined_monitor.py --source csv --folder sample_data --simulate

【常用命令】
  python combined_monitor.py
  python combined_monitor.py --port COM5
  python combined_monitor.py --camera 1
  python combined_monitor.py --no-save
  python combined_monitor.py --source csv --folder "D:\我的光谱数据\测量光谱"
  python combined_monitor.py --preview preview.png
  python combined_monitor.py --simulate            # 假 Arduino，不控制真实激光
  python combined_monitor.py --no-serial           # 启动时不自动连接串口

  参数说明：
    --source     camera（默认，直接开相机）/ image2spectrum（后台调用新版窗台）/
                 csv（监听旧 CSV）
    --mock       仅 image2spectrum：合成光谱，不需要相机
    --app-root   新版窗台根目录（含 app/ 与 site-packages/）
    --camera     相机序号，默认自动选非虚拟相机
    --no-save    不写 CSV（image2spectrum/camera 均适用）
    --folder     CSV 文件夹/相机 CSV 保存目录
    --port       Arduino 串口，例如 COM5
    --preview    无窗口保存一张预览图后退出
    --duration   运行指定秒数后自动退出（调试）
    --quiet      不在控制台打印光谱数值
    --simulate   假 Arduino 演示模式（不控制真实激光）
    --no-serial  启动时不自动连接串口

【串口协议（与 part1 Arduino 程序一致）】
  电脑 -> Arduino ： "R G B\n"      三个 0~255 整数，空格分隔
  Arduino -> 电脑 ： "✅ 已设置： R=... , G=... , B=..."
  波特率 9600，8N1。
  电脑端最多约 16 次/秒发送，拖动滑块时只发最新值，不会刷爆串口；
  9600 波特率下给 Arduino 的回复留了余量。

【三路激光波长】
  色度图/光谱图上的三路峰值标记使用 part2\monitor.py 顶部的 LASERS：
      R = 650 nm，G = 520 nm，B = 450 nm
  如果激光中心波长不同，改这三个数即可（不影响串口控制）。
  相机模式的峰值标签也以这三个中心为基准；如果你确认实际红光/绿光
  中心是 660/500 等，建议同步改这里。
  峰值搜索范围是中心波长 ±8 nm，可在 LASER_HALF_WIDTH 修改。
  实测当前三路主峰约为 R=654、G=516、B=454 nm；±4 nm 属于激光
  二极管/标定的正常偏差，峰位本身不是马蹄图偏移的原因。

【色度积分方式（1.10）】
  * 光谱图仍然显示完整的 380~780 nm 曲线，不做门控；
  * 但计算 X/Y/Z 时只积分三路激光主峰 ±6 nm：
      - 先在各中心 ±30 nm 内找最高峰；
      - 只有峰高 >= 全局最强峰的 15% 才认为该激光是打开的；
      - 这样绿光旁边 538~578 nm 的 etalon/鬼线/次峰不会被算进色度；
  * 实测绿光全谱积分 x≈0.19、y≈0.67，主峰积分 x≈0.03~0.04、
    y≈0.77~0.79，接近 512~516 nm 的光谱轨迹；
  * 如果某路激光很弱（<15%），它不会参与色度积分；需要测很弱的
    混色时，可把 colorimetry.py 的 min_fraction 调低。

【安全设计】
  * 程序启动默认 R=G=B=0（全灭）。
  * 每次“连接”成功后都会先归零，避免带着上次的亮度直接出光。
  * 点“断开”或关闭程序时，会先发送 0 0 0 再关闭串口。
  * 但软件归零不能代替硬件安全：激光务必加柔光纸/漫反射，避免直射
    眼睛和传感器；大功率激光请使用独立电源开关和联锁。

【串口自动检测规则】
  * 只自动连接 USB/Arduino/CH340/CH341/CP210/FTDI 这一类串口；
  * 不会自动连接蓝牙虚拟串口（BTHENUM），避免误连到手机/蓝牙设备；
  * 如果电脑上只有蓝牙串口，状态栏会提示“未检测到 USB 串口”，
    此时请手动输入 Arduino 的 COM 号再点“连接”。

【依赖与来源】
  Python 3.10+（已在 Python 3.14 测试）。
  需要：numpy、scipy、matplotlib。
  colour-science 0.4.7、pyserial 3.5、OpenCV 5.0.0 已放在 part2\vendor，
  不需要联网 pip。OpenCV 体积较大（约 82 MB），这是为了完全独立采集。
  如果误删了 vendor，可执行：
      pip install colour-science pyserial opencv-python

【常见问题】
  1. 相机打不开 / 回退到 CSV
     - 关闭窗台小圃、Arduino IDE 串口监视器、其他相机程序；
     - 检查 USB 线和相机驱动；
     - 用 --camera 0/1/2 逐个试；
     - 确认相机分辨率 >=1600；笔记本自带 640×480 摄像头会被忽略。

  2. 相机开了但光谱全 0 / 无有效信号
     - 镜头盖是否打开、激光/光源是否照进光谱仪；
     - 相机是否选错（试 --camera 1）；
     - 光谱线是否落在配置的 ROI 390~690 行内；
     - 可在窗台小圃里确认相机画面正常，再回到本程序。

  3. 相机模式下色点位置和以前略有差别
     - 本程序按旧版 V0.3 的 VB 算法逐段移植，但相机、标定和
       辐照系数使用当前硬件/配置；和窗台新版不保证逐位相同；
     - 波长标定直接使用 default_config.json 的标定点；
     - 如果只是相对比较，通常足够；要做严格对比，固定光源下对照一次。

  4. 状态栏“未检测到 USB 串口”
     - 换一根能传数据的 USB 线；
     - 安装 CH340/CP210 驱动（Arduino 克隆板常见）；
     - 插好后点“刷新”；
     - 设备管理器里看 Arduino 占用的 COM 号，手动填进“串口”框。

  5. 点“连接”提示“无法打开 COMx / 拒绝访问”
     - 关掉 Arduino IDE 的串口监视器、其他串口助手；
     - 确认 COM 号没有被别的程序占用；
     - 拔插 USB 后 COM 号可能变化，点“刷新”重新选。

  6. 显示“已连接”但收不到 Arduino 回复
     - 确认 Arduino 里运行的是 part1 的程序，波特率 9600；
     - 确认选的是 Arduino 的 COM 口，不是蓝牙串口；
     - 关闭 Arduino IDE 串口监视器后重新连接。

  7. 连接后滑块有反应但激光不亮
     - 检查 D9/D10/D11 接线、激光模块电源和共地；
     - 确认激光模块支持 PWM 调光（有些模块只支持 ON/OFF）；
     - 先把滑块调到 128 左右测试，不要一上来就 255。

  8. 中文显示成方框
     - 程序优先使用“微软雅黑”；系统没有的话，在 monitor.py 的
       _setup_fonts() 里换成本机已有的中文字体。

【关于旧源码】
  窗台小圃 V0.3 的 VB.NET 源码在
      ..\窗台小圃光谱仪软件和资料\窗台小圃V0.3-软件源码.zip
  它用于理解相机、光谱处理和保存流程；本程序的 camera_source.py 是
  独立 Python 实现，不导入也不修改窗台小圃的新版 .pyd。

【安全提醒】
  激光属于强光源。测量时务必使用柔光纸（1~3 层）或漫反射面，
  避免直射眼睛、相机和光谱仪传感器；不要在有反光物体的开放空间
  长时间点亮高功率激光。软件默认全灭、退出归零只是辅助，不能替代
  硬件断电和联锁。
