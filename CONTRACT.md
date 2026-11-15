# BeadVoxel 立体拼豆图纸工作台 · 契约（v1）

> DSH 插件工作台：角色原画 → 整数体素 3D 模型 → 深度拆件/爆炸图 → 零件排版图 → 标准拼豆总图。
> 本文件是各模块并行开发的唯一接口依据。**先读本文件再写代码；数据结构/接口如需变更，先通知 Lead。**
> 参考手册：`/Users/bytedance/Documents/ChatGPT/开个店吧/output/pdf/角色原画到立体拼豆图纸-Agent操作手册.pdf`（文本已抽到 `/tmp/manual.txt`）
> 参考图：`docs/reference/mard-291-color-chart.png`（MARD 291 色号表）、`docs/reference/pattern-layout-example.png`（图纸排版示例）

---

## 0. 产品范围

一个 DSH 插件（本地服务 + Web 工作台 + 建模软件连接器）。用户上传角色原画，逐步/一键生成：

1. **步骤 1 · AI 主体解析 · 六视图生成**（NEW）：上传原图 → Codex（内置 image_gen + 视觉）识别主体、拆解部件/配色/比例，并生成同一角色的六视图（正/背/左/右/俯/仰）→ `step1/ai/{analysis.json,kit.json,views/*.png,codex.log}`；也可 `ai_provider=mock`（测试）或 `off`（跳过，回退手动上传图）
2. **步骤 2 · 3D 建模**：优先消费 AI 六视图（或手动上传视图）→ 整数体素 3D 模型（可旋转预览、.vox）
3. **步骤 3 · 拆件**：3D 模型 → 单平面壳板 + 互锁件（梳齿/H卡/锁条/封边）→ 可旋转爆炸图
4. **步骤 4 · 拼接顺序图**：按「零件不能穿过彼此」的物理约束计算可行装配顺序，逐步图示先装哪块、后装哪块、从哪个方向插入（单页 PDF/PNG + sequence.json）
5. **步骤 5 · 零件排版**：所有零件示意图排在一张纸上（单页 PDF/PNG）
6. **步骤 6 · 标准拼豆总图**：立体图（三视图+等轴）+ 爆炸图 + 拼接顺序摘要 + 零件摆豆图 + 色号用量表 → 一张大图纸（单页 PDF）

约束（硬）：
- **永远整数格**：几何体只有 1×1×1 立方体，无平滑、无倒角、无亚像素尺寸；视口缩放只影响显示。
- **色号是系统原始参考**：默认 MARD 291（`server/palettes/mard291.json`）；用户可粘贴/导入自己的色号表覆盖；一个摆豆格只对应一个实体色号。
- **免费软件**：vengi voxconvert（开源）、Blender（免费）、MagicaVoxel（免费）；无在线服务、无需登录。
- **真实数据**：不伪造统计/能力；连接器缺失时如实显示"未安装"并降级到内置能力。
- 爆炸图只允许改**显示位移**；几何仍是整数格。

---

## 1. 目录与所有权（并行开发，勿越界）

```
hobby/
├── CONTRACT.md                     # 本文件（Lead）
├── README.md                       # 使用文档（Lead）
├── package.json  cordis.patch.yml  # DSH 插件壳（Lead）
├── lib/index.js                    # host：拉起本地服务（Lead）
├── lib/client.js                   # web 半侧：侧栏入口 + main 面板（Lead）
├── server/main.py                  # HTTP 路由/项目/设置/静态（Lead）
├── server/paths.py                 # 端口/路径/版本（Lead）
├── server/palettes/                # 色号表（色号任务）
├── server/pipeline/
│   ├── model_build.py  vox.py  palette.py  imageio.py   # 步骤1（流水线A）
│   ├── parts_build.py  explode.py                       # 步骤2（流水线B）
│   ├── sheet_parts.py  sheet_common.py                  # 步骤3（流水线B）
│   ├── sheet_final.py  render.py                        # 步骤4（流水线B）
│   └── (共用工具文件由各任务在自己的写范围内新增)
├── web/                            # 工作台 SPA（前端任务）
│   ├── index.html  app.js  styles.css
│   └── vendor/three.module.js, vendor/addons/controls/OrbitControls.js（Lead 已放）
├── tools/                          # vengi/blender 连接器（连接器任务）
│   └── connectors/vengi.py  connectors/blender.py  smoke_connectors.py
├── scripts/                        # 自测/验收脚本（各任务自己的脚本）
├── docs/                           # 说明文档 + reference/ 参考图
└── data/projects/<pid>/            # 运行时项目数据（gitignore）
```

端口：**8892**（env `BEADVOXEL_PORT` 可覆盖；只监听 127.0.0.1）。版本：`0.1.0`。
Python：`/Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3`（**必须有 Pillow+numpy**，系统 python3 没有）。纯标准库 HTTP；pipeline 模块可用 Pillow/numpy。

---

## 2. 坐标系与整数格

- 手册约定：**X 向画面右，Y 从脸朝后脑，Z 从脚向头顶**。
- 世界格：体素 (x,y,z) ∈ `0≤x<W, 0≤y<D, 0≤z<H`。`y=0` = 前脸最前一层，`y=D-1` = 后脑最后一层；`z=0` = 脚底 / 最下。
- 格心坐标用于渲染：`(x+0.5, y+0.5, z+0.5)`；数据层全部用整数。
- 正视/成品正视图 = 沿 +Y 看（XZ 平面投影）；右视图 = 沿 -X 看，显示 Y 深度；俯视图 = 沿 -Z 看。
- 平面件：`plane` 枚举 `XZ`（法向 Y，1 层厚）/ `YZ`（法向 X）/ `XY`（法向 Z）/ `YROD`（沿 Y 的 1×1 棒）。
- 行/列：`grid[row][col]`；`row 0` = 该件**最上一行**（最大 z / 或 YROD 的 y=0）；`col 0` = 最左（x 最小）。
- `origin` = 该件 `grid[0][0]` 格在装配世界坐标中的整数位置 `[x0, y0, z0]`。XZ 件的 `z0` 是**最上一行**的 z，故 `z = origin_z - row`；`x = origin_x + col`。

