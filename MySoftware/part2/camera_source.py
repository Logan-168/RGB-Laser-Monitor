# -*- coding: utf-8 -*-
"""独立相机光谱源：用 OpenCV 直接采集光谱仪相机，不再启动窗台小圃软件。

设计目标
--------
* 读取桌面上窗台小圃的 ``default_config.json``（相机 ID、曝光、ROI、波长标定）；
* 用 OpenCV 打开 USB 相机，按配置设置 1920×1080 / YUY2 / 曝光；
* 在背景线程里取帧、提取光谱、做背景扣除/平滑，直接产出 Measurement；
* 可选按时间戳写 CSV，格式与窗台小圃一致，方便留档；
* 找不到 1600 以上的光谱仪相机时抛 CameraUnavailable，由主程序回退到 CSV 监听。

注意：这是独立实现，不导入窗台小圃的 .pyd；OpenCV 放在 part2/vendor/cv2。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

# 降低 OpenCV 在枚举不存在相机时的 INFO/WARN 噪音
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")

# OpenCV 放在项目 vendor，避免依赖全局安装
_VENDOR_DIR = Path(__file__).resolve().parent / "vendor"
if _VENDOR_DIR.is_dir():
    _vendor_str = str(_VENDOR_DIR)
    if _vendor_str not in sys.path:
        sys.path.insert(0, _vendor_str)

try:
    import cv2
except Exception as exc:  # pragma: no cover - vendor 缺失时
    cv2 = None  # type: ignore[assignment]
    _CV2_ERROR: Exception | None = exc
else:
    _CV2_ERROR = None

try:
    from monitor import Measurement, LASERS, LASER_HALF_WIDTH
    from colorimetry import (
        spectrum_to_XYZ,
        XYZ_to_xy,
        get_laser_peak,
        laser_peak_spectrum,
    )
    from camera_names import list_camera_names, is_virtual_camera
except Exception as exc:  # pragma: no cover
    raise ImportError(
        "camera_source 需要 part2 目录在 sys.path 中（monitor/colorimetry）"
    ) from exc


def _irradiance_coefficients(config: dict) -> tuple[np.ndarray, np.ndarray]:
    """把 config 里的 custom_irradiance_coef 变成 380~780 nm 的插值函数。"""
    raw = config.get("custom_irradiance_coef")
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        values = np.asarray(raw, dtype=np.float64)
        wavelengths = np.linspace(380.0, 780.0, values.size)
        values = np.where(np.isfinite(values) & (values > 0), values, 1.0)
        return wavelengths, values
    return (
        np.asarray([380.0, 780.0]),
        np.asarray([1.0, 1.0]),
    )


class CameraUnavailable(RuntimeError):
    """没有找到可用的光谱仪相机。"""


_DEFAULT_CONFIG = {
    "camera_id": 0,
    "exposure_value": -6,
    "compression_format": "YUY2",
    "roi_start_row": 390,
    "roi_end_row": 690,
    "sigma_Gaussian": 0.5,
    "calibration_pixels": {
        "365.02": 334,
        "404.66": 410,
        "435.83": 469,
        "546.07": 673,
        "611.00": 793,
        "871.67": 1268,
        "1092.15": 1679,
    },
}

_MIN_CAMERA_WIDTH = 1600          # 笔记本 640×480/1280×1024 摄像头不当作光谱仪
_DEFAULT_CAMERA_ID = 0            # 首次运行默认；之后优先用上次成功的相机序号
_CAMERA_CHOICE_FILE = Path(__file__).resolve().parent / "camera_choice.json"
_MEASURE_INTERVAL = 0.10          # 10 Hz 输出到界面
_SAVE_INTERVAL = 0.50             # 2 Hz 写 CSV

# ===== 旧版窗台小圃 V0.3 的处理常数（Module_Spectrometer.vb） =====
# txt_Filter=30 -> KFilter=(100-30)/100+0.1=0.8
# txt_RisingSpeed=30 / txt_FallingSpeed=30 -> KSpeed=0.3
_LEGACY_K_FILTER = 0.80
_LEGACY_K_SPEED_UP = 0.30
_LEGACY_K_SPEED_DW = 0.30
_LEGACY_BG_NOISE = 2.2
_LEGACY_MAX_V = 800.0
_LEGACY_UV380 = 2.568
_LEGACY_IR780 = 1.41


def _read_json(path: Path) -> dict:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gbk", "utf-16"):
        try:
            return json.loads(raw.decode(encoding))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    raise ValueError(f"无法解析配置：{path}")


def load_camera_config(folder: str | Path | None = None) -> dict:
    """优先用项目里的 user_config.json，再退回光谱数据旁的 default_config.json。"""
    candidates: list[Path] = [
        Path(__file__).resolve().parent.parent / "user_config.json"
    ]
    if folder is not None:
        candidates.append(Path(folder).expanduser().parent / "user_config.json")
        candidates.append(Path(folder).expanduser().parent / "default_config.json")
    candidates.append(
        Path.home() / "Desktop" / "窗台小圃光谱仪数据" / "default_config.json"
    )
    candidates.append(Path(__file__).resolve().parent.parent / "default_config.json")

    config = dict(_DEFAULT_CONFIG)
    for path in candidates:
        if path.is_file():
            try:
                loaded = _read_json(path)
            except Exception:
                continue
            config.update(loaded)
            config["_config_path"] = str(path)
            break
    return config


def _load_saved_camera_id() -> int | None:
    try:
        data = _read_json(_CAMERA_CHOICE_FILE)
        value = int(data.get("camera_id"))
        if 0 <= value <= 15:
            return value
    except Exception:
        pass
    return None


def _save_camera_id(camera_id: int) -> None:
    try:
        _CAMERA_CHOICE_FILE.write_text(
            json.dumps({"camera_id": int(camera_id)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def _calibration_items(config: dict) -> list[tuple[int, float]]:
    raw = config.get("calibration_pixels") or {}
    items: list[tuple[int, float]] = []
    if isinstance(raw, dict):
        for wavelength, pixel in raw.items():
            try:
                items.append((int(float(pixel)), float(wavelength)))
            except (TypeError, ValueError):
                continue
    items.sort(key=lambda item: item[0])
    return items


def _wavelength_array(width: int, config: dict) -> np.ndarray:
    """像素索引 -> 波长（nm）。用标定点做三次多项式拟合。"""
    items = _calibration_items(config)
    pixels = np.arange(width, dtype=np.float64)
    if len(items) >= 4:
        px = np.asarray([item[0] for item in items], dtype=np.float64)
        wl = np.asarray([item[1] for item in items], dtype=np.float64)
        try:
            coeff = np.polyfit(px, wl, 3)
            result = np.polyval(coeff, pixels)
        except Exception:
            result = np.interp(pixels, px, wl)
    elif len(items) >= 2:
        px = np.asarray([item[0] for item in items], dtype=np.float64)
        wl = np.asarray([item[1] for item in items], dtype=np.float64)
        result = np.interp(pixels, px, wl)
    else:
        result = np.linspace(380.0, 780.0, width)

    # 标定异常时退回单调线性，避免产生负波长/倒序
    if not np.all(np.isfinite(result)) or result[-1] <= result[0]:
        result = np.linspace(380.0, 780.0, width)
    return result


def _fourcc(code: str) -> int:
    code = (code or "YUY2")[:4].ljust(4)
    try:
        return cv2.VideoWriter_fourcc(*code)
    except Exception:
        return 0


def _apply_camera_settings(cap, config: dict) -> None:
    width = 1920
    height = 1080
    fps = 30.0
    # 先设格式，再设分辨率；不同摄像头驱动顺序可能不同，失败就忽略
    try:
        cap.set(cv2.CAP_PROP_FOURCC, _fourcc(config.get("compression_format", "YUY2")))
    except Exception:
        pass
    for prop, value in (
        (cv2.CAP_PROP_FRAME_WIDTH, width),
        (cv2.CAP_PROP_FRAME_HEIGHT, height),
        (cv2.CAP_PROP_FPS, fps),
        (cv2.CAP_PROP_BUFFERSIZE, 1),
    ):
        try:
            cap.set(prop, value)
        except Exception:
            pass
    try:
        if hasattr(cv2, "CAP_PROP_AUTO_EXPOSURE"):
            cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.25)  # DirectShow: manual
    except Exception:
        pass
    try:
        cap.set(cv2.CAP_PROP_EXPOSURE, float(config.get("exposure_value", -6)))
    except Exception:
        pass


def _grab_frame(cap) -> np.ndarray | None:
    for _ in range(6):
        try:
            ok, frame = cap.read()
        except Exception:
            ok, frame = False, None
        if ok and frame is not None and frame.size:
            return frame
        time.sleep(0.05)
    return None


def probe_camera_index(config: dict, index: int) -> tuple[int, int]:
    """只打开指定序号并验证是否是 1920 光谱仪，不扫描其他相机。"""
    if cv2 is None:
        raise CameraUnavailable(f"OpenCV 不可用：{_CV2_ERROR}")
    backends = []
    for name in ("CAP_DSHOW", "CAP_MSMF", "CAP_ANY"):
        backend = getattr(cv2, name, None)
        if backend is not None and backend not in backends:
            backends.append(backend)
    last_error = None
    for backend in backends:
        cap = None
        try:
            cap = cv2.VideoCapture(int(index), backend)
            if not cap.isOpened():
                continue
            _apply_camera_settings(cap, config)
            frame = _grab_frame(cap)
            if frame is None:
                continue
            height, width = frame.shape[:2]
            if width < _MIN_CAMERA_WIDTH:
                last_error = f"{width}x{height}"
                continue
            return width, height
        except Exception as exc:
            last_error = str(exc)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    raise CameraUnavailable(
        f"相机序号 {index} 不是可用的 1920 光谱仪"
        + (f"（{last_error}）" if last_error else "")
    )


def open_camera(
    config: dict, camera_id: int | None = None
) -> tuple[object, int, int, int]:
    """打开第一个分辨率 >=1600 的相机；返回 (cap, width, height, index)。"""
    if cv2 is None:
        raise CameraUnavailable(f"OpenCV 不可用：{_CV2_ERROR}")

    names = list_camera_names()
    virtual_indices = {
        index for index, name in enumerate(names) if is_virtual_camera(name)
    }
    non_virtual_indices = [
        index
        for index, name in enumerate(names)
        if name and index not in virtual_indices
    ]

    explicit = camera_id is not None
    if explicit:
        preferred_indices = [int(camera_id)]
    else:
        preferred_indices = []
        saved = _load_saved_camera_id()
        if saved is not None:
            preferred_indices.append(saved)
        configured = int(config.get("camera_id", _DEFAULT_CAMERA_ID))
        if configured not in preferred_indices:
            preferred_indices.append(configured)

    if names:
        # 默认绝不回退到 vivo 办公套件/手机投屏等虚拟摄像头；
        # 只有用户显式 --camera N 时才允许打开虚拟摄像头。
        if explicit and preferred_indices and preferred_indices[0] in virtual_indices:
            indices = list(preferred_indices)
            indices += [i for i in non_virtual_indices if i not in indices]
        else:
            indices = [i for i in preferred_indices if i not in virtual_indices]
            indices += [i for i in non_virtual_indices if i not in indices]
        if not indices:
            devices = ", ".join(
                f"{i}={name}" for i, name in enumerate(names) if name
            )
            raise CameraUnavailable(
                "只检测到虚拟摄像头/手机投屏，没有可用的光谱仪相机："
                + devices
                + "。请关闭 vivo 办公套件后重试，或检查光谱仪 USB。"
            )
    else:
        # 设备名枚举失败时的旧回退逻辑
        indices = preferred_indices + [
            i for i in range(6) if i not in preferred_indices
        ]

    backends = []
    for name in ("CAP_DSHOW", "CAP_MSMF", "CAP_ANY"):
        backend = getattr(cv2, name, None)
        if backend is not None and backend not in backends:
            backends.append(backend)

    found_but_small = []
    for index in indices:
        label = (
            names[index]
            if 0 <= index < len(names) and names[index]
            else f"index {index}"
        )
        for backend in backends:
            cap = None
            selected = False
            try:
                cap = cv2.VideoCapture(index, backend)
                if not cap.isOpened():
                    continue
                _apply_camera_settings(cap, config)
                frame = _grab_frame(cap)
                if frame is None:
                    continue
                height, width = frame.shape[:2]
                if width < _MIN_CAMERA_WIDTH:
                    found_but_small.append(f"{label} {width}x{height}")
                    continue
                selected = True
                if index not in virtual_indices:
                    _save_camera_id(index)
                return cap, width, height, index
            except Exception:
                pass
            finally:
                if cap is not None and not selected:
                    try:
                        cap.release()
                    except Exception:
                        pass

    devices = ", ".join(
        f"{i}={name}" for i, name in enumerate(names) if name
    )
    raise CameraUnavailable(
        "未找到可用的光谱仪相机"
        + (f"（设备：{devices}）" if devices else "")
        + (f"（分辨率不足：{', '.join(found_but_small)}）" if found_but_small else "")
        + "。如果 USB-ZH 被 vivo 办公套件占用，请先退出 vivo 办公套件；"
        + "也可用 --camera 0 显式指定。"
    )


@dataclass
class _Processed:
    wavelength: np.ndarray
    intensity: np.ndarray
    raw_max: float


class CameraSpectrumSource(threading.Thread):
    """后台线程：OpenCV 相机 -> 光谱 -> Measurement。"""

    def __init__(
        self,
        folder: str | Path,
        *,
        camera_id: int | None = None,
        save_csv: bool = True,
        save_interval: float = _SAVE_INTERVAL,
        measure_interval: float = _MEASURE_INTERVAL,
    ) -> None:
        super().__init__(name="camera-spectrum", daemon=True)
        self.folder = Path(folder)
        self.config = load_camera_config(self.folder)
        self.camera_id = camera_id
        self.save_interval = float(save_interval)
        self.measure_interval = float(measure_interval)
        self.save_dir = self.folder if save_csv else None
        if self.save_dir is not None:
            self.save_dir = Path(self.save_dir)

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._cap = None
        self._width = 0
        self._height = 0
        self._camera_index = 0
        self._camera_name = ""
        self._payload = None
        self._version = 0
        self._status = "正在打开相机…"
        self._seq = 0
        self._spec_array: np.ndarray | None = None  # 旧版 SpecArray（帧间平滑）
        self._irradiance_wl, self._irradiance_coef = _irradiance_coefficients(
            self.config
        )
        self._last_emit = 0.0
        self._last_save = 0.0
        self._camera_started = False

    # -- 生命周期 ---------------------------------------------------------
    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    @property
    def camera_index(self) -> int:
        return self._camera_index

    @property
    def camera_name(self) -> str:
        return self._camera_name

    def start(self) -> None:  # type: ignore[override]
        if self._camera_started:
            return
        self._cap, self._width, self._height, self._camera_index = open_camera(
            self.config, self.camera_id
        )
        try:
            names = list_camera_names()
            if 0 <= self._camera_index < len(names):
                self._camera_name = names[self._camera_index]
        except Exception:
            self._camera_name = ""
        if self.save_dir is not None:
            try:
                self.save_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                self._set_status(f"无法创建保存目录：{exc}")
                self.save_dir = None
        self._set_status("")
        self._camera_started = True
        super().start()

    def stop(self) -> None:
        self._stop_event.set()

    # -- 线程主体 ---------------------------------------------------------
    def run(self) -> None:
        cap = self._cap
        if cap is None:
            return
        try:
            while not self._stop_event.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    self._set_status("相机读取失败（检查 USB/是否被其他软件占用）")
                    time.sleep(0.15)
                    continue

                started = time.perf_counter()
                try:
                    processed = self._process(frame)
                except Exception as exc:
                    self._set_status(f"光谱处理失败：{exc}")
                    time.sleep(0.05)
                    continue

                now = time.monotonic()
                has_signal = processed.raw_max > 0.05
                emit_interval = (
                    self.measure_interval
                    if has_signal
                    else max(0.5, self.measure_interval)
                )
                if now - self._last_emit >= emit_interval:
                    saved_path = None
                    if (
                        self.save_dir is not None
                        and has_signal
                        and now - self._last_save >= self.save_interval
                    ):
                        saved_path = self._save_csv(
                            processed.wavelength, processed.intensity
                        )
                        self._last_save = now
                    measurement = self._make_measurement(
                        processed, started, saved_path
                    )
                    with self._lock:
                        self._payload = measurement
                        self._version += 1
                        if self._status.startswith("相机"):
                            self._status = ""
                    self._last_emit = now

                time.sleep(0.004)
        finally:
            try:
                cap.release()
            except Exception:
                pass

    # -- 光谱处理（旧版 V0.3 Module_Spectrometer.vb 的 Python 移植） ----
    def _process(self, frame: np.ndarray) -> _Processed:
        height, width = frame.shape[:2]
        y0 = int(self.config.get("roi_start_row", 390))
        y1 = int(self.config.get("roi_end_row", 690))
        y0 = max(0, min(y0, height - 2))
        y1 = max(y0 + 2, min(y1, height))
        roi = frame[y0:y1, :, :].astype(np.float64)
        if roi.ndim == 2:
            roi = roi[:, :, None]

        # BitmapToSpectrum：每个像素列先把 B/G/R 三通道在 ROI 内求和，
        # 再除以 SrcDY；Kred=Kgreen=Kblue=1/SrcDY。
        # OpenCV 的帧是 BGR，但三通道等权相加，顺序不影响结果。
        v = roi.sum(axis=2).mean(axis=0)

        # 每一列的原始对比度；整幅均匀（镜头盖/无光/纯背景）时不当作信号，
        # 否则旧算法的常数背景会被误认为一条“平光谱”，算出虚假的白点。
        contrast = float(v.max() - v.min()) if v.size else 0.0

        # SpecArray：旧版帧间上升/下降速度（KSpeedUP=KSpeedDW=0.3）
        if self._spec_array is None or self._spec_array.shape != v.shape:
            self._spec_array = np.zeros_like(v, dtype=np.float64)
        rising = v > self._spec_array
        self._spec_array[rising] += (
            v[rising] - self._spec_array[rising]
        ) * _LEGACY_K_SPEED_UP
        self._spec_array[~rising] += (
            v[~rising] - self._spec_array[~rising]
        ) * _LEGACY_K_SPEED_DW

        # AddFilter：旧版先正向、再反向各做一次 IIR，
        # KFilter=(100-30)/100+0.1=0.8。
        filtered = np.empty_like(self._spec_array)
        value = 0.0
        for index in range(filtered.size):
            value += (
                self._spec_array[index] - value
            ) * _LEGACY_K_FILTER
            filtered[index] = value
        value = 0.0
        for index in range(filtered.size - 1, -1, -1):
            value += (
                self._spec_array[index] - value
            ) * _LEGACY_K_FILTER
            filtered[index] = value

        wavelength_all = _wavelength_array(width, self.config)
        mask = (wavelength_all >= 380.0) & (wavelength_all <= 780.0)
        wavelength = wavelength_all[mask]
        if wavelength.size < 10:
            raise ValueError("380~780 nm 内有效像素不足，检查波长标定")

        if contrast < 1.0:
            return _Processed(
                wavelength=wavelength.astype(np.float64),
                intensity=np.zeros_like(wavelength, dtype=np.float64),
                raw_max=0.0,
            )

        # ShowSpectrumGraph 的修正：
        # (SpecArrayFiltered - AverageBGNoise) * 辐照系数，再限制到 MaxV=800。
        values = np.clip(filtered[mask] - _LEGACY_BG_NOISE, 0.0, None)
        coefficients = np.interp(
            wavelength,
            self._irradiance_wl,
            self._irradiance_coef,
            left=self._irradiance_coef[0],
            right=self._irradiance_coef[-1],
        )
        values = np.clip(values * coefficients, 0.0, _LEGACY_MAX_V)

        return _Processed(
            wavelength=wavelength.astype(np.float64),
            intensity=values.astype(np.float64),
            raw_max=float(values.max()) if values.size else 0.0,
        )

    # -- 生成 Measurement / 保存 ------------------------------------------
    def _make_measurement(
        self,
        processed: _Processed,
        started: float,
        saved_path: Path | None,
    ) -> Measurement:
        color_intensity = laser_peak_spectrum(
            processed.wavelength,
            processed.intensity,
            [center for _name, center, _color in LASERS],
        )
        X, Y, Z = spectrum_to_XYZ(processed.wavelength, color_intensity)
        x, y = XYZ_to_xy(X, Y, Z)
        peaks = {
            name: get_laser_peak(
                processed.wavelength,
                processed.intensity,
                center,
                LASER_HALF_WIDTH,
            )
            for name, center, _color in LASERS
        }
        signal = bool(
            np.isfinite(x) and np.isfinite(y) and (X + Y + Z) > 0.0
        )
        self._seq += 1
        now = datetime.now()
        if saved_path is not None:
            name = saved_path.name
            path = saved_path
        else:
            name = f"live_{self._width}x{self._height}"
            path = Path(f"<camera {self.camera_id}>")
        return Measurement(
            name=name,
            path=path,
            seq=self._seq,
            read_ms=(time.perf_counter() - started) * 1000.0,
            age_s=0.0,
            wavelength=processed.wavelength,
            intensity=processed.intensity,
            X=float(X),
            Y=float(Y),
            Z=float(Z),
            x=float(x) if signal else float("nan"),
            y=float(y) if signal else float("nan"),
            peaks=peaks,
            signal=signal,
        )

    def _save_csv(self, wavelength: np.ndarray, intensity: np.ndarray) -> Path | None:
        if self.save_dir is None:
            return None
        now = datetime.now()
        name = (
            f"auto_{now:%Y%m%d_%H%M%S}{now.microsecond // 1000:03d}"
            "_(380.0-780.0nm).csv"
        )
        path = self.save_dir / name
        try:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write("Wavelength,Intensity\n")
                for wl, value in zip(wavelength, intensity):
                    handle.write(f"{wl:.2f},{value:.2f}\n")
            return path
        except Exception as exc:
            self._set_status(f"CSV 保存失败：{exc}")
            return None

    # -- GUI 侧接口 -------------------------------------------------------
    def _set_status(self, text: str) -> None:
        with self._lock:
            self._status = text

    def snapshot(self) -> tuple[int, Measurement | None, str]:
        with self._lock:
            return self._version, self._payload, self._status


__all__ = (
    "CameraSpectrumSource",
    "CameraUnavailable",
    "load_camera_config",
    "open_camera",
)
