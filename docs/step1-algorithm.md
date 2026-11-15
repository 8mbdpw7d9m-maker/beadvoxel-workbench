# 步骤1 算法说明：原图 → 整数体素 3D 模型

> 本文是流水线 A（步骤1）的实现说明。接口/数据契约以 `CONTRACT.md` 为准（§2 坐标、§3.1 meta.sources、
> §3.2 设置、§3.2a 三视图建模、§3.4 `model.json`、§4 HTTP、§5 连接器）。
> 步骤1 支持两条建模路径：**单图浮雕**（只有正面图时的旧行为）与 **三视图交集**（front + right/top，
> 见 §5A）。实现代码在 `server/pipeline/`：
> `model_build.py`（编排/立体化）、`imageio.py`（读图/去背景/整数格降采样/格稿 PNG）、
> `quantize.py`（调色板量化/限色）、`palette.py`（色号表/颜色科学）、`vox.py`（.vox 读写）。
> 自测脚本：`scripts/test_step1.py`。开发兜底色号：`data/fixtures/palette_fixture.json`。

---

## 1. 接口

```python
# server/pipeline/model_build.py
def run_step1(project_dir: Path, settings: dict) -> dict:
    # 成功
    {"ok": True,
     "artifacts": {"model": "step1/model.json", "front": "step1/front.png",
                   "vox": "step1/model.vox", "stats": "step1/stats.json"},
     "stats": {...},          # 与 model.json 里的 stats 完全一致
     "warnings": ["..."]}
    # 失败（不 raise 到 HTTP 层；完整 traceback 写 step1/step1.log）
    {"ok": False, "error": "人类可读原因"}

def build_model(source_path, palette, settings=None, sources_doc=None) -> dict:
    # 纯函数：单图浮雕（views_mode=single / 只有正面图）
    {"model": {...CONTRACT §3.4 的完整 dict...},
     "warnings": [...],
     "info": {...调试/日志用的中间信息...}}

def build_model_three_view(front_path, right_path, top_path, palette,
                           settings=None, sources_doc=None) -> dict:
    # 纯函数：三视图交集（right/top 可为 None；交集退化会自动回退单图）
    # 返回结构与 build_model 相同

def resolve_sources(project_dir: Path) -> dict:
    # 读 meta.json：{"front"/"right"/"top": Path|None, "files": {角色: 文件名},
    #                "meta": {...}, "warnings": [...]}
    # 兼容旧项目（只有 source.*）与 source_front.* 命名
```

辅助入口（同样可用）：`normalize_settings`、`depth_profile`、`dominant_color_map`、
`imageio.load_image/prepare_foreground/downsample_to_grid/render_front_png`、
`quantize.quantize_grid`、`palette.resolve_palette`、`vox.write_vox/read_vox`。

### 输入

| 输入 | 说明 |
|---|---|
| `<project_dir>/meta.json` 的 `sources` | `front`（必填）/ `right` / `top` 三视图来源；文件名为 `source_<role>.<ext>`。缺失时回退：旧 `meta.source` → `source.*` → 按 `source_<role>.*` 文件名推断 |
| `<project_dir>/source_front.*` / `source_right.*` / `source_top.*` | `main.py` 上传接口按 `role=front/right/top` 保存的视图文件 |
| `<project_dir>/source.{png,jpg,jpeg,webp,bmp,gif}` | 旧版单图项目（兼容；等价于 front） |
| `<project_dir>/palette.json` | 项目色号快照；**缺失时**回退 `server/palettes/mard291.json`，再回退 `data/fixtures/palette_fixture.json`（带 warning，仅开发自测用） |
| `settings` | 见 CONTRACT §3.2；步骤1只读 `max_grid, depth, relief, mode, max_colors, merge_delta, bg_mode, bg_tolerance, bead_mm, board_cols, board_rows, trim`，全部按契约范围裁剪，缺省用默认值 |

色号表结构：`{"name","source","colors":[{"code","hex","rgb"}]}`；hex 为主、rgb 为辅，
无效条目跳过并 warning，code 去重。**pipeline 代码里不内置任何色号。**

### 输出（`<project_dir>/step1/`）

| 文件 | 内容 |
|---|---|
| `model.json` | 契约 §3.4：`version/size/axis/grid/palette/voxels/front/stats/source/warnings`，确定性字节级输出 |
| `front.png` | 格稿预览：每格色块 + 网格线，空格留白；尺寸 `W*cell+24 × H*cell+24`，`cell = clamp(round(640/max(W,H)),10,28)` |
| `model.vox` | MagicaVoxel v150（`SIZE`/`XYZI`/`RGBA`），索引从 1 起，颜色为 sRGB |
| `stats.json` | `model.stats` + `size`/`axis`（pretty JSON，便于人读） |
| `step1.log` | 带时间戳的处理日志；异常时含完整 traceback |

---

## 2. 总体流程

**模式选择**（`settings.views_mode`）：`auto` = 出现 back/left/bottom 或 ≥4 视图时走多视图视觉外壳，否则有右视/俯视走三视图交集，再否则单图浮雕；`multi_view` 强制任意面多视图；
`single` = 强制单图（忽略侧/俯视图）；`three_view` = 要求三视图（缺侧/俯视图时警告并回退单图）。

单图浮雕（只有正面图 / `views_mode=single`）：

