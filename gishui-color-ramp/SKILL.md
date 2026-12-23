---
name: gishui-color-ramp
version: "0.1.0"
display_name: "GIS荟调色带"
display_name_en: "GIShui Color Ramp"
description: "GIS荟调色带（GIShui Color Ramp）。当用户需要给 DEM 地形数据生成自适应色带、解决换地区套用固定色带发闷或拉出假雪山问题，或一次性零依赖导出 QGIS（.qml/.txt）、ArcGIS Pro（.lyrx/.stylx）与 ArcMap（映射栅格+.clr / 预着色 RGB GeoTIFF）地形着色文件时使用。"
description_zh: "按 DEM 实际高程分布自适应重排地形色带，防平原假雪山、防高原发暗，零 GIS 软件依赖导出 QGIS / ArcGIS Pro / ArcMap 三端文件。"
description_en: "Adaptive terrain color ramp generator for DEM GeoTIFFs. Automatically adapts color gamut and stops to local elevation distributions and exports ready-to-use files for QGIS, ArcGIS Pro, and ArcMap without desktop GIS dependencies."
metadata:
  version: "0.1.0"
  author: "GIS荟 (hygnic)"
---

# GIS荟调色带 · GIShui Color Ramp

- **运行方式**：零 GIS 桌面软件依赖内核 + 多软件交付（运行期仅需 Python，产出可直接导入 QGIS / ArcGIS Pro / ArcMap）
- **默认参考色带**：`references/palettes/terracotta_ochre.json`（赭石岩彩，线性光插值语义）
- **核心脚本**：`scripts/adaptive_colorramp.py`、`scripts/validate_outputs.py`

## 适用与不适用边界

- **支持**：任意单波段陆地高程 GeoTIFF DEM（单位：米；支持超大栅格、投影/地理坐标系及局部滨海/洼地负高程）。
- **不适用 / 需注意**：
  1. **彩色卫星影像 / 正射底图（3 波段以上 RGB）**：不是高程数据，脚本会默认报错拦截。
  2. **0–65535 拉伸过的 16 位灰度高度图 / Blender 位移图**：高程值已脱离真实海拔米，建议先解码回真实米制高程，或加 `--no-gamut-clip` 仅做分布重排。
  3. **含大片深海测深（< -500 m）的海陆一体 DEM**：当前版本默认按陆地单色带处理；如需海陆分色请先裁剪陆地。
  4. **外围黑边（如 `-9999` / `-32768`）未声明为 NoData**：脚本会自动发出预警，请先在 GIS 中设置 NoData 后重跑。

## 标准工作流（4 步闭环）

### 1. 一键运行（只需填 DEM 路径即可）

```bash
python -X utf8 scripts/adaptive_colorramp.py --dem "<输入DEM.tif>"
```

如需自定义输出目录和名称前缀（单行通用，CMD / PowerShell / macOS 均适用）：

```bash
python -X utf8 scripts/adaptive_colorramp.py --dem "<输入DEM.tif>" --out "<输出目录>" --name "<区域名称>"
```

### 2. 读图自检（视觉闭环）

打开输出的 `<区域名称>_固定vs自适应对比图.png` 进行复核。**用户通过 AI 对话使用时无需记参数名，直接用自然语言描述画面问题（如“山顶太白”“盆地发闷”），由 AI 换算下表参数重跑**：

> 赭石岩彩色域刻度参考：`0.0 柔绿 → 0.25 暖沙黄 → 0.50 浅赭石 → 0.75 高山深岩褐 → 0.90+ 雪峰暖白`

| 画面症状（看图说人话） | 调整建议 | 参数说明 |
| :--- | :--- | :--- |
| 平原/低山被拉出假雪顶 | 调低 `--u-top`（如 `0.40–0.48`） | 限制色带最高封顶色，不进入雪白色段 |
| 盆地/平原绿成一整片、发闷 | 调高 `--alpha`（如 `0.60–0.72`）或略降 `--gamma`（`0.90`） | 增加低地色阶占比（默认按地貌自动 `0.46–0.68`） |
| 高原主体大面积泛白/发灰 | 调高 `--gamma`（如 `1.15–1.25`）或略降 `--alpha` | 压住雪线高度，恢复高原赭岩质感 |
| 干旱高原盆地底色偏绿 | 调高 `--u-bot`（如 `0.16–0.22`） | 从暖沙黄起步，避免高海拔盆地像江南绿地 |
| ArcMap 需要原图全分辨率印刷 | 加 `--export-max-size 0` | 默认限宽 `2048 px` 兼顾速度，设 `0` 导出全分辨率 |

### 3. 自动格式规范校验

```bash
python -X utf8 scripts/validate_outputs.py "<输出目录>"
```

确保输出 `[PASS]`，确认 `.qml`、`.txt`、`.lyrx`、`.stylx`、Esri `.clr`（非负整数/无注释头）与辅助 GeoTIFF 全部合规。

### 4. 向用户交付并附三软件导入指引

交付时按终端输出的 4 类入口清晰告知用户对应软件该拿哪个文件，并按 [references/software-import-guide.md](references/software-import-guide.md) 提醒“不可跨区直套、叠加山影还原立体感、ArcMap 辅助栅格仅作底图显示”三条关键注意事项。
