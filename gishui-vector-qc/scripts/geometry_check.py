"""Feature-level checks. Topology always uses source XY; only measurements use metres."""
import math
import re

import numpy as np
import shapely as sh


def parts(geom):
    return geom.geoms if hasattr(geom, "geoms") else (geom,)


def line_self(ctx, fid, line):
    if line.is_simple:
        return
    xy = sh.get_coordinates(line)
    segments = [sh.LineString((a, b)) for a, b in zip(xy, xy[1:]) if not np.array_equal(a, b)]
    index = sh.STRtree(segments)
    seen = set()
    for i, seg in enumerate(segments):
        for j in sorted(index.query(seg, predicate="intersects")):
            if j <= i:
                continue
            hit = seg.intersection(segments[j])
            if hit.geom_type == "Point" and (j == i + 1 or (line.is_closed and i == 0 and j == len(segments)-1)):
                continue
            key = hit.normalize().wkb
            if key in seen:
                continue
            seen.add(key)
            code = "L01" if hit.geom_type == "Point" else "L02"
            ctx.issue(code, fid, hit, f"线段 {i+1} 与 {j+1}", context=line)


def vertices(ctx, fid, path, metric, label, shell=None):
    coords = sh.get_coordinates(path)
    if len(coords) < 2:
        return None
    full = ctx.full
    closed = path.is_closed
    repeated = np.all(coords[1:] == coords[:-1], axis=1)
    for i in np.flatnonzero(repeated):
        ctx.issue("G06", fid, sh.Point(coords[i]), f"{label} 节点 {i+1}、{i+2}", context=path)
    keep = np.r_[True, ~repeated]
    coords = coords[keep]
    need = 3 if shell is not None else 2
    # Consecutive duplicates are gone. A ring with only two distinct points must alternate.
    two_points = need == 3 and np.array_equal(coords[2:], coords[:-2])
    if len(coords) < need + int(closed) or two_points:
        ctx.issue("G07", fid, sh.Point(coords[0]), label, f"至少 {need} 个不同顶点")
        return None
    if metric is None:
        return None
    xy = sh.get_coordinates(metric)[keep]
    lengths = np.linalg.norm(np.diff(xy, axis=0), axis=1)
    short = ctx.t["short_m"]
    for i in np.flatnonzero((lengths > 0) & (lengths < short)):
        ctx.issue("V05", fid, sh.LineString(coords[i:i+2]), f"{label} {lengths[i]:.6g} m", f"< {short} m", context=path)
    if full and len(lengths) >= 4:
        dense = np.convolve((lengths < short * 5).astype(int), np.ones(4, dtype=int), "valid")
        if dense.max() == 4:
            start = int(dense.argmax())
            ctx.issue("V07", fid, sh.LineString(coords[start:start+5]), label, f"连续 4 边 < {short*5:g} m", context=path)
    if len(xy) < 3:
        return None
    if closed:
        xy = xy[:-1]
    centers = np.arange(len(xy)) if closed else np.arange(1, len(xy)-1)
    prev = (centers - 1) % len(xy)
    after = (centers + 1) % len(xy)
    a, b = xy[prev] - xy[centers], xy[after] - xy[centers]
    cross = a[:, 0]*b[:, 1] - a[:, 1]*b[:, 0]
    angles = np.degrees(np.arctan2(np.abs(cross), np.sum(a*b, axis=1)))
    index = np.flatnonzero(keep)
    convex = np.ones(len(angles), dtype=bool)
    if shell is not None:
        convex = (cross < 0) == (bool(sh.is_ccw(metric)) == shell)
    threshold = ctx.t["angle_deg"]
    for k in np.flatnonzero(angles < threshold):
        i = int(centers[k])
        angle = float(angles[k])
        left, right = np.linalg.norm(a[k]), np.linalg.norm(b[k])
        code = "V01" if convex[k] else "V03"
        if shell is None and angle <= 1e-7:
            code = "V04"
        elif shell is not None and convex[k] and np.linalg.norm(a[k]-b[k]) < 0.15 * min(left, right):
            code = "V02"
        grade = "极尖" if angle < 5 else "严重" if angle < 10 else "一般"
        detail = f"{label} 节点 {index[i]+1} · {angle:.4f}° ({grade}) · 邻边 {left:.4g} / {right:.4g} m"
        ctx.issue(code, fid, sh.Point(coords[i]), detail, f"夹角 < {threshold}°", context=path)
    if full:
        for k in np.flatnonzero(angles > 180 - 1e-8):
            i = int(centers[k])
            ctx.issue("V06", fid, sh.Point(coords[i]), f"{label} 节点 {index[i]+1}", "相邻边同向共线", context=path)
        if len(centers) >= 4:
            turns = np.sign(cross)
            for k in range(len(angles)-3):
                if (np.all(turns[k:k+3]*turns[k+1:k+4] < 0) and np.all(angles[k:k+4] < 160)
                        and np.max(np.linalg.norm(a[k:k+4], axis=1)) < ctx.t["reach_m"]):
                    ctx.issue("V08", fid, sh.Point(coords[centers[k]]), label, "连续 4 次短距反向转折", context=path)
                    break
    if not np.any(convex):
        return None
    at = int(np.argmin(np.where(convex, angles, np.inf)))
    return float(angles[at]), sh.Point(coords[centers[at]])


