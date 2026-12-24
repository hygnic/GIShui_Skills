# GIS荟数据 · GIShui Find Data

想找全国 12.5 米高程、七普人口栅格或长江流域边界？这个 Skill 帮你在 GIS荟 的分享目录中找到存放位置。2026-12-23 核对的快照包含 27 个一级目录、225 条二级记录，其中包括说明文件和迁移提示。安装包内含目录与检索工具，数据文件按需到网盘下载。

## 第一次使用

从 [GitHub Releases](https://github.com/hygnic/GIShui_Skills/releases/tag/gishui-find-data-v1.4.0) 的 Assets 或[夸克网盘](https://pan.quark.cn/s/dcb889de431c)下载 `gishui-find-data-v1.4.0.zip`。夸克下载需要登录。升级时用新版替换原来的 `gishui-find-data`（若此前装过旧标识 `gis-data-navigator`，请移除旧目录后安装新版），刷新后在技能列表中查找 `GIShui Find Data` 或 `GIS荟数据`。只想查目录也可以直接在线打开[完整目录](references/catalog.md)。

**直接查目录**　打开[完整目录](references/catalog.md)，按 Ctrl+F 或 ⌘F 搜关键词。试试“七普”、PopSE 或 100m。打开主库并输入提取码 jsan。按完整路径，从 / 左边的名称开始逐层点文件夹。用普通文本编辑器也能查看完整目录。

[百度网盘主库](https://pan.baidu.com/s/1frZT7S-oYLmiDm6eccH5mw?pwd=jsan)　提取码 jsan

在线图源请打开[分享杂项](https://pan.baidu.com/s/1c55CkOB-zK9gMjBt3BwdTA?pwd=xajl)，输入提取码 xajl，再点开 20.GIS荟收集在线地图服务。失效时回复公众号「GIS荟」的杂杂项。

**让 AI 帮你找**　在支持 Skill 的应用里导入 ZIP。手动安装时把 ZIP 解压到名为 gishui-find-data 的单独文件夹，确保打开文件夹就能看到 SKILL.md 和 references，再按应用说明添加这个文件夹。刷新技能列表或新开对话，试着问：

> 用「GIS荟数据」帮我找全国分省的 12.5 米高程数据，告诉我打开哪个文件夹。

答案示例　01.DEM/07_ALOS_全国分省12.5m高程DEM。打开网盘，依次点 01.DEM 和 07_ALOS_全国分省12.5m高程DEM。再按需要进入省份文件夹。快照记录的是目录，实际内容和大小要进网盘查看。

也可以一次找两项。

> 用「GIS荟数据」查找七普的 100 米人口栅格和全国区县级人口统计表，列出各自的网盘路径。

在 `06.人口数据` 下，查看区县内部的人口分布可选 `02_2020年第七次人口普查100m分辨率人口栅格(PopSE)`。按区县汇总时，查看 `05_第七次人口普查全国区县级矢量与表格数据`，使用前核对表内字段。

## 从网盘下载

1. 打开分享后，先点进与分享同名的文件夹，再按目录编号逐层打开。页面可能默认全选，先取消全选，再勾选需要的单个文件，查看大小后点「下载」。
2. 网页可浏览分享目录。下载时如提示登录，请在百度官方页面自行登录。整夹下载可能需要百度网盘客户端，也可进入文件夹选择单个文件。
3. 先读说明文件或小样。核对地区、年份、分辨率、字段、单位和使用许可后，再下载大文件。网盘提取码用于打开分享，解压密码用于解开压缩包。若有分卷，先下载同一组全部文件，保留原件并操作副本。

## 查找和核对

- 搜不到时试“高程”“流域”，或“七普”、第七次人口普查、PopSE、100m；也支持年份区间（如 `2022 人口 栅格`）、单位换算（`1000米` 与 `1km`）及常用缩写（如 `CNBH`、`夜光`、`高铁`）。
- 建筑高度候选里，64个城市项明确写了范围，另一项名称没有写范围。需要指定地区时，先找城市清单和数据说明。
- 目录只有两层，具体覆盖范围、年份、格式可能要进网盘看说明。文件夹名不能确认文件内容，也不能证明数据年份。
- 若在找 1 米 DEM，请先看完整候选名。全球 1 米树冠高度模型是冠层数据，不是地面 DEM。

## 遇到问题

- **AI 没找到 Skill**　检查有没有多套一层文件夹。没有 Python 时直接看完整目录，也可以把目录交给 AI 查找。
- **主库链接失效**　在公众号「GIS荟」回复 djb。在线图源已迁移，进入分享杂项下的 20.GIS荟收集在线地图服务，或回复杂杂项。
- **脚本报错、缺文件或解压失败**　记下终端末尾的错误，确认文件完整后重新解压整包，再按支持环境的应用说明导入 Skill。目录查询和下载由官方页面完成，不需要在 AI 工具里提交账号、Cookie 或密码。

## 可选命令行查询

有 Python 3.8 或更高版本时，在解压目录打开终端。Windows 可用 py -3，macOS 和 Linux 常用 python3。无需安装额外的库。没有 Python 时查看上方完整目录。

```text
python -X utf8 scripts/search_data.py 全国 分省 12.5米 高程
python -X utf8 scripts/search_data.py 七普 100m
python -X utf8 scripts/search_data.py "七普的100米人口栅格和全国区县级人口统计表"
python -X utf8 scripts/search_data.py 长江流域 边界
python -X utf8 scripts/search_data.py 2026 行政区划
python -X utf8 scripts/search_data.py --categories
python -X utf8 scripts/search_data.py --list 07
python -X utf8 scripts/search_data.py --links
```

命令行直接输入关键词，多个条件用空格隔开。若结果提示「相关候选」，请核对尚未确认的条件。例如搜「全国 建筑 高度」会列出带高度的资料，具体城市范围需查看城市清单。

GIS荟　v1.4.0
