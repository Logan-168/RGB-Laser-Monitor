这是用于界面演示/自检的**合成**三路激光光谱，不是真实测量数据。

文件：auto_20261021_153000000_(380.0-780.0nm).csv
内容：450 nm（蓝）、520 nm（绿）、650 nm（红）三条高斯峰，
      幅度约为 2000 / 3500 / 8500 counts，合成色度接近白点。

用法：
  python combined_monitor.py --folder sample_data
  python combined_monitor.py --folder sample_data --simulate

真实实验时请把 --folder 指到光谱仪的自动保存目录。
