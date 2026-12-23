---
name: gishui-color-ramp
version: "0.2.0"
display_name: "GIS荟地形调色带"
display_name_en: "GIShui Terrain Color Ramp"
description: "GIS荟地形调色带（GIShui Terrain Color Ramp）。当用户需要给 DEM 地形数据生成自适应色带、解决换地区套用固定色带发闷或拉出假雪山问题、切换内置 6 套经典地形风格，或按需导出 QGIS（.qml/.txt）、ArcGIS Pro（.lyrx）、ArcMap（映射栅格+.clr / 预着色 RGB GeoTIFF）及专属使用说明时启用。属于 Tier 2（零 GIS 软件依赖内核 + 多软件交付型）。"
description_zh: "按 DEM 高程分布自适应重排地形色带，内置 6 套经典风格预览，支持三款 GIS 软件自带 Python 零下载运行与按需导出专属使用说明。"
description_en: "Adaptive terrain color ramp generator for DEM GeoTIFFs with 6 built-in previewed palettes, zero-download GIS Python reuse, and on-demand exports for QGIS, ArcGIS Pro, and ArcMap."
metadata:
  author: "GIS荟 (hygnic)"
  version: "0.2.0"
---

# GIS荟地形调色带（`gishui-color-ramp`）

- **分级**：Tier 2（运行期零 GIS 软件依赖；按需输出目标软件文件与专属 `使用说明.md`）
- **核心脚本**：`scripts/adaptive_colorramp.py`（Python 3 主引擎）、`scripts/adaptive_colorramp_arcmap_py2.py`（ArcMap 10.x 自带 Python 2.7 零下载兼容版）、`scripts/setup_env.py`、`scripts/validate_outputs.py`

## 环境依赖与国内镜像硬规则

1. **优先零下载复用三款 GIS 软件自带 Python**：
   - **QGIS / ArcGIS Pro（Python 3）**：主脚本支持双栅格后端（`rasterio` 优先，自动回退 `osgeo.gdal`），直接复用软件自带 Python 零下载运行（ArcGIS Pro 建议加 `-s` 隔离用户站点包）。
   - **ArcMap 10.x（Python 2.7）**：直接复用 ArcMap 自带 Python 2.7（内置 `arcpy` + `numpy` + `matplotlib`）运行 `scripts/adaptive_colorramp_arcmap_py2.py`，同样**零下载**。
   - 先运行只读体检 `python -X utf8 scripts/setup_env.py` 查看本机可用环境。
2. **禁止默认直连境外源**：确需为独立 Python 3 安装缺失依赖（`numpy`、`pillow`、`rasterio`）时，**必须先告知用户确认**，并一律走中国大陆镜像（默认清华大学 TUNA `https://pypi.tuna.tsinghua.edu.cn/simple`，阿里云/中科大兜底）加 `--only-binary :all:`，禁止不带镜像直接执行 `pip install`：
   ```bash
   python -X utf8 scripts/setup_env.py --install --venv .venv
   ```

## 内置 6 套参考地形色带（会话内必须先给用户看图挑色）

- **预览图**：[palette_gallery.png](references/palettes/palette_gallery.png)
- **离线交互预览页**：[palette_gallery.html](references/palettes/palette_gallery.html)
- **会话展示硬要求**：当用户首次调用本 Skill 或尚未明确指定色带风格时，**先在会话中把内置 6 套色带预览图（`palette_gallery.png`）或交互预览页（`palette_gallery.html`）展示给用户看**，让用户直观挑选心仪风格（或直接默认使用 `terracotta_ochre` 赭石岩彩），再执行生成。

运行 `python -X utf8 scripts/adaptive_colorramp.py --list-palettes` 可查看全部色带：

| 简称 | 中文风格名 | 风格与适用场景 |
| :--- | :--- | :--- |
| `terracotta_ochre`（默认） | 赭石岩彩 | 柔绿→暖沙黄→赭石→深岩褐→暖雪白；质感温润，挂图/三维底图首选 |
| `esri_elevation_4` | 柔雅雪峰 | 明度干净通透，叠加矢量路网与注记不抢主体 |
| `esri_elevation_11` | 青绿山地 | 清新青绿基调，适合流域、江南与西南湿润山地 |
| `qgis_wiki_land` | 维基学术地形 | 典雅柔和，学术论文附图与科普图册耐看 |
| `qgis_dem_screen` | 鲜明丘陵 | 无雪封顶（翠绿→金黄→焦糖棕），适合平原与低山丘陵 |
| `esri_elevation_1` | 经典分层设色 | 传统高辨识度（青绿→金黄→绛红→棕→白），适合科研汇报 |

## 适用边界

- **支持**：单波段米制陆地高程 GeoTIFF DEM（支持超大栅格、投影/地理坐标系、局部滨海负高程）。
- **不支持 / 预警**：① 3 波段以上彩色卫星图/正射底图默认报错拦截；② 0–65535 拉伸过的 16 位高度图或 Blender 位移图请先还原米制高程或加 `--no-gamut-clip`；③ 含深海测深（`< -500 m`）需先裁剪陆地；④ `-9999` 等背景黑边请先声明为 NoData。

## 标准工作流（4 步闭环）

### 1. 按目标软件生成色带包与对比预览图

```bash
python -X utf8 scripts/adaptive_colorramp.py --dem "<输入DEM.tif>" --software all --palette terracotta_ochre
```

- `--software` 可选：`all`（默认三软件全出）、`qgis`、`arcgispro`、`arcmap`，支持逗号多选（如 `qgis,arcgispro`）。
- **每次运行都会在输出目录自动生成 `使用说明.md`**，内容严格只包含本次所选软件的导入步骤与准确文件名（用户只选 `qgis` 时，就只输出 QGIS 文件与 QGIS 使用说明）。

### 2. 必须读图自检（视觉闭环）

打开 `<名称>_固定vs自适应对比图.png` 核对效果。用户对话使用时直接口述问题，由 AI 换算下表参数重跑（赭石岩彩刻度：`0.0 柔绿 → 0.25 暖沙黄 → 0.50 浅赭石 → 0.75 深岩褐 → 0.90+ 雪白`）：

| 画面症状 | 调整建议 |
| :--- | :--- |
| 平原/低山拉出假雪顶 | 调低 `--u-top`（`0.40–0.48`）或换无雪款 `--palette qgis_dem_screen` |
| 盆地/平原绿成一片发闷 | 调高 `--alpha`（`0.60–0.72`）或略降 `--gamma`（`0.90`） |
| 高原主体大面积泛白 | 调高 `--gamma`（`1.15–1.25`）或略降 `--alpha` |
| 干旱高原盆地底色偏绿 | 调高 `--u-bot`（`0.16–0.22`） |
| ArcMap 需要原图全分辨率 | 加 `--export-max-size 0` |

### 3. 自动格式校验

```bash
python -X utf8 scripts/validate_outputs.py "<输出目录>"
```

### 4. 交付与提醒

交付时指明对比预览图、本次输出目录内自动生成的 `使用说明.md` 及对应软件入口文件，详见[通用导入参考](references/software-import-guide.md)。
