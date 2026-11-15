# BeadVoxel 立体拼豆图纸工作台（DSH 插件）

把**角色原画**变成可照着做的**立体拼豆图纸**：原图 → 整数体素 3D 模型（可旋转）→ 深度拆件与爆炸图（可旋转）→ 所有零件排一张纸 → 成品三视图 + 爆炸图 + 摆豆图 + 色号用量表的标准拼豆总图（单页 PDF）。

> 设计依据：`/Users/bytedance/Documents/ChatGPT/开个店吧/output/pdf/角色原画到立体拼豆图纸-Agent操作手册.pdf`
> 色号原始参考：MARD 291 色色号表（`docs/reference/mard-291-color-chart.png`，已数字化为 `server/palettes/mard291.json`，291 色 / OCR+像素双校验）
> 版式参考：`docs/reference/pattern-layout-example.png`

---

## 1. 快速开始

### 方式 A：作为 DSH 插件（推荐）

插件已安装进 desktop profile（`dsh-beadvoxel-workbench`）：

1. 刷新 DSH 窗口（⌘R）或重启 DSH；
2. 左侧栏出现 **🧩 立体拼豆工作台** 入口；
3. 点开即内嵌工作台；若内嵌页面交互异常，点右上「浏览器打开」在系统浏览器中使用完整版。

卸载/重装：

```bash
DSH="/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
"$DSH" plugin --profile desktop remove dsh-beadvoxel-workbench   # 卸载
"$DSH" plugin --profile desktop add "link:$PWD"                   # 重装（并加入 profile bundles）
```

> Host 半侧（`lib/index.js`）会自动拉起本地服务；服务已在运行则复用，版本变化自动重启。

### 方式 B：不经过 DSH，直接跑本地服务

```bash
cd /Users/bytedance/Documents/deepseek-harness/hobby
PY=/Users/bytedance/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3
$PY server/main.py         # 或：BEADVOXEL_PORT=8892 python3 server/main.py
# 浏览器打开 http://127.0.0.1:8892/
```

> 服务只监听 `127.0.0.1`；全部数据在本机 `data/projects/`，不联网、不上传。

---

## 2. 环境要求

| 依赖 | 说明 |
| --- | --- |
| Python 3.10+ | 需要 **Pillow + numpy**（DSH 运行时自带；系统 python3 通常没有）。Host 半侧自动探测：`BEADVOXEL_PYTHON` → `~/.dsh/dsh-runtimes/*/dependencies/python/bin/python3` → `python3` |
| Node ≥ 20 | 仅 DSH 插件 Host 半侧使用（DSH 自带） |
| 浏览器 | 支持 WebGL（Chrome/Safari/Edge 均可） |
| 建模软件（可选） | Vengi voxconvert（开源，已装 `tools/vengi/`）、Blender 4.5 LTS（免费，已装 `tools/blender/`） |

**无需登录/账号**：工作台全部能力本地运行，不依赖任何在线服务；Vengi 与 Blender 均为免费本地软件（无需登录）。

---

## 3. 四步工作流

