# Web 工作台（`web/`）实现说明

> BeadVoxel 立体拼豆工作台的单页前端。原生 ES module + 本地 three.js，**无构建、无 CDN、无外部字体**。
> 接口与数据结构以根目录 `CONTRACT.md` 为准；本文记录前端结构、状态机、真实后端联调差异与已知限制。

## 1. 文件结构

```
web/
├── index.html          # 单页骨架：顶栏 / 左侧五步 / 主区五视图 / 色号表抽屉 / 弹窗 / Toast
├── styles.css          # 深色专业工具风（Linear/Blender 风格），响应式，面板内滚动
├── app.js              # 主程序：状态机、上传、运行、预览、下载、错误态
└── js/
    ├── core.js         # 纯数据逻辑（无 DOM/three 依赖，node 可直接单测）
    ├── api.js          # API 客户端（相对路径 /api/...；baseUrl 可注入便于测试）
    └── viewer3d.js     # three.js 视口：步骤1 体素模型、步骤2 拆件爆炸图
```

three.js 位于 `web/vendor/`（Lead 提供），`index.html` 用 importmap 映射：

```json
{ "imports": { "three": "/vendor/three.module.js", "three/addons/": "/vendor/addons/" } }
```

所有请求使用**同源相对路径**（`/api/...`），不写死域名；页面同时支持
`http://127.0.0.1:8892/` 直接打开与 DSH 插件 iframe 内嵌（不依赖 `window.top`）。

## 2. 页面结构

- **顶栏**：品牌「BeadVoxel · 立体拼豆工作台」、项目下拉 + 新建 + **删除当前项目**（二次确认，运行/上传中禁用）、上传原图、色号表（含色数徽标）、
  Vengi / Blender 连接器徽标（绿=已安装、灰=未安装/降级、悬停显示路径/版本/原因）、下载菜单、运行全部。
- **步骤① AI 主体解析 · 六视图**（新增首步）：上传任意原图 → 点「AI 解析并生成六视图（Codex）」，长任务提示约 2–8 分钟并轮询项目状态；完成后主视图显示六视图（缩略图点击切换），统计栏展示主体分析（subject/描述/风格/部件/配色/比例/非对称/备注）、六视图数量、提供者/耗时/输入图、codex.log 尾部与 warnings；支持「重新生成」与「跳过我手动传图」（设 `ai_provider=off` 后运行步骤①，产出空 kit，步骤② 用手动上传图建模）。
  参数面板步骤① 提供 `ai_provider = codex|mock|off`；下载菜单含 kit.json / analysis.json / analysis.md / prompt.txt / codex.log。
- **左侧栏**（flex：上方滚动区 + 底部固定「全流程」footer）：
  - 原图卡片顶部有**上传模式切换**：`三视图模式` / `任意传图模式（≤6张）`（写 `settings.views_mode = three_view|multi_view`；切换保留已传图并提示重跑步骤1）。
  - **三视图模式**（**同栏三列紧凑布局**）：**正面原图（必填）/ 右视图（可选）/ 俯视图（可选）** 三个槽位同一行并排；
    每槽支持拖拽 + 点选、缩略图、文件名/尺寸、替换/删除；空槽显示方向提示与建议尺寸
    （右视「左=前脸 · 右=后脑」、俯视「上=后脑 · 下=前脸」，并提示与正面同高/同宽）；
    顶部模式提示：只有正面 →「单图模式：浮雕立体」，有右/俯视 →「三视图模式：交集体素，更立体」；
    步骤1 完成后显示 `model.modeling` 的实际模式与使用视图；整块约 220–260px，窄宽（≤760/≤520px）自动折成 2/1 列；
  - **任意传图模式**：最多 6 张、方向唯一（正面/背面/左视/右视/俯视/仰视）；每张卡片有方向下拉（改方向=后端重新上传+删除旧 role，占用方向禁用）、缩略图/文件名/尺寸、替换/删除；不足 6 张时显示「添加一张」卡片（先选方向再点上传，默认未占用方向）；步骤1 门禁 ≥1 张可运行（≥2 张多视图重建、1 张提示单图浮雕）；
  - 六步导航：① AI 主体解析·六视图 ② 3D 立体建模 ③ 拆件/爆炸 ④ 拼接顺序图 ⑤ 零件排版图 ⑥ 标准拼豆总图；
    状态徽标（未运行 / 运行中 / 成功 / 失败+错误）、运行本步 / 预览、前置未完成时禁用并提示；
  - 步骤参数面板：按当前步骤显示参数（写回 `POST /settings`，防抖保存）；步骤1 额外提供
    「建模依据」`views_mode`（auto/三视图/单图）与「右视图翻转」`right_flip`、「俯视图翻转」`top_flip`；
  - 底部**固定「全流程」footer**：不随上方滚动；含运行全部 6 步按钮、进度条、运行状态与日志（日志默认折叠保持紧凑，点「日志」或运行开始时展开，展开后 max-height 120px 内部滚动）；
    上方「原图卡 + 五步导航 + 步骤参数」在 `.sidebar-scroll` 内独立滚动，窗口高度变化时 footer 始终可见。
