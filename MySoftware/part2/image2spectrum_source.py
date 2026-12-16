# -*- coding: utf-8 -*-
"""把无界面 Image2Spectrum worker 包装成主程序可用的光谱源。

worker 负责相机/Flet/Image2Spectrum 的生命周期，只把结果写成 CSV；
本模块只监听该 CSV 目录，因此不依赖 Flet/asyncio，也不会抢主界面
matplotlib 的事件循环。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from monitor import SpectrumReader
from camera_names import list_camera_names, is_virtual_camera
from camera_source import open_camera, load_camera_config, probe_camera_index


_CREATE_NO_WINDOW = 0x08000000  # subprocess.CREATE_NO_WINDOW (Windows)


class Image2SpectrumSource:
    """后台 worker + CSV 监听，接口与 CameraSpectrumSource 对齐。"""

    def __init__(
        self,
        folder: str | Path,
        *,
        camera_id: int | None = None,
        save_csv: bool = True,
        interval: float = 0.5,
        app_root: str | Path | None = None,
        mock: bool = False,
    ) -> None:
        self.folder = Path(folder)
        self.save_csv = bool(save_csv)
        self.interval = float(interval)
        self.app_root = str(app_root) if app_root else None
        self.mock = bool(mock)
        self.camera_id = camera_id
        self.camera_index = (
            1 if camera_id is None else int(camera_id)
        )
        self.camera_name = "Image2Spectrum" + ("（mock）" if mock else "")
        self.width = 1920
        self.height = 1080
        try:
            cfg = load_camera_config(self.folder)
            self.exposure = int(cfg.get("exposure_value", -7))
        except Exception:
            self.exposure = -7
        # 记住上次滑块位置，避免每次启动又回到 -7。
        self._settings_path = self.folder / "ui_settings.json"
        self._saved_camera_index: int | None = None
        self._saved_camera_name = ""
        try:
            saved = json.loads(self._settings_path.read_text(encoding="utf-8"))
            self.exposure = int(saved.get("exposure", self.exposure))
            if saved.get("camera_index") is not None:
                self._saved_camera_index = int(saved["camera_index"])
            self._saved_camera_name = str(saved.get("camera_name") or "")
        except Exception:
            pass
        self._max_counts: float | None = None

        if self.save_csv:
            # 必须用独立子目录：如果直接监听标准 FOLDER，SpectrumReader 会在
            # worker 还没写出第一帧时先读到旧的 auto_*.csv，界面就会一直显示
            # 一张不会变化的历史光谱。
            self.save_dir: Path | None = self.folder / "image2spectrum"
            self.save_dir.mkdir(parents=True, exist_ok=True)
            for old in self.save_dir.glob("i2s_*.csv"):
                try:
                    old.unlink()
                except OSError:
                    pass
        else:
            # 不用 tempfile.mkdtemp：其目录在 DSH/杀毒环境下可能带拒绝写 ACL；
            # 用项目 part2 下的固定短路径，退出时删除。
            self.save_dir = Path(__file__).resolve().parent / f"i2s_live_{os.getpid()}"
            self.save_dir.mkdir(parents=True, exist_ok=True)
        self._temp_dir = None if self.save_csv else self.save_dir

        self._reader = SpectrumReader(self.save_dir)
        self._proc: subprocess.Popen | None = None
        self._stdout_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._status = ""
        self._worker_error = ""
        self._log_path = self.save_dir / "worker.log"
        self._started = False

    # ------------------------------------------------------------------
    def set_exposure(self, value: int) -> None:
        """把新曝光值交给后台 worker；worker 会在下一帧应用。"""
        try:
            value = int(round(float(value)))
        except Exception:
            return
        self.exposure = value
        if self.save_dir is None:
            return
        try:
            self.save_dir.mkdir(parents=True, exist_ok=True)
            (self.save_dir / "exposure.cmd").write_text(str(value), encoding="ascii")
            try:
                settings = {}
                if self._settings_path.exists():
                    settings = json.loads(self._settings_path.read_text(encoding="utf-8"))
                settings["exposure"] = value
                self.folder.mkdir(parents=True, exist_ok=True)
                self._settings_path.write_text(
                    json.dumps(settings, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass
        except OSError:
            pass

    # ------------------------------------------------------------------
    def _save_camera_choice(self, index: int, name: str) -> None:
        self._saved_camera_index = int(index)
        self._saved_camera_name = name
        try:
            settings = {}
            if self._settings_path.exists():
                settings = json.loads(self._settings_path.read_text(encoding="utf-8"))
            settings["camera_index"] = int(index)
            settings["camera_name"] = name
            self.folder.mkdir(parents=True, exist_ok=True)
            self._settings_path.write_text(
                json.dumps(settings, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _select_camera(self, cfg: dict, names: list[str]) -> tuple[int, str]:
        """按设备名找 USB-ZH；只验证候选，不扫描 vivo 等虚拟相机。"""
        if not names:
            raise RuntimeError(
                "无法枚举相机名称；请检查 USB-ZH 相机是否插好"
            )

        virtual = {
            i for i, name in enumerate(names)
            if name and is_virtual_camera(name)
        }
        non_virtual = [i for i, name in enumerate(names) if name and i not in virtual]

        def score(i: int) -> int:
            text = (names[i] or "").lower()
            if "usb-zh" in text:
                return 0
            if "usb" in text:
                return 1
            if "integrated" in text or "内置" in text:
                return 3
            return 2

        ordered = sorted(non_virtual, key=lambda i: (score(i), i))
        # 上次成功的序号优先；但仍要求它不是虚拟设备。
        if self._saved_camera_index is not None:
            saved_index = int(self._saved_camera_index)
            if saved_index in non_virtual:
                ordered = [saved_index] + [i for i in ordered if i != saved_index]

        last_error = None
        if self._saved_camera_index is not None:
            saved_index = int(self._saved_camera_index)
            if saved_index in non_virtual:
                # 不再预打开验证：这个 USB 相机连续开关会失败。
                # 直接交给 worker 打开一次，宽度由 worker 校验。
                name = names[saved_index]
                self._save_camera_choice(saved_index, name)
                return saved_index, name
        if ordered:
            index = ordered[0]
            name = names[index]
            self._save_camera_choice(index, name)
            return index, name
        raise RuntimeError(
            "没有找到可用的 USB-ZH 1920 光谱仪相机"
            + (f"（{last_error}）" if last_error else "")
            + "；请检查 USB-ZH 是否插好/被 vivo 占用"
        )

    def apply_calibration(self, calibration_pixels: dict) -> None:
        """把新的像素→波长标定点交给后台 worker，立即重算波长轴。"""
        if self.save_dir is None:
            return
        try:
            self.save_dir.mkdir(parents=True, exist_ok=True)
            (self.save_dir / "calibration.json").write_text(
                json.dumps(
                    {"calibration_pixels": calibration_pixels},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    def start(self) -> None:
        if self._started:
            return
        assert self.save_dir is not None
        self.save_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._log_path.unlink()
        except OSError:
            pass

        if not self.mock:
            cfg = load_camera_config(self.folder)
            try:
                names = list_camera_names()
            except Exception:
                names = []
            if self.camera_id is not None and int(self.camera_id) >= 0:
                # 用户显式指定序号时只验证这个序号，不再扫描其他相机。
                self.camera_index = int(self.camera_id)
                self.camera_name = (
                    names[self.camera_index]
                    if 0 <= self.camera_index < len(names)
                    else f"camera {self.camera_index}"
                )
                if names and is_virtual_camera(self.camera_name):
                    raise RuntimeError(
                        f"选到了虚拟摄像头 {self.camera_name}，请改用 USB-ZH"
                    )
                # 不在这里预打开；worker 只打开一次，避免连续开关导致失败。
            else:
                # 默认自动按名称选 USB-ZH；只验证候选，不打开 vivo。
                self.camera_index, self.camera_name = self._select_camera(
                    cfg, names
                )

        worker = Path(__file__).resolve().with_name("image2spectrum_worker.py")
        cmd = [
            sys.executable,
            str(worker),
            "--out-dir",
            str(self.save_dir),
            "--data-dir",
            str(self.folder),
            "--camera",
            str(self.camera_index),
            "--exposure",
            str(self.exposure),
            "--interval",
            str(self.interval),
        ]
        if self.mock:
            cmd.append("--mock")
        if self.app_root:
            cmd.extend(["--app-root", self.app_root])

        kwargs = {"env": dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")}
        if sys.platform == "win32":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **kwargs,
        )
        self._stdout_thread = threading.Thread(
            target=self._read_worker_stdout, name="i2s-worker-log", daemon=True
        )
        self._stdout_thread.start()
        self._reader.start()
        self._started = True

    def _read_worker_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            text = line.strip()
            if not text:
                continue
            try:
                with open(self._log_path, "a", encoding="utf-8") as handle:
                    handle.write(text + "\n")
            except OSError:
                pass
            try:
                data = json.loads(text)
            except Exception:
                self._status = text[-300:]
                continue
            event = data.get("event")
            if event == "error":
                self._worker_error = str(data.get("message", "worker error"))
                self._status = f"Image2Spectrum worker 失败：{self._worker_error}"
            elif event == "ready":
                self._status = "Image2Spectrum 已就绪，等待第一帧…"
            elif event == "no_signal":
                self._status = (
                    "Image2Spectrum 已取到帧，但光谱无信号"
                    f"（max={data.get('max', 0):.3f}）"
                )
            elif event == "saturated":
                self._max_counts = float(data.get("max", 0) or 0)
                self._status = (
                    "可能过曝：最高 counts="
                    f"{data.get('max', 0):.0f}，请降低曝光或光强"
                )
            elif event == "tick":
                try:
                    self._max_counts = float(data.get("max", 0) or 0)
                except Exception:
                    pass
                if (
                    self._max_counts is not None
                    and self._max_counts <= 700.0
                    and self._status.startswith("可能过曝")
                ):
                    self._status = ""
            elif event == "exposure":
                self._status = f"曝光值已设为 {data.get('value', '')}"
            elif event == "warning":
                self._status = f"Image2Spectrum 警告：{data.get('message', '')}"
        if not self._stop.is_set():
            code = proc.poll()
            if code not in (None, 0):
                self._status = f"Image2Spectrum worker 退出，代码 {code}"

    # ------------------------------------------------------------------
    def snapshot(self):
        version, payload, status = self._reader.snapshot()
        if payload is None:
            extra = self._worker_error or self._status
            if extra:
                status = extra
        elif self._status.startswith("可能过曝"):
            status = self._status
        elif self._max_counts is not None:
            status = f"最高 counts={self._max_counts:.0f} · 曝光 {self.exposure}"
        return version, payload, status

    def stop(self) -> None:
        self._stop.set()
        try:
            self._reader.stop()
            self._reader.join(timeout=1.0)
        except Exception:
            pass
        proc = self._proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
            except Exception:
                pass
        if self._temp_dir is not None:
            try:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
            except Exception:
                pass
        self._started = False

    def join(self, timeout: float | None = None) -> None:
        proc = self._proc
        if proc is not None:
            try:
                proc.wait(timeout=timeout)
            except Exception:
                pass
