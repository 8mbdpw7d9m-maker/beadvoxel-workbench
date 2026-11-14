# 步骤 2/3/4 算法与产物说明（流水线 B：拆件 → 零件排版 → 标准拼豆总图）

> 本文是实现说明，接口/数据契约以 `CONTRACT.md`（v1，第 2/3.4–3.8/4 节）为准。
> 代码：`server/pipeline/parts_build.py`、`explode.py`、`sheet_parts.py`、`sheet_final.py`、
> `render.py`、`sheet_common.py`；自测：`scripts/test_steps234.py`。

---

## 1. 模块与调用

| 模块 | 入口 | 产物（相对项目目录） |
|---|---|---|
| `parts_build.py` | `run_step2(project_dir, settings) -> dict` | `step2/parts.json`、`step2/exploded.json`、`step2/parts-preview.png`、`step2/step2.log` |
| `sheet_parts.py` | `run_step3(project_dir, settings) -> dict` | `step3/parts-sheet.png`、`step3/parts-sheet.pdf`、`step3/layout.json`、`step3/step3.log` |
| `sheet_final.py` | `run_step4(project_dir, settings) -> dict` | `step4/final-sheet.png`、`step4/final-sheet.pdf`、`step4/legend.json`、`step4/views/{front,right,top,iso,exploded}.png`、`step4/step4.log` |
| `render.py` | 可复用渲染函数 | `render_ortho`、`render_iso`、`render_iso_exploded`、`render_part_grid`、`render_legend` |
| `explode.py` | `build_exploded(model, parts, pins_meta, settings, warnings)` | 由 `parts_build` 调用，生成爆炸图数据 |

返回值统一为 `{"ok": bool, "error": str|None, "artifacts": {...}, "stats": {...}, "warnings": [...]}`；
任何异常在模块内兜底为 `ok:false`，不向 HTTP 层抛出。门禁：step2 需要 `step1/model.json`；
step3/step4 需要 `step2/parts.json`，缺失时返回人类可读的 `"需要先完成步骤 N（缺少 …）"`。

---

## 2. 坐标系与数据语义（实现里最容易被误读的地方）

世界格：`(x, y, z)` 整数，`0≤x<W`（向右）、`0≤y<D`（脸→后脑，`y=0` 是前脸层）、
`0≤z<H`（脚→头，`z=0` 是脚底）。

- **平面件 `grid[row][col]`**：`row 0` = 件的最上一行（最大 z），`col 0` = 最左（最小 x）；
  `grid` 的值 = **`model.palette` 的全局下标**（不是 `localPalette` 的下标），`-1` = 空格或孔位。
  孔位另外记在 `part.holes`（世界坐标 `[x, z]`），绘制时画成 ○，不当作豆。
- **回放公式**：`world = (origin[0] + col, origin[1], origin[2] - row)`。
- **YROD 销件**：`grid` 为 1 行 `cols=D` 列，`origin=[x, 0, z]`，`col j` 对应 `world=(x, j, z)`。
- `size` 是 `{w, h, d}`：`w`=X 格数、`h`=Z 格数、`d`=Y 深度。`origin` 是整数三元组，
  `grid[0][0]` 的装配世界坐标。

---

## 3. 步骤 2：沿 Y 逐层拆件 + 贯穿销

### 3.1 分层与连通分量

1. 读 `step1/model.json`，`voxels` 写成 `layers[y][(x,z)] = paletteIdx`（y 为层号）。
   校验：体素整数、在界内、无重复；失败直接 `ok:false` 写明原因。
2. 每个 y 层（1 格厚，`plane="XZ"`）在 `(x,z)` 上做 **4 邻接（±x / ±z）连通分量拆分**，
   每个分量 = 一个独立平面件（避免悬空小件混在大件里）。
3. 件内 `grid` 的 bbox = **含孔位的原分量 bbox**；行 0 取最大 z、列 0 取最小 x，
   因此回放严格是「整数刚性变换」，不存在左右翻转。

### 3.2 贯穿销（YROD）

