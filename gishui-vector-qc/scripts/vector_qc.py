"""Portable entry point. All data access is done by the read-only worker."""
import argparse
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.1.2"


def runtime():
    if sys.version_info < (3, 10):
        raise RuntimeError("需要 Python 3.10 或更高版本")
    versions = {"python": sys.version.split()[0]}
    for package in ("numpy", "shapely", "pyproj", "openpyxl"):
        versions[package] = importlib.import_module(package).__version__
    from osgeo import gdal, ogr
    import pyproj
    import shapely
    if not hasattr(shapely, "get_coordinates") or int(gdal.VersionInfo()) < 3060000:
        raise RuntimeError("需要 Shapely 2.0+ 和 GDAL 3.6+")
    pyproj.CRS.from_epsg(4326)
    gdal.UseExceptions()
    ogr.UseExceptions()
    gdal.SetConfigOption("SHAPE_RESTORE_SHX", "NO")
    gdal.SetConfigOption("GDAL_PAM_ENABLED", "NO")
    pyproj.network.set_network_enabled(False)
    for name in ("OpenFileGDB", "ESRI Shapefile"):
        if not ogr.GetDriverByName(name):
            raise RuntimeError(f"GDAL 缺少 {name} 驱动")
    if ogr.GetDriverByName("ESRI Shapefile").GetMetadataItem("DCAP_CREATE") != "YES":
        raise RuntimeError("GDAL 的 ESRI Shapefile 驱动不支持写入")
    versions.update(gdal=gdal.VersionInfo("RELEASE_NAME"), geos=shapely.geos_version_string)
    return versions


def bootstrap():
    # Probe in a child so an incompatible native extension cannot poison the worker.
    script = str(Path(__file__).resolve())
    candidates = [[sys.executable, "-I"], [sys.executable]]
    if os.name == "nt":
        pro = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "ArcGIS/Pro/bin/Python/envs/arcgispro-py3/python.exe"
        if pro.is_file() and pro.resolve() != Path(sys.executable).resolve():
            candidates.append([str(pro), "-I"])
    errors = []
    for base in candidates:
        cmd = base + ["-B", "-X", "utf8", script]
        try:
            probe = subprocess.run(cmd + ["--probe"], capture_output=True, encoding="utf-8",
                                   errors="replace", timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(str(exc))
            continue
        if probe.returncode == 0:
            if sys.argv[1:] == ["--doctor"]:
                print(probe.stdout.strip())
                return 0
            return subprocess.call(cmd + ["--worker", *sys.argv[1:]])
        errors.append(f"{base[0]}  {probe.stderr.strip().splitlines()[-1:]}")
    print("缺少可用的 GIS Python 环境。请按 SKILL.md 的环境说明选择解释器。", *errors, sep="\n", file=sys.stderr)
    return 2


def main():
    if sys.argv[1:] == ["--probe"]:
        print(json.dumps({"skill": VERSION, "executable": sys.executable, **runtime()}, ensure_ascii=False))
        return 0
    parser = argparse.ArgumentParser(description="GIS荟矢量快检 · 只读检查 FileGDB 或 SHP")
    parser.add_argument("input", nargs="?", help=".gdb 目录、.shp 文件或 SHP 文件夹")
    parser.add_argument("--output", "-o", help="新建结果目录，已存在时自动加序号")
    parser.add_argument("--mode", choices=["quick", "full"], default="quick")
    parser.add_argument("--profile", choices=["general", "land-survey"], default="general")
    parser.add_argument("--config", type=Path, help="自定义 JSON，覆盖同名参数")
    parser.add_argument("--flat", action="store_true", help="仅检查文件夹顶层")
    parser.add_argument("--doctor", action="store_true", help="检查环境与驱动")
    worker = sys.argv[1:2] == ["--worker"]
    args = parser.parse_args(sys.argv[2:] if worker else sys.argv[1:])
    if not args.doctor and not (args.input or "").strip():
        parser.error("请指定输入路径，或使用 --doctor 检查环境")
    if not worker:
        return bootstrap()
    versions = runtime()
    if args.doctor:
        print(json.dumps(versions))
        return 0
    sys.path.insert(0, str(ROOT / "scripts"))
    from qc_data import run
    from report import SpatialOutputError
    try:
        return run(args, ROOT, {"skill": VERSION, **versions})
    except SpatialOutputError as exc:
        raise RuntimeError(str(exc)) from exc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, ImportError) as error:
        print(f"快检中止 · {error}", file=sys.stderr)
        sys.exit(2)
