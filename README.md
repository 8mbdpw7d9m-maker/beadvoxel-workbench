<div align="center">
  <img src="docs/showcase/00-hero.png" alt="BeadVoxel — 从角色原画到立体拼豆图纸" width="100%">
</div>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white">
  <img alt="Three.js" src="https://img.shields.io/badge/Three.js-WebGL-000000?logo=three.js&logoColor=white">
  <img alt="DSH Plugin" src="https://img.shields.io/badge/DSH-Plugin-4B5563">
  <img alt="checks" src="https://img.shields.io/badge/end--to--end%20checks-112%2F112-brightgreen">
  <img alt="platform" src="https://img.shields.io/badge/macOS%20arm64-tested-lightgrey">
</p>

<h3 align="center">把一张角色原画，变成一份能照着拼完的立体拼豆图纸。</h3>

<p align="center">
  <sub>不是生成一张像素图，而是交付一套可装配的整体：体素 3D 模型 · 带互锁的拆件 · 物理可行的拼接顺序 · 一张 A3 就能打印的成品总图。</sub>
</p>

---

## 为什么做这个

现成的拼豆工具大多止步于「把图片转成格子」。真正让人卡住的是后面三件事：

| 卡点 | 常见做法 | BeadVoxel 的做法 |
| --- | --- | --- |
| **厚度从哪来** | 一张正面图只能猜深度，成品扁成浮雕 | 补上右视/俯视，做 **三投影交集体素**，厚度真实来自侧轮廓（示例：4 层 → 10 层） |
| **怎么拆件** | 按层切片，拆出上百个小件，只能靠胶水粘 | **单平面壳板 + 交错梳齿 + H 卡 / 贯穿锁条 / 封边条**，六面完整覆盖、全程无胶水 |
| **先拼哪一块** | 顺序靠经验，最后一块塞不进去 | **反向拆卸法**：每次抽出一块能沿法向无碰撞拔出的零件，倒序即装配顺序 |

做完这三步，「图纸」才真的是图纸——能买豆、能排版、能拼完。

## 工作流：六步，每一步都能单独跑

| # | 步骤 | 输入 → 产物 |
| --- | --- | --- |
| ① | **AI 主体解析** | 多角度照片（+ 可选参考成品图）→ Codex 识别主体/部件/配色/比例 → 同角色**六视图** + `voxel_spec` |
| ② | **3D 体素建模** | 六视图或三视图 → 整数体素模型（Three.js 可旋转）→ `model.vox` |
| ③ | **拆件 / 爆炸图** | 模型 → 挖中空 → 单平面件 + 互锁件 → 可旋转、多方向分离的爆炸图 |
| ④ | **拼接顺序图** | 装配体 → 反向拆卸计算 → 25 步 / 11 阶段，A3 单页 |
| ⑤ | **零件排版图** | 所有零件排进一张纸（A3 → A2 自动升档） |
| ⑥ | **标准拼豆总图** | 成品三视图 + 等轴 + 爆炸图 + 顺序摘要 + 摆豆区 + 色号用量表 + 校准尺，单页 PDF |

每步独立运行、独立预览；「运行全部」一次跑完，失败停在该步，修好单步重跑。

## 效果

<table>
<tr>
<td width="50%" valign="top">
  <img src="docs/showcase/01-workbench.png" width="100%" alt="工作台：AI 解析 + 六视图">
  <br><sub><b>① 工作台</b> — 左侧六步流水线，中间 3D 视口，右侧主体分析与色号统计</sub>
</td>
<td width="50%" valign="top">
  <img src="docs/showcase/03-model-3d.png" width="100%" alt="整数体素 3D 模型">
  <br><sub><b>② 整数体素模型</b> — 16×16×15 格 / 1,711 颗 / 5 色（示例 D「摸摸」），可旋转、可导出 .vox</sub>
</td>
</tr>
<tr>
<td colspan="2" valign="top">
  <img src="docs/showcase/02-ai-six-views.png" width="100%" alt="AI 生成的六视图">
  <br><sub><b>① Codex 生成六视图</b> — 输入 2 张照片 + 1 张参考成品图，输出同一角色的正/背/左/右/俯/仰六视图，正交、白底、配色与比例一致（实测 8–11 分钟）</sub>