- **候选列**：`full = {(x,z) | 所有 y 层在 (x,z) 都有体素}`（全深度列）。
- **安全过滤**：
  - 去掉贴边列（`1≤x≤W-2, 1≤z≤H-2`）；
  - **铰点过滤**：挖掉该列后，每一层的 4 邻接连通分量数必须不变（否则会把件挖断）；
  - 评分 `r` = 所有层里以该格为中心的「实心切比雪夫半径」；`r≥1` 表示 3×3 都实心
    （天然避开轮廓边缘、眼睛/窗口等镂空）。
- **数量**：`settings.pin_count`：`auto` → 模型宽 `W≥10` 用 2 根，否则 1 根；也接受 `1/2/3`。
  实际取 `min(需要, 可用候选数)`，不足时写 warning。
- **选位评分**（1 根取最高分；2 根在 top-30 候选里枚举成对）：
  `20*r + 对称奖励(x1+x2≈W-1) + 上下分散奖励(z 差在 H*12%–65%) − 中心距离惩罚`；
  同时要求两销 Chebyshev 间距 ≥ `max(2, min(W,H)//8)`。3 根时再贪心补一根尽量分散的。
- **挖孔**：对选中列，每层删除 1 颗豆（该位置颜色进入销件颜色统计），
  在所属平面件 `holes` 里记 `[x,z]`，`grid` 对应格置 `-1`。
- **销件**：`plane="YROD"`，`cols=D, rows=1`，颜色 = 被挖格里的**主色**（同颗数取小 palette 下标），
  `origin=[x,0,z]`，`assembleOrder=0`，note `"先穿入"`。
- 若模型没有全深度内列（例如很稀疏的浮雕），返回**无销** + warning（件仍可叠装）；
  若有全深度列但都没有 3×3 实心区，则放宽到 `r=0` 并 warning 提示人工复核孔位。

### 3.3 装配顺序与爆炸图

- `assembleOrder`：销 = 0；板片按 **层号从大到小（后脑先、前脸最后）** 编号 1..N；
  同层内保持件号顺序（主片先）。
- `exploded.json`：只改显示位移，几何仍是整数格。
  - `gap = 4.0`（显示：相邻板片沿 Y 拉开 4 格）；
  - 板片 `offset_y = (layer - (D-1)/2) * gap`：前脸层向 -Y（朝观者），后层向 +Y；
  - 销 `offset_y = -((D-1)/2 + 2) * gap`（向 -Y 拔出到所有板片之前）；
  - 由于 `D` 与 `gap` 的取值，以上位移都是整数格，渲染端不做插值；
  - `assembly[]` 文本由数据生成：先穿销 → 从后往前套板片 → 方向/压合检查。
- 相机（给前端 three.js）：`target = [W/2, D/2, H/2]`，`distance = 2.8*max(W,H,D)+10`。

### 3.4 严格守恒校验（`parts.json.validation`）

拆完立刻做 7 项检查，任一失败 → `ok:false`，原因写入 `step2.log` 与返回 `error`：

1. **件非空格 + 销格 = 模型体素数**；
2. **无重复占格**（同一 `(x,y,z)` 不能被两个件/销同时占用）；
3. **整数刚性变换回放无丢格/多格**：件 + 销的世界格集合 = 模型体素集合；
4. **回放颜色一致**：板片每格颜色 = 模型该体素颜色（销件颜色允许不同——它是挖孔主色）；
5. `grid` 行列数与 `cols/rows` 一致、`origin` 为整数；
6. 每件挖孔后 **4 邻接仍连通**；
7. 销件 = `1×D`，孔位数 = 销格数，孔位与销格一一对应。

另做「单格细颈」检测：对每件逐格试移除，若移除后件断开则记 `part.fragile` 与
`stats.fragile`（warnings 只汇总条数与示例，避免刷屏）。

### 3.5 颜色与符号

