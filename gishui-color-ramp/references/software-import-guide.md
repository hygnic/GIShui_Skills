# 三大 GIS 软件导入指南（QGIS / ArcGIS Pro / ArcMap）

> 本 Skill 生成的所有文件均为**零桌面软件依赖**产出。以下为各软件真机导入的最短点击路径与新手防踩坑提醒。

## 导入前必看 3 件事

1. **不可跨地区直接套用**：本工具生成的 `.qml` / `.lyrx` / `.txt` 绑定了**当前这块 DEM 的专属高程区间与分布**。例如用山东 DEM 生成的 `.qml`，不能直接套给西藏或四川 DEM——换地区请重新运行一次（10 秒出图）。
2. **想要预览图同款立体感，请叠加一层山影（Hillshade）**：对比预览图为了方便审阅内置了模拟山影；导入 GIS 软件后显示的是**纯色高程渲染**。在对应软件中把原始 DEM 复制一层设为山体阴影，再将彩色层或山影层混合模式设为 **正片叠底（Multiply）** 即可获得同款立体质感。
3. **ArcMap 导出的两个 `.tif` 仅作视觉底图显示**：`Mapped8bit.tif` 的像元值已转换为 `0–254` 色阶编号，`Precolored_RGB.tif` 是纯 RGB 彩色图，且两者默认最大边长限制在 `2048 px`。**严禁拿这两个文件去查海拔、提取等高线、算坡度或做水文分析**（空间分析请始终使用原始 DEM；如需全分辨率大幅面印刷，运行脚本时加 `--export-max-size 0`）。

---

## 1. QGIS（3.22 – 3.44+，推荐用 `.qml`）

### 方式 A：加载 `.qml` 样式（100% 还原，一步到位）
1. 将**原始 DEM `.tif`** 拖入 QGIS 图层面板。
2. 右键该 DEM 图层 → **属性（Properties）** → **符号化（Symbology）**。
3. 点击左下角 **样式（Style）** → **加载样式（Load Style...）** → 选择 `*_QGIS.qml` → 点击 **应用 / 确定**。

### 方式 B：导入 `.txt` 颜色表（适合仅替换色标）
1. 在图层属性 → **符号化** 中将渲染类型设为 **单波段伪彩色（Singleband pseudocolor）**。
2. 点击色标列表右侧的文件夹图标 **从文件加载颜色表（Load color map from file）** → 选择 `*_QGIS_ColorTable.txt` → 确定。

- **叠加山影快捷法**：右键原始 DEM → 复制图层 → 上层渲染类型改为 **山体阴影（Hillshade）**，勾选 **多方向（Multidirectional）**，在图层渲染下方将 **混合模式（Blending mode）** 设为 **正片叠底（Multiply）**。

---

## 2. ArcGIS Pro（3.x，推荐用 `.lyrx` 导入符号系统）

### 方式 A（最推荐）：导入 `.lyrx` 图层符号系统（防断链、最精准）
1. 将**原始 DEM `.tif`** 加载到 ArcGIS Pro 地图中并选中该图层。
2. 顶部功能区切到 **栅格图层（Raster Layer）** → 点击 **符号系统（Symbology）** 右侧菜单 → **导入符号系统（Import Symbology）**（或在地理处理工具搜索 `Apply Symbology From Layer`）。
3. 将 **符号系统图层（Symbology Layer）** 选为 `*_ArcGISPro.lyrx`，运行即可精准应用不等距色带与自定义拉伸上下限。
   - **避坑提醒**：虽然也可以直接把 `.lyrx` 拖进地图窗口，但若你移动/重命名了原 DEM 或把文件发给同事，直接拖拽会出现红色感叹号断链；**用“导入符号系统”挂到你已加载的 DEM 上永远不会断链**。
   - **版本说明**：本原型按 ArcGIS Pro 3.4 CIM 规范生成（已在 Pro 3.4 实测通过）；若使用较早的 Pro 3.0–3.2 遇到版本提示，可改用下方的 `.stylx` 或导出 QGIS/RGB 底图方案。

### 方式 B：导入 `.stylx` 样式库（收进个人色带库）
1. 顶部菜单点击 **插入（Insert）** → **样式（Styles）** → **添加（Add）** → **添加样式（Add Style）** → 选择 `*_ArcGISPro.stylx`。
2. 打开 DEM 图层的 **符号系统（Symbology）→ 拉伸（Stretch）**，在 **配色方案（Color scheme）** 下拉列表选中新添加的自适应色带。
3. **关键防漂移两步（必须设置，否则颜色会跑偏）**：
   - 将 **拉伸类型（Stretch type）** 设为 **最小值-最大值（Minimum Maximum）**；
   - 将 **统计数据（Statistics）** 从“数据集”切换为 **自定义（Custom）**，然后按同目录 `*_色标对照表.csv` 的首行和末行高程值填入 **最小值 / 最大值**。

- **叠加山影快捷法**：在 **影像 → 栅格函数** 中用原始 DEM 生成 **山体阴影（Hillshade）** 放上方，选中该山影层，在顶部 **栅格图层 → 图层混合（Layer Blend）** 设为 **正片叠底（Multiply）**。

---

## 3. ArcMap 10.x（零 COM 风险双轨方案）

> **为什么不给 ArcMap 直接生成 `.lyr` / `.style`？**
> ArcMap 的 `.lyr` / `.style` 为旧版封闭二进制格式，且 Esri 原生 `.clr` **只接受非负整数**（浮点或负高程 DEM 直接导入会失败）。因此本工具为 ArcMap 提供以下两种 100% 跨版本稳定的显示底图交付物：

### 方式 A（推荐）：加载 `*_ArcMap_Mapped8bit.tif`（同名 `.clr` 自动生效）
1. 确保 `*_ArcMap_Mapped8bit.tif` 与同名的 `*_ArcMap_Mapped8bit.clr` 放在**同一个文件夹**，且不要单独改其中一个的文件名。
2. 直接把 `*_ArcMap_Mapped8bit.tif` 拖进 ArcMap，软件会自动识别同名 `.clr` 与内嵌色表，默认以 **色彩映射表（Colormap）** 渲染，零配置即出效果。
3. 如需手动重导入：右键图层 → **属性 → 符号系统 → 色彩映射表（Colormap）** → 色带下拉菜单 **导入（Import）** 选择 `*_ArcMap_Mapped8bit.clr`。
4. **注意**：用识别工具（Identify）点击此图层看到的是 `0–254` 色阶值而非海拔米；制图标注高程图例时，请对照同目录 `*_色标对照表.csv` 的 `ArcMap_8bit_DN` 与 `高程_m` 两列。

### 方式 B（极简真彩底图）：加载 `*_ArcMap_Precolored_RGB.tif`
1. 直接把 `*_ArcMap_Precolored_RGB.tif` 拖入 ArcMap，即得带完整坐标系的彩色地形底图。
2. 如外围黑边需设为透明：右键图层 → **属性 → 符号系统** → 勾选 **显示背景值（Display Background Value）** `(R=0, G=0, B=0)` 设为 **无颜色（No Color）**。

- **叠加山影快捷法**：用 **原始 DEM** 通过 `Spatial Analyst → 表面分析 → 山体阴影` 生成山影图层放到彩色底图上方，右键山影图层 → **属性 → 显示（Display）** 将 **透明度（Transparency）** 设为 `40%–55%` 即可呈现自然立体感。
