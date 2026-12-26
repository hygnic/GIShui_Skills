from collections import Counter
import math
import os
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal, ogr
from pyproj import CRS, Transformer
import shapely as sh
from shapely import affinity
from shapely.ops import transform

from fields import Attributes, field_key
from geometry_check import check_geometry
from report import Report, SPATIAL_DIR
from settings import load_rules
from topology import Feature, check_layer, compare


KINDS = {ogr.wkbPoint: "点", ogr.wkbMultiPoint: "点", ogr.wkbLineString: "线",
         ogr.wkbMultiLineString: "线", ogr.wkbPolygon: "面", ogr.wkbMultiPolygon: "面"}
DATA_ERRORS = (RuntimeError, ValueError, OSError, sh.errors.GEOSException)


def label_type(code):
    return KINDS.get(ogr.GT_Flatten(ogr.GT_GetLinear(code)), "其他")


def identifiers(name):
    return {name.casefold(), name.rsplit("/", 1)[-1].casefold()}


def matching(rules, name):
    return [(n, cfg) for n, cfg in rules["layers"].items() if n.casefold() in identifiers(name)]


class Layer:
    def __init__(self, report, name):
        self.report = report
        self.name = name
        self.rules = report.rules
        self.t = self.rules["thresholds"]
        self.full = self.rules["mode"] == "full"
        self.spec = {}
        basename = name.rsplit("/", 1)[-1]
        if self.rules["profile"] == "land-survey" and basename in ("地类图斑", "地类图斑更新层"):
            code = "DLTB" if basename == "地类图斑" else "DLTBGX"
            self.spec.update(self.rules["layers"][code])
        for _, spec in sorted(matching(self.rules, name), key=lambda item: len(item[0])):
            self.spec.update(spec)
        self.kind = "未知"
        self.features = []
        self.incomplete = False
        self.crs = None
        self.scale = None
        self.forward = self.inverse = None
        self.info = dict(name=name, type=self.kind, features=0, crs="未知", measure="不可用",
                         counts=Counter(), by_rule=Counter(), skipped=[], status="完成", rules=self.spec,
                         extent=None, field_count=0, indexed=0)
        report.data["layers"].append(self.info)

    def issue(self, *args, **kwargs):
        self.report.issue(self, *args, **kwargs)

    def skip(self, text):
        if text not in self.info["skipped"]:
            self.info["skipped"].append(text)

    def failed(self, message):
        self.incomplete = True
        self.info["status"] = "部分完成"
        self.skip(message)

    def set_reference(self, layer):
        bounds = layer.GetExtent(force=0, can_return_null=1)
        if bounds and all(map(math.isfinite, bounds)):
            self.info["extent"] = [bounds[0], bounds[2], bounds[1], bounds[3]]
        reference = layer.GetSpatialRef()
        if reference:
            try:
                self.crs = CRS.from_wkt(reference.ExportToWkt()).to_2d()
            except RuntimeError as exc:
                self.skip(f"空间参考解析失败 · {exc}")
        if not self.crs:
            self.issue("S01")
        else:
            crs = self.crs
            self.info["crs"] = crs.to_string()
            if "land_code" in self.spec:
                operation = crs.coordinate_operation
                if (not crs.is_projected or not crs.geodetic_crs or crs.geodetic_crs.to_epsg() != 4490
                        or not operation or operation.method_name != "Transverse Mercator"):
                    self.issue("GT04", value=self.info["crs"], limit="CGCS2000、横轴墨卡托投影族")
            if crs.is_projected and crs.axis_info:
                factor = crs.axis_info[0].unit_conversion_factor
                if math.isfinite(factor) and factor > 0:
                    self.scale = factor
                    self.info["measure"] = f"投影平面 · 1 单位 = {factor:g} m"
            elif crs.is_geographic:
                bounds = bounds or layer.GetExtent(can_return_null=1)
                if bounds:
                    west, east, south, north = bounds
                    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
                        self.issue("S03", value=str(bounds), limit="经度 ±180°，纬度 ±90°")
                    elif east-west <= 6 and north-south <= 6 and abs(crs.axis_info[0].unit_conversion_factor - math.pi/180) < 1e-10:
                        lon, lat = (west+east)/2, (south+north)/2
                        ell = crs.ellipsoid
                        proj = CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +a={ell.semi_major_metre} +b={ell.semi_minor_metre} +units=m")
                        self.forward = Transformer.from_crs(crs, proj, always_xy=True).transform
                        self.inverse = Transformer.from_crs(proj, crs, always_xy=True).transform
                        self.info["measure"] = f"局部等距方位投影近似 · 中心 {lon:.6f}, {lat:.6f}"
        if self.scale is None and self.forward is None:
            self.skip("无可靠米制量算条件（空间参考缺失、单位异常或经纬跨度超过 6°），跳过角度、距离、面积及相应模板阈值")

    def meters(self, geom):
        if self.scale == 1:
            return geom
        if self.scale:
            return affinity.scale(geom, xfact=self.scale, yfact=self.scale, origin=(0, 0))
        if self.forward:
            result = transform(self.forward, geom)
            if np.isfinite(sh.get_coordinates(result)).all():
                return result
            self.skip("部分坐标无法投影，相关量算已跳过")
        return None

    def native(self, geom):
        if self.scale == 1:
            return geom
        if self.scale:
            return affinity.scale(geom, xfact=1/self.scale, yfact=1/self.scale, origin=(0, 0))
        return transform(self.inverse, geom)


