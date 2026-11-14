# 步骤 2/3/4 算法与产物说明（流水线 B：拆件 → 零件排版 → 标准拼豆总图）

> 本文是实现说明，接口/数据契约以 `CONTRACT.md`（v1，第 2/3.4–3.8/4 节）为准。
> 代码：`server/pipeline/parts_build.py`、`explode.py`、`sheet_parts.py`、`sheet_final.py`、
> `render.py`、`sheet_common.py`；自测：`scripts/test_steps234.py`。

---

## 0. v2（盒式壳体拆件）集成摘要（2026-11-14）

用户对 v1 逐层切片提出硬反馈（太机械/中空没挖/无互锁卡子/无封边/应六面拆），
CONTRACT.md §3.5a 冻结 v2「盒式壳体拆件」；几何核心由 `server/pipeline/decompose.py`
（voxel-builder）实现，本文档描述**步骤2 集成 + 出图适配**。

- 步骤2 不再调用 v1 逐层切片：`run_step2` → `decompose.build_box_parts(model, settings)`
  → 补 `localPalette`/全局符号 → 重算 stats → **独立复核**（覆盖壳层/颜色/平面/连通/
  互锁图/三向投影/装入路径）→ `parts.json` v2（顶层 `decomp`，每件 `kind/insert_dir/interlocks`）
  → `exploded.json`（三维 offset + assembly dir）→ 分组预览 → `step2.log`。
- 守恒口径（v2，物理意义）：**所有件非空格 = 壳层豆（含锁条/卡子占用的内部支撑格）**，
  且 `件豆数 + decomp.hollow_removed = 模型体素数`；被挖掉的内部格不得暴露在表面。
  因此 step4 色表 `legend.total = 壳层颗数 = decomp.shell_beads`，另存
  `model_total`（模型体素数）与 `hollow_removed`；不再等于 v1 的模型颗数。
- 三平面坐标映射（CONTRACT §3.5a，全项目唯一）：

  | plane | 法向 | world 映射 | origin | 图纸方向标注 |
  |---|---|---|---|---|
  | XZ | Y | `(ox+col, oy, oz-row)` | `(x_min, y_layer, z_max)` | 上=头顶 / 左=画面左 |
  | YZ | X | `(ox, oy+col, oz-row)` | `(x_layer, y_min, z_max)` | 上=头顶 / 左=前脸 |
  | XY | Z | `(ox+col, oy+row, oz)` | `(x_min, y_min, z_layer)` | 上=前脸 / 左=画面左 |
  | YROD | Y | `(ox, oy+col, oz)` | 兼容旧 v1 销 | 左=前脸/右=后脑 |

  `grid[row][col]` 值 = `model.palette` 全局下标（`-1` = 空格/槽）。`grid_cells_world` /
  `part_holes_local` 已支持四种平面（洞位二元组按平面解释：XZ=[x,z]、YZ=[y,z]、
  XY=[x,y]、YROD=[y,z]）。
- kind 枚举 → 中文徽标：`panel` 主板、`tie` 锁条、`clip` H卡、`edge` 封边、`key` 键件/小件
  （旧 `plate/pin` 兼容）。卡片上画 kind 徽标，元信息随平面显示 `上=头顶/左=前脸` 等方向标注。
- 出图分组：步骤2 预览 / 步骤3 排版 / 步骤4 摆豆区都按
  主板 → 锁条 → H卡 → 封边 → 键件/小件 分组，每组带彩色小标题；step3 `layout.json`
  新增 `groups`、`simple_cards`、pieces 的 `kind/normal/insert_dir/interlocks` 字段。
- 步骤4 摆豆区两级策略：件数 ≤12 用完整卡片；>12 时主板/锁条用正常卡片、封边/H卡/键件
  压到「小件包」区（紧凑卡片），主板格距优先放大；仍放不下再全紧凑（1.44mm 级）。
- 步骤4 爆炸图件号**限量标注**：只标 panel/tie/clip/edge 中较大的 ≤18 件（kind 色点+白底
  标签+简单避让），key/小件不标，图注注明「标注 N/M 件；键件见摆豆区」。
- 装配顺序条**按阶段聚合**：① 锁条 → ② 主板 → ③ 封边/H卡 → ④ 键件，不逐件刷屏；
  方向用 `+X/-X/+Y/-Y/+Z/-Z`（ASCII，避免字库缺字）。
- `decompose` 未就绪/输出不合契约时：`ok:false` + 清晰错误（**不回退 v1 切片**、不崩服务）；
  独立复核失败也返回 `ok:false` 并写原因。
- Blender 连接器对 parts.json/exploded.json 的 v2 三平面与三维 offset 支持由 connector 侧
  （task-11）适配；step4 默认仍用内置确定性渲染，`render_engine=blender` 时覆盖 `views/*.png`。

### 0.0 五步流水线与新步骤3「拼接顺序图」