def polygon_checks(ctx, fid, part, measured, label, code):
    tip = vertices(ctx, fid, part.exterior, measured.exterior if measured else None, label, True)
    for i, ring in enumerate(part.interiors):
        hole = sh.Polygon(ring)
        ctx.issue("A05", fid, hole, f"{label} 内环 {i+1}", context=part)
        vertices(ctx, fid, ring, measured.interiors[i] if measured else None, f"{label} 内环 {i+1}", False)
    if not measured or measured.area == 0 or not part.is_valid:
        return
    area, perimeter = measured.area, measured.length
    ratio = area / perimeter
    compactness = 4 * math.pi * area / (perimeter * perimeter)
    if area < ctx.t["small_m2"]:
        ctx.issue("A06", fid, part, f"{label} {area:.6g} m²", f"< {ctx.t['small_m2']} m²")
    if ratio < ctx.t["thin_ratio_m"] and compactness < ctx.t["compactness"]:
        ctx.issue("A07", fid, part, f"面积/周长 {ratio:.6g} m，紧凑度 {compactness:.6g}",
                  f"比值 < {ctx.t['thin_ratio_m']} m 且紧凑度 < {ctx.t['compactness']}")
    if "land_code" not in ctx.spec or not tip:
        return
    land = ctx.rules["land"]
    if not re.fullmatch(r"\d{4}[A-Za-z]?", code):
        ctx.skip("GT01 部分记录缺少可判读的四位地类代码，无法判断豁免条件")
        return
    ctx.info["land_checks"]["GT01"] += 1
    if (code[:4] not in land["excluded_codes"] and tip[0] < land["angle_deg"]
            and ratio < land["area_perimeter_m"]):
        ctx.issue("GT01", fid, tip[1], f"地类 {code} · {tip[0]:.4f}° · {ratio:.6g} m",
                  "非豁免地类，凸角 < 20° 且面积/周长 < 0.2 m", context=part)


def check_geometry(ctx, fid, geom, measured, land_code):
    valid = bool(geom.is_valid)
    if not valid:
        why = sh.is_valid_reason(geom)
        match = re.search(r"\[([^ ]+) ([^ \]]+)", why)
        where = sh.Point(float(match[1]), float(match[2])) if match else geom
        code = "A01" if "self-intersection" in why.lower() and ctx.kind == "面" else "G03"
        ctx.issue(code, fid, where, why, context=geom)
    native_parts = list(parts(geom))
    met_parts = list(parts(measured)) if measured is not None else [None]*len(native_parts)
    if len(native_parts) > 1:
        ctx.issue("G09", fid, geom, f"{len(native_parts)} 个部件", level="警告" if ctx.spec.get("singlepart") else "提示")
    for i, (part, met) in enumerate(zip(native_parts, met_parts), 1):
        if part.is_empty:
            ctx.issue("G02", fid, value=f"部件 {i}")
            continue
        label = f"部件 {i}"
        if part.geom_type == "LineString":
            if part.length == 0:
                ctx.issue("G08", fid, part, f"{label} 长度为零")
            vertices(ctx, fid, part, met, label)
            line_self(ctx, fid, part)
        elif part.geom_type == "Polygon":
            if part.area == 0:
                ctx.issue("G08", fid, part, f"{label} 代数面积为零")
            polygon_checks(ctx, fid, part, met, label, land_code)
    return valid
