# 步骤2 v2 几何核心：盒式壳体拆件（`decompose.py`）

> 用户反馈：v1「一层层竖切」太机械；中间中空应挖掉；部件必须靠卡子/长条互锁（不能用胶水）；
> 边缘要有封边结构；可以竖切+横切混合（像立方体六个面），组装后仍是立体。
> 契约：`CONTRACT.md §3.5a`。本模块**只做几何数据**，不写盘/不渲染；集成方
> `server/pipeline/parts_build.py: run_step2` 调用 `build_box_parts` 后再落盘 parts.json/exploded.json。
> 自测：`scripts/test_decompose.py`（两 fixture 60/60 通过）。

---

## 1. 接口（冻结）

```python
from pipeline.decompose import build_box_parts

res = build_box_parts(model, settings=None)   # model = step1/model.json
# {
#   "ok": bool, "error": str|None,
#   "parts": [{
#      "id","name","kind":"panel|tie|clip|edge|key",
#      "plane":"XZ|YZ|XY",   # 平面
#      "normal":"X|Y|Z",     # 法向
#      "layer": int,         # 法向坐标
#      "cols","rows": int,
#      "grid": [[paletteIdx|-1,...]],   # 全局色号下标；-1 = 空/槽
#      "origin":[x,y,z], "qty":1,
#      "insert_dir":[dx,dy,dz],         # 装配插入方向（整数方向）
#      "interlocks":[{"with":partId,"type":"comb|slot|tie|clip|edge|bridge",
#                     "seam":[[x,y,z]...],"teeth":int}],
#      "fragile":[], "note":"",
#      # 以下为调试附加字段（集成方可忽略）：
#      "_beads", "_interlocks_n", "_axis"
#   }...],
#   "decomp": {"mode":"box_shell","hollow_removed","shell_beads","panels","ties",
#              "clips","edges","keys","interlock_edges"},
#   "assembly": [{"step","text","parts":[id...],"dir":[dx,dy,dz]}],
#   "explode": {part_id:[dx,dy,dz]},       # 三维显示位移（只改显示）
#   "stats": {"beads_total","panels","ties","clips","edges","keys",
#             "hollow_removed","shell_beads","plates_total"},
#   "validation": {"coverage_ok","planar_ok","connected_ok","interlock_graph_ok",
#                  "projection_ok","insertion_ok","hollow_ok","warnings":[...]}
# }
```

校验全绿（6 个 *_ok 均 true）时 `ok=true`；否则 `ok=false, error` 列出失败项，warnings 不静默。
任何异常都转成 `{"ok": false, "error": ...}`，不让集成方崩。

---

## 2. 坐标映射（全局唯一，sheet/render/前端/Blender 必须一致）

| plane | world | origin | 行/列语义 |
|---|---|---|---|
| `XZ`（法向 Y） | `(ox+col, oy, oz-row)` | `(x_min, y_layer, z_max)` | row0 = 最大 z（头顶），col0 = 最小 x |
| `YZ`（法向 X） | `(ox, oy+col, oz-row)` | `(x_layer, y_min, z_max)` | row0 = 最大 z，col0 = 前脸 y_min |
| `XY`（法向 Z） | `(ox+col, oy+row, oz)` | `(x_min, y_min, z_layer)` | row0 = 前脸 y_min，col0 = 最小 x |

`layer` = 该件法向坐标：XZ 为 y、YZ 为 x、XY 为 z。`grid` 值是 `model.palette` 全局下标
（0 起），`-1` 表示空/槽（槽 = 让给相邻件的凸齿/锁条齿）。

---

## 3. 算法（确定性，输入 = step1 model.json）

1. **壳体化（挖中空）**：`shell = {voxel | 6 邻域至少一个原始空格/画幅外}`；
   内部体素丢弃记入 `hollow_removed`。被挖格全部是「6 邻域原本全满」的不可见内部格。
