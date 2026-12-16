# -*- coding: utf-8 -*-
"""CIE 1931 2° 色度学计算与光谱文件读取。

设计要点
--------
* 标准数据全部来自 colour-science（项目内 ``vendor/colour``，版本 0.4.7），
  包括 CIE 1931 2° 标准观察者配色函数和光谱轨迹，**不手工录入任何轨迹坐标**。
* CSV 解析兼容光谱仪实际输出的 ``Wavelength,Intensity``，也兼容
  ``Nanometers\\tCounts``、中文表头、元数据行、分号/制表符分隔等格式。
* 只依赖 numpy + colour-science，不再依赖 pandas / scipy。
"""

from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

# ---------------------------------------------------------------------------
# 让项目内自带的 colour-science 可以被导入（无需 pip install）
# ---------------------------------------------------------------------------
_VENDOR_DIR = Path(__file__).resolve().parent / "vendor"
if _VENDOR_DIR.is_dir():
    _vendor_str = str(_VENDOR_DIR)
    if _vendor_str not in sys.path:
        sys.path.insert(0, _vendor_str)

try:
    import colour
except ImportError as exc:  # pragma: no cover - 仅在 vendor 被误删时触发
    raise ImportError(
        "找不到 colour-science。请确认 MySoftware/vendor/colour 目录存在；"
        "或在本机执行：pip install colour-science"
    ) from exc

COLOUR_VERSION = colour.__version__


# ---------------------------------------------------------------------------
# 标准 CIE 1931 2° 数据（colour-science 官方数据集，360~830 nm，1 nm 步长）
# ---------------------------------------------------------------------------
CMFS = colour.MSDS_CMFS["CIE 1931 2 Degree Standard Observer"]
CMF_WAVELENGTHS = np.asarray(CMFS.wavelengths, dtype=np.float64)
CMF_VALUES = np.asarray(CMFS.values, dtype=np.float64)
CMF_X = CMF_VALUES[:, 0]
CMF_Y = CMF_VALUES[:, 1]
CMF_Z = CMF_VALUES[:, 2]
CMF_MIN = float(CMF_WAVELENGTHS[0])
CMF_MAX = float(CMF_WAVELENGTHS[-1])

# 光谱轨迹（spectral locus）：由标准配色函数直接换算，绝无手写坐标
SPECTRAL_LOCUS_XY = np.asarray(colour.XYZ_to_xy(CMF_VALUES), dtype=np.float64)

# 图上标注的波长（避开 490 nm 左侧边缘，防止标签被坐标轴裁掉）
SPECTRAL_LOCUS_LABELS = (460, 470, 480, 520, 540, 560, 580, 600, 620, 700)

# 闭合的马蹄形轮廓：光谱轨迹 + 紫端连线（最后一点连回第一点）
HORSESHOE_XY = np.vstack([SPECTRAL_LOCUS_XY, SPECTRAL_LOCUS_XY[0]])

# 旧接口名，保留给可能仍引用它的脚本
spectral_locus_xy = SPECTRAL_LOCUS_XY
cmf_wl = CMF_WAVELENGTHS


# ---------------------------------------------------------------------------
# 光谱文件解析
# ---------------------------------------------------------------------------
_WL_KEYS = ("wavelength", "nanometer", "nanometre", "波长")
_INT_KEYS = ("intensity", "counts", "count", "强度", "光强", "计数")

# 文件名中的 (380.0-780.0nm) 之类范围，用于判断文件是否已经写完
_RANGE_RE = re.compile(r"\(\s*([0-9]+(?:\.[0-9]+)?)\s*-\s*([0-9]+(?:\.[0-9]+)?)\s*nm\s*\)", re.I)


@dataclass(frozen=True)
class Spectrum:
    """一次光谱采集的结果。"""

    path: Path
    wavelength: np.ndarray
    intensity: np.ndarray
    complete: bool = True
    delimiter: str = ","
    columns: tuple[int, int] = (0, 1)

    @property
    def n_points(self) -> int:
        return int(self.wavelength.size)

    @property
    def value_range(self) -> tuple[float, float]:
        if self.intensity.size == 0:
            return 0.0, 0.0
        return float(np.min(self.intensity)), float(np.max(self.intensity))


class IncompleteSpectrumError(ValueError):
    """文件仍在写入，或数据行数明显不足。"""