```
正面原图 ──读图/EXIF转正──► RGBA
  │
  ├─ 背景去除（auto/white/alpha/none + 容差）──► 前景掩码
  ├─ 小孤立块清理（水印/杂点）──► 前景掩码
  ├─ 剪裁到内容外接框（trim）──► 内容图像素 + source.cropped
  ├─ 等比规划整数格 W×H（最长边=max_grid）
  ├─ 面积加权降采样（每格：前景覆盖率 + alpha 加权代表色）
  ├─ 调色板量化（sRGB→Lab→ΔE00 最近邻）
  ├─ 近色合并（merge_delta）+ max_colors 限色（保护小面积特征）
  ├─ 浮雕/平板：每列整数深度 1..D + 隐藏层邻域主色
  └─ 整数体素 (x,y,z,p) → model.json / front.png / model.vox / stats.json
```

三视图交集（`views_mode=auto/three_view` 且有右视/俯视）在 §5A 单独说明：三张图各自
去背景（不剪裁画布）→ 对齐到整数格 → 三轮廓求交 → 正面颜色投影。

全流程无随机、不联网、只写 `<project_dir>/step1/`；同输入同输出
（`model.json`/`model.vox`/`front.png` 均字节级一致，`step1.log` 含时间戳除外）。

---

## 3. 图像预处理

### 3.1 读图与 EXIF

`PIL.Image` 打开后 `ImageOps.exif_transpose` 转正，统一转 RGBA：
`rgb`（H×W×3 uint8）+ `alpha`（H×W uint8）+ `has_alpha`。
原图像素 > 8,000,000 时先 LANCZOS 缩到约 800 万像素再分析（不影响输出格数；
`source.cropped` 坐标会换算回原图像素），并写 warning。

### 3.2 背景去除（`bg_mode` / `bg_tolerance`）

`bg` 掩码为 True 表示背景像素（被剔除）。完整逻辑：

| `bg_mode` | 行为 |
|---|---|
| `auto`（默认） | ① 原图有透明通道且透明像素占比 ≥2% → 直接用 alpha（<128 为背景）；② 否则从四边 2px 采样环取中位色估计底色（近白时归为纯白），对“与底色 RGB 欧氏距离 ≤ `bg_tolerance`”的候选像素做**从四边出发的 4 邻接泛洪**，连通到画幅边缘的背景被剔除 |
| `white` | 同上，但底色固定为纯白 `(255,255,255)` |
| `alpha` | 只用 alpha 通道（<128 为背景）；原图无透明通道时回退 `auto` 并 warning |
| `none` | 只剔除全透明像素（alpha=0），白底/任何底色都保留为豆子 |

- **容差定义**：`bg_tolerance ∈ 0–100` 是 RGB 欧氏距离阈值（RGB 空间最大距离 441），
  默认 28。泛洪保证只剔除“与画幅边缘连通”的近似底色区域，不会误伤被角色包围的同色块。
- 泛洪用扫描线算法（按行合并连续段再压栈），几十万像素线稿在毫秒~几十毫秒。

### 3.3 小孤立块清理（水印/杂点）

自动/白底/透明模式下：取最大连通块为主体；对其它连通块，若
`面积 < max(40px, 前景总面积×1%)` **且** 外接框与主体外接框（向外扩画幅 3%）**不相交**，
则判为水印/杂点删除，并在 warnings 记录（例：样例图右下角 182px 水印被去除，
避免了内容外接框被水印拉大、角色被无谓缩小）。

### 3.4 剪裁与整数格规划

- `trim=true`（默认）：剪裁到前景外接框；`trim=false`：保留整幅画布（白底会变成豆子）。
- 规划：设内容像素 `cw×ch`，`max_grid=G`
  - `cw ≥ ch`：`W=G`，`H=max(1, round(ch·G/cw))`
  - `ch > cw`：`H=G`，`W=max(1, round(cw·G/ch))`
  即**最长边恰好 = max_grid**，另一边按等比四舍五入到整数格（允许 1 格以内的比例误差）。

### 3.5 面积加权降采样

对每个输出格，取源像素矩形 `[x0,x1)×[y0,y1)`（浮点边界精确），用可分离的重叠矩阵
（`(W,cw)` 与 `(H,ch)`，每行和 = 格宽/高）做**精确面积加权**：

- `覆盖 coverage = 前景权重面积 / 格面积`，`前景权重 = fg × (alpha/255)`（半透明边缘按 alpha 计）；
- `occupied = coverage ≥ 0.30`（阈值能保住 1 格宽细线/飘带；见 `imageio.OCCUPANCY_THRESHOLD`）；
- 颜色 = 格内前景像素的 alpha 加权平均（空格处为 0）。

> 环境注意：本机 numpy 2.3.5/OpenBLAS 的 **float32 `@`/matmul 结果错误**
> （`ones@ones` 返回 ~1e-15），所以降采样统一用 float64 + `np.einsum`，不依赖 BLAS。

---

## 4. 调色板量化与限色（`quantize.py`）

### 4.1 最近色号

1. 每个占用格的代表色四舍五入到 8bit RGB，去重成唯一色集合（确定性：`np.unique` 字典序）；
2. sRGB → CIELAB（D65，标准 IEC 61966-2-1 转换）；CIEDE2000 色差
   （`palette.delta_e00`，已用 Sharma 34 组测试向量校验，最大误差 < 5e-5）；