2. **拓扑孤岛桥接**：严格壳层（只保留表面格，不做支撑填充——集成方/验收要求
   `件豆格数 + hollow_removed == model 体素数`）。中空可能把局部薄壳（单图浮雕的前/后壳片）
   切成 6 邻接孤岛：不新增豆子，而是在互锁图里用「最近距离 bridge」把孤岛接入主装配图
   （warning 记录）；真实六面盒式请用三视图/加厚模型。
3. **六面分类**：按暴露方向 `F(-Y)/B(+Y)/L(-X)/R(+X)/T(+Z)/D(-Z)`，优先级
   `F>B>L>R>T>D`；支撑格继承相邻壳格的面。按「面类 + 法向坐标」分组，
   组内 4 邻接拆连通分量 → 平面件（`plane` 按面类：F/B→XZ、L/R→YZ、T/D→XY）。
4. **梳齿互锁**：对垂直面组合 `F-L,F-R,F-T,F-D,B-L,...` 的共享棱格：同时暴露于两个方向、
   且分别落在两平面上的壳格，按缝排序后**奇偶交替归属** A/B——各自矩阵里自己占的格=凸齿，
   对方的格=槽。记录 `interlocks(type=comb, seam, teeth)`。
5. **封边条（edge）**：沿长缝在 A 平面内取缝外 1–2 列的条带（≥3 格、4 连通），归属从 A
   转移到 edge 件，与 A/B 互锁。
6. **H 型卡（clip）**：缝长 ≥5 时，在缝中点取 3×3 的 H 形 7 格（两竖臂各 3 + 中横 1），
   从两侧面板转移给 clip 件，两腿夹住相邻凸齿。
7. **贯穿锁条（tie）**：沿 X/Y/Z 方向找一条**全部取自壳层**的 3–5 格宽连续长条（长度 ≥4），
   两端分别是轴向对面的面板；端部按宽度第 1/3/5 列留齿、其余列留在面板成槽；
   条身占用中间壳格（不新增豆子 → 豆数守恒；物理上它沿轮廓棱/板缝贯穿，把两端面板锁住）。
   最多 2 根、优先不同方向；至少 1 根，空间不足时 warning。
8. **键件（key）**：4 连通重拆后 <3 格的小孤岛 → `kind=key`，不与相邻件合并，靠
   `interlocks`（相邻 6 邻接 → slot；图不连通时按最近格桥接 `bridge`）保证不悬空。
9. **规则化**：所有件重新按平面 4 邻接拆分；空件丢弃；按 `panel/edge/clip/tie/key + 最小世界格`
   确定性编号（P/E/C/T/K + 两位序号）。
10. **装配顺序**：用**反向拆卸法**求可行顺序——从全部件已装配状态出发，反复找一件能沿某方向
    平移到模型外、且不穿过其它件的件拔下；全部可拆 ⇒ `insertion_ok=true`，装配顺序 = 拆卸的
    倒序（这样被夹在内部的件会先装）。每件记录实际可行 `insert_dir`；按 kind 归组输出
    `assembly` 文本。无法平移拆装的件会 warning 并记 `insertion_ok=false`。
11. **爆炸位移**：面板沿法向 ±、封边/卡/键沿法向、锁条沿轴向，幅度 = gap×系数（gap 默认 2.0，
    可用 `settings.explode_gap` 调）。方向覆盖 ±X/±Y/±Z 多组，只改显示。
12. **校验**（全部通过才 ok=true）：
    - `coverage_ok`：所有件非空格（世界坐标去重）== 壳层，无重复；`cells+hollow_removed==model 体素数`；
    - `planar_ok`：每件法向只有一个坐标，grid↔world 映射自洽；
    - `connected_ok`：每件平面内 4 邻接连通（不连通的拆成多件）；
    - `interlock_graph_ok`：互锁图全连通（每件 ≥1 互锁）；
    - `projection_ok`：全部件合成后正/右/俯三向投影（几何 + 颜色）与 model 一致；
    - `hollow_ok`：被挖格都是原模型 6 邻域全满的内部格；
    - `insertion_ok`：反向拆卸能拆完（等价于存在无穿模装配顺序）。

---

## 4. 实测结果（两 fixture，`$PY scripts/test_decompose.py`）