</td>
</tr>
<tr>
<td valign="top">
  <img src="docs/showcase/04-exploded.png" width="100%" alt="拆件与爆炸图">
  <br><sub><b>③ 拆件 / 爆炸图</b> — 45 件、挖中空 685 颗、36 处互锁，沿各件法向往外分离不重叠</sub>
</td>
<td valign="top">
  <img src="docs/showcase/05-assembly-sequence.png" width="100%" alt="拼接顺序图">
  <br><sub><b>④ 拼接顺序图</b> — 反向拆卸得出 25 步 / 11 阶段，每步给出插入方向与咬合件</sub>
</td>
</tr>
<tr>
<td valign="top">
  <img src="docs/showcase/06-final-sheet.png" width="100%" alt="标准拼豆总图 A3">
  <br><sub><b>⑥ 标准拼豆总图</b> — 单页 A3：三视图 + 爆炸图 + 全部零件图 + 色号用量 + 校准尺</sub>
</td>
<td valign="top">
  <img src="docs/showcase/07-single-vs-three-view.png" width="100%" alt="单图浮雕 vs 三视图交集">
  <br><sub><b>单图 vs 三视图</b> — 单图靠推定（27×29×4 格 / 846 颗）；补右视+俯视后厚度来自真实轮廓（24×30×10 格 / 2,924 颗）</sub>
</td>
</tr>
</table>

## 几个真正难的地方

**① 拆件不是切蛋糕。** 拼豆只能一层一层平面拼，所以每片零件必须严格单平面、1 格厚、自身连通。做法是：先把壳层挖到只剩可见面（示例 2,924 颗 → 1,350 颗装配体），再按朝向把壳层「分带压平」成大主板，最后沿共享棱**交替归属** A/B 生成真实梳齿——A 留偶数格凸齿、B 留奇数格凸齿、对方留槽，装好后互补填满，**正视投影逐格 0 差**。

**② 覆盖 vs 件数是两难。** 深模型如果强求压平合并，就会丢壳格（早期版本左侧板缺面就是这么来的）。现在的取舍是覆盖优先：六面 100% 有件、互锁图全连通、装入路径整数扫掠不穿模，代价是件数变多（示例 45–60 件）。

**③ 顺序是算出来的，不是排出来的。** 从装配体出发，反复找「当前能沿法向或轴向无碰撞抽出」的零件并移除，直到拆空；把移除序列倒过来就是装配序列。抽不出来的零件说明设计违规，直接报错，而不是给一份拼不完的图纸。

**④ 色号必须能买到豆。** 全部量化都只引用项目色号表（默认从 MARD 291 色色卡数字化，色值经 OCR + 像素双校验），按 ΔE00 合并近色并保护小面积特征（眼睛、发夹），一个摆豆格只对应一个色号。

## 快速开始

### A. 作为 DSH 插件（推荐）

```bash
DSH="/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
"$DSH" plugin --profile desktop add "link:$PWD"   # 安装
"$DSH" plugin --profile desktop remove dsh-beadvoxel-workbench  # 卸载
```

刷新 DSH 窗口后，侧栏出现 **🧩 立体拼豆工作台**；Host 半侧会自动拉起本地服务（已在运行则复用）。

### B. 直接跑本地服务

```bash
cd beadvoxel-workbench
python3 server/main.py            # 需 Pillow + numpy；端口默认 8892
# 浏览器打开 http://127.0.0.1:8892/
```

> 服务只监听 `127.0.0.1`，全部数据落在本机 `data/projects/`，不联网、不上传。

**环境**：Python 3.10+（Pillow + numpy）、Node ≥ 20（仅插件 Host 半侧）、支持 WebGL 的浏览器。建模软件可选：Vengi voxconvert（.vox 读写校验）、Blender 4.5（可选渲染后端），未安装会自动降级到内置 Pillow 渲染。