- `stats.by_color` = 全部件 + 销的逐色合计（含不可见支撑销），按颗数降序；
- 全局符号按 **颗数降序** 分配：`A-Z`、`a-z`、`0-9`（共 62 个），再不够用希腊字母 `α…ω`，
  极端情况 `§n`；同一颜色跨零件同一符号；
- 每个件的 `localPalette` = 该件用到的颜色 `{code, hex, symbol, count, p}`（`p` 为全局下标），
  供图纸图例直接使用。

### 3.6 预览图

`parts-preview.png`：所有件（含销）的缩略网格卡片按货架装箱拼图，标注件号/尺寸/孔位/朝上边，
用于步骤 2 前端预览；不参与打印。

---

## 4. 步骤 3：零件排版图（单页，A3 默认）

### 4.1 纸张与格距

- 纸幅来自 `settings.paper`（A4/A3/A2/A1/custom），方向 `paper_orientation`（默认 landscape），
  `dpi`（默认 300）。纸幅像素 = `mm/25.4*dpi` 取整（一次换算，之后全整数坐标）。
- **格距自动**：上限 8mm、下限 4mm。实际做法是从 8mm 起按 0.3mm 递减试排，
  第一个能单页放下的格距即为结果（等价于「按面积估上限、再收缩」）。
- 放不下自动升档 `A3→A2→A1`（或 A4→A3→…），并在 `warnings` 说明原因；
  A1 + 4mm 仍放不下 → `ok:false` + 明确错误（不偷偷缩到 4mm 以下）。

### 4.2 货架装箱与卡片

- 卡片排序：先高后宽（确定性）；逐行放入，行内水平居中；行距/列距 6mm。
- **卡片高度由「行块列表」累加**：标题 → 元信息 1 → 元信息 2 → 朝向行 → 网格 → 符号表行
  → padding。测量与绘制复用同一份行块数据（`PieceCardLayout.rows`），因此
  「估高 < 实际内容」的溢出在结构上被消除；`scripts/test_steps234.py` 另有像素级断言：
  卡片下缘与下一行之间必须完全空白（文字/网格溢出会被抓出来）。
- 每件标注：`件号 + 名称`、`plane · 列×行 格 · 份数 · y=层`、
  `孔位 ○×n · 空格=· · 每格 1 颗豆`、`↑ 朝上边（第 0 行）`；
  YROD 销标注 `长 D 格 · 先穿入 · ← 前脸 y=0`；
- 格内：豆色 + 全局唯一符号（深色底自动白字）；孔位 ○；空格 ·；网格线用同色相压暗描边。
- 每件底部附 1–3 行符号表（`符号 A=F20(45) · B=…`），颜色多时按卡片网格宽度折行。

### 4.3 页眉/页脚与 PDF

- 页眉：图纸标题、项目名、件数/颗数/色数、纸幅/格距/单页、`按 100% 打印` 提示；
- 页脚：0–10 格校准尺（按 `bead_mm` 实尺）、`按 100% 打印（实际尺寸）`、生成时间/版本；
- PNG：纸幅像素画布；PDF：Pillow 以 `resolution=dpi` 输出单页，`MediaBox` = `px*72/dpi`
  （A3 横向实测 420.03×297.01mm，误差 <0.1%）。
- 自检：所有卡片在纸内、互不重叠（`layout.placement_checks`），PDF 页数=1、纸幅≈设定。

`layout.json` 记录 `paper`、`cell_mm`、每个 piece 的 mm 坐标/尺寸、`pages`、
`symbols`、`placement_checks`、`warnings` 等，供前端预览与验收。

---

## 5. 步骤 4：标准拼豆总图

### 5.1 版式（A3 横向 420×297mm，300dpi = 4961×3508px）

参考 `docs/reference/pattern-layout-example.png`：

