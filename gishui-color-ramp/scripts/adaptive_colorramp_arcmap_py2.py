# -*- coding: utf-8 -*-
"""GIS荟地形调色带 · ArcMap 10.x 自带 Python 2.7 零下载兼容版。

适用场景：电脑仅安装了 ArcMap 10.x（自带 Python 2.7 + arcpy + numpy + matplotlib），
不想额外安装 Python 3 或下载任何第三方包时，直接用 ArcMap 自带 Python 零下载运行。

语法同时兼容 Python 2.7 与 Python 3 静态语法校验。
"""
from __future__ import division, print_function, unicode_literals

import argparse
import codecs
import csv
import json
import math
import os
import re
import shutil
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

try:
    import numpy as np
    import arcpy
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except Exception as exc:
    sys.stderr.write(
        "[ERROR] 本脚本专用于复用 ArcMap 10.x 自带 Python 2.7（需内置 arcpy + numpy + matplotlib）。\n"
        "  如使用独立 Python 3 / QGIS / ArcGIS Pro，请直接运行主脚本 scripts/adaptive_colorramp.py。\n"
        "  详情: %s\n" % (exc,)
    )
    sys.exit(1)

PY2 = sys.version_info[0] == 2
FS_ENC = sys.getfilesystemencoding() or "utf-8"
VALID_SOFTWARES = ("qgis", "arcgispro", "arcmap")
DEFAULT_PALETTE_ID = "terracotta_ochre"


def safe_print(msg):
    if PY2:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.write((msg + "\n").encode(enc, "replace"))
    else:
        sys.stdout.write(msg + "\n")


def to_text(val):
    if val is None:
        return None
    if PY2 and isinstance(val, str):
        for enc in (FS_ENC, "utf-8", "gbk"):
            try:
                return val.decode(enc)
            except Exception:
                pass
        return val.decode("utf-8", "replace")
    return val


SCRIPT_DIR = os.path.dirname(os.path.abspath(to_text(__file__)))
SKILL_ROOT = os.path.dirname(SCRIPT_DIR)
PALETTES_DIR = os.path.join(SKILL_ROOT, "references", "palettes")


def srgb_to_lin_arr(rgb):
    v = np.clip(rgb.astype(np.float64) / 255.0, 0.0, 1.0)
    return np.where(v <= 0.04045, v / 12.92, np.power((v + 0.055) / 1.055, 2.4))


def lin_to_srgb_arr(lin):
    v = np.clip(lin, 0.0, 1.0)
    s = np.where(v <= 0.0031308, v * 12.92, 1.055 * np.power(v, 1.0 / 2.4) - 0.055)
    return np.clip(np.round(s * 255.0), 0, 255).astype(np.uint8)


