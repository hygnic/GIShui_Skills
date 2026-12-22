# GIS荟 Skills

用自然语言查找 GIS 数据。告诉 AI 你需要的地区、年份和分辨率，它会给出匹配的目录路径和网盘入口。

## 已发布的 Skill

| Skill | 用途 | 安装包 | 使用说明 |
| --- | --- | --- | --- |
| [找数据 · GIShui Find Data](gis-data-navigator/) | 查找高程、人口、行政区划、建筑、遥感影像等资料 | [下载 v1.2.2 ZIP](https://github.com/hygnic/GIShui_Skills/releases/download/gis-data-navigator-v1.2.2/gis-data-navigator-v1.2.2.zip) · [夸克网盘](https://pan.quark.cn/s/dcb889de431c) | [新手指南](gis-data-navigator/README.md) · [版本记录](https://github.com/hygnic/GIShui_Skills/releases/tag/gis-data-navigator-v1.2.2) |

## 第一次使用

**直接查目录**　打开[完整数据目录](gis-data-navigator/references/catalog.md)，按 Ctrl+F 或 ⌘F 搜索 `ALOS`、`PopSE` 或「长江流域」。2026 年 12 月 23 日核对的目录包含 27 个一级目录和 225 条二级记录，其中包括说明文件和迁移提示。

**让 AI 帮你找**　下载上表中的 ZIP，导入支持 Skill 的应用。手动安装时，解压到 `gis-data-navigator` 文件夹，确认打开文件夹就能看到 `SKILL.md`，再按应用说明添加该文件夹。

新开对话后，可以这样问。

> 帮我找全国分省的 12.5 米高程数据，告诉我打开哪个文件夹。

在网盘主库依次打开 `01.DEM` → `07_ALOS_全国分省12.5m高程DEM`，再选择需要的省份。

也可以一次问两项，试试「用『找数据』查找七普的 100 米人口栅格和全国区县级人口统计表，列出各自的网盘路径。」

目录可离线查询。数据文件按需从网盘下载，覆盖范围、精度和使用许可请查看对应数据集的说明。