def components(raw):
    for i in range(raw.GetGeometryCount()):
        yield raw.GetGeometryRef(i)


def bad_m(geom):
    if geom.GetGeometryCount():
        return any(bad_m(part) for part in components(geom))
    return any(not math.isfinite(geom.GetM(i)) or geom.GetM(i) < -1e38 for i in range(geom.GetPointCount()))


def read_geometry(ctx, feature):
    fid = feature.GetFID()
    raw = feature.GetGeometryRef()
    if raw is None:
        ctx.issue("G01", fid)
        return None
    if raw.IsEmpty():
        ctx.issue("G02", fid)
        return None
    if raw.HasCurveGeometry(1):
        ctx.failed("真曲线保留原状，涉及该记录的二维几何规则未执行")
        ctx.issue("G04", fid, value="真曲线超出直线段检查范围", level="提示")
        return None
    if label_type(raw.GetGeometryType()) != ctx.kind:
        ctx.issue("G04", fid, value=raw.GetGeometryName(), limit=ctx.kind)
        return None
    if ctx.kind == "面":
        polys = components(raw) if raw.GetGeometryName() == "MULTIPOLYGON" else [raw]
        for poly in polys:
            for ring in components(poly):
                count = ring.GetPointCount()
                if count and ring.GetPoint_2D(0) != ring.GetPoint_2D(count-1):
                    ctx.issue("A08", fid, sh.Point(ring.GetPoint_2D(0)))
                    return None
    try:
        shape = sh.from_wkb(bytes(raw.ExportToIsoWkb()))
    except sh.errors.GEOSException as exc:
        ctx.issue("G03", fid, value=str(exc))
        return None
    if not np.isfinite(sh.get_coordinates(shape)).all():
        ctx.issue("G05", fid)
        return None
    if raw.Is3D() and not np.isfinite(sh.get_coordinates(shape, include_z=True)[:, 2]).all():
        ctx.issue("G10", fid, sh.force_2d(shape), "Z 值非有限")
    if raw.IsMeasured() and bad_m(raw):
        ctx.issue("G10", fid, sh.force_2d(shape), "M 值缺失或无效")
    return sh.force_2d(shape) if raw.Is3D() or raw.IsMeasured() else shape


def scan(ctx, ds, layer):
    ctx.kind = label_type(layer.GetGeomType())
    ctx.info["type"] = ctx.kind
    if ctx.kind == "其他":
        ctx.failed(f"暂不支持 {ogr.GeometryTypeToName(layer.GetGeomType())}")
        return
    if "land_code" in ctx.spec and ctx.kind != "面":
        ctx.spec.pop("land_code")
        ctx.failed("国土图斑模板需要面图层，该层仅执行适用的通用规则")
    ctx.set_reference(layer)
    attrs = Attributes(ctx, ds, layer)
    land = field_key(ctx.spec.get("land_code", ""))
    level = field_key(ctx.spec.get("level_field", ""))
    layer.ResetReading()
    for feature in layer:
        fid = feature.GetFID()
        ctx.info["features"] += 1
        try:
            geom = read_geometry(ctx, feature)
            values = attrs.check(feature, geom)
            if geom is None:
                ctx.incomplete = True
                continue
            metric = ctx.meters(geom)
            if check_geometry(ctx, fid, geom, metric, str(values.get(land, ""))):
                attrs.measure(fid, geom, metric, values)
                ctx.features.append(Feature(fid, geom, metric, str(values.get(level, ""))))
            else:
                ctx.incomplete = True
        except (sh.errors.GEOSException, ValueError) as exc:
            ctx.issue("G03", fid, value=str(exc))
            ctx.failed("部分记录的几何运算失败，相关拓扑未执行")
        if ctx.info["features"] % 50000 == 0:
            print(f"  已读 {ctx.info['features']:,} 条", file=sys.stderr, flush=True)
    if not ctx.info["features"]:
        ctx.info["extent"] = None
        ctx.issue("F04")
        ctx.skip("空图层，未执行要素检查")
    if ctx.incomplete:
        ctx.skip("空、无效或未解析的几何已从层间及层内空间比较中排除")
    ctx.info["indexed"] = len(ctx.features)
    check_layer(ctx)