- **页眉**：`项目名 · 立体拼豆总图`、尺寸/色数/件数/总颗数、纸幅/100% 打印/数据同源/生成时间；
- **上部（视图区，约 52% 内容高度）**：
  - 成品正视（XZ 投影，沿 +Y 看，X→右、Z↑）；
  - 爆炸装配（等轴，按 `exploded.json` 的 per-part offset 显示，只改显示位移）；
  - 右视（YZ，沿 -X 看，左=前脸 y=0）+ 俯视（XY，沿 -Z 看，上=后脑 y=D-1），
    与正视**同格尺度**（三视图共用一个整数格宽，按分栏/叠放高度约束求解）；
  - 每图下方朝向/轴向/格数标注；底部一条「装配顺序（先穿销 → 后往前叠片 → 检查）」
    与「方向」说明条，箭头 `→` 串起 ①②③… 步骤；
- **中部（摆豆区）**：全部零件卡片（复用步骤 3 的 `PieceCardLayout` 网格绘制），
  件号/尺寸/份数/朝上边/孔位/空格/符号齐全；格距在区域内自动求解（1.2–5mm 起步逐档试排，
  货架装箱；颜色多时关闭卡片内符号表，改用右侧全局色表，换取更大的格距）；
- **右侧（颜色与用量）**：符号徽标（色块+符号）、MARD 色号、颗数、合计；
  颜色多时自动 1–3 栏；下方为符号规则、色号来源、校验状态、实物测试声明、打印与拼装步骤；
- **页脚**：0–10 格校准尺（`bead_mm` 实尺）、`按 100% 打印`、纸幅/生成时间/版本、
  零件/颗数/色数摘要、校验状态（格数守恒/格位回放/色表合计/装配路径）、
  打印提示（PDF 选「实际大小 / 100%」）。

### 5.2 视图渲染（`render.py`，Pillow 确定性绘制，全程整数像素）

- **正交投影**：
  - 正视：`(x,z)` 取最小 y 的体素颜色，`row = H-1-z`；面明暗 ×1.00；
  - 右视：`(y,z)` 取最大 x，`row = H-1-z`，面明暗 ×0.92；
  - 俯视：`(x,y)` 取最大 z，`row = D-1-y`（上=后脑），面明暗 ×1.10。
  - 每格画填充 + 同色相压暗描边，形成豆格感；不做浮点几何缩放。
- **等轴投影（2:1）**：格宽 `S=4k`（k 整数），屏幕坐标
  `sx = (X+Y)*2k`，`sy = (X-Y-2Z)*k`；每个体素画三个可见面：
  左面（-Y，×0.80）、右面（+X，×0.94）、顶面（+Z，×1.14）；
  **画家算法**按 `c = X - Y + Z` 升序绘制（c 小=远），同深度无互相遮挡，稳定排序；
  `S` 取 4 的倍数保证所有顶点都是整数坐标。
- **爆炸等轴图**：`world = 原世界格 + exploded.offset`（offset 已取整），
  同一画家算法渲染；`views/exploded.png` 与总图内嵌使用同一份数据。
- **图例**：`render_legend` 输出符号徽标/色号/颗数表（1–3 栏，行高按可用高度自适应）。
- **Blender 可选覆盖**（`render_engine="blender"`）：尝试
  `sys.path.insert(0, repo/tools)` → `from connectors import blender`（回退
  `tools.connectors.blender`），`probe().found` 且 `render_views(model.json, parts.json,
  step4/views, views=[...])` 成功、5 个 PNG 都在 → 用 Blender 输出覆盖
  `views/*.png` 并写 warning 说明「总图内嵌图仍用内置确定性渲染」；
  任何失败都保持内置产物并写 warning（不阻塞出图）。
  联调证据：`tools/evidence/real_project_22x24x4/`、`tools/evidence/real_project_27x29x5/`
  （连接器侧记录见 `docs/CONNECTORS.md` §3.4）。判断是否为修复版连接器：
  `step4/views/render_report.json` 含 `parts_color_mapping` 字段，且 `exploded.png` 无 `#FF00FF` 兜底像素。

### 5.3 校验与 `legend.json`

- 独立重算（不信任上游）：回放所有件 + 销的世界格，与 `model.json` 对比
  → `checks.geometry_verified / grid_verified`；比对 `exploded.parts` 与装配步骤覆盖
  → `checks.assembly_path_verified`；