---

## 3. 项目数据 `data/projects/<pid>/`

### 3.1 `meta.json`

```json
{
  "id": "p20261114-1930-ab12",
  "name": "角色 A",
  "created_at": "2026-11-14T19:30:00+08:00",
  "updated_at": "2026-11-14T19:35:00+08:00",
  "source": {"file": "source_front.png", "w": 512, "h": 512, "format": "png", "uploaded_at": "..."},
  "sources": {
    "front": {"file": "source_front.png", "w": 512, "h": 512, "format": "png", "uploaded_at": "..."},
    "right": {"file": "source_right.png", "w": 300, "h": 512, "format": "png", "uploaded_at": "..."},
    "top":   {"file": "source_top.png",   "w": 512, "h": 300, "format": "png", "uploaded_at": "..."}
  },
  "palette_used": {"name": "MARD 291", "count": 291, "file": "palette.json", "custom": false},
  "settings": { ...见 3.2... },
  "steps": {
    "1": {"status": "idle|running|done|error", "started_at": null, "finished_at": null, "duration_ms": null,
          "error": null, "artifacts": {}, "stats": {}, "warnings": []},
    "2": {}, "3": {}, "4": {}
  },
  "warnings": []
}
```

- 步骤状态只在服务端维护；每次运行前把该步状态置 `running`、清空旧产物错误。
- 步骤门禁：`step2` 需要 `step1.done`；`step3` 需要 `step2.done`；`step4` 需要 `step2.done`（内部会重算/复用 step3 的排版数据）。不满足时返回 `ok:false, error:"需要先完成步骤 N"`（HTTP 200）。

### 3.2 `settings`（默认值，`POST /settings` 合并更新）

```json
{
  "max_grid": 29,
  "depth": 4,
  "relief": 0.6,
  "mode": "relief",
  "max_colors": 24,
  "merge_delta": 12.0,
  "bg_mode": "auto",
  "bg_tolerance": 28,
  "bead_mm": 5.0,
  "board_cols": 29,
  "board_rows": 29,
  "paper": "A3",
  "paper_orientation": "landscape",
  "dpi": 300,
  "pin_count": "auto",
  "render_engine": "builtin",
  "trim": true,
  "views_mode": "auto",
  "right_flip": false,
  "top_flip": false
}
```

- `max_grid` 12–48（正方向最长边格数）；`depth` 2–8；`relief` 0–1；`mode` = `relief|flat`；
- `max_colors` 6–48；`merge_delta` 0–30（ΔE00 合并阈值）；
- `bg_mode` = `auto|white|alpha|none`；`bg_tolerance` 0–100；
- `bead_mm` 2.6/5/10（MARD 常见 midi 5mm）；`paper` = `A4|A3|A2|A1|custom`；`dpi` 150/200/300；
- `render_engine` = `builtin|blender`（blender 缺失自动降级 builtin 并写 warning）；
- `pin_count` = `auto|1|2|3`；
- `views_mode` = `auto|three_view|single|multi_view`：auto = 有右视/俯视就走三视图交集，否则单图浮雕；three_view = 固定 front/right/top（缺左视按右视镜像）；single 强制单图；**multi_view = 任意传图模式（最多 6 张：front/back/left/right/top/bottom）**，按提供的面做视觉外壳交集；
- `right_flip` / `top_flip`：右视图/俯视图左右或上下方向与默认约定相反时置 true。

### 3.2a 三视图 / 任意传图建模（步骤1）

上传区允许 **正面原图（必填）+ 右视图（可选）+ 俯视图（可选）** 三张图，存为 `source_front.*` / `source_right.*` / `source_top.*`，并登记在 meta.sources。**只上传一张也能跑（当前单图浮雕逻辑保持不变）**。

方向约定（UI 需显示同样的提示，另提供 `right_flip`/`top_flip` 兜底）：
- 正面：左→右 = -X→+X，上→下 = +Z→-Z；
- 右视图：左→右 = 前脸→后脑（y=0→D-1），上→下 = +Z→-Z；
- 俯视图：上→下 = 后脑→前脸（y=D-1→0），左→右 = -X→+X。

格数对齐：
- 正面定 W×H（最长边 = `max_grid`）；右视图按同一 H 缩放得 D_right；俯视图按同一 W 缩放得 D_top；取 `D = clamp(round((D_right+D_top)/2), 1, 24)`（仅一张侧/俯视图时用其自身；三视图模式**不受 `settings.depth` 限制**，`depth` 只用于单图浮雕模式；不一致时写 warnings）；
- 三张图都独立去背景、剪裁、量化到项目色号表（复用现有 imageio/quantize 函数）。

体素化（交集法，符合手册「三轮廓拉伸取交集」）：
```
occupied(x,y,z) = F(x,z) AND (R(y,z) if right else True) AND (T(x,y) if top else True)
```
- 颜色：正面颜色 `C(x,z)` 投影到该列所有体素（隐藏面沿用正面主色）；可选后续用侧/俯颜色覆盖可见侧面（本期不做，文档注明）；
- 退化与兜底：交集为空 / 占用率 < front 的 30% / 某深度层为空 → 回退单图浮雕模式并在 warnings 说明；三视一致性差（宽高比与正面偏差 >15%）要 warning；
- 标签：`model.modeling = {"mode":"single|three_view","views":["front","right","top"],"grid":{"w","h","d"}}`；`stats` 字段保持契约 §3.4 不变（不加额外字段）；
- 确定性：同输入同参数产出字节级一致。