3. 每个唯一色取色号表中 **ΔE00 最小** 的色号（并列时取表中下标小者）。
4. 记录每格最近色差 `max_delta_e_cell`，写日志（用于判断色号表是否覆盖不足）。

### 4.2 近色合并（`merge_delta`，默认 12）

循环执行：在**两个都不是“小面积特征色”**且 `ΔE00 ≤ merge_delta` 的色对中，取色差最小的一对，
把用量少的一方并入用量多的一方（同量时保留调色板下标小者），直到没有可合并对。
被合并色的格子改用保留色；记录合并明细。合并后剩余色数可能仍 > `max_colors`。

### 4.3 max_colors 限色（默认 24，范围 6–48）

若剩余色数 > `max_colors`，按**保留评分**从高到低保留前 `max_colors` 种，其余并入
ΔE00 最近的保留色（并列取用量更大、再取下标小者）：

```
keep_score = ln(1 + count) + 2.0·is_feature + 1.5·is_major
```

- **is_feature（小面积特征色，防被吞没）**：`count ≤ max(3, 2%·占用格数)` 且
  该色格子与 4 邻格（不同色）的最大 ΔE00 ≥ 20。对应眼睛、发夹、飘带端等
  “面积小但辨识度高”的元素——即使总面积小，也优先保留并禁止在近色合并中被吞掉。
- **is_major（主色）**：面积 ≥ 8% 占用格，保证头发/皮肤/衣服等大面积色优先保留。
- 强制合并若出现 ΔE00 > 15 的合并，写 warning 提示“调高 max_colors 或调低 merge_delta”。

### 4.4 压缩重编号

最终只保留实际用到的色号，按 `(-count, 原调色板下标)` 排成 `model.palette`
（`[{"code","hex"}]`，只含 code/hex 字段），`voxels` 的 `p` 即该列表下标（0 起）；
`stats.by_color` 与 `palette` **顺序完全一致**（按含隐藏层的真实颗数降序，颗数相同按 code）。

> 因此 `model.palette` 是**使用到的子集**（≤ max_colors 条，最多 48 条），不是整张色号表；
> 前端用 `palette[p].hex` 取色一律成立。原始色号表名/来源在 `meta.json.palette_used`。

---

## 5. 立体化：整数深度轮廓（`model_build.py`）

世界坐标：`x` 向右 `0≤x<W`，`y` 从前脸到后脑 `0≤y<D`（`y=0` 是最前层），
`z` 向上 `0≤z<H`（`z=0` 脚底）。前视格稿 `front[row][col]` 中 **row 0 = 最上一行**，
`row ↔ z` 关系为 `z = H-1-row`。

### 5.1 每列深度 `depth(x,z) ∈ [1, D]`

`mode=flat`：所有占用列 = `D`（等厚平板）。

`mode=relief`（默认）：
1. 对前视占用掩码做 2D 距离变换：`dist = 到最近空格（含画幅外）的欧氏距离`，轮廓边界为 1；
2. `shape = clip((dist-1)/(max_dist-1), 0, 1)`（边缘 0，最深内部 1）；
   `max_dist ≤ 1`（没有内部格，如单格宽线条）时退化为等厚平板，保证不出现空层；
3. `depth = D - round((D-1) · (1-shape) · relief)`，再 clip 到 `[1, D]`。
   - `relief=0` ⇒ 等厚 `D`（与 flat 完全一致）；
   - `relief` 越大边缘越薄、立体感越强；最深处始终 = `D` ⇒ `size.d` 的每一层至少 1 个体素，
     步骤2 按层切件不会出现空件。

样例（390×505 原画、29 格、D=4、relief=0.6）：实际层数 2..4，直方图 `{2:168, 3:146, 4:18}`。

### 5.2 隐藏层颜色（“列主色”）

- `y=0`：前脸设计色（量化后的格色）。
- `y≥1`：取该列 5×5 邻域内**出现最多的前脸色**（邻域主色）；并列时取与自身色 ΔE00 最近者，
  再并列取色号下标小者。目的：隐藏/背面层沿用已有主色（手册：“隐藏面可以沿用已有主色”），
  避免眼、发夹等强调色被复制到整层厚度上浪费豆子；同列 y 方向颜色恒定。
- 所有隐藏层体素都计入 `stats.by_color`（步骤2 的颗数守恒要求）。

### 5.3 体素生成

按 `x, y, z` 排序生成 `voxels=[[x,y,z,p],...]`：每列 `y ∈ [0, depth(x,z))`；
前视投影 = 每列 `y` 最小的体素颜色，空列为 `-1`。体素不重复、全整数、全在界内。

---

## 5A. 三视图交集建模（CONTRACT §3.2a）

入口：`build_model_three_view(front, right, top, palette, settings)`；`run_step1` 在
`views_mode != single` 且存在 right/top 时自动走这条路径。

### 5A.1 方向约定

| 视图 | 左→右 | 上→下 |
|---|---|---|
| 正面 `front` | -X→+X（col 0 = x=0） | +Z→-Z（row 0 = 最上一行 z=H-1） |
| 右视 `right` | 前脸→后脑（col 0 = y=0） | +Z→-Z（row 0 = z=H-1） |
| 俯视 `top` | -X→+X（col 0 = x=0） | 后脑→前脸（row 0 = y=D-1） |