| 步骤 | 产物 | 说明 |
| --- | --- | --- |
| 0 · 上传 | `source.png` | 原图上传；支持 png/jpg/webp/bmp/gif，自动去白底/透明背景、剪裁、格化 |
| 1 · 3D 建模 | `step1/model.json` `front.png` `model.vox` | 原图 → **整数体素 3D 模型**；Three.js 可旋转预览 + 2D 格稿 |
| 2 · 拆件 / 爆炸图 | `step2/parts.json` `exploded.json` `assembled_model.json` | **v4 盒式壳体拆件**：单平面壳板（六面混合）+ 挖中空 + 真实交错梳齿 + H 卡/贯穿锁条/封边条互锁；Three.js 爆炸图可旋转、多方向分离 |
| 1 · AI 主体解析（NEW） | `step1/ai/{kit.json,analysis.json,views/*.png,codex.log}` | 传**全部**主体照片（front/back/…）+ 可选**参考成品图** → Codex 识别主体、拆部件/配色/比例、提取摆件比例，生成同角色六视图与 `voxel_spec`；也可 mock/off 跳过 |
| 2 · 3D 立体建模 | `step2/model.json` `model.vox` `front.png` | **部件化建模（默认）**：先搭头/身/耳/口鼻/眼/前足/尾再拼豆；兔/垂耳兔+参考成品图用 16 格摆件形状模板重配色；可切回六视图交集 |
| 3 · 拆件 / 爆炸图 | `step3/parts.json` `exploded.json` `assembled_model.json` | 单平面壳板 + 互锁件（梳齿/H卡/锁条/封边），可旋转爆炸图 |
| 4 · 拼接顺序图 | `step4/sequence.json` `sequence-sheet.png/pdf` `stage_XX.png` | 反向拆卸法计算物理可行装配顺序；单页 A3 |
| 5 · 零件排版图 | `step5/parts-sheet.png/pdf` `layout.json` | 所有零件排在一张纸上（A3/A2 单页；放不下自动升档） |
| 6 · 标准拼豆总图 | `step6/final-sheet.png/pdf` `views/*.png` `legend.json` | 成品三视图 + 等轴 + 爆炸图 + 拼接顺序摘要 + 摆豆区 + 色号用量表 + 校准尺，单页 PDF |

每步都可以**独立运行、独立预览**，也可以「运行全部」一次跑完（失败停在该步，修复后单步重跑）。

### 上传模式：三视图 / 任意传图（≤6 张）

上传卡片顶部可切换两种模式：

- **三视图模式**：固定 正面 + 右视（可选）+ 俯视（可选），缺左视时按右视镜像推定；
- **任意传图模式（multi_view）**：最多 6 张，每张标注方向（正面/背面/左视/右视/俯视/仰视，每个方向唯一）。系统按**多视图视觉外壳交集**重建抽象像素模型：W/H/D 从所给视图的宽高推断，所有视图轮廓取交集，各外表面取对应方向的颜色；≥2 张效果最好，1 张回退单图浮雕；交集为空/占用率过低会自动回退并 warning。

方向约定（orthographic/近正交假定；照片尽量正面拍摄、单色背景）：front 上=头顶/左=画面左；back 为背面镜像；left 上=头顶/左=后脑；right 上=头顶/左=前脸；top 上=后脑/左=画面左；bottom 上=前脸/左=画面左。

### 三视图上传（解决「模型偏扁平」）

单张原画只能推定厚度，模型会偏薄（浮雕）。上传区现在支持 **三张图**：

| 槽位 | 是否必填 | 方向约定 | 作用 |
| --- | --- | --- | --- |
| 正面原图 | 必填 | 左→右 = -X→+X，上→下 = +Z→-Z | 定宽度 W、高度 H 与颜色 |
| 右视图 | 可选 | **左=前脸，右=后脑**；上→下 = +Z→-Z | 定深度 D（从右看的轮廓） |
| 俯视图 | 可选 | **上=后脑，下=前脸**；左→右 = -X→+X | 定深度 D（从上看的外形） |

- 三张图会自动去背景、按同一比例对齐到整数格，再做 **三投影交集体素**：`occupied(x,y,z)=F(x,z)∧R(y,z)∧T(x,y)`，厚度真实来自侧/俯视图（不再固定 4 层）。
- 只传一张正面图仍可用（单图浮雕模式）；补传右视/俯视后重跑步骤 1 即进入三视图模式。方向反了可在参数里勾「右视图翻转 / 俯视图翻转」。
- 建议三张图来自同一角色、同比例、同画风；与正面宽高比偏差过大时会 warning 并可能回退单图模式（如实提示，不硬编模型）。

### 步骤 2 拆件算法（v5，2026-11-14/15 迭代）

按手册 04–07 页与用户反馈重构（不再逐层切片）：