### 3.3 `palette.json`（项目快照）

```json
{"name":"MARD 291","source":"docs/reference/mard-291-color-chart.png","colors":[{"code":"A1","hex":"#FAF4C8","rgb":[250,244,200]}]}
```
291 条（或用户自定义条数）。**所有 pipeline 的色号必须来自该文件**；不得内置第二套色号。
默认色号文件：`server/palettes/mard291.json`。

### 3.4 `step1/model.json`（步骤1 产物，步骤2/前端共用）

```json
{
  "version": 1,
  "size": {"w": 29, "h": 26, "d": 4},
  "axis": {"x": "right", "y": "front→back", "z": "up"},
  "grid": {"max_grid": 29, "mode": "relief", "depth": 4},
  "palette": [{"code": "A1", "hex": "#FFF4AC"}],
  "voxels": [[x, y, z, p], ...],
  "front": [[p, -1, ...], ...],
  "stats": {
    "beads_total": 2067,
    "colors_used": 10,
    "by_color": [{"code": "E12", "hex": "#D5C0C5", "count": 1042}],
    "grid": {"w": 29, "h": 26},
    "depth": 4,
    "boards_estimate": 1,
    "bead_mm": 5.0
  },
  "source": {"image": "source_front.png", "cropped": {"x": 0, "y": 0, "w": 512, "h": 512},
             "views": {"front": "source_front.png", "right": "source_right.png", "top": "source_top.png"}},
  "modeling": {"mode": "three_view", "views": ["front", "right", "top"], "grid": {"w": 27, "h": 29, "d": 7}},
  "warnings": []
}
```

- `voxels` 每项 `[x,y,z,p]`，`p` 是 `palette` 下标（0 起）；体素不重复、全在界内、整数。
- `front` 是 H 行 × W 列的前视投影（`p` 或 `-1` 空格），供前端 2D 格稿/排版预览。
- `stats.by_color` 按 count 降序；`boards_estimate` = 最大平面件需要的 29×29 板数。
- 同目录：`front.png`（格稿预览）、`model.vox`（MagicaVoxel v150）、`stats.json`（=stats + 尺寸/axes）、`step1.log`。

### 3.5 `step2/parts.json`（步骤2）

```json
{
  "version": 1,
  "size": {"w": 29, "h": 26, "d": 4},
  "parts": [
    {
      "id": "P01",
      "name": "前层 0（XZ）",
      "plane": "XZ",
      "normal": "Y",
      "layer": 0,
      "qty": 1,
      "cols": 29,
      "rows": 26,
      "grid": [[-1, 3, ...], ...],
      "localPalette": [{"code": "E12", "hex": "#D5C0C5", "symbol": "A", "count": 1042, "p": 3}],
      "origin": [0, 0, 25],
      "assembleOrder": 1,
      "holes": [[x, z], ...],
      "fragile": [],
      "note": ""
    },
    {
      "id": "N1", "name": "贯穿销 1", "plane": "YROD", "normal": "Y", "layer": null,
      "qty": 1, "cols": 4, "rows": 1, "grid": [[2, 2, 2, 2]],
      "localPalette": [{"code": "A1", "hex": "#FFF4AC", "symbol": "A", "count": 4}],
      "origin": [12, 0, 8], "assembleOrder": 0, "holes": [], "fragile": [], "note": "先穿入"
    }
  ],
  "pins": [{"id": "N1", "cells": [[12, 8]], "length": 4}],
  "stats": {
    "parts_total": 10,
    "beads_total": 2067,
    "by_color": [{"code": "E12", "hex": "#D5C0C5", "count": 1042}],
    "fragile": ["P03 单格细颈 @ ..."]
  },
  "warnings": []
}
```

规则：
- **每个 y 层切一个平面件**（plane XZ，1 格厚）；层内按 4 邻接拆连通分量 → 独立件（避免悬空小件混在大件）。
- 销：在"全深度列"（该 (x,z) 在所有层都有体素）中自动选 `pin_count` 根（auto：W≥10 → 2 根，否则 1 根；对称分布、避开边缘/窗口），从所有层挖去销孔 → 生成 `YROD` 销件；孔位同时记入该层 `holes`。
- **守恒校验**：所有件非空格数 + 所有销格数（每根 D 格）必须等于 `model.beads_total`（若被挖孔移出再计入销件，总数不变）。同一 (x,y,z) 不得被两个件同时占用。步骤2 写日志/返回校验结果。
- **grid 数值语义**：`parts[].grid[row][col]` 的值 = `step1/model.json` 的 **palette 全局下标**（0 起；`-1` = 空格/孔位）；`localPalette` 只是该件用到的颜色图例（symbol/count，带 `p` 字段回指全局下标），**不是** grid 索引表。前端/渲染器必须用 `model.palette[p]` 取色。
- 颜色：所有层保留各自原色；销件颜色优先取挖孔处层颜色的主色，或调色板中已用的支撑色。
- `stats.by_color` = 全部件+销逐色合计（含不可见支撑件），按 count 降序。
- 同目录 `parts-preview.png`（所有件缩略网格拼图，预览用）、`step2.log`。

### 3.2b 任意传图模式（multi_view，最多 6 视图）

上传 `role ∈ {front, back, left, right, top, bottom, reference}`（每个方向一张，meta.sources 六槽，文件名 `source_<role>.*`）。步骤1 按正交/近正交假定做**多视图视觉外壳交集**：