def rgb_to_hex(rgb):
    return "#%02X%02X%02X" % (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def list_builtin_palettes():
    items = []
    if os.path.isdir(PALETTES_DIR):
        for fn in sorted(os.listdir(PALETTES_DIR)):
            if not fn.lower().endswith(".json"):
                continue
            fp = os.path.join(PALETTES_DIR, fn)
            try:
                with codecs.open(fp, "r", "utf-8") as f:
                    data = json.load(f)
                items.append({
                    "id": data.get("id", os.path.splitext(fn)[0]),
                    "name": data.get("name", os.path.splitext(fn)[0]),
                    "has_snow_cap": bool(data.get("has_snow_cap", True)),
                    "source_note": data.get("source_note", ""),
                    "path": fp,
                })
            except Exception:
                continue
    items.sort(key=lambda x: (0 if x["id"] == DEFAULT_PALETTE_ID else 1, x["id"]))
    return items


def resolve_palette_path(palette_arg):
    cand = os.path.join(PALETTES_DIR, palette_arg + ".json")
    if os.path.isfile(cand):
        return os.path.abspath(cand)
    if os.path.isfile(palette_arg):
        return os.path.abspath(palette_arg)
    avail = ", ".join(p["id"] for p in list_builtin_palettes())
    raise IOError("找不到参考色带: %s（可用简称: %s）" % (palette_arg, avail))


class ReferencePalette(object):
    def __init__(self, data):
        self.id = data.get("id", "custom_palette")
        self.name = data.get("name", "自定义参考色带")
        self.has_snow_cap = bool(data.get("has_snow_cap", True))
        raw = [(float(z), (int(rgb[0]), int(rgb[1]), int(rgb[2]))) for z, rgb in data["land_m_rgb"]]
        raw.sort(key=lambda item: item[0])
        self.raw_stops = raw
        pos = [x for x in raw if x[0] >= 0.0]
        if len(pos) < 2:
            pos = raw
        self.core_stops = pos
        self.core_u = np.linspace(0.0, 1.0, len(pos), dtype=np.float64)
        self.core_lin = srgb_to_lin_arr(np.array([c for _, c in pos], dtype=np.float64))
        self.raw_z = np.array([z for z, _ in raw], dtype=np.float64)
        self.raw_lin = srgb_to_lin_arr(np.array([c for _, c in raw], dtype=np.float64))

    def sample_by_u(self, u_vals):
        u = np.clip(np.asarray(u_vals, dtype=np.float64), 0.0, 1.0)
        flat = u.ravel()
        out_lin = np.empty((flat.size, 3), dtype=np.float64)
        for ch in range(3):
            out_lin[:, ch] = np.interp(flat, self.core_u, self.core_lin[:, ch])
        return lin_to_srgb_arr(out_lin).reshape(u.shape + (3,))

    def sample_by_abs_elevation(self, z_vals):
        z = np.asarray(z_vals, dtype=np.float64)
        flat = z.ravel()
        out_lin = np.empty((flat.size, 3), dtype=np.float64)
        for ch in range(3):
            out_lin[:, ch] = np.interp(flat, self.raw_z, self.raw_lin[:, ch])
        return lin_to_srgb_arr(out_lin).reshape(z.shape + (3,))


def read_dem_arcpy(dem_path, max_size):
    """通过 arcpy 安全降采样读取 DEM（适配 32 位 ArcMap 内存上限）。"""
    desc = arcpy.Describe(dem_path)
    bcount = getattr(desc, "bandCount", 1)
    if bcount >= 3:
        raise ValueError("检测到输入文件有 %d 个波段，疑似彩色卫星影像而非单波段高程 DEM。" % bcount)

    w = int(desc.width)
    h = int(desc.height)
    cx = float(desc.meanCellWidth)
    cy = float(desc.meanCellHeight)
    sr = desc.spatialReference
    crs_str = sr.name if (sr and getattr(sr, "name", "")) else "UNKNOWN"
    if sr and getattr(sr, "factoryCode", 0):
        crs_str = "EPSG:%d" % int(sr.factoryCode)
    nd = getattr(desc, "noDataValue", None)

    tmp_dir = tempfile.mkdtemp(prefix="gishui_am_")
    try:
        read_path = dem_path
        if max_size > 0 and max(w, h) > max_size:
            scale = float(max(w, h)) / float(max_size)
            new_cx = cx * scale
            new_cy = cy * scale
            read_path = os.path.join(tmp_dir, "dem_sub.tif")
            arcpy.Resample_management(dem_path, read_path, "%g %g" % (new_cx, new_cy), "NEAREST")

        r_obj = arcpy.Raster(read_path)
        sub_desc = arcpy.Describe(read_path)
        ptype = str(getattr(sub_desc, "pixelType", "")).upper()
        sub_nd = getattr(sub_desc, "noDataValue", nd)
        if ptype.startswith("F"):
            arr = arcpy.RasterToNumPyArray(r_obj, nodata_to_value=np.nan).astype(np.float64)
        elif sub_nd is not None:
            arr = arcpy.RasterToNumPyArray(r_obj, nodata_to_value=int(round(float(sub_nd)))).astype(np.float64)
        else:
            arr = arcpy.RasterToNumPyArray(r_obj).astype(np.float64)
        if arr.ndim == 3:
            arr = arr[0]
        mask = np.isfinite(arr)
        for cand_nd in (nd, sub_nd):
            if cand_nd is not None:
                try:
                    nd_f = float(cand_nd)
                    if not math.isnan(nd_f):
                        mask &= (arr != nd_f)
                except Exception:
                    pass
        ext = sub_desc.extent
        meta = {
            "width": w,
            "height": h,
            "out_width": int(arr.shape[1]),
            "out_height": int(arr.shape[0]),
            "cell_x": float(sub_desc.meanCellWidth),
            "cell_y": float(sub_desc.meanCellHeight),
            "lower_left": arcpy.Point(ext.XMin, ext.YMin),
            "sr": sr,
            "crs_str": crs_str,
            "dtype": str(getattr(desc, "pixelType", "unknown")).lower(),
            "nodata": nd,
            "center_lat": 0.5 * (ext.YMin + ext.YMax),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return arr, mask, meta


def classify_and_plan_gamut(valid, has_snow_cap=True, u_bot_ov=None, u_top_ov=None, alpha_ov=None, no_clip=False):
    pct_keys = [0.5, 5, 25, 50, 75, 95, 99.8]
    pct_vals = np.percentile(valid, pct_keys)
    pcts = dict((("p" + str(k).replace(".", "_")), float(v)) for k, v in zip(pct_keys, pct_vals))
    z_min, z_max = float(np.min(valid)), float(np.max(valid))
    z_lo, z_hi = pcts["p0_5"], pcts["p99_8"]
    if z_hi <= z_lo + 1e-6:
        z_lo, z_hi = z_min, max(z_max, z_min + 1.0)
    relief = z_hi - z_lo
    p25, p50, p95 = pcts["p25"], pcts["p50"], pcts["p95"]

    gamma_auto = 1.0
    if no_clip:
        t_class, t_label, u_bot, u_top, alpha = "custom_full", "自定义全色域模式", 0.0, 1.0, 0.55
    elif z_hi < 1800.0 and relief < 1600.0:
        t_class, t_label, u_bot = "plain_low_hills", "平原与低山丘陵", 0.0
        if has_snow_cap:
            peak_ref = max(z_hi, min(z_max, 1800.0) * 0.75)
            u_top = float(np.clip(0.30 + (peak_ref / 1800.0) * 0.24, 0.32, 0.54))
        else:
            u_top = float(np.clip(0.76 + (z_hi / 1800.0) * 0.20, 0.78, 0.96))
        alpha = 0.68 if ((p95 - p50) / max(relief, 1.0) < 0.45) else 0.56
        gamma_auto = 0.96
    elif z_lo >= 1200.0 or p25 >= 2200.0:
        t_class, t_label = "high_plateau", "高基座高原"
        u_bot = float(np.clip(0.14 + ((max(z_lo, 1200.0) - 1200.0) / 3000.0) * 0.08, 0.14, 0.22))
        u_top = float(np.clip(0.76 + ((z_max - 4500.0) / 2200.0) * 0.22, 0.74, 0.98)) if has_snow_cap else 0.98
        alpha = 0.50
        gamma_auto = 1.14 if has_snow_cap else 1.02
    elif z_lo < 1200.0 and relief >= 2400.0:
        t_class, t_label, u_bot = "basin_high_mountain", "盆地与高山大高差地形", 0.0
        u_top = float(np.clip(0.84 + ((z_max - 5000.0) / 2200.0) * 0.15, 0.84, 0.99)) if has_snow_cap else 0.99
        alpha = 0.46
        gamma_auto = 1.12 if has_snow_cap else 1.0
    else:
        t_class, t_label = "mid_mountain", "中山与丘陵地形"
        u_bot = 0.0 if z_lo < 600.0 else float(np.clip((z_lo - 600.0) / 4000.0 * 0.14, 0.0, 0.14))
        u_top = float(np.clip(0.52 + ((z_max - 1800.0) / 4500.0) * 0.42, 0.52, 0.96)) if has_snow_cap else 0.96
        alpha = 0.52

    if u_bot_ov is not None:
        u_bot = float(u_bot_ov)
    if u_top_ov is not None:
        u_top = float(u_top_ov)
    if u_bot >= u_top - 0.02:
        raise ValueError("--u-bot 必须小于 --u-top 至少 0.02")
    if alpha_ov is not None:
        alpha = float(alpha_ov)
    return t_class, t_label, u_bot, u_top, alpha, z_lo, z_hi, pcts, gamma_auto


def build_adaptive_stops(valid, palette, z_min, z_max, z_lo, z_hi, u_bot, u_top, alpha, n_stops=33, gamma=1.0):
    span = max(z_hi - z_lo, 1.0)
    min_eps = span * 1e-4
    has_high_tail = (z_max > z_hi + span * 0.06)
    has_low_tail = (z_min < z_lo - span * 0.04)

    u_main_bot = u_bot + (0.03 * (u_top - u_bot) if has_low_tail else 0.0)
    tail_share = (0.09 + 0.08 * min(1.0, (z_max - z_hi) / max(span, 1.0))) if has_high_tail else 0.0
    u_main_top = u_top - tail_share * (u_top - u_bot)

    n_main = max(8, n_stops - (4 if has_high_tail else 0) - (1 if has_low_tail else 0))
    t = np.linspace(0.0, 1.0, n_main, dtype=np.float64)
    t_warped = np.power(t, gamma)

    clipped = np.clip(valid, z_lo, z_hi)
    z_q = np.percentile(clipped, t * 100.0)
    z_l = z_lo + t * (z_hi - z_lo)
    z_mono = np.copy(alpha * z_q + (1.0 - alpha) * z_l)
    z_mono[0], z_mono[-1] = z_lo, z_hi
    for i in range(1, n_main):
        if z_mono[i] <= z_mono[i - 1] + min_eps:
            z_mono[i] = z_mono[i - 1] + min_eps
    z_mono = z_lo + (z_mono - z_mono[0]) / max(z_mono[-1] - z_mono[0], 1e-9) * (z_hi - z_lo)

    u_vals = u_main_bot + t_warped * (u_main_top - u_main_bot)
    rgbs = palette.sample_by_u(u_vals)
    stops = [(float(zi), float(ui), (int(ci[0]), int(ci[1]), int(ci[2]))) for zi, ui, ci in zip(z_mono, u_vals, rgbs)]

    if has_low_tail:
        c0 = tuple(int(v) for v in palette.sample_by_u(np.array([u_bot]))[0])
        stops.insert(0, (float(z_min), float(u_bot), c0))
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


def apply_stops_to_dem(dem, stops):
    zs = np.array([s[0] for s in stops], dtype=np.float64)
    lin = srgb_to_lin_arr(np.array([s[2] for s in stops], dtype=np.float64))
    flat = dem.ravel()
    out_lin = np.empty((flat.size, 3), dtype=np.float64)
    for ch in range(3):
        out_lin[:, ch] = np.interp(flat, zs, lin[:, ch])
    return lin_to_srgb_arr(out_lin).reshape(dem.shape + (3,))


def compute_hillshade(dem, mask, meta):
    dx, dy = abs(meta["cell_x"]), abs(meta["cell_y"])
    is_deg = ("4326" in meta["crs_str"]) or ("4490" in meta["crs_str"]) or (dx < 0.5 and dy < 0.5)
    if is_deg:
        lat_rad = math.radians(max(-80.0, min(80.0, meta["center_lat"])))
        dx_m = max(1.0, dx * 111320.0 * math.cos(lat_rad))
        dy_m = max(1.0, dy * 110540.0)
    else:
        dx_m, dy_m = max(1.0, dx), max(1.0, dy)
    med = float(np.median(dem[mask])) if np.any(mask) else 0.0
    filled = np.where(mask, dem, med)
    vv = dem[mask]
    relief = float(np.percentile(vv, 99) - np.percentile(vv, 1)) if vv.size > 0 else 1000.0
    zf = 6.4 if relief < 600.0 else (3.5 if relief < 1800.0 else 1.9)
    gy, gx = np.gradient(filled * zf, dy_m, dx_m)
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gy, gx)

    def _s(az_deg, alt_deg):
        az = math.radians(360.0 - az_deg + 90.0)
        alt = math.radians(alt_deg)
        return np.clip(np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect), 0.0, 1.0)

    hs = 0.60 * _s(315.0, 42.0) + 0.22 * _s(225.0, 58.0) + 0.18 * _s(350.0, 68.0)
    return np.clip(0.38 + 0.72 * hs, 0.28, 1.08)