- **主区**：
  - 步骤1：three.js 体素 3D（OrbitControls 旋转/缩放/平移、整数格方块、无平滑、地面格网、坐标轴），
    可切「格稿 PNG」；右侧模型统计 + 色号用量 + 提示；
  - 步骤2：three.js 爆炸图（每零件一组 InstancedMesh，滑杆 0–1 乘 `exploded.parts[].offset` 只改显示位移；
    v2 offset 为三维向量 → 前后/左右/上下多方向分离），件号标签、点选高亮（与零件清单联动）、装配顺序、
    前端校验；右侧统计展示 v2 `decomp`（壳层颗数/挖空中空/主板·锁条·卡子·封边·键数量/互锁连接），
    零件清单带 kind 徽标（主板/锁条/卡子/封边/键，兼容旧 plate/pin）、尺寸、颗数、互锁数；
  - 步骤3：拼接顺序图 `sequence-sheet.png` 缩放查看 + 下载 PDF；右侧阶段列表来自 `sequence.json`
    （第 k 步装入哪些件、方向 ±X/±Y/±Z、累计已装进度）；点击阶段高亮并切换到该阶段 `stage_XX.png`，
    工具栏「顺序总图」可切回；不可行时如实显示 `feasible=false` 与 warnings；
  - 步骤4：零件排版图 PNG 缩放查看（滚轮/拖拽/双击/工具栏），layout.json 信息面板，下载 PNG/PDF/layout；
  - 步骤5：标准总图 PNG 缩放查看，legend.json 校验状态 + 颜色用量表，后端 `view_files` 三视图缩略图
    （正视/右视/俯视/等轴/爆炸，点击下载），下载 PDF/PNG/legend；校验面板同时展示 v5 结构校验
    （单平面/六面完整/梳齿互锁/封边锁定/正视投影一致/侧俯视偏差/互锁图/装入路径）、壳体覆盖率、
    梳齿统计与推定视图。
- **色号表抽屉**：默认 MARD 291（`GET /api/palettes/mard291`）；支持粘贴 `A1,#FFF4AC` 行、CSV 表头
  `code,hex`、全角逗号、导入 .csv/.txt；校验后 `POST /api/project/<id>/palette`，并提示需重跑步骤 1–4。
- **状态栏**：操作状态、本地服务版本/连接状态（断连显示「重新连接」）、同源 API 标识。

## 3. 数据流

1. 启动：`GET /api/health`、`/api/capabilities`、`/api/palettes/mard291`、`/api/projects`；
   默认项目优先级：URL `?project=` > localStorage 上次项目 > 第一个有原图的项目 > 列表第一个。
2. 打开项目：`GET /api/project/<id>` → 写 `settings`、渲染五步状态 → 选第一个未完成步骤（全部完成时选步骤 1）。
3. 上传：FileReader → base64 → `POST /upload`，body 带 `role: front|back|left|right|top|bottom`（默认 front；
   无项目时先 `POST /projects` 自动建项目）；删除视图用 `POST /upload {remove:true, role}`。
   响应 `{source, sources, views, mode_hint, project}`；任何上传/删除服务端都会清空五步状态，
   前端刷新 meta、提示「请重新运行步骤 1–6」，并清掉缓存的 model/parts/图片。