方向/投影约定（与三视图一致，图像 row0 = 上）：
- front：行 = H-1-z，列 = x；颜色取该列最前（y 最小）；
- back：行 = H-1-z，列 ↔ x = W-1-col；颜色取 y 最大；
- right：行 = H-1-z，列 = y（左=前脸）；颜色取 x 最大；
- left：行 = H-1-z，列 ↔ y = D-1-col（左=后脑）；颜色取 x 最小；
- top：行 ↔ y = D-1-row（上=后脑），列 = x；颜色取 z 最大；
- bottom：行 ↔ y = row（上=前脸），列 = x；颜色取 z 最小。

尺寸推断：W 优先 front/back 宽、否则 top/bottom 宽；H 优先 front/back 高、否则 left/right 高；D 优先 left/right 宽、否则 top/bottom 高；缺失维度按已有视图比例推（warning）。统一缩放到 `max_grid` 整数格。

占用：对所有已提供视图的轮廓约束取交集（视觉外壳）；交集为空或占用率 <30% → 回退单图浮雕并 warning。颜色：每个外表面取对应视图颜色（六面各自最外层），内部隐藏层取最近主色；量化仍用项目色号表。

`model.modeling = {"mode":"multi_view","views":[已用角色...],"grid":{w,h,d}}`；`source.views` 记录全部来源；校验每个提供视图的投影（front 严格、其它 ≤8% 格差）写入 stats/warnings。**至少 1 张可运行（1 张即单图浮雕），建议 ≥2 张；最多 6 张（每方向唯一）。**

### 3.5a 步骤2 v2：盒式壳体拆件（**当前实现目标**，取代 v1 逐层切片）

用户反馈：v1「一层层竖切」太机械；内部中空应挖掉；部件之间必须靠卡子/长条互锁（不允许胶水）；边缘需要封边结构；可以竖切+横切混合，组装后仍是立体（像立方体六个面）。

**拆件原则（手册 04–06 页）**：先分主片（前后/左右/上下六个面），再为跨面处安排横向插片/侧撑；每件在自身法向仅占一格；交叉处明确归属、另一件挖空（槽）；先穿通条、再封两端；沿边留一格空一格形成梳齿。

**算法（确定性，输入 = step1/model.json）**

1. **壳体化（挖中空）**：`shell = {voxel: 至少一个 6 邻域为空}`；内部体素（不可见）丢弃 → `decomp.hollow_removed` 统计。保留表面色。
2. **六面分类**：按暴露方向分 `F(-Y)/B(+Y)/L(-X)/R(+X)/T(+Z)/D(-Z)`；多方向暴露的棱/角格按优先级 `F>B>L>R>T>D` 初分，随后由第 4 步梳齿重新分配。
3. **面板（主片）**：按「面类 + 法向坐标」分组 → 每件是平面 1 格厚（XZ/YZ/XY）；组内按 4 邻接拆连通分量，每块一件（`kind="panel"`，如 `正面主板(y=0)`、`右侧板(x=26)`、`顶板(z=28)`）；连通块过小（<3 格）先记录，交给第 6 步键件处理。
4. **梳齿互锁**：遍历所有「法向垂直且相邻」的面板对 A/B（存在同时属于两者边线的壳格），把这些共享棱格沿缝排序后**交替归属** A/B（奇偶），A/B 各自矩阵中：自己占的格=凸齿，对方占的格=槽（-1）。记录 `interlocks`（with/type=comb/seam 格数/teeth 数）。缝长 <2 时按键件处理。
5. **长条锁条（tie，贯穿件）**：确定性地选 1–4 根锁条连接对面面板：Z 向（连接 D/T，条在 XZ 平面、宽度 3–5、端部按宽度第 1/3/5 列留齿，插入顶/底板的槽）、X 向（连接 L/R，条在 XY 或 XZ 平面）、Y 向（连接 F/B，条在 YZ 或 XZ 平面）；两端齿格归属锁条、对应面板挖槽；条身走中空内部，不得与其它件冲突。至少生成 1 根；空间不足时递减并 warning。
6. **H 型卡子（clip）与键件（key）**：长缝（≥5 格）中点生成 H 形卡（3×3 H 形=7 格，位于某面板平面、跨缝，两腿夹住对方凸齿），归属从两侧面板转移；`kind="clip"`。<3 格的孤立小面板转为 `kind="key"` 单/双格键，占用相邻面板缝槽形成互锁，不得成为独立无连接件。
7. **封边（edge，按手册/后续参考图再细化形状）**：沿外轮廓的长边生成 1–4 格宽的封边条（`kind="edge"`，位于相邻面板平面、盖住缝、与两侧梳齿互锁），用于收边和抗拔；数量按周长自动，空间不足时 warning。用户补发封边参考图后按图调整形状（接口不变：`kind="edge"` + `interlocks`）。
8. **装配顺序与装入路径**：每个件带 `insert_dir`（面板=法向朝外；tie=插入轴向；clip=法向；edge=法向）；固定分组顺序 `panel(底/后/侧) → tie → panel(其余) → edge → clip`，逐件从 `final + insert_dir*k` 扫回退出方向，校验扫过体积没有已放件阻挡（整数格）；被阻挡则调整顺序/方向，仍失败记 warning（不静默）。输出 `assembly=[{step,text,parts,dir}]`。
9. **爆炸位移**：每件沿自身法向/轴向外移（前后 ±Y、左右 ±X、上下 ±Z），幅度 = 基础间隙 × 组内层级 + 少量离中心加权；tie 沿插入轴拉出更长距离；`exploded.json.parts[].offset` 为三维向量（渲染器/前端已支持任意方向）。只改显示位移。
10. **校验（必须全部通过，否则 ok=false 并写原因）**：
    - 覆盖：所有件非空格 = shell 体素，一格不重不漏（世界坐标去重）；
    - 平面性：每件在法向上只有 1 个坐标；
    - 连通性：每件 4 邻接连通；连通性不足记 fragile；
    - 互锁图连通：把所有件按 `interlocks` 建图，必须全连通（≥2 件的模型不允许孤立件）；
    - 投影一致：把全部件按世界坐标合成（含齿/槽归属），其正视/右视/俯视投影与 `model.json` 对应投影一致；颜色一致；
    - 中空只发生在不可见内部（被挖体素 6 邻域中的可见面覆盖仍成立）；
    - 装入路径：按顺序逐件扫掠无冲突（或有 warning 给出受阻件）。