def _decode_bytes(raw: bytes) -> str:
    """按 BOM / UTF-8 / GBK 的顺序解码，兼容中文表头。"""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _detect_delimiter(line: str) -> str | None:
    """返回 ','、'\\t'、';' 或 None（None 表示按空白分隔）。"""
    counts = {",": line.count(","), "\t": line.count("\t"), ";": line.count(";")}
    delimiter, count = max(counts.items(), key=lambda kv: kv[1])
    return delimiter if count > 0 else None


def _split(line: str, delimiter: str | None) -> list[str]:
    if delimiter is None:
        parts = line.split()
    else:
        parts = line.split(delimiter)
    return [part.strip().strip('"').strip("'") for part in parts]


def _to_float(text: str) -> float:
    text = text.strip().strip('"').strip("'").replace(" ", "")
    if not text:
        raise ValueError("空字段")
    # 分号分隔 + 逗号小数点的欧洲格式，例如 "380,23;0,00"
    if "," in text and "." not in text:
        text = text.replace(",", ".")
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("非有限数值")
    return value


def _find_column(cells: Sequence[str], keys: Iterable[str]) -> int | None:
    for index, cell in enumerate(cells):
        lowered = cell.strip().lower()
        if any(key in lowered for key in keys):
            return index
    return None


def _header_indices(line: str, delimiter: str | None) -> tuple[int, int, int] | None:
    """如果该行是表头，返回 (波长列, 强度列, 列数)；否则返回 None。"""
    cells = _split(line, delimiter)
    if len(cells) < 2:
        return None
    wl_col = _find_column(cells, _WL_KEYS)
    int_col = _find_column(cells, _INT_KEYS)
    if wl_col is None or int_col is None:
        return None
    if wl_col == int_col:
        int_col = 1 - wl_col
    return wl_col, int_col, len(cells)


def _looks_numeric(line: str, delimiter: str | None) -> bool:
    cells = _split(line, delimiter)
    numeric = 0
    for cell in cells:
        try:
            _to_float(cell)
            numeric += 1
        except ValueError:
            pass
    return numeric >= 2


def _expected_end(path: Path) -> float | None:
    match = _RANGE_RE.search(path.name)
    if not match:
        return None
    try:
        start, end = float(match.group(1)), float(match.group(2))
    except ValueError:
        return None
    return end if end > start else start


def read_spectrum(path: str | Path) -> Spectrum:
    """读取一个光谱文件，自动识别编码、分隔符、表头与列位置。

    返回的 ``Spectrum.complete`` 表示文件看起来已经写完整：最后一条数据行
    能被正确解析，且（若文件名带有 ``(380.0-780.0nm)`` 范围）末尾波长已
    到达该范围。未写完时调用方可稍后重试。
    """
    path = Path(path)
    raw = path.read_bytes()
    text = _decode_bytes(raw)

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise IncompleteSpectrumError("文件为空")

    # 1) 找表头；允许表头前有若干行元数据
    delimiter: str | None = None
    wl_col, int_col = 0, 1
    data_start = 0
    header_found = False

    for index, line in enumerate(lines[:30]):
        candidate_delimiter = _detect_delimiter(line)
        header = _header_indices(line, candidate_delimiter)
        if header is not None:
            wl_col, int_col, _ = header
            delimiter = candidate_delimiter
            data_start = index + 1
            header_found = True
            break

    # 2) 没有表头：找第一条“至少两个数字”的行
    if not header_found:
        for index, line in enumerate(lines[:30]):
            candidate_delimiter = _detect_delimiter(line)
            if _looks_numeric(line, candidate_delimiter):
                data_start = index
                delimiter = candidate_delimiter
                break
        else:
            raise IncompleteSpectrumError("找不到表头或数值数据行")

    # 3) 逐行解析
    wavelengths: list[float] = []
    intensities: list[float] = []
    last_data_ok = False
    parsed_rows = 0

    for line in lines[data_start:]:
        if line.startswith("#") or line.startswith("%"):
            continue
        cells = _split(line, delimiter)
        if len(cells) <= max(wl_col, int_col):
            # 数据之后的页脚/说明文字不应把“已写完”误判成“未写完”
            if parsed_rows > 0 and any(ch.isalpha() for ch in line):
                continue
            if parsed_rows == 0:
                continue
            last_data_ok = False
            continue
        try:
            wavelength = _to_float(cells[wl_col])
            intensity = _to_float(cells[int_col])
        except ValueError:
            if parsed_rows > 0 and any(ch.isalpha() for ch in line):
                continue
            if parsed_rows == 0:
                continue
            last_data_ok = False
            continue

        # 光谱仪可能输出 0 或恶意值；做一个宽松的物理范围过滤
        if not (100.0 <= wavelength <= 2000.0):
            if parsed_rows == 0:
                continue
            last_data_ok = False
            continue

        wavelengths.append(wavelength)
        intensities.append(intensity)
        parsed_rows += 1
        last_data_ok = True

    if parsed_rows < 2:
        raise IncompleteSpectrumError("有效数据点不足")

    wl = np.asarray(wavelengths, dtype=np.float64)
    intensity = np.asarray(intensities, dtype=np.float64)

    # 4) 排序并合并重复波长（取平均）
    order = np.argsort(wl, kind="stable")
    wl = wl[order]
    intensity = intensity[order]
    unique_wl, inverse = np.unique(wl, return_inverse=True)
    if unique_wl.size != wl.size:
        sums = np.bincount(inverse, weights=intensity)
        counts = np.bincount(inverse)
        intensity = sums / np.maximum(counts, 1)
        wl = unique_wl

    # 5) 完整性判断
    complete = bool(last_data_ok)
    expected_end = _expected_end(path)
    if expected_end is not None and wl.size >= 2:
        step = float(np.median(np.diff(wl)))
        tolerance = max(1.5 * step, 1.0)
        complete = complete and (wl[-1] >= expected_end - tolerance)

    return Spectrum(
        path=path,
        wavelength=wl,
        intensity=intensity,
        complete=complete,
        delimiter=delimiter or " ",
        columns=(wl_col, int_col),
    )


