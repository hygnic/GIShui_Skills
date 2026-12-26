# -*- coding: utf-8 -*-
"""GIS荟地形调色带 · 交付包自动校验器（支持按所选软件校验与双栅格后端）。"""
from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Tuple

_BACKEND = "none"
try:
    import rasterio
    _BACKEND = "rasterio"
except Exception:
    try:
        from osgeo import gdal  # type: ignore
        gdal.UseExceptions()
        _BACKEND = "gdal"
    except Exception:
        pass


def check_qml(path: Path) -> List[str]:
    errs = []
    if not path.exists():
        return [f"缺失文件: {path}"]
    text = path.read_text(encoding="utf-8")
    if "<!DOCTYPE qgis" not in text:
        errs.append("QML 缺少 DOCTYPE qgis 声明")
    try:
        xml_str = "\n".join(line for line in text.splitlines() if not line.strip().startswith("<!DOCTYPE"))
        root = ET.fromstring(xml_str)
    except Exception as e:
        return [f"QML XML 解析失败: {e}"]

    rr = root.find(".//rasterrenderer")
    if rr is None or rr.attrib.get("type") != "singlebandpseudocolor":
        errs.append("QML 缺少 singlebandpseudocolor 渲染器")
    items = root.findall(".//colorrampshader/item")
    if len(items) < 3:
        errs.append(f"QML 色标节点过少: {len(items)}")
    prev_v = None
    for it in items:
        v = float(it.attrib["value"])
        if prev_v is not None and v <= prev_v:
            errs.append(f"QML 高程非严格递增: {prev_v} -> {v}")
            break
        prev_v = v
        c = it.attrib.get("color", "")
        if not (len(c) == 7 and c.startswith("#")):
            errs.append(f"QML 颜色格式异常: {c}")
            break
    return errs


def check_qgis_txt(path: Path) -> List[str]:
    errs = []
    if not path.exists():
        return [f"缺失文件: {path}"]
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines or lines[0] != "INTERPOLATION:INTERPOLATED":
        errs.append("QGIS txt 缺少 INTERPOLATION:INTERPOLATED 声明")
    data_lines = lines[1:]
    if len(data_lines) < 3:
        errs.append("QGIS txt 数据行过少")
    prev_v = None
    for ln in data_lines:
        parts = ln.split(",")
        if len(parts) < 5:
            errs.append(f"QGIS txt 列数不足: {ln}")
            break
        v = float(parts[0])
        if prev_v is not None and v <= prev_v:
            errs.append(f"QGIS txt 高程非严格递增: {prev_v} -> {v}")
            break
        prev_v = v
    return errs


def check_lyrx(path: Path) -> List[str]:
    errs = []
    if not path.exists():
        return [f"缺失文件: {path}"]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return [f"LYRX JSON 解析失败: {e}"]

    if doc.get("type") != "CIMLayerDocument":
        errs.append("LYRX 顶层 type 非 CIMLayerDocument")
    ldefs = doc.get("layerDefinitions", [])
    if not ldefs:
        return errs + ["LYRX 缺少 layerDefinitions"]
    layer = ldefs[0]
    dc = layer.get("dataConnection", {})
    ws = dc.get("workspaceConnectionString", "")
    if not ws.startswith("DATABASE=") or ws in ("DATABASE=.", "DATABASE=.."):
        errs.append(f"LYRX dataConnection 未使用绝对路径: {ws}")
    col = layer.get("colorizer", {})
    if col.get("type") != "CIMRasterStretchColorizer":
        errs.append("LYRX colorizer 非 CIMRasterStretchColorizer")
    if not col.get("useCustomStretchMinMax"):
        errs.append("LYRX 未启用 useCustomStretchMinMax")
    if col.get("customStretchMax", 0) <= col.get("customStretchMin", 0):
        errs.append("LYRX customStretchMax <= customStretchMin")
    ramp = col.get("colorRamp", {})
    if ramp.get("type") != "CIMMultipartColorRamp":
        errs.append("LYRX colorRamp 非 CIMMultipartColorRamp")
    ramps = ramp.get("colorRamps", [])
    weights = ramp.get("weights", [])
    if len(ramps) < 2 or len(ramps) != len(weights):
        errs.append(f"LYRX colorRamps({len(ramps)}) 与 weights({len(weights)}) 数量不匹配")
    else:
        wsum = sum(weights)
        if abs(wsum - 1.0) > 1e-5:
            errs.append(f"LYRX weights 总和不为 1.0: {wsum}")
        if any(w <= 0 for w in weights):
            errs.append("LYRX 存在非正权重")
        for r in ramps:
            for key in ("fromColor", "toColor"):
                vals = r.get(key, {}).get("values", [])
                if len(vals) != 4 or vals[3] != 100:
                    errs.append(f"LYRX {key} RGB+Alpha 异常（期望不透明 alpha=100）: {vals}")
                    break
    return errs