def check_files(ctx, path):
    files = {p.suffix.lower(): p for p in path.parent.iterdir()
             if p.stem.casefold() == path.stem.casefold() and p.is_file() and not is_link(p)}
    missing = sorted({".shp", ".shx", ".dbf"} - files.keys())
    if missing:
        ctx.issue("F02", value="、".join(missing))
        ctx.failed("核心组件缺失，未读取该层")
        return False
    optional = sorted({".prj", ".cpg"} - files.keys())
    if optional:
        ctx.issue("F03", value="、".join(optional))
    length = files[".shx"].stat().st_size
    with files[".dbf"].open("rb") as stream:
        header = stream.read(8)
    if length < 100 or (length-100) % 8 or len(header) < 8:
        raise ValueError("SHX 或 DBF 文件头损坏")
    shp_count, dbf_count = (length-100)//8, int.from_bytes(header[4:8], "little")
    if shp_count != dbf_count:
        ctx.issue("F05", value=f"SHX {shp_count}，DBF {dbf_count}")
        ctx.failed("记录数不一致，部分属性可能错位")
    return True


def discover(source, recursive):
    if source.is_file():
        if source.suffix.lower() != ".shp":
            raise ValueError("单文件输入请使用 .shp")
        return [(source.stem, source)]
    result = []
    def unreadable(exc):
        raise exc
    for parent, folders, files in os.walk(source, onerror=unreadable):
        # 扫描上级目录时跳过快检自身的历史定位成果。
        if SPATIAL_DIR in folders and "04_质检摘要.json" in files and "05_本次质检规则.json" in files:
            folders.remove(SPATIAL_DIR)
        folders[:] = sorted(n for n in folders if recursive and not n.lower().endswith(".gdb")
                            and not is_link(Path(parent) / n))
        objects = {}
        for name in sorted(files):
            f = Path(parent) / name
            if f.suffix.lower() in (".shp", ".shx") and not is_link(f):
                if f.suffix.lower() == ".shp" or f.stem.casefold() not in objects:
                    objects[f.stem.casefold()] = f
        for f in objects.values():
            result.append((f.relative_to(source).with_suffix("").as_posix(), f))
    if not result:
        raise ValueError("目录内未找到 SHP 文件组，请直接指定 .gdb 目录或含 SHP 的文件夹")
    return result


