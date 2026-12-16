# -*- coding: utf-8 -*-
"""Part1 + Part2 整合程序：三路 RGB 激光控制 + CIE 1931 实时色度监测。

同一个窗口里：
  * 下方：R/G/B 三个 0~255 滑块、常用颜色按钮、Arduino 串口连接；
  * 左上：CIE 1931 标准马蹄图 + 当前色点；
  * 右上：光谱曲线与三路激光峰值；
  * 右中：X、Y、Z、x、y 数值。

运行：
    python combined_monitor.py                 # 默认直接开相机
    python combined_monitor.py --source csv    # 监听旧 CSV
    python combined_monitor.py --port COM5
    python combined_monitor.py --preview preview.png
    python combined_monitor.py --simulate       # 演示模式，不接 Arduino
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap
import time
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
PART1 = ROOT / "part1"
PART2 = ROOT / "part2"
VENDOR = PART2 / "vendor"
for _path in (PART1, PART2, VENDOR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import matplotlib

_HEADLESS = (
    os.environ.get("CIE_MONITOR_HEADLESS") == "1"
    or any(arg == "--preview" or arg.startswith("--preview=") for arg in sys.argv)
)
if _HEADLESS:
    matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from matplotlib.widgets import Button, Slider, TextBox

import monitor as part2
from camera_source import CameraSpectrumSource
from image2spectrum_source import Image2SpectrumSource
from laser_controller import (
    LaserController,
    SERIAL_AVAILABLE,
    autodetect_port,
    list_serial_ports,
    ports_summary,
)

# ====================== 【在这里修改你的配置】======================
FOLDER = part2.FOLDER
AUTO_CONNECT = True           # 启动时若检测到 USB/Arduino 串口就自动连接
DEFAULT_RGB = (0, 0, 0)       # 启动默认全灭，安全
# =================================================================

_PRESETS = (
    ("全灭", 0, 0, 0),
    ("白", 255, 255, 255),
    ("红", 255, 0, 0),
    ("绿", 0, 255, 0),
    ("蓝", 0, 0, 255),
)

_MODE_LABELS = {
    "direct": "直驱",
    "human": "人眼匹配",
}

# 滑块逻辑满量程 255 对应的实际 PWM。
# 人眼匹配模式下，三路滑块均置于最大位置时实际输出为 255/68/26，
# 用来把三路单色激光混合到接近 D65 白点。
_MODE_SCALE = {
    "direct": (1.0, 1.0, 1.0),
    "human": (1.0, 68.0 / 255.0, 26.0 / 255.0),
}


class CombinedDashboard(part2.Dashboard):
    """在 part2 的图基础上加一排激光控制器。"""

    def __init__(
        self,
        folder: Path,
        laser: LaserController,
        *,
        initial_port: str = "",
        ports=None,
        source_label: str = "",
        spectrum_source=None,
    ) -> None:
        part2._setup_fonts()
        self.source_label = source_label or f"CSV 监听：{folder}"
        self.spectrum_source = spectrum_source
        super().__init__(folder)
        self.laser = laser
        self._ports = list(ports or [])
        self._ports_hint = ""
        self._serial_text = ""
        self._batch = False
        self._last_measurement = None
        self.calibration_mode = False
        self.calibration_points: list[tuple[float, float]] = []
        self.calibration_artists: list = []
        self.mode = "direct"
        self.actual_rgb = (0, 0, 0)

        self.fig.set_size_inches(15.0, 8.8)
        self.fig.suptitle(
            "三路 RGB 激光控制 · CIE 1931（2°）色度实时监测",
            fontsize=14.5,
            fontweight="bold",
            y=0.985,
            color="#111827",
        )

        # ---- 重排：给底部控制条腾空间 ----
        self.ax_chroma.set_position([0.025, 0.270, 0.43, 0.680])
        self.ax_spec.set_position([0.505, 0.580, 0.470, 0.370])
        self.ax_info.set_position([0.505, 0.285, 0.470, 0.265])
        self.status_text.set_position((0.025, 0.012))
        self.right_status.set_position((0.975, 0.012))

        self._build_control_panel(initial_port)
        self.fig.canvas.mpl_connect("button_press_event", self._on_spec_click)
        self.fig.canvas.mpl_connect("key_press_event", self._on_key)
        self._on_slider()  # 初始化数值文字，并把目标设为 0 0 0
        self.set_status("")

        self.fig.canvas.draw()

    # ------------------------------------------------------------------
    # 控制面板
    # ------------------------------------------------------------------
    def _build_control_panel(self, initial_port: str) -> None:
        # 底板
        self.fig.patches.append(
            Rectangle(
                (0.02, 0.045), 0.96, 0.175,
                transform=self.fig.transFigure,
                facecolor="white", edgecolor="#d5dbe1", lw=1.0,
                zorder=-10,
            )
        )
        self.fig.text(
            0.04, 0.202, "激光强度控制（0–255）",
            fontsize=10.5, fontweight="bold", color="#1f2937",
            va="center",
        )
        self.fig.text(
            0.420, 0.060,
            "拖动滑块即发送；未连接时只预览数值",
            fontsize=8.0, color="#6b7280", va="center",
        )

        # ---- R/G/B 滑块 ----
        self.sliders: dict[str, Slider] = {}
        self.value_texts = {}
        slider_y = {"R": 0.175, "G": 0.135, "B": 0.095}

        for name, _center, color in part2.LASERS:
            y = slider_y[name]
            ax = self.fig.add_axes([0.085, y, 0.26, 0.024])
            slider = Slider(
                ax, "", 0, 255,
                valinit=DEFAULT_RGB[("RGB".index(name))],
                valstep=1,
                color=color,
                initcolor="none",
            )
            slider.valtext.set_visible(False)
            slider.label.set_visible(False)
            slider.on_changed(self._on_slider)
            ax.set_facecolor("white")
            for spine in ax.spines.values():
                spine.set_visible(False)
            ax.tick_params(
                left=False, bottom=False, labelleft=False, labelbottom=False
            )
            self.sliders[name] = slider

            self.fig.text(
                0.050, y + 0.012, name,
                fontsize=12, fontweight="bold", color=color,
                ha="left", va="center",
            )
            self.value_texts[name] = self.fig.text(
                0.355, y + 0.012, "0",
                fontsize=12, family="monospace",
                ha="left", va="center", color="#111827",
            )

        # ---- 相机曝光 ----
        try:
            initial_exposure = int(getattr(self.spectrum_source, "exposure", -7))
        except Exception:
            initial_exposure = -7
        initial_exposure = max(-12, min(-2, initial_exposure))
        self.exposure_text = self.fig.text(
            0.355, 0.071, str(initial_exposure),
            fontsize=11, family="monospace",
            ha="left", va="center", color="#111827",
        )
        self.fig.text(
            0.050, 0.071, "曝光",
            fontsize=10, fontweight="bold", color="#374151",
            ha="left", va="center",
        )
        exposure_ax = self.fig.add_axes([0.085, 0.060, 0.26, 0.022])
        self.exposure_slider = Slider(
            exposure_ax, "", -12, -2,
            valinit=initial_exposure,
            valstep=1,
            color="#90a4ae",
            initcolor="none",
        )
        self.exposure_slider.valtext.set_visible(False)
        self.exposure_slider.label.set_visible(False)
        self.exposure_slider.on_changed(self._on_exposure)
        exposure_ax.set_facecolor("white")
        for spine in exposure_ax.spines.values():
            spine.set_visible(False)
        exposure_ax.tick_params(
            left=False, bottom=False, labelleft=False, labelbottom=False
        )

        # ---- 常用颜色按钮 ----
        # 必须保存 Button 的强引用：只放在局部变量里会被 Python 回收，
        # Axes 还在、按钮也能画出来，但 on_clicked 回调会失效。
        self.preset_buttons = []
        for index, (label, r, g, b) in enumerate(_PRESETS):
            ax = self.fig.add_axes([0.420 + index * 0.050, 0.150, 0.045, 0.045])
            button = Button(ax, label, color="#ffffff", hovercolor="#e3f2fd")
            button.label.set_fontsize(8.8)
            button.on_clicked(
                lambda _event, rr=r, gg=g, bb=b: self._apply_preset(rr, gg, bb)
            )
            self.preset_buttons.append(button)

        # ---- 波长校准 ----
        cal_ax = self.fig.add_axes([0.675, 0.195, 0.040, 0.022])
        self.calibration_button = Button(
            cal_ax, "校准", color="#ffffff", hovercolor="#f3e5f5"
        )
        self.calibration_button.label.set_fontsize(8.4)
        self.calibration_button.on_clicked(self._toggle_calibration)

        # ---- 激光输出模式 ----
        mode_ax = self.fig.add_axes([0.420, 0.196, 0.155, 0.020])
        self.mode_button = Button(
            mode_ax, f"模式：{_MODE_LABELS[self.mode]}",
            color="#ffffff", hovercolor="#fff3e0",
        )
        self.mode_button.label.set_fontsize(8.0)
        self.mode_button.on_clicked(self._toggle_mode)

        # ---- 串口 ----
        port_ax = self.fig.add_axes([0.720, 0.150, 0.100, 0.045])
        self.port_box = TextBox(
            port_ax, " 串口 ", initial=initial_port or "",
            textalignment="center",
        )
        self.port_box.label.set_fontsize(8.8)
        self.port_box.on_submit(lambda text: self._connect(text))

        connect_ax = self.fig.add_axes([0.830, 0.150, 0.055, 0.045])
        self.connect_button = Button(
            connect_ax, "连接", color="#ffffff", hovercolor="#e3f2fd"
        )
        self.connect_button.label.set_fontsize(8.8)
        self.connect_button.on_clicked(self._toggle_connection)

        refresh_ax = self.fig.add_axes([0.890, 0.150, 0.050, 0.045])
        self.refresh_button = Button(
            refresh_ax, "刷新", color="#ffffff", hovercolor="#e3f2fd"
        )
        self.refresh_button.label.set_fontsize(8.8)
        self.refresh_button.on_clicked(self._refresh_ports)

        self.serial_status = self.fig.text(
            0.420, 0.092, "",
            fontsize=8.2, color="#6b7280",
            va="center", ha="left",
        )

        # 如果启动时已经知道端口，先显示提示
        if initial_port:
            self._ports_hint = f"检测到串口：{ports_summary(self._ports)}"
        elif self._ports:
            self._ports_hint = (
                f"未检测到 USB 串口；检测到 {ports_summary(self._ports)}"
                "（蓝牙/虚拟口），请手动输入 Arduino 的 COM 口"
            )
        else:
            self._ports_hint = "未检测到串口，插好 Arduino 后点“刷新”"

    # ------------------------------------------------------------------
    # 光谱更新 / 波长校准
    # ------------------------------------------------------------------
    def update(self, measurement) -> None:
        self._last_measurement = measurement
        super().update(measurement)

    def _measurement_pixels(self, measurement) -> np.ndarray | None:
        try:
            data = np.loadtxt(
                measurement.path, delimiter=",", skiprows=1, ndmin=2
            )
            if (
                data.ndim == 2
                and data.shape[1] >= 3
                and data.shape[0] == measurement.wavelength.size
            ):
                return data[:, 2].astype(float)
        except Exception:
            pass
        return None

    def _clear_calibration_artists(self) -> None:
        for artist in self.calibration_artists:
            try:
                artist.remove()
            except Exception:
                pass
        self.calibration_artists.clear()

    def _on_key(self, event) -> None:
        if event.key == "escape" and self.calibration_mode:
            self.calibration_mode = False
            self.calibration_points = []
            self._clear_calibration_artists()
            self.calibration_button.label.set_text("校准")
            self.set_status("已取消波长校准")
            self.fig.canvas.draw_idle()

    def _draw_calibration_point(
        self, wavelength: float, intensity: float, standard: float
    ) -> None:
        line = self.ax_spec.axvline(
            wavelength, color="#7b1fa2", lw=1.0, ls="--", alpha=0.8
        )
        text = self.ax_spec.annotate(
            f"{standard:g} nm",
            xy=(wavelength, intensity),
            xytext=(5, 12),
            textcoords="offset points",
            fontsize=8.5,
            color="#6a1b9a",
        )
        self.calibration_artists.extend([line, text])

    def _ask_standard_wavelength(self) -> float | None:
        try:
            import tkinter as tk
            from tkinter import simpledialog

            parent = None
            try:
                parent = self.fig.canvas.get_tk_widget().winfo_toplevel()
            except Exception:
                parent = getattr(tk, "_default_root", None)
            return simpledialog.askfloat(
                "波长校准",
                "请输入该峰的标准波长 (nm)：",
                parent=parent,
                minvalue=300.0,
                maxvalue=1200.0,
            )
        except Exception as exc:
            self.set_status(f"无法打开波长输入框：{exc}")
            return None

    def _on_spec_click(self, event) -> None:
        if not self.calibration_mode:
            return
        if event.inaxes is not self.ax_spec or event.xdata is None:
            return
        m = self._last_measurement
        if m is None:
            self.set_status("还没有光谱数据，无法校准")
            return
        pixels = self._measurement_pixels(m)
        if pixels is None:
            self.set_status("当前 CSV 没有像素列，无法做像素级校准；请重启更新后的程序")
            return

        wl = np.asarray(m.wavelength, dtype=float)
        values = np.asarray(m.intensity, dtype=float)
        idx = int(np.argmin(np.abs(wl - float(event.xdata))))
        lo = max(0, idx - 30)
        hi = min(wl.size, idx + 31)
        if hi - lo < 5:
            return
        local = values[lo:hi]
        local_idx = lo + int(np.argmax(local))
        a = max(lo, local_idx - 12)
        b = min(hi, local_idx + 13)
        weights = np.maximum(values[a:b] - float(np.min(values[a:b])), 0.0)
        if float(weights.sum()) <= 0.0:
            center_px = float(pixels[local_idx])
            center_wl = float(wl[local_idx])
        else:
            center_px = float(np.average(pixels[a:b], weights=weights))
            center_wl = float(np.average(wl[a:b], weights=weights))

        standard = self._ask_standard_wavelength()
        if standard is None:
            return
        self.calibration_points.append((center_px, float(standard)))
        self._draw_calibration_point(center_wl, float(values[local_idx]), standard)
        self.set_status(
            f"已记录 {len(self.calibration_points)} 个点："
            f"像素 {center_px:.1f} → {standard:g} nm；可继续点下一个峰"
        )
        self.fig.canvas.draw_idle()

    def _toggle_calibration(self, _event=None) -> None:
        if not self.calibration_mode:
            if self._last_measurement is None:
                self.set_status("还没有光谱数据，无法进入校准")
                return
            if self._measurement_pixels(self._last_measurement) is None:
                self.set_status("当前 CSV 没有像素列，请重启更新后的程序再校准")
                return
            self.calibration_mode = True
            self.calibration_points = []
            self._clear_calibration_artists()
            self.calibration_button.label.set_text("完成")
            self.set_status("校准模式：点击谱峰，输入标准波长；点“完成”保存")
            self.fig.canvas.draw_idle()
            return
        if len(self.calibration_points) < 2:
            self.set_status("至少需要选择 2 个峰才能校准")
            return
        self._finish_calibration()

    def _finish_calibration(self) -> None:
        points = sorted(self.calibration_points, key=lambda item: item[0])
        pixels = np.asarray([p[0] for p in points], dtype=float)
        wavelengths = np.asarray([p[1] for p in points], dtype=float)
        if pixels.size < 2:
            self.set_status("至少需要 2 个校准点")
            return
        if float(np.min(np.diff(pixels))) <= 0 or float(np.min(np.diff(wavelengths))) <= 0:
            self.set_status("校准点顺序异常：标准波长应随像素递增，请重新选择")
            return
        config_path = ROOT / "user_config.json"
        try:
            config = {}
            if config_path.exists():
                config = json.loads(config_path.read_text(encoding="utf-8"))
                backup = config_path.with_name(
                    "user_config.before_calibration_"
                    + datetime.now().strftime("%Y%m%d_%H%M%S")
                    + ".json"
                )
                backup.write_bytes(config_path.read_bytes())
            config["calibration_pixels"] = {
                f"{wl:g}": int(round(px))
                for px, wl in zip(pixels, wavelengths)
            }
            config_path.write_text(
                json.dumps(config, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            self.set_status(f"保存校准失败：{exc}")
            return

        source = self.spectrum_source
        if source is not None and hasattr(source, "apply_calibration"):
            source.apply_calibration(config["calibration_pixels"])
        self.calibration_mode = False
        self.calibration_points = []
        self._clear_calibration_artists()
        self.calibration_button.label.set_text("校准")
        note = "（2 点线性近似）" if pixels.size == 2 else "（已按多点拟合）"
        self.set_status(f"波长校准已保存 {note}，正在应用")
        self.fig.canvas.draw_idle()

    # ------------------------------------------------------------------
    # 滑块 / 按钮回调
    # ------------------------------------------------------------------
    def _on_exposure(self, value) -> None:
        exposure = int(round(float(value)))
        try:
            self.exposure_text.set_text(str(exposure))
        except Exception:
            pass
        source = self.spectrum_source
        if source is not None and hasattr(source, "set_exposure"):
            source.set_exposure(exposure)

    def _on_slider(self, _value=None) -> None:
        if self._batch:
            return
        values = {
            name: int(round(slider.val))
            for name, slider in self.sliders.items()
        }
        scale = _MODE_SCALE[self.mode]
        actual = {
            name: max(0, min(255, int(round(value * factor))))
            for (name, value), factor in zip(values.items(), scale)
        }
        for name, value in actual.items():
            self.value_texts[name].set_text(str(value))
        self.actual_rgb = (actual["R"], actual["G"], actual["B"])
        self.laser.set_rgb(*self.actual_rgb)
        # Slider.set_val 自己会 draw_idle；这里不再重复触发整图重绘，
        # 拖动时更跟手。预设按钮在 _apply_preset 里统一重绘一次。

    def _toggle_mode(self, _event=None) -> None:
        self.mode = "human" if self.mode == "direct" else "direct"
        self.mode_button.label.set_text(f"模式：{_MODE_LABELS[self.mode]}")
        self._on_slider()
        self.fig.canvas.draw_idle()

    def _apply_preset(self, r: int, g: int, b: int) -> None:
        self._batch = True
        try:
            for name, value in zip(("R", "G", "B"), (r, g, b)):
                self.sliders[name].set_val(value)
        finally:
            self._batch = False
        self._on_slider()
        self.fig.canvas.draw_idle()

    def _connect(self, port_text: str) -> None:
        port = str(port_text).strip()
        if not port:
            self._ports_hint = "请先填写串口（例如 COM5），或点“刷新”"
            self.update_serial(self.laser.snapshot())
            return
        if self.laser.connect(port):
            # 安全起见：每次新连接都先归零，避免带着上次的亮度直接出光
            self._apply_preset(0, 0, 0)
        self.fig.canvas.draw_idle()

    def _toggle_connection(self, _event=None) -> None:
        if self.laser.snapshot().connected:
            self.laser.disconnect()
        else:
            self._connect(self.port_box.text)
        self.fig.canvas.draw_idle()

    def _refresh_ports(self, _event=None) -> None:
        self._ports = list_serial_ports()
        best = autodetect_port()
        if best:
            self.port_box.set_val(best)
            self._ports_hint = f"检测到 USB 串口：{ports_summary(self._ports)}"
        elif self._ports:
            self._ports_hint = (
                f"未检测到 USB 串口；检测到 {ports_summary(self._ports)}，"
                "请手动输入 Arduino 的 COM 口"
            )
        else:
            self._ports_hint = "未检测到串口，请检查 USB 线和驱动"
        self.update_serial(self.laser.snapshot())
        self.fig.canvas.draw_idle()

    # ------------------------------------------------------------------
    # 数据源状态
    # ------------------------------------------------------------------
    def set_status(self, text: str) -> None:
        if text:
            super().set_status(text)
            return
        label = textwrap.shorten(
            f"数据源：{self.source_label}", width=80, placeholder="…"
        )
        self.status_text.set_text(label)
        self.status_text.set_color("#5f6b7a")

    # ------------------------------------------------------------------
    # 串口状态显示
    # ------------------------------------------------------------------
    def update_serial(self, state) -> None:
        if not SERIAL_AVAILABLE:
            text = "pyserial 不可用：请确认 part2\\vendor\\serial 存在"
            color = "#c62828"
        elif state.error:
            text = f"串口错误：{state.error}"
            color = "#c62828"
        elif state.connected:
            if state.ready:
                text = f"{state.port} 已连接 · 已发送 {state.sent_count} 次"
                if state.ack:
                    text += f" · {state.ack}"
                color = "#2e7d32"
            else:
                text = f"{state.port} 已打开，等待 Arduino 复位…"
                color = "#ef6c00"
        else:
            text = self._ports_hint or "未连接"
            color = "#6b7280"

        text = textwrap.shorten(text, width=86, placeholder="…")
        if text != self._serial_text:
            self._serial_text = text
            self.serial_status.set_text(text)
            self.serial_status.set_color(color)
            self.fig.canvas.draw_idle()

        label = "断开" if state.connected else "连接"
        if self.connect_button.label.get_text() != label:
            self.connect_button.label.set_text(label)
            self.fig.canvas.draw_idle()


# ---------------------------------------------------------------------------
# 演示模式：没有 Arduino 时也能看滑块/连接状态
# ---------------------------------------------------------------------------
class _DemoSerial:
    """假的 Arduino：收到命令后回同样的确认行，不控制真实硬件。"""

    def __init__(self) -> None:
        self._rx = b""
        self._written: list[bytes] = []
        self.is_open = True

    def write(self, data: bytes) -> int:
        self._written.append(bytes(data))
        parts = data.decode("ascii", "ignore").split()
        if len(parts) == 3:
            ack = (
                f"\u2705 已设置： R={parts[0]} , G={parts[1]} , B={parts[2]}\r\n"
            )
            self._rx += ack.encode("utf-8")
        return len(data)

    def flush(self) -> None:
        return None

    @property
    def in_waiting(self) -> int:
        return len(self._rx)

    def read(self, size: int) -> bytes:
        data, self._rx = self._rx[:size], self._rx[size:]
        return data

    def close(self) -> None:
        self.is_open = False


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RGB 激光控制 + CIE 1931 色度实时监测（part1+part2）"
    )
    parser.add_argument("--folder", default=None, help="CSV 文件夹/相机 CSV 保存目录")
    parser.add_argument("--source", choices=("camera", "csv", "image2spectrum"), default="camera",
                        help="数据源：camera=直接开相机（默认），image2spectrum=后台调用窗台模块，csv=监听旧 CSV")
    parser.add_argument("--mock", action="store_true",
                        help="仅 image2spectrum：用合成光谱测试后台链路，不打开相机")
    parser.add_argument("--app-root", default=None,
                        help="新版窗台根目录（含 app/ 与 site-packages/）")
    parser.add_argument("--camera", type=int, default=None, metavar="N",
                        help="相机序号（默认按名称自动找 USB-ZH；N=强制指定）")
    parser.add_argument("--no-save", action="store_true",
                        help="相机模式下不写 CSV，只实时显示")
    parser.add_argument("--port", default=None, help="Arduino 串口，如 COM5")
    parser.add_argument("--preview", default=None, metavar="PNG",
                        help="无窗口保存预览图后退出")
    parser.add_argument("--duration", type=float, default=None, metavar="SEC",
                        help="运行指定秒数后退出（调试）")
    parser.add_argument("--quiet", action="store_true", help="不在控制台打印光谱数值")
    parser.add_argument("--no-serial", action="store_true", help="启动时不自动连接串口")
    parser.add_argument("--simulate", action="store_true",
                        help="演示模式：假 Arduino，不控制真实激光")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    part2._setup_fonts()

    folder = Path(args.folder or FOLDER).expanduser()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Documents 被 OneDrive/权限限制时退回本地应用数据目录
        folder = (
            Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            / "RGB_Laser_Monitor"
            / "测量光谱"
        )
        folder.mkdir(parents=True, exist_ok=True)
    ports = list_serial_ports()

    if args.simulate:
        laser = LaserController(
            serial_factory=lambda _port, _baud: _DemoSerial(),
            boot_delay=0.3,
        )
        initial_port = "DEMO"
    else:
        laser = LaserController()
        initial_port = (args.port or autodetect_port() or "").strip()

    print("=" * 72)
    print("三路 RGB 激光控制 + CIE 1931（2°）色度实时监测")
    print(f"光谱文件夹：{folder}")
    print(f"检测到的串口：{ports_summary(ports) if ports else '无'}")
    print(f"Arduino 端口：{initial_port or '未检测到（可手动填写后连接）'}")

    reader = None
    source_label = ""
    if args.source == "image2spectrum":
        try:
            image2spectrum_source = Image2SpectrumSource(
                folder,
                camera_id=args.camera,
                save_csv=not args.no_save,
                mock=args.mock,
                app_root=args.app_root,
            )
            image2spectrum_source.start()
            reader = image2spectrum_source
            source_label = (
                "Image2Spectrum 后台"
                + ("（mock）" if args.mock else f" 相机{image2spectrum_source.camera_index}")
            )
            if image2spectrum_source.save_csv:
                source_label += f" · CSV→{image2spectrum_source.save_dir}"
            else:
                source_label += " · 不保存 CSV"
        except Exception as exc:
            print(f"Image2Spectrum 后台启动失败，回退到 CSV 监听：{exc}")
            reader = part2.SpectrumReader(folder)
            reader.start()
            source_label = f"CSV 监听：{folder}（Image2Spectrum 不可用）"
    elif args.source == "camera":
        try:
            camera_source = CameraSpectrumSource(
                folder,
                camera_id=args.camera,
                save_csv=not args.no_save,
            )
            camera_source.start()
            reader = camera_source
            source_label = (
                f"相机{camera_source.camera_index}"
                + (f" {camera_source.camera_name}" if camera_source.camera_name else "")
                + f" {camera_source.width}×{camera_source.height}"
            )
            if camera_source.save_dir is not None:
                source_label += f" · CSV→{folder}"
            else:
                source_label += " · 不保存 CSV"
        except Exception as exc:
            print(f"相机启动失败，回退到 CSV 监听：{exc}")
            reader = part2.SpectrumReader(folder)
            reader.start()
            source_label = f"CSV 监听：{folder}（相机不可用）"
    else:
        reader = part2.SpectrumReader(folder)
        reader.start()
        source_label = f"CSV 监听：{folder}"

    print(f"数据源：{source_label}")
    print("=" * 72)

    dashboard = CombinedDashboard(
        folder, laser, initial_port=initial_port, ports=ports,
        source_label=source_label,
        spectrum_source=reader if hasattr(reader, "set_exposure") else None,
    )

    if args.simulate:
        laser.connect("DEMO")
    elif AUTO_CONNECT and initial_port and not args.no_serial:
        laser.connect(initial_port)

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
                part2._pump_events(0.05)
            if measurement is None:
                print("预览失败：10 秒内没有读到任何光谱数据。")
                return 2
            dashboard.update(measurement)
            # 给串口线程一点时间产生 ack
            part2._pump_events(0.30)
            dashboard.update_serial(laser.snapshot())
            dashboard.fig.canvas.draw()
            dashboard.fig.savefig(args.preview, dpi=150, facecolor="#f4f6f8")
            print(f"已保存预览图：{args.preview}")
            return 0

        last_version = -1
        last_status = ""
        last_print = 0.0
        started = time.monotonic()

        while plt.fignum_exists(dashboard.fig.number):
            version, measurement, status = reader.snapshot()

            if status != last_status:
                if not getattr(dashboard, "calibration_mode", False):
                    dashboard.set_status(status)
                last_status = status
                dashboard.fig.canvas.draw_idle()

            if version != last_version:
                if measurement is not None:
                    dashboard.update(measurement)
                    now = time.monotonic()
                    if not args.quiet and now - last_print >= 0.5:
                        part2._print_measurement(measurement)
                        last_print = now
                last_version = version
                dashboard.fig.canvas.draw_idle()

            dashboard.update_serial(laser.snapshot())

            if args.duration is not None and \
                    time.monotonic() - started >= args.duration:
                break

            part2._pump_events(part2.UI_INTERVAL)

    except KeyboardInterrupt:
        print("\n已停止（Ctrl+C）")
    finally:
        reader.stop()
        reader.join(timeout=1.0)
        laser.shutdown()
        # 交互模式下不主动销毁 Tk 窗口：用户关窗时它已经销毁，
        # 直接让进程退出可避开个别 Tk/输入法在销毁阶段的无害提示。
        if matplotlib.get_backend().lower() == "agg":
            plt.close(dashboard.fig)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