方向反了（例如右视图左→右是后脑→前脸）时用 `settings.right_flip` / `top_flip` 翻转：
`right_flip` 把右视图水平镜像（`np.fliplr`），`top_flip` 把俯视图垂直镜像（`np.flipud`），
翻转后再按上表对格。UI 应把这张方向表提示给用户。

### 5A.2 三图规范化与格数对齐

三张图都复用现有流程**独立去背景**（`imageio.prepare_foreground`，`trim=False`）——
与单图模式不同，三视图模式**不剪裁到内容外接框**：三张图必须共用同一画布/格尺度导出，
画布本身即该视图的格网范围（空白格 = 空格），这样才能对齐。算法：

1. 正面画布 `fw×fh` 像素，取 `scale = max_grid / max(fw, fh)`：
   `W = round(fw·scale)`，`H = round(fh·scale)`（最长边 = `max_grid`，不裁剪）；
   于是全局格尺度 `cell_px = max(fw,fh) / max_grid`（像素/格）。
2. 右视：行数 = `H`（按同一 H 缩放），`D_right = round(rw · H / rh)`（列数 = 深度层数）。
3. 俯视：列数 = `W`（按同一 W 缩放），`D_top = round(th · W / tw)`（行数 = 深度层数）。
4. `D = clamp(round((D_right + D_top) / 2), 1, 24)`——只有一张侧/俯视图时用其自身。
   **三视图模式深度上限是 24**（`THREE_VIEW_D_MAX`），不受 `settings.depth`（2–8）限制；
   `settings.depth/relief/mode` 只用于单图浮雕模式。
5. 每张视图面积加权降采样到对应格网，占用阈值 **0.50**（三视图用多数占优；单图模式仍是 0.30，
   保住细线）——三视图每格由多张图共同投票，阈值高一点能减少交集被单图缩放误差放大。
6. 若 `D_right`/`D_top` 与 `D` 不同，右视/俯视的深度轴用最近邻重采样到 D。
7. 宽高比/尺度一致性 warning：右视 `rh/H` 或俯视 `tw/W` 与正面 `cell_px` 偏差 >15% →
   warning（提示"三视图请同尺度导出"）；`|D_right - D_top| > max(1, 0.15·D)` → warning。

> 因此 `docs/fixtures/three-view/`（1 格 = 12px，front 288×360 / right 120×360 / top 288×120）
> 在 `max_grid=30` 时得到 `W,H,D = 24,30,10`——**不重采样**，可精确恢复真值；
> `max_grid=29` 时等比缩放为 `23×29×10`。

### 5A.3 体素化（交集法）

```
occupied(x, y, z) = F(x, z) AND (R(y, z) if right else True) AND (T(x, y) if top else True)
```

- `F`：正面占用格（H 行 × W 列，row 0 = 最上一行）；
- `R`：右视占用（H 行 × D 列，col 0 = 前脸 y=0，row 0 = z=H-1）；
- `T`：俯视占用（D 行 × W 列，row 0 = 后脑 y=D-1，col 0 = x=0）；
- **颜色**：取正面 `C(x,z)` 投影到该列所有体素（同列颜色一致；本版不用侧/俯视图的可见面颜色，
  后续可选覆盖——见 §10 限制）。这样 `model.front` 与正面投影严格一致，且步骤2/3/4 的
  逐层拆件仍然成立。
- 只有 front+right（或 front+top）时，未约束的轴向按已有一侧视图拉伸——得到的是三视图交集
  的欠约束子集；测试只要求"能出模型且正面投影覆盖真值"，不要求精确恢复。

### 5A.4 退化兜底（统一回退单图浮雕并 warning）

满足任一条件即视为三视图失败，调用单图流程（用正面图，保留 `settings` 的浮雕参数）：
1. 交集为空（三张图方向/尺度/内容明显不一致）；
2. 三视图交集占用列数 / 正面占用列数 < 30%（交集把角色切碎了）；
3. 某个深度层 `y` 为空（步骤2 会切出空件）；
4. 右视/俯视图都读取失败或去背景后为空（只剩正面可用）。

回退后 `model.modeling.mode = "single"`、`modeling.views = ["front"]`，warning 里写明原因；
`source.views` 仍登记全部上传来源。`views_mode=three_view` 但只上传正面图时也走这条兜底。

### 5A.5 `model.modeling` 标签

```json
"modeling": {"mode": "three_view|single",
             "views": ["front", "right", "top"],   // 实际参与建模的视图
             "grid": {"w": 24, "h": 30, "d": 10}}  // 实际网格（= model.size）
```

## 5B. 任意面多视图视觉外壳（CONTRACT §3.2b，task-17）

除固定三视图外，允许上传**任意面照片（最多 6 张：front/back/left/right/top/bottom）**，
一起推断立体形状。上传模式由 `settings.views_mode` 区分：`three_view`（旧三视图，固定
front/right/top）/ `multi_view`（任意面，≤6 张）；`auto` 时若出现 back/left/bottom 或
视图数 ≥4 自动走 multi_view，否则维持旧三视图/单图逻辑。三视图旧路径**完全不变**。

### 5B.1 投影约定（正交/近正交假设，与三视图一致）

| 角色 | 投影约定 |
|---|---|
| front | 行 = H-1-z（上=头顶），列 = x |
| back | 行 = H-1-z，列 ↔ x = W-1-col（背面镜像） |
| right | 行 = H-1-z，列 ↔ y = col（左=前脸） |
| left | 行 = H-1-z，列 ↔ y = D-1-col（左=后脑） |
| top | 行 ↔ y = D-1-row（上=后脑），列 = x |
| bottom | 行 ↔ y = row（上=前脸），列 = x |