- `checks.physical_test` 固定写 **「未实测（数字样稿）」**（没有做实物拼装就如实写）；
- `checks.bead_calc` 写「由最终零件矩阵重算：N 颗 = 模型 M 颗」；
- `symbols[]` 为「符号 → 色号/HEX/颗数」；`total` = 合计颗数，必须 = 模型体素数；
- 另记录 `bead_layout`（摆豆区格距/每件像素框）、`scale`（三视图格宽/等轴格宽/摆豆格距）、
  `views` 路径，供前端与自测使用。

### 5.4 符号规则

按颗数降序分配：`A–Z` → `a–z` → `0–9` → 希腊字母 `α–ω` → `§n`。
一个颜色一个符号，跨零件/跨步骤一致（步骤 3/4 均复用步骤 2 的 `stats.by_color[].symbol`；
缺失时才按网格重算并重新分配）。理论上限远超 `max_colors=48`。

---

## 6. 自测

```bash
PY=/Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3
$PY scripts/test_steps234.py            # fixture + 真实 projects/*/step1/model.json
$PY scripts/test_steps234.py --blender  # 额外用 render_engine=blender 跑一次 step4（可选）
```

自测覆盖（195 条断言）：

- 步骤 2：守恒、无重复占格、grid+origin 独立回放=模型、板片颜色一致、
  件数=各层连通分量数、销 1×D、孔位=销格、爆炸图/装配步骤覆盖、预览图非空、门禁；
- 步骤 3：PDF 单页、纸幅准确、PNG 像素=纸幅、格距≥4mm、全部件在纸内且不重叠、
  `layout` 颗数合计=模型、**卡片高度=实际内容高度 + 卡片下缘间隙像素级干净（防溢出）**；
- 步骤 4：五视图存在、`legend.total`/逐色颗数=零件矩阵重算值、符号唯一、checks 如实、
  PDF 单页/纸幅、PNG 像素、**摆豆区卡片高度/下缘间隙防溢出**。

自测产物在 `data/fixtures/projects/<name>/`（可重复运行，每次重建）。
`fixture-model.json` 由 `data/fixtures/build_fixture.py` 生成（20×18×4、5 色、含眼睛/腮红/发夹、
四层核心区有全深度列，层内含多连通分量）。

---

## 7. 已知限制

1. **销位**：只从「全深度列」里选；浮雕模型若没有 3×3 实心的全深度内列，会放宽到
   `r=0` 的最优候选并写 warning（需人工复核孔位是否落在可见面上）。
   模型若完全没有全深度列，则不出销（如实 warning）。
2. **细颈**：逐格铰点检测只报告、不自动改几何；`stats.fragile` 里的位置打印前建议人工加固。
3. **步骤 3 最小格距 4mm**：零件特别多/特别大时会自动升 A2/A1；A1 也放不下则如实失败。
4. **步骤 4 摆豆区**是摘要格纸（格距 1.2–5mm 自动），逐格大图请以步骤 3 的 A3 排版图为准。
5. **Blender**：`render_engine=blender` 只覆盖 `step4/views/*.png`；总图内嵌图仍用内置渲染
   （保证版式/整数坐标可控），会在 warnings 里说明。连接器缺失/失败自动降级。
6. **实物**：所有图纸为数字样稿，未做实物拼装/豆子公差测试；`legend.checks.physical_test`
   如实标注「未实测（数字样稿）」。
7. **字体**：优先 `Hiragino Sans GB`（W3/W6），回退 `STHeiti`；都不可用时回退 PIL 默认字体
   并写 warning（中文可能显示为方块）。`✓/✗` 等字体缺字字符在图纸里改用 `√/×`。
8. **grid 语义**：`grid` 值 = `model.palette` 全局下标（`-1`=空/孔）；外部渲染器/前端
   必须按此解析（不要当 `localPalette` 下标用）。

---

## 8. 版本

- v0.1.0：步骤 2/3/4 首版（契约 v1）。2026-11-14。