def load_spectrum_csv(filepath: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """兼容旧接口：返回 (wavelength, intensity)。"""
    spectrum = read_spectrum(filepath)
    return spectrum.wavelength, spectrum.intensity


# ---------------------------------------------------------------------------
# 色度学计算
# ---------------------------------------------------------------------------
def spectrum_to_XYZ(
    wl_spec: Sequence[float] | np.ndarray,
    inten_spec: Sequence[float] | np.ndarray,
) -> tuple[float, float, float]:
    """用标准 CIE 1931 2° 配色函数积分，返回 X、Y、Z 三刺激值。

    积分采用梯形法；配色函数用 1 nm 官方数据线性插值到光谱仪的实际波长点。
    结果是一个相对量（输入是相对 counts），绝对大小没有物理亮度意义，
    但色度坐标 x、y 与整体缩放无关。
    """
    wl = np.asarray(wl_spec, dtype=np.float64)
    inten = np.asarray(inten_spec, dtype=np.float64)
    if wl.size < 2 or inten.size != wl.size:
        return 0.0, 0.0, 0.0

    order = np.argsort(wl, kind="stable")
    wl = wl[order]
    inten = inten[order]

    x_bar = np.interp(wl, CMF_WAVELENGTHS, CMF_X, left=0.0, right=0.0)
    y_bar = np.interp(wl, CMF_WAVELENGTHS, CMF_Y, left=0.0, right=0.0)
    z_bar = np.interp(wl, CMF_WAVELENGTHS, CMF_Z, left=0.0, right=0.0)

    trapz = getattr(np, "trapezoid", None)
    if trapz is None:  # numpy < 2.0
        trapz = np.trapz

    X = float(trapz(inten * x_bar, wl))
    Y = float(trapz(inten * y_bar, wl))
    Z = float(trapz(inten * z_bar, wl))
    return X, Y, Z


def XYZ_to_xy(X: float, Y: float, Z: float) -> tuple[float, float]:
    """XYZ -> CIE 1931 色度坐标。无有效信号时返回 (nan, nan)。"""
    total = float(X) + float(Y) + float(Z)
    if not math.isfinite(total) or total <= 1e-12:
        return float("nan"), float("nan")
    return float(X) / total, float(Y) / total


COLOR_PEAK_SEARCH_HALF = 30.0
COLOR_PEAK_HALF = 6.0


def laser_peak_spectrum(
    wl_arr: Sequence[float] | np.ndarray,
    inten_arr: Sequence[float] | np.ndarray,
    centers: Sequence[float] = (650.0, 520.0, 450.0),
    search_half: float = COLOR_PEAK_SEARCH_HALF,
    peak_half: float = COLOR_PEAK_HALF,
    min_fraction: float = 0.15,
) -> np.ndarray:
    """只保留三个激光主峰附近 ±peak_half nm 的强度，用于色度积分。

    显示曲线仍然是完整光谱；这个数组只参与 XYZ 计算。这样 538~578 nm
    的 etalon/鬼线/荧光次峰会进入显示，但不会把激光色点拉向白色。

    min_fraction：某个波段内的峰高必须达到全局最强峰的该比例，才认为
    它是真正打开的激光；这样绿光旁边 10% 高度的红/蓝鬼线不会参与积分。
    """
    wl = np.asarray(wl_arr, dtype=np.float64)
    inten = np.asarray(inten_arr, dtype=np.float64)
    result = np.zeros_like(inten)
    if wl.size == 0 or inten.size != wl.size:
        return result

    candidates: list[tuple[float, float]] = []
    for center in centers:
        band = np.abs(wl - float(center)) <= float(search_half)
        if not bool(band.any()):
            continue
        indices = np.flatnonzero(band)
        best = int(np.argmax(inten[band]))
        candidates.append((float(inten[indices[best]]), float(wl[indices[best]])))

    if not candidates:
        return result
    global_peak = max(height for height, _nm in candidates)
    if global_peak <= 0.0:
        return result
    threshold = global_peak * float(min_fraction)
    for height, peak_nm in candidates:
        if height < threshold:
            continue
        keep = np.abs(wl - peak_nm) <= float(peak_half)
        result[keep] = np.maximum(result[keep], inten[keep])
    return result


def get_laser_peak(
    wl_arr: Sequence[float] | np.ndarray,
    inten_arr: Sequence[float] | np.ndarray,
    target_nm: float,
    half_width: float = 4.0,
) -> tuple[float, float]:
    """返回目标波长附近 (±half_width nm) 的峰值强度和对应波长。"""
    wl = np.asarray(wl_arr, dtype=np.float64)
    inten = np.asarray(inten_arr, dtype=np.float64)
    if wl.size == 0 or inten.size != wl.size:
        return 0.0, float(target_nm)
    mask = np.abs(wl - float(target_nm)) <= float(half_width)
    if not np.any(mask):
        return 0.0, float(target_nm)
    indices = np.flatnonzero(mask)
    local = inten[mask]
    best = int(np.argmax(local))
    value = float(local[best])
    if value <= 0.0:
        return 0.0, float(target_nm)
    return value, float(wl[indices[best]])


def get_laser_peak_intensity(
    wl_arr: Sequence[float] | np.ndarray,
    inten_arr: Sequence[float] | np.ndarray,
    target_nm: float,
    half_width: float = 4.0,
) -> float:
    """兼容旧接口：只返回峰值强度。"""
    return get_laser_peak(wl_arr, inten_arr, target_nm, half_width)[0]


# ---------------------------------------------------------------------------
# 标准 CIE 1931 色度图
# ---------------------------------------------------------------------------
def plot_standard_diagram(
    axes,
    *,
    title: str | None = None,
    xlim: tuple[float, float] = (0.0, 0.8),
    ylim: tuple[float, float] = (0.0, 0.9),
):
    """在给定 axes 上绘制 colour-science 官方 CIE 1931 2° 色度图。

    背景彩色马蹄、光谱轨迹、波长刻度全部由 colour-science 生成；
    这里只负责把它嵌进现有 axes 并固定显示范围。
    """
    from colour.plotting import plot_chromaticity_diagram_CIE1931

    plot_chromaticity_diagram_CIE1931(
        axes=axes,
        show=False,
        title=title,
        x_label="CIE x",
        y_label="CIE y",
        spectral_locus_labels=SPECTRAL_LOCUS_LABELS,
        bounding_box=(xlim[0], xlim[1], ylim[0], ylim[1]),
        transparent_background=False,
        tight_layout=False,
    )
    axes.set_xlim(*xlim)
    axes.set_ylim(*ylim)
    axes.grid(False)
    return axes


def get_horseshoe_boundary() -> tuple[np.ndarray, np.ndarray]:
    """返回标准马蹄轮廓的 x、y 数组（来自 colour-science 的 CMF）。"""
    return HORSESHOE_XY[:, 0], HORSESHOE_XY[:, 1]
