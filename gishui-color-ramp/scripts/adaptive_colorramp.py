# -*- coding: utf-8 -*-
"""自适应地形色带核心引擎与三软件导出器（Tier 2 · 零 GIS 软件依赖）。

功能：
1. 读取任意陆地 GeoTIFF DEM（自动降采样统计，支持超大栅格与负高程）。
2. 基于地貌高差色域裁切 + 混合分位/线性锚点 + 线性光插值，生成自适应地形色带。
3. 生成「固定原色标 vs 默认线性拉伸 vs 自适应色带」带山影对比预览图与独立图例卡。
4. 零依赖导出三大 GIS 软件交付文件：
   - QGIS: .qml（XML 样式）+ .txt（QGIS 伪彩色色表）
   - ArcGIS Pro: .lyrx（CIM JSON 图层文件）+ .stylx（SQLite 样式库）
   - ArcMap: 非负 8-bit 映射栅格 .tif + Esri 标准 .clr + 预着色 RGB GeoTIFF
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sqlite3
import sys
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

_MISSING_PKGS = []
try:
    import numpy as np
except ImportError:
    _MISSING_PKGS.append("numpy")
try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    _MISSING_PKGS.append("pillow")
try:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioIOError
    from rasterio.transform import Affine
except ImportError:
    _MISSING_PKGS.append("rasterio")

if _MISSING_PKGS:
    pkgs = " ".join(_MISSING_PKGS)
    print(
        f"[ERROR] 缺少必需 Python 依赖包：{pkgs}\n"
        f"  请先安装：pip install {pkgs}\n"
        f"  国内网络如较慢，可使用清华镜像：pip install -i https://pypi.tuna.tsinghua.edu.cn/simple {pkgs}",
        file=sys.stderr,
    )
    raise SystemExit(1)


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_PALETTE = SKILL_ROOT / "references" / "palettes" / "terracotta_ochre.json"


# ---------------------------------------------------------------------------
# 色彩空间工具（sRGB <-> Linear RGB）
# ---------------------------------------------------------------------------

def srgb_to_lin_scalar(c: float) -> float:
    v = max(0.0, min(1.0, c / 255.0))
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def lin_to_srgb_scalar(v: float) -> int:
    v = max(0.0, min(1.0, v))
    s = v * 12.92 if v <= 0.0031308 else 1.055 * (v ** (1.0 / 2.4)) - 0.055
    return int(round(s * 255.0))


def srgb_to_lin_arr(rgb: np.ndarray) -> np.ndarray:
    v = np.clip(rgb.astype(np.float64) / 255.0, 0.0, 1.0)
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def lin_to_srgb_arr(lin: np.ndarray) -> np.ndarray:
    v = np.clip(lin, 0.0, 1.0)
    s = np.where(v <= 0.0031308, v * 12.92, 1.055 * np.power(v, 1.0 / 2.4) - 0.055)
    return np.clip(np.round(s * 255.0), 0, 255).astype(np.uint8)


def rgb_to_hex(rgb: Sequence[int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(int(rgb[0]), int(rgb[1]), int(rgb[2]))


# ---------------------------------------------------------------------------
# 参考色带加载与采样
# ---------------------------------------------------------------------------

class ReferencePalette:
    """参考色带：支持按原始绝对高程采样，以及按艺术进度 u in [0, 1] 采样。"""

    def __init__(self, data: dict):
        self.id: str = data.get("id", "custom_palette")
        self.name: str = data.get("name", "自定义参考色带")
        raw = [(float(z), tuple(int(v) for v in rgb[:3])) for z, rgb in data["land_m_rgb"]]
        raw.sort(key=lambda item: item[0])
        self.raw_stops: List[Tuple[float, Tuple[int, int, int]]] = raw

        # 核心陆地色标（z >= 0）用于按色标序参数化 u in [0, 1]
        land_pos = [item for item in raw if item[0] >= 0.0]
        if len(land_pos) < 2:
            land_pos = raw
        self.core_stops = land_pos
        self.core_u = np.linspace(0.0, 1.0, len(self.core_stops), dtype=np.float64)
        self.core_lin = srgb_to_lin_arr(np.array([c for _, c in self.core_stops], dtype=np.float64))

        self.raw_z = np.array([z for z, _ in self.raw_stops], dtype=np.float64)
        self.raw_lin = srgb_to_lin_arr(np.array([c for _, c in self.raw_stops], dtype=np.float64))

    @classmethod
    def from_file(cls, path: Path) -> "ReferencePalette":
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(data)

    def sample_by_u(self, u_vals: np.ndarray) -> np.ndarray:
        """按艺术色域进度 u in [0, 1] 在线性光空间插值，返回 uint8 RGB (..., 3)。"""
        u = np.clip(np.asarray(u_vals, dtype=np.float64), 0.0, 1.0)
        flat = u.ravel()
        out_lin = np.empty((flat.size, 3), dtype=np.float64)
        for ch in range(3):
            out_lin[:, ch] = np.interp(flat, self.core_u, self.core_lin[:, ch])
        rgb = lin_to_srgb_arr(out_lin)
        return rgb.reshape(u.shape + (3,))

    def sample_by_abs_elevation(self, z_vals: np.ndarray) -> np.ndarray:
        """按原始绝对高程（米）在线性光空间插值，返回 uint8 RGB (..., 3)。"""
        z = np.asarray(z_vals, dtype=np.float64)
        flat = z.ravel()
        out_lin = np.empty((flat.size, 3), dtype=np.float64)
        for ch in range(3):
            out_lin[:, ch] = np.interp(flat, self.raw_z, self.raw_lin[:, ch])
        rgb = lin_to_srgb_arr(out_lin)
        return rgb.reshape(z.shape + (3,))


# ---------------------------------------------------------------------------
# DEM 读取、地貌分类与自适应色带计算
# ---------------------------------------------------------------------------

@dataclass
class TerrainProfile:
    dem_path: str
    width: int
    height: int
    crs: str
    dtype: str
    nodata: Optional[float]
    valid_ratio: float
    z_min: float
    z_max: float
    z_mean: float
    z_std: float
    percentiles: Dict[str, float]
    has_negative: bool
    terrain_class: str
    terrain_label_zh: str
    u_bot: float
    u_top: float
    quantile_weight: float
    gamma: float
    z_lo: float
    z_hi: float


def read_dem_sampled(
    dem_path: Path,
    max_size: int = 1600,
    band: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray, dict]:
    """安全降采样读取单波段 DEM（使用 nearest 避免边界 NoData 渗透，单次磁盘读取提速）。"""
    try:
        src = rasterio.open(dem_path)
    except RasterioIOError as e:
        raise RuntimeError(
            f"无法打开栅格文件：{dem_path}\n"
            f"  可能原因：文件并非有效 GeoTIFF/栅格格式、文件损坏，或正被 QGIS/ArcGIS 独占锁定。\n"
            f"  底层详情：{e}"
        ) from e

    with src:
        if src.count >= 3 and band is None:
            raise ValueError(
                f"检测到输入文件包含 {src.count} 个波段（数据类型 {src.dtypes[0]}），疑似彩色卫星影像/正射底图而非单波段高程 DEM。\n"
                "  请确认传入的是高程 DEM（.tif）；如确需强制读取某波段，请显式加参数 --band 1。"
            )
        read_band = 1 if band is None else int(band)
        if read_band < 1 or read_band > src.count:
            raise ValueError(f"--band {read_band} 超出栅格波段范围（该文件共有 {src.count} 个波段）。")

        w, h = src.width, src.height
        scale = 1.0
        if max_size > 0 and max(w, h) > max_size:
            scale = max_size / float(max(w, h))
        out_w = max(2, int(round(w * scale)))
        out_h = max(2, int(round(h * scale)))

        arr = src.read(
            read_band,
            out_shape=(out_h, out_w),
            resampling=Resampling.nearest,
        ).astype(np.float64)

        mask = np.isfinite(arr)
        nd = src.nodata
        if nd is not None:
            if not (isinstance(nd, float) and math.isnan(nd)):
                mask &= (arr != float(nd))

        # 仅在栅格确实带独立 alpha/per_dataset 掩膜时才做第二次读取，避免大文件双倍 I/O
        try:
            flags = set(src.mask_flag_enums[read_band - 1])
            if any(f.name in ("per_dataset", "alpha") for f in flags):
                dmask = src.read_masks(read_band, out_shape=(out_h, out_w), resampling=Resampling.nearest)
                if dmask is not None and np.any(dmask > 0):
                    mask &= (dmask > 0)
        except Exception:
            pass

        scale_x = w / float(out_w)
        scale_y = h / float(out_h)
        new_transform = src.transform * Affine.scale(scale_x, scale_y)

        meta = {
            "width": w,
            "height": h,
            "out_width": out_w,
            "out_height": out_h,
            "band_count": src.count,
            "crs": src.crs,
            "crs_str": src.crs.to_string() if src.crs else "UNKNOWN",
            "dtype": str(src.dtypes[read_band - 1]),
            "nodata": None if (nd is None or (isinstance(nd, float) and math.isnan(nd))) else float(nd),
            "transform": new_transform,
            "bounds": src.bounds,
        }
    return arr, mask, meta


def downsample_in_memory(
    arr: np.ndarray,
    mask: np.ndarray,
    meta: dict,
    max_size: int,
) -> Tuple[np.ndarray, np.ndarray, dict]:
    """在内存中快速降采样（nearest），避免重复读取超大 GeoTIFF。"""
    h, w = arr.shape
    if max_size <= 0 or max(w, h) <= max_size:
        return arr, mask, meta
    scale = max_size / float(max(w, h))
    out_w = max(2, int(round(w * scale)))
    out_h = max(2, int(round(h * scale)))
    ys = np.clip(np.round(np.linspace(0, h - 1, out_h)).astype(np.int64), 0, h - 1)
    xs = np.clip(np.round(np.linspace(0, w - 1, out_w)).astype(np.int64), 0, w - 1)
    sub_arr = arr[np.ix_(ys, xs)]
    sub_mask = mask[np.ix_(ys, xs)]
    new_meta = dict(meta)
    new_meta["out_width"] = out_w
    new_meta["out_height"] = out_h
    new_meta["transform"] = meta["transform"] * Affine.scale(w / float(out_w), h / float(out_h))
    return sub_arr, sub_mask, new_meta


def classify_and_plan_gamut(
    valid: np.ndarray,
    u_bot_override: Optional[float] = None,
    u_top_override: Optional[float] = None,
    alpha_override: Optional[float] = None,
    disable_gamut_clip: bool = False,
) -> Tuple[str, str, float, float, float, float, float, Dict[str, float]]:
    """根据 DEM 高程分布识别地貌类型，计算色域起止 [u_bot, u_top] 与分位混合权重 alpha。"""
    pct_keys = [0.5, 2, 5, 10, 25, 50, 75, 90, 95, 98, 99.5, 99.8]
    pct_vals = np.percentile(valid, pct_keys)
    pcts = {f"p{str(k).replace('.', '_')}": float(v) for k, v in zip(pct_keys, pct_vals)}

    z_min = float(np.min(valid))
    z_max = float(np.max(valid))
    z_lo = pcts["p0_5"]
    z_hi = pcts["p99_8"]
    if z_hi <= z_lo + 1e-6:
        z_lo, z_hi = z_min, max(z_max, z_min + 1.0)

    relief = z_hi - z_lo
    p25 = pcts["p25"]
    p50 = pcts["p50"]
    p75 = pcts["p75"]
    p95 = pcts["p95"]

    # 地貌识别与语义色域决策（第2轮视觉校准：防平原假雪顶、防高原主体发白、保留极峰雪线）
    gamma_auto = 1.0
    if disable_gamut_clip:
        t_class, t_label = "custom_full", "自定义全色域模式"
        u_bot, u_top, alpha = 0.0, 1.0, 0.55
    elif z_hi < 1800.0 and relief < 1600.0:
        # 平原 / 低丘（如山东、江苏、河南东部）
        t_class, t_label = "plain_low_hills", "平原与低山丘陵"
        u_bot = 0.0
        # 500m以下->~0.36；700m->~0.44；1400m->~0.52；始终不进入雪顶区(u>0.78)
        peak_ref = max(z_hi, min(z_max, 1800.0) * 0.75)
        u_top = float(np.clip(0.30 + (peak_ref / 1800.0) * 0.24, 0.32, 0.54))
        # 平原高度右偏，提高分位权重让冲积平原与山前过渡层自然展开，同时轻微压低 gamma 提亮低地
        skew_ratio = (p95 - p50) / max(relief, 1.0)
        alpha = 0.68 if skew_ratio < 0.45 else 0.56
        gamma_auto = 0.96
    elif z_lo >= 1200.0 or p25 >= 2200.0:
        # 高基座高原（如青海、西藏）
        t_class, t_label = "high_plateau", "高基座高原"
        # 起步设在干爽黄绿/浅沙黄（不把3000m柴达木染成江南深绿），保留河谷浅绿过渡
        u_bot = float(np.clip(0.14 + ((max(z_lo, 1200.0) - 1200.0) / 3000.0) * 0.08, 0.14, 0.22))
        # 顶峰由真实最高海拔决定（>=5500m 抵达雪白 0.96-0.99），而主体段用 gamma>1 压住雪线防大片发白
        u_top = float(np.clip(0.76 + ((z_max - 4500.0) / 2200.0) * 0.22, 0.74, 0.98))
        alpha = 0.50
        gamma_auto = 1.14
    elif z_lo < 1200.0 and relief >= 2400.0:
        # 盆地 + 高山 / 大高差阶梯地形（如四川、云南、新疆）
        t_class, t_label = "basin_high_mountain", "盆地与高山大高差地形"
        u_bot = 0.0
        # 顶峰按真实最高海拔(如贡嘎7297m)延展至 Crisp Snow (0.96-0.99)，但主体高原压住不泛白
        u_top = float(np.clip(0.84 + ((z_max - 5000.0) / 2200.0) * 0.15, 0.84, 0.99))
        alpha = 0.46
        gamma_auto = 1.12
    else:
        # 中山与丘陵盆地过渡型（一般区域）
        t_class, t_label = "mid_mountain", "中山与丘陵地形"
        u_bot = 0.0 if z_lo < 600.0 else float(np.clip((z_lo - 600.0) / 4000.0 * 0.14, 0.0, 0.14))
        u_top = float(np.clip(0.52 + ((z_max - 1800.0) / 4500.0) * 0.42, 0.52, 0.96))
        alpha = 0.52

    if u_bot_override is not None:
        if not (0.0 <= u_bot_override <= 0.95):
            raise ValueError(f"--u-bot 须在 0.0..0.95 之间，当前值：{u_bot_override}")
        u_bot = float(u_bot_override)
    if u_top_override is not None:
        if not (0.05 <= u_top_override <= 1.0):
            raise ValueError(f"--u-top 须在 0.05..1.0 之间，当前值：{u_top_override}")
        u_top = float(u_top_override)
    if u_bot >= u_top - 0.02:
        raise ValueError(f"色域起点 --u-bot ({u_bot:.2f}) 必须小于终点 --u-top ({u_top:.2f}) 至少 0.02。")
    if alpha_override is not None:
        if not (0.0 <= alpha_override <= 1.0):
            raise ValueError(f"--alpha 须在 0.0..1.0 之间，当前值：{alpha_override}")
        alpha = float(alpha_override)

    return t_class, t_label, u_bot, u_top, alpha, z_lo, z_hi, pcts, gamma_auto


def build_adaptive_stops(
    valid: np.ndarray,
    palette: ReferencePalette,
    z_min: float,
    z_max: float,
    z_lo: float,
    z_hi: float,
    u_bot: float,
    u_top: float,
    alpha: float,
    n_stops: int = 33,
    gamma: float = 1.0,
) -> List[Tuple[float, float, Tuple[int, int, int]]]:
    """生成严格单调递增的自适应色标列表：[(elevation_m, u_param, (R,G,B)), ...]。

    同时对首尾覆盖至 [z_min, z_max]（若存在超 P0.5/P99.8 的极值，平缓钳位到起止色）。
    """
    # 若真实最高峰显著高于 P99.8（如泰山/贡嘎/昆仑极峰），为极峰尾段预留专属色域过渡，
    # 既避免主体高原大面积发白，又消除图例卡高段平直断层。
    span = max(z_hi - z_lo, 1.0)
    min_eps = span * 1e-4
    has_high_tail = (z_max > z_hi + span * 0.06)
    has_low_tail = (z_min < z_lo - span * 0.04)

    u_main_bot = u_bot + (0.03 * (u_top - u_bot) if has_low_tail else 0.0)
    tail_share = 0.0
    if has_high_tail:
        # 高峰尾段占参考色域顶部 10%–16%（高海拔雪峰越突出，预留越多雪色给真正的雪峰）
        tail_ratio = min(1.0, (z_max - z_hi) / max(span, 1.0))
        tail_share = 0.09 + 0.08 * tail_ratio
    u_main_top = u_top - tail_share * (u_top - u_bot)

    n_main = max(8, n_stops - (4 if has_high_tail else 0) - (1 if has_low_tail else 0))
    t = np.linspace(0.0, 1.0, n_main, dtype=np.float64)
    t_warped = np.power(t, gamma)

    clipped = np.clip(valid, z_lo, z_hi)
    z_q = np.quantile(clipped, t)
    z_l = z_lo + t * (z_hi - z_lo)
    z_blend = alpha * z_q + (1.0 - alpha) * z_l

    z_mono = np.copy(z_blend)
    z_mono[0] = z_lo
    z_mono[-1] = z_hi
    for i in range(1, n_main):
        if z_mono[i] <= z_mono[i - 1] + min_eps:
            z_mono[i] = z_mono[i - 1] + min_eps
    z_mono = z_lo + (z_mono - z_mono[0]) / max(z_mono[-1] - z_mono[0], 1e-9) * (z_hi - z_lo)

    u_vals = u_main_bot + t_warped * (u_main_top - u_main_bot)
    rgbs = palette.sample_by_u(u_vals)

    stops: List[Tuple[float, float, Tuple[int, int, int]]] = []
    for zi, ui, ci in zip(z_mono, u_vals, rgbs):
        stops.append((float(zi), float(ui), (int(ci[0]), int(ci[1]), int(ci[2]))))

    if has_low_tail:
        c_low = tuple(int(v) for v in palette.sample_by_u(np.array([u_bot]))[0])
        stops.insert(0, (float(z_min), float(u_bot), c_low))
    elif z_min < z_lo - min_eps:
        stops.insert(0, (float(z_min), float(u_main_bot), stops[0][2]))

    if has_high_tail:
        # 4 个平滑过渡极峰节点：让 P99.8 -> z_max 柔和爬升到雪峰高光或山顶暖赭
        for frac in (0.20, 0.45, 0.72, 1.0):
            zt = z_hi + frac * (z_max - z_hi)
            ut = u_main_top + (frac ** 0.85) * (u_top - u_main_top)
            ct = tuple(int(v) for v in palette.sample_by_u(np.array([ut]))[0])
            stops.append((float(zt), float(ut), ct))
    elif z_max > z_hi + min_eps:
        stops.append((float(z_max), float(u_top), stops[-1][2]))

    return stops


def apply_stops_to_dem(
    dem: np.ndarray,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
) -> np.ndarray:
    """用线性光空间对 DEM 阵列应用色标，返回 uint8 RGB (H, W, 3)。"""
    zs = np.array([s[0] for s in stops], dtype=np.float64)
    lin = srgb_to_lin_arr(np.array([s[2] for s in stops], dtype=np.float64))
    flat = dem.ravel()
    out_lin = np.empty((flat.size, 3), dtype=np.float64)
    for ch in range(3):
        out_lin[:, ch] = np.interp(flat, zs, lin[:, ch])
    rgb = lin_to_srgb_arr(out_lin)
    return rgb.reshape(dem.shape + (3,))


def compute_hillshade(
    dem: np.ndarray,
    mask: np.ndarray,
    transform: Affine,
    crs_str: str,
    z_factor_boost: float = 1.6,
) -> np.ndarray:
    """快速多方向混合山影（315° 主光 + 225° 柔补光），自动处理经纬度->米换算。"""
    dx = abs(transform.a)
    dy = abs(transform.e)
    # 判断是否地理坐标系（度）
    is_deg = ("4326" in crs_str) or ("4490" in crs_str) or (dx < 0.5 and dy < 0.5)
    if is_deg:
        # 按栅格中心纬度近似换算米
        center_lat = transform.f + transform.e * (dem.shape[0] / 2.0)
        lat_rad = math.radians(max(-80.0, min(80.0, center_lat)))
        dx_m = max(1.0, dx * 111320.0 * math.cos(lat_rad))
        dy_m = max(1.0, dy * 110540.0)
    else:
        dx_m = max(1.0, dx)
        dy_m = max(1.0, dy)

    # 填充无效区为中位数避免梯度爆炸
    med = float(np.median(dem[mask])) if np.any(mask) else 0.0
    filled = np.where(mask, dem, med)

    # 根据区域高差动态调节垂直夸张，确保平原与高山都有自然立体感
    valid_vals = dem[mask]
    relief = float(np.percentile(valid_vals, 99) - np.percentile(valid_vals, 1)) if valid_vals.size > 0 else 1000.0
    if relief < 600.0:
        zf = z_factor_boost * 4.0
    elif relief < 1800.0:
        zf = z_factor_boost * 2.2
    else:
        zf = z_factor_boost * 1.2

    gy, gx = np.gradient(filled * zf, dy_m, dx_m)
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gy, gx)

    def _shade(az_deg: float, alt_deg: float) -> np.ndarray:
        az = math.radians(360.0 - az_deg + 90.0)
        alt = math.radians(alt_deg)
        hs = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect)
        return np.clip(hs, 0.0, 1.0)

    hs_main = _shade(315.0, 42.0)
    hs_fill = _shade(225.0, 58.0)
    hs_top = _shade(350.0, 68.0)
    hs = 0.60 * hs_main + 0.22 * hs_fill + 0.18 * hs_top
    # 柔化对比度，避免暗面发黑吞掉色相
    hs = np.clip(0.38 + 0.72 * hs, 0.28, 1.08)
    return hs


def blend_color_with_hillshade(rgb: np.ndarray, hs: np.ndarray, mask: np.ndarray, bg=(26, 28, 32)) -> np.ndarray:
    """将颜色与柔和山影正片叠底混合，无效区填充干净底色。"""
    out = np.clip(rgb.astype(np.float64) * hs[..., None], 0, 255).astype(np.uint8)
    out[~mask] = bg
    return out


# ---------------------------------------------------------------------------
# 三大 GIS 软件导出器（纯 Python 零依赖）
# ---------------------------------------------------------------------------

def export_qgis_qml(
    path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    ramp_name: str,
) -> None:
    """导出 QGIS 3.x 单波段伪彩色 .qml 样式文件。"""
    z_min, z_max = stops[0][0], stops[-1][0]
    span = max(z_max - z_min, 1e-9)

    qgis_el = ET.Element(
        "qgis",
        {
            "version": "3.40.12-Bratislava",
            "styleCategories": "Symbology",
            "hasScaleBasedVisibilityFlag": "0",
            "minScale": "1e+08",
            "maxScale": "0",
        },
    )
    pipe = ET.SubElement(qgis_el, "pipe")
    renderer = ET.SubElement(
        pipe,
        "rasterrenderer",
        {
            "type": "singlebandpseudocolor",
            "band": "1",
            "opacity": "1",
            "alphaBand": "-1",
            "classificationMin": f"{z_min:.4f}",
            "classificationMax": f"{z_max:.4f}",
            "nodataColor": "",
        },
    )
    ET.SubElement(renderer, "rasterTransparency")
    mm = ET.SubElement(renderer, "minMaxOrigin")
    limits = ET.SubElement(mm, "limits")
    limits.text = "None"
    extent = ET.SubElement(mm, "extent")
    extent.text = "WholeRaster"
    stat_acc = ET.SubElement(mm, "statAccuracy")
    stat_acc.text = "Exact"

    shader = ET.SubElement(renderer, "rastershader")
    cr_shader = ET.SubElement(
        shader,
        "colorrampshader",
        {
            "colorRampType": "INTERPOLATED",
            "classificationMode": "1",
            "clip": "0",
            "minimumValue": f"{z_min:.4f}",
            "maximumValue": f"{z_max:.4f}",
            "labelPrecision": "0",
        },
    )

    # 附加 gradient colorramp 定义，确保 QGIS UI 正确预览色带条
    cr = ET.SubElement(cr_shader, "colorramp", {"type": "gradient", "name": ramp_name})
    opt = ET.SubElement(cr, "Option", {"type": "Map"})
    c_start = stops[0][2]
    c_end = stops[-1][2]
    ET.SubElement(opt, "Option", {"type": "QString", "name": "color1", "value": f"{c_start[0]},{c_start[1]},{c_start[2]},255"})
    ET.SubElement(opt, "Option", {"type": "QString", "name": "color2", "value": f"{c_end[0]},{c_end[1]},{c_end[2]},255"})
    ET.SubElement(opt, "Option", {"type": "QString", "name": "discrete", "value": "0"})
    ET.SubElement(opt, "Option", {"type": "QString", "name": "rampType", "value": "gradient"})
    ET.SubElement(opt, "Option", {"type": "QString", "name": "spec", "value": "rgb"})
    mid_parts = []
    for z, _, rgb in stops[1:-1]:
        pos = max(0.0001, min(0.9999, (z - z_min) / span))
        mid_parts.append(f"{pos:.6f};{rgb[0]},{rgb[1]},{rgb[2]},255")
    if mid_parts:
        ET.SubElement(opt, "Option", {"type": "QString", "name": "stops", "value": ":".join(mid_parts)})

    # 逐点写入绝对高程色标
    for z, _, rgb in stops:
        ET.SubElement(
            cr_shader,
            "item",
            {
                "alpha": "255",
                "value": f"{z:.4f}",
                "label": f"{z:.0f} m",
                "color": rgb_to_hex(rgb),
            },
        )

    ET.SubElement(pipe, "brightnesscontrast", {"brightness": "0", "contrast": "0", "gamma": "1"})
    ET.SubElement(pipe, "huesaturation", {"saturation": "0", "colorizeOn": "0", "grayscaleMode": "0"})
    ET.SubElement(pipe, "rasterresampler", {"maxOversampling": "2"})
    blend = ET.SubElement(qgis_el, "blendMode")
    blend.text = "0"

    ET.indent(qgis_el, space="  ")
    xml_body = ET.tostring(qgis_el, encoding="unicode")
    content = "<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>\n" + xml_body + "\n"
    path.write_text(content, encoding="utf-8")


def export_qgis_txt(
    path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    ramp_name: str,
) -> None:
    """导出 QGIS 标准颜色表 .txt（可在 QGIS 伪彩色面板直接导入）。"""
    lines = [
        f"# QGIS Color Map Export - {ramp_name}",
        "INTERPOLATION:INTERPOLATED",
    ]
    for z, _, rgb in stops:
        lines.append(f"{z:.4f},{rgb[0]},{rgb[1]},{rgb[2]},255,{z:.0f} m")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_cim_multipart_color_ramp(
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
) -> dict:
    """构造标准 ArcGIS Pro CIMMultipartColorRamp JSON 对象（不等距权重严格归一化）。"""
    z0, z1 = stops[0][0], stops[-1][0]
    span = max(z1 - z0, 1e-9)
    ramps = []
    weights = []
    for (za, _, ca), (zb, _, cb) in zip(stops[:-1], stops[1:]):
        w = max(1e-9, (zb - za) / span)
        weights.append(w)
        ramps.append(
            {
                "type": "CIMLinearContinuousColorRamp",
                "colorSpace": {
                    "type": "CIMICCColorSpace",
                    "url": "Default RGB",
                },
                "fromColor": {
                    "type": "CIMRGBColor",
                    "values": [int(ca[0]), int(ca[1]), int(ca[2]), 100],
                },
                "toColor": {
                    "type": "CIMRGBColor",
                    "values": [int(cb[0]), int(cb[1]), int(cb[2]), 100],
                },
            }
        )
    w_sum = sum(weights)
    weights = [w / w_sum for w in weights]
    return {
        "type": "CIMMultipartColorRamp",
        "colorSpace": {
            "type": "CIMICCColorSpace",
            "url": "Default RGB",
        },
        "colorRamps": ramps,
        "weights": weights,
    }


def export_arcgis_pro_lyrx(
    path: Path,
    dem_path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    profile: TerrainProfile,
    layer_name: str,
) -> None:
    """导出 ArcGIS Pro 3.x 标准 .lyrx（CIMLayerDocument JSON）。"""
    z_start, z_end = stops[0][0], stops[-1][0]
    z_mid = (z_start + z_end) / 2.0
    uri = f"CIMPATH=Map/{uuid.uuid4().hex}.json"
    color_ramp = build_cim_multipart_color_ramp(stops)

    doc = {
        "type": "CIMLayerDocument",
        "version": "3.4.0",
        "build": 55405,
        "layers": [uri],
        "layerDefinitions": [
            {
                "type": "CIMRasterLayer",
                "name": layer_name,
                "uRI": uri,
                "sourceModifiedTime": {"type": "TimeInstant"},
                "useSourceMetadata": True,
                "description": f"{layer_name}（自适应地形色带）",
                "expanded": True,
                "layerType": "Operational",
                "showLegends": True,
                "visibility": True,
                "displayCacheType": "Permanent",
                "maxDisplayCacheAge": 5,
                "showPopups": True,
                "serviceLayerID": -1,
                "refreshRate": -1,
                "refreshRateUnit": "esriTimeUnitsSeconds",
                "blendingMode": "Alpha",
                "allowDrapingOnIntegratedMesh": True,
                "dataConnection": {
                    "type": "CIMStandardDataConnection",
                    "workspaceConnectionString": f"DATABASE={str(dem_path.parent)}",
                    "workspaceFactory": "Raster",
                    "dataset": dem_path.name,
                    "datasetType": "esriDTAny",
                },
                "colorizer": {
                    "type": "CIMRasterStretchColorizer",
                    "resamplingType": "BilinearInterpolation",
                    "noDataColor": {
                        "type": "CIMRGBColor",
                        "values": [255, 255, 255, 0],
                    },
                    "backgroundColor": {
                        "type": "CIMRGBColor",
                        "values": [255, 255, 255, 0],
                    },
                    "colorRamp": color_ramp,
                    "colorScheme": layer_name,
                    "customStretchMin": float(z_start),
                    "customStretchMax": float(z_end),
                    "useCustomStretchMinMax": True,
                    "gammaValue": 1.0,
                    "useGammaStretch": False,
                    "maxPercent": 0.0,
                    "minPercent": 0.0,
                    "standardDeviationParam": 2.0,
                    "statsType": "Dataset",
                    "stretchType": "MinimumMaximum",
                    "stretchClasses": [
                        {"type": "CIMRasterStretchClass", "label": f"{z_start:.0f} m", "value": float(z_start)},
                        {"type": "CIMRasterStretchClass", "label": f"{z_mid:.0f} m", "value": float(z_mid)},
                        {"type": "CIMRasterStretchClass", "label": f"{z_end:.0f} m", "value": float(z_end)},
                    ],
                    "stretchStats": {
                        "type": "StatsHistogram",
                        "min": float(profile.z_min),
                        "max": float(profile.z_max),
                        "mean": float(profile.z_mean),
                        "stddev": float(profile.z_std),
                        "limitMin": float(z_start),
                        "limitMax": float(z_end),
                        "resolution": 1.0,
                    },
                },
                "autoComputeStatsHistogram": False,
            }
        ],
        "rGBColorProfile": "sRGB IEC61966-2.1",
        "cMYKColorProfile": "U.S. Web Coated (SWOP) v2",
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def export_arcgis_pro_stylx(
    path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    scheme_name: str,
    category: str = "自适应地形色带",
    tags: str = "DEM;Terrain;Adaptive;TerracottaOchre;GIShui",
) -> None:
    """导出 ArcGIS Pro 3.x 标准 .stylx（SQLite3，结构严格对齐本机 Favorites.stylx）。"""
    if path.exists():
        path.unlink()

    con = sqlite3.connect(str(path))
    try:
        cur = con.cursor()
        cur.executescript(
            """
            CREATE TABLE ITEMS (ID INTEGER PRIMARY KEY, CLASS INTEGER, CATEGORY TEXT, NAME TEXT, TAGS TEXT, CONTENT TEXT, KEY TEXT UNIQUE);
            CREATE INDEX 'ITEMS_ID' ON 'ITEMS' (ID);
            CREATE INDEX 'ITEMS_CLASS' ON 'ITEMS' (CLASS);
            CREATE INDEX 'ITEMS_KEY' ON 'ITEMS' (KEY);

            CREATE TABLE CLASSES (ID INTEGER PRIMARY KEY, NAME TEXT);
            CREATE INDEX 'CLASSES_ID' ON 'CLASSES' (ID);

            CREATE TABLE meta (key TEXT, value TEXT);

            CREATE TABLE BINARY_CLASSES (ID INTEGER PRIMARY KEY, NAME TEXT);
            CREATE INDEX 'BINARY_CLASSES_ID' ON 'BINARY_CLASSES' (ID);

            CREATE TABLE BINARIES (ID INTEGER PRIMARY KEY, MD5 STRING UNIQUE, CLASS INTEGER, CONTENT BLOB);
            CREATE INDEX 'BINARIES_ID' ON 'BINARIES' (ID);
            CREATE INDEX 'BINARIES_MD5' ON 'BINARIES' (MD5);
            CREATE INDEX 'BINARIES_CLASS' ON 'BINARIES' (CLASS);

            CREATE TABLE STYLE_ITEM_BINARY_REFERENCES (
                ID INTEGER PRIMARY KEY,
                ITEMS_ID INTEGER NOT NULL,
                BINARIES_ID INTEGER NOT NULL,
                FOREIGN KEY(ITEMS_ID) REFERENCES ITEMS(ID),
                FOREIGN KEY(BINARIES_ID) REFERENCES BINARIES(ID),
                UNIQUE(ITEMS_ID, BINARIES_ID)
            );
            """
        )
        cur.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            [
                ("version", "1.0"),
                ("cim_version", "3.4.0"),
                ("build", "55405"),
                ("content", "json"),
            ],
        )
        cur.executemany(
            "INSERT INTO CLASSES (ID, NAME) VALUES (?, ?)",
            [
                (1, "Color"),
                (2, "Color Scheme"),
                (3, "Point Symbol"),
                (4, "Line Symbol"),
                (5, "Polygon Symbol"),
                (6, "Text Symbol"),
                (7, "North Arrow"),
                (8, "Scale Bar"),
                (9, "Standard Label Placement"),
                (10, "Maplex Label Placement"),
                (11, "Grid"),
                (12, "Mesh Symbol"),
                (13, "Legend"),
                (14, "Table Frame"),
                (15, "Map Surround"),
                (17, "Legend Item"),
                (18, "Table Frame Field"),
                (19, "Area Legend Patch"),
                (20, "Line Legend Patch"),
            ],
        )
        cur.executemany(
            "INSERT INTO BINARY_CLASSES (ID, NAME) VALUES (?, ?)",
            [(1, "GLB"), (2, "LegendPatch")],
        )

        ramp = build_cim_multipart_color_ramp(stops)
        # 对齐 ArcGIS Pro Favorites.stylx：紧凑 JSON + 尾 NUL 字节
        content_json = json.dumps(ramp, ensure_ascii=False, separators=(",", ":")) + "\x00"
        cur.execute(
            "INSERT INTO ITEMS (ID, CLASS, CATEGORY, NAME, TAGS, CONTENT, KEY) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, 2, category, scheme_name, tags, content_json, scheme_name),
        )
        con.commit()
    finally:
        con.close()


def export_arcmap_bundle(
    out_dir: Path,
    stem: str,
    dem_arr: np.ndarray,
    mask: np.ndarray,
    meta: dict,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    palette: ReferencePalette,
) -> Tuple[Path, Path, Path]:
    """导出 ArcMap 10.x 双轨零依赖成果：
    1) 非负 8-bit 映射栅格（0..254，255=NoData）+ 同名 Esri 标准 .clr（严格无注释、升序非负整数）
    2) 预着色 3 波段 RGB GeoTIFF（带完整空间参考，LZW 压缩）
    """
    mapped_tif = out_dir / f"{stem}_ArcMap_Mapped8bit.tif"
    mapped_clr = out_dir / f"{stem}_ArcMap_Mapped8bit.clr"
    rgb_tif = out_dir / f"{stem}_ArcMap_Precolored_RGB.tif"

    zs = np.array([s[0] for s in stops], dtype=np.float64)
    us = np.array([s[1] for s in stops], dtype=np.float64)
    u_min, u_max = float(us[0]), float(us[-1])
    u_span = max(u_max - u_min, 1e-9)

    # 将高程非线性映射到色域进度 0..254（最大化 8-bit 色彩细腻度，避免平地断层）
    u_grid = np.interp(dem_arr, zs, us)
    dn = np.clip(np.round((u_grid - u_min) / u_span * 254.0), 0, 254).astype(np.uint8)
    dn[~mask] = 255  # NoData

    # 255 级 LUT（0..254）
    lut_u = np.linspace(u_min, u_max, 255, dtype=np.float64)
    lut_rgb = palette.sample_by_u(lut_u)  # (255, 3) uint8

    # 写 Esri 标准 .clr：严格 ASCII、无注释头、升序非负整数 0..254
    clr_lines = [f"{idx} {int(lut_rgb[idx, 0])} {int(lut_rgb[idx, 1])} {int(lut_rgb[idx, 2])}" for idx in range(255)]
    mapped_clr.write_text("\n".join(clr_lines) + "\n", encoding="ascii")

    # 写 Mapped8bit GeoTIFF（内嵌 ColorTable + 同名 .clr 双保险）
    h, w = dn.shape
    profile_8 = {
        "driver": "GTiff",
        "height": h,
        "width": w,
        "count": 1,
        "dtype": "uint8",
        "crs": meta["crs"],
        "transform": meta["transform"],
        "nodata": 255,
        "compress": "lzw",
        "tiled": True,
    }
    cmap = {idx: (int(lut_rgb[idx, 0]), int(lut_rgb[idx, 1]), int(lut_rgb[idx, 2]), 255) for idx in range(255)}
    cmap[255] = (0, 0, 0, 0)
    with rasterio.open(mapped_tif, "w", **profile_8) as dst:
        dst.write(dn, 1)
        dst.write_colormap(1, cmap)

    # 写预着色 3 波段 RGB GeoTIFF（有效区避开纯 0 以防背景透明误伤，NoData=0）
    rgb = apply_stops_to_dem(dem_arr, stops)
    rgb_safe = np.maximum(rgb, 1).astype(np.uint8)
    rgb_safe[~mask] = 0
    profile_rgb = {
        "driver": "GTiff",
        "height": h,
        "width": w,
        "count": 3,
        "dtype": "uint8",
        "crs": meta["crs"],
        "transform": meta["transform"],
        "nodata": 0,
        "compress": "lzw",
        "tiled": True,
        "photometric": "RGB",
    }
    with rasterio.open(rgb_tif, "w", **profile_rgb) as dst:
        dst.write(np.transpose(rgb_safe, (2, 0, 1)))

    return mapped_tif, mapped_clr, rgb_tif


def export_stops_csv(
    path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
) -> None:
    """导出通用色标对照表（UTF-8 BOM，兼容 Excel 与人工微调）。"""
    z0, z1 = stops[0][0], stops[-1][0]
    span = max(z1 - z0, 1e-9)
    u0, u1 = stops[0][1], stops[-1][1]
    u_span = max(u1 - u0, 1e-9)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["序号", "高程_m", "高程位置_%", "参考色域位置_u", "ArcMap_8bit_DN", "Hex", "R", "G", "B"])
        for i, (z, u, rgb) in enumerate(stops, 1):
            pos_pct = (z - z0) / span * 100.0
            dn = int(round((u - u0) / u_span * 254.0))
            w.writerow([i, f"{z:.2f}", f"{pos_pct:.2f}", f"{u:.4f}", dn, rgb_to_hex(rgb), rgb[0], rgb[1], rgb[2]])


# ---------------------------------------------------------------------------
# 可视化对比图与图例卡生成
# ---------------------------------------------------------------------------

def load_font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
    win_fonts = (Path(windir) / "Fonts") if windir else None
    candidates: List[Path] = []
    if mono:
        if win_fonts:
            candidates.extend([win_fonts / "consola.ttf", win_fonts / "msyh.ttc"])
        candidates.extend([
            Path("/System/Library/Fonts/Menlo.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        ])
    elif bold:
        if win_fonts:
            candidates.extend([win_fonts / "msyhbd.ttc", win_fonts / "simhei.ttf", win_fonts / "msyh.ttc"])
        candidates.extend([
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/STHeiti Medium.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        ])
    else:
        if win_fonts:
            candidates.extend([win_fonts / "msyh.ttc", win_fonts / "simsun.ttc"])
        candidates.extend([
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/STHeiti Light.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        ])
    for fp in candidates:
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size)
            except Exception:
                pass
    return ImageFont.load_default()


def fit_image_box(arr: np.ndarray, box_w: int, box_h: int) -> Image.Image:
    im = Image.fromarray(arr, mode="RGB")
    im.thumbnail((box_w, box_h), Image.Resampling.LANCZOS)
    return im


def render_comparison_sheet(
    out_path: Path,
    title: str,
    profile: TerrainProfile,
    dem_arr: np.ndarray,
    mask: np.ndarray,
    hs: np.ndarray,
    palette: ReferencePalette,
    adaptive_stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
) -> None:
    """生成三栏高清带山影对比图：
    左：固定原始绝对高程色带 | 中：软件默认 Min-Max 线性拉伸 | 右：自适应地形色带
    底部：高程直方图 + 两条色带映射对照 + 诊断指标。
    """
    # 1) 固定绝对高程色带
    rgb_fixed = palette.sample_by_abs_elevation(dem_arr)
    img_fixed = blend_color_with_hillshade(rgb_fixed, hs, mask)

    # 2) 默认线性 Min-Max 拉伸（模拟传统软件直接套全色带拉伸）
    u_lin = (dem_arr - profile.z_min) / max(profile.z_max - profile.z_min, 1e-9)
    rgb_minmax = palette.sample_by_u(u_lin)
    img_minmax = blend_color_with_hillshade(rgb_minmax, hs, mask)

    # 3) 自适应色带
    rgb_adapt = apply_stops_to_dem(dem_arr, adaptive_stops)
    img_adapt = blend_color_with_hillshade(rgb_adapt, hs, mask)

    W, H = 2400, 1280
    BG = (20, 22, 26)
    CARD = (28, 31, 37)
    BORDER = (56, 61, 70)
    FG = (242, 240, 235)
    DIM = (165, 170, 178)
    ACCENT = (224, 168, 102)

    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)
    f_title = load_font(36, bold=True)
    f_sub = load_font(20)
    f_head = load_font(22, bold=True)
    f_small = load_font(16)
    f_mono = load_font(15, mono=True)

    # 顶部标题区
    d.text((48, 28), f"{title} · 地形色带对比评测", font=f_title, fill=FG)
    sub_txt = (
        f"地貌判定：{profile.terrain_label_zh}  |  高程范围：{profile.z_min:.0f} ~ {profile.z_max:.0f} m"
        f"（P5={profile.percentiles['p5']:.0f} / P50={profile.percentiles['p50']:.0f} / P95={profile.percentiles['p95']:.0f} m）"
        f"  |  自适应色域 u=[{profile.u_bot:.2f}, {profile.u_top:.2f}] · α={profile.quantile_weight:.2f} · γ={profile.gamma:.2f}"
    )
    d.text((48, 80), sub_txt, font=f_sub, fill=DIM)

    # 三栏地图对比
    margin_x = 48
    gap = 24
    panel_w = (W - margin_x * 2 - gap * 2) // 3
    panel_y = 124
    panel_h = 680

    panels = [
        ("① 固定绝对高程色带（0–8800 m 原色标）", "换区直套：平原易绿成一片 / 高原易整体发暗", img_fixed, BORDER),
        ("② 软件默认线性 Min-Max 拉伸", "机械铺满全色带：低丘易拉出假雪山 / 盆地层次被压扁", img_minmax, BORDER),
        ("③ 本 Skill 自适应地形色带（推荐）", f"高差裁切 u∈[{profile.u_bot:.2f},{profile.u_top:.2f}] + 混合锚点 α={profile.quantile_weight:.2f} · γ={profile.gamma:.2f}", img_adapt, ACCENT),
    ]

    for idx, (ptitle, psub, arr, bcol) in enumerate(panels):
        px = margin_x + idx * (panel_w + gap)
        d.rounded_rectangle([px, panel_y, px + panel_w, panel_y + panel_h], radius=12, fill=CARD, outline=bcol, width=2)
        d.text((px + 18, panel_y + 14), ptitle, font=f_head, fill=ACCENT if idx == 2 else FG)
        d.text((px + 18, panel_y + 46), psub, font=f_small, fill=DIM)

        im_fit = fit_image_box(arr, panel_w - 28, panel_h - 94)
        ix = px + (panel_w - im_fit.width) // 2
        iy = panel_y + 78 + (panel_h - 94 - im_fit.height) // 2
        canvas.paste(im_fit, (ix, iy))

    # 底部：左半区高程直方图 + 节点分布；右半区三条色带映射对照
    bot_y = 828
    bot_h = 412
    left_w = 1120
    right_x = margin_x + left_w + gap
    right_w = W - margin_x - right_x

    # 左下：高程分布直方图
    d.rounded_rectangle([margin_x, bot_y, margin_x + left_w, bot_y + bot_h], radius=12, fill=CARD, outline=BORDER, width=1)
    d.text((margin_x + 20, bot_y + 14), "目标 DEM 高程直方图与自适应色标落点", font=f_head, fill=FG)

    valid = dem_arr[mask]
    hist_x0, hist_y0 = margin_x + 36, bot_y + 62
    hist_w, hist_h = left_w - 72, 260
    z_a, z_b = profile.z_lo, profile.z_hi
    bins = 120
    counts, edges = np.histogram(np.clip(valid, z_a, z_b), bins=bins, range=(z_a, z_b))
    max_c = max(int(counts.max()), 1)

    for bi in range(bins):
        zc = 0.5 * (edges[bi] + edges[bi + 1])
        col = tuple(int(v) for v in apply_stops_to_dem(np.array([zc]), adaptive_stops)[0])
        bh = int(round((counts[bi] / max_c) * (hist_h - 8)))
        bx0 = hist_x0 + int(round(bi * hist_w / bins))
        bx1 = hist_x0 + int(round((bi + 1) * hist_w / bins)) - 1
        if bh > 0:
            d.rectangle([bx0, hist_y0 + hist_h - bh, max(bx0, bx1), hist_y0 + hist_h], fill=col)

    d.rectangle([hist_x0, hist_y0, hist_x0 + hist_w, hist_y0 + hist_h], outline=BORDER, width=1)
    # 标出自适应用节点刻度
    for zi, _, _ in adaptive_stops[::2]:
        if z_a <= zi <= z_b:
            tx = hist_x0 + int(round((zi - z_a) / max(z_b - z_a, 1e-9) * hist_w))
            d.line([(tx, hist_y0 + hist_h), (tx, hist_y0 + hist_h + 7)], fill=ACCENT, width=1)

    # 智能防重叠标注关键分位点（间距 < 115px 时自动错行到第二行，杜绝文字压叠）
    q_items = [
        ("P0.5", profile.z_lo),
        ("P25", profile.percentiles["p25"]),
        ("P50", profile.percentiles["p50"]),
        ("P75", profile.percentiles["p75"]),
        ("P99.8", profile.z_hi),
    ]
    last_x_row = [-999, -999]
    for q_lab, q_val in q_items:
        tx = hist_x0 + int(round((q_val - z_a) / max(z_b - z_a, 1e-9) * hist_w))
        d.line([(tx, hist_y0), (tx, hist_y0 + hist_h)], fill=(235, 235, 235), width=1)
        txt = f"{q_lab}:{q_val:.0f}m"
        tw = int(d.textlength(txt, font=f_mono))
        lx = max(hist_x0, min(tx - tw // 2, hist_x0 + hist_w - tw))
        if lx - last_x_row[0] >= 12:
            row = 0
        elif lx - last_x_row[1] >= 12:
            row = 1
        else:
            # 极端密集时向右微推到第二行空位
            row = 1
            lx = min(last_x_row[1] + 12, hist_x0 + hist_w - tw)
        ly = hist_y0 + hist_h + (10 if row == 0 else 28)
        d.text((lx, ly), txt, font=f_mono, fill=DIM)
        last_x_row[row] = lx + tw

    d.text((hist_x0, bot_y + 374), f"采样统计像元：{valid.size:,}  |  有效占比：{profile.valid_ratio * 100:.1f}%  |  负高程：{'有' if profile.has_negative else '无'}  |  CRS：{profile.crs}", font=f_small, fill=DIM)

    # 右下：三条色带在目标高程 [z_lo, z_hi] 上的实际色彩映射对照（与上方三幅图 100% 严格一致）
    d.rounded_rectangle([right_x, bot_y, right_x + right_w, bot_y + bot_h], radius=12, fill=CARD, outline=BORDER, width=1)
    d.text((right_x + 20, bot_y + 14), f"目标高程区间 [{z_a:.0f} m → {z_b:.0f} m] 实际色彩映射对照", font=f_head, fill=FG)

    sx0 = right_x + 28
    sw = right_w - 56
    z_line = np.linspace(z_a, z_b, sw, dtype=np.float64)
    u_minmax_line = (z_line - profile.z_min) / max(profile.z_max - profile.z_min, 1e-9)

    bars = [
        ("① 固定原色标（直接查 0–8800 m）", palette.sample_by_abs_elevation(z_line), bot_y + 72),
        ("② 默认线性 Min-Max 拉伸（对应上方中图）", palette.sample_by_u(u_minmax_line), bot_y + 174),
        ("③ 自适应色带（本 Skill 输出）", apply_stops_to_dem(z_line, adaptive_stops), bot_y + 276),
    ]
    for blabel, bar_rgb, by in bars:
        d.text((sx0, by - 24), blabel, font=f_small, fill=ACCENT if blabel.startswith("③") else FG)
        for x in range(sw):
            c = (int(bar_rgb[x, 0]), int(bar_rgb[x, 1]), int(bar_rgb[x, 2]))
            d.line([(sx0 + x, by), (sx0 + x, by + 44)], fill=c)
        d.rectangle([sx0, by, sx0 + sw, by + 44], outline=BORDER, width=1)

    # 统一高程刻度尺
    tick_y = bot_y + 332
    for frac in [0.0, 0.25, 0.5, 0.75, 1.0]:
        zv = z_a + frac * (z_b - z_a)
        tx = sx0 + int(round(frac * sw))
        d.line([(tx, tick_y - 6), (tx, tick_y + 2)], fill=DIM, width=1)
        txt = f"{zv:.0f} m"
        tw = d.textlength(txt, font=f_mono)
        d.text((max(sx0, min(tx - tw / 2, sx0 + sw - tw)), tick_y + 6), txt, font=f_mono, fill=DIM)

    d.text((sx0, bot_y + 368), "交付包同步输出：QGIS (.qml/.txt) · ArcGIS Pro (.lyrx/.stylx) · ArcMap (Mapped8bit+.clr / RGB TIF)", font=f_small, fill=DIM)

    canvas.save(out_path, quality=94)


def render_legend_card(
    out_path: Path,
    title: str,
    profile: TerrainProfile,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    palette_name: str = "赭石岩彩",
) -> None:
    """导出独立色带图例卡（用于制图排版与人工审阅色标）。"""
    W, H = 1200, 320
    BG = (250, 249, 246)
    FG = (32, 34, 38)
    DIM = (110, 114, 120)
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    f_t = load_font(26, bold=True)
    f_s = load_font(16)
    f_m = load_font(15, mono=True)

    d.text((40, 24), f"{title} · 自适应色带图例卡（{profile.terrain_label_zh}）", font=f_t, fill=FG)
    d.text((40, 62), f"高程范围：{profile.z_min:.0f} ~ {profile.z_max:.0f} m  |  参考母版：{palette_name}  |  色域 u=[{profile.u_bot:.2f}, {profile.u_top:.2f}]", font=f_s, fill=DIM)

    x0, y0, sw, sh = 40, 110, W - 80, 74
    z_a, z_b = stops[0][0], stops[-1][0]
    z_line = np.linspace(z_a, z_b, sw, dtype=np.float64)
    bar_rgb = apply_stops_to_dem(z_line, stops)
    for x in range(sw):
        d.line([(x0 + x, y0), (x0 + x, y0 + sh)], fill=(int(bar_rgb[x, 0]), int(bar_rgb[x, 1]), int(bar_rgb[x, 2])))
    d.rectangle([x0, y0, x0 + sw, y0 + sh], outline=(80, 84, 90), width=1)

    for frac in [0.0, 0.16, 0.33, 0.5, 0.67, 0.84, 1.0]:
        zv = z_a + frac * (z_b - z_a)
        tx = x0 + int(round(frac * sw))
        d.line([(tx, y0 + sh), (tx, y0 + sh + 8)], fill=FG, width=1)
        lbl = f"{zv:.0f}m"
        tw = d.textlength(lbl, font=f_m)
        d.text((max(x0, min(tx - tw / 2, x0 + sw - tw)), y0 + sh + 14), lbl, font=f_m, fill=FG)

    # 底部抽样色块芯片
    chips = [stops[i] for i in np.linspace(0, len(stops) - 1, 9, dtype=int)]
    cw = (sw - 8 * 10) / 9
    cy = 232
    for idx, (zv, _, rgb) in enumerate(chips):
        cx = x0 + idx * (cw + 10)
        d.rectangle([cx, cy, cx + cw, cy + 38], fill=rgb, outline=(180, 180, 180))
        d.text((cx, cy + 44), f"{zv:.0f}m {rgb_to_hex(rgb)}", font=load_font(12, mono=True), fill=DIM)

    im.save(out_path)


# ---------------------------------------------------------------------------
# 主执行流程
# ---------------------------------------------------------------------------

def sanitize_stem(raw_name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", raw_name).strip(" .")
    return cleaned or "adaptive_terrain"


def run_pipeline(
    dem_path: Path,
    out_dir: Optional[Path] = None,
    name: Optional[str] = None,
    palette_path: Path = DEFAULT_PALETTE,
    preview_max_size: int = 1600,
    export_max_size: int = 2048,
    n_stops: int = 33,
    u_bot: Optional[float] = None,
    u_top: Optional[float] = None,
    alpha: Optional[float] = None,
    gamma: Optional[float] = None,
    disable_gamut_clip: bool = False,
    band: Optional[int] = None,
) -> dict:
    dem_path = dem_path.resolve()
    palette_path = palette_path.resolve()

    if not dem_path.exists():
        raise FileNotFoundError(f"找不到输入 DEM 文件：{dem_path}")
    if dem_path.is_dir():
        raise ValueError(f"--dem 传入的是文件夹而非 GeoTIFF 文件：{dem_path}")
    if not palette_path.exists():
        raise FileNotFoundError(f"找不到参考色带文件：{palette_path}")

    if name is None:
        name = sanitize_stem(dem_path.stem)
    elif not name.strip() or any(ch in name for ch in r'\/:*?"<>|'):
        raise ValueError(f"--name 包含非法文件名字符或为空：{name!r}")

    if out_dir is None:
        out_dir = (dem_path.parent / f"{name}_自适应色带").resolve()
    else:
        out_dir = out_dir.resolve()

    if n_stops < 5 or n_stops > 256:
        raise ValueError(f"--stops 须在 5..256 之间，当前值：{n_stops}")
    if gamma is not None and not (0.3 <= gamma <= 3.0):
        raise ValueError(f"--gamma 须在 0.3..3.0 之间（1.0 为中性），当前值：{gamma}")

    out_dir.mkdir(parents=True, exist_ok=True)
    palette = ReferencePalette.from_file(palette_path)

    # 1. 单次磁盘读取最高需求分辨率，预览图在内存中极速降采样
    read_size = 0 if export_max_size == 0 else max(preview_max_size, export_max_size)
    dem_exp, mask_exp, meta_exp = read_dem_sampled(dem_path, max_size=read_size, band=band)
    dem_prev, mask_prev, meta_prev = downsample_in_memory(dem_exp, mask_exp, meta_exp, preview_max_size)

    valid = dem_prev[mask_prev]
    if valid.size < 16:
        raise ValueError(f"DEM 有效像元过少（仅 {valid.size} 个），请检查 NoData 设置或输入文件是否损坏。")
    if float(np.max(valid)) <= float(np.min(valid)) + 1e-9:
        raise ValueError(f"DEM 有效高程完全相同（恒为 {float(np.min(valid)):.2f}），无法生成连续渐变地形色带。")

    warnings: List[str] = []
    if meta_prev["dtype"] == "uint8":
        warnings.append(
            "输入栅格为 8-bit 无符号整数（0–255），疑似灰度预览图、掩膜或分类图，而非真实海拔 DEM；请核对输入文件。"
        )
    if float(np.max(valid)) > 9000.0:
        warnings.append(
            f"检测到最高值 {float(np.max(valid)):.1f} 超过地球陆地极限（~8849 m）："
            "该文件可能是 0–65535 拉伸过的 16 位高度图/Blender 位移图或非米制单位，建议先还原真实海拔米，或使用 --no-gamut-clip。"
        )
    if float(np.min(valid)) <= -9000.0:
        warnings.append(
            f"检测到异常极低值 {float(np.min(valid)):.1f}：疑似背景填充值（如 -9999 / -32768）未在文件中声明为 NoData，"
            "请先在 GIS 软件中正确定义 NoData 后重跑。"
        )
    elif float(np.min(valid)) < -500.0:
        warnings.append(
            f"检测到最低值 {float(np.min(valid)):.1f} m 低于 -500 m：疑似包含海洋测深，"
            "当前 MVP 默认按陆地单色带处理；如需海陆分色，请先用陆地掩膜裁剪。"
        )
    if meta_prev["crs_str"] == "UNKNOWN":
        warnings.append("输入 DEM 缺少坐标系（CRS）定义，导出的 ArcMap GeoTIFF 将不含空间参考，请先在 GIS 中定义投影。")

    valid_ratio = float(valid.size) / float(dem_prev.size)
    t_class, t_label, u_b, u_t, alpha_v, z_lo, z_hi, pcts, gamma_auto = classify_and_plan_gamut(
        valid,
        u_bot_override=u_bot,
        u_top_override=u_top,
        alpha_override=alpha,
        disable_gamut_clip=disable_gamut_clip,
    )
    gamma_v = float(gamma) if gamma is not None else gamma_auto

    profile = TerrainProfile(
        dem_path=str(dem_path),
        width=meta_prev["width"],
        height=meta_prev["height"],
        crs=meta_prev["crs_str"],
        dtype=meta_prev["dtype"],
        nodata=meta_prev["nodata"],
        valid_ratio=valid_ratio,
        z_min=float(np.min(valid)),
        z_max=float(np.max(valid)),
        z_mean=float(np.mean(valid)),
        z_std=float(np.std(valid)),
        percentiles=pcts,
        has_negative=bool(np.min(valid) < 0.0),
        terrain_class=t_class,
        terrain_label_zh=t_label,
        u_bot=u_b,
        u_top=u_t,
        quantile_weight=alpha_v,
        gamma=gamma_v,
        z_lo=z_lo,
        z_hi=z_hi,
    )

    # 2. 构建自适应色标
    stops = build_adaptive_stops(
        valid=valid,
        palette=palette,
        z_min=profile.z_min,
        z_max=profile.z_max,
        z_lo=z_lo,
        z_hi=z_hi,
        u_bot=u_b,
        u_top=u_t,
        alpha=alpha_v,
        n_stops=n_stops,
        gamma=gamma_v,
    )

    stem = name
    # 3. 导出三软件交付文件
    qml_path = out_dir / f"{stem}_QGIS.qml"
    qgis_txt_path = out_dir / f"{stem}_QGIS_ColorTable.txt"
    lyrx_path = out_dir / f"{stem}_ArcGISPro.lyrx"
    stylx_path = out_dir / f"{stem}_ArcGISPro.stylx"
    csv_path = out_dir / f"{stem}_色标对照表.csv"

    pal_short = palette.name.split("（")[0].strip()
    export_qgis_qml(qml_path, stops, f"{stem}_自适应_{pal_short}")
    export_qgis_txt(qgis_txt_path, stops, f"{stem}_自适应_{pal_short}")
    export_arcgis_pro_lyrx(lyrx_path, dem_path, stops, profile, f"{stem}_自适应地形")
    export_arcgis_pro_stylx(stylx_path, stops, f"{stem}_自适应_{pal_short}")
    export_stops_csv(csv_path, stops)

    mapped_tif, mapped_clr, rgb_tif = export_arcmap_bundle(
        out_dir, stem, dem_exp, mask_exp, meta_exp, stops, palette
    )

    # 4. 生成对比预览图与图例卡
    hs = compute_hillshade(dem_prev, mask_prev, meta_prev["transform"], meta_prev["crs_str"])
    comp_png = out_dir / f"{stem}_固定vs自适应对比图.png"
    legend_png = out_dir / f"{stem}_色带图例卡.png"
    render_comparison_sheet(comp_png, name, profile, dem_prev, mask_prev, hs, palette, stops)
    render_legend_card(legend_png, name, profile, stops, palette_name=pal_short)

    # 5. 保存完整元数据报告
    report = {
        "name": name,
        "palette_id": palette.id,
        "palette_name": palette.name,
        "warnings": warnings,
        "params": {
            "preview_max_size": preview_max_size,
            "export_max_size": export_max_size,
            "n_stops": n_stops,
            "u_bot": u_b,
            "u_top": u_t,
            "alpha": alpha_v,
            "gamma": gamma_v,
            "disable_gamut_clip": disable_gamut_clip,
        },
        "terrain_profile": asdict(profile),
        "stops_count": len(stops),
        "stops_summary": [
            {"elevation_m": round(z, 2), "u": round(u, 4), "hex": rgb_to_hex(rgb), "rgb": list(rgb)}
            for z, u, rgb in stops
        ],
        "outputs": {
            "comparison_png": str(comp_png),
            "legend_png": str(legend_png),
            "qgis_qml": str(qml_path),
            "qgis_txt": str(qgis_txt_path),
            "arcgis_pro_lyrx": str(lyrx_path),
            "arcgis_pro_stylx": str(stylx_path),
            "arcmap_mapped_tif": str(mapped_tif),
            "arcmap_clr": str(mapped_clr),
            "arcmap_precolored_rgb_tif": str(rgb_tif),
            "stops_csv": str(csv_path),
        },
    }
    report_path = out_dir / f"{stem}_元数据报告.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="自适应地形色带生成器（零 GIS 软件依赖，一键导出 QGIS / ArcGIS Pro / ArcMap 交付包）"
    )
    p.add_argument("--dem", required=True, help="输入单波段陆地高程 DEM 路径（GeoTIFF）")
    p.add_argument("--out", default=None, help="输出目录（可选；默认在 DEM 同级建 <名称>_自适应色带/）")
    p.add_argument("--name", default=None, help="成果名称前缀（可选；默认取 DEM 文件名）")
    p.add_argument("--palette", default=str(DEFAULT_PALETTE), help="参考色带 JSON 路径（默认：赭石岩彩）")
    p.add_argument("--band", type=int, default=None, help="强制读取指定波段号（仅多波段特殊数据使用）")
    p.add_argument("--preview-max-size", type=int, default=1600, help="对比预览图最大边长像元（默认 1600）")
    p.add_argument("--export-max-size", type=int, default=2048, help="ArcMap 辅助底图最大边长（默认 2048；填 0 输出原图全分辨率）")
    p.add_argument("--stops", type=int, default=33, help="色标节点数（默认 33，范围 5..256）")
    p.add_argument("--u-bot", type=float, default=None, help="色带起步颜色位置 [0.0..0.95]（0=绿，0.2=干黄；高原想少绿可调大）")
    p.add_argument("--u-top", type=float, default=None, help="色带封顶颜色位置 [0.05..1.0]（0.45=浅赭无雪，0.98=雪峰白；防低丘假雪可调小）")
    p.add_argument("--alpha", type=float, default=None, help="低地/主体展开强度 [0..1]（越大越按面积拉层次，默认按地貌自动 0.46–0.68）")
    p.add_argument("--gamma", type=float, default=None, help="亮暗重心微调 [0.3..3.0]（>1 压低雪线防高原泛白，<1 提亮展开低地）")
    p.add_argument("--no-gamut-clip", action="store_true", help="关闭地貌高差封顶（把整条色带从头到尾铺满当前栅格）")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        report = run_pipeline(
            dem_path=Path(args.dem),
            out_dir=Path(args.out) if args.out else None,
            name=args.name,
            palette_path=Path(args.palette),
            preview_max_size=args.preview_max_size,
            export_max_size=args.export_max_size,
            n_stops=args.stops,
            u_bot=args.u_bot,
            u_top=args.u_top,
            alpha=args.alpha,
            gamma=args.gamma,
            disable_gamut_clip=args.no_gamut_clip,
            band=args.band,
        )
    except Exception as exc:
        print(f"[ERROR] 执行失败：{exc}", file=sys.stderr)
        return 1

    tp = report["terrain_profile"]
    outs = report["outputs"]
    out_root = Path(outs["comparison_png"]).parent
    print(f"[OK] {report['name']} 生成完成")
    print(f"  地貌判定: {tp['terrain_label_zh']} ({tp['terrain_class']})")
    print(f"  高程范围: {tp['z_min']:.1f} ~ {tp['z_max']:.1f} m (P5={tp['percentiles']['p5']:.0f}, P50={tp['percentiles']['p50']:.0f}, P95={tp['percentiles']['p95']:.0f})")
    print(f"  自适应参数: u=[{tp['u_bot']:.2f}, {tp['u_top']:.2f}], alpha={tp['quantile_weight']:.2f}, gamma={tp['gamma']:.2f}, stops={report['stops_count']}")
    print(f"  输出目录: {out_root}")
    print(f"  ① 先看对比图: {Path(outs['comparison_png']).name}")
    print(f"  ② QGIS 导入: {Path(outs['qgis_qml']).name}（或 {Path(outs['qgis_txt']).name}）")
    print(f"  ③ ArcGIS Pro: {Path(outs['arcgis_pro_lyrx']).name}（或样式库 {Path(outs['arcgis_pro_stylx']).name}）")
    print(f"  ④ ArcMap 显示: {Path(outs['arcmap_mapped_tif']).name} + 同名 .clr（或底图 {Path(outs['arcmap_precolored_rgb_tif']).name}）")
    for w in report.get("warnings", []):
        print(f"  [WARN] {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