### 5B.2 尺寸推断与格网

- W 取 front/back 宽度（像素中位），否则 top/bottom 宽度；
- H 取 front/back 高度，否则 left/right 高度；
- D 取 left/right 宽度，否则 top/bottom 高度；
- 缺失维度按已有比例推定（W↔D、H=已知最大边 1:1、D=最大边×0.5）并写 warning；
- 统一 scale = max_grid / max(W_px, H_px, D_px)，各维取整到整数格；`D ≤ 48` 防异常比例。
- 每张视图按角色目标格网 (cols,rows) 做面积加权降采样（occupancy_threshold=0.5）。

### 5B.3 占用与颜色

1. **占用 = 各可用视图轮廓约束的交集**（正交视觉外壳）：每条视线上的体素必须同时满足所有
   相关视图轮廓；交集为空或占用率（占包围盒体积）<30% → 回退单图浮雕 + warning。
2. **颜色**：每个外表面取对应视图颜色（六面各取最外层）；一个体素被多个视图看到时按
   front→back→left→right→top→bottom 优先级取首个可见色；内部隐藏层用 BFS 最近可见色
   （等价“最近主色”）。每张视图颜色仍走项目色号表量化（`max_colors/merge_delta` 同旧逻辑，
   合并色按色号 code → hex → 最近 RGB 兜底映射回项目色号表）。
3. 色表按实际颗数重排、`.vox`/`front.png`/`stats` 落盘逻辑与旧路径一致。

### 5B.4 校验与字段

- `model.modeling = {"mode":"multi_view","views":[六角色...],"grid":{w,h,d}}`；
  `model.source.views` 记录全部上传来源；`model.stats` 原有字段不变，**新增**
  `stats.view_checks`：每个视图 `{role, mask_cells, projected_cells, missing, extra,
  diff_ratio, color_cells, color_bad, color_match_ratio}`；
- 校验口径：正视投影与输入掩码严格一致（diff=0）；其它视图格差 ≤8% 写 warning；
  颜色抽检一致率 <95% 写 warning；所有统计由 `model.json` 可重算。
- 回退：可用视图 <2、交集为空、占用率 <30% → 自动回退单图浮雕
  （`modeling.mode="single"`，warnings 说明原因，`info.fallback_from_multi_view` 记录）。

### 5B.5 实测（`docs/fixtures/multi-view`，MARD 291，max_grid=28）

| 场景 | 结果 |
|---|---|
| 六视图 | size=22×28×9、**IoU(truth)=1.0**（2532/2532）、mode=multi_view、views 六角色、六视图投影 diff=0、颜色抽检 100% |
| front+right+left | mode=multi_view、正视严格一致、IoU≈0.93（缺视图处拉伸近似） |
| front+top+bottom | mode=multi_view、正视严格一致、IoU≈0.93 |
| front+left+top+bottom | IoU=1.0 |
| 仅 1 张（front） | 回退单图浮雕（warning「至少 2 张才能推断立体形状」） |
| 坏图 / 全坏图 | 坏图被忽略并 warning（有有效图则继续）；全部坏图 → ok=false 可读错误，不抛异常 |

### 5B.6 限制（如实记录）

1. 正交/近正交假设：真实照片有透视、镜头畸变、拍摄距离不一致时轮廓会偏移 → 交集变薄或回退；
   建议同相机/同距离/正对拍摄，或提供 `right_flip/top_flip` 类方向开关。
2. 需要同一对象、单色/可去除背景；各视图画布应同尺度（尺度偏差 >15% warning）。
3. 隐藏内部颜色不可见，仅按最近可见色填充（不影响外形与外观投影）。
4. 子集（<6 视图）是欠约束的：缺失方向的轮廓按交集拉伸近似，IoU 会低于六视图。
5. 任意面模式下 `settings.depth/relief/mode` 不参与几何（与三视图同理），深度来自视图比例。

---

## 6. `model.json` 字段（CONTRACT §3.4）

```jsonc
{
  "version": 1,
  "size": {"w": 27, "h": 29, "d": 4},
  "axis": {"x": "right", "y": "front→back", "z": "up"},
  "grid": {"max_grid": 29, "mode": "relief", "depth": 4},
  "palette": [{"code": "G20", "hex": "#A94023"}],          // 仅使用的色号，按颗数降序（与 by_color 顺序一致）
  "voxels": [[x, y, z, p]],                                 // p = palette 下标
  "front": [[p, -1, ...]],                                  // H 行 × W 列，row 0 = 最上一行
  "stats": {
    "beads_total": 846,                                     // 体素总数（含隐藏层）
    "colors_used": 24,
    "by_color": [{"code": "G20", "hex": "#A94023", "count": 185}],  // 按 count 降序
    "grid": {"w": 27, "h": 29},
    "depth": 4,                                             // = settings.depth
    "boards_estimate": 1,                                   // ceil(W/board_cols)*ceil(H/board_rows)
    "bead_mm": 5.0
  },
  "source": {"image": "source_front.png",
             "cropped": {"x": 40, "y": 37, "w": 334, "h": 362},   // 单图=内容外接框；三视图=正面画布
             "views": {"front": "source_front.png", "right": "source_right.png",
                       "top": "source_top.png"}},                  // 项目实际登记的全部来源
  "modeling": {"mode": "three_view", "views": ["front", "right", "top"],
               "grid": {"w": 24, "h": 30, "d": 10}},
  "warnings": ["..."]
}
```

