from collections import defaultdict
from dataclasses import dataclass

import shapely as sh
from shapely.ops import nearest_points, substring

from geometry_check import parts


@dataclass(slots=True)
class Feature:
    fid: int
    geom: object
    metric: object
    level: str = ""


def split_features(items):
    result = []
    for feature in items:
        if not hasattr(feature.geom, "geoms"):
            result.append(feature)
            continue
        for i, geom in enumerate(feature.geom.geoms):
            if not geom.is_empty:
                metric = feature.metric.geoms[i] if feature.metric is not None else None
                result.append(Feature(feature.fid, geom, metric, feature.level))
    return result


def nearby(index, point, distance):
    x, y = point.x, point.y
    return sorted(index.query(sh.box(x-distance, y-distance, x+distance, y+distance)))


def point_checks(ctx, items):
    index = sh.STRtree([f.geom for f in items])
    near = sh.STRtree([f.metric for f in items])
    limit = ctx.t["near_point_m"]
    for i, f in enumerate(items):
        for j in sorted(index.query(f.geom, predicate="intersects")):
            if j < i:
                ctx.issue("P01", f.fid, f.geom, other=items[j].fid)
                break
        if f.metric is None or not limit:
            continue
        for j in nearby(near, f.metric, limit):
            if j >= i:
                continue
            dist = f.metric.distance(items[j].metric)
            if 0 < dist < limit:
                ctx.issue("P02", f.fid, f.geom, f"{dist:.6g} m", f"< {limit} m", items[j].fid)


def area_label(ctx, geom):
    m = ctx.meters(geom)
    return f"{m.area:.8g} m²" if m is not None else "原坐标系下存在交叠或空缺"


def gap_checks(ctx, items):
    polygons = [part for f in items for part in parts(f.geom)]
    if not polygons:
        return
    # Fill existing rings in a derived outline solely to distinguish inter-feature voids.
    shells = [sh.Polygon(p.exterior) if len(p.interiors) else p for p in polygons]
    outline = sh.union_all(shells)
    for poly in parts(outline):
        for ring in poly.interiors:
            gap = sh.Polygon(ring).difference(outline)
            if gap.is_empty or not gap.area:
                continue
            ctx.issue("A04", shape=gap, value=area_label(ctx, gap), limit="封闭空隙，范围边缘需另给边界",
                      level="错误" if ctx.spec.get("coverage") else "警告")


def polygon_checks(ctx, items):
    index = sh.STRtree([f.geom for f in items])
    for i, f in enumerate(items):
        for j in sorted(index.query(f.geom, predicate="intersects")):
            if j >= i:
                continue
            g = items[j]
            if f.geom.equals(g.geom):
                ctx.issue("G11", f.fid, f.geom, other=g.fid, level="错误" if ctx.spec.get("coverage") else "警告")
                continue
            inter = f.geom.intersection(g.geom)
            if inter.area > 0:
                code = "A09" if f.geom.covers(g.geom) or g.geom.covers(f.geom) else "A02"
                ctx.issue(code, f.fid, inter, area_label(ctx, inter), "同层面内区相交", g.fid,
                          level="错误" if ctx.spec.get("coverage") else "警告", context=f.geom)
            elif ctx.full and inter.length > 0:
                first = set(map(tuple, sh.get_coordinates(f.geom)))
                second = set(map(tuple, sh.get_coordinates(g.geom)))
                for xy in sorted(set(map(tuple, sh.get_coordinates(inter))) & (first ^ second)):
                    ctx.issue("A10", f.fid, sh.Point(xy), other=g.fid, context=inter)
    if ctx.incomplete:
        ctx.skip("A04 部分几何已排除，为避免误报空缺，跳过本层封闭缝隙检查")
    elif ctx.full or ctx.spec.get("coverage"):
        gap_checks(ctx, items)
    else:
        ctx.skip("A04 通用快检跳过全层融合，全面模式可查面间封闭缝隙")


