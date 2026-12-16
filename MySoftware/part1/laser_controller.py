# -*- coding: utf-8 -*-
"""Arduino RGB 激光串口控制器（part1）。

与 ``part1/新建 文本文档.txt`` 里的 Arduino 程序完全对应：

    电脑 -> Arduino :  "R G B\\n"      （三个 0~255 的整数，空格分隔）
    Arduino -> 电脑 :  "✅ 已设置： R=... , G=... , B=..."

设计要点
--------
* 串口 I/O 在独立线程中完成，GUI 主循环不会被 write/read 阻塞；
* 滑块拖动时只保留“最新目标值”，最多约 25 次/秒发送，避免刷爆 9600 波特率；
* 打开串口后等待 Arduino 复位（默认 2 s）再发第一条命令，避免命令丢失；
* 断开/退出时先发送 ``0 0 0`` 再关闭串口（安全关灯）；
* 没有 pyserial、没有插 Arduino 时，程序仍可正常显示光谱。
"""

from __future__ import annotations

import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

# pyserial 和 colour 一起放在 part2/vendor，保证换电脑不用 pip
_VENDOR_DIR = Path(__file__).resolve().parent.parent / "part2" / "vendor"
if _VENDOR_DIR.is_dir():
    _vendor_str = str(_VENDOR_DIR)
    if _vendor_str not in sys.path:
        sys.path.insert(0, _vendor_str)

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover - 仅在 vendor 被误删时触发
    serial = None  # type: ignore[assignment]
    list_ports = None  # type: ignore[assignment]

SERIAL_AVAILABLE = serial is not None

BAUD_RATE = 9600
BOOT_DELAY = 2.0          # Arduino Uno 打开串口会复位，等它启动
COMMAND_INTERVAL = 0.06   # 约 16 次/秒；9600 波特率下给 Arduino 的回复留余量
POLL_INTERVAL = 0.02      # 串口线程轮询间隔

_USB_HINTS = (
    "arduino",
    "ch340",
    "ch341",
    "ch910",
    "cp210",
    "ft232",
    "ftdi",
    "usb serial",
    "usb-serial",
    "usb vid",
)


@dataclass(frozen=True)
class PortInfo:
    """一个可用串口。"""

    device: str
    description: str = ""
    hwid: str = ""

    @property
    def label(self) -> str:
        if self.description:
            return f"{self.device}  {self.description}"
        return self.device


@dataclass(frozen=True)
class LaserState:
    """供 GUI 读取的串口控制器状态快照。"""

    connected: bool
    port: str | None
    target: tuple[int, int, int]
    sent: tuple[int, int, int] | None
    ack: str
    error: str | None
    ready: bool
    sent_count: int


def _port_score(port: PortInfo) -> int:
    """越小越可能是我们要找的 Arduino；蓝牙虚拟串口排到最后。"""
    text = f"{port.description} {port.hwid}".lower()
    if "bthenum" in text or "bluetooth" in text:
        return 100
    if any(hint in text for hint in _USB_HINTS):
        return 0
    if "usb" in text:
        return 10
    return 50


def list_serial_ports() -> list[PortInfo]:
    """列出所有串口，USB/Arduino 排前面，蓝牙串口排后面。"""
    if list_ports is None:
        return []
    found: list[PortInfo] = []
    try:
        for port in list_ports.comports():
            found.append(
                PortInfo(
                    device=str(port.device),
                    description=str(getattr(port, "description", "") or ""),
                    hwid=str(getattr(port, "hwid", "") or ""),
                )
            )
    except Exception:
        return []
    return sorted(found, key=lambda p: (_port_score(p), p.device))


def autodetect_port() -> str | None:
    """只自动选择 USB/Arduino 一类串口，绝不自动连蓝牙串口。"""
    for port in list_serial_ports():
        if _port_score(port) < 50:
            return port.device
    return None


def ports_summary(ports: Sequence[PortInfo], limit: int = 6) -> str:
    if not ports:
        return "未检测到串口"
    names = [p.device for p in ports[:limit]]
    suffix = "…" if len(ports) > limit else ""
    return "、".join(names) + suffix


def _default_serial_factory(port: str, baud: int):
    """默认用 pyserial 打开；``loop://`` 等 URL 也支持（方便测试）。"""
    if serial is None:
        raise RuntimeError("缺少 pyserial，无法打开串口")
    if "://" in port:
        return serial.serial_for_url(
            port, baudrate=baud, timeout=0, write_timeout=0.3
        )
    return serial.Serial(
        port=port, baudrate=baud, timeout=0, write_timeout=0.3
    )