4. 删除项目：`DELETE /api/project/<id>`（二次确认；删除后刷新项目列表并切到下一个项目或空态；运行/上传中禁用）。
5. 运行本步：`POST /step/<n>`；运行全部：`POST /run-all`，期间每 1.2s 轮询 `GET /project/<id>` 更新步骤徽标
   （服务端并发处理请求时可见实况，单线程时会阻塞轮询，不影响最终结果），完成后按结果刷新并选中失败步/总图。
6. 产物加载按需：步骤1 `GET /artifact/step1/ai/*`（kit/analysis/analysis.md/log + views/*.png）；步骤2 `GET /model`；步骤3 `GET /parts`；步骤4 顺序图 sequence.json+PNG；步骤5/6 PNG+layout/legend JSON。
   图片 URL 会带 `?v=<finished_at|updated_at>` 缓存戳，加载失败自动退回无参数 URL。
7. 下载：浏览器 `fetch` artifact → Blob → `<a download>`；下载菜单按各步 `artifacts` 实际内容生成，
   自动展开 step5 的 `view_files` 对象，跳过目录型路径。

## 4. 步骤状态与门禁

- 状态：`idle | running | done | error`（来自 `meta.steps[n].status`，5 步）；`error` 显示 `error` 文案，可重试。
- 门禁：step1 在**三视图模式**需已上传正面原图（右/俯视可选），在**任意传图（multi_view）模式**至少 1 张任意方向即可；
- `auto` 模式 UI 兼容：出现背面/左视/仰视或 ≥4 视图时，上传区自动切到任意传图布局并提示「多视图重建」（与后端 auto 行为一致），显式 three_view 不触发；step2←step1；step3←step2；step4←step3；step5←step4。不满足时按钮
  禁用并提示缺哪一步（服务端返回同类错误时也会展示）。
- 上游重跑后，下游已完成步骤会标记「产物可能过时，建议重跑」；应用新色号表后所有已完成步骤同理。
- 不伪造数据：所有数字来自 model/parts/layout/legend/meta；空态、加载中、错误态分别展示，不显示占位统计。

## 5. 渲染坐标与真实数据约定

- 数据坐标 `(x,y,z)`：x 右、y 前→后（深度）、z 上；渲染坐标 `(x, z, y)`（three 的 Y 轴向上），
  正视 = 从渲染 -Z 方向看。格心 = 整数 + 0.5，体素为 1×1×1 BoxGeometry，`flatShading`，无平滑/倒角。
- 上传来源：`meta.sources` 六槽 `{front,back,left,right,top,bottom}`（旧项目只有 `meta.source` 时按 front 兼容）；
  实际建模模式从 `model.modeling = {mode:"single|three_view|multi_view", views:[...], grid:{w,h,d}}` 读取，
  在左侧原图卡片与步骤1 统计栏显示。原图卡片用状态机渲染：`loading`（正在读取模型信息）→
  `actual`（实际模式）；只有「模型已加载但确实没有 modeling 字段」才显示「旧版产物未标注」，
  `loadModelData()` 成功后会重绘原图卡片（避免先渲染时误报旧版）。三视图模式下会在参数面板提示
  「深度由右视图/俯视图决定；「深度层数」与「浮雕强度」仅用于单图浮雕模式」。
  任意传图模式显示「多视图重建（multi_view）· 视图 正面+左视+俯视（3/6 面）」及缺失维度按视图比例推断的 warning；
  步骤1 统计栏可选展示 `model.stats.view_checks`（各视图投影片差/颜色匹配率，原始值直出；未参与校验的已上传视图标「未使用」）；
  三视图路径若只传右视（无左视）、后端做镜像推定时，展示「推定视图：左视←右视」徽标（`model.modeling.inferred_views`；
  multi_view 不做推定，不显示）。
- 方向提示（与 CONTRACT §3.2a 一致）：正面 左→右 = -X→+X；右视 左=前脸·右=后脑；
  俯视 上=后脑·下=前脸；方向相反时用 `right_flip`/`top_flip` 兜底（仅步骤1 生效，需重跑）。
- 步骤2 拆件 v2（CONTRACT §3.5a）：`parts[].kind`（panel/tie/clip/edge/key）与中文标签在 `core.js`
  统一映射，`interlocks[]`（with/type/seam/teeth）、`insert_dir` 透传；`parts.decomp` 提供
  `shell_beads/hollow_removed/panels/ties/clips/edges/keys/interlock_edges`，前端在统计栏展示，
  并提示「内部中空已挖掉，不留豆」。v1 数据（无 kind/decomp/interlocks）自动降级：kind 回退
  plate/pin、隐藏空洞统计、显示「旧版拆件数据」。前端自检用 `decomp.shell_beads` 作覆盖基准
  （v1 用模型颗数），并用 `interlocks` 建图校验互锁连通性。
- 爆炸方向：`exploded.parts[].offset` 为数据坐标三维向量，经 `dataOffsetToRender` 映射后
  （`[dx, dy, dz] → [dx, dz, dy]`）乘滑杆系数；标签位置也同步偏移，几何不变。
- 步骤1 颜色直接取 `model.palette[voxel[3]]`；步骤2 颜色需要解析零件调色板：
  真实后端（`server/pipeline/parts_build.py`）在 `localPalette[]` 中给出 `p`（全局调色板下标），
  **`grid` 存的是全局下标**，前端检测到 `p` 时按全局表映射；旧式/无 `p` 的实现按局部表启发式兼容并给出 warning。
- 爆炸图：每个零件一个 `THREE.Group`（内含一个 InstancedMesh），`group.position = dataOffsetToRender(offset) × 滑杆`；
  件号标签用 CanvasTexture Sprite（`renderOrder` 置顶），点选用 Raycaster，选中件切换高亮材质 + 橙色 Box3Helper。
- DPR：`setPixelRatio(min(devicePixelRatio, 2))`，ResizeObserver 跟随容器尺寸；步骤切换时停止不活跃视口的 RAF。

## 6. 自测

```bash
# 1) 语法
node --check web/app.js
node --check web/js/core.js
node --check web/js/api.js
node --check web/js/viewer3d.js

# 2) 前端自测（mock HTTP server + 纯函数 + API 全流程，不联网、不启动浏览器）
node scripts/test_web.mjs
```

`scripts/test_web.mjs` 覆盖 74 项：
- 静态资源/页面结构：`GET /`、关键 DOM id（含三视图三槽与方向提示）、importmap 指向本地 vendor、无外部 CDN、JS 语法；
- `core.js` 纯逻辑：门禁（正面原图必填）、三视图来源归一化 `projectSources`、`sourceModeHint`
  （none/single/three_view/强制三视图缺失）、`modelingInfo`、色号表解析、体素→渲染坐标、
  零件调色板（含真实 `localPalette[].p`）、爆炸偏移、守恒/重复/越界校验、下载清单、缓存戳、
  **9216 体素不爆栈回归**；
- `api.js` × mock server：建项目→上传正面→设置/色号→五步运行→三视图上传/删除（role/sources/
  mode_hint/步骤清空）→`model.modeling` 模式 →model/parts/**sequence**/layout/legend→下载→run-all→404/门禁失败；
