---
name: gishui-vector-qc
version: "1.1.2"
display_name: "GIS荟矢量快检"
display_name_en: "GIShui Vector QC"
description: "只读检查 FileGDB、单个 SHP 或文件夹内的 Shapefile。适用于 GIS 入库前自查，排查尖锐角、自相交、悬挂点、过冲欠伸、面重叠与缝隙、重复要素、属性值域和坐标系问题。可选国土调查模板，输出 HTML 报告、Excel 明细、SHP 错误定位文件夹和 JSON。"
description_zh: "只读快检 FileGDB 与 SHP 的 65 项几何、拓扑、属性与坐标系问题，输出 HTML 报告、Excel 明细和 SHP 错误定位图层。由Astra6.3监督调整制作"
description_en: "Read-only vector QC for FileGDB and Shapefiles across 65 geometry, topology, attribute, and CRS rules, outputting HTML, Excel, and SHP error layers. Supervised and refined by Astra6.3."
metadata:
  author: "GIS荟 (hygnic)"
  version: "1.1.2"
---

# GIS荟矢量快检

先确定输入路径。文件夹模式递归查找 SHP，跳过其中的 .gdb 子目录。查库时直接传入 .gdb。用户要求两种格式都检查时分别运行。输入文件只读，所有成果写入源数据之外的新目录。

## 运行

以下命令从本 Skill 根目录执行。先用现有 Python 检测驱动。命令参数独立传入，带空格的路径用引号包裹。

```powershell
python -B -X utf8 scripts/vector_qc.py --doctor
python -B -X utf8 scripts/vector_qc.py "D:/交付/散装SHP"
python -B -X utf8 scripts/vector_qc.py "D:/交付/调查.gdb" --profile land-survey --mode full -o "D:/成果/国土快检"
```

- 默认 quick 全量遍历要素，检查几何、近邻、相交重叠、悬挂点、属性和基础文件。用户提到缝隙、共边、孤立线、冗余节点、全面质检时加 `--mode full`。仅扫本层目录用 `--flat`。
- 只在明确要求国土调查、三调或变更调查质检时加 `--profile land-survey`。核对实际图层、地类字段及单位，按需读 [国土模板与依据](references/国土模板与依据.md)。
- 有指定阈值、业务字段、边界或图层对应关系时，按 [自定义规则](references/自定义规则.md) 在工作目录填写 JSON，传 `--config`。保留原始模板。处理业务例外与结果解释时读 [检查范围](references/检查范围.md)。

## 交付

读取 `04_质检摘要.json`，报告模式、图层数、已读要素数、错误/警告/提示数、未检原因和优先复核项。附 HTML、Excel 和 `03_错误定位/` 文件夹路径。按 `spatial_layers` 列出实际生成的 SHP，交付时保留同名配套文件。

用 SHP 的 `issue_id` 对照 Excel 的“问题ID”，按 `src_layer` 和 `src_id` 回查源要素。一个问题可对应多条空间记录。无可定位问题时文件夹为空，按明细解释原因。

返回码 0 表示流程完成，3 表示部分检查未完成，2 表示参数、输入、环境或写出异常。失败时查看标准错误，确认报告和摘要俱全后再使用本轮输出。正式入库按项目适用规范及官方软件验收。

## 环境

Python 3.10+，GDAL 3.6+ 的 osgeo（OpenFileGDB、可写的 ESRI Shapefile），Shapely 2.x、NumPy、pyproj、openpyxl。启动器优先隔离探测当前解释器，再尝试当前用户环境及 Windows 标准路径下已有的 ArcGIS Pro Python。也可用已有 QGIS 的 python-qgis*.bat 或独立 conda 环境调用同一脚本。离线运行。依赖缺失时，说明缺项并优先复用已有环境。用户选择新建独立环境时可用以下示例。

`conda create -n vector-qc --override-channels -c https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/conda-forge python=3.11 "gdal>=3.6" "shapely>=2,<3" numpy pyproj openpyxl`

使用该环境的 Python 重新运行 `--doctor`。
