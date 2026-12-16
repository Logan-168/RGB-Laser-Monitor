CIE 1931（2°）马蹄形色度图实时监测程序 · 使用说明
=====================================================

版本 1.2
上一版完整备份：..\backup\MySoftware1.1

【注意】这是 part2 单独版本（只监测光谱/色度）。
带 RGB 激光串口控制、并可直接开相机采集的整合版是上一级的
combined_monitor.py，说明见上一级的 README.txt（版本 1.11）。
相机采集模块是 camera_source.py；本文件描述的是旧的 CSV 监听方式，
仍然可用。

【这是什么】
本程序监听窗台小圃光谱仪自动保存的 CSV 文件（每次采集新建一个带时间戳的
文件），读取最新一条光谱，计算 CIE 1931 2° 的 X、Y、Z 三刺激值和色度坐标
x、y，并在标准马蹄形色度图上实时移动一个当前色点。图上不保留历史轨迹。

同时显示：
  * 左图：colour-science 官方 CIE 1931 2° 标准色度图 + 当前色点；
  * 右图：光谱曲线、R/G/B 三路激光峰值位置与 counts；
  * 右下面板：X、Y、Z、x、y 数值；
  * 底部：监听文件夹、最新文件名、数据龄、帧号、解析耗时。

【文件组成（整个 MySoftware 文件夹一起拷贝）】
  monitor.py        主程序，运行这个
  colorimetry.py    光谱解析、XYZ/xy 计算、标准色度图绘制
  vendor\colour\    colour-science 0.4.7（已内置，不需要联网安装）
  vendor\colour-LICENSE.txt   colour-science 的 BSD-3-Clause 许可证
  example_preview.png  界面示例（用合成的三路激光数据生成，仅展示布局）
  README.txt        本说明

  ※ vendor\colour 是 colour-science 官方包的完整副本（BSD-3-Clause，
    版本与随机附带的窗台小圃新软件一致），因此换电脑也不用重新 pip。
  ※ 如果误删了 vendor，程序会提示安装：pip install colour-science

【运行环境（只需一次）】
  Python 3.10 及以上（已在 Python 3.14 测试）。
  需要 numpy、scipy、matplotlib：
      pip install numpy scipy matplotlib
  说明：colour-science 内部依赖 scipy；多数电脑已经装好。若提示缺少
  scipy，执行上面的命令即可。不需要 pandas。

【配置（打开 monitor.py 改开头的常量）】
  FOLDER = r"C:\Users\linrunyuan\Desktop\窗台小圃光谱仪数据\测量光谱"
      —— 光谱仪自动保存 CSV 的文件夹（保留开头的 r 和两边的引号）。
         默认值就是本机实际使用的目录。

  LASERS = (("R", 650.0, "#e53935"), ("G", 520.0, "#2e7d32"), ("B", 450.0, "#1565c0"))
      —— 三路激光的中心波长（nm）和绘图颜色。按实际激光改波长。

  LASER_HALF_WIDTH = 4.0
      —— 在中心波长 ±4 nm 内找峰值 counts。

  SCAN_INTERVAL = 0.08
      —— 后台检查新文件的间隔（秒）。0.08 = 80 ms。

  UI_INTERVAL = 0.02
      —— 界面事件循环间隔（秒），约 50 FPS。

  SHOW_EXISTING_ON_START = True
      —— 启动时先显示文件夹里最新的一张；设 False 则只等新文件。

【运行】
  方法一：在 MySoftware 文件夹里打开命令提示符，执行
      python monitor.py

  方法二：临时指定别的文件夹，不改代码
      python monitor.py --folder "D:\我的光谱数据\测量光谱"

  方法三：先生成一张预览图（不开窗口，便于检查）
      python monitor.py --preview preview.png

  方法四：运行固定秒数后自动退出（调试用）
      python monitor.py --duration 10

  运行时按 Ctrl+C 或关闭窗口即可停止。