| fixture | 尺寸 | 输入体素 | 壳层 | hollow_removed | panels | ties | clips | edges | keys | 件数 | 耗时 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `step1-demo`（单图浮雕） | 27×29×4 | 846 | 664 | 182 | 6 | 1 | 1 | 3 | 7 | 18 | ~20ms |
| `step1-demo-threeview`（三视图交集） | 24×30×10 | 2924 | 1260 | 1664 | 52 | 2 | 1 | 4 | 80 | 139 | ~40ms |

- 两 fixture 全部 6 项校验 green，`ok=true`；`cells + hollow_removed == model 体素数`；
- 深模型平面种类 = XZ + YZ + XY 三种；hollow_removed=1664（占 57%）；
- 爆炸方向：薄模型 3 组（+X/−Y/+Y），深模型 6 组（±X/±Y/±Z）；
- 确定性：同输入两次输出 JSON 完全一致（测试断言）；
- 自测：**60/60 通过**（两 fixture × 字段/守恒/颜色/平面/连通/互锁/投影/装配/爆炸/确定性）。
- 集成联调（sheet-builder 的 `parts_build.run_step2` 独立复核 7 项）：两 fixture 全部
  `覆盖/颜色/平面/连通/互锁图/三向投影/装入路径` 通过，`ok=true`（薄模型 ~270ms、深模型 ~1.6s）。

---

## 5. 降级与已知限制（如实记录）

1. **薄壳模型（单图浮雕 depth≤2~4）**：中空后只剩前/后两张片，六面里常只有 F/B 两类，
   没有长梳齿缝。此时自动降级（contract §3.5a 允许）：封边条/ H 卡改为从主板外缘/中部
   确定性切出，仍保留 `kind=edge/clip` 与互锁；warnings 注明「简化模式」。
   真正六面盒式需要三视图/厚模型。
2. **锁条不新增豆子**：为满足验收口径 `件豆格数 + hollow_removed == model 体素数`，
   tie 格子全部取自壳层（沿轮廓棱贯穿），不是在中空里另加一根新豆条。若后续希望
   tie 走中空并新增支撑豆，需要同步放宽该守恒口径（接口不变，只改内部）。
3. **内部被完全包围的件**：反向拆卸能处理大多数夹持件；若仍无法平移拆装，
   `insertion_ok=false` + warning（不会静默通过）。真实装配可能需要斜向/多件预装，
   本期的平移扫掠是保守校验。
4. **深模型碎片较多**：三视图 fixture 台阶状表面产生 52 个面板 + 80 个键件（139 件）。
   几何正确、可装配，但零件偏多；后续可做「同平面相邻小板合并（保持 interlock）」优化，
   本期 30 分钟窗口内未做。
5. **互锁图兜底**：极少数孤立小件通过「最近距离 bridge」接入图（warning 记录），
   物理强度弱于真实梳齿；小模型会有 1–2 处。
6. **边缘/封边参考图未到**：edge 形状目前是 1–2 格宽直条（接口 `kind=edge` + interlocks
   不变）；参考图到达后只改形状不改接口。
7. **只做竖切/横切的平面件**：所有件在自身法向 1 格厚（契约要求），交叉处通过归属转移
   形成齿/槽，不存在斜切或非平面件。

---

## 6. 与集成方的约定（sheet-builder / render / 前端）

- `parts[].grid` 的色号是 **model.palette 全局下标**（0 起）；`localPalette` 由集成方按
  grid 统计生成（含 symbol），不要把它当索引表。
- `plane` 决定图纸朝向：XZ「上=头顶/左=画面左」、YZ「上=头顶/左=前脸」、XY「上=前脸/左=画面左」。
- `origin` + 契约映射即可把件刚性放回世界格；`assembly` 已给出顺序与方向，可直接写
  exploded.json；`explode[pid]` 是三维显示位移。
- 集成方独立复核时请保留：coverage（去重）、颜色、平面/连通、互锁图、三向投影、
  按 assembly 顺序的平移扫掠 —— 与模块内 validation 口径一致。

---

## 6. v3：分带压平 + 六面壳板（task-12，2026-11-14 用户强度反馈）

