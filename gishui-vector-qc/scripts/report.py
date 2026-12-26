import collections
from datetime import datetime
from html import escape
import json
import math
from pathlib import Path
import re
import tempfile
import time

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from osgeo import ogr, osr
import shapely as sh


# 每条规则的缺省等级、名称与可执行的复核建议。
CATALOG = {
    "F01": ("错误", "读取失败", "检查文件完整性和读取权限，重新导出受损数据。"),
    "F02": ("错误", "SHP 组件缺失", "向交付方索取完整同名文件组。"),
    "F03": ("提示", "投影或编码说明缺失", "核实 .prj 和 .cpg，确认数据来源与字符集。"),
    "F04": ("提示", "空图层", "对照成果目录核实是否允许空层。"),
    "F05": ("错误", "记录数不一致", "核对 SHX 索引与 DBF 记录数。"),
    "F06": ("警告", "同名图层", "用相对路径区分数据来源。"),
    "S01": ("警告", "空间参考未知", "向数据提供方确认原始坐标系和单位。"),
    "S02": ("提示", "批次含多种坐标系", "核实是否需要统一投影。"),
    "S03": ("警告", "坐标与定义疑似不符", "核对坐标轴顺序、中央经线和单位。"),
    "G01": ("错误", "空几何记录", "按源 ID 核实缺失的空间对象。"),
    "G02": ("错误", "几何内容为空", "检查源数据的几何构造。"),
    "G03": ("错误", "无效几何", "检查环、部件和退化几何。"),
    "G04": ("错误", "几何类型不符", "核对图层声明与要素类型。"),
    "G05": ("错误", "非有限 XY 坐标", "按源 ID 核对坐标记录。"),
    "G06": ("警告", "连续重复节点", "核对相邻节点和零长边。"),
    "G07": ("错误", "有效顶点不足", "核实线或环所需的不同顶点。"),
    "G08": ("错误", "零长度或零面积", "检查折返、塌陷或共线的几何。"),
    "G09": ("提示", "多部件要素", "核实业务是否允许一个记录对应多个部件。"),
    "G10": ("警告", "Z/M 值异常", "核对维度、无测值标识或高程。"),
    "G11": ("警告", "重复要素", "比较两个源 ID 的属性和业务标识。"),
    "V01": ("警告", "尖锐角", "核对转折点位置及相邻边。"),
    "V02": ("警告", "局部尖刺", "检查细长凸出是否源自勾绘误差。"),
    "V03": ("警告", "内凹尖角", "核对凹口与相邻地物边线。"),
    "V04": ("警告", "线段折返", "检查反向重复采集的路径。"),
    "V05": ("警告", "极短边", "核对比例尺及节点捕捉精度。"),
    "V06": ("提示", "共线中间节点", "先确认该点是否为公共边或属性分段节点。"),
    "V07": ("提示", "局部节点密集", "对照比例尺检查连续短边。"),
    "V08": ("提示", "连续锯齿疑点", "核实局部折线是否符合真实地物。"),
    "P01": ("警告", "点位重合", "核实同址多条记录是否合理。"),
    "P02": ("提示", "近邻点", "核实采样精度与独立点位。"),
    "L01": ("警告", "线自相交", "检查同层或立体交叉的业务含义。"),
    "L02": ("警告", "线自重叠", "核实重复采集的线段。"),
    "L03": ("警告", "线间重叠", "核对共线区段和层级。"),
    "L04": ("提示", "悬挂端点", "确认尽头路、源头或裁切边缘是否合理。"),
    "L05": ("提示", "疑似伪节点", "核对连接两条线处的属性与分段需要。"),
    "L06": ("警告", "疑似过冲", "核对交点至末端的短尾线。"),
    "L07": ("警告", "疑似欠伸", "核实端点与目标线是否需要连接。"),
    "L08": ("提示", "交点缺少分段", "核对桥隧、层级和网络连通需求。"),
    "L09": ("提示", "孤立线", "检查整条线是否应接入线网。"),
    "A01": ("错误", "面自相交", "检查自交位置及相邻环。"),
    "A02": ("警告", "面部分重叠", "核对重叠区域的归属。"),
    "A04": ("警告", "面间封闭缝隙", "对照覆盖范围及允许留空的区域。"),
    "A05": ("提示", "内环或孔洞", "核对扣除范围、飞地或岛状地物。"),
    "A06": ("警告", "碎小图斑", "按地类和最小上图面积复核。"),
    "A07": ("警告", "狭长图斑", "结合地物类型核对形状。"),
    "A08": ("错误", "环未闭合", "检查原始环首尾坐标。"),
    "A09": ("警告", "面包含重叠", "确认同层面能否嵌套。"),
    "A10": ("提示", "公共边节点不匹配", "核对共边节点的对应关系。"),
    "T01": ("错误", "超出指定范围", "检查超界部分及参照图层。"),
    "T02": ("错误", "指定范围漏覆盖", "核查缺口、边缘及允许空缺范围。"),
    "T03": ("错误", "跨层禁止重叠", "核实指定互斥图层交叠区。"),
    "T04": ("错误", "未贴合目标边界", "核对界线与目标面的真实边界。"),
    "P04": ("错误", "点未落在线上", "核对目标线与点位。"),
    "P05": ("错误", "点未落在线端点", "核对线端节点。"),
    "D01": ("错误", "缺少必填字段或值", "按字段约定补核原始记录。"),
    "D02": ("错误", "标识重复", "核对两个源 ID 的标识值和唯一性范围。"),
    "D03": ("错误", "字段结构不符", "对照模板核对字段定义。"),
    "D04": ("错误", "值域或取值异常", "核查字段值、编码字典和有效范围。"),
    "D05": ("提示", "文本格式疑点", "核对原始编码、首尾空白及不可见字符。"),
    "C01": ("警告", "面积字段差异", "确认面积单位、扣除规则和计算口径。"),
    "C02": ("警告", "长度字段差异", "确认长度单位和量算方法。"),
    "GT01": ("警告", "三调不规则图斑疑点", "按三调修订稿 10.3.2.4 核实地类、面积周长比和尖角。"),
    "GT02": ("警告", "图斑面积收支不符", "核实平差后图斑面积、扣除面积与地类面积。"),
    "GT03": ("警告", "扣除系数与面积不符", "核实扣除系数、扣除面积和舍入规则。"),
    "GT04": ("警告", "国土调查坐标系疑点", "核实 2000 国家大地坐标系和高斯投影参数。"),
}
LEVELS = ("错误", "警告", "提示")
HEADERS = ["问题ID", "等级", "规则", "问题", "源图层", "源ID", "关联对象", "实测值 / 说明", "判定条件", "定位X", "定位Y", "坐标系", "复核建议"]
SPATIAL_DIR = "03_错误定位"
SHAPES = [("错误点", ogr.wkbPoint), ("错误线", ogr.wkbLineString), ("错误面", ogr.wkbPolygon)]
# 与 Excel 列顺序一致。DBF 字符串按 UTF-8 字节计宽，ID 使用文本保留原值。
DBF_FIELDS = [
    ("issue_id", 20, 0), ("severity", 8, 0), ("rule_id", 8, 0), ("problem", 64, 0),
    ("src_layer", 254, 0), ("src_id", 24, 0), ("related", 254, 0), ("observed", 254, 0),
    ("criterion", 254, 0), ("loc_x", 24, 12), ("loc_y", 24, 12), ("crs_name", 254, 0),
    ("advice", 254, 0),
]