class LaserController:
    """后台线程维护串口连接、发送 RGB、读取 Arduino 回复。"""

    def __init__(
        self,
        serial_factory: Callable[[str, int], object] | None = None,
        *,
        boot_delay: float = BOOT_DELAY,
        command_interval: float = COMMAND_INTERVAL,
        poll_interval: float = POLL_INTERVAL,
    ) -> None:
        self._serial_factory = serial_factory or _default_serial_factory
        self.boot_delay = float(boot_delay)
        self.command_interval = float(command_interval)
        self.poll_interval = float(poll_interval)

        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._stop = threading.Event()

        self._serial = None
        self._connected = False
        self._port: str | None = None
        self._error: str | None = None
        self._ack = "未连接"
        self._ready_at = 0.0

        self._target: tuple[int, int, int] = (0, 0, 0)
        self._last_sent: tuple[int, int, int] | None = None
        self._last_send = 0.0
        self._sent_count = 0
        self._rx_buffer = b""

        self._thread = threading.Thread(
            target=self._worker, name="laser-serial", daemon=True
        )
        self._thread.start()

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def connect(self, port: str) -> bool:
        """打开串口并启动“等待复位”计时；返回是否成功打开。"""
        port = str(port).strip()
        if not port:
            with self._lock:
                self._error = "串口名不能为空"
            return False

        if self.snapshot().connected:
            self.disconnect(turn_off=True)

        try:
            with self._io_lock:
                ser = self._serial_factory(port, BAUD_RATE)
        except Exception as exc:
            with self._lock:
                self._connected = False
                self._serial = None
                self._port = None
                self._error = f"无法打开 {port}：{exc}"
                self._ack = ""
            return False

        with self._lock:
            self._serial = ser
            self._connected = True
            self._port = port
            self._error = None
            self._ack = "已打开串口，等待 Arduino 复位…"
            self._ready_at = time.monotonic() + self.boot_delay
            self._last_sent = None
            self._last_send = 0.0
            self._sent_count = 0
            self._rx_buffer = b""
        return True

    def disconnect(self, *, turn_off: bool = True) -> None:
        """关闭串口；默认先发送 0 0 0，确保激光熄灭。"""
        with self._lock:
            ser = self._serial
            connected = self._connected
            ready = time.monotonic() >= self._ready_at
            self._serial = None
            self._connected = False
            self._port = None
            self._error = None
            self._ack = "已断开"
            self._last_sent = None
            self._rx_buffer = b""

        if ser is None:
            return

        with self._io_lock:
            if turn_off and connected and ready:
                try:
                    ser.write(b"0 0 0\n")
                    ser.flush()
                except Exception:
                    pass
            try:
                ser.close()
            except Exception:
                pass

    def set_rgb(self, r: int, g: int, b: int) -> tuple[int, int, int]:
        """设置目标 RGB（0~255）。未连接时只记录，连接后自动发送。"""
        rgb = tuple(max(0, min(255, int(round(v)))) for v in (r, g, b))
        with self._lock:
            self._target = rgb  # type: ignore[assignment]
        return rgb  # type: ignore[return-value]

    def snapshot(self) -> LaserState:
        with self._lock:
            now = time.monotonic()
            return LaserState(
                connected=self._connected,
                port=self._port,
                target=self._target,
                sent=self._last_sent,
                ack=self._ack,
                error=self._error,
                ready=bool(self._connected and now >= self._ready_at),
                sent_count=self._sent_count,
            )

    def shutdown(self) -> None:
        """退出程序时调用：先关灯，再停止线程。"""
        self.disconnect(turn_off=True)
        self._stop.set()
        self._thread.join(timeout=1.0)

    # ------------------------------------------------------------------
    # 后台线程
    # ------------------------------------------------------------------
    def _worker(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                ser = self._serial
                connected = self._connected
                target = self._target
                ready_at = self._ready_at
                last_sent = self._last_sent
                last_send = self._last_send

            if not connected or ser is None:
                time.sleep(self.poll_interval)
                continue

            now = time.monotonic()
            if (
                now >= ready_at
                and target != last_sent
                and now - last_send >= self.command_interval
            ):
                command = f"{target[0]} {target[1]} {target[2]}\n".encode("ascii")
                try:
                    with self._io_lock:
                        if not self._connected or self._serial is not ser:
                            raise RuntimeError("连接已关闭")
                        ser.write(command)
                        ser.flush()
                    with self._lock:
                        self._last_sent = target
                        self._last_send = now
                        self._sent_count += 1
                        if self._ack.startswith(("已打开串口", "已发送，等待")):
                            self._ack = "已发送，等待 Arduino 回复…"
                except Exception as exc:
                    self._fail(f"发送失败：{exc}")
                    time.sleep(self.poll_interval)
                    continue

            # 读取 Arduino 的回复（非阻塞）
            try:
                with self._io_lock:
                    if not self._connected or self._serial is not ser:
                        raise RuntimeError("连接已关闭")
                    waiting = int(getattr(ser, "in_waiting", 0) or 0)
                    data = ser.read(waiting) if waiting > 0 else b""
                if data:
                    with self._lock:
                        self._rx_buffer += data
                        if len(self._rx_buffer) > 4096:
                            self._rx_buffer = self._rx_buffer[-4096:]
                        while b"\n" in self._rx_buffer:
                            line, self._rx_buffer = self._rx_buffer.split(b"\n", 1)
                            self._handle_line_locked(line)
            except Exception as exc:
                self._fail(f"读取失败：{exc}")

            time.sleep(self.poll_interval)

    def _handle_line_locked(self, raw: bytes) -> None:
        text = raw.decode("utf-8", errors="replace").replace("\x00", "").strip()
        if not text:
            return

        match = re.search(
            r"R\s*=\s*(\d+)\D+G\s*=\s*(\d+)\D+B\s*=\s*(\d+)", text
        )
        if match:
            r, g, b = (int(value) for value in match.groups())
            self._ack = f"Arduino 确认：R={r} G={g} B={b}"
            return

        if "RGB" in text or "格式" in text or "示例" in text:
            self._ack = "Arduino 已就绪"
            return

        clean = "".join(
            ch
            for ch in text
            if ch.isprintable() and (ch.isascii() or "\u4e00" <= ch <= "\u9fff")
        )
        self._ack = (clean or "收到 Arduino 数据")[:80]

    def _fail(self, message: str) -> None:
        with self._lock:
            if not self._connected:
                return
            ser = self._serial
            self._serial = None
            self._connected = False
            self._port = None
            self._error = message
            self._ack = ""
            self._last_sent = None
            self._rx_buffer = b""

        if ser is not None:
            with self._io_lock:
                try:
                    ser.close()
                except Exception:
                    pass


__all__ = (
    "LaserController",
    "LaserState",
    "PortInfo",
    "SERIAL_AVAILABLE",
    "autodetect_port",
    "list_serial_ports",
    "ports_summary",
)