v2 的「同层平面大件 + 梳齿互锁」验证全绿但件数偏多（139 件）且强度不足。v3 改为
**六面视图壳板**方案，目标是「头身一片、至少两层、无胶水、件数少、可平放施工」：

### 6.1 算法

1. **六个视图投影**：对模型求 front/back/left/right/top/bottom 六向投影，每个投影格取
   该方向可见色（前壳=最前层色、后壳=最后层色、右壳=最右层色、左壳=最左层色、顶=最高层色、底=最低层色）。
2. **分带压平**：每个面类按法向坐标聚成 1–8 个「带」；每带的代表坐标取带内**加权众数**
   （mode，权重=该层格数），即吸附位移最小的原始层。深模型 F/B/T/D/L/R 全部使用自然层
   （零位移），薄模型按件数预算合并带；吸附只允许向该面外法向。
3. **六面冲突**：重叠世界格按 `F > B > L > R > T > D` 优先级归属，后到面挖槽；非前壳格若
   排在「更靠前的正视图格」之前会被剔除，保证正视投影不被抢色。
4. **壳板碎片**：
   - 每面每带做 4 连通分量 → 一块平板件；
   - 同平面同层的碎片用「三向投影 key 均已存在」的桥接格合并（不新增投影格）；
   - <2 颗的小片：优先重平面成 2 颗 YZ 挂板；实在不行丢弃（非前壳安全）。
5. **内部连接件**（不新增三向投影格）：`tie` 沿 Y 贯穿条（XY 板，连接前后壳）、`clip`
   H 形夹（XZ 板）、`edge` 封边条（YZ 板）；全部 ≥2 颗、互锁、沿轴装入。
6. **右/俯投影最小修复**：删除「造成俯视多余 key」且不承担正视/右视最外格职责的格，
   保持正视 diff=0；修复后再统计偏差。
7. **互锁图兜底**：孤立件 bridge 到最大件；连通分量之间用最大件互桥，保证全连通。

### 6.2 交付字段

- `parts`：六面壳板 + 连接件；`plane` ∈ XZ/YZ/XY，1 格厚平板；`qty=1`，`insert_dir` 为
  外法向/轴向。
- `decomp.mode = "box_shell_flat"`；`decomp.layer_stats = {front_cells, back_cells,
  front_back_both_ratio, single_layer_ratio, largest_panel, top3_panel_ratio}`；
  `decomp.assemble_stats = {assembled_beads, source_beads, hollow_removed, extra_beads,
  snapped_beads, dropped_beads, front_proj_diff, right_proj_diff, top_proj_diff,
  right_deviation, top_deviation, front_projection_match, max_column_diff,
  max_panel_beads, top3_panel_share, min_piece_beads, front_layers, back_layers, thresholds}`。
- **`assembled_model`**（与 step1 model.json 同构）：由最终件矩阵合成，供 step4 出图/统计；
  与件并集逐格一致，`decomp.shell_beads == len(assembled_model.voxels)`。

### 6.3 v3 校验（本仓库自测口径，Lead 2026-11-14 拍板）

| 校验 | 薄模型（27×29×4） | 深模型（24×30×10） |
|---|---|---|
| ok | true | true |
| 件数 | 18（≤20） | 30（≤45） |
| kind 分布 | panel10/edge4/clip2/tie2 | panel22/edge4/clip2/tie2 |
| 每件颗数 | 最小 2（无 1 颗件） | 最小 2 |
| 正视投影 diff | 0 | 0 |
| 右视偏差 | 1.25% | 7.93% |
| 俯视偏差 | 6.98% | 7.83% |
| 最大片 | 331（≥120） | 364（≥200） |
| 前 3 片占比 | 89.1%（≥55%） | 58.2%（≥55%） |
| 前后壳 both_ratio | 98.5%（≥80%） | 97.9%（≥80%） |
| 互锁图/装入/无重复/确定性 | ✓ | ✓ |