流程：1 原图→3D 模型 → 2 拆件/爆炸图 → **3 拼接顺序图** → 4 零件排版图 → 5 标准拼豆总图
（`paths.STEP_MODULES`；main.py 门禁 step3←2、step4←3、step5←4，run-all 1–5）。

- **步骤3 `sequence_build.run_step3`**（产物目录 `step3/`）：
  * 优先读 `step2/parts.json -> decomp.sequence`（voxel-builder 反向拆卸法：`order/insert_dir/stages/validation`）；
    缺失时用本地反向拆卸法兜底（整数格 6 轴向刚性平移碰撞扫掠；失败如实 `feasible=false` + warnings，不静默）。
  * `sequence.json`（CONTRACT §3.5b）：version/feasible/principle/order/stages[]/validation/warnings；
    `stages[].parts[{id,kind,dir,dir_vec,text}]`、`assembled_parts` 累计件号、`image`。
  * 逐步 `stage_XX.png`：等轴渲染（已装件原色、本步新件橙色高亮、插入方向红箭头），Pillow 整数格确定性。
  * `sequence-sheet.png/.pdf`：A3 300dpi 单页——标题+顺序原则（反向拆卸法）+ 6–12 阶段缩略网格
    （标题/件号按列宽单行截断，不压字）+ 完整步骤清单（第 k 步 装入 Pxx（kind）·方向±X/±Y/±Z·与 Pxx 咬合）+
    方向图例 + 统一校验状态（以 decomp.sequence.validation 为准，本地扫掠只写 log，避免图纸矛盾）。
- **原步骤迁移**：`sheet_parts.run_step4`（产物 `step4/`：parts-sheet/layout）、
  `sheet_final.run_step5`（产物 `step5/`：final-sheet/legend/views；新增「拼接顺序摘要」带，
  前 3 阶段缩略 + 「完整顺序见步骤3」）。旧函数名保留薄别名（产物仍写新目录）。
- 实测（两真实项目）：薄 25 步/11 阶段、深 60 步/12 阶段，均 feasible=true、warnings=[]；
  sequence-sheet A3 单页；step4 A2（6.27/4.57mm）；step5 A3 单页。

### 0.1 装配体口径（v5 六面壳板 + 单平面件 + 交错梳齿，最终版）

- decompose 方向：每个面类把表面格按法向坐标压成 1–3 个带、每带一块平坦大面板
  （头身同一片）；**每件严格单平面**（`single_plane=true`，`plane`↔`normal` 一致、法向
  坐标唯一，不可折面）。主板边缘生成**真梳齿/槽**（`interlocks[].type="comb"`，含
  `teeth/slots/seam/slot_cells/direction/length`；`slot_cells` 为世界坐标，grid 中 -1 即槽）。
  `decomp.validation` 新增 `single_plane_ok / comb_ok / edge_lock_ok`，`decomp.comb=
  {pairs,teeth,slots}`；`parts[].teeth_total/slots_total/single_plane`。
  v5 修正：**六面全生成（F/B/L/R/T/D 都有壳板）**，深模型不再跳过 L/D 面；
  `decomp.face_cells/outer_face_cells/shell_cells/outer_shell_cells/shell_coverage_ratio/
  outer_shell_coverage_ratio/dropped_cells`，`validation.version="v5"`，新增
  `shell_coverage_ok/six_face_ok/left_right_ok/bottom_ok`。
  件数（v5 实测，Lead 已拍板接受覆盖优先）：薄 25 件（板16/锁2/H卡3/封边4）、
  深 60 件（板52/锁2/H卡2/封边4）；阈值 `max_parts` 薄 30/深 70、
  `min_top3_share=0.30`、`min_largest_panel` 120/200、min_piece 2。
  H卡 ≥5 颗（连通性拆分件可 2 颗，decompose `note` 注明）、封边 ≥3 颗。
  step1 只上传右视时 `model.modeling.inferred_views=["left_from_right"]`，
  图纸页眉/侧栏标注「镜像推定：左侧按右视镜像推定」。
- `run_step2` 新增产物 **`step2/assembled_model.json`**（v2 装配体，与 step1/model.json 同构）：
  优先采用 decompose 返回的 `assembled_model`，缺失时由全部件 world 格并集合成；
  并核对二者一致（不一致以件矩阵为准并 warning）。`parts.json` 顶层新增 `assembled`
  摘要（file/source/beads/model_beads/hollow_removed/assembled_added/snapped_beads/
  assemble_stats），`decomp` 整 dict 透传（含 `bridged_beads`/`snapped_beads`/`layer_stats`/
  `assemble_stats`/`thresholds` 等新字段）。
- **步骤4 成品视图改用装配体**：正视/右视/俯视/等轴图由 `assembled_model` 渲染
  （不再直接投影 step1/model.json）；爆炸图仍用 parts + 三维 offset。这样「图上成品 =
  摆豆件拼出来的样子」。