1. **挖中空**：只保留壳层（6 邻域有空），不可见内部整块挖掉（深模型示例 2924 → 装配体 1043 颗，挖空 1881 颗）；壳层 + 中空 = 模型颗数守恒。
2. **单平面件（硬约束）**：每片拼豆只在一个平面上（`single_plane=true`，法向 1 格厚），不可折面；跨面/断开的拼接自动拆成单连通单平面件。
3. **分带压平**：每个朝向（前/后/左/右/顶/底）把壳层按法向坐标分 1–3 个带，整带吸附到带内代表坐标（只做 1 格级微调），得到大而连续的主板 —— 头+身子常常在同一片（示例最大片 331/354 颗，前 3 片占 56.8%–87.8%）。
4. **真实交错梳齿**：法向垂直且共享棱的面板，沿缝**交替归属** A/B：A 保留偶数格=凸齿、B 保留奇数格=凸齿，对方 grid 中留槽（`-1`）→ 组装后互补填满、世界格集合不变（正视投影仍逐格 0 差）；`interlocks[] type="comb"` 记录齿/槽/缝。
5. **连接件（不允许胶水）**：贯穿锁条 `tie`（2 根，宽 3–5，端齿按 1/3/5 列，沿轴穿入）、H 卡 `clip`（≥5 颗、≥2 槽/凸齿）、封边条 `edge`（≥3 颗，错位咬合）互锁全连通；所有件 ≥2 颗（禁止 1 颗碎片）。
6. **投影口径**：正视投影与模型**逐格一致（含颜色）**；右/俯视因压平吸附允许 ≤8% 偏差（`decomp.assemble_stats` 如实给出 `right_deviation/top_deviation`、`max_column_diff`）；步骤 4 成品视图由**装配体**渲染，图纸注明偏差。
7. **结构**：前后壳双面率 ≥80%（示例 97.8%–98.5%）；互锁图全连通、装入路径整数扫掠不穿模、件间无重复世界格；件数：深模型 30、单图 19（对比旧逐层算法 139 件）。

### 建模参数（步骤 1）

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `max_grid` | 29 | 正方向最长边格数（12–48），对齐 29×29 豆板 |
| `depth` | 4 | **单图浮雕模式**的深度层数（2–8）；三视图模式下深度由侧/俯视图决定（上限 24） |
| `relief` | 0.6 | 浮雕强度：边缘薄、中心厚；0=平板，1=最饱满 |
| `mode` | relief | `relief` 浮雕 / `flat` 平板 |
| `max_colors` | 24 | 最大色数（按 ΔE00 近色合并，保护小面积特征：眼睛/发夹等） |
| `merge_delta` | 12.0 | 近色合并阈值（ΔE00） |
| `bg_mode` / `bg_tolerance` | auto / 28 | 去背景模式：auto/white/alpha/none + 容差 |
| `bead_mm` | 5.0 | 豆径（MARD midi 5mm；影响总图校准尺） |
| `paper` / `dpi` | A3 横向 / 300 | 出图纸幅与分辨率 |
| `pin_count` | auto | 贯穿销数量：auto（宽≥10 → 2 根）/ 1 / 2 / 3 |
| `views_mode` | auto | `auto`（有侧/俯视图就走三视图）/ `three_view` / `single`（强制单图） |
| `right_flip` / `top_flip` | false | 右视/俯视方向与约定相反时翻转 |
| `render_engine` | builtin | `builtin`（Pillow 确定性渲染）/ `blender`（已装则用 Blender 渲染，失败自动降级） |

---

## 4. 色号系统（系统原始参考）

- 默认色号表：`server/palettes/mard291.json` —— **MARD 291 色**，从用户提供的色号图数字化：
  - 291/291 code（A1…ZG8，A26/B32/C29/D26/E24/F25/G21/H23/M15/P23/Q5/R28/T1/Y5/ZG8）；
  - 色值取色块像素采样并与图内印刷 HEX 交叉校验（ΔE≈0）；详情见 `server/palettes/README.md`；
  - 注意：`A1` 实际为 `#FAF4C8`（以图为准，勿用示例值硬编码）；
