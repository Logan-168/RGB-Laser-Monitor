# -*- coding: utf-8 -*-
"""无界面 Image2Spectrum worker。

由 combined_monitor 启动，本身不打开窗台小圃的 Flet/EXE 界面：

* real 模式：import 新版窗台的 image2spectrum.pyd，启动相机、循环取帧，
  把 380~780 nm 的光谱写成 CSV，供主程序监听；
* mock 模式：不碰相机，循环写一条已知峰位的合成光谱，用于无仪器时
  验证一键启动/监听/界面链路。

worker 与主程序只通过 CSV 目录和 stdout 状态行通信，避免 Flet 的
asyncio/UI 生命周期影响 matplotlib 主界面。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np


def _emit(event: str, **payload) -> None:
    print(json.dumps({"event": event, **payload}, ensure_ascii=False), flush=True)


class FakePage:
    """Image2Spectrum 只需要 page 的几个 UI 方法；这里全部做成无界面。"""

    def __init__(self) -> None:
        self.dialogs: list[str] = []

    def update(self, *_args, **_kwargs) -> None:
        return None

    def show_dialog(self, message=None, *_args, **_kwargs) -> None:
        text = str(message) if message is not None else ""
        self.dialogs.append(text)
        print(f"[page.dialog] {text}", file=sys.stderr, flush=True)

    def run_task(self, handler, *args, **kwargs):
        if asyncio.iscoroutine(handler):
            return asyncio.ensure_future(handler)
        return asyncio.ensure_future(handler(*args, **kwargs))

    def run_thread(self, handler, *args, **kwargs):
        if asyncio.iscoroutine(handler):
            return asyncio.ensure_future(handler)
        result = handler(*args, **kwargs)
        if asyncio.iscoroutine(result):
            return asyncio.ensure_future(result)
        return result


def find_app_root(explicit: str | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.extend(
        [
            Path.cwd()
            / "窗台小圃光谱仪新软件"
            / "LittleGardenSpectrometer_win_v0.2.3"
            / "LittleGardenSpectrometer_win_v0.2.3",
            Path(__file__).resolve().parents[2]
            / "窗台小圃光谱仪新软件"
            / "LittleGardenSpectrometer_win_v0.2.3"
            / "LittleGardenSpectrometer_win_v0.2.3",
            Path.home()
            / "Desktop"
            / "窗台小圃光谱仪新软件"
            / "LittleGardenSpectrometer_win_v0.2.3"
            / "LittleGardenSpectrometer_win_v0.2.3",
            Path(__file__).resolve().parent / "image2spectrum_app",
        ]
    )
    for root in candidates:
        if (root / "app").is_dir() and (root / "site-packages").is_dir():
            return root
    raise FileNotFoundError(
        "找不到新版窗台目录（需要 app/ 和 site-packages/）："
        + ", ".join(str(p) for p in candidates)
    )


def _wavelength_map_from_config(config: dict, width: int) -> np.ndarray | None:
    """用标定点自行拟合，避免 Image2Spectrum 在 3 点时把波长轴压坏。"""
    raw = config.get("calibration_pixels") or {}
    items: list[tuple[float, float]] = []
    if isinstance(raw, dict):
        for wavelength, pixel in raw.items():
            try:
                items.append((float(pixel), float(wavelength)))
            except (TypeError, ValueError):
                continue
    if len(items) < 2:
        return None
    items.sort(key=lambda item: item[0])
    px = np.asarray([item[0] for item in items], dtype=float)
    wl = np.asarray([item[1] for item in items], dtype=float)
    if px.size < 2 or np.any(np.diff(px) <= 0):
        return None
    degree = 1 if px.size == 2 else (2 if px.size == 3 else 3)
    try:
        coeff = np.polyfit(px, wl, degree)
        values = np.polyval(coeff, np.arange(width, dtype=float))
    except Exception:
        return None
    if not np.all(np.isfinite(values)) or np.any(np.diff(values) <= 0):
        # 标定外推异常时退回分段线性；两端按最外侧线段斜率延伸，
        # 而不是 clamp 在首尾波长，否则 380~780 会被压缩。
        x = np.arange(width, dtype=float)
        values = np.interp(x, px, wl)
        if len(px) >= 2:
            left_slope = (wl[1] - wl[0]) / (px[1] - px[0])
            right_slope = (wl[-1] - wl[-2]) / (px[-1] - px[-2])
            values = np.where(
                x < px[0],
                wl[0] + (x - px[0]) * left_slope,
                values,
            )
            values = np.where(
                x > px[-1],
                wl[-1] + (x - px[-1]) * right_slope,
                values,
            )
    return values


def _csv_path(out_dir: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S%f")[:-3]
    return out_dir / f"i2s_{stamp}_(380.0-780.0nm).csv"


def write_spectrum(
    out_dir: Path,
    wavelength: np.ndarray,
    intensity: np.ndarray,
    pixels: np.ndarray | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = _csv_path(out_dir)
    tmp = path.with_suffix(".csv.tmp")
    columns = [
        np.asarray(wavelength, dtype=float),
        np.asarray(intensity, dtype=float),
    ]
    header = "Wavelength,Intensity"
    if pixels is not None and np.asarray(pixels).size == columns[0].size:
        columns.append(np.asarray(pixels, dtype=float))
        header += ",Pixel"
    data = np.column_stack(columns)
    np.savetxt(
        tmp,
        data,
        delimiter=",",
        header=header,
        comments="",
        fmt="%.6f,%.6f,%.6f" if len(columns) == 3 else "%.6f,%.6f",
    )
    os.replace(tmp, path)
    return path


def mock_spectrum(tick: int) -> tuple[np.ndarray, np.ndarray]:
    """合成一条完整的 380~780 nm 光谱，三个峰位固定，便于回归。"""
    wavelength = np.linspace(380.0, 780.0, 738)
    intensity = np.full_like(wavelength, 1.5)
    for center, height, width in (
        (450.0, 180.0, 1.1),
        (520.0, 420.0, 1.0),
        (650.0, 260.0, 1.2),
    ):
        intensity += height * np.exp(-0.5 * ((wavelength - center) / width) ** 2)
    # 轻微起伏，避免曲线像一条完全水平的假线
    intensity += 2.0 * np.sin(wavelength / 9.0 + tick * 0.2)
    return wavelength, np.clip(intensity, 0.0, None)


def find_user_config() -> tuple[Path, dict] | None:
    candidates = [
        Path(__file__).resolve().parent.parent / "user_config.json",
        Path.cwd() / "user_config.json",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            return path, json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
    return None


async def run_real(args, out_dir: Path) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else out_dir
    profile_dir = data_dir / ".profile"
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
        # 必须放在 import image2spectrum/config_manager 之前：
        # 窗台模块在 import/构造时就会用 Path.home()/Desktop 建日志和配置。
        # 把 worker 的 HOME 指到数据目录下的隐藏 profile，避免写用户桌面。
        os.environ["USERPROFILE"] = str(profile_dir)
        os.environ["HOME"] = str(profile_dir)
        drive, tail = os.path.splitdrive(str(profile_dir))
        os.environ["HOMEDRIVE"] = drive
        os.environ["HOMEPATH"] = tail
    except Exception:
        pass

    root = find_app_root(args.app_root)
    sys.path.insert(0, str(root / "app"))
    sys.path.insert(0, str(root / "site-packages"))
    import image2spectrum  # noqa: WPS433
    import config_manager  # noqa: WPS433

    cm = config_manager.ConfigManager()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        cm.desktop_path = str(profile_dir)
        cm.config_file_path = str(profile_dir / "user_config.json")
        cm.default_config_file_path = str(profile_dir / "user_config.json")
    except Exception:
        pass
    user_cfg = find_user_config()
    irradiance_index = 1
    if user_cfg is not None:
        user_path, user_values = user_cfg
        cm.config.update(user_values)
        try:
            cm.original_config.update(user_values)
        except Exception:
            pass
        cm.config_file_path = str(user_path)
        try:
            irradiance_index = int(user_values.get("index_irradiance_coef", 1))
        except Exception:
            irradiance_index = 1
        _emit("config", path=str(user_path))
    try:
        exposure = int(args.exposure)
    except Exception:
        exposure = -7
    cm.config["exposure_value"] = exposure
    try:
        cm.original_config["exposure_value"] = exposure
    except Exception:
        pass
    cm.config_file = cm.config_file_path
    obj = image2spectrum.Image2Spectrum(cm)
    obj.page = FakePage()
    if args.camera is not None:
        obj.set_camera_id(int(args.camera))

    # 新版 Image2Spectrum 的 wavelength_1920_array 初始为全 0；
    # 必须显式生成并保存，否则所有峰都会被当成 0 nm / 被 380~780 过滤掉。
    width = int(getattr(obj, "frame_width", 1920) or 1920)
    try:
        result = await obj.generate_wavelength_array(width)
        wavelength_map = (
            result[0] if isinstance(result, (list, tuple)) else result
        )
        wavelength_map = np.asarray(wavelength_map, dtype=float)
        manual_map = _wavelength_map_from_config(cm.config, width)
        if manual_map is not None and manual_map.size == width:
            wavelength_map = manual_map
        if wavelength_map.size != width:
            raise ValueError(
                f"波长数组长度 {wavelength_map.size} != 图像宽度 {width}"
            )
        try:
            obj.wavelength_1920_array = wavelength_map
        except Exception:
            pass
        mapping = {
            nm: int(np.argmin(np.abs(wavelength_map - nm)))
            for nm in (450.0, 520.0, 650.0)
        }
        _emit("calibration", width=width, mapping=mapping)
    except Exception as exc:
        _emit("error", stage="calibration", message=f"{type(exc).__name__}: {exc}")
        return 2

    _emit("starting", app_root=str(root), camera=args.camera)
    try:
        await asyncio.wait_for(obj.start_camera(), timeout=args.start_timeout)
    except Exception as exc:
        _emit("error", stage="start_camera", message=f"{type(exc).__name__}: {exc}")
        return 2

    cap = getattr(obj, "cap", None)
    for _ in range(30):
        if cap is not None and bool(cap.isOpened()):
            break
        await asyncio.sleep(0.1)
    if cap is None or not bool(cap.isOpened()):
        _emit(
            "error",
            stage="start_camera",
            message=f"相机 {args.camera} 打不开（cap.isOpened()=False）",
        )
        return 2
    if getattr(obj.page, "dialogs", None):
        _emit(
            "error",
            stage="start_camera",
            message="start_camera 弹出了错误对话框：" + " | ".join(obj.page.dialogs),
        )
        return 2

    try:
        actual_width = int(cap.get(3))  # cv2.CAP_PROP_FRAME_WIDTH
    except Exception:
        actual_width = 0
    if 0 < actual_width < 1600:
        _emit(
            "error",
            stage="start_camera",
            message=(
                f"打开的是 {actual_width} 宽相机，不是 1920 光谱仪；"
                "请检查 USB-ZH 是否插好/被占用"
            ),
        )
        return 2

    try:
        obj.set_exposure(exposure)
        _emit("exposure", value=exposure)
    except Exception as exc:
        _emit("warning", stage="set_exposure", message=str(exc))

    _emit("ready", camera=args.camera)
    tick = 0
    frame_no = 0
    started = time.monotonic()
    try:
        while args.duration <= 0 or time.monotonic() - started < args.duration:
            # 注意：start_camera() 内部已经通过 page.run_task 启动了一个
            # 持续调用 get_cropped_image() 的后台任务；这里不能再并发调用，
            # 否则两边抢同一个帧队列，worker 会一直 TimeoutError。
            # 我们只需要等待后台任务更新 intensity_1920_array_IIR，然后读取。
            await asyncio.sleep(args.interval)

            exposure_cmd = out_dir / "exposure.cmd"
            if exposure_cmd.exists():
                try:
                    new_exposure = int(float(exposure_cmd.read_text(encoding="ascii").strip()))
                    obj.set_exposure(new_exposure)
                    exposure = new_exposure
                    _emit("exposure", value=exposure)
                except Exception as exc:
                    _emit("warning", stage="set_exposure", message=str(exc))
                finally:
                    try:
                        exposure_cmd.unlink()
                    except OSError:
                        pass

            calibration_cmd = out_dir / "calibration.json"
            if calibration_cmd.exists():
                try:
                    payload = json.loads(
                        calibration_cmd.read_text(encoding="utf-8")
                    )
                    points = payload.get("calibration_pixels") or {}
                    if points:
                        cm.config["calibration_pixels"] = points
                        result = await obj.generate_wavelength_array(width)
                        new_map = (
                            result[0]
                            if isinstance(result, (list, tuple))
                            else result
                        )
                        new_map = np.asarray(new_map, dtype=float)
                        manual_map = _wavelength_map_from_config(cm.config, width)
                        if manual_map is not None and manual_map.size == width:
                            new_map = manual_map
                        if new_map.size == width:
                            wavelength_map = new_map
                            obj.wavelength_1920_array = new_map
                            _emit("calibration_reloaded", points=len(points))
                except Exception as exc:
                    _emit("warning", stage="calibration", message=str(exc))
                finally:
                    try:
                        calibration_cmd.unlink()
                    except OSError:
                        pass

            try:
                intensity = np.asarray(
                    obj.intensity_1920_array_IIR, dtype=float
                )
                # 显示固定使用 Image2Spectrum 的 1920 点原始 IIR 光谱。
                # 不再调用 averageif_380_780_1nm()，避免 1 nm 平均和辐照
                # 修正改变谱形，也避免 401/737 点之间来回切换。
                wavelength = wavelength_map
            except Exception as exc:
                _emit("warning", stage="read_arrays", message=str(exc))

            if intensity.size < 10 or wavelength.size != intensity.size:
                await asyncio.sleep(0.2)
                continue
            frame_no += 1
            pixel_indices = np.arange(intensity.size, dtype=float)
            mask = (wavelength >= 380.0) & (wavelength <= 780.0)
            wavelength = wavelength[mask]
            intensity = intensity[mask]
            pixel_indices = pixel_indices[mask]
            if frame_no % 5 == 0 and float(intensity.max(initial=0.0)) > 700.0:
                _emit("saturated", max=float(intensity.max(initial=0.0)))
            if wavelength.size >= 10 and float(intensity.max()) > 0.02:
                try:
                    write_spectrum(out_dir, wavelength, intensity, pixel_indices)
                except Exception as exc:
                    _emit("error", stage="write_csv", message=f"{type(exc).__name__}: {exc}")
                    return 3
                tick += 1
                if tick % 5 == 0:
                    _emit("tick", count=tick, max=float(intensity.max()))
            elif frame_no % 10 == 0:
                _emit("no_signal", frame=frame_no, max=float(intensity.max()) if intensity.size else 0.0)
            await asyncio.sleep(args.interval)
    finally:
        try:
            await asyncio.wait_for(obj.stop_camera(), timeout=args.stop_timeout)
        except Exception:
            pass
    _emit("stopped", count=tick)
    return 0


def run_mock(args, out_dir: Path) -> int:
    _emit("ready", camera=None, mock=True)
    tick = 0
    started = time.monotonic()
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        while args.duration <= 0 or time.monotonic() - started < args.duration:
            wavelength, intensity = mock_spectrum(tick)
            path = write_spectrum(out_dir, wavelength, intensity)
            tick += 1
            if tick % 5 == 0:
                _emit("tick", count=tick, max=float(intensity.max()), path=str(path))
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    _emit("stopped", count=tick)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="无界面 Image2Spectrum worker")
    parser.add_argument("--out-dir", required=True, help="CSV 输出目录")
    parser.add_argument("--camera", type=int, default=0, help="相机序号")
    parser.add_argument("--exposure", type=int, default=-7, help="相机曝光值")
    parser.add_argument("--app-root", default=None, help="新版窗台根目录")
    parser.add_argument("--data-dir", default=None, help="数据/配置目录（默认 out-dir）")
    parser.add_argument("--mock", action="store_true", help="合成光谱，不打开相机")
    parser.add_argument("--duration", type=float, default=0.0, help="运行秒数，0=不限")
    parser.add_argument("--interval", type=float, default=0.5, help="写 CSV 间隔")
    parser.add_argument("--start-timeout", type=float, default=25.0)
    parser.add_argument("--frame-timeout", type=float, default=10.0)
    parser.add_argument("--stop-timeout", type=float, default=5.0)
    args = parser.parse_args(argv)
    out_dir = Path(args.out_dir).expanduser()

    try:
        if args.mock:
            return run_mock(args, out_dir)
        return asyncio.run(run_real(args, out_dir))
    except Exception as exc:
        _emit("error", stage="main", message=f"{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
