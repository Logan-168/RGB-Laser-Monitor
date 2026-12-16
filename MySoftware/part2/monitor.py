# -*- coding: utf-8 -*-
"""三路 RGB 激光复合光 + CIE 1931（2°）色度图实时监测。

用法
----
    python monitor.py
    python monitor.py --folder "D:\\光谱数据\\测量光谱"
    python monitor.py --preview preview.png      # 无窗口，保存一张预览图
    python monitor.py --duration 10              # 运行 10 秒后自动退出（测试）

工作方式
--------
* 后台线程每 80 ms 检查一次文件夹，只处理“新出现”的 CSV/TXT 文件；
  文件名中的时间戳用于判断新旧，无需对上千个旧文件反复 stat。
* 读到新文件后立即计算 XYZ / xy 和三路激光峰值，GUI 线程以约 50 FPS
  轮询最新结果并重绘，I/O 与绘图互不阻塞。
* 图上只有一个当前色点（不累积历史轨迹），旁边同步显示 X、Y、Z、x、y。
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import matplotlib

# 预览/测试模式必须在 import pyplot 之前切换后端
_HEADLESS = (
    os.environ.get("CIE_MONITOR_HEADLESS") == "1"
    or any(arg == "--preview" or arg.startswith("--preview=") for arg in sys.argv)
)
if _HEADLESS:
    matplotlib.use("Agg")

import matplotlib.patheffects as path_effects
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Rectangle
from matplotlib.text import Text

from colorimetry import (
    COLOUR_VERSION,
    plot_standard_diagram,
    read_spectrum,
    spectrum_to_XYZ,
    XYZ_to_xy,
    get_laser_peak,
    laser_peak_spectrum,
)

# ====================== 【在这里修改你的配置】======================
def _default_folder() -> Path:
    """安装到别的电脑时不要依赖桌面上的窗台数据目录。"""
    override = os.environ.get("RGB_LASER_DATA_DIR")
    if override:
        return Path(override).expanduser()
    documents = Path.home() / "Documents"
    if not documents.is_dir():
        base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        documents = base / "RGB_Laser_Monitor"
    return documents / "RGB_Laser_Monitor" / "测量光谱"


FOLDER = str(_default_folder())

# 三路激光中心波长（nm）与绘图颜色：R、G、B
LASERS = (
    ("R", 650.0, "#e53935"),
    ("G", 520.0, "#2e7d32"),
    ("B", 450.0, "#1565c0"),
)
LASER_HALF_WIDTH = 15.0      # 峰值搜索半宽（nm）；实测红/绿/蓝约 657/510/455
SCAN_INTERVAL = 0.08         # 后台扫描文件夹的间隔（秒）
UI_INTERVAL = 0.02           # GUI 事件循环间隔（秒，约 50 FPS）
SETTLE_RETRIES = 10          # 文件可能正在写入：最多重试次数
SETTLE_DELAY = 0.02          # 每次重试间隔（秒）
SHOW_EXISTING_ON_START = True  # 启动时先显示文件夹里最新的一张
# =================================================================

_FILE_SUFFIXES = (".csv", ".txt")
_TIMESTAMP_RE = re.compile(r"(\d{8})[_-](\d{6})(\d{3})?")


# ---------------------------------------------------------------------------
# 后台：监听文件夹 + 读取/计算
# ---------------------------------------------------------------------------
class FolderWatcher:
    """以尽量小的开销找出“最新出现”的光谱文件。

    关键点：
    * 首次扫描建立基线，之后只处理新文件名；
    * 先用目录 mtime 判断有没有变化，没变化就不 scandir；
    * 文件名自带 ``YYYYMMDD_HHMMSSmmm`` 时间戳时直接用它排序，不 stat 每个文件。
    """

    def __init__(
        self,
        folder: str | Path,
        suffixes: tuple[str, ...] = _FILE_SUFFIXES,
        show_existing: bool = SHOW_EXISTING_ON_START,
    ) -> None:
        self.folder = Path(folder)
        self.suffixes = tuple(s.lower() for s in suffixes)
        self.show_existing = show_existing
        self.error: str | None = None

        self._seen: set[str] = set()
        self._baseline_done = False
        self._dir_mtime: int | None = None
        self._last_scan = 0.0
        self._fallback_interval = 2.0

    # -- 内部工具 ---------------------------------------------------------
    def _list_names(self) -> list[str]:
        with os.scandir(self.folder) as entries:
            return [
                entry.name
                for entry in entries
                if entry.name.lower().endswith(self.suffixes)
            ]

    @staticmethod
    def _timestamp_key(name: str) -> int | None:
        match = _TIMESTAMP_RE.search(name)
        if not match:
            return None
        digits = match.group(1) + match.group(2) + (match.group(3) or "000")
        try:
            return int(digits)
        except ValueError:
            return None

    def _key(self, name: str) -> int:
        key = self._timestamp_key(name)
        if key is not None:
            return key
        try:
            return (self.folder / name).stat().st_mtime_ns
        except OSError:
            return 0

    # -- 对外接口 ---------------------------------------------------------
    def poll(self) -> Path | None:
        """返回一个新出现的光谱文件；没有新文件时返回 None。"""
        now = time.monotonic()

        try:
            dir_stat = os.stat(self.folder)
        except OSError as exc:
            self.error = f"无法访问文件夹：{self.folder}（{exc.strerror or exc}）"
            return None

        changed = dir_stat.st_mtime_ns != self._dir_mtime
        if not changed and (now - self._last_scan) < self._fallback_interval:
            return None

        self._last_scan = now
        self._dir_mtime = dir_stat.st_mtime_ns

        try:
            names = self._list_names()
        except OSError as exc:
            self.error = f"扫描文件夹失败：{exc}"
            return None

        self.error = None

        if not self._baseline_done:
            self._baseline_done = True
            self._seen.update(names)
            if not self.show_existing or not names:
                return None
            newest = max(names, key=self._key)
            return self.folder / newest

        new_names = [name for name in names if name not in self._seen]
        if not new_names:
            return None

        self._seen.update(new_names)
        newest = max(new_names, key=self._key)
        return self.folder / newest


@dataclass(frozen=True)
class Measurement:
    """一次完整的测量结果，供 GUI 线程读取。"""

    name: str
    path: Path
    seq: int
    read_ms: float
    age_s: float | None
    wavelength: np.ndarray
    intensity: np.ndarray
    X: float
    Y: float
    Z: float
    x: float
    y: float
    peaks: dict[str, tuple[float, float]]
    signal: bool


def _age_seconds(name: str, path: Path) -> float | None:
    match = _TIMESTAMP_RE.search(name)
    if match:
        stamp = match.group(1) + match.group(2) + (match.group(3) or "000")
        try:
            captured = datetime.strptime(stamp, "%Y%m%d%H%M%S%f")
            return max(0.0, time.time() - captured.timestamp())
        except ValueError:
            pass
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return None


class SpectrumReader(threading.Thread):
    """后台线程：监听新文件、读取、计算，把最新结果交给 GUI。"""

    def __init__(self, folder: str | Path) -> None:
        super().__init__(name="spectrum-reader", daemon=True)
        self.folder = Path(folder)
        self._watcher = FolderWatcher(self.folder)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._payload: Measurement | None = None
        self._version = 0
        self._status = "等待光谱仪生成新的 CSV 文件…"
        self._seq = 0

    # -- 线程主体 ---------------------------------------------------------
    def run(self) -> None:  # noqa: D401
        while not self._stop.is_set():
            path = self._watcher.poll()

            if path is None:
                if self._watcher.error:
                    self._set_status(self._watcher.error)
                self._stop.wait(SCAN_INTERVAL)
                continue

            started = time.perf_counter()
            try:
                spectrum = self._read_stable(path)
                measurement = self._analyze(path, spectrum, started)
            except Exception as exc:  # 单次失败不能拖垮整个监听线程
                self._set_status(f"读取失败：{path.name}（{exc}）")
                self._stop.wait(SCAN_INTERVAL)
                continue

            with self._lock:
                self._payload = measurement
                self._version += 1
                self._status = ""

            # 连续采集时可能又来了新文件；稍等片刻再取“最新”的
            self._stop.wait(0.01)

    # -- 内部方法 ---------------------------------------------------------
    def _read_stable(self, path: Path):
        """文件可能还在写入：重试直到内容完整或超时。"""
        last_error: Exception | None = None
        for _ in range(SETTLE_RETRIES):
            try:
                spectrum = read_spectrum(path)
                if spectrum.complete:
                    return spectrum
                last_error = ValueError("文件尚未写完")
            except (OSError, ValueError) as exc:
                last_error = exc
            if self._stop.wait(SETTLE_DELAY):
                raise RuntimeError("监听已停止")
        raise last_error or ValueError("读取失败")

    def _analyze(self, path: Path, spectrum, started: float) -> Measurement:
        # 显示用完整光谱；XYZ 只积分三个激光主峰，避免 etalon/鬼线把
        # 单色激光的色点拉向白色。完整光谱仍保留在 Measurement 里。
        color_intensity = laser_peak_spectrum(
            spectrum.wavelength,
            spectrum.intensity,
            [center for _name, center, _color in LASERS],
        )
        X, Y, Z = spectrum_to_XYZ(spectrum.wavelength, color_intensity)
        x, y = XYZ_to_xy(X, Y, Z)
        peaks = {
            name: get_laser_peak(
                spectrum.wavelength,
                spectrum.intensity,
                center,
                LASER_HALF_WIDTH,
            )
            for name, center, _color in LASERS
        }
        signal = bool(
            math.isfinite(x)
            and math.isfinite(y)
            and (X + Y + Z) > 0.0
        )
        self._seq += 1
        return Measurement(
            name=path.name,
            path=path,
            seq=self._seq,
            read_ms=(time.perf_counter() - started) * 1000.0,
            age_s=_age_seconds(path.name, path),
            wavelength=spectrum.wavelength,
            intensity=spectrum.intensity,
            X=float(X),
            Y=float(Y),
            Z=float(Z),
            x=float(x) if signal else float("nan"),
            y=float(y) if signal else float("nan"),
            peaks=peaks,
            signal=signal,
        )

    def _set_status(self, text: str) -> None:
        with self._lock:
            self._status = text

    # -- GUI 侧接口 -------------------------------------------------------
    def snapshot(self) -> tuple[int, Measurement | None, str]:
        with self._lock:
            return self._version, self._payload, self._status

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
def _fmt_value(value: float) -> str:
    if not math.isfinite(value):
        return "--"
    magnitude = abs(value)
    if magnitude == 0.0:
        return "0.0000"
    if magnitude >= 1e5 or magnitude < 1e-3:
        return f"{value:.4e}"
    return f"{value:.4f}"


def _fmt_peak(value: float) -> str:
    if not math.isfinite(value):
        return "--"
    if abs(value) >= 1e4:
        return f"{value:,.0f}"
    return f"{value:,.1f}"


def _fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return "--"
    if seconds < 5.0:
        return f"{seconds * 1000.0:.0f} ms"
    if seconds < 600.0:
        return f"{seconds:.1f} s"
    if seconds < 3600.0:
        return f"{seconds / 60.0:.1f} min"
    return f"{seconds / 3600.0:.1f} h"


class Dashboard:
    """固定不变的马蹄图 + 每次只更新一个当前色点。"""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

        self.fig = plt.figure(figsize=(14.5, 8.0), facecolor="#f4f6f8")
        try:
            self.fig.canvas.manager.set_window_title(
                "CIE 1931 色度实时监测 · 三路 RGB 激光"
            )
        except Exception:
            pass

        self.fig.suptitle(
            "三路 RGB 激光复合光 · CIE 1931（2°）色度实时监测",
            fontsize=14.5,
            fontweight="bold",
            y=0.985,
            color="#111827",
        )

        # ---- 左：标准色度图（colour-science 官方数据，只在初始化时画一次）----
        self.ax_chroma = self.fig.add_axes([0.035, 0.095, 0.465, 0.845])
        plot_standard_diagram(self.ax_chroma)
        self.ax_chroma.text(
            0.015, 0.985, "colour-science 官方 CIE 1931 2° 数据",
            transform=self.ax_chroma.transAxes,
            fontsize=8.2, color="#6b7280", va="top",
        )

        # 当前色点：单个 marker，set_data 只改位置，不会留下历史轨迹
        self.point, = self.ax_chroma.plot(
            [], [], marker="o", linestyle="none",
            markersize=11, markerfacecolor="#ff1744",
            markeredgecolor="#111111", markeredgewidth=0.8,
            clip_on=False, zorder=30,
        )
        self.point.set_path_effects(
            [path_effects.withStroke(linewidth=3.5, foreground="white"),
             path_effects.Normal()]
        )

        # 细十字虚线，只用于读数，不是轨迹
        self.vline = self.ax_chroma.axvline(
            0.0, color="#263238", lw=0.7, ls=":", alpha=0.0, zorder=5
        )
        self.hline = self.ax_chroma.axhline(
            0.0, color="#263238", lw=0.7, ls=":", alpha=0.0, zorder=5
        )

        self.coord_text = self.ax_chroma.text(
            0.985, 0.975, "", transform=self.ax_chroma.transAxes,
            ha="right", va="top", fontsize=9.5, family="Microsoft YaHei",
            color="#111827",
            bbox=dict(boxstyle="round,pad=0.35", facecolor="white",
                      edgecolor="#cfd8dc", alpha=0.92),
            zorder=40,
        )

        # ---- 右上：光谱曲线 ----
        self.ax_spec = self.fig.add_axes([0.585, 0.455, 0.385, 0.475])
        self.ax_spec.set_facecolor("white")
        self.ax_spec.grid(True, alpha=0.22, lw=0.6)

        for _name, center, color in LASERS:
            self.ax_spec.axvline(
                center, color=color, lw=0.9, ls="--", alpha=0.55, zorder=1
            )

        self.spec_line, = self.ax_spec.plot(
            [], [], lw=1.0, color="#1565c0", zorder=3
        )
        self.peak_scatter = self.ax_spec.scatter(
            [], [], s=55, edgecolors="white", linewidths=1.2, zorder=6
        )

        self.peak_texts: dict[str, Text] = {}
        for index, (name, center, color) in enumerate(LASERS):
            self.peak_texts[name] = self.ax_spec.text(
                0.985, 0.965 - index * 0.09, "",
                transform=self.ax_spec.transAxes,
                ha="right", va="top", fontsize=9.5,
                family="monospace", fontweight="bold", color=color,
                bbox=dict(boxstyle="round,pad=0.22", facecolor="white",
                          edgecolor="none", alpha=0.82),
                zorder=10,
            )

        self.ax_spec.set_xlim(380.0, 780.0)
        self.ax_spec.set_ylim(0.0, 1.0)
        self.ax_spec.set_xlabel("波长 / nm", fontsize=10)
        self.ax_spec.set_ylabel("相对强度 / counts", fontsize=10)
        self.ax_spec.set_title("光谱曲线与三路激光峰值", fontsize=10.5, pad=8,
                               color="#374151")

        # ---- 右下：数值面板 ----
        self.ax_info = self.fig.add_axes([0.585, 0.075, 0.385, 0.315])
        self.ax_info.set_axis_off()
        self.ax_info.set_xlim(0.0, 1.0)
        self.ax_info.set_ylim(0.0, 1.0)
        self.ax_info.add_patch(
            Rectangle(
                (0.0, 0.0), 1.0, 1.0,
                transform=self.ax_info.transAxes,
                facecolor="white", edgecolor="#d5dbe1", lw=1.0, zorder=0,
            )
        )
        self.ax_info.text(
            0.045, 0.94, "当前测量值", fontsize=11, fontweight="bold",
            color="#1f2937", va="top",
        )
        self.ax_info.text(
            0.045, 0.85, "XYZ 为相对积分值，色度坐标与总强度无关",
            fontsize=8.2, color="#6b7280", va="top",
        )
        self.xyz_text = self.ax_info.text(
            0.06, 0.69, "", fontsize=16, family="monospace",
            va="top", linespacing=1.55, color="#111827",
        )
        self.xy_text = self.ax_info.text(
            0.56, 0.69, "", fontsize=16, family="monospace",
            va="top", linespacing=1.55, color="#b71c1c",
        )
        self.ax_info.plot(
            [0.06, 0.94], [0.31, 0.31],
            color="#e5e7eb", lw=1.0, zorder=1,
        )
        self.ax_info.text(
            0.06, 0.11,
            f"文件夹扫描 {SCAN_INTERVAL * 1000:.0f} ms · 界面约 {1 / UI_INTERVAL:.0f} FPS",
            fontsize=8.6, color="#6b7280", va="center",
        )

        # ---- 底部状态栏 ----
        self.status_text = self.fig.text(
            0.035, 0.018, f"监听：{self.folder}",
            fontsize=8.5, color="#5f6b7a",
        )
        self.right_status = self.fig.text(
            0.985, 0.018, "等待数据…",
            fontsize=8.5, color="#5f6b7a", ha="right",
        )

        self._axis_limits: tuple[float, float] | None = None
        self.fig.canvas.draw()

    # -- 更新 -------------------------------------------------------------
    def set_status(self, text: str) -> None:
        if text:
            if text.startswith(("等待", "正在")):
                self.status_text.set_text(f"… {text}")
                self.status_text.set_color("#5f6b7a")
            else:
                self.status_text.set_text(f"⚠ {text}")
                self.status_text.set_color("#c62828")
        else:
            self.status_text.set_text(f"监听：{self.folder}")
            self.status_text.set_color("#5f6b7a")

    def update(self, m: Measurement) -> None:
        if m.signal:
            self.point.set_data([m.x], [m.y])
            self.point.set_visible(True)
            self.vline.set_xdata([m.x, m.x])
            self.hline.set_ydata([m.y, m.y])
            self.vline.set_alpha(0.30)
            self.hline.set_alpha(0.30)
            self.coord_text.set_text(f"x = {m.x:.4f}\ny = {m.y:.4f}")
        else:
            self.point.set_visible(False)
            self.vline.set_alpha(0.0)
            self.hline.set_alpha(0.0)
            self.coord_text.set_text("无有效信号")

        # 光谱曲线
        self.spec_line.set_data(m.wavelength, m.intensity)

        lo = max(300.0, math.floor(float(m.wavelength[0]) / 10.0) * 10.0)
        hi = min(1100.0, math.ceil(float(m.wavelength[-1]) / 10.0) * 10.0)
        if self._axis_limits is None or abs(lo - self._axis_limits[0]) > 3.0 \
                or abs(hi - self._axis_limits[1]) > 3.0:
            self.ax_spec.set_xlim(lo, hi)
            self._axis_limits = (lo, hi)

        # 纵轴带迟滞，避免每帧都在伸缩
        peak_value = max(float(np.max(m.intensity)), 1e-9)
        target_top = max(peak_value * 1.18, 1.0)
        current_top = float(self.ax_spec.get_ylim()[1])
        if target_top > current_top or target_top < current_top * 0.55:
            self.ax_spec.set_ylim(0.0, target_top)

        # 三路峰值标记
        offsets = np.asarray(
            [[m.peaks[name][1], m.peaks[name][0]] for name, _c, _col in LASERS],
            dtype=float,
        )
        self.peak_scatter.set_offsets(offsets)
        self.peak_scatter.set_facecolors([color for _n, _c, color in LASERS])

        for name, _center, _color in LASERS:
            value, peak_wl = m.peaks[name]
            self.peak_texts[name].set_text(
                f"{name} {peak_wl:.0f}nm  {_fmt_peak(value)}"
            )

        # 数值面板
        self.xyz_text.set_text(
            f"X = {_fmt_value(m.X)}\n"
            f"Y = {_fmt_value(m.Y)}\n"
            f"Z = {_fmt_value(m.Z)}"
        )
        if m.signal:
            self.xy_text.set_text(f"x = {m.x:.4f}\ny = {m.y:.4f}")
        else:
            self.xy_text.set_text("x = --\ny = --")

        # 状态栏
        age = _fmt_age(m.age_s)
        self.right_status.set_text(
            f"{m.name}   数据龄 {age}   第 {m.seq} 帧   解析 {m.read_ms:.1f} ms"
        )
        self.set_status("")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="三路 RGB 激光复合光 CIE 1931 色度实时监测"
    )
    parser.add_argument(
        "--folder", default=None,
        help="光谱仪输出文件夹（默认使用脚本顶部的 FOLDER）",
    )
    parser.add_argument(
        "--preview", default=None, metavar="PNG",
        help="不打开窗口，读取最新一张光谱并保存预览图后退出",
    )
    parser.add_argument(
        "--duration", type=float, default=None, metavar="SEC",
        help="运行指定秒数后自动退出（调试用）",
    )
    parser.add_argument(
        "--quiet", action="store_true",
        help="不在控制台打印每次测量的数值",
    )
    return parser.parse_args(argv)


def _print_measurement(m: Measurement) -> None:
    if m.signal:
        xy_text = f"x={m.x:.4f} y={m.y:.4f}"
    else:
        xy_text = "x=-- y=--"
    print(
        f"[{datetime.now():%H:%M:%S}] {m.name}  "
        f"X={_fmt_value(m.X)} Y={_fmt_value(m.Y)} Z={_fmt_value(m.Z)}  "
        f"{xy_text}  "
        f"R={_fmt_peak(m.peaks['R'][0])} "
        f"G={_fmt_peak(m.peaks['G'][0])} "
        f"B={_fmt_peak(m.peaks['B'][0])}  "
        f"({m.read_ms:.1f} ms)"
    )


def _setup_fonts() -> None:
    plt.rcParams["font.sans-serif"] = [
        "Microsoft YaHei",
        "SimHei",
        "Noto Sans CJK SC",
        "Arial Unicode MS",
        "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.autolayout"] = False


def _pump_events(interval: float) -> None:
    """驱动 GUI 事件循环；Agg（无窗口测试）下只休眠。"""
    if matplotlib.get_backend().lower() == "agg":
        time.sleep(interval)
    else:
        plt.pause(interval)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    _setup_fonts()

    folder = Path(args.folder or FOLDER).expanduser()
    print("=" * 72)
    print("CIE 1931（2°）色度实时监测 · 三路 RGB 激光")
    print(f"colour-science {COLOUR_VERSION}（项目内 vendor，无需联网）")
    print(f"监听文件夹：{folder}")
    print(f"激光中心：R={LASERS[0][1]:.0f} nm  "
          f"G={LASERS[1][1]:.0f} nm  B={LASERS[2][1]:.0f} nm")
    print("=" * 72)

    reader = SpectrumReader(folder)
    reader.start()

    dashboard = Dashboard(folder)

    try:
        if args.preview:
            deadline = time.monotonic() + 10.0
            measurement = None
            last_status = ""
            while time.monotonic() < deadline:
                _version, payload, status = reader.snapshot()
                if payload is not None:
                    measurement = payload
                    break
                if status and status != last_status:
                    print(f"状态：{status}")
                    last_status = status
                _pump_events(0.05)
            if measurement is None:
                print("预览失败：10 秒内没有读到任何光谱文件。")
                return 2
            dashboard.update(measurement)
            dashboard.fig.canvas.draw()
            dashboard.fig.savefig(args.preview, dpi=150, facecolor="#f4f6f8")
            print(f"已保存预览图：{args.preview}")
            return 0

        last_version = -1
        last_status = ""
        started = time.monotonic()

        while plt.fignum_exists(dashboard.fig.number):
            version, measurement, status = reader.snapshot()

            if status != last_status:
                dashboard.set_status(status)
                last_status = status
                dashboard.fig.canvas.draw_idle()

            if version != last_version:
                if measurement is not None:
                    dashboard.update(measurement)
                    if not args.quiet:
                        _print_measurement(measurement)
                last_version = version
                dashboard.fig.canvas.draw_idle()

            if args.duration is not None and \
                    time.monotonic() - started >= args.duration:
                break

            _pump_events(UI_INTERVAL)

    except KeyboardInterrupt:
        print("\n已停止（Ctrl+C）")
    finally:
        reader.stop()
        reader.join(timeout=1.0)
        plt.close(dashboard.fig)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