11. **parts.json v2 附加字段**：顶层 `decomp={"mode":"box_shell","hollow_removed":n,"shell_beads":n,"panels":n,"ties":n,"clips":n,"edges":n,"keys":n,"interlock_edges":n}`；`stats.by_color` 只统计最终件；每件新增 `kind`、`insert_dir`、`interlocks`，`stats.parts_total`/`plates_total` 口径按 kind 统计。`exploded.json` 的 `gap`/`parts[].offset` 三维；`assembly` 带 `dir`。

**坐标映射（全局唯一，sheet/render/前端/Blender 必须一致）**
- XZ（法向 Y）：`world=(ox+col, oy, oz-row)`，origin=(x_min, y_layer, z_max)；
- YZ（法向 X）：`world=(ox, oy+col, oz-row)`，origin=(x_layer, y_min, z_max)；
- XY（法向 Z）：`world=(ox+col, oy+row, oz)`，origin=(x_min, y_min, z_layer)（行 0=最前 y_min；图纸上需注明「上=前脸」）；
- YROD（兼容旧 v1 销）：`world=(ox, oy+col, oz)`。
- 图纸标注：XZ「上=头顶/左=画面左」，YZ「上=头顶/左=前脸」，XY「上=前脸/左=画面左」。

**实现版本 v5（2026-11-14 最终落地，按用户逐轮反馈迭代；v4→v5 修复「缺左边/底壳」）**：在上面的盒式拆件基础上，最终实现为
「**单平面壳板 + 分带压平 + 真交错梳齿 + 中空减重 + 多向连接件**」：
- 每个 part 严格单平面（法向 1 坐标，`single_plane=true`，不可折面；跨面拼接自动拆成单连通单平面件）；
- 每面类按法向坐标分 1–3 带，整带吸附到代表坐标（1 格级微调）；同平面内跨头/身连成**大而连续主片**（示例最大片 331/354 颗、前 3 片占比 56.8%–87.8%）；
- **挖中空**：只保留壳层，内部整块去掉（深模型 2924→装配体 1043，挖空 1881）；正/背壳双面率 ≥97.8%；
- **真交错梳齿**：垂直面板沿共享棱**交替归属**（A 偶/奇、B 奇/偶），grid 中留槽（-1），组装互补；`interlocks[].type="comb"` 带 `teeth/slots/slot_cells/direction/length`，`decomp.comb={pairs,teeth,slots}`；
- **连接件（不用胶水）**：tie 2 根（宽 3–5，端齿 1/3/5 列）、H 卡（≥5 颗、≥2 槽/齿）、封边条（≥3 颗、错位咬合）；所有件 ≥2 颗（正视轮廓孤立格允许 2 颗插片，禁止 1 颗件）；互锁图全连通；
- **投影口径**：正视投影与 step1 模型逐格一致（含颜色）；右/俯视允许 ≤8% 偏差（`assemble_stats.right_deviation/top_deviation` 如实记录，步骤4 注明）；成品视图用装配体渲染；
- **v5 六面完整性**：`shell=所有表面体素`，F/B/L/R/T/D 六面全部生成零件；`decomp.face_cells/outer_face_cells/shell_cells/outer_shell_cells/shell_coverage_ratio/dropped_cells`；`validation.shell_coverage_ok/six_face_ok/left_right_ok/bottom_ok`（L/R/D 保留率 100%，shell coverage=1.0）。投影 repair 禁止删除结构壳格；深模型件数放宽到 60（覆盖优先，`max_parts=70/30`、`min_top3_share=0.30`）。
- **镜像推定**：只上传右视（无左视）时 `model.modeling.inferred_views=["left_from_right"]` + warning「左侧按右视镜像推定」，图纸标注。
- 校验：`decomp.validation` 含 single_plane_ok / comb_ok / edge_lock_ok 等；件数 ≤30（单图）/≤70（深模型）；最大片/前 3/双面/互锁/装入路径/无重复格/确定性全部通过。

**降级**：若模型过薄（如单图 depth≤2）导致中空/互锁不足，允许自动降级为简化模式（仍保留六面分类），在 warnings 说明；不得回退到 v1 逐层切片。

### 3.5a-ai `step1/ai/kit.json`（步骤1 · AI 主体解析与六视图）

输入：用户上传的原图（优先 front，其次任意已上传图）。设置：
- `ai_provider` = `codex|mock|off`（默认 codex）；`ai_cli`（默认 ChatGPT.app 自带 codex CLI 路径）；`ai_timeout` 秒；`ai_mock_dir`（mock 视图目录）。

输入：全部主体照片（front/back/left/right/top/bottom，**全部附加给 Codex**，不再只取正面）+ 可选 `reference` 参考成品拼豆摆件照片（学习摆件比例/五官/耳形，不照抄物种/配色）。

