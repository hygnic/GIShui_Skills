# GIS荟 Skills

面向 GIS 制图、数据查找与矢量质检的开源 AI Skill 集合，让 AI 直接帮你找数据、调地形色带、做矢量拓扑快检，并输出主流 GIS 软件可用的文件。

## 已发布的 Skill

| Skill | 用途 | 安装包 / 源码 | 使用说明 |
| --- | --- | --- | --- |
| [GIS荟数据 · GIShui Find Data](gishui-find-data/) | 查找高程、人口、行政区划、建筑、遥感影像等资料 | [下载 v1.4.2 ZIP](https://github.com/hygnic/GIShui_Skills/releases/download/gishui-find-data-v1.4.2/gishui-find-data-v1.4.2.zip) · [夸克网盘](https://pan.quark.cn/s/dcb889de431c) | [新手指南](gishui-find-data/README.md) · [版本记录](https://github.com/hygnic/GIShui_Skills/releases/tag/gishui-find-data-v1.4.2) |
| [GIS荟矢量快检 · GIShui Vector QC](gishui-vector-qc/) | 只读检查 FileGDB / SHP 的 65 项几何、拓扑、属性与坐标系问题，可选国土调查模板，输出 HTML 报告、Excel 明细与按原坐标系分层的 SHP 错误定位文件夹 | [下载 v1.1.1 ZIP](https://github.com/hygnic/GIShui_Skills/releases/download/gishui-vector-qc-v1.1.1/gishui-vector-qc-v1.1.1.zip) · [夸克网盘](https://pan.quark.cn/s/c3806ae646f3) | [新手指南](gishui-vector-qc/README.md) · [检查范围](gishui-vector-qc/references/检查范围.md) · [版本记录](https://github.com/hygnic/GIShui_Skills/releases/tag/gishui-vector-qc-v1.1.1) |
| [GIS荟地形调色带 · GIShui Terrain Color Ramp](gishui-color-ramp/) | 按 DEM 高程分布自适应重排地形色带，内置 6 套经典风格预览，支持三软件自带 Python 零下载运行与按需导出 QGIS / ArcGIS Pro / ArcMap 文件及专属使用说明 | [下载 v0.2.2 ZIP](https://github.com/hygnic/GIShui_Skills/releases/download/gishui-color-ramp-v0.2.2/gishui-color-ramp-v0.2.2.zip) · [夸克网盘](https://pan.quark.cn/s/86a7d93762b4) | [新手指南](gishui-color-ramp/README.md) · [6 套色带预览](gishui-color-ramp/references/palettes/palette_gallery.png) · [三软件导入参考](gishui-color-ramp/references/software-import-guide.md) · [版本记录](https://github.com/hygnic/GIShui_Skills/releases/tag/gishui-color-ramp-v0.2.2) |

## 第一次使用

**直接查目录**　打开[完整数据目录](gishui-find-data/references/catalog.md)，按 Ctrl+F 或 ⌘F 搜索 `ALOS`、`PopSE` 或「长江流域」。2026 年 12 月 23 日核对的目录包含 27 个一级目录和 225 条二级记录，其中包括说明文件和迁移提示。

**让 AI 帮你找**　下载上表中的 ZIP，导入支持 Skill 的应用。手动安装时，解压到 `gishui-find-data` 文件夹，确认打开文件夹就能看到 `SKILL.md`，再按应用说明添加该文件夹。

新开对话后，可以这样问。

> 帮我找全国分省的 12.5 米高程数据，告诉我打开哪个文件夹。

在网盘主库依次打开 `01.DEM` → `07_ALOS_全国分省12.5m高程DEM`，再选择需要的省份。

也可以一次问两项，试试「用『GIS荟数据』查找七普的 100 米人口栅格和全国区县级人口统计表，列出各自的网盘路径。」

目录可离线查询。数据文件按需从网盘下载，覆盖范围、精度和使用许可请查看对应数据集的说明。