def check_arcmap_clr(path: Path) -> List[str]:
    errs = []
    if not path.exists():
        return [f"缺失文件: {path}"]
    raw = path.read_bytes()
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return ["Esri .clr 含非 ASCII 字符，ArcMap 可能拒读"]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ["Esri .clr 为空"]
    prev_val = -1
    for i, ln in enumerate(lines, 1):
        if ln.startswith("#") or ln.startswith(";"):
            errs.append(f"Esri .clr 第 {i} 行含注释符号，ArcMap 原生解析器不支持注释头")
            break
        parts = ln.split()
        if len(parts) != 4:
            errs.append(f"Esri .clr 第 {i} 行列数非 4: {ln}")
            break
        try:
            v, r, g, b = (int(x) for x in parts)
        except ValueError:
            errs.append(f"Esri .clr 第 {i} 行含非整数（如浮点）: {ln}")
            break
        if v < 0:
            errs.append(f"Esri .clr 第 {i} 行含负整数 {v}（ArcMap Colormap 仅接受非负整数）")
            break
        if v <= prev_val:
            errs.append(f"Esri .clr 第 {i} 行非严格升序: {prev_val} -> {v}")
            break
        if not (0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255):
            errs.append(f"Esri .clr 第 {i} 行 RGB 越界: {r},{g},{b}")
            break
        prev_val = v
    if not errs and (prev_val != 254 or len(lines) != 255):
        errs.append(f"Esri .clr 应覆盖连续 0..254（共 255 行），实际 {len(lines)} 行，末值 {prev_val}")
    return errs


def check_arcmap_rasters(mapped_tif: Path, rgb_tif: Path) -> List[str]:
    errs = []
    for label, fp in [("Mapped8bit", mapped_tif), ("PrecoloredRGB", rgb_tif)]:
        if not fp.exists():
            errs.append(f"缺失文件({label}): {fp}")
    if errs:
        return errs
    if _BACKEND == "none":
        return ["缺少 rasterio 或 osgeo.gdal，无法校验 GeoTIFF 结构"]

    if _BACKEND == "rasterio":
        with rasterio.open(mapped_tif) as src:
            m_crs, m_shape, m_tf = src.crs, (src.height, src.width), src.transform
            if src.count != 1 or src.dtypes[0] != "uint8":
                errs.append(f"Mapped8bit 应为单波段 uint8，实际为 {src.count}x{src.dtypes[0]}")
            if src.nodata != 255:
                errs.append(f"Mapped8bit nodata 应为 255，实际为 {src.nodata}")
            if src.crs is None:
                errs.append("Mapped8bit 缺少 CRS")
            try:
                if len(src.colormap(1)) < 255:
                    errs.append("Mapped8bit 内嵌色表条目不足")
            except Exception as e:
                errs.append(f"Mapped8bit 缺少内嵌色表: {e}")
            arr = src.read(1)
            valid = arr[arr != 255]
            if valid.size == 0 or int(valid.min()) < 0 or int(valid.max()) > 254:
                errs.append("Mapped8bit 有效像元越界或为空")
        with rasterio.open(rgb_tif) as src:
            if src.count != 3 or src.dtypes[0] != "uint8":
                errs.append(f"PrecoloredRGB 应为 3 波段 uint8，实际为 {src.count}x{src.dtypes[0]}")
            if src.crs is None:
                errs.append("PrecoloredRGB 缺少 CRS")
            if src.crs != m_crs or (src.height, src.width) != m_shape or src.transform != m_tf:
                errs.append("Mapped8bit 与 PrecoloredRGB 空间参考/尺寸/仿射变换不一致")
            if int(src.read().max()) == 0:
                errs.append("PrecoloredRGB 全黑")
    else:
        ds8 = gdal.Open(str(mapped_tif), gdal.GA_ReadOnly)
        ds3 = gdal.Open(str(rgb_tif), gdal.GA_ReadOnly)
        if ds8 is None or ds3 is None:
            return ["GDAL 打开 ArcMap GeoTIFF 失败"]
        if ds8.RasterCount != 1 or ds8.GetRasterBand(1).DataType != gdal.GDT_Byte:
            errs.append("Mapped8bit 应为单波段 Byte")
        if ds8.GetRasterBand(1).GetNoDataValue() != 255:
            errs.append("Mapped8bit nodata 应为 255")
        if not ds8.GetProjection():
            errs.append("Mapped8bit 缺少 CRS")
        ct = ds8.GetRasterBand(1).GetRasterColorTable()
        if ct is None or ct.GetCount() < 255:
            errs.append("Mapped8bit 缺少内嵌 ColorTable")
        if ds3.RasterCount != 3 or ds3.GetRasterBand(1).DataType != gdal.GDT_Byte:
            errs.append("PrecoloredRGB 应为 3 波段 Byte")
        if (ds8.RasterXSize, ds8.RasterYSize) != (ds3.RasterXSize, ds3.RasterYSize) or ds8.GetGeoTransform() != ds3.GetGeoTransform():
            errs.append("Mapped8bit 与 PrecoloredRGB 尺寸或仿射变换不一致")
        ds8 = ds3 = None
    return errs