产物（`step1/ai/`）：
- `views/front.png` `back.png` `left.png` `right.png` `top.png` `bottom.png`（同一角色、正交、白底、全身、风格一致；1024² 左右）
- `analysis.json`：`subject_name/subject_description/style/palette[{role,hex,where}]/parts[{name,description,size,color}]/proportions/asymmetry/notes`，以及 **`toy_reference`**（参考成品图的 grid_scale/head_ratio/ear_style/body_style/face_layout/construction_notes）与 **`voxel_spec`**（部件级蓝图：target_height_cells/head_ratio/ear_style/eye_layout，parts[] 的归一化 center/size/shape/颜色角色）。
- `kit.json`：`{version,provider,source_image,subject,analysis,views:[{role,file}],model_params{views_mode,max_grid_hint,...},generated_at,util warnings}`
- `prompt.txt` `analysis.md` `codex.log`

要求：
- Codex 调内置 `image_gen`（gpt-image-2，订阅额度，无需 API Key）逐张生成六视图，并按角色落盘；不足 2 张或缺少 front → 步骤失败并给出可读错误；缺 1–5 张时允许子集（warning）。
- `ai_provider=off`：写空 kit，步骤2回退用户手动上传视图。
- `ai_provider=mock`：从 `ai_mock_dir`（默认 docs/fixtures/multi-view）拷贝六视图，供测试/验收；不调 Codex。
- 步骤2 `model_build.run_step2`：`model_mode=auto/part` 且 analysis 有 parts 时优先 **部件化建模（partwise）**——按主体分析 + 参考成品图比例搭头/身/耳/口鼻/眼/前足/尾（兔/垂耳兔且上传参考图时用内置 16 格摆件形状模板并重配色）；失败或 `model_mode=hull` 时回退六视图交集/三视图/单图。
- 失败不静默：CLI 未登录/超时/未产出图 → 明确 error，详情写 `codex.log`。

### 3.5b `step4/sequence.json`（步骤4 · 拼接顺序图）

输入：`step2/parts.json` / `exploded.json` / `assembled_model.json` / `step1/model.json`。

```json
{
  "version": 1,
  "feasible": true,
  "principle": "反向拆卸法：从装配体出发，每一步移除一个可沿其法向/轴向无碰撞抽出的零件，倒序即装配顺序；同向件优先后装（先里后外）",
  "order": ["P12","P03", "..."],
  "stages": [
    {"index": 1, "title": "先放底板", "parts": [{"id": "P12", "kind": "panel", "dir": "+Z", "text": "装入底板"}],
     "image": "step3/stage_01.png", "assembled_parts": ["P12"]},
    {"index": 2, "title": "对齐梳齿插侧板", "parts": [...], "image": "step3/stage_02.png"}
  ],
  "validation": {"order_ok": true, "no_collision": true, "all_parts_covered": true, "warnings": []},
  "warnings": []
}
```

产物（同目录）：
- `stage_01.png … stage_NN.png`：每一步「已装配部分 + 新加入高亮 + 插入方向箭头」的等轴渲染（整数格，Pillow 确定性绘制；新件用高亮色，已装件用原色）；
- `sequence-sheet.png` / `sequence-sheet.pdf`：A3 单页拼接顺序图（标题/顺序原则/步骤缩略图网格/完整步骤文字清单/方向图例/校验状态），300dpi，PDF 单页；
- `step3.log`。

要求：
- **物理可行**：每个零件按 `insert_dir`（面板=法向朝外，tie=插入轴）沿插入方向整数格扫掠，扫过体积不得与「已装入件」相交；不满足时尝试调整顺序（同类型内），仍不可行则如实 `feasible=false` + warning（不静默）。
- 顺序原则：先内部/锁条骨架 → 再主板（后→侧→前）→ 封边 → 最后卡子；先里后外、先穿通条再封端。
- 显示所有件（含 2 颗小件），编号与步骤2零件号一致；`order` 覆盖全部零件恰好一次。
- 图纸明确写「第 k 步：装入 Pxx（kind）· 方向 ±X/±Y/±Z · 与 Pxx 梳齿/槽咬合」，便于照图施工。
- `sequence.json` 的 `stages[].assembled_parts` 为累计已装件号，供前端步骤3联动展示。

### 3.6 `step2/exploded.json`### 3.6 `step2/exploded.json`

```json
{
  "version": 1,
  "units": "grid",
  "gap": 2.0,
  "parts": [
    {"id": "P01", "kind": "plate", "offset": [0, -9.0, 0], "order": 1},
    {"id": "N1", "kind": "pin", "offset": [0, -2.0, 0], "order": 0}
  ],
  "camera": {"target": [14.5, 2.0, 13.0], "distance": 80},
  "assembly": [
    {"step": 1, "text": "把两根贯穿销先穿过后部板片", "parts": ["N1", "N2"]},
    {"step": 2, "text": "从后往前依次套入板片 P05 → P01", "parts": ["P05", "P04"]}
  ],
  "warnings": []
}
```

- `offset` 只用于显示（可为小数），单位=格；前端爆炸滑杆把 offset 乘以 0–1 的系数。
- `assembly` 文本由数据生成（先穿销、再叠片、最后封端），供步骤3/4 与前端展示。

### 3.7 `step3/layout.json` + `parts-sheet.png/pdf`

```json
{
  "version": 1,
  "paper": {"name": "A3", "w_mm": 420, "h_mm": 297, "orientation": "landscape", "dpi": 300},
  "cell_mm": 6.3,
  "pieces": [{"id": "P01", "x_mm": 15, "y_mm": 40, "w_mm": 183, "h_mm": 164, "cell_mm": 6.3}],
  "pages": 1,
  "warnings": []
}
```
- 单页容纳全部件；货架装箱（shelf packing）；格距 = min(按面积算, 上限 8mm)，且 ≥4mm；放不下自动升纸幅（A3→A2→A1）并 warnings。
- 每件标注：件号、名称、plane、尺寸(cols×rows)、份数、朝上边↑、孔位○、空格·、每格豆色 + 唯一符号。
- PDF 单页 300dpi、纸幅准确（A3=420×297mm）、页脚"按 100% 打印"。