- 用户可「色号表」面板粘贴/导入自定义表（每行 `code,hex`），作为项目快照 `data/projects/<id>/palette.json`；
- 所有量化、色表、统计都只引用项目色号表，一个摆豆格只对应一个色号；
- 需要你补充正式色号时：直接在工作台粘贴，或替换 `server/palettes/mard291.json`（结构见下）。

```json
{"name":"MARD 291","source":"...","colors":[{"code":"A1","hex":"#FAF4C8","rgb":[250,244,200]}]}
```

---

## 5. 建模软件连接器（免费软件，已实测接通）

| 连接器 | 版本 / 许可 | 位置 | 能力（真实实测） |
| --- | --- | --- | --- |
| **Vengi voxconvert** | 0.6.0.0 / MIT | `tools/vengi/voxconvert/` | 68 种体素格式；`.vox` 写/读回校验；Lua `--script` 生成体素；转 obj/gltf/qb 等；本工作台用其做 **.vox 读回校验**（步骤 1 成功后自动跑） |
| **Blender** | 4.5.9 LTS / GPL | `tools/blender/Blender.app` | 后台 Python 渲染：正/右/俯三视图 + 等轴 + 爆炸图（EEVEE/Workbench/Cycles），正交相机、整数格、透明 PNG |
| **MagicaVoxel**（外部端） | 免费 | 用户自装 | 打开步骤 1 导出的 `model.vox` 人工审形/改造；格式说明见 `docs/CONNECTORS.md` |

- 工作台自动探测连接器，未安装则如实显示灰色徽标并**降级**到内置能力（不阻塞出图）；
- 详细安装/验证证据：`docs/CONNECTORS.md`（包含下载 URL、sha256、真实命令输出、失败项）；
- 复测：`python3 tools/smoke_connectors.py`（18 项检查）。

---

## 6. 数据与产物目录

```
data/projects/<project_id>/
├── meta.json                # 项目状态机（settings / steps / artifacts / warnings）
├── palette.json             # 项目色号表快照
├── source.png               # 上传原图
├── step1/  model.json  front.png  model.vox  stats.json  step1.log
├── step2/  parts.json  exploded.json  parts-preview.png  step2.log
├── step3/  layout.json  parts-sheet.png  parts-sheet.pdf
└── step4/  final-sheet.png  final-sheet.pdf  legend.json  views/{front,right,top,iso,exploded}.png
```

- `model.json`：`{"size":{w,h,d},"axis":...,"palette":[...],"voxels":[[x,y,z,colorIdx],...]}`，整数格、Z 向上、Y 从脸到后脑（详见 `CONTRACT.md` §3.4）；
- `parts.json`：每个件号/平面/层号/二维矩阵/份数/孔位/装配顺序（详见 `CONTRACT.md` §3.5）；
- 前端可直接下载：排版图 PDF、总图 PDF/PNG、`model.vox`、项目 zip。

> 给下一位 Agent 的交接：读 `meta.json` + `CONTRACT.md` 即可复现/返工；统计全部由最终矩阵重算，不手填。

---

## 7. 本地 API（服务端）

`GET /api/health`、`GET /api/capabilities`、`GET /api/palettes[/mard291]`、`GET/POST /api/projects`、
`GET /api/project/<id>`、`POST /api/project/<id>/{upload,settings,palette,step/1..4,run-all}`、
`GET /api/project/<id>/{model,parts}`、`GET /api/project/<id>/artifact/<path>`、`GET /api/project/<id>/download/all`。
完整字段与错误约定见 `CONTRACT.md` §4。

验收脚本（服务已启动时）：

```bash
python3 scripts/acceptance.py           # 端到端：上传样例→跑全流程→校验守恒/PDF/色表
```

---

## 8. 测试与验收