- 校验口径（v3 装配体，最终版）：
  * 装配体 = 全部件 world 格并集（不重不漏）；件颗数 = 装配体颗数 = `decomp.shell_beads`；
  * 装配体正视投影与模型**严格逐格一致（位置+颜色，独立验证）**；右视/俯视以
    decompose 自报 `assemble_stats.right_deviation/top_deviation` 为门禁，阈值
    `decomp.thresholds.projection_tolerance`（v3 = 0.08，即 ≤8%）；独立投影口径只记录
    在日志/ note（两套测量口径不同，不双重判红）；
  * 守恒：`parts 豆数 = decomp.shell_beads = assemble_stats.assembled_beads`；
    `source_beads + extra_beads - hollow_removed = assembled_beads`（source = 模型体素数）；
    `dropped_beads ⊆ hollow_removed`（允许 ≤0.5% 统计差，warning）；
  * 结构断言（阈值全部读 `decomp.thresholds`，不写死）：`max_parts`（薄 20/深 45）、
    `min_piece_beads`（v4 = 2）、`min_largest_panel`（薄 120/深 200 颗）、
    `min_top3_share`（0.55）、`min_front_back_ratio`（0.8）、`tie/clip/edge_range`；
    前后壳层用 `decomp.layer_stats`；
  * 装入路径 v3 直接采用 `decomp.validation.insertion_ok`（独立整数扫掠只写 note）；
    decompose 漏给的件会由 `apply_assembly` 按 `insert_dir` 追加装配步骤兜底；
  * v4 校验（`decompose_validation.version` 或三项 v4 位全 true 时强制）：
    `single_plane_ok / comb_ok / edge_lock_ok=true`、`decomp.comb.teeth/slots>0`、
    每件 `plane↔normal` 一致、齿/槽坐标可映射件内 grid、H卡规则（至少 1 个 ≥5 颗、其余 ≥2 颗）、
    封边 ≥3 颗；`part_validation` 中“单平面件/梳齿咬合/边缘锁定”三项均绿。
  * 非基准小模型（如 20×18×4、8×8×8 立方体）：decompose 返回 `ok:false` + 明确原因，
    step2 原样透出（不崩服务、不回退 v1 切片）。
- step4 `legend.json` 增加 `assembled_beads / hollow_removed / assembled_added /
  snapped_beads / assemble_stats / structure / projection`，`checks` 增加
  `assembled_ok / front_projection_ok / side_projection_ok / right_deviation / top_deviation`；
  `legend.total = 件矩阵重算颗数 = decomp.shell_beads`（Lead 已同步更新 acceptance 口径）。
- 版面实测（v5，默认 A3 请求）：薄 25 件 → step3 **A2**、格距 6.27mm；深 60 件 → step3
  **A2**、格距 4.57mm（均带升档 warning、单页 PDF）；step4 装配体 747 / 1350 颗，
  爆炸图标签 18/25 与 18/60（主件优先），摆豆区 kind 分组 + 小件包；简单卡片标题带
  「齿N/槽M」后缀，网格槽位画 □。
- v4 图纸标注：标题「v4 单平面壳板 + 交错梳齿」；件卡片有「单平面件（法向 1 格）· 不可折面」行
  与「咬合 Pxx 梳齿 N/槽 M」行；槽位在网格中画 **□**（白底空心方框，区别于空格 ·）；
  装配条写「① 对齐梳齿 → ② 穿锁条 → ③ 压入封边条/H卡 → ④ 检查」；
  页脚校验栏含「单平面件 √ · 交错梳齿 N 对/齿 M/槽 K √ · 封边锁定 √」。
- 前端/验收注意：`legend.total = 装配体颗数 = decomp.shell_beads`；正视与模型逐格一致，
  右/俯视偏差如实写 `checks.right_deviation/top_deviation`（≤8%）。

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

## 7. 已知限制（v2 增补）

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
8. **grid 语义**：`grid` 值 = `model.palette` 全局下标（`-1`=空/槽）；外部渲染器/前端
   必须按此解析（不要当 `localPalette` 下标用）。
9. **v2 件数**：分带压平后目标为深模型 ≤24、单图 ≤16（decompose 校验
   `part_count_ok/connector_count_ok/key_count_ok`）；若模型拓扑极端仍超额，
   排版分组/小件包/限量标签保证件数多时仍可读，纸幅自动升档。
10. **v2 守恒口径**：`decomp.shell_beads + decomp.hollow_removed = 模型体素数`；
    `legend.total = 装配体颗数 = 件矩阵重算值`（不是模型颗数）。
    成品三视图/等轴图由 `step2/assembled_model.json` 渲染；正视严格一致、右/俯视 ≤3% 偏差。
11. **锁条/卡子强度**：tie 端部齿、clip H 形、edge 封边均为 1 格厚几何互锁，未做力学/公差
    实测；薄模型无长缝时 decompose 会降级切出（warning「简化模式」）。
12. **爆炸图标签限量**：为防止件多时标签重叠，只标注主板/锁条/H卡/封边中的主要件；
    键件/小件件号以摆豆区格纸为准。

---

## 8. 版本

- v0.1.0：步骤 2/3/4 首版（契约 v1）。2026-11-14。
