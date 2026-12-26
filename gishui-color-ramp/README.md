# GIS荟地形调色带（`gishui-color-ramp`）

把一张地形 DEM 丢给 AI 或脚本，**不依赖 QGIS / ArcGIS Pro / ArcMap 运行环境**，内置 6 套经典地形色带（默认 GIS荟「赭石岩彩」，含 ArcGIS Pro 与 QGIS 经典风格），自动根据地形高程分布重排色标，并按需导出目标软件文件与**专属 `使用说明.md`**。

## 使用前确认（支持 / 不支持）

- **支持**：单波段、单位为米的陆地高程 DEM（GeoTIFF `.tif`，支持超大文件和局部滨海负高程）。
- **不支持 / 需先处理**：彩色卫星影像（3 波段以上 RGB 会自动拦截）；0–65535 拉伸过的 16 位高度图/Blender 位移图（请先还原海拔米或加 `--no-gamut-clip`）；含大片深海测深的海陆一体 DEM；外围黑边（如 `-9999`）未定义 NoData 的栅格。

## 快速开始

### 1. 环境准备（默认中国大陆镜像，优先零下载复用）

先做只读体检（不会偷偷联网下载）：

```bash
python -X utf8 scripts/setup_env.py
```

- 如果电脑已安装 **QGIS** 或 **ArcGIS Pro**，直接用软件自带 Python 3 运行 `scripts/adaptive_colorramp.py` 即可**零下载自动启用 GDAL 后端**（ArcGIS Pro 建议加 `-s`）。
- 如果电脑仅安装了 **ArcMap 10.x**，可直接用 ArcMap 自带 Python 2.7（内置 `arcpy` + `numpy` + `matplotlib`）**零下载运行** `scripts/adaptive_colorramp_arcmap_py2.py`。
- 如使用独立 Python 3.10–3.12 且缺少依赖，默认使用**中国大陆镜像（清华源）**安装预编译包：

```bash
python -X utf8 scripts/setup_env.py --install --venv .venv
```

或手动执行清华镜像命令（阿里云备选：`https://mirrors.aliyun.com/pypi/simple/`）：

```bash
python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary :all: numpy rasterio pillow
```

### 2. 一键运行

先看内置 6 套色带长什么样（直接打开静态预览图或离线交互网页）：
- 静态总览图：[references/palettes/palette_gallery.png](references/palettes/palette_gallery.png)
- 离线交互预览页（可点击复制色号与命令）：[references/palettes/palette_gallery.html](references/palettes/palette_gallery.html)

命令行查看 6 套内置地形色带：

```bash
python -X utf8 scripts/adaptive_colorramp.py --list-palettes
```

默认输出全部三款软件（自动在 DEM 同级建输出文件夹，并生成专属 `使用说明.md`）：

```bash
python -X utf8 scripts/adaptive_colorramp.py --dem "你的地形DEM.tif"
```

仅输出指定软件（如只给 QGIS 用，只生成 QGIS 文件和 QGIS 专属使用说明）或换经典色带：

```bash
python -X utf8 scripts/adaptive_colorramp.py --dem "你的地形DEM.tif" --software qgis --palette esri_elevation_4
```

### 3. （可选）交付自检

```bash
python -X utf8 scripts/validate_outputs.py "<输出目录>"
```

## 输出与使用方式

每次运行都会在输出目录内自动生成一份与本次所选软件严格匹配的 **`使用说明.md`**，并在运行结束与 AI 回复中直接提醒每个文件的使用方式：
- **QGIS**（`--software qgis`，自动输出同级同名 `.qml`）：默认在**原 DEM 同目录**生成完全同名的 `<原DEM名>.qml`（已有同名文件会询问是否覆盖），**直接把原 DEM 拖入 QGIS 即可自动应用样式**；输出目录同时保留备份 `*_QGIS.qml`（可拖到图层面板该图层上加载）与 `*_QGIS_ColorTable.txt`。
- **ArcGIS Pro**（`--software arcgispro`，可直拖或配合原 DEM）：原 DEM 未移动时可直接拖入 `*_ArcGISPro.lyrx`；移动过原 DEM 则先拖原 DEM 再「导入符号系统」选择 `.lyrx`。
- **ArcMap 10.x**（`--software arcmap`，可直接拖入）：直接拖入 `*_ArcMap_Precolored_RGB.tif` 即可显示彩色底图；或保持 `*_ArcMap_Mapped8bit.tif` 与旁边同名 `.clr` 在同目录后直接拖入自动着色。

完整三软件通用参考见 [references/software-import-guide.md](references/software-import-guide.md)。
