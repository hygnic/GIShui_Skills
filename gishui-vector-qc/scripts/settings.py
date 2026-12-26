import json
import math
from pathlib import Path


RELATIONS = {"within", "coverage", "disjoint", "on_line", "on_endpoints", "boundary"}
TEXT_KEYS = {"land_code", "area_field", "length_field", "level_field"}
FLAG_KEYS = {"coverage", "singlepart"}


def require(valid, message):
    if not valid:
        raise ValueError(f"规则配置有误 · {message}")


def string(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def read(path):
    value = Path(path).read_text(encoding="utf-8-sig")
    item = json.loads(value)
    require(isinstance(item, dict), "根节点须为对象")
    return item


def check_layer(name, spec):
    require(string(name) and isinstance(spec, dict), "图层需以名称对应规则对象")
    for key, val in spec.items():
        where = f"{name} / {key}"
        if key in TEXT_KEYS:
            require(string(val), where)
        elif key in FLAG_KEYS:
            require(type(val) is bool, where)
        elif key in ("unique", "required"):
            require(isinstance(val, list) and all(map(string, val)), where)
        elif key in ("fields", "domains", "ranges"):
            require(isinstance(val, dict), where)
            for field, rule in val.items():
                require(string(field), where)
                if key == "fields":
                    require(isinstance(rule, dict) and set(rule) <= {"type", "width", "precision"}, where)
                    for option, expected in rule.items():
                        valid = string(expected) if option == "type" else type(expected) is int and expected >= 0
                        require(valid, f"{where} / {field}")
                elif key == "ranges":
                    require(isinstance(rule, list) and len(rule) == 2 and all(map(number, rule))
                            and rule[0] <= rule[1], where)
                else:
                    require(isinstance(rule, list) and rule and all(string(s) or number(s) for s in rule), where)
        else:
            raise ValueError(f"未知图层参数 · {where}")


def load_rules(args, root):
    folder = root / "rules"
    rules = read(folder / "general.json")
    if args.profile == "land-survey":
        rules.update(read(folder / "land-survey.json"))
    if args.config:
        patch = read(args.config)
        require(set(patch) <= {"layers", "thresholds", "relations"}, "仅支持 layers、thresholds 和 relations")
        limits = patch.get("thresholds", {})
        require(isinstance(limits, dict) and limits.keys() <= rules["thresholds"].keys(), "thresholds 含未知参数")
        require(all(number(v) and v >= 0 for v in limits.values()), "阈值须为非负有限数")
        rules["thresholds"].update(limits)
        require(rules["thresholds"]["angle_deg"] <= 180 and rules["thresholds"]["compactness"] <= 1, "角度或紧凑度超限")
        layers = patch.get("layers", {})
        require(isinstance(layers, dict), "layers 须为对象")
        for name, spec in layers.items():
            check_layer(name, spec)
            match = next((k for k in rules["layers"] if k.casefold() == name.casefold()), name)
            rules["layers"].setdefault(match, {}).update(spec)
        rules["relations"] = patch.get("relations", [])
        require(isinstance(rules["relations"], list), "relations 须为数组")
        for rel in rules["relations"]:
            require(isinstance(rel, dict) and set(rel) == {"source", "target", "kind"}
                    and all(map(string, rel.values())) and rel["kind"] in RELATIONS, "跨层规则字段或类型不符")
    for key, val in rules["layers"].items():
        if "land_code" in val:
            require("land" in rules, f"{key} 的 land_code 需要 --profile land-survey")
    rules.update(profile=args.profile, mode=args.mode, recursive=not args.flat)
    return rules