- `source.cropped` 是**原图像素**坐标（先对原图工作分辨率剪裁，再换算回原图尺寸）；
  三视图模式下不剪裁，`cropped` = 正面画布 `{x:0,y:0,w:fw,h:fh}`。
- `modeling` 两条路径都会写（`mode=single` 时 `views=["front"]`、`grid.d` = settings.depth）。
- `source.views` 记录项目里实际存在的来源文件（即使 `views_mode=single` 忽略了侧/俯视图也会登记）。
- `model.warnings` 与 `run_step1` 返回的 warnings 一致（含色号表回退提示）。
- 三视图模式 `size.d` 是真实深度（1–24），`stats.depth = size.d`；`model.grid.depth` 仍回显
  `settings.depth`（契约字段不变），实际网格看在 `model.modeling.grid` / `model.size`。
- 统计口径：`beads_total = len(voxels) = Σ by_color.count`；`colors_used = len(palette)`；
  `boards_estimate` 是“最大平面件需要的豆板数”估算（步骤2 前的保守值，按 `board_cols×board_rows`，
  默认 29×29）——步骤2/4 会按真实零件重算。

---

## 7. `model.vox`（MagicaVoxel v150）与坐标轴

```
"VOX " + int32(150)
MAIN (content=0, children=其余)
  SIZE  : int32 x, y, z
  XYZI  : int32 n + n × (u8 x, u8 y, u8 z, u8 colorIndex)
  RGBA  : 256 × (u8 r, u8 g, u8 b, u8 a)；第 i 个颜色对应 colorIndex i
```

**轴约定（与 `tools/connectors/vengi.py` 对齐，并用 voxconvert 实测）**：
MagicaVoxel `.vox` 是 **Z 向上**右手系（`x` 右、`y` 后、`z` 上），与项目世界坐标一致，所以：

| 项 | 写法 |
|---|---|
| `SIZE` | `(W, D, H)`（宽、深、高） |
| 体素 | `(x, y, z)` 世界坐标直存（不换轴） |
| 颜色索引 | `p + 1`（1 起），`RGBA[i-1] = palette[i-1]` 的 sRGB |
| 声明尺寸 | 始终写完整 `SIZE`（即使内容外接框更小，保留空白边距）；三视图模式 `D` 可到 24 |

外部验证（`vengi-voxconvert 0.6.0.0`，与连接器任务交叉复验）：

- `tools/connectors/vengi.py:validate_vox()` 读回 `size=[w,h,d]`、体素数、颜色数、版本 150
  与 `model.json` 一致；`voxconvert model.vox -o model.obj` 的包围盒为 `(W, H, D)`
  （vengi 内部 Y-up），证明模型在 vengi/MagicaVoxel 里是**正立**的；
  （换算关系：`.vox` 读入 Y-up 内部空间时按 `(x,y,z)→(x,z,y)`，所以 OBJ 轴序是宽/高/深。）
- 连接器任务用其 Lua 生成路径重写同构 `.vox`，与 pipeline 写出的文件**逐格比对 problems=[]**，
  两条路径产物等价；证据 `tools/evidence/voxel_builder_fixture_check.vox`，样例
  `data/fixtures/step1-demo/step1/model.vox` 经 `readback_scene()` 读回 size/voxels/mesh 均一致。
- `main.py` 重启后的 HTTP 端到端复验（上传 → `POST step/1` → 下载 `model.vox`）：
  `meta.steps["1"].stats.connector_vengi = {ok: True, size: [27,29,4], voxels: 846,
  palette_colors: 24}`，与 `model.json` 完全一致；样例项目 `data/projects/p20261114-194121-614c/`。

---

## 8. 确定性与性能

确定性保证：
- 无随机数、无时间/路径信息进入 `model.json`（`step1.log` 有时间戳，不参与模型）；
- 唯一色去重、近邻选择、合并顺序、体素输出全部有确定的并列裁决规则（见上）；
- `voxels` 排序后写盘，`.vox` 体素也排序；JSON 用固定 `separators` 紧凑输出；
- 自测断言：同输入两次运行 `model.json` / `model.vox` / `front.png` 字节级一致。

实测（macOS arm64，Python 3.12.14 / Pillow 12.3.0 / numpy 2.3.5，
样例 `docs/reference/sample-character.png` 390×505，MARD 291，`relief=0.6`、`max_colors=24`）：

| max_grid | depth | size (w,h,d) | 占用列 | beads | colors | boards | run_step1 |
|---|---|---|---|---|---|---|---|
| 12 | 3 | 11×12×3 | 62 | 125 | 24 | 1 | 129 ms |
| 12 | 4 | 11×12×4 | 62 | 152 | 24 | 1 | 96 ms |
| 12 | 6 | 11×12×6 | 62 | 223 | 24 | 1 | 98 ms |
| 24 | 3 | 22×24×3 | 235 | 499 | 24 | 1 | 208 ms |
| 24 | 4 | 22×24×4 | 235 | 601 | 24 | 1 | 203 ms |
| 24 | 6 | 22×24×6 | 235 | 863 | 24 | 1 | 212 ms |
| 29 | 3 | 27×29×3 | 332 | 706 | 24 | 1 | 257 ms |
| 29 | 4 | 27×29×4 | 332 | 846 | 24 | 1 | 254 ms |
| 29 | 6 | 27×29×6 | 332 | 1228 | 24 | 1 | 254 ms |