## 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 服务端 | Python 标准库 HTTP + Pillow/numpy | 零框架依赖，`server/pipeline/` 下 14 个模块负责建模/拆件/排版/渲染 |
| 前端 | 原生 ES module + Three.js | 无打包器，`web/` 直接静态托管；3D 视口可旋转/缩放/点选零件 |
| 插件 | DSH 插件（Cordis patch） | `lib/index.js` 探测 Python、拉起并守护本地服务 |
| 连接器 | Vengi · Blender | 真实安装、真实调用，失败自动降级；证据在 `tools/evidence/` |
| 色号 | MARD 291 | 291/291 色号，A1…ZG8，色值与会印刷 HEX 交叉校验 |

## 目录结构

```
beadvoxel-workbench/
├── lib/                  # DSH 插件 Host / Web 半侧
├── server/
│   ├── main.py           # 本地 HTTP 服务：项目、调度、静态、连接器
│   ├── pipeline/         # 六步流水线（建模/拆件/爆炸/顺序/排版/总图/渲染）
│   └── palettes/         # MARD 291 色号表
├── web/                  # 工作台 SPA（原生 ES module + vendor/three.js）
├── tools/                # Vengi / Blender 连接器与实测证据
├── scripts/              # 各层自测 + acceptance.py 端到端验收
├── docs/                 # 算法、连接器、色号、交接文档与截图
└── CONTRACT.md           # 接口与数据契约（并行开发的唯一依据）
```

## 验收

```bash
python3 scripts/verify_palette.py --all     # 色号表 291 条，与色卡像素 ΔE≈0
python3 scripts/test_step1.py               # 步骤① 1109/1109
python3 scripts/test_decompose.py           # 拆件 148/148
python3 scripts/acceptance.py --three-view --multi-view   # 端到端 112/112
python3 tools/smoke_connectors.py           # Vengi / Blender 19/19
node scripts/test_web.mjs                   # 前端 74/74
```

数据不自证：拆件后的颗数、色号用量、纸幅全部由最终矩阵重算，`legend.json` 里的 `checks` 会如实标注哪些项**尚未实物试熨验证**。

## 已知边界（如实）

- 单图模式背面/厚度由程序推定；要真实厚度请补右视/俯视，走三视图交集。
- 三视图要求三张图**同画布、同尺度**导出；分别裁切的图会偏移并回退单图（有 warning）。
- 三视图交集只保留正面颜色，侧/背面可见面沿用正面投影色（形状正确、侧面色近似）。
- 拆件方案的结构强度（紧度、抗拔、熨烫扩边）需实物试熨；图纸为数字样稿，打印前请用校准尺核对纸幅与豆板格距。
- 连接器只在 macOS arm64 实测；Windows / Linux 未验证。
- 单项目建议 ≤ 48 格；服务只监听本机，多用户/公网部署不在范围内。

## 文档

| 文档 | 内容 |
| --- | --- |
| [`CONTRACT.md`](CONTRACT.md) | 接口与数据结构契约（模块并行开发依据） |
| [`docs/HANDBOOK.md`](docs/HANDBOOK.md) | 完整使用手册：参数、算法细节、示例实测数据 |
| [`docs/step1-algorithm.md`](docs/step1-algorithm.md) · [`docs/steps234-algorithm.md`](docs/steps234-algorithm.md) | 体素建模 / 拆件 / 排版算法 |
| [`docs/CONNECTORS.md`](docs/CONNECTORS.md) | Vengi、Blender 安装与实测证据 |
| [`docs/palette-notes.md`](docs/palette-notes.md) | MARD 291 色号数字化过程 |

## English

**BeadVoxel** turns one character illustration into a buildable 3D perler-bead project. It builds an integer-voxel model, decomposes it into single-plane interlocking parts (no glue), computes a physically valid assembly order by reverse disassembly, and renders a print-ready one-page pattern sheet with color legend and calibration ruler. Python + Three.js, runs fully local.

<!-- 示例图均来自本项目真实产物：示例 A「粉发角色」(docs/showcase/05,06)、示例 B「体素小人」(docs/showcase/07)、示例 C「AI 六视图」(docs/showcase/01–04) -->