- 步骤3：`sequence.json` 解析（stages/order/方向 dir+dir_vec/进度/校验/逐件 insertion_steps 容错 /
  `dir_vec` 单位轴向校验，异常时前端提示「方向向量异常」）、
  阶段图与 sequence PNG/PDF 产物、artifacts 键归一化（后端 `json`/`sequence` 均可）、
  下载菜单含 sequence JSON/PDF/PNG；
- 任意传图：`SOURCE_ROLES` 六方向标签、`uploadModeOf`、`projectSources` 六槽、`sourceModeHint`
  0/1/≥2 张、`stepGate/runAllGate` multi_view 允许无正面（三视图模式仍要求正面）、`modelingInfo` multi_view；
  mock 流程：设 multi_view → 只传 left 可跑 → 加 top → step1 `modeling.mode=multi_view/views=[left,top]`
  → 六方向 role 上传互不覆盖 → 切回三视图删正面后门禁拒绝；
- **iframe 面板铺满**：静态断言 `html/body → #app(100dvh,min-height:100%) → #workspace(flex:1,min-height:0)`
  高度链，以及 `lib/client.js` 用 ResizeObserver 量父容器 + iframe 100% 宽高；
- 步骤2 v2：mock 输出混合 plane（XY/YZ/YROD）+ 五种 kind + 三维 offset + decomp + interlocks，
  断言 kind/label/互锁数、多方向爆炸（±X/±Y/±Z 至少各一条）、`dataOffsetToRender`、滑杆乘算、
  `partVoxels` 的 YZ/XY 方向、`checkInterlockGraph` 连通/孤立/未知引用、v1 无 decomp 优雅降级；