（`flat` 模式 24×4 = 940 颗；HTTP 经 `main.py` 调用时额外 ~0.1s 是路由/写 meta 开销。）

三视图路径实测（`docs/fixtures/three-view`，MARD 291，`views_mode=auto`）：

| 输入 | max_grid | size (w,h,d) | 体素 | 颜色 | IoU vs truth | 耗时 |
|---|---|---|---|---|---|---|
| front+right+top | 30 | 24×30×10 | 2924 | 6 | **1.0000**（精确恢复，extra/missing=0） | ~250ms |
| front+right+top | 29 | 23×29×10 | 2640 | 6 | 0.9818（vs 缩放后 truth） | ~250ms |
| front+right | 30 | 24×30×10 | 3152 | 6 | 0.9277（欠约束，仅保证 front 投影） | ~230ms |
| front+top | 30 | 24×30×10 | 3224 | 6 | 0.9069（欠约束） | ~230ms |

HTTP 端到端（经 `main.py`，server 20:04 重启后）：上传三张 → `settings.max_grid=30` →
`POST step/1` 262ms → `model.modeling.mode=three_view`、size 24×30×10、IoU=1.0；
`scripts/acceptance.py --three-view` 50/50 通过（含 run-all 四步：step2 按 10 层拆件、
step3/step4 单页 PDF 均正常）。

---

## 9. 自测

```bash
PY=/Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3
$PY scripts/test_step1.py           # 全量，约 5s
$PY scripts/test_step1.py --quick   # 跳过 depth=6（更快）
```

当前结果：**1109/1109 通过**（含单图 717 项 + 三视图/回归 392 项），报告见
`data/fixtures/selftest/selftest-report.md`，目视检查图在 `data/fixtures/selftest/visual/`。

覆盖（约 1100 项断言，含 9 组 12/24/29 × 3/4/6 单图样例、三视图 fixture 精确重建/缩放/两视图/
翻转/回退、单图回归基线、合成图/边界/错误用例）：

- 颜色科学：CIEDE2000 对 Sharma 测试向量、sRGB→Lab 基准色；
- 色号表：fixture 12–20 色、项目 palette 优先、MARD 291 回退、坏色号表回退 + warning；
- 合成图：白底 / 透明 PNG / jpg / webp / EXIF 转正 / `none` 与 `alpha`/`white` 差异；
- 真实样例矩阵：体素全整数在界内、无重复、颗数守恒、`front` 与体素前视投影一致、
  每列有 y=0 前脸、每层无空体素、`stats`/`stats.json` 一致、`front.png` 尺寸、
  `.vox` 独立解析器读回一致（SIZE=(W,D,H)、体素数、颜色数、调色板色值、索引 1 起连续）；
- 确定性：同输入两次 `model.json`/`model.vox`/`front.png` 字节级一致；
- 模式与参数：`flat`/`relief(0,0.6,1)`、settings 上下限裁剪、`bg_tolerance`、重复运行/改参重跑；
- 错误与隔离：缺原图、空白图、缺色号表、非法色号表、只写 `<project>/step1/`；
- 外部互操作（可选，检测到连接器时）：`vengi.validate_vox(model.vox)` 读回与 `model.json` 一致；
- **三视图**：fixture@max_grid=30 精确重建（IoU==1.0、front 372/372 格颜色一致、`modeling` 标签、
  `.vox` 读回）、@29 缩放 IoU≥0.95、front+right / front+top 两视图可出模型、
  翻转图 + `right_flip/top_flip` 精确恢复、空交集/侧视图不可用/缺侧视图三种回退、
  `views_mode=single` 强制单图（与只传 front 的结果一致）、`meta.sources` 解析（含缺失文件回退）、
  三视图两次运行 `model.json`/`model.vox`/`front.png` 字节级一致；
- **单图回归**：`data/fixtures/step1-legacy-single/model_g*_d*.json` 是 task-3 旧实现的输出快照，
  新代码单图路径剥掉新增 `modeling`/`source.views` 后与之**逐字段完全相等**（12/3、24/4、29/4、29/6）。

---

## 10. 已知限制（如实记录）

1. **面积平均会降低饱和度**：契约要求“格内颜色用面积加权代表色”，同一格内混有亮部/阴影/
   半透明边缘时，平均色会偏灰/偏淡（例如高光红 + 阴影红 → 偏暗的红棕）。提高 `max_grid`
   可缓解；这是拼豆降采样的固有取舍，非 bug。
2. **max_colors 强制合并可能变色**：默认 24 色时，样例图 60+ 个近距离色会被压到 24 色，
   个别色 ΔE00 可能到 ~20（已写 warning 并在日志列出）。调高 `max_colors` 或调低
   `merge_delta` 可保留更多层次，但摆豆色号成本上升。
3. **浮雕只是“厚度轮廓”**：按前视轮廓距离变换加厚（中心厚、边缘薄），不重建侧身/背面造型，
   也不改变原画姿势（手册中“改画成正面拼豆造型”属于设计重绘，不由本自动流水线完成）。
   隐藏层用邻域主色，侧面/背面观感以主色为主。