【为什么能低延迟、不卡顿】
  1. 后台线程专门监听文件夹和解析文件，GUI 线程只负责画图，两者不互相阻塞。
  2. 用“目录 mtime + 已见文件名集合”做增量扫描：只有出现新文件才读取，
     不会每 80 ms 把几千个旧文件重新 stat 一遍。
  3. 文件名里的 YYYYMMDD_HHMMSSmmm 时间戳直接用于判断新旧；连续采集时如果
     一次扫描发现多个新文件，只取最新的一个，自动丢弃中间帧，保证“跟得上”。
  4. 色点用单个 marker 的 set_data 更新，光谱曲线用 set_data 更新，不重建
     图形、不累积对象；只有数据变化时才 draw_idle。
  5. 文件可能正在写入：自动重试最多 10 次（每次 20 ms），读完整才计算；
     不完整的数据不会让色点乱跳。

【CSV 格式兼容性】
  程序会自动识别编码（UTF-8 / GBK / UTF-16）、分隔符（逗号 / 制表符 /
  分号 / 空格）、表头（Wavelength、Intensity、Nanometers、Counts、波长、
  强度等）、表头前的说明行，以及“分号分隔 + 逗号小数点”的欧洲格式。
  实际光谱仪输出形如：
      Wavelength,Intensity
      380.23,0.00
      380.74,0.00
      ...
  文件名形如：
      auto_20261019_215731964_(380.0-780.0nm).csv
  程序用文件名里的时间戳判断新旧；也能读 .txt（如 Nanometers/Counts）。

【色度学说明】
  * 配色函数、光谱轨迹全部来自 colour-science 的
    "CIE 1931 2 Degree Standard Observer" 官方数据集（360~830 nm，1 nm），
    没有手工录入任何轨迹点，因此马蹄形不会变形。
  * XYZ 用梯形法对“光谱强度 × 配色函数”积分得到。输入是相对 counts，
    所以 X、Y、Z 的绝对大小没有光功率意义；x、y 与整体缩放无关，可以
    直接用于比较颜色。若需要绝对色度/亮度，必须先做辐照度定标。
  * 三路激光的峰值 counts 是在中心波长 ±4 nm 内取最大值；激光线很窄，
    这个值可用于观察每路光的相对强弱。

【常见问题】
  1. 报“找不到 colour-science”
     确认 MySoftware\vendor\colour 文件夹存在。若没有，执行：
         pip install colour-science
     或从备份里把 vendor 文件夹拷回来。

  2. 窗口里中文变成方框
     程序优先使用“微软雅黑”。若系统没有，安装任意中文字体，或把
     monitor.py 里 _setup_fonts() 的字体名改成你电脑上有的中文字体。

  3. 一直显示“等待光谱仪生成新的 CSV 文件…”
     检查 FOLDER 是否就是光谱仪“自动保存”的目录；确认光谱仪已经开始
     自动采集；路径中有中文/空格不影响，但建议保留 r"" 写法。

  4. 状态栏提示“读取失败 / 文件尚未写完”
     正常现象：程序抢在写入完成前读到了文件，会自动重试；若仍失败，
     会跳过这一帧等下一个新文件，不会崩溃。

  5. 色点不动 / 显示“无有效信号”
     当前光谱强度接近 0（没光、遮挡、曝光太低），或 x+y+z 为 0。
     先确认激光照进光谱仪、软件上能看到峰，再观察色点。

  6. 文件夹里文件太多了（几万个）
     程序只处理新文件，旧文件不影响速度；但目录扫描会随文件数缓慢变慢。
     建议定期把旧 CSV 移到归档文件夹，或只保留最近一次实验的数据。

  7. 色点位置与肉眼颜色有偏差
     这是 DIY 光谱仪：输出的是相对 counts，未做绝对辐照度定标，波长
     校准也有误差；用于课堂演示和相对比较足够，不能当作专业色度计。
     激光测量务必加柔光纸（1~3 层）或打漫反射面，避免传感器饱和。

【本次 1.2 版主要改动】
  * 用 colour-science 官方 CMF/光谱轨迹替换原先手工写入的 5 nm 坐标表；
    马蹄图直接用 colour.plotting 的 CIE 1931 标准图。
  * 重写监听逻辑：增量扫描、文件名时间戳排序、只取最新帧、文件写完重试。
  * 后台线程解析 + GUI 线程刷新，窗口不再被文件 I/O 卡住。
  * 只保留当前色点（单个 marker 更新），增加十字读数线和 XYZ/xy 数值面板。
  * CSV 解析支持多种编码、分隔符、表头和元数据行，去掉 pandas 依赖。