| 层 | 命令 | 断言 |
| --- | --- | --- |
| 色号表 | `python3 scripts/verify_palette.py --all` | 291 条 / code 唯一 / 与图中像素 ΔE≈0 |
| 连接器 | `python3 tools/smoke_connectors.py` | 18/18 PASS（Vengi 往返 + Blender 5 视图） |
| 步骤1 | `python3 scripts/test_step1.py` | 整数格/无重复/.vox 读回一致/确定性 |
| 步骤2-4 | `python3 scripts/test_steps234.py` | 拆件守恒 / 单页 PDF / 纸幅正确（含防溢出断言） |
| 前端 | `node scripts/test_web.mjs` | 页面与资源可加载、关键接口 |
| 端到端 | `python3 scripts/acceptance.py` | 单图：上传→run-all→产物/守恒/色表合计 39 项全绿 |
| 端到端（三视图） | `python3 scripts/acceptance.py --three-view` | 追加三视图交集：mode/size/IoU/总图 PDF，共 50 项全绿 |
| 三视图 fixture | `python3 scripts/make_threeview_fixture.py` | 生成合成体素角色 + front/right/top 投影 + 真值（重建 IoU=1.0） |
| 步骤1 自测 | `python3 scripts/test_step1.py` | **1109/1109**（单图回归 + 三视图精确重建/两视图/翻转/回退/确定性） |
| 连接器 smoke | `python3 tools/smoke_connectors.py` | **19/19**（Vengi 往返 + 纯黑调色板 + Blender 三引擎 5 视图） |

---

## 8.5 示例与验证结果（2026-11-14 实测）

| 示例 | 输入 | 模型 | 产物 |
| --- | --- | --- | --- |
| 单图示例「粉发角色」 | 1 张原画 390×505 | 27×29×**4** 格 / 846 颗 / 24 色（浮雕） | step2 v5：**25 件**（板16/锁2/H卡3/封边4）、装配体 747 颗（挖空 99）、梳齿 20 对/齿460/槽29、完整六面覆盖；总图 A3、零件排版 A2 |
| 三视图示例「体素小人」 | front/right/top 三张（缺左视→按右视镜像推定） | 24×30×**10** 格 / 2924 颗 / 6 色（交集，厚度真实） | step2 v5：**60 件**（板52/锁2/H卡2/封边4）、装配体 1350 颗（挖空 1574）、全壳覆盖 100%、L/R/D 保留率 100%、梳齿 49 对/齿302/槽128；**步骤3：60 步/12 阶段、可行**；总图 A3、零件排版 A2 |

- 端到端验收：`acceptance.py --three-view --multi-view` **112/112**（六步全链路：单图/三视图 + v5 六面/咬合 + AI mock 六视图链路 IoU=1.000）；拆件自测 `test_decompose.py` **148/148**；前端 `test_web.mjs` **74/74**；真实 Codex 六视图链路已跑通（示例C/D）。示例D 摸摸：**2 张照片 + 1 张参考成品图** → Codex 684s 生成六视图/分析（11 部件、7 色、voxel_spec）→ 部件化 16×16×15 / 1711 颗 → 19 件（17 层板 + 2 锁条）→ 步骤⑥ A3 总图；
- 步骤1 自测 **1109/1109**；前端 `test_web.mjs` **60/60**；连接器 smoke **19/19**（Vengi 0.6.0.0 / Blender 4.5.9 LTS 真机）；
- 当前保留两个示例项目：`data/projects/p20261114-200433-af7c`（单图示例 A）、`data/projects/p20261114-200438-12b5`（三视图示例 B）；
- 工作台界面截图：`docs/screenshots/v4-workbench-step{1,2,4}.png`；
- 演示产物在 `output/`（总图/排版 PDF、3D/爆炸图 PNG、UI 截图）。

## 8.6 工作台交互（2026-11-15）