> 已知限制：
> 1) 右/俯视偏差来自六面壳板沿法向吸附；深模型 7.9%/7.8%（阈值 8%），如需进一步降低
>    可增加带数（件数上升）。
> 2) 薄模型正视轮廓上的孤立列（如装饰小凸起）无法在平面内扩到 ≥3 颗，按 Lead 拍板
>    允许 2 颗挂片；1 颗件禁止。
> 3) 极小/立方体 fixture（`data/fixtures/fixture-model.json`、`cube-model.json`）会返回
>    `ok=false` + 明确 error（不崩溃），不属于两基准验收范围。

---

## 7. v4：单平面件 + 真交错梳齿（task-12 追加，2026-11-14 用户反馈）

用户反馈两条：「一片拼豆不可以有两个面，只能在一个平面上」「要把交错/咬合的外壳拼接逻辑带进来」。
v4 在 v3 基础上只改 decompose：

### 7.1 单平面

- 每件严格单平面：`plane ∈ XZ/YZ/XY` 且该件所有世界格在法向坐标上唯一（`plane↔normal` 一一对应）。
- `parts[]` 新增 `single_plane: true`、`teeth_total`、`slots_total`（合计）；`decomp.validation.single_plane_ok` 校验。
- 若拼接/兜底产生跨面或 4 连通断裂，v4 会**自动拆分为多个单连通单平面件**（记 `note="连通性拆分件"`），不改变世界格集合。

### 7.2 真交错梳齿（comb）

- **面板共享棱交替归属**：对法向垂直、共享棱格的两件（面板/封边条），沿缝把共享世界格交替归属 A/B：
  A 拿偶数格（凸齿）、B 拿奇数格（凸齿），对方在 grid 中留下 `-1` 槽位。**世界格集合不变 → 正视投影仍为 0 差**。
- `interlocks[]` 新增 `type="comb"`，字段：`with`（对方件号）、`teeth`/`slots`（数量）、`seam`（缝世界坐标）、
  `slot_cells`（本件槽位世界坐标，图纸画 □）、`direction`/`length`（缝方向与长度）。
- **edge 封边条**：≥3 颗；与相邻面板做 1–n 个槽（`slot_cells` 真实挖洞），互锁 `type="comb"`。
- **clip H 卡**：≥5 颗、≥2 个槽/凸齿咬合（先扩到 8–10 颗再挖 2 槽；薄模型若挖槽会断开则保留 7 齿夹持并如实记录）；`type="comb"`。
- `tie` 仍为 slot/bridge 贯穿条；`decomp.comb = {pairs, teeth, slots}` 统计。
- 组装步骤文案更新：「先对齐梳齿，再依次压入六面壳板」「对准梳齿错位压入封边条」「对准面板凸齿压入 H 卡」。

### 7.3 v4 校验（本地 test_decompose 122 项全过）

新增 `validation.single_plane_ok / comb_ok / edge_lock_ok`：
- `single_plane_ok`：每件单平面 + plane↔normal 一致；
- `comb_ok`：真 comb 对数 ≥4，且所有「有相邻件的面板」都至少 1 条真梳齿；
- `edge_lock_ok`：edge ≥3 颗且有 comb/slot 互锁；clip ≥5 颗且 comb slos ≥2。

| 指标 | 薄模型 | 深模型 |
|---|---|---|
| 件数 | 19（panel10/edge4/clip3/tie2） | 30（panel22/edge4/clip2/tie2） |
| 最小件 | 2（正视孤岛挂片，Lead 已批 2 颗例外） | 3 |
| front diff / right / top | 0 / 1.25% / 6.98% | 0 / 7.93% / 7.83% |
| 最大片 / 前3 | 331 / 87.7% | 354 / 56.7% |
| 前后壳 both | 98.5% | 97.8% |
| comb 对/齿/槽 | 13 / 445 / 445 | 21 / 116 / 116 |
| single_plane_ok / comb_ok / edge_lock_ok | 全 true | 全 true |

---

## 8. v5：六面全覆盖修复（task-13，2026-11-14 用户反馈「只给右视图，左边建模缺失」）

**根因**：v3/v4 为压件数/抬主片占比，在深模型刻意跳过了 L / D 两个面类的板件生成（代码 `if face in ("L","D") and D>=6: continue`），
导致组装体完全没有左壳、底壳（示例 B 深模型左侧=空）。**已删除该跳过逻辑，六面 F/B/L/R/T/D 全部进入带压平与零件生成。**