class SpatialOutputError(Exception):
    """输出失败应中止任务，避免被记作源图层读取错误。"""


def clean(text):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "�", str(text))[:32000]


def append(sheet, values, heading=False):
    cells = []
    for value in values:
        cell = WriteOnlyCell(sheet, value=value)
        if isinstance(value, str):
            cell.data_type = "s"  # 数据中的等号保持为普通文本
        if heading:
            cell.fill = PatternFill("solid", fgColor="124945")
            cell.font = Font(color="FFFFFF", bold=True)
        cells.append(cell)
    sheet.append(cells)


def new_sheet(book, name, header, widths):
    sheet = book.create_sheet(name)
    sheet.freeze_panes = "A2"
    for i, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    append(sheet, header, True)
    return sheet


def separated(shape):
    if shape.geom_type in ("GeometryCollection", "MultiPoint"):
        for part in shape.geoms:
            yield from separated(part)
    elif not shape.is_empty:
        yield shape


def mini_paths(shape):
    """Return a bounded number of coordinates for the report's offline preview."""
    if shape.geom_type == "Polygon":
        shape = shape.boundary
    if hasattr(shape, "geoms"):
        return [p for part in list(shape.geoms)[:6] for p in mini_paths(part)][:8]
    coords = sh.get_coordinates(shape)
    step = max(1, math.ceil(len(coords) / 120))
    return [coords[::step].tolist() + coords[-1:].tolist()]