def is_link(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def gdb_layers(ds):
    locations = {}
    root = ds.GetRootGroup()
    if root:
        for name in root.GetGroupNames() or []:
            group = root.OpenGroup(name)
            for item in group.GetVectorLayerNames() or []:
                locations[item] = f"{name}/{item}"
    result = []
    for i in range(ds.GetLayerCount()):
        layer = ds.GetLayer(i)
        name = layer.GetName()
        if ogr.GT_Flatten(layer.GetGeomType()) != ogr.wkbNone:
            result.append((locations.get(name, name), i))
    return result


def new_folder(source, output):
    if output is not None and (not output.strip() or Path(output).name in ("", "..")):
        raise ValueError("输出须为独立的新目录")
    default = source.with_name((source.stem if source.suffix.lower() in (".shp", ".gdb") else source.name) + "_质检结果")
    base = Path(output).resolve() if output else default
    if base == base.parent or base == source or source in base.parents or any(p.suffix.lower() == ".gdb" for p in (base, *base.parents)):
        raise ValueError("请在源目录及 GDB 外选择独立结果目录")
    for num in range(1, 10000):
        folder = base if num == 1 else base.with_name(f"{base.name}_{num:02}")
        try:
            folder.mkdir(parents=True, exist_ok=False)
            return folder
        except FileExistsError:
            continue
    raise OSError("结果目录同名次数过多")


def find_layer(contexts, name):
    exact = [c for c in contexts if name.casefold() == c.name.casefold()]
    found = exact or [c for c in contexts if name.casefold() in identifiers(c.name)]
    if len(found) != 1:
        raise ValueError(f"{name} 缺失或重名，请用图层相对路径")
    return found[0]


def batch_checks(contexts, report):
    rules, data = report.rules, report.data
    partial = False
    known = [c for c in contexts if c.crs]
    if any(not c.crs.equals(known[0].crs, ignore_axis_order=True) for c in known[1:]):
        for ctx in known:
            ctx.issue("S02", value=ctx.info["crs"])
    if rules["profile"] == "land-survey" and not any("land_code" in c.spec for c in contexts):
        data["skipped"].append("GT01 未匹配地类图斑层，请通过 layers 指定 land_code 字段")
        partial = True
    for name in rules["layers"]:
        if not any(name.casefold() in identifiers(c.name) for c in contexts):
            if name not in ("DLTB", "DLTBGX") or rules["profile"] != "land-survey":
                data["skipped"].append(f"未找到配置图层 {name}")
                partial = True
    if not rules["relations"]:
        data["skipped"].append("未指定参照层，跳过跨层覆盖、边界、互斥和点线关系检查")
    for rel in rules["relations"]:
        try:
            src = find_layer(contexts, rel["source"])
            target = find_layer(contexts, rel["target"])
            compare(src, target, rel["kind"])
            data["relations"].append(rel)
        except DATA_ERRORS as exc:
            data["skipped"].append(f"{rel['source']} → {rel['target']} {rel['kind']} · {exc}")
            partial = True
    return partial


def run(args, root, versions):
    rules = load_rules(args, root)
    source = Path(args.input).expanduser().resolve(strict=True)
    if source.parent == source or any(p.suffix.lower() == ".gdb" for p in source.parents):
        raise ValueError("请选择具体 SHP、文件夹或整个 .gdb")
    database = source.is_dir() and source.suffix.lower() == ".gdb"
    flags = gdal.OF_VECTOR | gdal.OF_READONLY
    db = None
    error = ""
    if database:
        try:
            db = gdal.OpenEx(str(source), flags, allowed_drivers=["OpenFileGDB"])
            layers = gdb_layers(db) if db else []
        except DATA_ERRORS as exc:
            layers, error = [], str(exc)
        if not layers:
            layers = [(source.name, None)]
            error = error or "无法打开 GDB 或无矢量要素类"
    else:
        layers = discover(source, not args.flat)
    dest = new_folder(source, args.output)
    print(f"输出 · {dest}", file=sys.stderr, flush=True)
    report = Report(dest, root, source, rules, versions)
    names = Counter(name.split("/")[-1].casefold() for name, _ in layers)
    related = {rel[k].casefold() for rel in rules["relations"] for k in ("source", "target")}
    contexts = []
    for i, (name, key) in enumerate(layers, 1):
        print(f"[{i}/{len(layers)}] {name}", file=sys.stderr, flush=True)
        ctx = Layer(report, name)
        contexts.append(ctx)
        if names[name.split("/")[-1].casefold()] > 1:
            ctx.issue("F06", value=name)
        try:
            if error:
                raise ValueError(error)
            if database:
                scan(ctx, db, db.GetLayer(key))
            elif check_files(ctx, key):
                ds = gdal.OpenEx(str(key), flags, allowed_drivers=["ESRI Shapefile"])
                if not ds:
                    raise ValueError("无法读取 SHP")
                scan(ctx, ds, ds.GetLayer(0))
                ds = None
        except DATA_ERRORS as exc:
            ctx.issue("F01", value=str(exc))
            ctx.failed(f"图层检查中断 · {exc}")
        if not identifiers(name).intersection(related):
            ctx.features.clear()
    partial = batch_checks(contexts, report) or any(c.info["status"] != "完成" for c in contexts)
    report.finish(partial)
    print(f"{report.data['status']} · {len(layers)} 层 · {report.data['features']} 条记录 · {report.data['issues']} 个问题\n{dest}")
    return 3 if partial else 0