### 8.1 v5 修复内容

1. **六面全覆盖**：六类外壳都生成面板/封边；深模型六面全部使用自然层（零吸附位移），保证壳格位置不丢。
2. **全壳层覆盖基准**：
   - `shell = {c | c 的 6 邻域存在空格}`（所有表面体素，含内部空腔壁）；
   - `outer_shell = {c | c 面向外部空气}`（可施工外表面，排除内部空腔壁）；
   - `decomp.face_cells = {F/B/L/R/T/D: n}`（按暴露方向统计，多暴露格会计入多个方向）、`decomp.outer_face_cells`；
   - `decomp.shell_cells / outer_shell_cells / shell_coverage_ratio / outer_shell_coverage_ratio / dropped_cells / missing_shell_cells`；
   - 新增 `validation.shell_coverage_ok`（全壳缺失 ≤0.3% 且 outer 缺失=0）、`six_face_ok`、`left_right_ok`、`bottom_ok`（L/R/D 保留率 ≥99%）。
3. **壳层补片**：六向投影覆盖不到的外侧壳格（凹坑壁等）自动补成单平面平板件（`_fill_shell_gaps`，≥2 颗/件，记录 warning）。
4. **投影 repair 禁止删除结构壳格**：只允许删除非壳层格；不破坏 L/D 等结构面。
5. **step1 镜像推定**：只上传右视（无左视槽）且走三视图建模时，`model.modeling.inferred_views=["left_from_right"]`，并在 warnings 写「左侧按右视镜像推定（仅上传右视图…）」。

### 8.2 v5 实测（两 fixture）

| 指标 | 薄模型 | 深模型（示例B） |
|---|---|---|
| shell / outer shell | 664 / 664 | 1260 / 1260 |
| assembled 格数 | 747 | 1350 |
| shell_coverage / outer_coverage | **1.0 / 1.0** | **1.0 / 1.0** |
| dropped_cells | 0 | 0 |
| face_cells | F332 B332 L133 R133 T124 D124 | F372 B372 L275 R275 T216 D216 |
| six_face_ok / left_right_ok / bottom_ok | 全 true | 全 true |
| front / right / top 偏差 | 0 / 3.75% / 5.81% | 0 / 0.44% / 3.61% |
| 件数 | 25（panel16/edge4/clip3/tie2） | 60（panel52/edge4/clip2/tie2） |
| 最大片 / 前3 | 331 / 86.1% | 256 / 36.0% |
| 每件最小颗数 | 2 | 3 |
| stats.parts_total == len(parts) | 25 ✓ | 60 ✓ |

> **Lead 决策（2026-11-14，A 覆盖优先）**：用户核心诉求是「左边不能缺」，六面完整 > 件数少。
> v5 阈值更新为：`max_parts` 薄 **30** / 深 **70**；`min_top3_share` **0.30**；`min_largest_panel` 120/200 不变；
> `min_piece_beads=2`、`projection_tolerance=0.08`、`max_column_diff=2`、tie/clip/edge range 不变。
> `decomp.thresholds` / `assemble_stats.thresholds` 均按此输出，acceptance 直接读取。
> 严格「全壳覆盖 + 单平面 + 无吸附位移」下零件数由几何决定（每个面-层-连通块=一块独立平板），
> 因此深模型 60 件、薄模型 25 件；若压平合并大面板会丢壳格（正是本次缺面 bug 的成因），不可取。

---

## 9. v6：物理可行装配顺序（sequence，task-13，步骤3「拼接顺序图」数据层）

用户新增步骤「拼接顺序图」，要求写清先拼哪个后拼哪个，且**零件不能穿过彼此**。

### 9.1 算法（反向拆卸法）

1. 从 `assembled_model`（全部件已装）出发，重复：在剩余件中找一个能沿某轴向「无碰撞抽出」的件——
   把该件所有世界格沿方向 ±X/±Y/±Z 逐格平移，扫过体积不得与其余剩余件相交，直到完全离开包围盒。