4. **背景判断是启发式**：`auto` 假设背景是“与画幅边缘连通、颜色接近四边中位色”的区域；
   复杂渐变背景、角色贴边、白色主体与白底相连时可能欠/过分割，可用
   `bg_mode=white/none`、`bg_tolerance`、`trim` 调整。去水印规则只处理“小且远离主体”的孤立块。
5. **剪裁会去掉原图留白**：`trim=true` 时输出模型只覆盖内容外接框；需要保留原画布比例时用
   `trim=false`（白底会被当作豆子）。
6. **色号表覆盖不足时**：最近邻会贴到色表中最近的色，日志给出“格色最大 ΔE00”便于判断；
   色号表完全缺失时回退开发 fixture（FXxx，仅自测用）并写 warning，正式使用前应确保
   `server/palettes/mard291.json` 或项目 `palette.json` 存在。
7. **.vox 单模型最多 255 色、每维 ≤ 2000**：本项目 `max_colors≤48`、`max_grid≤48`、`depth≤8`，
   远低于上限，无实际限制。
8. **属性名/顺序**：`model.palette` 只含使用的色号（不含完整 291 色表）；前端不得假设
   `palette[p]` 的 p 等于色号表原始下标（步骤2 `localPalette` 同理）。
9. **三视图要求三张图同画布/同尺度导出**：对齐采用"画布比例 + 同格尺度"，不做特征配准
   （没有自动对齐眼线/肩线）。三张图留白/裁切范围不一致时交集会偏移 → 触发回退；
   可用 `right_flip`/`top_flip` 修正方向。若真实用户图片是分别裁切的，建议 UI 提供
   "先按内容对齐"的后续迭代（本期未做）。
10. **三视图只保留正面颜色**：交集得到的侧面/背面体素沿用正面颜色投影（契约本期做法），
    因此右侧视/斜视看过去颜色可能和原画侧面不完全一致（形状是对的）。后续可用侧/俯视图
    的可见面颜色覆盖（契约预留）。
11. **两视图（front+right 或 front+top）是欠约束的**：只能保证正面投影 + 一侧轮廓，
    未约束轴向是拉伸近似；要真正立体请三张都传。
12. **三视图深度上限 24 层**：更厚的角色会被裁剪到 24 层（warning）。若三视图 D 估计差异大
    （>15%）会 warning 并取平均，可能损失一点厚度精度。
13. **三视图不做浮雕**：深度直接来自侧/俯视图（真实轮廓），`relief/mode/depth` 三个参数在
    三视图模式下不生效（前端应提示）。

---

## 11. 与其它模块的约定

- 步骤2/3/4 读取 `step1/model.json` 即可：用 `palette[p]` 取色、`voxels` 取几何、
  `front` 取前视格稿（row 0 = 最上一行，对应 `z=H-1`）、`stats` 做对照。
- 三视图模式下 `size.d` 可到 24：步骤2 会按真实层数切件（层数=size.d），步骤3/4 已实测兼容；
  下游不要假设 `size.d == settings.depth`。
- `run_step1(pdir, settings)` 自己读 `<pdir>/meta.json` 的 `sources` 决定用哪几张视图；
  `settings` 里 `views_mode/right_flip/top_flip` 由 `main.py` 校验后传入。
- 所有统计数字必须由 `model.json` 重算，不得手填。
- 修改本步骤后，`POST /api/project/<id>/step/1` 会重写整个 `step1/` 目录并清除旧产物；
  `main.py` 的步骤门禁会把步骤2/3/4 置回 idle（改设置/换色号表时）。
- 若 `vengi-voxconvert` 可用，`main.py` 会在 step1 成功后调用 `validate_vox()`，
  结果写 `meta.steps["1"].stats.connector_vengi` 并进 warnings。
- **注意**：`main.py` 用 `importlib.import_module("pipeline.model_build")` 动态加载并缓存模块，
  **服务进程启动后修改/新增 pipeline 文件需要重启服务**才会生效。

---

## 12. 文件清单

| 文件 | 职责 |
|---|---|
| `server/pipeline/model_build.py` | `run_step1`/`build_model`：编排、深度轮廓、隐藏色、model.json/stats/log |
| `server/pipeline/imageio.py` | 读图/EXIF、背景去除、水印小块清理、剪裁、面积加权整数格降采样、格稿 PNG |
| `server/pipeline/quantize.py` | 调色板最近邻、近色合并、max_colors 限色、小面积特征保护、压缩重编号 |
| `server/pipeline/palette.py` | 色号表加载/回退、sRGB→Lab、CIEDE2000、最近邻 |
| `server/pipeline/vox.py` | MagicaVoxel v150 写/读（含独立解析器，供自测） |
| `scripts/test_step1.py` | 自测（本文件 §9） |
| `data/fixtures/palette_fixture.json` | 18 色开发兜底色号表（非正式色号，仅自测/缺表兜底） |
| `docs/fixtures/three-view/` | Lead 生成的三视图合成 fixture（front/right/top PNG + truth.json，24×30×10、2924 体素） |
| `data/fixtures/step1-legacy-single/` | 单图路径回归基线（task-3 旧实现输出 model.json 快照，12/3、24/4、29/4、29/6） |
| `data/fixtures/step1-demo/` | 单图样例产物（front.png/model.json/model.vox…） |
| `data/fixtures/step1-demo-threeview/` | 三视图样例产物（max_grid=30，24×30×10，IoU=1.0） |
