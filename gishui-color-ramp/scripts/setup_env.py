# -*- coding: utf-8 -*-
"""GIS荟地形调色带 · 依赖体检与国内镜像环境准备工具（仅使用 Python 标准库）。

设计原则：
1. 默认仅做只读环境体检，不静默联网下载、不私自改动系统 Python。
2. 优先检测当前环境是否已有可用栅格引擎（rasterio 或 QGIS/ArcGIS Pro 自带的 osgeo.gdal）。
3. 仅在用户显式传入 --install 时才执行安装，且默认按中国大陆镜像顺序（清华 -> 阿里 -> 中科大）
   拉取预编译二进制 wheel（--only-binary :all:），不默认直连境外 PyPI 官方源。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

CN_MIRRORS: List[Tuple[str, str]] = [
    ("清华大学 TUNA", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("阿里云", "https://mirrors.aliyun.com/pypi/simple/"),
    ("中国科学技术大学", "https://pypi.mirrors.ustc.edu.cn/simple/"),
]


def has_mod(name: str) -> bool:
    if importlib.util.find_spec(name) is None:
        return False
    try:
        __import__(name)
        return True
    except Exception:
        return False


def check_current_env() -> Tuple[bool, List[str], str]:
    missing: List[str] = []
    if not has_mod("numpy"):
        missing.append("numpy")
    if not has_mod("PIL"):
        missing.append("pillow")
    has_rio = has_mod("rasterio")
    has_gdal = has_mod("osgeo")
    if has_rio:
        backend = "rasterio"
    elif has_gdal:
        backend = "osgeo.gdal"
    else:
        backend = "none"
        missing.append("rasterio")
    return (len(missing) == 0), missing, backend


def discover_local_gis_pythons() -> List[Tuple[str, str]]:
    """只读探测本机常见 GIS 桌面软件自带 Python（QGIS / ArcGIS Pro / ArcMap，均可零下载复用）。"""
    found: List[Tuple[str, str]] = []
    if sys.platform.startswith("win"):
        pf = os.environ.get("ProgramFiles") or ""
        if pf:
            pf_path = Path(pf)
            pro_py = pf_path / "ArcGIS" / "Pro" / "bin" / "Python" / "envs" / "arcgispro-py3" / "python.exe"
            if pro_py.exists():
                found.append(("ArcGIS Pro Python 3（直接跑 scripts/adaptive_colorramp.py，加 -s 参数隔离）", str(pro_py)))
            if pf_path.exists():
                for qdir in sorted(pf_path.glob("QGIS*"), reverse=True):
                    for cand in (qdir / "bin" / "python-qgis-ltr.bat", qdir / "bin" / "python-qgis.bat"):
                        if cand.exists():
                            found.append(("QGIS Python 3（直接跑 scripts/adaptive_colorramp.py）", str(cand)))
                            break
        sys_drive = os.environ.get("SystemDrive") or ""
        if sys_drive:
            py27_root = Path(sys_drive + os.sep) / "Python27"
            if py27_root.exists():
                for adir in sorted(py27_root.glob("ArcGIS*"), reverse=True):
                    apy = adir / "python.exe"
                    if apy.exists():
                        found.append(("ArcMap 10.x Python 2.7（直接跑 scripts/adaptive_colorramp_arcmap_py2.py）", str(apy)))
    return found


def install_with_cn_mirrors(python_exe: str, packages: List[str], use_user: bool = False) -> int:
    """按中国大陆镜像顺序安装预编译包，禁止默认直连境外 PyPI。"""
    for mirror_name, mirror_url in CN_MIRRORS:
        print(f"[INFO] 正在使用中国大陆镜像源【{mirror_name}】安装：{', '.join(packages)}")
        cmd = [
            python_exe,
            "-m",
            "pip",
            "install",
            "-i",
            mirror_url,
            "--only-binary",
            ":all:",
            "--timeout",
            "30",
        ]
        if use_user:
            cmd.append("--user")
        cmd.extend(packages)
        res = subprocess.run(cmd)
        if res.returncode == 0:
            print(f"[OK] 已通过【{mirror_name}】镜像安装完成。")
            return 0
        print(f"[WARN] 【{mirror_name}】镜像安装失败（退出码 {res.returncode}），尝试下一个国内镜像...", file=sys.stderr)

    print(
        "[ERROR] 三个中国大陆镜像源均未安装成功。\n"
        "  常见原因：\n"
        "  1) 当前 Python 版本过新/过旧，暂无 rasterio 预编译 wheel（推荐使用 Python 3.10–3.12）；\n"
        "  2) 本机处于离线或代理受限网络。\n"
        "  替代方案：若电脑已安装 ArcGIS Pro 或 QGIS，可直接用其自带 Python 运行本工具（零下载）。",
        file=sys.stderr,
    )
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(
        description="GIS荟地形调色带 · 环境体检与国内镜像安装引导工具（默认只读体检，加 --install 才安装）"
    )
    ap.add_argument("--install", action="store_true", help="显式确认通过中国大陆镜像安装缺失依赖")
    ap.add_argument("--venv", default=None, help="将依赖安装到指定独立虚拟环境目录（推荐，不污染系统 Python）")
    ap.add_argument("--user", action="store_true", help="安装到当前用户目录（--user），与 --venv 互斥")
    args = ap.parse_args()

    ok, missing, backend = check_current_env()
    print(f"当前 Python: {sys.executable} ({sys.version.split()[0]})")
    print(f"栅格读取后端: {backend}")
    if ok:
        print("[OK] 当前环境依赖完整，可直接运行 scripts/adaptive_colorramp.py。")
        return 0

    print(f"[MISSING] 当前环境缺少依赖包: {', '.join(missing)}")
    gis_pys = discover_local_gis_pythons()
    if gis_pys:
        print("\n检测到本机已安装 GIS 软件自带 Python（均可零下载直接运行）：")
        for label, gp in gis_pys[:4]:
            print(f"  - {label}: {gp}")

    pkgs_str = " ".join(missing)
    if not args.install:
        print("\n如需为当前 Python 安装依赖，请使用中国大陆镜像源（推荐先建独立虚拟环境）：")
        print(f"  方式 1（一键国内镜像脚本）: python -X utf8 scripts/setup_env.py --install --venv .venv")
        print(f"  方式 2（清华镜像命令）    : python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary :all: {pkgs_str}")
        print(f"  方式 3（阿里云镜像备选）  : python -m pip install -i https://mirrors.aliyun.com/pypi/simple/ --only-binary :all: {pkgs_str}")
        return 2

    target_py = sys.executable
    use_user = args.user
    if args.venv:
        venv_dir = Path(args.venv).resolve()
        if not venv_dir.exists():
            print(f"[INFO] 正在创建独立虚拟环境：{venv_dir}")
            r = subprocess.run([sys.executable, "-m", "venv", str(venv_dir)])
            if r.returncode != 0:
                print("[ERROR] 创建虚拟环境失败，请检查 Python venv 模块是否完整。", file=sys.stderr)
                return 1
        cand = venv_dir / ("Scripts/python.exe" if sys.platform.startswith("win") else "bin/python")
        if not cand.exists():
            print(f"[ERROR] 未找到虚拟环境解释器：{cand}", file=sys.stderr)
            return 1
        target_py = str(cand)
        use_user = False

    rc = install_with_cn_mirrors(target_py, missing, use_user=use_user)
    if rc == 0 and args.venv:
        print(f"\n后续请使用虚拟环境运行：\n  \"{target_py}\" -X utf8 scripts/adaptive_colorramp.py --dem \"你的DEM.tif\"")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
