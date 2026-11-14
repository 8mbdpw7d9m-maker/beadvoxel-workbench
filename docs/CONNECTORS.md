# 连接器说明：Vengi voxconvert + Blender headless

> 面向 DSH 插件工作台「角色原画 → 立体拼豆图纸」的本地建模/渲染连接器。
> **全部为免费本地软件，无需登录、运行时无需联网**：
> Vengi 为 MIT 许可的开源项目（本机装 0.6.0），Blender 为免费开源的 GPL-2.0-or-later（本机装 4.5.9 LTS），
> MagicaVoxel 为免费软件（仅作人工审形/交换端，可选，不需要账号）。
>
> 本文件所有版本号、sha256、命令输出、耗时、失败项均为 **2026-11-14 19:21–19:33（Asia/Shanghai）在本机 macOS arm64（Darwin 25.6.0）实测记录**，
> 不是推测。证据文件见 [§7 证据索引](#7-证据索引)，原始数据见 `tools/evidence/`。

| 连接器 | 状态 | 版本 | 安装位置 | 实测 |
|---|---|---|---|---|
| Vengi `vengi-voxconvert` | ✅ 已安装可用 | 0.6.0.0（git e8d0947，2026-09-19） | `tools/vengi/voxconvert/vengi-voxconvert.app/Contents/MacOS/vengi-voxconvert` | `.vox` 生成/读回/转 obj/gltf/qb/ply/stl/fbx，Lua 脚本生成，往返校验通过 |
| Blender | ✅ 已安装可用 | 4.5.9 LTS（build 2026-04-21, hash 8bf95cbd38d1） | `tools/blender/Blender.app/Contents/MacOS/Blender` | 后台渲染 5 视图（front/right/top/iso/exploded）通过，EEVEE/Workbench/Cycles 三种引擎均实测 |

一键自检（约 10–13 秒，取决于机器负载）：

```bash
python3 tools/smoke_connectors.py          # 28 项检查全部 PASS，退出码 0（含 v2 拆件 9 项）
cat tools/evidence/sample_8x6x4/smoke_report.json
```

工作台侧一行调用：

```python
import sys; sys.path.insert(0, "tools"); from connectors import vengi, blender
vengi.probe(); blender.probe()   # -> {"found": True, "version": ..., ...}
```

---

## 1. 安装/复现

两个安装脚本都在 `tools/` 下，幂等、只写工作区、不需要 sudo：

```bash
# Vengi：官方 GitHub Release 的 macOS arm64 资产（约 4.1 MB），解压到 tools/vengi/
bash tools/install_vengi.sh 0.6.0

# Blender：官方 download.blender.org 的 macOS arm64 dmg（约 294 MB），挂载到工作区内再复制 .app（约 0.8 GB）
bash tools/install_blender.sh 4.5.9 macos-arm64

# 两个都装好后一键自检
python3 tools/smoke_connectors.py
```

下载缓存落在 `.cache/downloads/`（已在根 `.gitignore` 忽略），安装产物 `tools/vengi/`、`tools/blender/Blender.app/`
在 `tools/.gitignore` 中忽略（可由脚本重建），连接器源码 `tools/connectors/*.py`、`tools/blender/render_views.py` 入库。

### 实际安装日志（摘要，完整见 `tools/evidence/cli/install_*.log`）

```
[install_vengi] version=0.6.0
[install_vengi] url=https://github.com/vengi-voxel/vengi/releases/download/v0.6.0/mac-voxconvert.zip
[install_vengi] sha256: 895b1abe57f8fb9bd2125778c4eb3c38068e0d1905e14aba7803e6d1336d83c0
[install_vengi] verify: voxconvert 0.6.0.0
[install_vengi] done.

[install_blender] url=https://download.blender.org/release/Blender4.5/blender-4.5.9-macos-arm64.dmg
[install_blender] sha256: e3a3d7aac381fb4e4d05197f99cd8899484d7e8bc4497c134066e6733f372238
[install_blender] sha256 与官方清单一致: e3a3d7aac381fb4e4d05197f99cd8899484d7e8bc4497c134066e6733f372238
[install_blender] copying .cache/blender-mnt/Blender.app -> tools/blender/
[install_blender] verify:
Blender 4.5.9 LTS (hash 8bf95cbd38d1 built 2026-04-21 01:30:46)
```

---

## 2. Vengi（主建模后端）

### 2.1 来源 / 版本 / 校验

| 项 | 值 |
|---|---|
| 项目 | https://github.com/vengi-voxel/vengi （free and open source voxel art tools） |
| 许可 | MIT（仓库 tag v0.6.0 的 `LICENSE` 首行 "The MIT License (MIT)"，Copyright (c) 2023 Martin Gerhardy） |
| Release | https://github.com/vengi-voxel/vengi/releases/tag/v0.6.0 ，发布于 2026-09-19T05:21:42Z |
| 下载资产 | https://github.com/vengi-voxel/vengi/releases/download/v0.6.0/mac-voxconvert.zip （4,289,575 B） |
| 资产 sha256 | `895b1abe57f8fb9bd2125778c4eb3c38068e0d1905e14aba7803e6d1336d83c0` |
| 解压后二进制 | `tools/vengi/voxconvert/vengi-voxconvert.app/Contents/MacOS/vengi-voxconvert`（7,006,320 B，Mach-O 64-bit arm64） |
| 二进制 sha256 | `fa360c838b19d7812ab3b76eb852d202b7b5a24ef8ccf4db7fd5a0ebc2674908` |
| `--version` 输出 | `voxconvert 0.6.0.0` / `Git commit e8d0947 - Sat Sep 19 07:20:18 2026 +0200` |
| 自带 Lua 脚本 | `.app/Contents/Resources/scripts/` 下 76 个 `.lua`（另 `modules/` 依赖目录） |
| 附带资产 | release zip 内还含 `io_vengi_voxconvert.zip`：vengi 官方 **Blender 扩展**（id `io_vengi_voxconvert` v1.0.0，MIT，blender_version_min 4.2.0，用于 Blender 内直接导入/导出 .vox）。本任务未安装它（渲染走 model.json，不需要）；需要时可在 Blender Preferences → Extensions 里从磁盘安装。 |

### 2.2 实测 CLI 能力（真实命令）

所有命令都直接跑二进制；vengi 的日志写在 **stderr**（带 ANSI 颜色与时间戳），下面是从真实输出里摘的。

#### 版本与格式清单

```bash
VC=tools/vengi/voxconvert/vengi-voxconvert.app/Contents/MacOS/vengi-voxconvert
$VC --version                          # -> voxconvert 0.6.0.0
$VC --print-formats                    # -> JSON：voxels 68 种格式 / images 12 种 / palettes 13 种
$VC --print-lua-api                    # -> JSON：25 个 g_* 全局 + volume/region/node/palette 等类文档
$VC --print-scripts                    # -> {"scripts":[]}  ← 见 §2.6 失败项
$VC --help                             # -> 参数表（--input/--output/--script/--json/--resize/--force ...）
```

`--print-formats` 给出 **68 种体素格式**，其中 **37 种可保存**（共 44 个可保存扩展名）。与工作台相关的主要格式：

| 方向 | 格式（扩展名） | 实测 |
|---|---|---|
| 读/写 | MagicaVoxel `.vox`（v150，save=true） | ✅ 读写解码一致 |
| 读/写 | Qubicle Binary `.qb`、Qubicle Binary Tree `.qbt`、Vengi `.vengi`、Blockbench `.bbmodel`、BinVox、Goxel、`.schematic`、`.ply`、`.obj`、`.gltf/.glb/.vrm`、`.stl`、`.fbx`、`.3ds`（读）、`.ldr/.lxf`（读） | ✅ 转换见 §2.3 |
| 图像 | PNG/JPEG/TGA/... （`.png` 体素导出是"每层切片"，见 §2.6） | ⚠️ 非单张预览 |

#### 转换矩阵实测（源：8×6×4 / 72 体素 / 3 色 `model_lua.vox`）

命令统一为 `$VC --force --input model_lua.vox --output model.<ext>`，完整输出见
`tools/evidence/cli/format_matrix.txt`，产物在 `tools/evidence/sample_8x6x4/vengi/formats/`：

| 输出 | 结果 | 大小 | 备注 |
|---|---|---|---|
| `.vox` | ✅ | 24,010 B | 同格式另存；会顺带写 `<name>_palette.png`（256×1 调色板图） |
| `.qb` | ✅ | 533 B | 再 `.qb → .vox` 回读：size 8×6×4、72 体素、完全一致 |
| `.qbt` | ✅ | 1,214 B | |
| `.vengi` | ✅ | 1,984 B | vengi 自有格式 |
| `.obj` | ✅ | 24,705 B | 附带 `.mtl`（58 KB）与调色板 png |
| `.gltf` | ✅ | 76,254 B | + `.bin`（13,632 B），JSON 可解析：1 mesh / 1 node |
| `.glb` | ✅ | 89,888 B | |
| `.ply` | ✅ | 19,450 B | |
| `.stl` | ✅ | 7,184 B | |
| `.fbx` | ✅ | 17,712 B | |
| `.png` | ⚠️ | 每层 4 张小图 | 命名 `model-<UUID>-<i>.png`，尺寸 8×6（W×H），不是一张斜视图 |

#### 读回校验（voxconvert 自己读 `.vox`）

```bash
$VC --json all --input model_lua.vox
```

真实输出（节选，完整 `tools/evidence/cli/vengi_readback_model_lua.json`）：

```json
{"root": {"children": [{"name": "Script generated", "type": "Model",
  "volume": {"region": {"mins": "0:0:0", "maxs": "7:5:3", "size": "8:6:4"}, "voxels": 72},
  "mesh": {"vertices": 284, "indices": 426}}],
 "stats": {"voxel_count": 72, "vertex_count": 284, "index_count": 426}}}
```

注意：`--json` 里的 `size` 是 **vengi 内部 Y-up 坐标** `(x, y=up, z=back) = 8:6:4`，
对应工作台契约 `[w,h,d] = [8,6,4]`（见 §2.4 映射）；`.vox` 文件头的 `SIZE` 则是 Z-up 的 `(8,4,6)`。

#### Lua 脚本生成体素：**支持** ✅

- 机制：`$VC --force --script <file.lua> --output out.vox`
- 无 `--input` 时 vengi 会创建一个**默认 64×64×64 空体积**作为脚本上下文（实测 `region:width()=64`），
  脚本里用 `volume:resize(dx,dy,dz)` 改到精确尺寸，再逐格 `volume:setVoxel(x,y,z,colorIndex)`。
- 调色板：`node:palette():setColor(index, r, g, b, a)`；`index` 从 1 开始（0 保留给空气）。
- 内置脚本需要**绝对路径**调用（`--print-scripts` 为空，见失败项）；本项目自己生成脚本，不依赖内置脚本。
- 复现命令（连接器内部生成同样的脚本）：

```bash
$VC --force --script tools/evidence/sample_8x6x4/vengi/gen_bead_model.lua \
    --output tools/evidence/sample_8x6x4/vengi/model_lua.vox
# stderr: Execute script ...; Saved file for format 'MagicaVoxel'; Wrote output file ...
```

> 连接器生成的脚本：`resize(W-64, H-64, D-64)` → `palette:setColor` → 逐格 `setVoxel((W-1)-x, z, y, p+1)`。
> 这套坐标映射是**实测**出来的，见 §2.4。

### 2.3 连接器 API：`tools/connectors/vengi.py`

纯标准库（`subprocess/json/struct`），`sys.path.insert(0, "tools")` 后可直接 import。所有函数失败都返回结构化错误，不 raise。

| 函数 | 返回（契约 §5） | 说明 |
|---|---|---|
| `probe(force=False)` | `{found, path, version, formats[...], script_support, formats_count, lua, error}` | 真跑一次 2×1×1 的 Lua 生成来判定 `script_support`（不是只看帮助文本）；结果进程内缓存 |
| `validate_vox(vox_path, use_voxconvert=True)` | `{ok, size:[w,h,d], voxels, bbox, palette_colors, palette_slots_nonempty, backend, voxconvert:{...}, error}` | 标准库精确解析 `.vox` + `voxconvert --json all` 独立读回交叉验证；`palette_colors` = **体素实际用到的 colorIndex 去重数**（纯黑 `#000000` 正常计入）；`palette_slots_nonempty` 仅作参考 |
| `convert(src, dst, extra_args=None)` | `{ok, out, bytes, files, error}` | 调 voxconvert 转格式（自动加 `--force`）；`vox→obj/gltf` 等 |
| `write_vox(model, out_path)` | `{ok, out, method:"python-stdlib", voxels, size}` | 纯 Python 写标准 MagicaVoxel v150（确定性、不依赖外部程序） |
| `generate_vox(model, out_path, prefer_lua=True)` | `{ok, out, method:"lua"|"python-stdlib", verified, warnings}` | 优先用 vengi Lua 生成并**逐格比对**；失败/校验不过自动回退 Python 写入 |
| `readback_scene(vox_path)` | `{ok, size, voxels, mesh, model_name, raw}` | 用 voxconvert 读回场景 JSON |
| `roundtrip(vox_path, work_dir)` | `{ok, conversions:[...], back_to_vox:{...}, warnings}` | `.vox→obj/gltf→.vox` 往返并如实记录尺寸变化 |

实测返回（8×6×4 样例，原样摘录）：

```python
vengi.probe()
# {"found": True, "path": ".../tools/vengi/.../vengi-voxconvert", "version": "0.6.0.0",
#  "formats": ["vengi","qb","ben.json","ben","vox","qbt", ...], "formats_count": 68,
#  "script_support": True, "lua": {"api_globals": 25, "has_volume": True, ...}, "error": None}

vengi.validate_vox("tools/evidence/sample_8x6x4/vengi/model_lua.vox")
# {"ok": True, "size": [8, 6, 4], "voxels": 72,
#  "bbox": {"min": [0,0,0], "max": [7,3,5], "size": [8,4,6]}, "palette_colors": 3,
#  "backend": "python-stdlib+voxconvert-readback",
#  "voxconvert": {"ok": True, "size": [8,6,4], "voxels": 72}}

vengi.convert(".../model_lua.vox", ".../model.obj")
# {"ok": True, "out": ".../model.obj", "bytes": 24705, "files": [".../model.obj", ".../model.mtl"]}
```

> 小坑（已修复 + 回归检查）：`palette_colors` 的统计口径经过两次修正——
> ① 早先按 RGB 非零统计，会把纯黑 `#000000`（RGBA 槽 `(0,0,0,255)`）误当成空槽少数 1（voxel-builder 报的 bug）；
> ② 改成"RGBA alpha≠0 槽数"后又发现 **vengi 自己保存的 `.vox` 会带完整 256 槽默认调色板**（alpha 全 255），会多计；
> 最终口径 = **体素实际用到的 colorIndex 去重数**（同时给出 `palette_slots_nonempty` 仅供参考）。
> 实测：voxel-builder 三视图 fixture（`data/fixtures/step1-demo-threeview`，2924 体素 / 6 色含 H7=#000000）
> `palette_colors=6`（修复前是 5）；vengi 生成的 3 色样例 `=3`；纯黑+纯白 2 色回归样例 `=2`。
> smoke 新增 `vengi.black_palette_count` 回归项；当前 smoke **28/28 全绿**（含 v2 拆件支持检查）。

### 2.4 坐标系 / 调色板映射（实测推导）

工作台契约：X 右、Y 前脸→后脑、Z 上，整数格 `0≤x<W, 0≤y<D, 0≤z<H`，`.vox` 的 `SIZE=(W,D,H)`（Z-up）。

vengi 内部坐标是 **Y-up**（`--resize x(right) y(up) z(back)` 也印证）。实测对照实验（W=8 的脚本里写 6 个已知点）：

| vengi 脚本写入 `setVoxel(x,y,z,color)` | 落盘 `.vox` 的 `(x,y,z,color)` |
|---|---|
| `(1,0,0,1)` | `(6,0,0,1)` |
| `(7,0,0,2)` | `(0,0,0,2)` |
| `(0,1,0,3)` | `(7,0,1,3)` |
| `(0,5,0,4)` | `(7,0,5,4)` |
| `(0,0,1,5)` | `(7,1,0,5)` |
| `(0,0,3,6)` | `(7,3,0,6)` |

结论（W = 模型宽）：

```
x_vengi = (W-1) - x
y_vengi = z
z_vengi = y
colorIndex_vengi = p + 1            # 契约 palette 下标 p 从 0 起；vengi 色号从 1 起
.vox RGBA 槽 i ↔ 色号 i+1 ↔ 契约 palette[i]
```

所以连接器写 Lua 时按上式反推，生成的 `.vox` 与契约模型**逐格一致**——smoke 里用另一条纯 Python 写入路径
做对照，两路生成的 72 个体素 `(x,y,z,colorIndex)` 完全相同（`vengi.lua_equals_python: True`）。

### 2.5 8×6×4 往返校验（交付要求 3）

样例为自造体素件（`tools/tests/make_test_fixtures.py`，不是 pipeline 产物）：宽 8 × 高 6 × 深 4，
72 个体素、3 个 MARD 色号（E12/F11/E01）、含 3 条沿 Y 的贯穿孔、保留 x=0/7 空边
（专门验证 `.vox SIZE` 不会被裁剪丢失：bbox 只有 6×4×6，但文件头仍是 8×6×4）。

实测链路（一条命令可复现：`python3 tools/smoke_connectors.py`）：

1. **生成** `vengi/model_lua.vox`：vengi `--script` + Lua `setVoxel`，method=`lua`，写入 72 体素；
2. **读回校验** `vengi.validate_vox`：`size=[8,6,4] voxels=72`，同时 `voxconvert --json all` 独立读回
   `volume.size="8:6:4" voxels=72`；
3. **转 obj**：`vengi.convert(model.vox → model.obj)` ✅ 24,709 B（+ `.mtl`）；
4. **转 gltf**：✅ 76,258 B，1 mesh / 1 node（+ `.bin`）；
5. **再转一次（回读）**：`.obj → roundtrip_back.vox` ✅ 72 体素；`.gltf → from_gltf.vox` ✅ 72 体素
   （注意：mesh→vox 重新体素化后文件头尺寸会 8×6×4 → 9×7×5，体素数不变，见 §2.6）；
6. **交叉对照**：纯 Python 写出的 `model_py.vox` 与 Lua 生成文件逐格相同；`.qb → .vox` 回读 size/体素完全一致。

证据文件：

- `tools/evidence/sample_8x6x4/vengi/model_lua.vox`（vengi Lua 生成，23,988 B）
- `tools/evidence/sample_8x6x4/vengi/model_py.vox`（Python 标准库生成，1,384 B）
- `tools/evidence/sample_8x6x4/vengi/roundtrip/roundtrip.obj|.mtl|.gltf|.bin|roundtrip_back.vox`
- `tools/evidence/sample_8x6x4/vengi/formats/`（§2.3 转换矩阵全部产物 + from_qb.vox/from_gltf.vox）
- `tools/evidence/cli/vengi_readback_model_lua.json`（voxconvert 读回原始 JSON）
- `tools/evidence/sample_8x6x4/smoke_report.json`、`smoke.log`（28 项检查原始结果）

### 2.6 Vengi 失败项 / 限制（如实记录）

1. **沙箱下 home 目录初始化失败（不影响能力）**：vengi 启动时会 `Failed to mkdir ~/Library/Application Support/vengi`
   （DSH workspace-write 沙箱不允许写工作区外），stderr 每次都会刷 4 行错误。实测 `--version`/转换/脚本/渲染全部正常，
   连接器已把这几行识别为"环境噪音"过滤，不当成失败。副作用是配置文件不持久化。
2. **`--print-scripts` 返回空**：因为脚本搜索路径在 homepath 下，而 homepath 初始化失败。`.app` 内 76 个内置 Lua
   仍可用**绝对路径** `--script <abs>.lua` 运行；本项目不用内置脚本（自己生成）。
3. **默认拒绝覆盖输出**：输出文件已存在时报 `ERROR: Given output file '...' already exists`，退出码 1；
   连接器统一加 `--force`。
4. **相对路径有坑**：`--input` 相对路径会先按 `.app/Contents/Resources/` 解析（实测报错信息即如此），
   `--script` + `--output` 又受 cwd 影响；连接器一律传**绝对路径**、`--script` 的 cwd 放临时目录。
5. **Lua 运行时错误不一定非零退出**：脚本里访问 nil 全局变量时，vengi 仍写出了一个体积并 `exit 0`
   （实测 `tools/evidence/cli/failure_modes.txt` 案例 3）。因此连接器**不信任退出码**：
   `generate_vox` 会重新解析 `.vox` 并逐格比对模型，不一致就回退 Python 写入。
6. **obj/gltf → .vox 重新体素化会扩大 1 格**：8×6×4 的源转成 model.obj 再转回 `.vox` 得到 9×7×5 / 72 体素
   （体素数保持，尺寸每轴 +1）。这只用于"读回校验"链路；**生产写 `.vox` 走 Lua 或 Python 直写，不经过 mesh 往返**。
7. **`.png` 体素导出不是等轴预览**：voxconvert 的 `png` 目标把模型按深度层导出成多个 `W×H` 切片
   （`model-<UUID>-0.png ...`）外加 `*_palette.png`（256×1）。工作台的预览图请用 Blender 渲染或 Pillow 内置渲染器。
8. **写 `.vox` 时 vengi 会额外生成 `*_palette.png`**；`.obj` 会额外生成 `.mtl` 和带随机后缀的调色板 png。转换目录因此会多出伴随文件。
9. 只验证了 **macOS arm64** 资产（`mac-voxconvert.zip`）；Windows/Linux 资产存在但未在本机验证。
10. 未使用 VoxEdit MCP（需要运行中的编辑器与已启用服务，工作台不需要）；未测试 OSM 下载类功能（需要联网，工作台不使用）。

---

## 3. Blender（可选渲染器）

### 3.1 来源 / 版本 / 校验

| 项 | 值 |
|---|---|
| 官网 | https://www.blender.org/ ／ 下载站 https://download.blender.org/release/ |
| 许可 | GPL-2.0-or-later（免费开源，需要时无需登录） |
| 版本 | 4.5.9 LTS，build date 2026-04-21，hash `8bf95cbd38d1`（4.5 系列最新 LTS） |
| 下载资产 | https://download.blender.org/release/Blender4.5/blender-4.5.9-macos-arm64.dmg （308,250,229 B） |
| dmg sha256 | `e3a3d7aac381fb4e4d05197f99cd8899484d7e8bc4497c134066e6733f372238` |
| 官方校验清单 | https://download.blender.org/release/Blender4.5/blender-4.5.9.sha256 → **与本地 sha256 一致** ✅ |
| 安装位置 | `tools/blender/Blender.app`（`ditto` 复制，约 0.8 GB；`xattr -dr com.apple.quarantine` + ad-hoc 签名） |
| 二进制 | `tools/blender/Blender.app/Contents/MacOS/Blender`（174,645,472 B，Mach-O 64-bit arm64，sha256 `2a6bfc6b4a729b7ca4e78ddd57437511656da01a33c691c14f47d64196a04d1e`） |
| `-b --version` 输出 | `Blender 4.5.9 LTS (hash 8bf95cbd38d1 built 2026-04-21 01:30:46)` |

安装方式（`tools/install_blender.sh`）：`hdiutil attach -nobrowse -readonly -mountpoint .cache/blender-mnt`（挂载点放在**工作区内**，
规避沙箱不允许写 `/Volumes` 的限制）→ `ditto` 复制 `Blender.app` → 去 quarantine → ad-hoc codesign → `-b --version` 验证。

### 3.2 渲染脚本：`tools/blender/render_views.py`

由 `tools/connectors/blender.py` 以后台方式调用（也可手动执行）。几何逻辑在同目录
`tools/blender/part_geometry.py`（纯标准库，被渲染脚本与单测共用；v2 支持见 §3.4）：

```bash
tools/blender/Blender.app/Contents/MacOS/Blender -b --factory-startup --python-exit-code 1 \
  --python tools/blender/render_views.py -- \
  --model <project>/step1/model.json \
  --parts <project>/step2/parts.json \
  --out <project>/step4/views \
  --engine EEVEE --views front,right,top,iso,exploded
```

**输入契约**（与 `CONTRACT.md` §3.4/§3.5/§3.6 一致，均为流水线产物）：

- `model.json`：`size{w,h,d}`、`palette[{code,hex}]`、`voxels[[x,y,z,p]]`（p 为 palette 下标，0 起）
- `parts.json`：`parts[{id, plane(XZ|YZ|XY|YROD), layer, cols, rows, grid[[p|-1]], localPalette[{code,hex,symbol,count,p}], origin[x,y,z]}]`
  - **`grid` 的数值 `p` 是 `model.json` 的 `palette` 全局下标**（0 起，`-1`=空格/孔位）；
  - `localPalette` 只是该件用到的颜色**图例**（`symbol`/`count`，`p` 字段回指全局下标），不是 grid 的索引表；
  - 渲染器按 `model.palette[p]` 取色，并用 `model.voxels` 的装配态逐格对照校验（结果写 `render_report.json`
    的 `parts_color_mapping`）。若遇到旧式「localPalette 下标」数据（`p` 超出 model palette 范围）会自动回退
    并在 warnings 记录；再越界则用品红兜底色块 + warning 提示契约不符。
  - 实测依据：`server/pipeline/parts_build.attach_palette` 与 `server/pipeline/sheet_common.grid_cells_world` / `_draw_grid`。
- `exploded.json`（可选，与 parts.json 同目录）：`parts[{id, offset:[dx,dy,dz]}]` —— 爆炸图**显示位移**来源

**渲染保证**：

- 坐标直接采用契约世界坐标（X 右 / Y 前→后 / Z 上），每格 `1×1×1`，格心 `(x+0.5,y+0.5,z+0.5)`；
  **整数格、无缩放、无平滑、无倒角**（`polygon.use_smooth=False`，内部面剔除，不生成 scale 变换）。
- 正交相机；透明背景 PNG（RGBA）；`view_transform='Standard'`，颜色按 palette hex 直出（不经过 Filmic/AgX 糊色）。
- 材质为 Emission 纯色（每个 palette 颜色一个材质），**无渐变、无高光/阴影**；同一模型所有视图用同一 `--ppv`（默认 36 像素/格），
  方便总图排版时三视图格尺度一致。
- 视图与相机方向：`front` 沿 +Y 看（相机在 -Y）、`right` 沿 -X 看（相机在 +X）、`top` 沿 -Z 看（相机在上方）、
  `iso` 右前上方等轴、`exploded` 右前偏右方向以便看到沿 -Y 的分离。
- 爆炸图：优先使用 `exploded.json` 的逐件 `offset`（显示位移，几何数据不变）；没有该文件时按 `parts.layer` 沿 -Y 等距
  `gap=2` 格平移（最前层平移最多）；YROD 销件默认不位移。
- 输出：`{out}/front.png, right.png, top.png, iso.png, exploded.png` + `{out}/render_report.json`。

parts → 世界格 的映射（按 `CONTRACT.md` §2 实现，`grid[0][0]` 为 `origin`）：

| plane | 列方向 | 行方向 | 说明 |
|---|---|---|---|
| `XZ`（法向 Y） | +X | -Z（row 0 = 最上一行） | 每层板片，y 由 `origin[1]`/layer 决定 |
| `YZ`（法向 X） | +Y | -Z | 侧片 |
| `XY`（法向 Z） | +X | +Y | 顶/底片 |
| `YROD`（沿 Y 的棒） | +Y | 1 行 | 销件，`origin` 为首格 |

> ✅ **四种 plane 全部已实现并按 CONTRACT §3.5a 公式自测**（`tools/tests/test_v2_part_geometry.py` 的
> `v2.plane_mapping` 逐条断言）；`XZ`/`YROD` 另用真实流水线 parts.json 逐格对照 `model.json` 验证。
> v2 盒式壳体拆件（XZ/YZ/XY 面板 + 贯穿锁条 + 三维爆炸位移）的专项支持见 §3.4。
>
> - **v2 锁条的表示**：CONTRACT §3.5a 只定义 4 种 plane，沿 X/Y/Z 的贯穿锁条用 XZ/YZ/XY 平面的 1 格厚窄条表达
>   （不引入 XROD/ZROD）；若数据里出现未知 plane，连接器**显式报错**（不静默画错位）。
> - **爆炸 offset 语义**：`exploded.json.parts[].offset` 是**三维向量**，渲染时 x/y/z 三轴全部应用到显示坐标
>   （几何数据不变）；缺 `exploded.json` 时按各件平面法向生成确定性回退位移（成对面板朝外分离、tie 拉更远）。

### 3.3 实测渲染结果（8×6×4 样例，72 体素，176 个外表面）

引擎：`--engine EEVEE`（实际引擎 id `BLENDER_EEVEE_NEXT`）；总墙钟耗时 **约 5.3–7.1 s**（同一 Blender 进程渲染 5 个视图，
机器负载不同会有波动；第一帧含 EEVEE shader 编译约 4.5–4.8 s，后续每帧仅约 45 ms）。

| 视图 | PNG 尺寸 | 路径（相对工作区） |
|---|---|---|
| front | 331×259 | `tools/evidence/sample_8x6x4/render/front.png` |
| right | 187×259 | `tools/evidence/sample_8x6x4/render/right.png` |
| top | 331×187 | `tools/evidence/sample_8x6x4/render/top.png` |
| iso | 298×321 | `tools/evidence/sample_8x6x4/render/iso.png` |
| exploded | 453×334 | `tools/evidence/sample_8x6x4/render/exploded.png` |

![正视图](../tools/evidence/sample_8x6x4/render/front.png)
![右视图](../tools/evidence/sample_8x6x4/render/right.png)
![俯视图](../tools/evidence/sample_8x6x4/render/top.png)
![等轴图](../tools/evidence/sample_8x6x4/render/iso.png)
![爆炸图](../tools/evidence/sample_8x6x4/render/exploded.png)

> 图像说明：样例是自造的 8×6×4「小人」件——正面红色双眼、右下角红色异色豆、后层左上角蓝色豆、
> 3 条沿 Y 贯穿孔；爆炸图可见前层板片沿 -Y 拉开（蓝色豆留在后层）。所有视图透明背景，格线由几何背面自然形成。

三种渲染引擎均实测可用（同一 Blender，后台模式，无需 GUI）：

| engine | 实测 | 备注 |
|---|---|---|
| `EEVEE`（默认） | ✅ `engine_used=BLENDER_EEVEE_NEXT`，5 视图 5,263–7,045 ms | 首帧 shader 编译约 4.5–4.8 s |
| `WORKBENCH` | ✅ 2 视图 3,606–4,394 ms（flat + MATERIAL 颜色） | 更轻量，颜色同样按 palette |
| `CYCLES` | ✅ 1 视图 682 ms（16 samples, CPU） | 本机可用但更慢，非默认 |

### 3.4 v2 盒式壳体拆件支持（XZ/YZ/XY 面板 + 三维爆炸位移，task-11）

CONTRACT §3.5a 把步骤2改为「盒式壳体拆件」：件是 XZ/YZ/XY 平面面板 + 沿 X/Y/Z 的贯穿锁条（用平面窄条表达），
`exploded.json` 的 offset 变成三维方向。Blender 连接器的适配（2026-11-14 22:31–22:35 实测）：

**代码改动**

1. 把 parts→world / 颜色解析 / 爆炸位移从 `render_views.py` 抽到 **`tools/blender/part_geometry.py`**
   （纯标准库、不依赖 bpy）：Blender 子进程与普通 Python 单测共用**同一份坐标映射**，避免两套实现漂移。
2. `render_views.py` 改为 import 该模块；`render_report.json` 新增 `parts_planes`、`exploded_offsets`
   （每件三维 offset）、`exploded_offset_axes`（实际用到的轴）、`supported_planes`。
3. 四种 plane 严格按契约：`XZ world=(ox+col,oy,oz-row)`、`YZ world=(ox,oy+col,oz-row)`、
   `XY world=(ox+col,oy+row,oz)`、`YROD world=(ox,oy+col,oz)`；颜色仍按 `model.palette[grid值]` 全局下标解析。
4. 爆炸 offset：**x/y/z 三轴全部应用**（原先实现其实已按三维相加，本次补上报告字段与断言，防止以后退化）；
   缺 `exploded.json` 时按平面法向回退（面板朝外成对分离、`kind=="tie"` 拉得更远、`insert_dir` 可指定符号）。
5. 未知 plane（如 `XROD/ZROD`）显式 `ValueError`，渲染失败会在 `RENDER_ERROR` 里说明——不静默画错位。

**自测 fixture（v2 风格，非 step2 产物）**：`tools/tests/make_v2_fixture.py` 生成到
`tools/evidence/sample_v2_box_shell/`——10×8×6（w×h×d）盒壳、**292 体素 / 6 色**（含纯黑 `#000000` 锁条），
parts 为 **XZ×2 + YZ×2 + XY×2 面板 + 1 根 YROD 锁条**（含 v2 的 `kind/insert_dir/interlocks` 字段），
`exploded.json` offset 覆盖 **x/y/z 三轴**（前后 ±Y、左右 ±X、上下 ±Z、锁条 -Y 拉 16 格）。
fixture 自身保证 parts 覆盖 = model 体素（不重不漏、颜色一致）：`model=292, part_cells=292, dups=0,
missing=0, extra=0, color_mismatch=0`。

**自测命令与结果**

```bash
python3 tools/tests/test_v2_part_geometry.py            # 6 项纯几何断言（<0.3s，无需 Blender）
python3 tools/tests/test_v2_part_geometry.py --render   # 追加 3 项 Blender 渲染断言（约 6s）
python3 tools/smoke_connectors.py                       # 全量 28 项（含上述 v2 检查）
```

| 检查 | 结果 |
|---|---|
| `v2.plane_mapping` | ✅ 4 种 plane 公式逐条断言通过 |
| `v2.fixture_partition` | ✅ 292/292 覆盖、0 重复/缺失/多余、颜色 0 差异 |
| `v2.color_mapping` | ✅ `cells_total=292`、0 越界/0 回退/0 mismatch |
| `v2.exploded_offsets_3d` | ✅ `axes=[x,y,z]`、每格平移=offset、三轴两侧都向外扩：x (0,9)→(-9,18)、y (0,5)→(-16,14)、z (0,7)→(-9,16) |
| `v2.fallback_offsets` | ✅ 无 exploded.json 时仍三维分离、面板按法向、tie 拉更远（tie_y=9 > panel_max=6） |
| `v2.unknown_plane_error` | ✅ 未知 plane 显式报错 |
| `v2.render_views` | ✅ 5 视图严格命名（front 403×331 / right 259×331 / top 403×259 / iso 450×505 / exploded 1159×1022），EEVEE 4.6–4.9s |
| `v2.render_no_magenta` | ✅ 5 张 PNG 洋红兜底像素全 0，视图非空（exploded 不透明像素 235,683） |
| `v2.render_report` | ✅ `parts_planes={XZ:2,YZ:2,XY:2,YROD:1}`、`exploded_offset_axes=[x,y,z]`、颜色映射干净 |

![v2 fixture 爆炸图（六面板 + 锁条沿 x/y/z 三维分离）](../tools/evidence/sample_v2_box_shell/render/exploded.png)

**真实 v2 数据回归**：截至本文档更新时 sheet-builder 的 v2 `parts.json` 尚未产出（约 30 分钟后可用）；
连接器已按契约实现并自测通过，真实数据到位后会用 `tools/tests/render_project_views.py --project <pid>`
再回归一次并把结果补进本节。

### 3.5 真实项目联调实测（pipeline B 产物，22×24×4 / 601 体素 / 20 色）

用 `data/projects/p20261114-193323-0def` 的真实 `step1/model.json` + `step2/parts.json` + `step2/exploded.json`
（已复制到 `tools/evidence/real_project_22x24x4/input/`，便于脱离运行期数据复现）跑连接器：

```bash
python3 tools/tests/render_project_views.py \
  --model tools/evidence/real_project_22x24x4/input/model.json \
  --parts tools/evidence/real_project_22x24x4/input/parts.json \
  --out tools/evidence/real_project_22x24x4/views
```

结果：`ok=True`，601 体素 / 858 个外表面 / 20 色，输出命名**严格**为
`front.png right.png top.png iso.png exploded.png`（另有 `render_report.json`，无其他杂文件）。
耗时：连接器统计 **3.8–7.1 s**（两次运行：冷/热、机器负载不同），总墙钟 4.5–7.1 s。

| 视图 | PNG 尺寸 | 备注 |
|---|---|---|
| front | 835×907 | 22×24 格正视，20 色可见 |
| right | 187×907 | 4 层厚度可见 |
| top | 835×187 | 22×4 俯视 |
| iso | 654×827 | 右前上等轴 |
| exploded | 954×876 | 用 `exploded.json` 的真实 per-part offset（销 -14，板片 -6/-2/+2/+6） |

`render_report.json` 的 `parts_color_mapping`（实测）：`cells_total=601`、`fallback_parts_localpalette=[]`、
`out_of_range_cells=[]`、`vs_model_color_mismatch` 仅 `N1/N2` 各 1 格（销件换色允许差异）——说明 parts→世界格
映射与颜色映射都与流水线 B 数据一致。产物见 `tools/evidence/real_project_22x24x4/views/`。

![真实项目爆炸图（22×24×4 / 601 体素 / 20 色，用 exploded.json 真实 offset）](../tools/evidence/real_project_22x24x4/views/exploded.png)

> 这段联调曾发现并修复一个真实 bug：最初按「grid 值为 localPalette 下标」实现，真实 `parts.json` 的
> `grid` 是 model palette 全局下标，导致爆炸图出现品红兜底色块。现已按真实流水线语义实现 + 逐格对照校验，
> `CONTRACT.md` §3.5 已补明确语义。

**第二个真实项目（更复杂：5 层深）**：`data/projects/p20261114-193853-bc3e`
（27×29×**5** / **1113 体素** / 24 色 / 10 件，含 2 根 YROD 销；输入快照在
`tools/evidence/real_project_27x29x5/input/`，同样用 `tools/tests/render_project_views.py` 渲染到
`tools/evidence/real_project_27x29x5/views/`）：

- `ok=True`，5 视图命名严格；连接器耗时 **4.9 s**，1113 体素 / 1328 个外表面 / 24 色；
- PNG 尺寸：front 1015×1087、right 223×1087、top 1015×223、iso 807×992、exploded 1113×1062；
- `parts_color_mapping`：`cells_total=1113`、`fallback=0`、`out_of_range=0`、颜色不一致仅 `N1` 1 格（销件预期）；
- 与流水线产物对比（sheet-builder 的 step4 固定写 `step4/views/`）：同项目 `step4/views/`（19:46 用新进程重跑）
  `render_report.json` **含 `parts_color_mapping`**、exploded 洋红 **0**，与我独立重渲的 1113 格颜色自检一致；
  `front.png` 双方**像素级完全一致**（1,103,305 像素 0 差异 → 组装态渲染确定性良好）。
- 另有一个**历史残留目录** `step4/views_blender/`（19:39:05，**不是**流水线产物，是更早手工联调留下的旧版渲染；
  `render_views.py` 修复落地 mtime 为 19:39:35）：其 `render_report.json` 无 `parts_color_mapping`、
  exploded 有 1,138 个洋红兜底像素 —— 正好可作为"旧版特征"对照。Lead 的 8892 长驻服务在 19:47 项目
  `p20261114-194706-6732` 的 `step4/views/` 同样是新版（`parts_color_mapping` 存在、洋红 0），说明长驻进程
  已加载修复版。
- → **版本判定方法**：`step4/views/render_report.json` 是否含 `parts_color_mapping` 字段；或 `exploded.png`
  是否出现 `#FF00FF` 洋红兜底像素（新版应无）。

### 3.6 连接器 API：`tools/connectors/blender.py`

纯标准库；`render_views` 失败**不抛异常**，返回 `ok=False + error + log_tail`，供工作台降级到内置 Pillow 渲染器。

| 函数 | 返回（契约 §5） | 说明 |
|---|---|---|
| `probe(force=False)` | `{found, path, version, render_script, error}` | 跑 `Blender -b --version` 解析版本；进程内缓存 |
| `render_views(model_json, parts_json, out_dir, views=None, engine="EEVEE", ppv=36, timeout=600)` | `{ok, outputs:{view:path}, duration_ms, engine_used, voxels, faces, warnings, error, report, log_tail}` | 后台调用渲染脚本；`parts_json=None` 时自动跳过 exploded；EEVEE 失败自动降级 WORKBENCH 一次并在 `warnings` 记录 |
| `png_size(path)` | `(w, h)` 或 `None` | 标准库读 PNG IHDR，用于校验产物 |

实测返回：

```python
blender.render_views("tools/evidence/sample_8x6x4/model.json",
                     "tools/evidence/sample_8x6x4/parts.json",
                     "tools/evidence/sample_8x6x4/render",
                     views=["front","right","top","iso","exploded"], engine="EEVEE")
# {"ok": True, "outputs": {"front": ".../front.png", ...}, "duration_ms": 5477,
#  "engine_used": "BLENDER_EEVEE_NEXT", "voxels": 72, "faces": 176, "warnings": []}
```

### 3.7 Blender 失败项 / 限制（如实记录）

1. **本机未遇到安装失败**：dmg sha256 与官方清单一致；`hdiutil attach` 的 `-mountpoint` 必须在工作区内
   （`.cache/blender-mnt`），否则沙箱可能拒绝；`ditto` 后需要 `xattr -dr com.apple.quarantine`（脚本已做）。
2. **必须以 `--python-exit-code 1` 启动**：否则脚本异常时 Blender 仍返回 0。连接器已加该参数；
   实测未知 engine / 缺 model.json 都会退出码 1 且 stderr 有 traceback。
3. **首帧 EEVEE 编译开销**：单视图冷启动约 4.6 s，之后每帧 ~45 ms；一次渲染全部 5 视图总约 5.5–6 s。
   工作台 step4 建议一次调用渲染所有视图（连接器就是一次性传 `--views` 列表）。
4. **后台模式可用性依赖机器**：本机 macOS arm64（Metal）上 EEVEE/Workbench/Cycles 后台渲染均通过；
   无 GPU/无 Metal 环境是否可用未验证，工作台有 Pillow 内置渲染器兜底。
5. **parts 映射**：四种 plane 已按 CONTRACT §3.5a 公式实现并自测（§3.4）；`XZ`/`YROD` 另有真实 v1 数据验证（§3.5）。真实 v2 数据回归待做。
6. **未做动画/视频渲染**：只有静帧 PNG；任务不需要。
7. **长驻进程的模块缓存**：`tools/connectors/blender.py` / `render_views.py` 更新后，已经 import 过连接器的
   长驻 server 进程**必须重启**才会用上新版本（Python `sys.modules` 缓存 + Blender 子进程读磁盘脚本）。
   流水线路径固定是 `step4/views/`；判断当前产物是不是新版：看 `step4/views/render_report.json` 是否含
   `parts_color_mapping` 字段，以及 `exploded.png` 是否出现 `#FF00FF` 洋红兜底色块（新版应无）。
   实测对照：`step4/views_blender/`（19:39:05 历史手工联调残留，非流水线产物）exploded 有 1,138 个洋红像素、
   无 `parts_color_mapping`；修复后（19:39:35 起）流水线 `step4/views/` 与独立重渲均为洋红 0。
8. 只验证 macOS arm64 的 Blender 4.5.9 dmg；其他平台资产存在但未验证。

---

## 4. 能力矩阵（`/api/capabilities` 应显示的内容）

| 能力 | Vengi voxconvert 0.6.0.0 | Blender 4.5.9 LTS |
|---|---|---|
| 本机可用 | ✅ `found=true` | ✅ `found=true` |
| 可执行路径 | `tools/vengi/voxconvert/vengi-voxconvert.app/Contents/MacOS/vengi-voxconvert` | `tools/blender/Blender.app/Contents/MacOS/Blender` |
| 生成体素 / 写 `.vox` | ✅ `.vox`(v150) 读/写；Lua `--script` 生成；纯 Python 兜底 | —（不做体素数据落盘） |
| 读回校验 `.vox` | ✅ 自研解析 + `--json all` 读回 | — |
| 格式转换 | ✅ vox/qb/qbt/vengi/obj/gltf/glb/ply/stl/fbx/...（37 种可存格式，44 可存扩展名） | — |
| 渲染 | ⚠️ 可导出 mesh / 每层 png 切片，无等轴成品图 | ✅ 正交三视图 + 等轴 + 爆炸图（透明 PNG） |
| 脚本能力 | ✅ Lua（`--script` + `volume:setVoxel`/`node:palette`） | ✅ Python（`--python render_views.py`） |
| v2 盒式壳体拆件（XZ/YZ/XY + 三维爆炸） | —（不参与拆件渲染） | ✅ 四种 plane + x/y/z 三维 offset（§3.4，自测 9 项） |
| 免费/登录 | MIT 开源，免费，无需登录 | GPL-2.0-or-later，免费，无需登录 |
| 工作台用途 | 主建模后端 / `.vox` 生成与校验 / mesh 导出 | 可选渲染器（`settings.render_engine="blender"`），失败降级内置 |

---

## 5. 工作台集成示例

`server/main.py` 侧（示意；`tools/` 已在 `sys.path`）：

```python
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from connectors import vengi, blender

# GET /api/capabilities
caps = {
    "vengi": {k: vengi.probe()[k] for k in ("found", "path", "version")},
    "blender": {k: blender.probe()[k] for k in ("found", "path", "version")},
}

# step1 结束后（若 vengi found）：读回校验流水线写出的 step1/model.vox
check = vengi.validate_vox(project_dir / "step1" / "model.vox")
# {"ok": True, "size": [29, 26, 4], "voxels": 2067, "backend": "python-stdlib+voxconvert-readback", ...}
if not check["ok"]:
    step1["warnings"].append(f"vengi 读回校验失败: {check['error']}")
step1["stats"]["connector"] = check

# 需要额外产物时（可选）：模型 → obj/gltf（给外部 3D 工具）
vengi.convert(project_dir / "step1" / "model.vox", project_dir / "step1" / "model.gltf")

# step4（settings.render_engine == "blender" 且 blender.probe()["found"]）
render = blender.render_views(
    project_dir / "step1" / "model.json",
    project_dir / "step2" / "parts.json",
    project_dir / "step4" / "views",
    views=["front", "right", "top", "iso", "exploded"],
    engine="EEVEE",
)
if render["ok"]:
    artifacts["views"] = render["outputs"]          # {"front": ".../front.png", ...}
else:
    # 降级内置 Pillow 渲染器，并把 render["error"] 写 warnings
    step4["warnings"].append("Blender 渲染失败，降级内置渲染器: " + str(render["error"]))
```

要点：

- `probe()` 首次约 0.1 s（vengi 会真跑一次 Lua 生成自检），之后进程内缓存；`/api/capabilities` 可放心调用。
- 两个连接器的**所有失败都返回 `ok:false` + `error`**，不会把异常抛到 HTTP 层；Blender 不可用时按契约降级内置渲染器。
- 若流水线 A 自己写了 `model.vox`（纯 Python 写 v150），`vengi.validate_vox` 同样能读（解析器只依赖 MagicaVoxel 标准 chunk）。

---

## 6. `.vox` 与 MagicaVoxel 交换说明

**为什么用 `.vox`**：MagicaVoxel 的 `.vox` 是公开的体素交换格式（本仓库写 v150），包含模型尺寸、体素坐标与颜色索引，
适合人工审形与查错；品牌豆号、装配顺序、零件矩阵等仍保存在工作台自己的 `model.json`/`parts.json` 里，**不塞进 `.vox`**。

**本项目写出的 `.vox` 结构（最小 v150）**：

```
"VOX " + version(uint32=150)
└─ MAIN
   ├─ SIZE  (int32 x, y, z) = (W, D, H)   # MagicaVoxel 是 Z-up：(宽, 深, 高)
   ├─ XYZI  (uint32 n) + n × (x,y,z,colorIndex)   # colorIndex 1..255，0 表示空气
   └─ RGBA  256 × (r,g,b,a)   # 槽 i 对应 colorIndex i+1；槽 0 = palette[0]
```

- 工作台契约 `[x,y,z,p]` 与 `.vox` 的 `(x,y,z,colorIndex)` 一一对应：`colorIndex = p + 1`，坐标不翻转
  （Mapping 已在 §2.4 通过 vengi Lua 实测验证；纯 Python 写入器直接按此约定落盘）。
- 文件头 `SIZE` 保留声明尺寸（不会被紧裁）：样例模型声明 8×6×4 而实际 bbox 6×4×6，文件头仍是 8×6×4。
- 调色板：把 `palette[].hex` 转 RGB 写入 RGBA；`code`（MARD 豆号）不写入 `.vox`，保存在 `model.json`/`parts.json`/图例里。
  在 MagicaVoxel 里只能看到近似色，看不到豆号——这是刻意的（豆号是工作台数据，不依赖 MagicaVoxel 的 palette name 字段）。

**用 MagicaVoxel 人工审形（可选，人工操作，不需要登录）**：

1. 免费下载 MagicaVoxel（作者 ephtracy 官网 https://ephtracy.github.io/ ，免费软件；本机未安装/未做 GUI 验证）；
2. 打开 `data/projects/<pid>/step1/model.vox`（或本任务证据里的 `tools/evidence/sample_8x6x4/vengi/model_lua.vox`）；
3. 检查轴向：MagicaVoxel 里 Z 向上、屏幕右下角为世界原点方向；确认与工作台「X 右 / Y 前→后 / Z 上」一致；
4. 检查颜色索引与孔洞/异色豆位置（本项目样例可在正面看到两只红眼、右下红角、后左上蓝豆、3 条贯穿孔）；
5. 审形后在 MagicaVoxel 里另存会改文件（版本/材质/动画等），**不要覆盖工作台原文件**；如要回流，另存新文件后用
   `vengi.validate_vox` 校验再纳入工作台（当前工作台没有 vox→model.json 的反向导入，属未完成项）。

**保留 / 不保留**：

| 内容 | `.vox` 内 | 说明 |
|---|---|---|
| 尺寸 W/D/H | ✅ SIZE | Z-up：(W,D,H) |
| 整数体素坐标 | ✅ XYZI | 1 格 = 1 voxel |
| 颜色（hex 近似 sRGB） | ✅ RGBA | 调色板 256 槽，最多 255 色 |
| MARD 豆号（E12 等） | ❌ | 保留在 `model.json`/`parts.json`/图例 |
| 零件划分 / 装配顺序 / 孔齿配对 | ❌ | 保留在 `parts.json`/`exploded.json` |
| 贴面/材质细节 | ❌ | 工作台只关心纯色整数格 |

---

## 7. 证据索引

```
tools/
├── connectors/
│   ├── vengi.py                     # probe/validate_vox/convert/generate_vox/write_vox/roundtrip
│   └── blender.py                   # probe/render_views
├── blender/
│   ├── render_views.py              # Blender 后台渲染脚本（三视图/等轴/爆炸）
│   └── part_geometry.py             # parts→world / 颜色解析 / 三维爆炸位移（纯标准库，单测共用）
├── install_vengi.sh                 # 官方 GitHub Release 下载 + 解压 + 验证
├── install_blender.sh               # 官方 dmg 挂载 + 复制 + 去 quarantine + 验证
├── smoke_connectors.py              # 一键自检（28 项检查 + JSON 能力矩阵）
├── tests/make_test_fixtures.py      # 自造 8×6×4 测试件（model/parts/exploded）
├── tests/render_project_views.py    # 渲染任意项目/文件的 5 视图（联调工具）
├── tests/make_v2_fixture.py         # v2 盒式壳体拆件 fixture（XZ/YZ/XY + 三维 offset）
├── tests/v2_checks.py               # v2 支持检查（几何 6 项 + 渲染 3 项，smoke 复用）
├── tests/test_v2_part_geometry.py   # v2 自测 CLI（--render 追加 Blender 渲染）
├── tests/png_utils.py               # 纯标准库 PNG 读取（洋红兜底/不透明像素断言用）
├── .gitignore                       # 大文件（vengi/Blender.app）忽略规则
└── evidence/
    ├── sample_8x6x4/
    │   ├── model.json parts.json exploded.json fixture_info.json   # 测试输入
    │   ├── vengi/gen_bead_model.lua     # 连接器生成的可复现 Lua 脚本（--script 用）
    │   ├── vengi/model_lua.vox          # vengi Lua 生成（主路径）
    │   ├── vengi/model_py.vox           # Python 标准库生成（对照）
    │   ├── vengi/roundtrip/             # vox↔obj/gltf 往返 + roundtrip_back.vox
    │   ├── vengi/formats/               # 格式转换矩阵产物（qb/qbt/vengi/obj/gltf/glb/ply/stl/fbx/png 切片/...）
    │   ├── render/ render_workbench/ render_cycles/   # Blender 三引擎渲染 PNG + render_report.json
    │   ├── smoke_report.json            # 能力矩阵 + 28 项检查结果
    │   └── smoke.log                    # 完整运行日志
    ├── real_project_22x24x4/            # 真实流水线项目联调（22×24×4 / 601 体素 / 20 色）
    │   ├── input/model.json parts.json exploded.json   # 从 data/projects 复制的输入快照
    │   └── views/                        # Blender 5 视图 + render_report.json
    ├── real_project_27x29x5/            # 真实流水线项目联调 2（27×29×5 / 1113 体素 / 24 色 / 10 件）
    │   ├── input/model.json parts.json exploded.json
    │   └── views/                        # Blender 5 视图（front 与 pipeline 侧逐像素一致）
    ├── sample_v2_box_shell/             # v2 盒式壳体拆件 fixture（非 step2 产物）
    │   ├── model.json parts.json exploded.json fixture_info.json
    │   └── render/                       # 5 视图（XZ/YZ/XY/YROD + 三维爆炸位移）+ render_report.json
    └── cli/
        ├── toolchain.json               # 版本/sha256/URL/架构/许可（机读）
        ├── vengi_version_help.txt       # --version / --help 原始输出
        ├── vengi_formats.json           # --print-formats 全量 JSON
        ├── vengi_lua_api.json           # --print-lua-api 全量 JSON
        ├── vengi_scripts.json           # --print-scripts（空，见失败项）
        ├── vengi_readback_model_lua.json# --json all 读回原始 JSON
        ├── format_matrix.txt            # 11 种格式转换实测
        ├── failure_modes.txt            # 8 个失败/边界行为实测
        ├── install_vengi.log            # 安装日志
        ├── install_blender.log          # 安装日志（含官方 sha256 比对）
        └── blender_version.txt          # -b --version 原始输出
```

## 8. 复现命令

```bash
cd <workspace>/hobby
# 1) 安装（已在 .cache 有下载缓存时秒级完成）
bash tools/install_vengi.sh 0.6.0
bash tools/install_blender.sh 4.5.9 macos-arm64

# 2) 一键自检（生成 fixtures + vengi 往返 + Blender 5 视图 + 失败路径，约 10–13s）
python3 tools/smoke_connectors.py

# 3) v2 盒式壳体拆件支持自测（几何 6 项；--render 追加 Blender 渲染 3 项）
python3 tools/tests/test_v2_part_geometry.py
python3 tools/tests/test_v2_part_geometry.py --render

# 4) 单独排查
python3 tools/connectors/vengi.py      # 打印 vengi probe JSON
python3 tools/connectors/blender.py    # 打印 blender probe JSON
```

## 9. 未完成项 / 给其他队友的提醒

1. **根 `.gitignore` 冲突**：根 `.gitignore` 写着 `tools/blender/` 与 `tools/vengi/`（忽略整个目录），
   会把源码 `tools/blender/render_views.py` 一起忽略；git 无法在被忽略的父目录里重新包含文件。
   建议改为 `tools/blender/Blender.app/`、`tools/vengi/voxconvert/` 两行（`tools/.gitignore` 已按此写好并注明）。
2. **流水线 B 联调**：已用真实项目（22×24×4 / 601 体素 / 20 色）验证 `XZ` + `YROD` 映射、真实 `exploded.json`
   offset、grid 颜色语义（见 §3.5），并修复了 grid 下标语义 bug。`YZ/XY` plane 仍是按契约文字的假设
   （流水线 B 目前只产 XZ+YROD，不影响使用；若以后新增需通知连接器）。建议在 `CONTRACT.md` §3.5 明确
   "grid 值为 model.palette 下标（-1=空）"。
3. **真实 v2 数据回归待做**：v2 支持已按 CONTRACT §3.5a 实现并用自造 fixture 全项验证（§3.4）；
   sheet-builder 的真实 v2 `parts.json` 产出后需用 `tools/tests/render_project_views.py --project <pid>`
   再回归一次（重点：YZ/XY 面板颜色、三维 offset 分离、report `parts_planes`/`exploded_offset_axes`）。
4. **vox → model.json 反向导入**未做（工作台不需要；MagicaVoxel 人工改形后回流需要另设计）。
4. **`.vox` 调色板色号映射**：只写入近似 sRGB 色块，豆号不上文件（见 §6）；若以后要 MagicaVoxel 侧显示豆号，
   可把 class/name 写进 MAGICA 特定字段，但会偏离"豆号留在工作台数据里"的约定，未实现。
5. **MagicaVoxel 本体**未在本机安装验证（GUI 软件，沙箱无 GUI/未下载）；`.vox` 格式正确性由 voxconvert 0.6.0
   读回 + 独立 Python 解析器双向验证。
6. **Windows/Linux** 安装路径与二进制未验证（只做了 macOS arm64）。
