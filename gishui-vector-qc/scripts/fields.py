import math
import re
from osgeo import ogr


def field_key(value):
    return value.strip().upper()


def domain_rule(source, name):
    domain = source.GetFieldDomain(name)
    if domain is None:
        return None
    if domain.GetDomainType() == ogr.OFDT_CODED:
        codes = set(domain.GetEnumeration())
        return lambda value: str(value) in codes
    if domain.GetDomainType() == ogr.OFDT_RANGE:
        low, high = domain.GetMinAsDouble(), domain.GetMaxAsDouble()
        left, right = domain.IsMinInclusive(), domain.IsMaxInclusive()
        return lambda v: (float(v) >= low if left else float(v) > low) and (float(v) <= high if right else float(v) < high)
    return None


class Attributes:
    def __init__(self, ctx, ds, layer):
        self.ctx = ctx
        spec = ctx.spec
        fields = layer.GetLayerDefn()
        definitions = [fields.GetFieldDefn(i) for i in range(fields.GetFieldCount())]
        self.names = [field_key(d.GetName()) for d in definitions]
        self.required = set(map(field_key, spec.get("required", [])))
        self.land = "land_code" in spec
        ctx.info["field_count"] = len(self.names)
        if self.land:
            ctx.info["land_checks"] = {"GT01": 0, "GT02": 0, "GT03": 0, "GT04": int(ctx.crs is not None)}
            if spec["land_code"] == "DLBM" and "DLBM" not in self.names and "DLDM" in self.names:
                spec["land_code"] = "DLDM"
            self.required.add(field_key(spec["land_code"]))
            self.deducted = "KCDLMJ" if "KCDLMJ" in self.names and "KCMJ" not in self.names else "KCMJ"
            if not {"TBMJ", self.deducted, "TBDLMJ", "KCXS"}.issubset(self.names):
                ctx.skip("GT02/GT03 仅核对同时具备对应字段与有效数值的记录")
        self.unique = {field_key(k): {} for k in spec.get("unique", [])}
        self.codes = {field_key(k): set(map(str, values)) for k, values in spec.get("domains", {}).items()}
        self.ranges = {field_key(k): values for k, values in spec.get("ranges", {}).items()}
        self.domains = {}
        self.measures = {}
        self.schema = {field_key(k): v for k, v in spec.get("fields", {}).items()}
        needed = self.required.union(self.unique, self.codes, self.ranges, self.schema)
        for opt in ("land_code", "level_field", "area_field", "length_field"):
            if opt in spec:
                name = field_key(spec[opt])
                needed.add(name)
                if name in self.names and opt in ("area_field", "length_field"):
                    self.measures[name] = opt
        for name in sorted(needed.difference(self.names)):
            ctx.issue("D01" if name in self.required else "D03", value=f"缺少字段 {name}")
            ctx.skip(f"{name} 缺失，跳过相关值检查")
        for key, field in zip(self.names, definitions):
            if not field.IsNullable():
                self.required.add(key)
            expected = self.schema.get(key, {})
            actual = dict(type=field.GetTypeName(), width=field.GetWidth(), precision=field.GetPrecision())
            for attr, value in expected.items():
                if str(actual[attr]).casefold() != str(value).casefold():
                    ctx.issue("D03", value=f"{key} {attr}={actual[attr]}", limit=f"{attr}={value}")
            name = field.GetDomainName()
            if name:
                check = domain_rule(ds, name)
                if check:
                    self.domains[key] = check
                else:
                    ctx.skip(f"D04 未能解析值域 {name}")
        if not self.required and not self.unique and not self.schema:
            ctx.skip("D01–D03 未指定必填、唯一或字段结构约束")
        if not self.domains and not self.codes and not self.ranges:
            ctx.skip("D04 无字段值域约束")
        if not self.measures and ctx.kind in ("线", "面"):
            ctx.skip("C01/C02 未指定面积或长度字段")

    def check(self, feature, shape):
        ctx = self.ctx
        fid = feature.GetFID()
        vals = {}
        for index, field in enumerate(self.names):
            val = feature.GetField(index)
            if isinstance(val, str) and (val != val.strip() or re.search(r"[\ufffd\x00-\x1f\u200b\ufeff\ud800-\udfff]", val)):
                ctx.issue("D05", fid, shape, f"{field} 有异常字符或空白")
            if val is None or isinstance(val, str) and not val.strip():
                if field in self.required:
                    ctx.issue("D01", fid, shape, f"{field} 为空")
                continue
            val = val.strip() if isinstance(val, str) else val
            vals[field] = val
            if field in self.unique:
                previous = self.unique[field].setdefault(str(val), fid)
                if previous != fid:
                    ctx.issue("D02", fid, shape, field, "值应唯一", previous)
            valid = not isinstance(val, float) or math.isfinite(val)
            try:
                if field in self.codes:
                    valid = valid and str(val) in self.codes[field]
                if field in self.ranges:
                    low, high = self.ranges[field]
                    valid = valid and low <= float(val) <= high
                if field in self.domains:
                    valid = valid and self.domains[field](val)
            except (ValueError, TypeError, OverflowError):
                valid = False
            if not valid:
                ctx.issue("D04", fid, shape, f"{field}={str(val)[:100]}", "字段值域或有限数值")
        if self.land:
            self.land_areas(fid, shape, vals)
        return vals

    def land_areas(self, fid, geom, values):
        """Account for deductions using the supplied adjusted areas, not the GIS planar area."""
        tolerance = self.ctx.t["area_tolerance_m2"]
        numbers = {}
        for key in ("TBMJ", self.deducted, "TBDLMJ", "KCXS"):
            if key not in values:
                if key in self.names:
                    self.ctx.skip("GT02/GT03 存在空面积或系数，已跳过涉及空值的算式")
                continue
            try:
                value = float(values[key])
            except (ValueError, TypeError):
                self.ctx.issue("D04", fid, geom, key, "应为数值")
                continue
            if value < 0 or not math.isfinite(value) or (key == "KCXS" and value > 1):
                self.ctx.issue("D04", fid, geom, f"{key}={value}", "面积非负，扣除系数在 [0,1] 内")
                continue
            numbers[key] = value
        if "TBMJ" not in numbers or self.deducted not in numbers:
            return
        total, deducted = numbers["TBMJ"], numbers[self.deducted]
        if "TBDLMJ" in numbers:
            self.ctx.info["land_checks"]["GT02"] += 1
            diff = total - deducted - numbers["TBDLMJ"]
            if abs(diff) > tolerance + 1e-9:
                self.ctx.issue("GT02", fid, geom, f"TBMJ − {self.deducted} − TBDLMJ = {diff:.8g} m²",
                               f"绝对差 ≤ {tolerance:g} m²")
        if "KCXS" in numbers:
            self.ctx.info["land_checks"]["GT03"] += 1
            diff = total * numbers["KCXS"] - deducted
            if abs(diff) > tolerance + 1e-9:
                self.ctx.issue("GT03", fid, geom, f"TBMJ × KCXS − {self.deducted} = {diff:.8g} m²",
                               f"绝对差 ≤ {tolerance:g} m²")

    def measure(self, fid, geom, metric, values):
        for field, option in self.measures.items():
            if metric is None or field not in values:
                continue
            area = option == "area_field"
            code, unit = ("C01", "m²") if area else ("C02", "m")
            tolerance = self.ctx.t["area_tolerance_m2" if area else "length_tolerance_m"]
            computed = metric.area if area else metric.length
            try:
                value = float(values[field])
            except (ValueError, TypeError):
                self.ctx.issue("D04", fid, geom, f"{field} 无法作为数值量算")
                continue
            if abs(value - computed) > tolerance:
                self.ctx.issue(code, fid, geom, f"{field}={value:g}，量算 {computed:.9g} {unit}", f"绝对差 > {tolerance} {unit}")