- mock 契约样本跑通前端渲染数据构建链路。

浏览器视觉验收由 Lead 用无头浏览器完成（本仓库测试脚本**不启动浏览器**，避免用户机器弹窗）。

### 真实联调记录（2026-11-14，server 8892）

- 项目 `p20261114-193323-0def`（voxel-selftest，601 体素 / 7 件 / 四步 done（旧版 4 步数据，仅作历史联调记录））、
  `p20261114-193853-bc3e`（Blender 渲染测试，1113 体素 / 10 件）。
- 用真实 API 数据跑 `core.js`：体素数=stats 一致；7 个零件 `p` 映射颜色逐件抽检正确；
  颗数守恒 601/601、无重复占格、无越界；layout/legend 字段匹配；19 个产物 URL 全部 200。
- 3D 体素与拆件爆炸图已在无头 Chrome 中截图验证（`/tmp/bead-step1.png`、`/tmp/bead-step2.png`，
  WebGL 使用 swiftshader；截图早于「warnings 去重」这一外观性小修）。
- **5 步真实项目** `p20261114-200433-af7c`（示例A，25 件/747 颗，五步全绿）：step3 `sequence.json`
  feasible=true、11 阶段 25 件（每阶段可装多件，累计已装 2→…→25）、方向/阶段图齐全；artifacts
  `{sequence,png,pdf,stages}` 归一化正确；sequence PNG/PDF + 11 张阶段图 + step4 layout（A2 25 件）
  + step5 legend（total=747，view_files 五视图）全部 200；下载菜单 5 组。前端 stage 列表/进度/方向
  标签/校验字段全部可渲染（纯 node 校验 9/9）。
- 三视图上传接口（`p20261114-195446-703b` 联调项目）：`role=front/right/top` 上传、`remove:true`
  删除、`sources`/`views`/`mode_hint`、`source_<role>.*` 预览 URL、`views_mode/right_flip/top_flip`
  设置均按契约返回；上传/删除后五步状态被清空。**当时 `model_build.py` 尚未输出 `model.modeling`
  且仍按单图建模**（前端已兼容：显示「旧版产物未标注 modeling」；pipeline 更新后自动显示三视图模式）。

## 7. 已知限制 / 需要后端配合

1. **3D 需要 WebGL**：初始化失败时自动降级「格稿 PNG」并提示；无 front.png 时显示错误。
2. **run-all 无流式进度**：契约是单个 POST；前端靠轮询项目 meta 展示每步状态。若服务端为
   单线程 `HTTPServer`，轮询会阻塞到步骤结束，进度退化为最终结果（不影响正确性）。
3. **色号表只展示默认表色块**：契约未提供项目自定义色号表读取接口，抽屉里色块是
   `/api/palettes/mard291` 预览、色数取自项目 `palette_used`；自定义后需重跑步骤 1–4。
4. **爆炸滑杆只改显示**：几何始终整数格；步骤2 前端校验（壳层覆盖/重复/越界/互锁图）为只读自检，不改数据。
5. **v2 拆件依赖后端**：`kind/interlocks/insert_dir/decomp` 与三维 `offset` 由 parts.json/exploded.json v2
   提供，前端按契约渲染；v1 旧数据自动降级显示。封边（edge）的具体结构后续按用户参考图再细化，
   接口不变（仍是 `kind="edge"` + interlocks）。
