# GIS荟调色带 · GIShui Color Ramp

把一张 DEM 丢给 AI 或脚本，**不依赖 QGIS / ArcGIS Pro / ArcMap 运行环境**，自动分析地形高程分布、避免“换个地方色带就废掉”（平原绿成一片 / 低丘拉出假雪山 / 高原发暗发闷），并一键导出三款 GIS 软件可直接导入的地形样式文件。

## 使用前确认（支持 / 不支持）

- **支持**：单波段、单位为米的陆地高程 DEM（GeoTIFF `.tif`，支持超大文件和含局部负高程的滨海/洼地）。
- **不支持 / 需先处理**：
  - 彩色卫星影像 / 航拍正射底图（3 波段以上 RGB，脚本会自动拦截提醒）；
  - 0–65535 拉伸过的 16 位灰度高度图 / Blender 位移图（请先还原真实米制高程，或加 `--no-gamut-clip`）；
  - 含大片深海的海陆一体 DEM（当前版本默认按陆地单色带处理）；
  - 四周黑边（如 `-9999`）未设为 NoData 的 DEM（先在 GIS 里定义 NoData 效果更好）。

## 快速开始（30 秒跑通）

### 1. 环境要求
- Python 3.10+，安装 3 个基础包即可（无需安装任何 GIS 桌面软件）：

```bash
pip install numpy rasterio pillow
```

国内网络较慢时可用清华镜像：

```bash
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple numpy rasterio pillow
```

### 2. 一键运行（只需填 DEM 路径）

> 提示：路径含空格或中文时请保留双引号；可以直接把 `.tif` 文件拖进命令行窗口自动填入路径。

```bash
python -X utf8 scripts/adaptive_colorramp.py --dem "你的地形DEM.tif"
```

默认会在 DEM 同级目录自动创建 `<文件名>_自适应色带/` 文件夹。也可手动指定输出目录和名称：

```bash
python -X utf8 scripts/adaptive_colorramp.py --dem "你的地形DEM.tif" --out "./output_sample" --name "示例区域"
```

### 3. （可选）校验导出文件格式是否合规

供交付前自检或开发者排错使用，普通用户直接看预览图并导入软件即可：

```bash
python -X utf8 scripts/validate_outputs.py "./output_sample"
```

## 看图不满意怎么调？

如果你是通过 AI 对话使用本 Skill，**不用记参数名**，直接告诉 AI“山顶太白了 / 平原绿成一片发闷 / 柴达木底色太绿”，让 AI 自动调参重跑即可。手动调参参考（赭石岩彩：`0.0 柔绿 → 0.25 暖沙黄 → 0.50 浅赭石 → 0.75 深岩褐 → 0.90+ 雪峰白`）：
- 低山拉出假雪顶 → 加 `--u-top 0.45`
- 平原/盆地层次不够 → 加 `--alpha 0.65`
- 高原大面积泛白 → 加 `--gamma 1.18`
- 高原盆地偏绿 → 加 `--u-bot 0.18`

## 输出文件怎么选？

运行结束时终端会按软件打印准确入口文件：
- **先看效果**：`*_固定vs自适应对比图.png`、`*_色带图例卡.png`
- **用 QGIS**：拿 `*_QGIS.qml`（推荐）或 `*_QGIS_ColorTable.txt`
- **用 ArcGIS Pro**：拿 `*_ArcGISPro.lyrx`（推荐）或 `*_ArcGISPro.stylx`
- **用 ArcMap 10.x**：拿 `*_ArcMap_Mapped8bit.tif`（同文件夹保留同名 `.clr`）或 `*_ArcMap_Precolored_RGB.tif`
- **通用参考**：`*_色标对照表.csv`、`*_元数据报告.json`

详细的三软件点击步骤与防踩坑提示见 [references/software-import-guide.md](references/software-import-guide.md)。

GIS荟　v0.1.0