def check_usage_guide(path: Path, selected_softwares: List[str]) -> List[str]:
    if not path.exists():
        return [f"缺失专属使用说明：{path}"]
    text = path.read_text(encoding="utf-8")
    errs = []
    markers = {
        "qgis": "## QGIS 导入步骤",
        "arcgispro": "## ArcGIS Pro 导入步骤",
        "arcmap": "## ArcMap 10.x 使用步骤",
    }
    for sw, heading in markers.items():
        if sw in selected_softwares and heading not in text:
            errs.append(f"使用说明.md 缺少已选软件章节：{heading}")
        if sw not in selected_softwares and heading in text:
            errs.append(f"使用说明.md 不应包含未选软件章节：{heading}")
    return errs


def _resolve_out(run_dir: Path, saved_path: str) -> Path:
    local = run_dir / Path(saved_path).name
    return local if local.exists() else Path(saved_path)


def validate_run_dir(run_dir: Path) -> Tuple[bool, List[str]]:
    reports = list(run_dir.glob("*_元数据报告.json"))
    if not reports:
        return False, [f"目录中找不到 *_元数据报告.json: {run_dir}"]
    rep = json.loads(reports[0].read_text(encoding="utf-8"))
    outs = rep["outputs"]
    selected = rep.get("selected_softwares", ["qgis", "arcgispro", "arcmap"])

    all_errs: List[str] = []
    if "qgis" in selected:
        all_errs.extend(check_qml(_resolve_out(run_dir, outs["qgis_qml"])))
        all_errs.extend(check_qgis_txt(_resolve_out(run_dir, outs["qgis_txt"])))
        if "qgis_sidecar_qml" in outs:
            sc_p = Path(outs["qgis_sidecar_qml"])
            if sc_p.exists():
                all_errs.extend(check_qml(sc_p))
    if "arcgispro" in selected:
        all_errs.extend(check_lyrx(_resolve_out(run_dir, outs["arcgis_pro_lyrx"])))
    if "arcmap" in selected:
        all_errs.extend(check_arcmap_clr(_resolve_out(run_dir, outs["arcmap_clr"])))
        all_errs.extend(
            check_arcmap_rasters(
                _resolve_out(run_dir, outs["arcmap_mapped_tif"]),
                _resolve_out(run_dir, outs["arcmap_precolored_rgb_tif"]),
            )
        )
    all_errs.extend(check_usage_guide(_resolve_out(run_dir, outs["usage_guide_md"]), selected))
    for k in ("comparison_png", "legend_png", "stops_csv"):
        if not _resolve_out(run_dir, outs[k]).exists():
            all_errs.append(f"缺失交付物({k}): {outs[k]}")
    return (len(all_errs) == 0), all_errs


def main() -> int:
    ap = argparse.ArgumentParser(description="校验 GIS荟地形调色带 交付包")
    ap.add_argument("dirs", nargs="+", help="一个或多个输出目录")
    args = ap.parse_args()

    failed = False
    for d in args.dirs:
        p = Path(d)
        ok, errs = validate_run_dir(p)
        if ok:
            print(f"[PASS] {p.name}")
        else:
            failed = True
            print(f"[FAIL] {p.name}")
            for e in errs:
                print(f"  - {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