6. **互锁图连通**：若 `interlocks` 缺失，前端显示「未找到互锁连接记录（interlocks 为空）」警告而不是伪造通过。
7. **三视图建模**：实际交集体素由 `server/pipeline/model_build.py` 生成；前端只负责收集三视图、
   展示 `model.modeling` 与参数（`views_mode`/`right_flip`/`top_flip`），pipeline 已完成三视图分支。
8. **PDF 不在页面内嵌**：浏览器原生 PDF 在 iframe 内体验不一致，统一走下载；需 iframe 允许下载
   （DSH 宿主已正常）。
9. **artifact 缓存戳**：图片 URL 附带 `?v=...`，需要静态/artifact 路由忽略 query（当前 server 已支持）；
   若未来路由不支持，前端会自动退回无参数 URL。
10. **step4 `view_files`**：按真实结构 `{front,right,top,iso,exploded}` 渲染缩略图与下载菜单项；
    旧结构 `views` 为单一路径时跳过（避免目录/重复）。
11. **项目列表 API 的 steps 是字符串状态**（`{"1":"done"}`），前端只用它做项目下拉概要；
    步骤详情一律以 `GET /api/project/<id>` 为准。
12. **可选接口未接**：`GET /download/all`（zip）契约中为可选，前端下载菜单逐个文件下载，不依赖该接口。
13. **旧版 4 步项目**：后端升级后 `load_meta` 会给旧项目补 `steps["5"]=idle`；旧项目 step3/4 的产物仍是
    4 步版（零件排版/总图），在新 5 步 UI 下建议重新运行步骤 3–5 以生成拼接顺序图与新编号产物。
14. **联调深链**：`http://127.0.0.1:8892/?project=<id>&step=2`（或 `#step=2`）可直接打开指定项目/步骤，
    便于验收截图与 iframe 直达；不影响正常使用。

## 8. 后端配合点（联调清单）

- `POST /upload`：`role` 默认 front；`remove:true` 删除；响应需含 `source/sources/project`，
  `views`、`mode_hint` 前端会直接用于模式提示（缺失时按 `sources` 自行推导）；上传/删除后清空五步状态。
- `DELETE /api/project/<id>`：删除项目目录与全部产物，返回 `{ok:true}`；前端删除后刷新列表/空态。
- `meta.sources` 六槽 `{front,back,left,right,top,bottom}`；上传 role 支持六方向；`settings.views_mode` 支持 `multi_view`；
  步骤1 multi_view 输出 `model.modeling={mode:"multi_view",views:[已用角色],grid:{w,h,d}}`。`meta.source` 保持兼容（=front）；预览直接用
  `meta.sources.<role>.file` 拼 `/artifact/...`。
- `settings.views_mode/right_flip/top_flip` 通过 `POST /settings` 合并；前端参数面板已接入。
- `model.modeling = {mode, views, grid}` 由 step1 输出；前端读取并在步骤1 统计栏/原图卡片展示。
- 步骤2 v2：`parts.json` 顶层 `decomp`、每件 `kind/interlocks/insert_dir`、`exploded.parts[].offset`
  三维向量（步骤2 统计栏/零件清单/多方向爆炸依赖这些字段）；`decomp.shell_beads` 作为前端
  壳层覆盖校验基准；v1 旧字段仍兼容。
- artifact 路由需支持 `?v=...` 且禁止 `..`（前端已按段编码相对路径）。
- `run-all` 返回 `{"ok":true,"steps":[{step,ok,duration_ms,error?}],"stopped_at"}`；失败步骤 error 文案直接展示。
- 步骤 `artifacts` 的相对路径（`step1/model.json`、`step4/final-sheet.pdf`…）与 `CONTRACT.md` 一致即可；
  前端对缺失 key 有契约默认路径兜底，未知 key 不进下载菜单。
- `parts.json.localPalette[].p` 与 grid 全局下标语义已按真实实现适配；若 pipeline 改为局部下标，
  需同步 `web/js/core.js: resolvePartPalette`。
- `model.json` 体素数量级可达数万：前端已避免 `Math.min(...arr)` 之类大参数展开（曾导致 601 体素
  “Maximum call stack size exceeded”的根因实为 WebGL 失败回调递归，两处均已修复并加回归测试）。