- 步骤①新增「参考成品图」上传（可选）：Codex 学习摆件比例/五官/耳形；步骤②新增「建模方式」（自动/部件化/六视图交集）与「摆件高度」参数；
- 部件化模型（partwise）使用专用「层板 + 竖锁条」拆件（single-plane，层板开贯穿孔、锁条最后插入），不再把曲面摆件硬塞进 v5 盒式壳板；
- 底部「全流程」区**只保留一条进度条**（+ 状态标签 +「运行全部 5 步」按钮），运行日志等细节默认不展示，界面更干净；

- 上传区三视图改为**同栏三列紧凑布局**（正面/右视/俯视同排，约 140px 高），参数与全流程首屏可见；窄宽自动折行；
- 左侧「全流程 / 运行全部 5 步 + 进度条 + 日志」**固定在左侧栏底部**（上方内容独立滚动，日志内部滚动）；
- 项目选择旁支持**删除项目**（二次确认 → DELETE /api/project/<id> → 刷新列表/切项目/空态）；仓库 `data/projects/` 仅保留示例 A/B；
- 爆炸图位移规则：**一律沿各件法向/插入轴向「远离装配体中心」拉开**（不再反向内缩），相反两侧板片不重叠、互不交错。

## 9. 已知限制（如实）

- 单图模式下背面/厚度由程序推定（浮雕+深度层）；补传右视/俯视后走三视图交集模式，厚度来自侧/俯视轮廓；
- 三视图模式要求三张图**同画布、同尺度导出**（按画布比例对齐，不做特征配准）；分别裁切的图会偏移→回退单图（有 warning）；
- 三视图交集只保留正面颜色，侧/背面可见面沿用正面投影色（形状正确、侧面色近似）；两视图（缺一）为欠约束拉伸近似；深度上限 24 层；
- 拆件 v5 为「单平面壳板 + 交错梳齿 + H卡/锁条/封边条」方案：每片严格单平面、无胶水互锁、**六面完整覆盖**（F/B/L/R/T/D 全部有件，L/R/D 保留率 100%；深模型全壳覆盖 100%）；为保覆盖，深模型件数为 60（覆盖优先；压平合并会丢壳格，v4 的「左边缺面」正是这样产生的）；紧度、抗拔力、熨烫扩边仍需**实物试熨验证**（`legend.json` 的 checks 会标注「未实测」）；
- 只上传右视图时，左侧按右视**镜像推定**（`model.modeling.inferred_views=["left_from_right"]`，图纸/数据均有标注）；需要严格左视时请提供左视图（后续可加左视上传槽）。
- 封边条目前是 3 颗直条 + 齿/槽咬合，外观待你补发「封边参考图」后再细化（接口不变：`kind="edge"` + interlock）；
- 零件排版/总图为**数字样稿**：`100% 打印` 前请用校准尺核对纸幅与豆板格距；
- Blender 渲染为可选增强，默认关闭；内置 Pillow 渲染确定性更高；
- 连接器只在 **macOS arm64** 实测；Windows/Linux 未验证；
- 单个项目建议 ≤ 48 格；超大图纸会触发纸幅升档（A2/A1）或提示；
- 服务只监听 127.0.0.1，多用户/公网部署不在范围内。

---

## 10. 代码结构

```
hobby/
├── package.json / cordis.patch.yml   # DSH 插件包 + bundle patch
├── lib/index.js                      # Host：探测 Python、拉起/重启本地服务
├── lib/client.js                     # Web 半侧：侧栏入口 + main 面板（内嵌 iframe + 浏览器兜底）
├── server/main.py                    # 本地 HTTP 服务：项目/设置/调度/静态/连接器
├── server/pipeline/                  # 四步流水线（model_build / parts_build / sheet_parts / sheet_final / render）
├── server/palettes/mard291.json      # MARD 291 色号（291 条）
├── web/                              # 工作台 SPA（原生 ES module + vendor/three.js）
├── tools/                            # Vengi + Blender 连接器（已安装、已实测）
├── scripts/                          # 各层自测 + acceptance.py
├── docs/                             # 参考图、连接器/算法/色号说明
└── CONTRACT.md                       # 模块接口与数据契约（并行开发依据）
```