2. 方向候选顺序：面板先试外法向（F=-Y/B=+Y/L=-X/R=+X/T=+Z/D=-Z），再 ±法向轴，再全部 6 轴；
   `tie` 先试插入轴，`edge/clip` 先试法向轴；同向/同类用于确定性优先级。
3. 反向拆卸优先拆**外层壳板**（装配时最后装），内部 `tie/edge/clip` 后拆（装配时先装）——
   得到「先穿通条 → 压封边 → 压卡子 → 插侧/顶/底/背板 → 最后上正面板」的顺序。
4. 倒序 = 装配顺序 `order`；`insert_dir` = 抽出方向的反向（装配插入方向，单位轴向整数）。
5. 独立复核：按 `order` 逐件沿 `insert_dir` 从外部滑入，扫掠与已装件不相交；冲突时在**同类件内做有限交换**
   （最多 3 轮），仍失败则 `feasible=false` + `blocked` 列表（不假绿）。
6. `stages`：按 kind/face 分类 → 沿 `order` 分组 → 合并/拆分收敛到 **6–12 段**，每段
   `{index,title,parts:[{id,kind,dir,text}],assembled_parts(累计件号)}`。
7. 确定性：候选顺序/分组全部用固定优先级与件号排序，不使用对象 id。

### 9.2 输出（`decomp["sequence"]`）

```json
{
  "version": 1, "method": "reverse_disassembly", "feasible": true,
  "principle": "反向拆卸法：……先里后外、先穿内部通条再封端、同向件后装",
  "order": ["T01","T02","E01","...","P01"],
  "insert_dir": {"P01": [0,1,0], "E01": [1,0,0], "T01": [0,1,0]},
  "removal_check": {
    "feasible": true, "blocked": [],
    "steps": [{"id":"C01","removal_dir":[0,1,0],"insert_dir":[0,-1,0],"steps_out":2}]
  },
  "stages": [
    {"index":1,"title":"穿内部贯穿条（先穿通条后封端）",
     "parts":[{"id":"T01","kind":"tie","dir":"+Y","text":"装入 T01（tie）方向 +Y"}],
     "assembled_parts":["T01","T02"]}
  ],
  "validation": {"order_ok": true, "all_parts_covered": true, "no_collision": true,
                 "insertion_steps": [{"id":"T01","dir":[0,1,0],"ok":true}]},
  "warnings": []
}
```

- 同时回填每件 `parts[].insert_dir`（装配运动方向）与 `decomp.explode` 方向（沿插入方向外移）；
  `decomp.assembly` / `res.assembly` 改为**与 stages 一一对应**的装配步骤（12 步，text=段标题，parts=该段件号）。
- `validation.insertion_ok` = `sequence.feasible && validation.no_collision && order_ok`（自洽）。

### 9.3 v6 实测

| fixture | order 长度 | 前 8 件 | stages | feasible | no_collision | blocked |
|---|---|---|---|---|---|---|
| 薄 27×29×4 | 25（全件；2 颗小件也含） | T02,T01,P25,C02,C01,E04,E03,E02 | **11** | true | true | 0 |
| 深 24×30×10 | 60（全件） | T02,T01,C02,C01,E04,E03,E02,E01 | **12** | true | true | 0 |

深模型 stage 标题示例：①穿内部贯穿条；②对准凸齿压入 H 卡/错位压入封边条；③补装凹坑壁/内侧小片；
④～⑪按顺序装入外壳板（底板、背板、顶板、右侧板、左侧板…）；最后「装入外壳板（正面板）」。
每件 `insert_dir` 为装配运动方向（如 T01/T02 [0,-1,0]、左侧板 [-1,0,0]），`explode` 与 `parts[].insert_dir` 已同步回填。

**限制（如实说明）**：碰撞按整数体素格 + 6 轴向刚性平移判定（不含旋转/斜插）；若未来出现仅靠旋转才能装的结构，
会 `feasible=false` + 明确 blocked（当前两 fixture 均可行；reverse removal 的全部步骤在测试中做独立复核）。