def end_checks(ctx, i, f, items, native, metric, contacts, nodes):
    reach = ctx.t["reach_m"]
    for side in (0, -1):
        xy = f.geom.coords[side]
        point = sh.Point(xy)
        links = [j for j in native.query(point, predicate="intersects") if j != i and items[j].level == f.level]
        if links:
            if (len(links) == 1 and len(nodes[f.level, xy]) == 2 and links[0] < i
                    and not f.geom.intersection(items[links[0]].geom).length):
                ctx.issue("L05", f.fid, point, other=items[links[0]].fid, context=f.geom)
            continue
        # A self-touch at the end can connect to a nonadjacent part of the same line.
        if not f.geom.is_simple:
            tail = f.geom.coords[1:] if side == 0 else f.geom.coords[:-1]
            if len(tail) >= 2 and sh.LineString(tail).intersects(point):
                continue
        if f.metric is None or not reach:
            ctx.issue("L04", f.fid, point, context=f.geom)
            continue
        candidates = []
        for j, hit in contacts:
            met_hit = ctx.meters(hit)
            if met_hit is None:
                continue
            for location in parts(met_hit):
                if location.geom_type != "Point":
                    continue
                along = f.metric.project(location)
                length = along if side == 0 else f.metric.length - along
                if 0 < length <= reach and length < f.metric.length / 2:
                    candidates.append((length, j, along))
        if candidates:
            length, j, along = min(candidates)
            edge = substring(f.metric, 0 if side == 0 else f.metric.length, along)
            ctx.issue("L06", f.fid, ctx.native(edge), f"{length:.6g} m", f"≤ {reach} m", items[j].fid, context=f.geom)
            continue
        start = sh.Point(f.metric.coords[side])
        close = []
        for j in nearby(metric, start, reach):
            if j == i or items[j].level != f.level or items[j].geom.intersects(f.geom):
                continue
            dist = start.distance(items[j].metric)
            if 0 < dist <= reach:
                close.append((dist, j))
        if close:
            distance, j = min(close)
            target = nearest_points(start, items[j].metric)[1]
            ctx.issue("L07", f.fid, ctx.native(sh.LineString([start, target])), f"{distance:.6g} m",
                      f"≤ {reach} m", items[j].fid, context=f.geom)
        else:
            ctx.issue("L04", f.fid, point, context=f.geom)


def line_checks(ctx, items):
    native = sh.STRtree([f.geom for f in items])
    metric = sh.STRtree([f.metric for f in items])
    nodes = defaultdict(list)
    for i, f in enumerate(items):
        for side in (0, -1):
            nodes[f.level, f.geom.coords[side]].append(i)
    for i, f in enumerate(items):
        contacts = []
        for j in sorted(native.query(f.geom, predicate="intersects")):
            g = items[j]
            if j == i or f.level != g.level:
                continue
            hit = f.geom.intersection(g.geom)
            contacts.append((j, hit))
            if j > i:
                continue
            same = f.fid == g.fid
            if f.geom.equals(g.geom):
                ctx.issue("L02" if same else "G11", f.fid, f.geom, other=g.fid)
                continue
            for item in parts(hit):
                if item.length > 0:
                    ctx.issue("L02" if same else "L03", f.fid, item, other=g.fid, context=f.geom)
                elif item.geom_type == "Point":
                    xy = item.coords[0]
                    a = xy in (f.geom.coords[0], f.geom.coords[-1])
                    b = xy in (g.geom.coords[0], g.geom.coords[-1])
                    if not (a and b):
                        ctx.issue("L01" if same else "L08", f.fid, item, other=g.fid, context=f.geom)
        if ctx.full and not contacts:
            ctx.issue("L09", f.fid, f.geom)
        if not f.geom.is_closed:
            end_checks(ctx, i, f, items, native, metric, contacts, nodes)


def check_layer(ctx):
    if ctx.kind == "点":
        point_checks(ctx, split_features(ctx.features))
    elif ctx.kind == "线":
        line_checks(ctx, split_features(ctx.features))
    elif ctx.kind == "面":
        polygon_checks(ctx, ctx.features)


def compare(src, target, kind):
    if not src.crs or not target.crs or not src.crs.equals(target.crs, ignore_axis_order=True):
        raise ValueError("两层缺少同一已知坐标系")
    if src.incomplete or target.incomplete or not src.features or not target.features:
        raise ValueError("存在空层、无效几何或读取缺失，无法可靠叠加")
    required = {"within": ("点线面", "面"), "coverage": ("面", "面"), "disjoint": ("面", "面"),
                "boundary": ("线面", "面"), "on_line": ("点", "线"), "on_endpoints": ("点", "线")}
    if src.kind not in required[kind][0] or target.kind != required[kind][1]:
        raise ValueError("图层几何类型与所选关系不符")
    geoms = [f.geom for f in target.features]
    if kind == "boundary":
        geoms = [g.boundary for g in geoms]
    elif kind == "on_endpoints":
        geoms = [sh.Point(line.coords[side]) for g in geoms for line in parts(g) for side in (0, -1)]
    scope = sh.union_all(geoms)
    sh.prepare(scope)
    code = {"within": "T01", "coverage": "T01", "disjoint": "T03", "on_line": "P04",
            "on_endpoints": "P05", "boundary": "T04"}[kind]
    for f in src.features:
        geom = f.geom.boundary if kind == "boundary" and src.kind == "面" else f.geom
        if kind == "disjoint":
            hit = geom.intersection(scope)
            if not hit.area:
                continue
        else:
            if scope.covers(geom):
                continue
            hit = geom.difference(scope)
        if not hit.is_empty:
            src.issue(code, f.fid, hit, area_label(src, hit) if hit.area else "", other=target.name, context=geom)
    if kind == "coverage":
        missing = scope.difference(sh.union_all([f.geom for f in src.features]))
        for gap in parts(missing):
            if gap.area:
                src.issue("T02", shape=gap, value=area_label(src, gap), other=target.name)