def export_qgis(out_dir, stem, stops, ramp_name):
    z_min, z_max = stops[0][0], stops[-1][0]
    qgis_el = ET.Element("qgis", {"version": "3.40.12-Bratislava", "styleCategories": "Symbology"})
    pipe = ET.SubElement(qgis_el, "pipe")
    rr = ET.SubElement(pipe, "rasterrenderer", {
        "type": "singlebandpseudocolor", "band": "1", "opacity": "1", "alphaBand": "-1",
        "classificationMin": "%.4f" % z_min, "classificationMax": "%.4f" % z_max, "nodataColor": ""
    })
    sh = ET.SubElement(rr, "rastershader")
    cs = ET.SubElement(sh, "colorrampshader", {
        "colorRampType": "INTERPOLATED", "classificationMode": "1", "clip": "0",
        "minimumValue": "%.4f" % z_min, "maximumValue": "%.4f" % z_max
    })
    for z, _, rgb in stops:
        ET.SubElement(cs, "item", {"alpha": "255", "value": "%.4f" % z, "label": "%.0f m" % z, "color": rgb_to_hex(rgb)})
    qml = os.path.join(out_dir, stem + "_QGIS.qml")
    xml_bytes = ET.tostring(qgis_el, encoding="utf-8")
    with codecs.open(qml, "w", "utf-8") as f:
        f.write("<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>\n")
        f.write(xml_bytes.decode("utf-8") + "\n")

    txt = os.path.join(out_dir, stem + "_QGIS_ColorTable.txt")
    lines = ["# QGIS Color Map Export - " + ramp_name, "INTERPOLATION:INTERPOLATED"]
    for z, _, rgb in stops:
        lines.append("%.4f,%d,%d,%d,255,%.0f m" % (z, rgb[0], rgb[1], rgb[2], z))
    with codecs.open(txt, "w", "utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return qml, txt


def export_pro_lyrx(out_dir, stem, dem_path, stops, z_min, z_max, z_mean, z_std):
    z0, z1 = stops[0][0], stops[-1][0]
    span = max(z1 - z0, 1e-9)
    ramps, weights = [], []
    for (za, _, ca), (zb, _, cb) in zip(stops[:-1], stops[1:]):
        weights.append(max(1e-9, (zb - za) / span))
        ramps.append({
            "type": "CIMLinearContinuousColorRamp",
            "colorSpace": {"type": "CIMICCColorSpace", "url": "Default RGB"},
            "fromColor": {"type": "CIMRGBColor", "values": [int(ca[0]), int(ca[1]), int(ca[2]), 100]},
            "toColor": {"type": "CIMRGBColor", "values": [int(cb[0]), int(cb[1]), int(cb[2]), 100]},
        })
    wsum = sum(weights)
    uri = "CIMPATH=Map/%s.json" % uuid.uuid4().hex
    doc = {
        "type": "CIMLayerDocument", "version": "3.4.0", "build": 55405, "layers": [uri],
        "layerDefinitions": [{
            "type": "CIMRasterLayer", "name": stem + "_自适应地形", "uRI": uri,
            "layerType": "Operational", "showLegends": True, "visibility": True,
            "dataConnection": {
                "type": "CIMStandardDataConnection",
                "workspaceConnectionString": "DATABASE=" + os.path.dirname(os.path.abspath(dem_path)),
                "workspaceFactory": "Raster", "dataset": os.path.basename(dem_path), "datasetType": "esriDTAny"
            },
            "colorizer": {
                "type": "CIMRasterStretchColorizer", "resamplingType": "BilinearInterpolation",
                "noDataColor": {"type": "CIMRGBColor", "values": [255, 255, 255, 0]},
                "backgroundColor": {"type": "CIMRGBColor", "values": [255, 255, 255, 0]},
                "colorRamp": {"type": "CIMMultipartColorRamp", "colorSpace": {"type": "CIMICCColorSpace", "url": "Default RGB"}, "colorRamps": ramps, "weights": [w / wsum for w in weights]},
                "customStretchMin": float(z0), "customStretchMax": float(z1), "useCustomStretchMinMax": True,
                "statsType": "Dataset", "stretchType": "MinimumMaximum",
                "stretchStats": {"type": "StatsHistogram", "min": z_min, "max": z_max, "mean": z_mean, "stddev": z_std, "limitMin": z0, "limitMax": z1, "resolution": 1.0}
            },
            "autoComputeStatsHistogram": False
        }]
    }
    lyrx = os.path.join(out_dir, stem + "_ArcGISPro.lyrx")
    with codecs.open(lyrx, "w", "utf-8") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return lyrx


def export_arcmap_arcpy(out_dir, stem, dem_arr, mask, meta, stops, palette):
    arcpy.env.overwriteOutput = True
    mapped_tif = os.path.join(out_dir, stem + "_ArcMap_Mapped8bit.tif")
    mapped_clr = os.path.join(out_dir, stem + "_ArcMap_Mapped8bit.clr")
    rgb_tif = os.path.join(out_dir, stem + "_ArcMap_Precolored_RGB.tif")

    zs = np.array([s[0] for s in stops], dtype=np.float64)
    us = np.array([s[1] for s in stops], dtype=np.float64)
    u_min, u_max = float(us[0]), float(us[-1])
    u_span = max(u_max - u_min, 1e-9)

    u_grid = np.interp(dem_arr, zs, us)
    dn = np.clip(np.round((u_grid - u_min) / u_span * 254.0), 0, 254).astype(np.uint8)
    dn[~mask] = 255

    lut_rgb = palette.sample_by_u(np.linspace(u_min, u_max, 255, dtype=np.float64))
    clr_lines = ["%d %d %d %d" % (i, int(lut_rgb[i, 0]), int(lut_rgb[i, 1]), int(lut_rgb[i, 2])) for i in range(255)]
    with codecs.open(mapped_clr, "w", "ascii") as f:
        f.write("\n".join(clr_lines) + "\n")

    tmp_dir = tempfile.mkdtemp(prefix="gishui_out_")
    try:
        r8 = arcpy.NumPyArrayToRaster(dn, meta["lower_left"], meta["cell_x"], meta["cell_y"], value_to_nodata=255)
        tmp8 = os.path.join(tmp_dir, "m8.tif")
        r8.save(tmp8)
        if meta["sr"] and getattr(meta["sr"], "name", "") not in ("", "Unknown"):
            arcpy.DefineProjection_management(tmp8, meta["sr"])
        arcpy.CopyRaster_management(tmp8, mapped_tif, nodata_value="255", pixel_type="8_BIT_UNSIGNED", format="TIFF")
        arcpy.AddColormap_management(mapped_tif, "#", mapped_clr)

        rgb = apply_stops_to_dem(dem_arr, stops)
        rgb_safe = np.maximum(rgb, 1).astype(np.uint8)
        rgb_safe[~mask] = 0
        band_paths = []
        for ch in range(3):
            rb = arcpy.NumPyArrayToRaster(rgb_safe[:, :, ch], meta["lower_left"], meta["cell_x"], meta["cell_y"], value_to_nodata=0)
            bp = os.path.join(tmp_dir, "b%d.tif" % ch)
            rb.save(bp)
            if meta["sr"] and getattr(meta["sr"], "name", "") not in ("", "Unknown"):
                arcpy.DefineProjection_management(bp, meta["sr"])
            band_paths.append(bp)
        arcpy.CompositeBands_management(";".join(band_paths), rgb_tif)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return mapped_tif, mapped_clr, rgb_tif


def render_preview_mpl(out_path, title, dem_arr, mask, hs, palette, stops, z_min, z_max, u_bot, u_top, alpha):
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    def _blend(rgb):
        out = np.clip(rgb.astype(np.float64) * hs[:, :, None], 0, 255).astype(np.uint8)
        out[~mask] = (26, 28, 32)
        return out

    img_fix = _blend(palette.sample_by_abs_elevation(dem_arr))
    u_lin = (dem_arr - z_min) / max(z_max - z_min, 1e-9)
    img_mm = _blend(palette.sample_by_u(u_lin))
    img_ad = _blend(apply_stops_to_dem(dem_arr, stops))

    fig, axes = plt.subplots(1, 3, figsize=(16, 5.6), dpi=130, facecolor="#14161a")
    fig.suptitle("%s · GIS荟地形调色带（ArcMap Py2.7 零下载版 | u=[%.2f,%.2f] α=%.2f）" % (title, u_bot, u_top, alpha), color="#f2f0eb", fontsize=14, fontweight="bold")
    titles = ["① 固定绝对高程色带", "② 默认线性 Min-Max 拉伸", "③ 自适应地形色带（推荐）"]
    for ax, im_arr, t_str in zip(axes, (img_fix, img_mm, img_ad), titles):
        ax.set_facecolor("#1c1f25")
        ax.imshow(im_arr)
        ax.set_title(t_str, color="#e0a866" if t_str.startswith("③") else "#f2f0eb", fontsize=11)
        ax.set_xticks([])
        ax.set_yticks([])
    plt.tight_layout(rect=[0, 0.02, 1, 0.92])
    fig.savefig(out_path, facecolor=fig.get_facecolor())
    plt.close(fig)


def parse_software_list(raw):
    norm = raw.strip().lower()
    if norm in ("all", "*"):
        return list(VALID_SOFTWARES)
    alias = {"qgis": "qgis", "pro": "arcgispro", "arcgispro": "arcgispro", "arcgis_pro": "arcgispro", "arcmap": "arcmap"}
    out = []
    for p in re.split(r"[,;\s]+", norm):
        if p and p in alias and alias[p] not in out:
            out.append(alias[p])
    if not out:
        raise ValueError("--software 可选 all / qgis / arcgispro / arcmap")
    return out


def main():
    raw_argv = [to_text(a) for a in sys.argv[1:]]
    ap = argparse.ArgumentParser(description="GIS荟地形调色带（ArcMap 10.x Python 2.7 零下载兼容版）")
    ap.add_argument("--list-palettes", action="store_true")
    ap.add_argument("--dem", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--name", default=None)
    ap.add_argument("--palette", default=DEFAULT_PALETTE_ID)
    ap.add_argument("--software", "--target", dest="software", default="all")
    ap.add_argument("--preview-max-size", type=int, default=1200)
    ap.add_argument("--u-bot", type=float, default=None)
    ap.add_argument("--u-top", type=float, default=None)
    ap.add_argument("--alpha", type=float, default=None)
    ap.add_argument("--gamma", type=float, default=None)
    ap.add_argument("--no-gamut-clip", action="store_true")
    ap.add_argument("--overwrite-sidecar-qml", choices=("ask", "yes", "no"), default="ask")
    ap.add_argument("--no-qgis-sidecar", action="store_true")
    args = ap.parse_args(raw_argv)

    if args.list_palettes:
        for item in list_builtin_palettes():
            safe_print("  - %s: %s" % (item["id"], item["name"]))
        return 0
    if not args.dem:
        sys.stderr.write("[ERROR] 请传入 --dem <地形DEM.tif>\n")
        return 1

    dem_path = os.path.abspath(args.dem)
    if not os.path.isfile(dem_path):
        sys.stderr.write("[ERROR] 找不到 DEM: %s\n" % dem_path)
        return 1

    stem = args.name or re.sub(r'[\\/:*?"<>|]+', "_", os.path.splitext(os.path.basename(dem_path))[0])
    out_dir = os.path.abspath(args.out) if args.out else os.path.join(os.path.dirname(dem_path), stem + "_GIS荟地形调色带")
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)

    pal_path = resolve_palette_path(args.palette)
    with codecs.open(pal_path, "r", "utf-8") as f:
        palette = ReferencePalette(json.load(f))
    selected = parse_software_list(args.software)

    dem_arr, mask, meta = read_dem_arcpy(dem_path, args.preview_max_size)
    valid = dem_arr[mask]
    t_class, t_label, u_b, u_t, alpha_v, z_lo, z_hi, pcts, gamma_auto = classify_and_plan_gamut(
        valid, palette.has_snow_cap, args.u_bot, args.u_top, args.alpha, args.no_gamut_clip
    )
    gamma_v = float(args.gamma) if args.gamma is not None else gamma_auto
    z_min, z_max, z_mean, z_std = float(np.min(valid)), float(np.max(valid)), float(np.mean(valid)), float(np.std(valid))
    stops = build_adaptive_stops(valid, palette, z_min, z_max, z_lo, z_hi, u_b, u_t, alpha_v, 33, gamma_v)

    outs = {}
    csv_path = os.path.join(out_dir, stem + "_色标对照表.csv")
    z0, z1 = stops[0][0], stops[-1][0]
    u0, u1 = stops[0][1], stops[-1][1]
    with codecs.open(csv_path, "w", "utf-8-sig") as f:
        f.write("序号,高程_m,高程位置_%,参考色域位置_u,ArcMap_8bit_DN,Hex,R,G,B\n")
        for i, (z, u, rgb) in enumerate(stops, 1):
            dn = int(round((u - u0) / max(u1 - u0, 1e-9) * 254.0))
            f.write("%d,%.2f,%.2f,%.4f,%d,%s,%d,%d,%d\n" % (i, z, (z - z0) / max(z1 - z0, 1e-9) * 100.0, u, dn, rgb_to_hex(rgb), rgb[0], rgb[1], rgb[2]))
    outs["stops_csv"] = csv_path

    qgis_sidecar_status = "not_applicable"
    qgis_sidecar_target = None
    if "qgis" in selected:
        outs["qgis_qml"], outs["qgis_txt"] = export_qgis(out_dir, stem, stops, stem + "_" + palette.name)
        if not args.no_qgis_sidecar:
            sidecar_qml = os.path.splitext(dem_path)[0] + ".qml"
            qgis_sidecar_target = sidecar_qml
            if not os.path.exists(sidecar_qml):
                shutil.copyfile(outs["qgis_qml"], sidecar_qml)
                outs["qgis_sidecar_qml"] = sidecar_qml
                qgis_sidecar_status = "created"
            elif args.overwrite_sidecar_qml == "yes":
                shutil.copyfile(outs["qgis_qml"], sidecar_qml)
                outs["qgis_sidecar_qml"] = sidecar_qml
                qgis_sidecar_status = "overwritten"
            elif args.overwrite_sidecar_qml == "no":
                qgis_sidecar_status = "skipped_existing"
            else:
                if sys.stdin is not None and sys.stdin.isatty():
                    try:
                        ans = raw_input("[提示] 原 DEM 同目录已存在同名 .qml，是否覆盖？[y/N]: ").strip().lower()
                    except Exception:
                        ans = ""
                    if ans in ("y", "yes"):
                        shutil.copyfile(outs["qgis_qml"], sidecar_qml)
                        outs["qgis_sidecar_qml"] = sidecar_qml
                        qgis_sidecar_status = "overwritten"
                    else:
                        qgis_sidecar_status = "skipped_existing"
                else:
                    qgis_sidecar_status = "exists_needs_confirmation"
        else:
            qgis_sidecar_status = "disabled"
    if "arcgispro" in selected:
        outs["arcgis_pro_lyrx"] = export_pro_lyrx(out_dir, stem, dem_path, stops, z_min, z_max, z_mean, z_std)
    if "arcmap" in selected:
        outs["arcmap_mapped_tif"], outs["arcmap_clr"], outs["arcmap_precolored_rgb_tif"] = export_arcmap_arcpy(
            out_dir, stem, dem_arr, mask, meta, stops, palette
        )

    hs = compute_hillshade(dem_arr, mask, meta)
    comp_png = os.path.join(out_dir, stem + "_固定vs自适应对比图.png")
    render_preview_mpl(comp_png, stem, dem_arr, mask, hs, palette, stops, z_min, z_max, u_b, u_t, alpha_v)
    outs["comparison_png"] = comp_png

    guide_lines = [
        "# %s · GIS荟地形调色带 使用说明（ArcMap Py2.7 零下载版）" % stem,
        "",
        "- 参考色带：%s" % palette.name,
        "- 地貌判定：%s（%.0f ~ %.0f m）" % (t_label, z_min, z_max),
    ]
    if "qgis" in selected:
        if qgis_sidecar_status in ("created", "overwritten") and "qgis_sidecar_qml" in outs:
            guide_lines += [
                "", "## QGIS 导入步骤",
                "1. 已在原 DEM 同目录自动生成同名 `%s`，直接把原 DEM 拖入 QGIS 即自动应用样式。" % os.path.basename(outs["qgis_sidecar_qml"]),
                "2. 本目录同步保留备份 `%s`，也可在拖入原 DEM 后将其拖到图层面板该图层上加载。" % os.path.basename(outs["qgis_qml"]),
            ]
        elif qgis_sidecar_status in ("exists_needs_confirmation", "skipped_existing"):
            guide_lines += [
                "", "## QGIS 导入步骤",
                "1. 原 DEM 同目录已存在同名 `%s`，本次未覆盖；如需自动生效请确认覆盖后加 `--overwrite-sidecar-qml yes` 重跑。" % os.path.basename(qgis_sidecar_target),
                "2. 或先拖入原 DEM，再把本目录 `%s` 拖到图层面板该图层上加载（单独拖 `.qml` 进空白画布不会加载 DEM）。" % os.path.basename(outs["qgis_qml"]),
            ]
        else:
            guide_lines += [
                "", "## QGIS 导入步骤",
                "1. 将 `%s` 复制到原 DEM 同目录改为与 DEM 同名，拖入原 DEM 即自动应用；或拖入原 DEM 后将 `.qml` 拖到该图层上加载。" % os.path.basename(outs["qgis_qml"]),
            ]
    if "arcgispro" in selected:
        guide_lines += [
            "", "## ArcGIS Pro 导入步骤（可直拖或配合原 DEM）",
            "1. 原 DEM 未移动时可直接将 `%s` 拖入地图；若移动过原 DEM，先拖入原 DEM 再在「栅格图层 → 符号系统 → 导入符号系统」选择它。" % os.path.basename(outs["arcgis_pro_lyrx"]),
        ]
    if "arcmap" in selected:
        guide_lines += [
            "", "## ArcMap 10.x 使用步骤（可直接拖入）",
            "1. 直接拖入真彩底图 `%s` 即可显示；或保持 `%s` 与旁边同名 `.clr` 在同目录后直接拖入自动按 Colormap 显示。" % (os.path.basename(outs["arcmap_precolored_rgb_tif"]), os.path.basename(outs["arcmap_mapped_tif"])),
            "2. 上述文件仅作视觉底图，查海拔/提等高线/算坡度请使用原始 DEM。",
        ]
    guide_path = os.path.join(out_dir, "使用说明.md")
    with codecs.open(guide_path, "w", "utf-8") as f:
        f.write("\n".join(guide_lines) + "\n")
    outs["usage_guide_md"] = guide_path

    rep_path = os.path.join(out_dir, stem + "_元数据报告.json")
    with codecs.open(rep_path, "w", "utf-8") as f:
        f.write(json.dumps({
            "skill_name": "GIS荟地形调色带", "name": stem, "raster_backend": "arcmap_py27_arcpy",
            "selected_softwares": selected, "qgis_sidecar_status": qgis_sidecar_status,
            "qgis_sidecar_target": qgis_sidecar_target, "palette_id": palette.id,
            "palette_name": palette.name, "outputs": outs
        }, ensure_ascii=False, indent=2) + "\n")

    safe_print("[OK] %s 生成完成（后端：ArcMap Python 2.7 + arcpy 零下载）" % stem)
    safe_print("  输出目录: %s" % out_dir)
    safe_print("  对比预览图: %s" % os.path.basename(comp_png))
    safe_print("  专属使用说明: 使用说明.md")
    if "qgis_qml" in outs:
        if qgis_sidecar_status in ("created", "overwritten") and "qgis_sidecar_qml" in outs:
            safe_print("  QGIS 使用方式: 已在原 DEM 旁生成同级同名 %s，直接把原 DEM 拖入 QGIS 即自动应用样式！" % os.path.basename(outs["qgis_sidecar_qml"]))
        elif qgis_sidecar_status == "exists_needs_confirmation":
            safe_print("  QGIS [需确认覆盖]: 原 DEM 旁已存在同名 %s，本次未覆盖，请询问用户是否覆盖" % qgis_sidecar_target)
        else:
            safe_print("  QGIS 使用方式: 拖原 DEM 后将 %s 拖到图层面板该图层上加载" % os.path.basename(outs["qgis_qml"]))
    if "arcgis_pro_lyrx" in outs:
        safe_print("  ArcGIS Pro 使用方式: 原 DEM 未移动可直接拖入 %s；移动过则先拖原 DEM 再导入符号系统" % os.path.basename(outs["arcgis_pro_lyrx"]))
    if "arcmap_mapped_tif" in outs:
        safe_print("  ArcMap 使用方式: 直接拖入 %s，或保持 %s 与同名 .clr 在同目录后直接拖入" % (os.path.basename(outs["arcmap_precolored_rgb_tif"]), os.path.basename(outs["arcmap_mapped_tif"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
