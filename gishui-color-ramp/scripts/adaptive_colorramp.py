# -*- coding: utf-8 -*-
"""GIS荟地形调色带 · 核心引擎与多软件导出器（Tier 2 · 零 GIS 软件依赖）。

功能：
1. 双栅格后端自动适配（rasterio 优先，自动回退 osgeo.gdal），支持超大 GeoTIFF 与负高程。
2. 内置 6 套精选参考地形色带（默认「赭石岩彩」，含 ArcGIS Pro / QGIS 经典高程风格）。
3. 基于地貌高差色域裁切 + 极峰尾段平滑过渡 + 混合分位/线性锚点 + 线性光插值生成自适应色带。
4. 生成「固定原色标 vs 默认线性拉伸 vs 自适应色带」带山影对比图与色带图例卡。
5. 按 --software 按需导出交付包，并自动在输出目录生成仅含所选软件步骤的专属「使用说明.md」：
   - qgis      : .qml（XML 样式）+ .txt（QGIS 伪彩色色表）
   - arcgispro : .lyrx（CIM JSON 图层文件）
   - arcmap    : 非负 8-bit 映射栅格 .tif + Esri 标准 .clr + 预着色 RGB GeoTIFF
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

_MISSING_PKGS: List[str] = []
try:
    import numpy as np
except ImportError:
    _MISSING_PKGS.append("numpy")
try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    _MISSING_PKGS.append("pillow")

_RASTER_BACKEND = "none"
try:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import RasterioIOError
    from rasterio.transform import Affine
    _RASTER_BACKEND = "rasterio"
except Exception:
    try:
        from osgeo import gdal, osr  # type: ignore
        gdal.UseExceptions()
        _RASTER_BACKEND = "gdal"
    except Exception:
        _MISSING_PKGS.append("rasterio")

if _MISSING_PKGS:
    pkgs = " ".join(_MISSING_PKGS)
    print(
        f"[ERROR] 缺少必需 Python 依赖包：{pkgs}\n"
        f"  请优先使用中国大陆镜像安装（推荐清华镜像）：\n"
        f"    python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary :all: {pkgs}\n"
        f"  或运行一键国内镜像引导脚本（自动按清华 -> 阿里 -> 中科大兜底）：\n"
        f"    python -X utf8 scripts/setup_env.py --install --venv .venv\n"
        f"  提示：若电脑已安装 QGIS 或 ArcGIS Pro，直接用软件自带 Python 运行可零下载自动启用 GDAL 后端。",
        file=sys.stderr,
    )
    raise SystemExit(1)


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PALETTES_DIR = SKILL_ROOT / "references" / "palettes"
DEFAULT_PALETTE_ID = "terracotta_ochre"
VALID_SOFTWARES = ("qgis", "arcgispro", "arcmap")


# ---------------------------------------------------------------------------
# 色彩空间工具（sRGB <-> Linear RGB）
# ---------------------------------------------------------------------------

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
# 内置与自定义参考色带加载
# ---------------------------------------------------------------------------

def list_builtin_palettes() -> List[dict]:
    items = []
    if PALETTES_DIR.exists():
        for p in sorted(PALETTES_DIR.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                items.append(
                    {
                        "id": data.get("id", p.stem),
                        "name": data.get("name", p.stem),
                        "has_snow_cap": bool(data.get("has_snow_cap", True)),
                        "source_note": data.get("source_note", ""),
                        "path": str(p),
                    }
                )
            except Exception:
                continue
    # 默认赭石岩彩排第一
    items.sort(key=lambda x: (0 if x["id"] == DEFAULT_PALETTE_ID else 1, x["id"]))
    return items


def resolve_palette_path(palette_arg: str) -> Path:
    """支持传入内置色带简称（如 esri_elevation_4）或自定义 JSON 路径。"""
    cand_builtin = PALETTES_DIR / f"{palette_arg}.json"
    if cand_builtin.exists():
        return cand_builtin.resolve()
    cand_file = Path(palette_arg)
    if cand_file.exists():
        return cand_file.resolve()
    avail = ", ".join(p["id"] for p in list_builtin_palettes())
    raise FileNotFoundError(
        f"找不到参考色带：{palette_arg}\n"
        f"  可用内置色带简称：{avail}\n"
        f"  或传入自定义色带 JSON 文件路径（运行 --list-palettes 查看详细风格说明）。"
    )


class ReferencePalette:
    """参考色带：支持按原始绝对高程采样，以及按艺术进度 u in [0, 1] 采样。"""

    def __init__(self, data: dict):
        self.id: str = data.get("id", "custom_palette")
        self.name: str = data.get("name", "自定义参考色带")
        self.has_snow_cap: bool = bool(data.get("has_snow_cap", True))
        raw = [(float(z), tuple(int(v) for v in rgb[:3])) for z, rgb in data["land_m_rgb"]]
        raw.sort(key=lambda item: item[0])
        self.raw_stops: List[Tuple[float, Tuple[int, int, int]]] = raw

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
        u = np.clip(np.asarray(u_vals, dtype=np.float64), 0.0, 1.0)
        flat = u.ravel()
        out_lin = np.empty((flat.size, 3), dtype=np.float64)
        for ch in range(3):
            out_lin[:, ch] = np.interp(flat, self.core_u, self.core_lin[:, ch])
        rgb = lin_to_srgb_arr(out_lin)
        return rgb.reshape(u.shape + (3,))

    def sample_by_abs_elevation(self, z_vals: np.ndarray) -> np.ndarray:
        z = np.asarray(z_vals, dtype=np.float64)
        flat = z.ravel()
        out_lin = np.empty((flat.size, 3), dtype=np.float64)
        for ch in range(3):
            out_lin[:, ch] = np.interp(flat, self.raw_z, self.raw_lin[:, ch])
        rgb = lin_to_srgb_arr(out_lin)
        return rgb.reshape(z.shape + (3,))


# ---------------------------------------------------------------------------
# 双后端 GeoTIFF 读写（rasterio 优先，自动回退 osgeo.gdal）
# ---------------------------------------------------------------------------

@dataclass
class GeoTransformSimple:
    """统一仿射参数（兼容 rasterio Affine 与 GDAL GeoTransform）。"""
    c: float  # origin x (top-left)
    a: float  # pixel width (+dx)
    b: float  # row rotation
    f: float  # origin y (top-left)
    d: float  # col rotation
    e: float  # pixel height (-dy)

    def scaled(self, sx: float, sy: float) -> "GeoTransformSimple":
        return GeoTransformSimple(self.c, self.a * sx, self.b * sy, self.f, self.d * sx, self.e * sy)

    def to_gdal_tuple(self) -> Tuple[float, float, float, float, float, float]:
        return (self.c, self.a, self.b, self.f, self.d, self.e)

    def to_rasterio_affine(self):
        return Affine(self.a, self.b, self.c, self.d, self.e, self.f)


def _read_dem_rasterio(dem_path: Path, max_size: int, band: Optional[int]) -> Tuple[np.ndarray, np.ndarray, dict]:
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
        scale = 1.0 if (max_size <= 0 or max(w, h) <= max_size) else (max_size / float(max(w, h)))
        out_w = max(2, int(round(w * scale)))
        out_h = max(2, int(round(h * scale)))

        arr = src.read(read_band, out_shape=(out_h, out_w), resampling=Resampling.nearest).astype(np.float64)
        mask = np.isfinite(arr)
        nd = src.nodata
        if nd is not None and not (isinstance(nd, float) and math.isnan(nd)):
            mask &= (arr != float(nd))

        try:
            flags = set(src.mask_flag_enums[read_band - 1])
            if any(f.name in ("per_dataset", "alpha") for f in flags):
                dmask = src.read_masks(read_band, out_shape=(out_h, out_w), resampling=Resampling.nearest)
                if dmask is not None and np.any(dmask > 0):
                    mask &= (dmask > 0)
        except Exception:
            pass

        tf0 = src.transform
        gt = GeoTransformSimple(tf0.c, tf0.a, tf0.b, tf0.f, tf0.d, tf0.e).scaled(w / float(out_w), h / float(out_h))
        crs_wkt = src.crs.to_wkt() if src.crs else ""
        crs_str = src.crs.to_string() if src.crs else "UNKNOWN"
        meta = {
            "backend": "rasterio",
            "width": w,
            "height": h,
            "out_width": out_w,
            "out_height": out_h,
            "band_count": src.count,
            "crs_obj": src.crs,
            "crs_wkt": crs_wkt,
            "crs_str": crs_str,
            "dtype": str(src.dtypes[read_band - 1]),
            "nodata": None if (nd is None or (isinstance(nd, float) and math.isnan(nd))) else float(nd),
            "gt": gt,
        }
    return arr, mask, meta


def _read_dem_gdal(dem_path: Path, max_size: int, band: Optional[int]) -> Tuple[np.ndarray, np.ndarray, dict]:
    try:
        ds = gdal.Open(str(dem_path), gdal.GA_ReadOnly)
    except Exception as e:
        raise RuntimeError(
            f"无法打开栅格文件：{dem_path}\n"
            f"  可能原因：文件并非有效 GeoTIFF/栅格格式、文件损坏，或正被 QGIS/ArcGIS 独占锁定。\n"
            f"  底层详情：{e}"
        ) from e
    if ds is None:
        raise RuntimeError(f"无法打开栅格文件：{dem_path}")

    try:
        bcount = ds.RasterCount
        if bcount >= 3 and band is None:
            dt_name = gdal.GetDataTypeName(ds.GetRasterBand(1).DataType)
            raise ValueError(
                f"检测到输入文件包含 {bcount} 个波段（数据类型 {dt_name}），疑似彩色卫星影像/正射底图而非单波段高程 DEM。\n"
                "  请确认传入的是高程 DEM（.tif）；如确需强制读取某波段，请显式加参数 --band 1。"
            )
        read_band = 1 if band is None else int(band)
        if read_band < 1 or read_band > bcount:
            raise ValueError(f"--band {read_band} 超出栅格波段范围（该文件共有 {bcount} 个波段）。")

        w, h = ds.RasterXSize, ds.RasterYSize
        scale = 1.0 if (max_size <= 0 or max(w, h) <= max_size) else (max_size / float(max(w, h)))
        out_w = max(2, int(round(w * scale)))
        out_h = max(2, int(round(h * scale)))

        rb = ds.GetRasterBand(read_band)
        arr = rb.ReadAsArray(0, 0, w, h, buf_xsize=out_w, buf_ysize=out_h, resample_alg=gdal.GRA_NearestNeighbour).astype(np.float64)
        mask = np.isfinite(arr)
        nd = rb.GetNoDataValue()
        if nd is not None and not (isinstance(nd, float) and math.isnan(nd)):
            mask &= (arr != float(nd))

        # 若带独立掩膜波段则叠加
        mflags = rb.GetMaskFlags()
        if (mflags & gdal.GMF_PER_DATASET) or (mflags & gdal.GMF_ALPHA):
            mb = rb.GetMaskBand()
            dmask = mb.ReadAsArray(0, 0, w, h, buf_xsize=out_w, buf_ysize=out_h, resample_alg=gdal.GRA_NearestNeighbour)
            if dmask is not None and np.any(dmask > 0):
                mask &= (dmask > 0)

        g0 = ds.GetGeoTransform()
        gt = GeoTransformSimple(g0[0], g0[1], g0[2], g0[3], g0[4], g0[5]).scaled(w / float(out_w), h / float(out_h))
        crs_wkt = ds.GetProjection() or ""
        crs_str = "UNKNOWN"
        if crs_wkt:
            srs = osr.SpatialReference()
            srs.ImportFromWkt(crs_wkt)
            auth = srs.GetAuthorityName(None)
            code = srs.GetAuthorityCode(None)
            crs_str = f"{auth}:{code}" if (auth and code) else (srs.GetName() or "CUSTOM_CRS")

        dtype_map = {
            "Byte": "uint8", "UInt16": "uint16", "Int16": "int16",
            "UInt32": "uint32", "Int32": "int32", "Float32": "float32", "Float64": "float64",
        }
        dt_raw = gdal.GetDataTypeName(rb.DataType)
        meta = {
            "backend": "gdal",
            "width": w,
            "height": h,
            "out_width": out_w,
            "out_height": out_h,
            "band_count": bcount,
            "crs_obj": None,
            "crs_wkt": crs_wkt,
            "crs_str": crs_str,
            "dtype": dtype_map.get(dt_raw, dt_raw.lower()),
            "nodata": None if (nd is None or (isinstance(nd, float) and math.isnan(nd))) else float(nd),
            "gt": gt,
        }
    finally:
        ds = None
    return arr, mask, meta


def read_dem_sampled(
    dem_path: Path,
    max_size: int = 1600,
    band: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray, dict]:
    if _RASTER_BACKEND == "rasterio":
        return _read_dem_rasterio(dem_path, max_size, band)
    return _read_dem_gdal(dem_path, max_size, band)


def write_arcmap_geotiffs(
    mapped_tif: Path,
    rgb_tif: Path,
    dn: np.ndarray,
    rgb_safe: np.ndarray,
    lut_rgb: np.ndarray,
    meta: dict,
) -> None:
    """按当前可用栅格后端写出 Mapped8bit（含内嵌 ColorTable）与 Precolored RGB GeoTIFF。"""
    h, w = dn.shape
    gt: GeoTransformSimple = meta["gt"]

    if _RASTER_BACKEND == "rasterio":
        tf = gt.to_rasterio_affine()
        profile_8 = {
            "driver": "GTiff",
            "height": h,
            "width": w,
            "count": 1,
            "dtype": "uint8",
            "crs": meta["crs_obj"],
            "transform": tf,
            "nodata": 255,
            "compress": "lzw",
            "tiled": True,
        }
        cmap = {idx: (int(lut_rgb[idx, 0]), int(lut_rgb[idx, 1]), int(lut_rgb[idx, 2]), 255) for idx in range(255)}
        cmap[255] = (0, 0, 0, 0)
        try:
            with rasterio.open(mapped_tif, "w", **profile_8) as dst:
                dst.write(dn, 1)
                dst.write_colormap(1, cmap)
        except Exception as e:
            raise RuntimeError(
                f"无法写入 {mapped_tif.name}（文件可能正被 QGIS / ArcGIS Pro / ArcMap 占用）：请先在软件中移除该图层，或换一个新的 --out 目录。\n  底层详情：{e}"
            ) from e

        profile_rgb = {
            "driver": "GTiff",
            "height": h,
            "width": w,
            "count": 3,
            "dtype": "uint8",
            "crs": meta["crs_obj"],
            "transform": tf,
            "nodata": 0,
            "compress": "lzw",
            "tiled": True,
            "photometric": "RGB",
        }
        try:
            with rasterio.open(rgb_tif, "w", **profile_rgb) as dst:
                dst.write(np.transpose(rgb_safe, (2, 0, 1)))
        except Exception as e:
            raise RuntimeError(
                f"无法写入 {rgb_tif.name}（文件可能正被 QGIS / ArcGIS Pro / ArcMap 占用）：请先在软件中移除该图层，或换一个新的 --out 目录。\n  底层详情：{e}"
            ) from e
    else:
        drv = gdal.GetDriverByName("GTiff")
        ds8 = drv.Create(str(mapped_tif), w, h, 1, gdal.GDT_Byte, options=["COMPRESS=LZW", "TILED=YES"])
        ds8.SetGeoTransform(gt.to_gdal_tuple())
        if meta["crs_wkt"]:
            ds8.SetProjection(meta["crs_wkt"])
        b1 = ds8.GetRasterBand(1)
        b1.SetNoDataValue(255)
        ct = gdal.ColorTable()
        for idx in range(255):
            ct.SetColorEntry(idx, (int(lut_rgb[idx, 0]), int(lut_rgb[idx, 1]), int(lut_rgb[idx, 2]), 255))
        ct.SetColorEntry(255, (0, 0, 0, 0))
        b1.SetRasterColorTable(ct)
        b1.SetRasterColorInterpretation(gdal.GCI_PaletteIndex)
        b1.WriteArray(dn)
        ds8.FlushCache()
        ds8 = None

        ds3 = drv.Create(str(rgb_tif), w, h, 3, gdal.GDT_Byte, options=["COMPRESS=LZW", "TILED=YES", "PHOTOMETRIC=RGB"])
        ds3.SetGeoTransform(gt.to_gdal_tuple())
        if meta["crs_wkt"]:
            ds3.SetProjection(meta["crs_wkt"])
        for ch in range(3):
            rb = ds3.GetRasterBand(ch + 1)
            rb.SetNoDataValue(0)
            rb.WriteArray(rgb_safe[:, :, ch])
        ds3.FlushCache()
        ds3 = None


def downsample_in_memory(
    arr: np.ndarray,
    mask: np.ndarray,
    meta: dict,
    max_size: int,
) -> Tuple[np.ndarray, np.ndarray, dict]:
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
    new_meta["gt"] = meta["gt"].scaled(w / float(out_w), h / float(out_h))
    return sub_arr, sub_mask, new_meta


# ---------------------------------------------------------------------------
# 地貌分类与自适应色带计算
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


def classify_and_plan_gamut(
    valid: np.ndarray,
    has_snow_cap: bool = True,
    u_bot_override: Optional[float] = None,
    u_top_override: Optional[float] = None,
    alpha_override: Optional[float] = None,
    disable_gamut_clip: bool = False,
) -> Tuple[str, str, float, float, float, float, float, Dict[str, float], float]:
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
    p25, p50, p95 = pcts["p25"], pcts["p50"], pcts["p95"]

    gamma_auto = 1.0
    if disable_gamut_clip:
        t_class, t_label = "custom_full", "自定义全色域模式"
        u_bot, u_top, alpha = 0.0, 1.0, 0.55
    elif z_hi < 1800.0 and relief < 1600.0:
        t_class, t_label = "plain_low_hills", "平原与低山丘陵"
        u_bot = 0.0
        if has_snow_cap:
            peak_ref = max(z_hi, min(z_max, 1800.0) * 0.75)
            u_top = float(np.clip(0.30 + (peak_ref / 1800.0) * 0.24, 0.32, 0.54))
        else:
            # 无雪封顶色带（如 qgis_dem_screen）可安全舒展至 0.85–0.96
            u_top = float(np.clip(0.76 + (z_hi / 1800.0) * 0.20, 0.78, 0.96))
        skew_ratio = (p95 - p50) / max(relief, 1.0)
        alpha = 0.68 if skew_ratio < 0.45 else 0.56
        gamma_auto = 0.96
    elif z_lo >= 1200.0 or p25 >= 2200.0:
        t_class, t_label = "high_plateau", "高基座高原"
        u_bot = float(np.clip(0.14 + ((max(z_lo, 1200.0) - 1200.0) / 3000.0) * 0.08, 0.14, 0.22))
        u_top = float(np.clip(0.76 + ((z_max - 4500.0) / 2200.0) * 0.22, 0.74, 0.98)) if has_snow_cap else 0.98
        alpha = 0.50
        gamma_auto = 1.14 if has_snow_cap else 1.02
    elif z_lo < 1200.0 and relief >= 2400.0:
        t_class, t_label = "basin_high_mountain", "盆地与高山大高差地形"
        u_bot = 0.0
        u_top = float(np.clip(0.84 + ((z_max - 5000.0) / 2200.0) * 0.15, 0.84, 0.99)) if has_snow_cap else 0.99
        alpha = 0.46
        gamma_auto = 1.12 if has_snow_cap else 1.0
    else:
        t_class, t_label = "mid_mountain", "中山与丘陵地形"
        u_bot = 0.0 if z_lo < 600.0 else float(np.clip((z_lo - 600.0) / 4000.0 * 0.14, 0.0, 0.14))
        u_top = float(np.clip(0.52 + ((z_max - 1800.0) / 4500.0) * 0.42, 0.52, 0.96)) if has_snow_cap else 0.96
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
    span = max(z_hi - z_lo, 1.0)
    min_eps = span * 1e-4
    has_high_tail = (z_max > z_hi + span * 0.06)
    has_low_tail = (z_min < z_lo - span * 0.04)

    u_main_bot = u_bot + (0.03 * (u_top - u_bot) if has_low_tail else 0.0)
    tail_share = 0.0
    if has_high_tail:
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
    gt: GeoTransformSimple,
    crs_str: str,
    z_factor_boost: float = 1.6,
) -> np.ndarray:
    dx = abs(gt.a)
    dy = abs(gt.e)
    is_deg = ("4326" in crs_str) or ("4490" in crs_str) or (dx < 0.5 and dy < 0.5)
    if is_deg:
        center_lat = gt.f + gt.e * (dem.shape[0] / 2.0)
        lat_rad = math.radians(max(-80.0, min(80.0, center_lat)))
        dx_m = max(1.0, dx * 111320.0 * math.cos(lat_rad))
        dy_m = max(1.0, dy * 110540.0)
    else:
        dx_m = max(1.0, dx)
        dy_m = max(1.0, dy)

    med = float(np.median(dem[mask])) if np.any(mask) else 0.0
    filled = np.where(mask, dem, med)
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
        return np.clip(np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect), 0.0, 1.0)

    hs = 0.60 * _shade(315.0, 42.0) + 0.22 * _shade(225.0, 58.0) + 0.18 * _shade(350.0, 68.0)
    return np.clip(0.38 + 0.72 * hs, 0.28, 1.08)


def blend_color_with_hillshade(rgb: np.ndarray, hs: np.ndarray, mask: np.ndarray, bg=(26, 28, 32)) -> np.ndarray:
    out = np.clip(rgb.astype(np.float64) * hs[..., None], 0, 255).astype(np.uint8)
    out[~mask] = bg
    return out


# ---------------------------------------------------------------------------
# 三软件导出器（QGIS .qml/.txt | ArcGIS Pro .lyrx | ArcMap Mapped8bit+.clr & RGB）
# ---------------------------------------------------------------------------

def export_qgis_qml(
    path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    ramp_name: str,
) -> None:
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
    ET.SubElement(mm, "limits").text = "None"
    ET.SubElement(mm, "extent").text = "WholeRaster"
    ET.SubElement(mm, "statAccuracy").text = "Exact"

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

    cr = ET.SubElement(cr_shader, "colorramp", {"type": "gradient", "name": ramp_name})
    opt = ET.SubElement(cr, "Option", {"type": "Map"})
    c_start, c_end = stops[0][2], stops[-1][2]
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

    for z, _, rgb in stops:
        ET.SubElement(
            cr_shader,
            "item",
            {"alpha": "255", "value": f"{z:.4f}", "label": f"{z:.0f} m", "color": rgb_to_hex(rgb)},
        )

    ET.SubElement(pipe, "brightnesscontrast", {"brightness": "0", "contrast": "0", "gamma": "1"})
    ET.SubElement(pipe, "huesaturation", {"saturation": "0", "colorizeOn": "0", "grayscaleMode": "0"})
    ET.SubElement(pipe, "rasterresampler", {"maxOversampling": "2"})
    ET.SubElement(qgis_el, "blendMode").text = "0"

    ET.indent(qgis_el, space="  ")
    content = "<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>\n" + ET.tostring(qgis_el, encoding="unicode") + "\n"
    path.write_text(content, encoding="utf-8")


def export_qgis_txt(
    path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    ramp_name: str,
) -> None:
    lines = [f"# QGIS Color Map Export - {ramp_name}", "INTERPOLATION:INTERPOLATED"]
    for z, _, rgb in stops:
        lines.append(f"{z:.4f},{rgb[0]},{rgb[1]},{rgb[2]},255,{z:.0f} m")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_cim_multipart_color_ramp(
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
) -> dict:
    z0, z1 = stops[0][0], stops[-1][0]
    span = max(z1 - z0, 1e-9)
    ramps = []
    weights = []
    for (za, _, ca), (zb, _, cb) in zip(stops[:-1], stops[1:]):
        weights.append(max(1e-9, (zb - za) / span))
        ramps.append(
            {
                "type": "CIMLinearContinuousColorRamp",
                "colorSpace": {"type": "CIMICCColorSpace", "url": "Default RGB"},
                "fromColor": {"type": "CIMRGBColor", "values": [int(ca[0]), int(ca[1]), int(ca[2]), 100]},
                "toColor": {"type": "CIMRGBColor", "values": [int(cb[0]), int(cb[1]), int(cb[2]), 100]},
            }
        )
    w_sum = sum(weights)
    return {
        "type": "CIMMultipartColorRamp",
        "colorSpace": {"type": "CIMICCColorSpace", "url": "Default RGB"},
        "colorRamps": ramps,
        "weights": [w / w_sum for w in weights],
    }


def export_arcgis_pro_lyrx(
    path: Path,
    dem_path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    profile: TerrainProfile,
    layer_name: str,
) -> None:
    z_start, z_end = stops[0][0], stops[-1][0]
    z_mid = (z_start + z_end) / 2.0
    uri = f"CIMPATH=Map/{uuid.uuid4().hex}.json"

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
                "description": f"{layer_name}（GIS荟地形调色带）",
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
                    "noDataColor": {"type": "CIMRGBColor", "values": [255, 255, 255, 0]},
                    "backgroundColor": {"type": "CIMRGBColor", "values": [255, 255, 255, 0]},
                    "colorRamp": build_cim_multipart_color_ramp(stops),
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


def export_arcmap_bundle(
    out_dir: Path,
    stem: str,
    dem_arr: np.ndarray,
    mask: np.ndarray,
    meta: dict,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    palette: ReferencePalette,
) -> Tuple[Path, Path, Path]:
    mapped_tif = out_dir / f"{stem}_ArcMap_Mapped8bit.tif"
    mapped_clr = out_dir / f"{stem}_ArcMap_Mapped8bit.clr"
    rgb_tif = out_dir / f"{stem}_ArcMap_Precolored_RGB.tif"

    zs = np.array([s[0] for s in stops], dtype=np.float64)
    us = np.array([s[1] for s in stops], dtype=np.float64)
    u_min, u_max = float(us[0]), float(us[-1])
    u_span = max(u_max - u_min, 1e-9)

    u_grid = np.interp(dem_arr, zs, us)
    dn = np.clip(np.round((u_grid - u_min) / u_span * 254.0), 0, 254).astype(np.uint8)
    dn[~mask] = 255

    lut_u = np.linspace(u_min, u_max, 255, dtype=np.float64)
    lut_rgb = palette.sample_by_u(lut_u)

    clr_lines = [f"{idx} {int(lut_rgb[idx, 0])} {int(lut_rgb[idx, 1])} {int(lut_rgb[idx, 2])}" for idx in range(255)]
    mapped_clr.write_text("\n".join(clr_lines) + "\n", encoding="ascii")

    rgb = apply_stops_to_dem(dem_arr, stops)
    rgb_safe = np.maximum(rgb, 1).astype(np.uint8)
    rgb_safe[~mask] = 0
    write_arcmap_geotiffs(mapped_tif, rgb_tif, dn, rgb_safe, lut_rgb, meta)
    return mapped_tif, mapped_clr, rgb_tif


def export_stops_csv(
    path: Path,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
) -> None:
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


def export_usage_guide(
    path: Path,
    name: str,
    profile: TerrainProfile,
    palette_name: str,
    selected_softwares: Sequence[str],
    outputs: Dict[str, str],
    export_max_size: int,
    qgis_sidecar_status: str = "not_applicable",
    qgis_sidecar_target: Optional[str] = None,
) -> None:
    """在本次输出目录内自动生成专属使用说明（仅含本次所选软件步骤与准确文件名）。"""
    sw_labels = {"qgis": "QGIS", "arcgispro": "ArcGIS Pro", "arcmap": "ArcMap 10.x"}
    chosen_str = " / ".join(sw_labels[s] for s in selected_softwares)

    lines = [
        f"# {name} · GIS荟地形调色带 使用说明",
        "",
        f"- **参考色带**：{palette_name}",
        f"- **地貌判定**：{profile.terrain_label_zh}",
        f"- **适用高程范围**：`{profile.z_min:.0f} m ~ {profile.z_max:.0f} m`（P5={profile.percentiles['p5']:.0f} m / P50={profile.percentiles['p50']:.0f} m / P95={profile.percentiles['p95']:.0f} m）",
        f"- **本次导出的目标软件**：{chosen_str}",
        "",
        "## 使用前必看提醒",
        "",
        "1. **不可跨地区直接套用**：本目录的样式文件绑定了当前 DEM 的高程分布；换其他地区的 DEM 请重新运行一次。",
        f"2. **还原预览图同款立体感**：`{Path(outputs['comparison_png']).name}` 自带模拟山影，导入软件后为纯色高程；请按下方对应软件说明叠一层山体阴影（Hillshade）。",
    ]
    if "arcmap" in selected_softwares:
        res_tip = "原图全分辨率" if export_max_size == 0 else f"最大边长 {export_max_size} px（全分辨率请重跑并加 `--export-max-size 0`）"
        lines.append(
            f"3. **ArcMap 辅助栅格仅作底图显示**：`Mapped8bit.tif`（像元值已映射为 0–254）与 `Precolored_RGB.tif` 仅用于可视化出图（当前分辨率：{res_tip}），**严禁用于查海拔、提取等高线或算坡度**（空间分析请始终用原始 DEM）。"
        )

    lines.append("")
    lines.append("---")

    if "qgis" in selected_softwares:
        qml_name = Path(outputs["qgis_qml"]).name
        txt_name = Path(outputs["qgis_txt"]).name
        sidecar_name = Path(qgis_sidecar_target).name if qgis_sidecar_target else f"{name}.qml"
        if qgis_sidecar_status in ("created", "overwritten") and "qgis_sidecar_qml" in outputs:
            sidecar_block = [
                "### 方式 A（最省事，推荐）：直接拖入原始 DEM 自动生效",
                f"1. 已在**原始 DEM 同目录**自动生成完全同名的 `{sidecar_name}`（`{outputs['qgis_sidecar_qml']}`）。",
                "2. **直接把原始 DEM `.tif` 拖入 QGIS**，软件会自动读取旁边同名 `.qml` 并立即应用色带，无需任何额外点击。",
            ]
        elif qgis_sidecar_status in ("exists_needs_confirmation", "skipped_existing"):
            sidecar_block = [
                "### 方式 A（需确认是否覆盖原目录同名 `.qml`）",
                f"1. 检测到原始 DEM 同目录已存在同名 `{sidecar_name}`，本次**未自动覆盖**。",
                f"2. 如同意覆盖，可加 `--overwrite-sidecar-qml yes` 重跑（或将本目录 `{qml_name}` 复制到原 DEM 旁改名为 `{sidecar_name}` 覆盖），之后拖入原 DEM 即自动应用。",
            ]
        else:
            sidecar_block = [
                "### 方式 A：放到原 DEM 同级同名自动生效",
                f"1. 将本目录 `{qml_name}` 复制到原始 DEM 同目录并改名为与 DEM 完全同名的 `{sidecar_name}`，之后拖入原 DEM 即自动应用。",
            ]
        lines.extend(
            [
                "",
                "## QGIS 导入步骤",
                "",
                *sidecar_block,
                "",
                "### 方式 B：手动加载输出目录备份样式（不改原目录）",
                "1. 先将**原始 DEM `.tif`** 拖入 QGIS 图层面板（注意：单独把 `.qml` 拖进空白画布不会加载 DEM）。",
                f"2. 直接把本目录的 `{qml_name}` **拖到图层面板里的该 DEM 图层上**（或右键 DEM 图层 → **属性 → 符号化 → 样式 → 加载样式** 选择 `{qml_name}`）。",
                f"3. 如需按颜色表导入：在符号化中将渲染类型设为 **单波段伪彩色（Singleband pseudocolor）**，点击右侧文件夹图标导入 `{txt_name}`。",
                "",
                "- **叠加山影**：右键原始 DEM 复制一层 → 渲染类型设为 **山体阴影（Hillshade，勾选多方向）** → 混合模式选 **正片叠底（Multiply）**。",
            ]
        )

    if "arcgispro" in selected_softwares:
        lyrx_name = Path(outputs["arcgis_pro_lyrx"]).name
        lines.extend(
            [
                "",
                "## ArcGIS Pro 导入步骤（`.lyrx`）",
                "",
                "### 方式 A（最快捷）：直接拖入 `.lyrx`",
                f"1. 只要**原始 DEM `.tif`** 未移动或改名，可直接将 `{lyrx_name}` **拖入 ArcGIS Pro 地图**，自动挂接原 DEM 并生效。",
                "",
                "### 方式 B（移动过原 DEM 或跨电脑推荐，永不断链）：配合原 DEM 导入符号系统",
                "1. 先将**原始 DEM `.tif`** 拖入 ArcGIS Pro 地图并选中该图层。",
                "2. 顶部菜单切换到 **栅格图层（Raster Layer）** → **符号系统（Symbology）** 右侧菜单 → **导入符号系统（Import Symbology）**（或工具 `Apply Symbology From Layer`）。",
                f"3. 在 **符号系统图层** 中选择旁边的 `{lyrx_name}` 并运行，不等距色带与自定义拉伸范围直接生效。",
                "",
                "- **叠加山影**：用 **影像 → 栅格函数 → 山体阴影（Hillshade）** 对原始 DEM 生成山影放上方，在 **栅格图层 → 图层混合** 中设为 **正片叠底（Multiply）**。",
            ]
        )

    if "arcmap" in selected_softwares:
        m_name = Path(outputs["arcmap_mapped_tif"]).name
        clr_name = Path(outputs["arcmap_clr"]).name
        rgb_name = Path(outputs["arcmap_precolored_rgb_tif"]).name
        csv_name = Path(outputs["stops_csv"]).name
        lines.extend(
            [
                "",
                "## ArcMap 10.x 使用步骤（双轨零配置方案）",
                "",
                "### 方式 A（推荐）：加载 8-bit 映射栅格 + 同名 `.clr`",
                f"1. 保持 `{m_name}` 与 `{clr_name}` 在**同一个文件夹**且文件名一致。",
                f"2. 直接将 `{m_name}` 拖进 ArcMap，软件会自动识别同名 `.clr` 并以 **色彩映射表（Colormap）** 渲染。",
                f"3. 制作高程图例时，请对照本目录 `{csv_name}` 中的 `ArcMap_8bit_DN` 与 `高程_m` 两列标注真实海拔。",
                "",
                "### 方式 B（极简真彩底图）：加载预着色 RGB GeoTIFF",
                f"1. 直接把 `{rgb_name}` 拖入 ArcMap 作为带坐标系的彩色地形底图。",
                "2. 如需隐藏外围黑边：右键图层 → **属性 → 符号系统** → 勾选 **显示背景值** `(0, 0, 0)` 设为 **无颜色**。",
                "",
                "- **叠加山影**：用**原始 DEM** 生成山体阴影放到彩色底图上方，右键山影图层 → **属性 → 显示** 将透明度设为 `40%–55%`。",
            ]
        )

    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 可视化对比图与图例卡
# ---------------------------------------------------------------------------

def load_font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    win_fonts = Path(os.environ.get("WINDIR", "")) / "Fonts" if os.environ.get("WINDIR") else None
    candidates: List[Path] = []
    if mono:
        if win_fonts:
            candidates += [win_fonts / "consola.ttf", win_fonts / "msyh.ttc"]
        candidates += [Path("/System/Library/Fonts/Menlo.ttc"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")]
    elif bold:
        if win_fonts:
            candidates += [win_fonts / "msyhbd.ttc", win_fonts / "simhei.ttf", win_fonts / "msyh.ttc"]
        candidates += [
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/STHeiti Medium.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        ]
    else:
        if win_fonts:
            candidates += [win_fonts / "msyh.ttc", win_fonts / "simsun.ttc"]
        candidates += [
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/STHeiti Light.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        ]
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
    selected_softwares: Sequence[str],
) -> None:
    rgb_fixed = palette.sample_by_abs_elevation(dem_arr)
    img_fixed = blend_color_with_hillshade(rgb_fixed, hs, mask)

    u_lin = (dem_arr - profile.z_min) / max(profile.z_max - profile.z_min, 1e-9)
    rgb_minmax = palette.sample_by_u(u_lin)
    img_minmax = blend_color_with_hillshade(rgb_minmax, hs, mask)

    rgb_adapt = apply_stops_to_dem(dem_arr, adaptive_stops)
    img_adapt = blend_color_with_hillshade(rgb_adapt, hs, mask)

    W, H = 2400, 1280
    BG, CARD, BORDER = (20, 22, 26), (28, 31, 37), (56, 61, 70)
    FG, DIM, ACCENT = (242, 240, 235), (165, 170, 178), (224, 168, 102)

    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)
    f_title = load_font(36, bold=True)
    f_sub = load_font(20)
    f_head = load_font(22, bold=True)
    f_small = load_font(16)
    f_mono = load_font(15, mono=True)

    pal_short = palette.name.split("（")[0].strip()
    d.text((48, 28), f"{title} · GIS荟地形调色带对比评测（母版：{pal_short}）", font=f_title, fill=FG)
    sub_txt = (
        f"地貌判定：{profile.terrain_label_zh}  |  高程范围：{profile.z_min:.0f} ~ {profile.z_max:.0f} m"
        f"（P5={profile.percentiles['p5']:.0f} / P50={profile.percentiles['p50']:.0f} / P95={profile.percentiles['p95']:.0f} m）"
        f"  |  自适应色域 u=[{profile.u_bot:.2f}, {profile.u_top:.2f}] · α={profile.quantile_weight:.2f} · γ={profile.gamma:.2f}"
    )
    d.text((48, 80), sub_txt, font=f_sub, fill=DIM)

    margin_x, gap = 48, 24
    panel_w = (W - margin_x * 2 - gap * 2) // 3
    panel_y, panel_h = 124, 680

    panels = [
        ("① 固定绝对高程色带（原参考标尺）", "换区直套：平原易绿成一片 / 高原易整体发暗", img_fixed, BORDER),
        ("② 软件默认线性 Min-Max 拉伸", "机械铺满全色带：低丘易拉出假雪山 / 盆地层次被压扁", img_minmax, BORDER),
        ("③ GIS荟地形调色带 · 自适应（推荐）", f"高差裁切 u∈[{profile.u_bot:.2f},{profile.u_top:.2f}] + 混合锚点 α={profile.quantile_weight:.2f} · γ={profile.gamma:.2f}", img_adapt, ACCENT),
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

    bot_y, bot_h = 828, 412
    left_w = 1120
    right_x = margin_x + left_w + gap
    right_w = W - margin_x - right_x

    d.rounded_rectangle([margin_x, bot_y, margin_x + left_w, bot_y + bot_h], radius=12, fill=CARD, outline=BORDER, width=1)
    d.text((margin_x + 20, bot_y + 14), "目标 DEM 高程直方图与自适应色标落点", font=f_head, fill=FG)

    valid = dem_arr[mask]
    hist_x0, hist_y0, hist_w, hist_h = margin_x + 36, bot_y + 62, left_w - 72, 260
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
    for zi, _, _ in adaptive_stops[::2]:
        if z_a <= zi <= z_b:
            tx = hist_x0 + int(round((zi - z_a) / max(z_b - z_a, 1e-9) * hist_w))
            d.line([(tx, hist_y0 + hist_h), (tx, hist_y0 + hist_h + 7)], fill=ACCENT, width=1)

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
            row = 1
            lx = min(last_x_row[1] + 12, hist_x0 + hist_w - tw)
        ly = hist_y0 + hist_h + (10 if row == 0 else 28)
        d.text((lx, ly), txt, font=f_mono, fill=DIM)
        last_x_row[row] = lx + tw

    d.text((hist_x0, bot_y + 374), f"采样统计像元：{valid.size:,}  |  有效占比：{profile.valid_ratio * 100:.1f}%  |  负高程：{'有' if profile.has_negative else '无'}  |  CRS：{profile.crs}", font=f_small, fill=DIM)

    d.rounded_rectangle([right_x, bot_y, right_x + right_w, bot_y + bot_h], radius=12, fill=CARD, outline=BORDER, width=1)
    d.text((right_x + 20, bot_y + 14), f"目标高程区间 [{z_a:.0f} m → {z_b:.0f} m] 实际色彩映射对照", font=f_head, fill=FG)

    sx0, sw = right_x + 28, right_w - 56
    z_line = np.linspace(z_a, z_b, sw, dtype=np.float64)
    u_minmax_line = (z_line - profile.z_min) / max(profile.z_max - profile.z_min, 1e-9)

    bars = [
        ("① 固定原色标（直接查参考海拔）", palette.sample_by_abs_elevation(z_line), bot_y + 72),
        ("② 默认线性 Min-Max 拉伸（对应上方中图）", palette.sample_by_u(u_minmax_line), bot_y + 174),
        ("③ 自适应色带（GIS荟地形调色带输出）", apply_stops_to_dem(z_line, adaptive_stops), bot_y + 276),
    ]
    for blabel, bar_rgb, by in bars:
        d.text((sx0, by - 24), blabel, font=f_small, fill=ACCENT if blabel.startswith("③") else FG)
        for x in range(sw):
            d.line([(sx0 + x, by), (sx0 + x, by + 44)], fill=(int(bar_rgb[x, 0]), int(bar_rgb[x, 1]), int(bar_rgb[x, 2])))
        d.rectangle([sx0, by, sx0 + sw, by + 44], outline=BORDER, width=1)

    tick_y = bot_y + 332
    for frac in [0.0, 0.25, 0.5, 0.75, 1.0]:
        zv = z_a + frac * (z_b - z_a)
        tx = sx0 + int(round(frac * sw))
        d.line([(tx, tick_y - 6), (tx, tick_y + 2)], fill=DIM, width=1)
        txt = f"{zv:.0f} m"
        tw = d.textlength(txt, font=f_mono)
        d.text((max(sx0, min(tx - tw / 2, sx0 + sw - tw)), tick_y + 6), txt, font=f_mono, fill=DIM)

    sw_tags = []
    if "qgis" in selected_softwares:
        sw_tags.append("QGIS (.qml/.txt)")
    if "arcgispro" in selected_softwares:
        sw_tags.append("ArcGIS Pro (.lyrx)")
    if "arcmap" in selected_softwares:
        sw_tags.append("ArcMap (Mapped8bit+.clr / RGB TIF)")
    d.text((sx0, bot_y + 370), "本次交付：" + " · ".join(sw_tags) + " · 含专属使用说明.md", font=f_small, fill=DIM)
    canvas.save(out_path, quality=94)


def render_legend_card(
    out_path: Path,
    title: str,
    profile: TerrainProfile,
    stops: Sequence[Tuple[float, float, Tuple[int, int, int]]],
    palette_name: str = "赭石岩彩",
) -> None:
    W, H = 1200, 320
    im = Image.new("RGB", (W, H), (250, 249, 246))
    d = ImageDraw.Draw(im)
    f_t, f_s, f_m = load_font(26, bold=True), load_font(16), load_font(15, mono=True)
    FG, DIM = (32, 34, 38), (110, 114, 120)

    d.text((40, 24), f"{title} · GIS荟地形调色带图例卡（{profile.terrain_label_zh}）", font=f_t, fill=FG)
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

    chips = [stops[i] for i in np.linspace(0, len(stops) - 1, 9, dtype=int)]
    cw = (sw - 8 * 10) / 9
    cy = 232
    f_chip = load_font(12, mono=True)
    for idx, (zv, _, rgb) in enumerate(chips):
        cx = x0 + idx * (cw + 10)
        d.rectangle([cx, cy, cx + cw, cy + 38], fill=rgb, outline=(180, 180, 180))
        d.text((cx, cy + 44), f"{zv:.0f}m {rgb_to_hex(rgb)}", font=f_chip, fill=DIM)
    im.save(out_path)


# ---------------------------------------------------------------------------
# 主执行流程
# ---------------------------------------------------------------------------

def parse_software_list(raw: str) -> List[str]:
    norm = raw.strip().lower()
    if norm in ("all", "*"):
        return list(VALID_SOFTWARES)
    alias = {
        "qgis": "qgis",
        "pro": "arcgispro",
        "arcgispro": "arcgispro",
        "arcgis_pro": "arcgispro",
        "arcgis-pro": "arcgispro",
        "arcmap": "arcmap",
    }
    out: List[str] = []
    for part in re.split(r"[,，;；\s]+", norm):
        if not part:
            continue
        if part not in alias:
            raise ValueError(f"不支持的目标软件：{part!r}。可选值：all / qgis / arcgispro / arcmap（支持逗号多选）。")
        key = alias[part]
        if key not in out:
            out.append(key)
    if not out:
        raise ValueError("--software 不能为空，请填 all 或 qgis / arcgispro / arcmap。")
    return out


def sanitize_stem(raw_name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", raw_name).strip(" .")
    return cleaned or "adaptive_terrain"


def run_pipeline(
    dem_path: Path,
    out_dir: Optional[Path] = None,
    name: Optional[str] = None,
    palette_arg: str = DEFAULT_PALETTE_ID,
    software_arg: str = "all",
    preview_max_size: int = 1600,
    export_max_size: int = 2048,
    n_stops: int = 33,
    u_bot: Optional[float] = None,
    u_top: Optional[float] = None,
    alpha: Optional[float] = None,
    gamma: Optional[float] = None,
    disable_gamut_clip: bool = False,
    band: Optional[int] = None,
    write_qgis_sidecar: bool = True,
    overwrite_sidecar_qml: str = "ask",
) -> dict:
    dem_path = dem_path.resolve()
    palette_path = resolve_palette_path(palette_arg)
    selected_softwares = parse_software_list(software_arg)

    if not dem_path.exists():
        raise FileNotFoundError(f"找不到输入 DEM 文件：{dem_path}")
    if dem_path.is_dir():
        raise ValueError(f"--dem 传入的是文件夹而非 GeoTIFF 文件：{dem_path}")

    if name is None:
        name = sanitize_stem(dem_path.stem)
    elif not name.strip() or any(ch in name for ch in r'\/:*?"<>|'):
        raise ValueError(f"--name 包含非法文件名字符或为空：{name!r}")

    if out_dir is None:
        out_dir = (dem_path.parent / f"{name}_GIS荟地形调色带").resolve()
    else:
        out_dir = out_dir.resolve()

    if n_stops < 5 or n_stops > 256:
        raise ValueError(f"--stops 须在 5..256 之间，当前值：{n_stops}")
    if gamma is not None and not (0.3 <= gamma <= 3.0):
        raise ValueError(f"--gamma 须在 0.3..3.0 之间（1.0 为中性），当前值：{gamma}")

    out_dir.mkdir(parents=True, exist_ok=True)
    palette = ReferencePalette.from_file(palette_path)

    need_arcmap = "arcmap" in selected_softwares
    read_size = (0 if export_max_size == 0 else max(preview_max_size, export_max_size)) if need_arcmap else preview_max_size
    dem_exp, mask_exp, meta_exp = read_dem_sampled(dem_path, max_size=read_size, band=band)
    dem_prev, mask_prev, meta_prev = downsample_in_memory(dem_exp, mask_exp, meta_exp, preview_max_size)

    valid = dem_prev[mask_prev]
    if valid.size < 16:
        raise ValueError(f"DEM 有效像元过少（仅 {valid.size} 个），请检查 NoData 设置或输入文件是否损坏。")
    if float(np.max(valid)) <= float(np.min(valid)) + 1e-9:
        raise ValueError(f"DEM 有效高程完全相同（恒为 {float(np.min(valid)):.2f}），无法生成连续渐变地形色带。")

    warnings: List[str] = []
    if meta_prev["dtype"] == "uint8":
        warnings.append("输入栅格为 8-bit 无符号整数（0–255），疑似灰度预览图、掩膜或分类图，而非真实海拔 DEM；请核对输入文件。")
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
            "当前默认按陆地单色带处理；如需海陆分色，请先用陆地掩膜裁剪。"
        )
    if meta_prev["crs_str"] == "UNKNOWN":
        warnings.append("输入 DEM 缺少坐标系（CRS）定义，导出的地理栅格将不含空间参考，请先在 GIS 中定义投影。")

    valid_ratio = float(valid.size) / float(dem_prev.size)
    t_class, t_label, u_b, u_t, alpha_v, z_lo, z_hi, pcts, gamma_auto = classify_and_plan_gamut(
        valid,
        has_snow_cap=palette.has_snow_cap,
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
    pal_short = palette.name.split("（")[0].strip()
    outputs: Dict[str, str] = {}

    csv_path = out_dir / f"{stem}_色标对照表.csv"
    export_stops_csv(csv_path, stops)
    outputs["stops_csv"] = str(csv_path)

    qgis_sidecar_status = "not_applicable"
    qgis_sidecar_target: Optional[str] = None
    if "qgis" in selected_softwares:
        qml_path = out_dir / f"{stem}_QGIS.qml"
        qgis_txt_path = out_dir / f"{stem}_QGIS_ColorTable.txt"
        export_qgis_qml(qml_path, stops, f"{stem}_自适应_{pal_short}")
        export_qgis_txt(qgis_txt_path, stops, f"{stem}_自适应_{pal_short}")
        outputs["qgis_qml"] = str(qml_path)
        outputs["qgis_txt"] = str(qgis_txt_path)

        if write_qgis_sidecar:
            sidecar_qml = dem_path.with_suffix(".qml")
            qgis_sidecar_target = str(sidecar_qml)
            if not sidecar_qml.exists():
                export_qgis_qml(sidecar_qml, stops, f"{stem}_自适应_{pal_short}")
                outputs["qgis_sidecar_qml"] = str(sidecar_qml)
                qgis_sidecar_status = "created"
            elif overwrite_sidecar_qml == "yes":
                export_qgis_qml(sidecar_qml, stops, f"{stem}_自适应_{pal_short}")
                outputs["qgis_sidecar_qml"] = str(sidecar_qml)
                qgis_sidecar_status = "overwritten"
            elif overwrite_sidecar_qml == "no":
                qgis_sidecar_status = "skipped_existing"
            else:
                if sys.stdin is not None and sys.stdin.isatty():
                    try:
                        ans = input(f"[提示] 原 DEM 同目录已存在同名样式文件 {sidecar_qml}，是否覆盖？[y/N]: ").strip().lower()
                    except EOFError:
                        ans = ""
                    if ans in ("y", "yes"):
                        export_qgis_qml(sidecar_qml, stops, f"{stem}_自适应_{pal_short}")
                        outputs["qgis_sidecar_qml"] = str(sidecar_qml)
                        qgis_sidecar_status = "overwritten"
                    else:
                        qgis_sidecar_status = "skipped_existing"
                else:
                    qgis_sidecar_status = "exists_needs_confirmation"
                    warnings.append(
                        f"原 DEM 同目录已存在同名样式文件 {sidecar_qml}，本次未覆盖；"
                        "请询问用户是否允许覆盖，确认后可加 --overwrite-sidecar-qml yes 重跑或覆盖该文件。"
                    )
        else:
            qgis_sidecar_status = "disabled"

    if "arcgispro" in selected_softwares:
        lyrx_path = out_dir / f"{stem}_ArcGISPro.lyrx"
        export_arcgis_pro_lyrx(lyrx_path, dem_path, stops, profile, f"{stem}_自适应地形")
        outputs["arcgis_pro_lyrx"] = str(lyrx_path)

    if "arcmap" in selected_softwares:
        mapped_tif, mapped_clr, rgb_tif = export_arcmap_bundle(
            out_dir, stem, dem_exp, mask_exp, meta_exp, stops, palette
        )
        outputs["arcmap_mapped_tif"] = str(mapped_tif)
        outputs["arcmap_clr"] = str(mapped_clr)
        outputs["arcmap_precolored_rgb_tif"] = str(rgb_tif)

    hs = compute_hillshade(dem_prev, mask_prev, meta_prev["gt"], meta_prev["crs_str"])
    comp_png = out_dir / f"{stem}_固定vs自适应对比图.png"
    legend_png = out_dir / f"{stem}_色带图例卡.png"
    render_comparison_sheet(comp_png, name, profile, dem_prev, mask_prev, hs, palette, stops, selected_softwares)
    render_legend_card(legend_png, name, profile, stops, palette_name=pal_short)
    outputs["comparison_png"] = str(comp_png)
    outputs["legend_png"] = str(legend_png)

    usage_md = out_dir / "使用说明.md"
    export_usage_guide(
        usage_md,
        name,
        profile,
        palette.name,
        selected_softwares,
        outputs,
        export_max_size,
        qgis_sidecar_status=qgis_sidecar_status,
        qgis_sidecar_target=qgis_sidecar_target,
    )
    outputs["usage_guide_md"] = str(usage_md)

    report = {
        "skill_name": "GIS荟地形调色带",
        "name": name,
        "raster_backend": meta_prev["backend"],
        "selected_softwares": selected_softwares,
        "qgis_sidecar_status": qgis_sidecar_status,
        "qgis_sidecar_target": qgis_sidecar_target,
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
        "outputs": outputs,
    }
    report_path = out_dir / f"{stem}_元数据报告.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="GIS荟地形调色带（零 GIS 软件依赖，内置 6 套经典色带，按需导出 QGIS / ArcGIS Pro / ArcMap 文件与专属使用说明）"
    )
    p.add_argument("--list-palettes", action="store_true", help="列出全部内置参考地形色带并退出")
    p.add_argument("--dem", default=None, help="输入单波段陆地高程 DEM 路径（GeoTIFF）")
    p.add_argument("--out", default=None, help="输出目录（可选；默认在 DEM 同级建 <名称>_GIS荟地形调色带/）")
    p.add_argument("--name", default=None, help="成果名称前缀（可选；默认取 DEM 文件名）")
    p.add_argument("--palette", default=DEFAULT_PALETTE_ID, help="内置色带简称（默认 terracotta_ochre）或自定义 JSON 路径")
    p.add_argument("--software", "--target", dest="software", default="all", help="目标软件：all（默认）或 qgis / arcgispro / arcmap（支持逗号多选，如 qgis,arcgispro）")
    p.add_argument("--band", type=int, default=None, help="强制读取指定波段号（仅多波段特殊数据使用）")
    p.add_argument("--preview-max-size", type=int, default=1600, help="对比预览图最大边长像元（默认 1600）")
    p.add_argument("--export-max-size", type=int, default=2048, help="ArcMap 辅助底图最大边长（默认 2048；填 0 输出原图全分辨率）")
    p.add_argument("--stops", type=int, default=33, help="色标节点数（默认 33，范围 5..256）")
    p.add_argument("--u-bot", type=float, default=None, help="色带起步颜色位置 [0.0..0.95]（0=绿，0.2=干黄；高原想少绿可调大）")
    p.add_argument("--u-top", type=float, default=None, help="色带封顶颜色位置 [0.05..1.0]（0.45=浅赭无雪，0.98=雪峰白；防低丘假雪可调小）")
    p.add_argument("--alpha", type=float, default=None, help="低地/主体展开强度 [0..1]（越大越按面积拉层次，默认按地貌自动 0.46–0.68）")
    p.add_argument("--gamma", type=float, default=None, help="亮暗重心微调 [0.3..3.0]（>1 压低雪线防高原泛白，<1 提亮展开低地）")
    p.add_argument("--no-gamut-clip", action="store_true", help="关闭地貌高差封顶（把整条色带从头到尾铺满当前栅格）")
    p.add_argument(
        "--overwrite-sidecar-qml",
        choices=("ask", "yes", "no"),
        default="ask",
        help="原 DEM 同目录已存在同名 .qml 时的策略：ask（默认询问/非交互不覆盖提醒确认）、yes（直接覆盖）、no（跳过保留旧文件）",
    )
    p.add_argument("--no-qgis-sidecar", action="store_true", help="不在原 DEM 同目录输出同名 .qml（仅在输出目录保留 *_QGIS.qml）")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.list_palettes:
        print("GIS荟地形调色带 · 内置参考色带列表（使用 --palette <简称> 切换）：")
        for item in list_builtin_palettes():
            tag = " [默认]" if item["id"] == DEFAULT_PALETTE_ID else ""
            snow = "含雪峰段" if item["has_snow_cap"] else "无雪封顶"
            print(f"  - {item['id']}{tag}: {item['name']}（{snow}）")
            if item["source_note"]:
                print(f"      {item['source_note']}")
        return 0

    if not args.dem:
        print("[ERROR] 请提供 --dem <地形DEM.tif>（或运行 --list-palettes 查看内置色带）。", file=sys.stderr)
        return 1

    try:
        report = run_pipeline(
            dem_path=Path(args.dem),
            out_dir=Path(args.out) if args.out else None,
            name=args.name,
            palette_arg=args.palette,
            software_arg=args.software,
            preview_max_size=args.preview_max_size,
            export_max_size=args.export_max_size,
            n_stops=args.stops,
            u_bot=args.u_bot,
            u_top=args.u_top,
            alpha=args.alpha,
            gamma=args.gamma,
            disable_gamut_clip=args.no_gamut_clip,
            band=args.band,
            write_qgis_sidecar=not args.no_qgis_sidecar,
            overwrite_sidecar_qml=args.overwrite_sidecar_qml,
        )
    except Exception as exc:
        print(f"[ERROR] 执行失败：{exc}", file=sys.stderr)
        return 1

    tp = report["terrain_profile"]
    outs = report["outputs"]
    out_root = Path(outs["comparison_png"]).parent
    print(f"[OK] {report['name']} 生成完成（栅格后端：{report['raster_backend']} · 色带：{report['palette_name']}）")
    print(f"  地貌判定: {tp['terrain_label_zh']} ({tp['terrain_class']})")
    print(f"  高程范围: {tp['z_min']:.1f} ~ {tp['z_max']:.1f} m (P5={tp['percentiles']['p5']:.0f}, P50={tp['percentiles']['p50']:.0f}, P95={tp['percentiles']['p95']:.0f})")
    print(f"  自适应参数: u=[{tp['u_bot']:.2f}, {tp['u_top']:.2f}], alpha={tp['quantile_weight']:.2f}, gamma={tp['gamma']:.2f}, stops={report['stops_count']}")
    print(f"  输出目录: {out_root}")
    print(f"  • 先看对比图: {Path(outs['comparison_png']).name}")
    print(f"  • 专属使用说明: {Path(outs['usage_guide_md']).name}")
    if "qgis_qml" in outs:
        sc_status = report.get("qgis_sidecar_status", "not_applicable")
        sc_target = report.get("qgis_sidecar_target")
        if sc_status in ("created", "overwritten") and "qgis_sidecar_qml" in outs:
            print(
                f"  • QGIS 使用方式: 已在原 DEM 旁生成同级同名 {Path(outs['qgis_sidecar_qml']).name}，"
                f"直接把原 DEM 拖入 QGIS 即可自动应用样式！（输出目录同时保留备份 {Path(outs['qgis_qml']).name}）"
            )
        elif sc_status == "exists_needs_confirmation":
            print(
                f"  • QGIS [需确认覆盖]: 原 DEM 旁已存在同名 {sc_target}，本次未覆盖！"
                f"请询问用户是否覆盖；若不覆盖，可拖入原 DEM 后将 {Path(outs['qgis_qml']).name} 拖到该图层上加载"
            )
        else:
            print(
                f"  • QGIS 使用方式: 拖入原 DEM 后，将 {Path(outs['qgis_qml']).name} 拖到图层面板该图层上"
                f"（或复制到原 DEM 旁改同名即可拖原 DEM 自动生效；不可单独拖 .qml 进空白画布）"
            )
    if "arcgis_pro_lyrx" in outs:
        print(
            f"  • ArcGIS Pro 使用方式: 原 DEM 未移动可直接拖入 {Path(outs['arcgis_pro_lyrx']).name}；"
            f"若移动过原 DEM，先拖入原 DEM 再用「导入符号系统」加载它"
        )
    if "arcmap_mapped_tif" in outs:
        print(
            f"  • ArcMap 使用方式: 直接拖入 {Path(outs['arcmap_precolored_rgb_tif']).name} 即可显示真彩底图；"
            f"或保持 {Path(outs['arcmap_mapped_tif']).name} 与旁边同名 .clr 在同目录后直接拖入"
        )
    for w in report.get("warnings", []):
        print(f"  [WARN] {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