### 3.8 `step4/` 总图产物

- `views/front.png, right.png, top.png, iso.png, exploded.png`（软件渲染，Pillow；若 `render_engine=blender` 且连接器可用则用 Blender 输出覆盖，失败降级）
- `final-sheet.png`、`final-sheet.pdf`（单页，300dpi，纸幅同 settings）
- `legend.json`：

```json
{
  "version": 1,
  "symbols": [{"symbol": "A", "code": "E12", "hex": "#D5C0C5", "count": 1042}],
  "total": 2067,
  "symbol_rule": "按 count 降序分配 A-Z a-z 0-9",
  "checks": {"geometry_verified": true, "grid_verified": true, "assembly_path_verified": true,
             "physical_test": "未实测（数字样稿）", "bead_calc": "由最终零件矩阵重算，与模型一致"}
}
```

- 总图版式参考 `docs/reference/pattern-layout-example.png`：
  - 上部：成品正视 + 爆炸装配 + 右视 + 俯视（同格尺度、朝向标记）+ 装配顺序/箭头；
  - 中部：二维摆豆区（全部零件的格纸，符号+色号，件号/尺寸/份数）；
  - 右侧：颜色与用量表（符号、色块、MARD 色号、颗数、总计）；
  - 底部：校准尺 0–10 格距（按 `bead_mm` 实尺比例）、纸幅、100% 打印提示、校验状态、生成时间、"由同一版数据生成"。
- 符号全局唯一；一个颜色一个符号，跨零件一致。
- 所有视图/统计必须由同一份 model.json + parts.json 生成（不得手填数字）。

---

## 4. HTTP API（server/main.py 实现；前端/验收共用）

统一 JSON；业务失败 HTTP 200 + `{"ok":false,"error":"人类可读原因"}`；参数错误 400；内部错误 500。CORS：允许 `http://127.0.0.1:*` 与本机来源。静态文件：`/` → `web/index.html`，`/vendor/*`、`/app.js`、`/styles.css` 等。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | `{"ok":true,"version":"0.1.0","uptime_ms":n}` |
| GET | `/api/capabilities` | `{"ok":true,"vengi":{"found":bool,"path":str,"version":str},"blender":{...},"palette":{"id":"mard291","name":"MARD 291","count":291},"port":8892}` |
| GET | `/api/palettes` | `{"ok":true,"palettes":[{"id":"mard291","name":"MARD 291","count":291}]}` |
| GET | `/api/palettes/mard291` | `{"ok":true,"palette":{...}}` |
| GET | `/api/projects` | `{"ok":true,"projects":[meta概要...]}` |
| POST | `/api/projects` | body `{"name":"角色 A"}` → `{"ok":true,"project":{meta}}` |
| GET | `/api/project/<id>` | `{"ok":true,"project":{meta}}`（含 steps 状态与产物路径） |
| POST | `/api/project/<id>/upload` | body `{"filename":"a.png","data_base64":"...","role":"front\|back\|left\|right\|top\|bottom"}` → `{"ok":true,"source":{...},"sources":{...},"project":{meta}}`；角色默认 `front`；图片存 `source_<role>.<ext>`；`{"remove":true,"role":"right"}` 删除该视图。任何上传/删除都会清空步骤状态 |
| POST | `/api/project/<id>/settings` | body `{"settings":{...partial}}` → `{"ok":true,"settings":{merged}}` |
| POST | `/api/project/<id>/palette` | body `{"name":"自定义","colors":[{"code","hex"}]}` → `{"ok":true,"palette_used":{...}}`；写 `palette.json` |
| POST | `/api/project/<id>/step/1..4` | 运行该步 → 步骤结果（见下） |
| POST | `/api/project/<id>/run-all` | `{"ok":true,"steps":[{"step":1,"ok":true,"duration_ms":...},...],"stopped_at":null}`，失败停止 |
| GET | `/api/project/<id>/model` | `{"ok":true,"model":{...}}`（=step1/model.json） |
| GET | `/api/project/<id>/parts` | `{"ok":true,"parts":{...},"exploded":{...}}` |
| GET | `/api/project/<id>/artifact/<relpath>` | 文件字节（png/pdf/vox/json/png），relpath 只允许项目目录内、禁止 `..` |
| GET | `/api/project/<id>/download/all` | 可选：zip 打包所有产物 |

**步骤结果**（POST step / run-all 每项）：

```json
{"ok": true, "step": 1, "duration_ms": 1832, "artifacts": {"model": "step1/model.json", "front": "step1/front.png", "vox": "step1/model.vox"}, "stats": {...}, "warnings": []}
{"ok": false, "step": 1, "error": "缺少原图 source.png"}
```
- `artifacts` 的 key 约定（以实际实现为准）：step1 `model/front/vox/stats`；step2 `parts/exploded/preview`；step3 `png/pdf/layout`；step4 `png/pdf/legend/views/view_files`（+ 可选 `views_blender`）。`views` 是正视图文件路径（`step4/views/front.png`），`view_files` 是五视图映射，前端优先用 `view_files`。
- 服务器每步执行后更新 meta.json（状态/产物/耗时/warnings），原子写（tmp+rename）。
- 步骤函数签名（由 main.py import 调用，pipeline 模块实现）：
  - `server/pipeline/model_build.py: run_step1(project_dir: Path, settings: dict) -> dict`
  - `server/pipeline/parts_build.py: run_step2(project_dir: Path, settings: dict) -> dict`
  - `server/pipeline/sheet_parts.py: run_step3(project_dir: Path, settings: dict) -> dict`
  - `server/pipeline/sheet_final.py: run_step4(project_dir: Path, settings: dict) -> dict`
  - 返回 `{"ok":bool,"error":str|None,"artifacts":{...},"stats":{...},"warnings":[...]}`；不得 raise 到 HTTP 层（main.py 也会兜底 try/except）。