class Report:
    def __init__(self, folder, root, source, rules, versions):
        self.start = time.monotonic()
        self.folder = folder
        self.root = root
        self.rules = rules
        self.data = dict(input=str(source), time=datetime.now().astimezone().isoformat(timespec="seconds"),
                         versions=versions, mode=rules["mode"], profile=rules["profile"], name=rules["name"],
                         layers=[], skipped=[], relations=[], counts=collections.Counter(), by_rule={},
                         issues=0, located=0, spatial_records=0, spatial_layers={}, previews=[])
        tempfile.tempdir = str(folder)
        self.book = Workbook(write_only=True)
        self.index = new_sheet(self.book, "图层汇总", ["图层", "类型", "已读要素", *LEVELS, "坐标系", "量算", "未检及说明",
                                              "字段数", "已入空间索引", "范围 Xmin Ymin Xmax Ymax", "国土专项实检量"],
                               [36, 20, 16, 12, 12, 12, 38, 40, 90, 12, 18, 60, 56])
        self.pages = 0
        self.new_page()
        self.spatial_dir = folder / SPATIAL_DIR
        self.ds = ogr.GetDriverByName("ESRI Shapefile").CreateDataSource(str(self.spatial_dir))
        if self.ds is None:
            raise OSError(f"无法创建定位目录 {self.spatial_dir}")
        self.crs_groups = {}
        self.layers = {}
        self.examples = set()

    def new_page(self):
        self.pages += 1
        self.sheet = new_sheet(self.book, f"问题明细{self.pages}", HEADERS,
                               [13, 10, 10, 24, 34, 18, 25, 56, 38, 23, 23, 32, 52])

    def spatial_layer(self, ctx, dim):
        # 缺少投影时各源层单列，避免将无关坐标拼进同一图层。
        key = ctx.info["crs"] if ctx.crs else (None, ctx.name)
        group = self.crs_groups.setdefault(key, len(self.crs_groups) + 1)
        if (group, dim) in self.layers:
            return self.layers[group, dim]
        name, kind = SHAPES[dim]
        if group > 1:
            name += f"_{group}"
        ref = None
        if ctx.crs:
            ref = osr.SpatialReference()
            ref.ImportFromWkt(ctx.crs.to_wkt())
            ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        layer = self.ds.CreateLayer(name, ref, kind, options=["ENCODING=UTF-8", "2GB_LIMIT=YES", "RESIZE=YES"])
        if layer is None:
            raise OSError(f"无法创建 {name}.shp")
        for field, width, precision in DBF_FIELDS:
            definition = ogr.FieldDefn(field, ogr.OFTReal if precision else ogr.OFTString)
            definition.SetWidth(width)
            if precision:
                definition.SetPrecision(precision)
            if layer.CreateField(definition) != ogr.OGRERR_NONE:
                raise OSError(f"无法创建 {name}.dbf 字段 {field}")
        info = dict(crs=ctx.info["crs"], records=0, shortened=0)
        self.data["spatial_layers"][name + ".shp"] = info
        self.layers[group, dim] = layer, info
        return layer, info

    def locate(self, ctx, item, values):
        dim = int(sh.get_dimensions(item))
        layer, info = self.spatial_layer(ctx, dim)
        geom = ogr.CreateGeometryFromWkb(sh.to_wkb(item, output_dimension=2))
        row = ogr.Feature(layer.GetLayerDefn())
        row.SetGeometry(geom)
        shortened = False
        for i, value in enumerate(values):
            _, width, precision = DBF_FIELDS[i]
            if not precision:
                encoded = value.encode("utf-8")
                if len(encoded) > width:
                    value = encoded[:width - 3].decode("utf-8", errors="ignore") + "…"
                    shortened = True
            row.SetField(i, value)
        if layer.CreateFeature(row) != ogr.OGRERR_NONE:
            raise OSError(f"{layer.GetName()} 写入问题 {values[0]} 失败")
        info["records"] += 1
        info["shortened"] += int(shortened)
        self.data["spatial_records"] += 1

    def issue(self, ctx, code, fid="", shape=None, value="", limit="", other="", level=None, context=None):
        default, title, advice = CATALOG[code]
        level = level or default
        data = self.data
        data["issues"] += 1
        ident = str(data["issues"])
        data["counts"][level] += 1
        ctx.info["counts"][level] += 1
        ctx.info["by_rule"][code] += 1
        tally = data["by_rule"].setdefault(code, {"name": title, "counts": collections.Counter(), "advice": advice})
        tally["counts"][level] += 1
        if shape is not None and (shape.is_empty or not all(map(math.isfinite, shape.bounds))):
            shape = None
        if shape is not None and not shape.is_valid:
            shape = next((sh.Point(p) for p in sh.get_coordinates(shape) if all(map(math.isfinite, p))), None)
        x = y = ""
        if shape is not None:
            point = shape.representative_point()
            x, y = point.x, point.y
        row = [ident, level, code, title, clean(ctx.name), clean(fid), clean(other), clean(value), clean(limit),
               x, y, clean(ctx.info["crs"]), advice]
        if data["issues"] > self.pages * 1000000:
            self.sheet.auto_filter.ref = "A1:M1000001"
            self.new_page()
        append(self.sheet, row)
        if shape is None:
            return
        try:
            for item in separated(shape):
                self.locate(ctx, item, row)
        except (OSError, RuntimeError, ValueError) as exc:
            raise SpatialOutputError(f"写入 {self.spatial_dir} 失败 · {exc}") from exc
        data["located"] += 1
        if code not in self.examples and len(self.examples) < 24:
            self.examples.add(code)
            background = mini_paths(context) if context is not None else []
            data["previews"].append(dict(row=row, shape=mini_paths(shape), background=background))

    def finish(self, partial):
        data = self.data
        data["features"] = sum(i["features"] for i in data["layers"])
        data["status"] = "部分完成" if partial else "完成"
        data["seconds"] = round(time.monotonic() - self.start, 2)
        for item in data["layers"]:
            append(self.index, [clean(item["name"]), item["type"], item["features"],
                                *(item["counts"][k] for k in LEVELS), clean(item["crs"]), item["measure"],
                                clean(" / ".join(item["skipped"])), item["field_count"], item["indexed"],
                                "  ".join(map(str, item["extent"] or [])),
                                "  ".join(f"{key}={n}" for key, n in item.get("land_checks", {}).items())])
        for note in data["skipped"]:
            append(self.index, ["全局", "", "", "", "", "", "", "", clean(note)])
        self.sheet.auto_filter.ref = f"A1:M{data['issues']-(self.pages-1)*1000000+1}"
        self.book.save(self.folder / "02_问题明细.xlsx")
        self.layers.clear()
        self.ds.FlushCache()
        self.ds = None
        for name, info in data["spatial_layers"].items():
            path = self.spatial_dir / name
            required = [".shp", ".shx", ".dbf", ".cpg"]
            if info["crs"] != "未知":
                required.append(".prj")
            for suffix in required:
                if not path.with_suffix(suffix).is_file():
                    raise OSError(f"定位图层缺少组件 {path.with_suffix(suffix)}")
            check = ogr.Open(str(path), 0)
            if not check or check.GetLayer(0).GetFeatureCount() != info["records"]:
                raise OSError(f"定位图层回读失败或记录数不一致 · {path}")
            check = None
        for name, obj in (("04_质检摘要.json", data), ("05_本次质检规则.json", self.rules)):
            (self.folder / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        page = (self.root / "assets/report.html").read_text(encoding="utf-8")
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
        page = page.replace("@@TITLE@@", escape(Path(data["input"]).name)).replace("@@DATA@@", payload)
        (self.folder / "01_质检报告.html").write_text(page, encoding="utf-8")