- pipeline 需要的模块路径：main.py 把项目根加入 `sys.path`，pipeline 内可用 `from pipeline.xxx import ...`（`server/` 是包根）或相对 import，以 `python server/main.py` 可运行为准。

---

## 5. 连接器（tools/，被 main.py 探测调用，全部失败可降级）

- `tools/connectors/vengi.py`
  - `probe() -> {"found":bool,"path":str,"version":str,"formats":[...],"script_support":bool,"error":...}`
  - `validate_vox(vox_path) -> {"ok":bool,"size":[w,h,d],"voxels":n,"error":...}`（用 voxconvert 读回）
  - `convert(src,dst) -> {"ok":bool,"out":path,"error":...}`（voxconvert 转换；可选 gltf/obj）
- `tools/connectors/blender.py`
  - `probe() -> {"found":bool,"path":str,"version":str,"error":...}`
  - `render_views(model_json, parts_json, out_dir, views=[...]) -> {"ok":bool,"outputs":{...},"duration_ms":n,"error":...}`
- `GET /api/capabilities` 必须实时/缓存探测结果；前端显示徽标；文档 `docs/CONNECTORS.md` 记录真实能力与失败项。
- main.py 集成点：step1 成功后若 vengi found → 校验 model.vox（结果写 step1 warnings/stats.connector）；step4 若 settings.render_engine=blender 且 blender found → 尝试渲染，失败降级内置 + warning。

---

## 6. 前端（web/）验收

1. `http://127.0.0.1:8892/` 打开即工作台，无外部 CDN（three.js 用 `web/vendor/`）；无控制台报错（除缺失资源）。
2. 首次进入：新建项目 + 上传区：**正面原图（必填）/ 右视图（可选）/ 俯视图（可选）** 三个槽位，支持拖拽+点选；
   每槽显示缩略图、尺寸、替换/删除按钮；槽位旁显示方向提示（右视：左=前脸 右=后脑；俯视：上=后脑 下=前脸）；
   只传正面时提示「单图模式（浮雕立体）」，传了右/俯视图时提示「三视图模式（交集体素，更立体）」；
   参数面板提供 `right_flip`/`top_flip` 方向翻转与 `views_mode`（auto/三视图/单图）。
3. 左侧 4 步导航，每步：状态徽标、参数、运行按钮；前置未完成时禁用并提示。独立运行、运行全部都可用；失败显示错误并可重试。
4. 步骤1 预览：three.js 3D 体素可旋转/缩放（整数格、无平滑、地面格网、坐标轴），可切 2D 格稿；改参数后重跑生效。
5. 步骤2 预览：three.js 爆炸图可旋转，滑杆实时分离零件；零件清单（件号/尺寸/颗数/份数）；点选件高亮。
6. 步骤3 预览：排版图可缩放查看，下载 PDF。
7. 步骤4 预览：总图可缩放查看，下载 PDF/PNG，显示校验状态与色表。
8. 色号表面板：默认 MARD 291（展示前 N 条+总数），支持粘贴 `A1,#FFF4AC` 行/CSV、导入文件、应用后提示；修改后需重跑步骤1+。
9. 连接器徽标：Vengi/Blender 已安装→绿、未安装→灰（悬停显示路径/版本/安装说明）。
10. 无假数据：所有数字来自后端返回；空态/错误态明确。

---

## 7. 验收（Lead 最终执行）

- [ ] `python3 server/main.py` 启动，`/api/health` OK；端口 8892；无第三方服务依赖。
- [ ] 上传 `docs/reference/sample-character.png` → run-all 四步全绿。
- [ ] step1（单图模式）：`model.json` 尺寸/体素整数/前视格数 = stats；`model.vox` 可被独立解析器读回一致；3D 预览可旋转。
- [ ] step1（三视图模式）：用合成三视图 fixture（由已知体素模型投影生成）重建，恢复体素与真值一致（或 IoU ≥ 0.95）；`model.modeling.mode="three_view"`；单图模式回归不受影响。
- [ ] step2：件数 = 层连通分量数 + 销数；格数守恒；爆炸图可旋转；无重复占格。
- [ ] step3：单页 A3 PDF；所有件都在纸上；每格有颜色+符号；孔位/空格可辨认。
- [ ] step4：单页 A3 PDF；含成品正视/爆炸/右视/俯视/摆豆区/色表/校准尺/校验状态；色表颗数合计 = 模型颗数。
- [ ] 前端在真实浏览器走通上传→四步→下载（Lead 用无头/人工验证）。
- [ ] 连接器 probe 真实（有/无都如实）；`docs/CONNECTORS.md` 有证据。
- [ ] DSH 插件侧栏入口出现，main 面板可打开工作台（内嵌 iframe + 浏览器打开兜底）。
- [ ] README 写清：安装、启动、色号导入、免费软件、无需登录、已知限制。

---

## 8. 交互约定（队友之间）

- 共享任务板：`team_task_get` → claim → 完成后 `team_task_update complete`；写文件前确认不越界（见第 1 节）。
- 需要别的模块产物时，先用约定的 data/projects 结构造样例（自己造 fixture），不要等别人；不要修改他人文件（发现 bug 用 send_message 告知 owner/Lead）。
- 所有新增脚本放 `scripts/`（名字带任务前缀）；所有自测必须可重复运行，不依赖网络（连接器任务除外）。
- 实际动手前先读本契约与 `docs/reference/` 两张图；有歧义先问 Lead，不要自己改数据结构。
