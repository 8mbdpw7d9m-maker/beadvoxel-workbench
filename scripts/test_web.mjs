#!/usr/bin/env node
/**
 * BeadVoxel 工作台 · 前端自测
 *
 * 覆盖：
 *  1. 静态资源与 index.html 结构（关键 DOM、importmap、本地 vendor、无外部 CDN、JS 语法）
 *  2. web/js/core.js 纯逻辑（门禁、色号表解析、体素→渲染映射、拆件/爆炸、守恒校验、下载清单）
 *  3. web/js/api.js 对 mock HTTP server 的完整流程：建项目→上传→四步→产物→下载→失败门禁
 *
 * 说明：本脚本不启动浏览器（避免在用户机器上打扰）；真实页面视觉验收由 Lead 用无头浏览器执行。
 *
 * 运行：node scripts/test_web.mjs
 * 不依赖真实后端、不联网（只监听 127.0.0.1 的随机端口）。
 */

import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import assert from 'node:assert/strict';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WEB = path.join(ROOT, 'web');
const NODE_BIN = process.execPath;

let passed = 0;
const failures = [];
const asyncChecks = [];

function section(title) {
  console.log(`\n\x1b[1m${title}\x1b[0m`);
}

function ok(name) {
  passed += 1;
  console.log(`  \x1b[32m✓\x1b[0m ${name}`);
}

function bad(name, err) {
  failures.push({ name, err });
  console.log(`  \x1b[31m✗\x1b[0m ${name}`);
  console.log(`    ${String(err && err.message ? err.message : err).replace(/\n/g, '\n    ')}`);
}

function test(name, fn) {
  try {
    const result = fn();
    if (result && typeof result.then === 'function') {
      return result.then(
        () => ok(name),
        (err) => bad(name, err),
      );
    }
    ok(name);
  } catch (err) {
    bad(name, err);
  }
  return undefined;
}

function readText(rel) {
  return fs.readFileSync(path.join(ROOT, rel), 'utf8');
}

function readBuffer(rel) {
  return fs.readFileSync(path.join(ROOT, rel));
}

/* ================================================================== */
/* 0. 加载待测模块（浏览器 ESM 与 node ESM 共用的纯逻辑）               */
/* ================================================================== */

async function importWebModule(rel) {
  const abs = path.join(ROOT, rel);
  try {
    // 根 package.json 是 type:module，node 可直接 import
    return await import(pathToFileURL(abs).href);
  } catch (err) {
    // 兜底：复制到临时目录作为 .mjs 再导入（避免宿主 package type 影响）
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'beadvoxel-web-test-'));
    const target = path.join(tmp, path.basename(rel, '.js') + '.mjs');
    fs.copyFileSync(abs, target);
    return await import(pathToFileURL(target).href);
  }
}

/* ================================================================== */
/* 1. mock 后端（按 CONTRACT.md 第 4 节实现的测试替身）                 */
/* ================================================================== */

const DEFAULT_SETTINGS = {
  max_grid: 29,
  depth: 4,
  relief: 0.6,
  mode: 'relief',
  max_colors: 24,
  merge_delta: 12.0,
  bg_mode: 'auto',
  bg_tolerance: 28,
  bead_mm: 5.0,
  board_cols: 29,
  board_rows: 29,
  paper: 'A3',
  paper_orientation: 'landscape',
  dpi: 300,
  pin_count: 'auto',
  render_engine: 'builtin',
  trim: true,
  views_mode: 'auto',
  right_flip: false,
  top_flip: false,
};

const PNG_1X1 = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64',
);
const PDF_BYTES = Buffer.from('%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n', 'utf8');

function loadPaletteFile() {
  const palettePath = path.join(ROOT, 'server', 'palettes', 'mard291.json');
  try {
    const raw = JSON.parse(fs.readFileSync(palettePath, 'utf8'));
    const colors = raw.colors.filter((c) => c && c.code && /^#[0-9a-fA-F]{6}$/.test(c.hex || ''));
    if (colors.length >= 8) {
      return { name: raw.name || 'MARD 291', source: raw.source || 'server/palettes/mard291.json', colors };
    }
  } catch {
    /* 色号任务可能尚未产出，用最小样本兜底 */
  }
  return {
    name: 'MARD 291（测试样本）',
    source: 'mock',
    colors: [
      { code: 'A1', hex: '#FFF4AC', rgb: [255, 244, 172] },
      { code: 'A10', hex: '#F77C31', rgb: [247, 124, 49] },
      { code: 'E12', hex: '#D5C0C5', rgb: [213, 192, 197] },
      { code: 'G18', hex: '#D087B1', rgb: [208, 135, 177] },
      { code: 'F4', hex: '#FF4B4B', rgb: [255, 75, 75] },
      { code: 'H5', hex: '#5A5A5A', rgb: [90, 90, 90] },
      { code: 'M12', hex: '#7A5A47', rgb: [122, 90, 71] },
      { code: 'F16', hex: '#FFD9D9', rgb: [255, 217, 217] },
    ],
  };
}

const PALETTE_FILE = loadPaletteFile();

/** 生成与 CONTRACT 一致的样例 model.json（整数格、界内、无重复）。 */
function makeSampleModel() {
  const W = 5;
  const H = 4;
  const D = 2;
  const pinX = 2;
  const pinZ = 1;
  const palette = PALETTE_FILE.colors.slice(0, 4).map((c) => ({ code: c.code, hex: c.hex }));
  const voxels = [];
  const colorFor = (x, y, z) => (x * 3 + z * 2 + y) % palette.length;
  for (let y = 0; y < D; y += 1) {
    for (let z = 0; z < H; z += 1) {
      for (let x = 0; x < W; x += 1) {
        const edge = x === 0 || x === W - 1 || z === 0 || z === H - 1;
        const pin = x === pinX && z === pinZ;
        if (edge || pin) voxels.push([x, y, z, colorFor(x, y, z)]);
      }
    }
  }
  const front = [];
  for (let row = 0; row < H; row += 1) {
    const z = H - 1 - row;
    const cols = [];
    for (let x = 0; x < W; x += 1) {
      const found = voxels.find((v) => v[0] === x && v[2] === z);
      cols.push(found ? found[3] : -1);
    }
    front.push(cols);
  }
  const counts = new Map();
  for (const v of voxels) counts.set(v[3], (counts.get(v[3]) || 0) + 1);
  const byColor = [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([p, count]) => ({ code: palette[p].code, hex: palette[p].hex, count }));
  const stats = {
    beads_total: voxels.length,
    colors_used: counts.size,
    by_color: byColor,
    grid: { w: W, h: H },
    depth: D,
    boards_estimate: 1,
    bead_mm: 5.0,
  };
  return {
    model: {
      version: 1,
      size: { w: W, h: H, d: D },
      axis: { x: 'right', y: 'front→back', z: 'up' },
      grid: { max_grid: 5, mode: 'relief', depth: D },
      palette,
      voxels,
      front,
      stats,
      source: { image: 'source.png', cropped: { x: 0, y: 0, w: 32, h: 32 } },
      warnings: [],
    },
    pinX,
    pinZ,
  };
}

function makeSampleParts(model, pinX, pinZ) {
  const { w: W, h: H, d: D } = model.size;
  const palette = model.palette;
  const layers = [];
  for (let y = 0; y < D; y += 1) {
    const grid = [];
    const counts = palette.map(() => 0);
    for (let row = 0; row < H; row += 1) {
      const z = H - 1 - row;
      const cols = [];
      for (let x = 0; x < W; x += 1) {
        const voxel = model.voxels.find((v) => v[0] === x && v[1] === y && v[2] === z);
        if (!voxel || (x === pinX && z === pinZ)) {
          cols.push(-1);
          continue;
        }
        counts[voxel[3]] += 1;
        cols.push(voxel[3]);
      }
      grid.push(cols);
    }
    const localPalette = palette.map((color, idx) => ({
      code: color.code,
      hex: color.hex,
      symbol: String.fromCharCode(65 + idx),
      count: counts[idx],
    }));
    layers.push({
      id: `P${String(y + 1).padStart(2, '0')}`,
      name: `前层 ${y}（XZ）`,
      plane: 'XZ',
      normal: 'Y',
      layer: y,
      qty: 1,
      cols: W,
      rows: H,
      grid,
      localPalette,
      origin: [0, y, H - 1],
      assembleOrder: y + 1,
      holes: [[pinX, pinZ]],
      fragile: [],
      note: '',
    });
  }
  const pinColor = model.voxels.find((v) => v[0] === pinX && v[2] === pinZ)[3];
  const pin = {
    id: 'N1',
    name: '贯穿销 1',
    plane: 'YROD',
    normal: 'Y',
    layer: null,
    qty: 1,
    cols: D,
    rows: 1,
    grid: [Array.from({ length: D }, () => pinColor)],
    localPalette: [{ code: palette[pinColor].code, hex: palette[pinColor].hex, symbol: 'A', count: D }],
    origin: [pinX, 0, pinZ],
    assembleOrder: 0,
    holes: [],
    fragile: [],
    note: '先穿入',
  };
  const parts = [...layers, pin];
  const counts = new Map();
  let beads = 0;
  for (const part of parts) {
    for (const row of part.grid) {
      for (const v of row) {
        if (v < 0) continue;
        beads += 1;
        counts.set(v, (counts.get(v) || 0) + 1);
      }
    }
  }
  const byColor = [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([p, count]) => ({ code: palette[p].code, hex: palette[p].hex, count }));
  return {
    parts: {
      version: 1,
      size: { ...model.size },
      parts,
      pins: [{ id: 'N1', cells: [[pinX, pinZ]], length: D }],
      stats: { parts_total: parts.length, beads_total: beads, by_color: byColor, fragile: [] },
      warnings: [],
    },
    exploded: {
      version: 1,
      units: 'grid',
      gap: 2.0,
      parts: [
        { id: 'N1', kind: 'pin', offset: [0, -1.0, 0], order: 0 },
        ...layers.map((layer) => ({
          id: layer.id,
          kind: 'plate',
          offset: [0, -3.0 * (layer.layer + 1), 0],
          order: layer.layer + 1,
        })),
      ],
      camera: { target: [W / 2, D / 2, H / 2], distance: 24 },
      assembly: [
        { step: 1, text: '把贯穿销先穿过后部板片', parts: ['N1'] },
        { step: 2, text: '从后往前依次套入板片', parts: layers.map((l) => l.id) },
      ],
      warnings: [],
    },
  };
}

/** v2 盒式壳体 mock：混合 plane（XZ/YZ/XY/YROD）+ kind + 3D offset + decomp + interlocks。 */
function makeSamplePartsV2(model) {
  const { w: W, h: H, d: D } = model.size;
  const palette = model.palette;
  const voxelAt = new Map();
  for (const v of model.voxels) voxelAt.set(`${v[0]},${v[1]},${v[2]}`, v);
  const symbols = palette.map((_, idx) => String.fromCharCode(65 + idx));

  /** 按 plane 的契约映射生成 grid；selector 决定格是否属于该件。 */
  function buildPart({ id, name, kind, plane, origin, cols, rows, selector, interlocks = [], insert_dir = null, assembleOrder = 0, note = '' }) {
    const grid = [];
    const counts = palette.map(() => 0);
    for (let r = 0; r < rows; r += 1) {
      const row = [];
      for (let c = 0; c < cols; c += 1) {
        let x;
        let y;
        let z;
        if (plane === 'XZ') {
          x = origin[0] + c;
          y = origin[1];
          z = origin[2] - r;
        } else if (plane === 'YZ') {
          x = origin[0];
          y = origin[1] + c;
          z = origin[2] - r;
        } else if (plane === 'XY') {
          x = origin[0] + c;
          y = origin[1] + r;
          z = origin[2];
        } else {
          x = origin[0];
          y = origin[1] + c;
          z = origin[2];
        }
        const voxel = voxelAt.get(`${x},${y},${z}`);
        const value = voxel && selector(x, y, z) ? voxel[3] : -1;
        if (value >= 0) counts[value] += 1;
        row.push(value);
      }
      grid.push(row);
    }
    const localPalette = palette.map((color, idx) => ({
      code: color.code,
      hex: color.hex,
      symbol: symbols[idx],
      count: counts[idx],
    }));
    return {
      id,
      name,
      kind,
      plane,
      normal: plane === 'XZ' ? 'Y' : plane === 'YZ' ? 'X' : plane === 'XY' ? 'Z' : 'Y',
      layer: plane === 'XZ' ? origin[1] : null,
      qty: 1,
      cols,
      rows,
      grid,
      localPalette,
      origin,
      assembleOrder,
      insert_dir: insert_dir || undefined,
      interlocks,
      holes: [],
      fragile: [],
      note,
    };
  }

  const clipX = 2;
  const clipY = 0;
  const clipZ = H - 1;
  const pinX = 2;
  const pinZ = 1;
  const parts = [
    buildPart({
      id: 'P01',
      name: '顶板（XY）',
      kind: 'panel',
      plane: 'XY',
      origin: [0, 0, H - 1],
      cols: W,
      rows: D,
      assembleOrder: 5,
      insert_dir: [0, 0, 1],
      selector: (x, y, z) => z === H - 1 && !(x === clipX && y === clipY),
      interlocks: [
        { with: 'P03', type: 'comb', seam: 5, teeth: 3 },
        { with: 'P04', type: 'comb', seam: 4, teeth: 2 },
        { with: 'P05', type: 'clip', seam: 3, teeth: 2 },
        { with: 'P06', type: 'key', seam: 2, teeth: 1 },
      ],
    }),
    buildPart({
      id: 'P02',
      name: '底板（XY）',
      kind: 'panel',
      plane: 'XY',
      origin: [0, 0, 0],
      cols: W,
      rows: D,
      assembleOrder: 1,
      insert_dir: [0, 0, -1],
      selector: (x, y, z) => z === 0 && x > 0,
      interlocks: [
        { with: 'P04', type: 'comb', seam: 4, teeth: 2 },
        { with: 'P03', type: 'comb', seam: 2, teeth: 1 },
      ],
    }),
    buildPart({
      id: 'P03',
      name: '左封边（YZ）',
      kind: 'edge',
      plane: 'YZ',
      origin: [0, 0, H - 1],
      cols: D,
      rows: H,
      assembleOrder: 6,
      insert_dir: [-1, 0, 0],
      selector: (x, y, z) => x === 0 && z < H - 1,
      interlocks: [{ with: 'P01', type: 'comb', seam: 5, teeth: 3 }],
    }),
    buildPart({
      id: 'P04',
      name: '右锁条（YZ）',
      kind: 'tie',
      plane: 'YZ',
      origin: [W - 1, 0, H - 1],
      cols: D,
      rows: H,
      assembleOrder: 4,
      insert_dir: [1, 0, 0],
      selector: (x, y, z) => x === W - 1 && z > 0 && z < H - 1,
      interlocks: [
        { with: 'P01', type: 'comb', seam: 4, teeth: 2 },
        { with: 'P02', type: 'comb', seam: 4, teeth: 2 },
      ],
    }),
    buildPart({
      id: 'P05',
      name: 'H 型卡子（XY）',
      kind: 'clip',
      plane: 'XY',
      origin: [0, 0, H - 1],
      cols: W,
      rows: D,
      assembleOrder: 7,
      insert_dir: [0, 0, 1],
      selector: (x, y, z) => x === clipX && y === clipY && z === clipZ,
      interlocks: [{ with: 'P01', type: 'clip', seam: 3, teeth: 2 }],
    }),
    buildPart({
      id: 'P06',
      name: '键（YROD）',
      kind: 'key',
      plane: 'YROD',
      origin: [pinX, 0, pinZ],
      cols: D,
      rows: 1,
      assembleOrder: 3,
      insert_dir: [0, -1, 0],
      selector: (x, y, z) => x === pinX && z === pinZ,
      interlocks: [
        { with: 'P01', type: 'key', seam: 2, teeth: 1 },
        { with: 'P02', type: 'key', seam: 2, teeth: 1 },
      ],
    }),
  ];

  const counts = new Map();
  let beads = 0;
  const kindCounts = { panel: 0, tie: 0, clip: 0, edge: 0, key: 0 };
  for (const part of parts) {
    kindCounts[part.kind] += 1;
    for (const row of part.grid) {
      for (const value of row) {
        if (value < 0) continue;
        beads += 1;
        counts.set(value, (counts.get(value) || 0) + 1);
      }
    }
  }
  const byColor = [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([p, count]) => ({ code: palette[p].code, hex: palette[p].hex, count }));

  const interlockEdges = new Set();
  for (const part of parts) {
    for (const link of part.interlocks) {
      interlockEdges.add([part.id, link.with].sort().join('|'));
    }
  }

  const explodedParts = [
    { id: 'P02', kind: 'panel', offset: [0, -2, -7], order: 1, insert_dir: [0, 0, -1] },
    { id: 'P06', kind: 'key', offset: [0, -6, 0], order: 3, insert_dir: [0, -1, 0] },
    { id: 'P04', kind: 'tie', offset: [8, 0, 2], order: 4, insert_dir: [1, 0, 0] },
    { id: 'P01', kind: 'panel', offset: [0, 2, 9], order: 5, insert_dir: [0, 0, 1] },
    { id: 'P03', kind: 'edge', offset: [-9, 0, 0], order: 6, insert_dir: [-1, 0, 0] },
    { id: 'P05', kind: 'clip', offset: [4, 3, 10], order: 7, insert_dir: [0, 0, 1] },
  ];

  return {
    parts: {
      version: 2,
      size: { ...model.size },
      mode: 'box_shell',
      decomp: {
        mode: 'box_shell',
        hollow_removed: 0,
        shell_beads: beads,
        panels: kindCounts.panel,
        ties: kindCounts.tie,
        clips: kindCounts.clip,
        edges: kindCounts.edge,
        keys: kindCounts.key,
        interlock_edges: interlockEdges.size,
      },
      parts,
      pins: [],
      stats: {
        parts_total: parts.length,
        plates_total: kindCounts.panel,
        pins_total: 0,
        beads_total: beads,
        panels: kindCounts.panel,
        ties: kindCounts.tie,
        clips: kindCounts.clip,
        edges: kindCounts.edge,
        keys: kindCounts.key,
        by_color: byColor,
        fragile: [],
      },
      warnings: [],
    },
    exploded: {
      version: 2,
      units: 'grid',
      gap: 2.5,
      parts: explodedParts,
      camera: { target: [W / 2, D / 2, H / 2], distance: 32 },
      assembly: [
        { step: 1, text: '先装入底板，锁条从右侧沿 X 向插入', parts: ['P02', 'P04'], dir: [1, 0, 0] },
        { step: 2, text: '插入键件固定底板与顶板', parts: ['P06'], dir: [0, -1, 0] },
        { step: 3, text: '盖上顶板并压入 H 型卡子，最后封左边缘', parts: ['P01', 'P05', 'P03'], dir: [0, 0, 1] },
      ],
      warnings: [],
    },
  };
}

/** 步骤3 mock：拼接顺序图 sequence.json（stages + 方向 + 累计已装 + 校验）。 */
function makeSampleSequence(partsDoc) {
  const parts = partsDoc.parts;
  const dirs = ['+Z', '-Z', '-Y', '+X', '-X', '+Y', '+Z', '-Z', '+X', '-Y'];
  const stages = [];
  const assembled = [];
  parts.forEach((part, index) => {
    assembled.push(part.id);
    stages.push({
      index: index + 1,
      title: index === 0 ? '先放底板' : index === parts.length - 1 ? '最后封边/卡子' : `对齐梳齿装入 ${part.id}`,
      parts: [
        {
          id: part.id,
          kind: part.kind || 'panel',
          dir: dirs[index % dirs.length],
          text: `装入${part.name || part.id}（${dirs[index % dirs.length]}）`,
        },
      ],
      image: `step4/stage_${String(index + 1).padStart(2, '0')}.png`,
      assembled_parts: [...assembled],
    });
  });
  return {
    version: 1,
    feasible: true,
    principle: '反向拆卸法：从装配体出发，每一步移除一个可沿其法向/轴向无碰撞抽出的零件，倒序即装配顺序；同向件优先后装（先里后外）',
    order: parts.map((part) => part.id),
    stages,
    validation: {
      order_ok: true,
      no_collision: true,
      all_parts_covered: true,
      insertion_steps: parts.map((part, index) => ({
        id: part.id,
        dir: dirs[index % dirs.length] === '+Z' ? [0, 0, 1] : [0, -1, 0],
        ok: true,
        blocker: null,
      })),
      warnings: [],
    },
    warnings: [],
  };
}

function makeSampleLayout(partsDoc) {
  return {
    version: 1,
    paper: { name: 'A3', w_mm: 420, h_mm: 297, orientation: 'landscape', dpi: 300 },
    cell_mm: 6.3,
    pieces: partsDoc.parts.map((part, index) => ({
      id: part.id,
      x_mm: 15 + (index % 3) * 120,
      y_mm: 40 + Math.floor(index / 3) * 60,
      w_mm: part.cols * 6.3,
      h_mm: part.rows * 6.3,
      cell_mm: 6.3,
    })),
    pages: 1,
    warnings: [],
  };
}

function makeSampleLegend(model) {
  const symbols = model.stats.by_color.map((color, index) => ({
    symbol: String.fromCharCode(65 + index),
    code: color.code,
    hex: color.hex,
    count: color.count,
  }));
  return {
    version: 1,
    symbols,
    total: model.stats.beads_total,
    symbol_rule: '按 count 降序分配 A-Z a-z 0-9',
    checks: {
      geometry_verified: true,
      grid_verified: true,
      assembly_path_verified: true,
      physical_test: '未实测（数字样稿）',
      bead_calc: '由最终零件矩阵重算，与模型一致',
    },
    warnings: [],
  };
}

function createMockServer() {
  const state = {
    seq: 0,
    projects: new Map(),
    files: new Map(), // `${pid}:${relpath}` -> Buffer
  };

  const MIME = {
    '.html': 'text/html; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.mjs': 'text/javascript; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.png': 'image/png',
    '.pdf': 'application/pdf',
    '.vox': 'application/octet-stream',
    '.svg': 'image/svg+xml',
    '.ico': 'image/x-icon',
    '.txt': 'text/plain; charset=utf-8',
  };

  function sendJson(res, status, payload) {
    const body = JSON.stringify(payload);
    res.writeHead(status, {
      'Content-Type': 'application/json; charset=utf-8',
      'Content-Length': Buffer.byteLength(body),
      'Access-Control-Allow-Origin': '*',
    });
    res.end(body);
  }

  function sendStatic(res, filePath, urlPath) {
    let target = filePath;
    if (!target) {
      // 根路径 → web/index.html；其余按 web/ 静态目录映射
      if (urlPath === '/') target = path.join(WEB, 'index.html');
      else target = path.join(WEB, decodeURIComponent(urlPath));
    }
    const resolved = path.resolve(target);
    if (!resolved.startsWith(WEB + path.sep) && resolved !== path.join(WEB, 'index.html')) {
      sendJson(res, 404, { ok: false, error: '静态文件不存在' });
      return;
    }
    if (!fs.existsSync(resolved) || !fs.statSync(resolved).isFile()) {
      sendJson(res, 404, { ok: false, error: `静态文件不存在：${urlPath}` });
      return;
    }
    const ext = path.extname(resolved).toLowerCase();
    const body = fs.readFileSync(resolved);
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream', 'Content-Length': body.length });
    res.end(body);
  }

  function newProject(name) {
    const id = `p-test-${++state.seq}`;
    const now = new Date().toISOString();
    const project = {
      id,
      name: name || `项目 ${state.seq}`,
      created_at: now,
      updated_at: now,
      source: null,
      sources: {},
      palette_used: { name: PALETTE_FILE.name, count: PALETTE_FILE.colors.length, file: 'palette.json', custom: false },
      settings: { ...DEFAULT_SETTINGS },
      steps: Object.fromEntries(
        [1, 2, 3, 4, 5, 6].map((n) => [
          String(n),
          {
            status: 'idle',
            started_at: null,
            finished_at: null,
            duration_ms: null,
            error: null,
            artifacts: {},
            stats: {},
            warnings: [],
          },
        ]),
      ),
      warnings: [],
    };
    state.projects.set(id, project);
    return project;
  }

  function touch(project) {
    project.updated_at = new Date().toISOString();
  }

  function resetSteps(project) {
    project.steps = Object.fromEntries(
      [1, 2, 3, 4, 5, 6].map((n) => [
        String(n),
        {
          status: 'idle',
          started_at: null,
          finished_at: null,
          duration_ms: null,
          error: null,
          artifacts: {},
          stats: {},
          warnings: [],
        },
      ]),
    );
  }

  function writeArtifact(projectId, relpath, data, isBinary = false) {
    state.files.set(`${projectId}:${relpath}`, Buffer.isBuffer(data) ? data : Buffer.from(String(data), 'utf8'));
    return relpath;
  }

  function runStep(project, n) {
    const steps = project.steps;
    const step = steps[String(n)];
    if (!step) return { ok: false, error: `未知步骤 ${n}` };
    const missing = {
      1: () => {
        const sources = project.sources || {};
        const anySource = Object.keys(sources).some((role) => sources[role] && sources[role].file);
        const legacy = project.source && project.source.file;
        return anySource || legacy ? null : '缺少原图：步骤① 至少需要上传 1 张原图';
      },
      2: () => (steps['1'].status === 'done' ? null : '需要先完成步骤 1'),
      3: () => (steps['2'].status === 'done' ? null : '需要先完成步骤 2'),
      4: () => (steps['3'].status === 'done' ? null : '需要先完成步骤 3'),
      5: () => (steps['4'].status === 'done' ? null : '需要先完成步骤 4'),
      6: () => (steps['5'].status === 'done' ? null : '需要先完成步骤 5'),
    };
    const problem = missing[n] ? missing[n]() : null;
    if (problem) {
      step.status = 'error';
      step.error = problem;
      step.finished_at = new Date().toISOString();
      step.warnings = [];
      touch(project);
      return { ok: false, step: n, error: problem };
    }

    const startedAt = new Date().toISOString();
    step.status = 'running';
    step.error = null;
    touch(project);

    const duration = 80 + n * 40 + state.seq;
    let artifacts = {};
    let stats = {};
    let warnings = [];
    if (n === 1) {
      // AI 主体解析 · 六视图（mock 不调用 Codex，行为与真实产物字段一致）
      const provider = project.settings.ai_provider || 'codex';
      const aiDir = 'step1/ai';
      const source = (project.sources && project.sources.front) || project.source || null;
      if (provider === 'off') {
        const kit = {
          version: 1, provider: 'off', skipped: true, views: [], analysis: {},
          note: '跳过 AI；步骤2将使用用户手动上传的视图建模',
        };
        artifacts = { kit: writeArtifact(project.id, `${aiDir}/kit.json`, JSON.stringify(kit, null, 2)) };
        stats = { provider: 'off', views: 0, subject: '', duration_ms: duration };
        warnings = ['已跳过 AI 主体解析，步骤2使用手动上传的视图'];
        project._aiViews = [];
      } else {
        const analysis = {
          subject_name: 'Mock AI 主体',
          subject_description: '验收/测试用 mock 主体，六视图来自样本',
          style: 'synthetic',
          palette: [{ role: 'hair', hex: '#CD9391', where: '头发' }, { role: 'skin', hex: '#F5ECD2', where: '皮肤' }],
          parts: [{ name: '头部', description: '主体头', size: 'medium', color: '#CD9391' }],
          proportions: { head: 0.4, body: 0.6 },
          asymmetry: '轻微左右非对称',
          notes: 'mock provider，用于前端接线验收',
          source_image: 'mock',
          provider,
        };
        const viewFiles = [];
        for (const role of ['front', 'back', 'left', 'right', 'top', 'bottom']) {
          const rel = writeArtifact(project.id, `${aiDir}/views/${role}.png`, PNG_1X1);
          viewFiles.push(rel);
        }
        const kit = {
          version: 1, provider, source_image: source ? source.file : 'mock', subject: analysis.subject_name,
          analysis, views: viewFiles.map((file, i) => ({ role: ['front','back','left','right','top','bottom'][i], file })),
          model_params: { views_mode: 'multi_view', max_grid_hint: 28 },
          warnings: [],
        };
        project._aiViews = viewFiles;
        writeArtifact(project.id, `${aiDir}/analysis.json`, JSON.stringify(analysis, null, 2));
        writeArtifact(project.id, `${aiDir}/analysis.md`, `# 主体分析\n\n- 主体：${analysis.subject_name}\n- 风格：${analysis.style}\n`);
        writeArtifact(project.id, `${aiDir}/prompt.txt`, 'mock prompt: generate six views');
        writeArtifact(project.id, `${aiDir}/codex.log`, '[mock] 六视图生成完成\n');
        artifacts = {
          kit: writeArtifact(project.id, `${aiDir}/kit.json`, JSON.stringify(kit, null, 2)),
          analysis: `${aiDir}/analysis.json`,
          analysis_md: `${aiDir}/analysis.md`,
          prompt: `${aiDir}/prompt.txt`,
          log: `${aiDir}/codex.log`,
          views: viewFiles,
        };
        stats = { provider, views: viewFiles.length, subject: analysis.subject_name, duration_ms: duration, source_image: source ? source.file : 'mock' };
        warnings = ['mock 模式：六视图为测试样本'];
      }
    } else if (n === 2) {
      const { model } = makeSampleModel();
      const sources = project.sources || {};
      const manualViews = ['front', 'back', 'left', 'right', 'top', 'bottom'].filter((role) => sources[role] && sources[role].file);
      const aiViews = Array.isArray(project._aiViews) ? project._aiViews : [];
      const aiRoles = aiViews.map((rel) => rel.split('/').pop().replace(/\.[^.]+$/, ''));
      const vm = project.settings.views_mode || 'auto';
      let mode = 'single';
      let usedViews = manualViews;
      if (aiViews.length) {
        mode = 'multi_view';
        usedViews = aiRoles;
      } else if (vm === 'multi_view') {
        mode = manualViews.length >= 1 ? 'multi_view' : 'single';
      } else if (vm === 'single') {
        mode = 'single';
        usedViews = manualViews.includes('front') ? ['front'] : [];
      } else if (vm === 'three_view') {
        const hasSide = manualViews.includes('right') || manualViews.includes('top');
        mode = hasSide ? 'three_view' : 'single';
        usedViews = mode === 'three_view' ? ['front', 'right', 'top'].filter((role) => manualViews.includes(role)) : ['front'];
      } else {
        const hasSide = manualViews.includes('right') || manualViews.includes('top');
        mode = hasSide ? 'three_view' : 'single';
        usedViews = mode === 'three_view' ? ['front', 'right', 'top'].filter((role) => manualViews.includes(role)) : ['front'];
      }
      model.modeling = {
        mode,
        views: usedViews,
        grid: { w: model.size.w, h: model.size.h, d: model.size.d },
      };
      if (aiViews.length) {
        model.source = {
          image: 'front.png',
          cropped: { x: 0, y: 0, w: 1, h: 1 },
          views: Object.fromEntries(aiViews.map((rel, i) => [aiRoles[i], rel])),
        };
      } else {
        model.source = {
          image: sources.front ? 'source_front.png' : 'source_view.png',
          cropped: { x: 0, y: 0, w: 32, h: 32 },
          views: Object.fromEntries(manualViews.map((role) => [role, sources[role].file])),
        };
      }
      project._model = model;
      artifacts = {
        model: writeArtifact(project.id, 'step2/model.json', JSON.stringify(model, null, 2)),
        front: writeArtifact(project.id, 'step2/front.png', PNG_1X1),
        vox: writeArtifact(project.id, 'step2/model.vox', Buffer.from('VOX 150 test bytes')),
        stats: writeArtifact(project.id, 'step2/stats.json', JSON.stringify(model.stats)),
      };
      stats = model.stats;
      warnings = aiViews.length ? ['建模图源：步骤1 AI 生成的六视图'] : [];
    } else if (n === 3) {
      const { model } = makeSampleModel();
      project._model = project._model || model;
      const built = makeSamplePartsV2(project._model);
      project._parts = built.parts;
      project._exploded = built.exploded;
      artifacts = {
        parts: writeArtifact(project.id, 'step3/parts.json', JSON.stringify(built.parts)),
        exploded: writeArtifact(project.id, 'step3/exploded.json', JSON.stringify(built.exploded)),
        preview: writeArtifact(project.id, 'step3/parts-preview.png', PNG_1X1),
      };
      stats = built.parts.stats;
      warnings = ['测试样本：盒式壳体 v2（混合 plane + 3D 多方向爆炸）'];
    } else if (n === 4) {
      if (!project._parts) throw new Error('mock 内部状态缺失 parts');
      const sequence = makeSampleSequence(project._parts);
      for (const stage of sequence.stages) writeArtifact(project.id, stage.image, PNG_1X1);
      artifacts = {
        png: writeArtifact(project.id, 'step4/sequence-sheet.png', PNG_1X1),
        pdf: writeArtifact(project.id, 'step4/sequence-sheet.pdf', PDF_BYTES),
        sequence: writeArtifact(project.id, 'step4/sequence.json', JSON.stringify(sequence)),
        stages: sequence.stages.map((stage) => stage.image),
      };
      stats = { steps: sequence.order.length, stages: sequence.stages.length, order: sequence.order.length, feasible: sequence.feasible };
      warnings = [];
    } else if (n === 5) {
      if (!project._parts) throw new Error('mock 内部状态缺失 parts');
      const layout = makeSampleLayout(project._parts);
      artifacts = {
        png: writeArtifact(project.id, 'step5/parts-sheet.png', PNG_1X1),
        pdf: writeArtifact(project.id, 'step5/parts-sheet.pdf', PDF_BYTES),
        layout: writeArtifact(project.id, 'step5/layout.json', JSON.stringify(layout)),
      };
      stats = { pieces: layout.pieces.length, pages: layout.pages, paper: layout.paper.name };
      warnings = [];
    } else {
      if (!project._model) throw new Error('mock 内部状态缺失 model');
      const legend = makeSampleLegend(project._model);
      const viewFiles = {};
      for (const view of ['front', 'right', 'top', 'iso', 'exploded']) {
        viewFiles[view] = writeArtifact(project.id, `step6/views/${view}.png`, PNG_1X1);
      }
      artifacts = {
        png: writeArtifact(project.id, 'step6/final-sheet.png', PNG_1X1),
        pdf: writeArtifact(project.id, 'step6/final-sheet.pdf', PDF_BYTES),
        legend: writeArtifact(project.id, 'step6/legend.json', JSON.stringify(legend)),
        views: viewFiles.front,
        view_files: viewFiles,
      };
      stats = { total: legend.total, colors: legend.symbols.length };
      warnings = [];
    }
    step.status = 'done';
    step.started_at = startedAt;
    step.finished_at = new Date().toISOString();
    step.duration_ms = duration;
    step.error = null;
    step.artifacts = artifacts;
    step.stats = stats;
    step.warnings = warnings;
    touch(project);
    return { ok: true, step: n, duration_ms: duration, artifacts, stats, warnings };
  }

  const server = http.createServer((req, res) => {
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const pathname = url.pathname;
    const method = req.method || 'GET';

    if (method === 'OPTIONS') {
      res.writeHead(204, { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'Content-Type' });
      res.end();
      return;
    }

    let bodyText = '';
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => {
      bodyText = Buffer.concat(chunks).toString('utf8');
      try {
        route(method, pathname, url, bodyText, res);
      } catch (err) {
        sendJson(res, 500, { ok: false, error: `mock 内部错误：${err.message}` });
      }
    });
  });

  function route(method, pathname, url, bodyText, res) {
    if (!pathname.startsWith('/api/')) {
      sendStatic(res, null, pathname);
      return;
    }
    if (method === 'DELETE') {
      const match = /^\/api\/project\/([^/]+)$/.exec(pathname);
      if (!match) {
        sendJson(res, 404, { ok: false, error: '未知接口' });
        return;
      }
      const pid = decodeURIComponent(match[1]);
      if (!state.projects.has(pid)) {
        sendJson(res, 200, { ok: false, error: '项目不存在' });
        return;
      }
      state.projects.delete(pid);
      for (const key of [...state.files.keys()]) if (key.startsWith(`${pid}:`)) state.files.delete(key);
      sendJson(res, 200, { ok: true });
      return;
    }

    if (pathname === '/api/health' && method === 'GET') {
      sendJson(res, 200, { ok: true, version: '0.1.0', uptime_ms: 1234 });
      return;
    }
    if (pathname === '/api/capabilities' && method === 'GET') {
      sendJson(res, 200, {
        ok: true,
        vengi: { found: true, path: '/tools/vengi/voxconvert', version: 'voxconvert-test', formats: ['vox', 'qb'], script_support: false },
        blender: { found: false, path: '/tools/blender/Blender.app', version: '', error: '未安装（测试 mock）' },
        palette: { id: 'mard291', name: PALETTE_FILE.name, count: PALETTE_FILE.colors.length },
        port: 8892,
      });
      return;
    }
    if (pathname === '/api/palettes' && method === 'GET') {
      sendJson(res, 200, {
        ok: true,
        palettes: [{ id: 'mard291', name: PALETTE_FILE.name, count: PALETTE_FILE.colors.length }],
      });
      return;
    }
    if (pathname === '/api/palettes/mard291' && method === 'GET') {
      sendJson(res, 200, { ok: true, palette: PALETTE_FILE });
      return;
    }
    if (pathname === '/api/projects' && method === 'GET') {
      sendJson(res, 200, {
        ok: true,
        projects: [...state.projects.values()].map((p) => ({
          id: p.id,
          name: p.name,
          updated_at: p.updated_at,
          source: p.source,
          steps: p.steps,
        })),
      });
      return;
    }
    if (pathname === '/api/projects' && method === 'POST') {
      const body = JSON.parse(bodyText || '{}');
      const project = newProject(body.name);
      sendJson(res, 200, { ok: true, project });
      return;
    }

    const match = /^\/api\/project\/([^/]+)(?:\/(.+))?$/.exec(pathname);
    if (!match) {
      sendJson(res, 404, { ok: false, error: `mock 未实现：${method} ${pathname}` });
      return;
    }
    const projectId = decodeURIComponent(match[1]);
    const project = state.projects.get(projectId);
    if (!project) {
      sendJson(res, 404, { ok: false, error: `项目不存在：${projectId}` });
      return;
    }
    const rest = match[2] || '';
    const restParts = rest.split('/').filter(Boolean);

    if (rest === '' && method === 'GET') {
      sendJson(res, 200, { ok: true, project });
      return;
    }
    if (restParts[0] === 'upload' && method === 'POST') {
      const body = JSON.parse(bodyText || '{}');
      const role = String(body.role || 'front').toLowerCase();
      if (!['front', 'back', 'left', 'right', 'top', 'bottom'].includes(role)) {
        sendJson(res, 200, { ok: false, error: 'role 只支持 front/back/left/right/top/bottom' });
        return;
      }
      project.sources = project.sources || {};
      if (body.remove) {
        delete project.sources[role];
        for (const key of [...state.files.keys()]) {
          if (key.startsWith(`${project.id}:source_${role}.`)) state.files.delete(key);
        }
        if (role === 'front') project.source = null;
        resetSteps(project);
        touch(project);
        sendJson(res, 200, { ok: true, removed: role, sources: project.sources, project });
        return;
      }
      if (!body.data_base64) {
        sendJson(res, 200, { ok: false, error: '缺少 data_base64' });
        return;
      }
      const filename = body.filename || `${role}.png`;
      const ext = (filename.split('.').pop() || 'png').toLowerCase();
      const entry = {
        file: `source_${role}.${ext}`,
        w: 512,
        h: 512,
        format: ext,
        uploaded_at: new Date().toISOString(),
        bytes: Buffer.from(body.data_base64, 'base64').length,
        filename,
        role,
      };
      project.sources[role] = entry;
      writeArtifact(project.id, entry.file, Buffer.from(body.data_base64, 'base64'));
      if (role === 'front') {
        project.source = entry;
        writeArtifact(project.id, `source.${ext}`, Buffer.from(body.data_base64, 'base64'));
      }
      resetSteps(project);
      touch(project);
      const views = ['front', 'right', 'top'].filter((r) => project.sources[r]);
      sendJson(res, 200, {
        ok: true,
        role,
        source: entry,
        sources: project.sources,
        project,
        views,
        mode_hint: views.length >= 2 ? 'three_view' : 'single',
      });
      return;
    }
    if (restParts[0] === 'settings' && method === 'POST') {
      const body = JSON.parse(bodyText || '{}');
      const patch = body.settings && typeof body.settings === 'object' ? body.settings : {};
      project.settings = { ...project.settings, ...patch };
      touch(project);
      sendJson(res, 200, { ok: true, settings: project.settings });
      return;
    }
    if (restParts[0] === 'palette' && method === 'POST') {
      const body = JSON.parse(bodyText || '{}');
      const colors = Array.isArray(body.colors) ? body.colors : [];
      if (!colors.length) {
        sendJson(res, 200, { ok: false, error: '色号表为空' });
        return;
      }
      project.palette_used = { name: body.name || '自定义', count: colors.length, file: 'palette.json', custom: true };
      writeArtifact(project.id, 'palette.json', JSON.stringify({ name: project.palette_used.name, colors }));
      touch(project);
      sendJson(res, 200, { ok: true, palette_used: project.palette_used });
      return;
    }
    if (restParts[0] === 'step' && method === 'POST') {
      const n = Number(restParts[1]);
      const result = runStep(project, n);
      sendJson(res, 200, result);
      return;
    }
    if (restParts[0] === 'run-all' && method === 'POST') {
      const results = [];
      let stoppedAt = null;
      for (const n of [1, 2, 3, 4, 5, 6]) {
        const result = runStep(project, n);
        results.push({ step: n, ok: Boolean(result.ok), duration_ms: result.duration_ms || 0, error: result.error || null });
        if (!result.ok) {
          stoppedAt = n;
          break;
        }
      }
      sendJson(res, 200, { ok: true, steps: results, stopped_at: stoppedAt });
      return;
    }
    if (restParts[0] === 'model' && method === 'GET') {
      if (project.steps['2'].status !== 'done') {
        sendJson(res, 200, { ok: false, error: '步骤 2 尚未完成' });
        return;
      }
      const file = state.files.get(`${project.id}:step2/model.json`);
      sendJson(res, 200, { ok: true, model: JSON.parse(file.toString('utf8')) });
      return;
    }
    if (restParts[0] === 'parts' && method === 'GET') {
      if (project.steps['3'].status !== 'done') {
        sendJson(res, 200, { ok: false, error: '步骤 3 尚未完成' });
        return;
      }
      const parts = JSON.parse(state.files.get(`${project.id}:step3/parts.json`).toString('utf8'));
      const exploded = JSON.parse(state.files.get(`${project.id}:step3/exploded.json`).toString('utf8'));
      sendJson(res, 200, { ok: true, parts, exploded });
      return;
    }
    if (restParts[0] === 'artifact' && method === 'GET') {
      const relpath = restParts
        .slice(1)
        .map((seg) => decodeURIComponent(seg))
        .join('/');
      if (!relpath || relpath.includes('..')) {
        sendJson(res, 400, { ok: false, error: '非法产物路径' });
        return;
      }
      const data = state.files.get(`${project.id}:${relpath}`);
      if (!data) {
        sendJson(res, 404, { ok: false, error: `产物不存在：${relpath}` });
        return;
      }
      const ext = path.extname(relpath).toLowerCase();
      res.writeHead(200, {
        'Content-Type': MIME[ext] || 'application/octet-stream',
        'Content-Length': data.length,
        'Access-Control-Allow-Origin': '*',
      });
      res.end(data);
      return;
    }
    if (rest === 'download/all' && method === 'GET') {
      sendJson(res, 404, { ok: false, error: 'mock 未实现 zip 打包（契约中为可选接口）' });
      return;
    }
    sendJson(res, 404, { ok: false, error: `mock 未实现：${method} ${pathname}` });
  }

  return { state, server };
}

/* ================================================================== */
/* 2. 测试主体                                                         */
/* ================================================================== */

async function main() {
  const core = await importWebModule('web/js/core.js');
  const apiModule = await importWebModule('web/js/api.js');

  /* ---------------------------------------------------------------- */
  section('1/4 静态资源与页面结构');

  const { state: mockState, server } = createMockServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;
  const getText = async (p) => {
    const res = await fetch(base + p);
    return { status: res.status, type: res.headers.get('content-type') || '', text: await res.text() };
  };
  const getBinary = async (p) => {
    const res = await fetch(base + p);
    const buffer = Buffer.from(await res.arrayBuffer());
    return { status: res.status, type: res.headers.get('content-type') || '', size: buffer.length, buffer };
  };

  const indexHtml = readText('web/index.html');
  const appJs = readText('web/app.js');
  const stylesCss = readText('web/styles.css');
  const coreJs = readText('web/js/core.js');
  const apiJs = readText('web/js/api.js');
  const viewerJs = readText('web/js/viewer3d.js');

  await test('GET / 返回工作台 HTML（200 + 品牌/标题）', async () => {
    const res = await getText('/');
    assert.equal(res.status, 200);
    assert.ok(res.type.includes('text/html'));
    assert.ok(res.text.includes('BeadVoxel'));
    assert.ok(res.text.includes('立体拼豆工作台'));
    // 六个步骤标题定义在 core.js 的 STEPS，由 app.js 渲染导航
    for (const title of ['AI 主体解析 · 六视图', '3D 立体建模', '拆件 · 爆炸图', '拼接顺序图', '零件排版图', '标准拼豆总图']) {
      assert.ok(coreJs.includes(title), `core.js 缺少步骤标题 ${title}`);
    }
    assert.ok(indexHtml.includes('六步工作流程'));
    assert.ok(indexHtml.includes('运行全部 6 步'));
    assert.ok(indexHtml.includes('AI 解析并生成六视图'));
  });

  await test('index.html 使用 importmap 映射本地 three（无 CDN）', async () => {
    assert.ok(indexHtml.includes('type="importmap"'));
    assert.ok(indexHtml.includes('"/vendor/three.module.js"'));
    assert.ok(indexHtml.includes('"three/addons/": "/vendor/addons/"'));
    assert.ok(!indexHtml.includes('unpkg.com'));
    assert.ok(!indexHtml.includes('cdn.jsdelivr'));
    assert.ok(!indexHtml.includes('cdnjs'));
  });

  await test('关键 DOM 元素齐全（顶栏/六步/六视图/抽屉/下载/日志）', async () => {
    const requiredIds = [
      'app',
      'topbar',
      'project-select',
      'btn-new-project',
      'btn-upload',
      'file-input',
      'btn-palette',
      'palette-count',
      'connector-vengi',
      'connector-blender',
      'btn-download',
      'download-menu',
      'btn-run-all',
      'btn-run-all-side',
      'source-card',
      'source-slots',
      'multi-slots',
      'source-mode-switch',
      'source-mode-hint',
      'source-mode-text',
      'sidebar-scroll',
      'btn-delete-project',
      'source-modeling',
      'slot-thumb-front',
      'slot-thumb-right',
      'slot-thumb-top',
      'slot-file-front',
      'slot-dims-right',
      'slot-suggest-right',
      'slot-suggest-top',
      'step-nav',
      'param-panel',
      'param-form',
      'run-panel',
      'run-log',
      'view-title',
      'step1-view',
      'step2-view',
      'step3-view',
      'step4-view',
      'step5-view',
      'step6-view',
      'ai-viewer',
      'ai-img',
      'step1-empty',
      'step1-analysis',
      'step1-provider',
      'step1-views',
      'step1-views-count',
      'step1-run-info',
      'step1-log',
      'step1-warnings',
      'step1-downloads',
      'step1-error',
      'viewer-3d',
      'front-view-wrap',
      'front-img',
      'step2-stats',
      'step2-colors',
      'step2-warn-card',
      'viewer-explode',
      'explode-slider',
      'explode-value',
      'explode-labels',
      'parts-list',
      'assembly-list',
      'step3-checks',
      'sequence-viewer',
      'sequence-img',
      'step4-empty',
      'step4-empty-text',
      'step4-principle',
      'sequence-stages',
      'sequence-count',
      'step4-checks',
      'step4-downloads',
      'step4-warn-card',
      'sheet-parts-viewer',
      'sheet-parts-img',
      'step5-info',
      'step5-downloads',
      'sheet-final-viewer',
      'sheet-final-img',
      'step6-views-card',
      'step6-views',
      'step6-checks',
      'step6-legend',
      'step6-total',
      'step6-downloads',
      'palette-drawer',
      'palette-text',
      'btn-apply-palette',
      'modal',
      'toast-host',
      'statusbar',
    ];
    for (const id of requiredIds) {
      assert.ok(indexHtml.includes(`id="${id}"`), `缺少 id="${id}"`);
    }
    // 三个上传槽位（front 必填 + right/top 可选）与方向提示
    for (const role of ['front', 'right', 'top']) {
      assert.ok(indexHtml.includes(`data-role="${role}"`), `缺少三视图槽位 data-role="${role}"`);
    }
    assert.ok(indexHtml.includes('data-remove-role="right"'));
    assert.ok(indexHtml.includes('data-upload-mode="three_view"'));
    assert.ok(indexHtml.includes('data-upload-mode="multi_view"'));
    assert.ok(indexHtml.includes('任意传图模式（≤6张）'));
    assert.ok(indexHtml.includes('id="multi-slots"'));
    assert.ok(indexHtml.includes('data-replace-role="top"'));
    assert.ok(indexHtml.includes('左=前脸 · 右=后脑'));
    assert.ok(indexHtml.includes('上=后脑 · 下=前脸'));
    assert.ok(indexHtml.includes('正面原图'));
    assert.ok(indexHtml.includes('必填'));
    assert.ok(indexHtml.includes('三视图'));
  });

  await test('index.html 引用的静态资源全部 200（同源相对路径）', async () => {
    assert.ok(indexHtml.includes('href="/styles.css"'));
    assert.ok(indexHtml.includes('src="/app.js"'));
    const referenced = new Set();
    const regex = /(?:href|src)="(\/(?!\/)[^"#]*)"/g;
    let match;
    while ((match = regex.exec(indexHtml))) referenced.add(match[1]);
    referenced.add('/styles.css');
    referenced.add('/app.js');
    for (const assetPath of referenced) {
      const res = await getBinary(assetPath);
      assert.equal(res.status, 200, `${assetPath} 应返回 200`);
      assert.ok(res.size > 0, `${assetPath} 不应为空`);
    }
  });

  await test('vendor three.js / OrbitControls 本地可加载', async () => {
    const three = await getBinary('/vendor/three.module.js');
    assert.equal(three.status, 200);
    assert.ok(three.size > 1_000_000, 'three.module.js 体积异常');
    const orbit = await getBinary('/vendor/addons/controls/OrbitControls.js');
    assert.equal(orbit.status, 200);
    assert.ok(orbit.size > 10_000);
    assert.ok(viewerJs.includes("from 'three/addons/controls/OrbitControls.js'"));
    assert.ok(viewerJs.includes("from 'three'"));
    assert.ok(viewerJs.includes('InstancedMesh'));
    // 3D 多方向爆炸：offset 经 dataOffsetToRender 映射后按滑杆系数乘算（含标签位置）
    assert.ok(viewerJs.includes('dataOffsetToRender'));
    assert.ok(viewerJs.includes('offsetRender[0] * explode') && viewerJs.includes('offsetRender[1] * explode') && viewerJs.includes('offsetRender[2] * explode'));
    assert.ok(viewerJs.includes('part.offsetRender[0] * k') && viewerJs.includes('part.offsetRender[1] * k') && viewerJs.includes('part.offsetRender[2] * k'));
    assert.ok(viewerJs.includes('baseLabel.x + part.offsetRender[0] * k'));
  });

  await test('JS 资源 200 且包含关键 API 路径', async () => {
    const app = await getText('/app.js');
    const coreRes = await getText('/js/core.js');
    const apiRes = await getText('/js/api.js');
    const viewerRes = await getText('/js/viewer3d.js');
    for (const res of [app, coreRes, apiRes, viewerRes]) assert.equal(res.status, 200);
    const apiSource = apiRes.text;
    for (const needle of [
      '/api/health',
      '/api/capabilities',
      '/api/palettes',
      '/api/projects',
      '/upload',
      '/settings',
      '/palette',
      '/step/',
      '/run-all',
      '/model',
      '/parts',
      '/artifact/',
    ]) {
      assert.ok(apiSource.includes(needle), `api.js 缺少接口片段 ${needle}`);
    }
    assert.ok(app.text.includes('运行全部'));
    assert.ok(app.text.includes('爆炸'));
    assert.ok(app.text.includes('同源'));
    // 步骤① AI 解析逻辑
    for (const needle of ['AI 解析并生成六视图', 'skipAiAndRun', 'loadAiData', 'renderAiStep', 'aiViewEntries', 'step1/ai/kit.json', 'step1/ai/views']) {
      assert.ok(app.text.includes(needle) || coreRes.text.includes(needle), `缺少 AI 步骤逻辑 ${needle}`);
    }
    assert.ok(coreRes.text.includes('AI 主体解析 · 六视图'));
    // 三视图上传/参数/实际建模模式
    for (const needle of ['openUploadPicker', 'removeSource', 'afterSourceChanged', 'views_mode', 'right_flip', 'top_flip', 'modelingInfo', 'sourceModeHint', 'modelingDisplayState']) {
      assert.ok(app.text.includes(needle), `app.js 缺少三视图逻辑 ${needle}`);
    }
    // model 未加载完成时不能直接报「旧版产物」，且加载完成后要重绘原图卡片
    assert.ok(app.text.includes('正在读取模型信息'));
    assert.ok(app.text.includes('三视图模式下深度由右视图/俯视图决定'));
    // 步骤2 v2 拆件展示
    for (const needle of ['decompInfo', 'countPartKinds', 'checkInterlockGraph', '内部中空已挖掉', '互锁图连通', '主板 / 锁条', '卡子 / 封边 / 键']) {
      assert.ok(app.text.includes(needle), `app.js 缺少 v2 拆件逻辑 ${needle}`);
    }
    // 步骤3 拼接顺序图 / 5 步
    // 上传模式切换 / 任意传图六方向
    for (const needle of ['setUploadMode', 'renderMultiSlots', 'moveSourceRole', 'preferredUploadRole', 'effectiveUploadMode', 'multi_view', 'MULTI_VIEW_MAX', 'SOURCE_ROLES', 'view_checks', 'countText', 'inferredViewLabel', '推定视图', '未使用']) {
      assert.ok(app.text.includes(needle), `app.js 缺少任意传图逻辑 ${needle}`);
    }
    assert.ok(stylesCss.includes('.mode-switch'));
    assert.ok(stylesCss.includes('.multi-slots'));
    assert.ok(stylesCss.includes('.multi-card'));
    for (const needle of ['loadSequenceData', 'normalizeSequence', 'sequenceDirLabel', 'stage-card', '反向拆卸', '运行全部 6 步']) {
      assert.ok(app.text.includes(needle), `app.js 缺少 5 步/顺序图逻辑 ${needle}`);
    }
    assert.ok(indexHtml.includes('顺序总图'));
    // v5/sequence 细粒度校验展示
    for (const needle of ['逐件插入校验', '方向向量异常', 'single_plane_ok', '壳体覆盖率', '梳齿：', 'right_deviation', 'inferred_views', 'stage-note']) {
      assert.ok(app.text.includes(needle), `app.js 缺少展示字段 ${needle}`);
    }
    assert.ok(app.text.includes('btn-sequence-overview'));
    // 深链 ?project=...&step=N 范围必须跟随 5 步（回归：曾写死 step <= 4 导致 step=5 回落步骤1）
    assert.ok(app.text.includes('step >= 1 && step <= STEPS.length'), '深链步骤上限应使用 STEPS.length');
    assert.ok(!/step\s*<=\s*4/.test(app.text), 'app.js 中不应再出现写死的 step <= 4');
    assert.ok(app.text.includes('STEP_BY_N[requested]'));
    assert.ok(indexHtml.includes('锁条/卡子/封边/键'));
    assert.ok(indexHtml.includes('各零件沿自身法向/轴向外移'));
    const loadModelStart = app.text.indexOf('async function loadModelData');
    const loadModelBlock = app.text.slice(loadModelStart, loadModelStart + 1600);
    assert.ok(loadModelBlock.includes('renderSourceCard()'), 'loadModelData 成功后应刷新原图卡片');
    assert.ok(loadModelBlock.includes("state.modelLoad = 'loaded'"));
    for (const needle of ['removeSource', 'role', 'uploadSource']) {
      assert.ok(apiRes.text.includes(needle), `api.js 缺少 ${needle}`);
    }
    assert.ok(stylesCss.includes('--bg'));
    assert.ok(stylesCss.includes('three-viewport'));
  });

  await test('侧栏固定 footer + 上传三栏紧凑结构（静态 DOM/CSS）', async () => {
    // HTML：run-panel 必须在 sidebar 内、但不在 sidebar-scroll 滚动区内（sidebar-scroll 先关闭）
    assert.ok(indexHtml.includes('id="sidebar-scroll"'));
    assert.ok(indexHtml.includes('id="btn-delete-project"'));
    assert.ok(indexHtml.includes('id="source-slots"'));
    assert.ok(indexHtml.includes('data-role="front"') && indexHtml.includes('data-role="right"') && indexHtml.includes('data-role="top"'));
    assert.ok(
      /<\/section>\s*<\/div>\s*<section id="run-panel"/s.test(indexHtml),
      'run-panel 应是 sidebar-scroll 的兄弟（不随上方内容滚动）',
    );
    const scrollPos = indexHtml.indexOf('id="sidebar-scroll"');
    const runPos = indexHtml.indexOf('id="run-panel"');
    const asideEnd = indexHtml.indexOf('</aside>');
    assert.ok(scrollPos < runPos && runPos < asideEnd, 'run-panel 顺序异常');
    // CSS：sidebar 不滚动，滚动交给 sidebar-scroll；run-panel 固定为 footer
    assert.ok(/#sidebar\s*\{[^}]*overflow:\s*hidden/s.test(stylesCss), '#sidebar 需要 overflow:hidden');
    assert.ok(/\.sidebar-scroll\s*\{[^}]*flex:\s*1/s.test(stylesCss), '.sidebar-scroll 需要 flex:1');
    assert.ok(/\.sidebar-scroll\s*\{[^}]*overflow-y:\s*auto/s.test(stylesCss), '.sidebar-scroll 需要内部滚动');
    assert.ok(/\.run-panel\s*\{[^}]*flex:\s*none/s.test(stylesCss), '.run-panel 需要固定不滚动 flex:none');
    // 底部全流程只保留进度条 + 运行全部按钮（不展示日志等细节）
    assert.ok(indexHtml.includes('id="run-progress-wrap"'), 'footer 需要进度条');
    assert.ok(indexHtml.includes('id="btn-run-all-side"'), 'footer 需要运行全部按钮');
    assert.ok(!indexHtml.includes('id="btn-toggle-run-log"'), 'footer 不应再有日志开关');
    assert.ok(indexHtml.includes('id="run-log"'), '日志容器保留作内部调试容器');
    assert.ok(/\.run-log\s*\{[^}]*display:\s*none/s.test(stylesCss), '日志容器不展示');
    assert.ok(!/\.run-panel\.log-open/.test(stylesCss), '不再有日志展开样式');
    // CSS：三槽同一行三列，窄宽折行 2/1 列
    assert.ok(/\.source-slots\s*\{[^}]*grid-template-columns:\s*repeat\(3/s.test(stylesCss), 'source-slots 需要三栏 grid');
    assert.ok(/\.source-slots\s*\{[^}]*gap:\s*6px/s.test(stylesCss));
    assert.ok(/@media \(max-width: 760px\)[\s\S]*?\.source-slots\s*\{[^}]*repeat\(2/s.test(stylesCss), '窄宽需要 2 列折行');
    assert.ok(/@media \(max-width: 520px\)[\s\S]*?\.source-slots\s*\{[^}]*1fr/s.test(stylesCss), '超窄需要单列');
    // 紧凑高度：缩略图 52px、隐藏 source-grid/建议文本
    assert.ok(/\.slot-thumb\s*\{[^}]*height:\s*52px/s.test(stylesCss));
    assert.ok(/\.slot-suggest\s*\{[^}]*display:\s*none/s.test(stylesCss));
    assert.ok(!indexHtml.includes('id="source-grid"'), '紧凑布局下应移除 source-grid 行');
  });

  await test('iframe 面板铺满：html/body → #app → #workspace 100% 高度链 + client ResizeObserver', async () => {
    // 前端自己的高度链
    assert.ok(/html,\s*body\s*\{[^}]*height:\s*100%/s.test(stylesCss), 'html/body 需要 height:100%');
    assert.ok(/#app\s*\{[^}]*height:\s*100dvh/s.test(stylesCss), '#app 需要 100dvh');
    assert.ok(/#app\s*\{[^}]*min-height:\s*100%/s.test(stylesCss), '#app 需要 min-height:100% 兜底');
    assert.ok(/#workspace\s*\{[^}]*flex:\s*1/s.test(stylesCss), '#workspace 需要 flex:1');
    assert.ok(/#workspace\s*\{[^}]*min-height:\s*0/s.test(stylesCss), '#workspace 需要 min-height:0（防溢出空白）');
    assert.ok(/#sidebar\s*\{[^}]*overflow:\s*hidden/s.test(stylesCss), '#sidebar 自身不滚动');
    assert.ok(/\.sidebar-scroll\s*\{[^}]*overflow-y:\s*auto/s.test(stylesCss), '.sidebar-scroll 需要内部滚动');
    // DSH 插件面板（lib/client.js）用 ResizeObserver 量父容器 + fixed 兜底铺满 iframe
    const clientJs = readText('lib/client.js');
    assert.ok(clientJs.includes('ResizeObserver'), 'client.js 需要 ResizeObserver 测量父容器');
    assert.ok(clientJs.includes("node.style.position = 'fixed'"), 'client.js 需要 fixed 兜底铺满主面板');
    assert.ok(clientJs.includes('Math.max(240, avail)'), 'client.js 需要最小高度兜底');
    assert.ok(clientJs.includes("window.addEventListener('resize'"), 'client.js 需要窗口 resize 重算');
    assert.ok(/\.bvx-frame\{[^}]*width:100%;height:100%/s.test(clientJs), 'iframe 需要 100% 宽高');
  });

  await test('前端资源无外部 CDN / 绝对域名请求', async () => {
    for (const [name, source] of [
      ['index.html', indexHtml],
      ['app.js', appJs],
      ['styles.css', stylesCss],
      ['core.js', coreJs],
      ['api.js', apiJs],
      ['viewer3d.js', viewerJs],
    ]) {
      // 唯一允许的 http URL 是 SVG 命名空间
      const withoutSvgNs = source.replace(/http:\/\/www\.w3\.org\/2000\/svg/g, '');
      assert.ok(!/https?:\/\//.test(withoutSvgNs), `${name} 出现外部 URL`);
      assert.ok(!/\/\/cdn\./i.test(source), `${name} 出现 CDN 引用`);
    }
    assert.ok(!/127\.0\.0\.1|localhost/.test(apiJs), 'api.js 不应写死域名');
  });

  await test('全部前端 JS 通过 node --check 语法检查', async () => {
    const files = ['web/app.js', 'web/js/core.js', 'web/js/api.js', 'web/js/viewer3d.js'];
    for (const file of files) {
      const result = spawnSync(NODE_BIN, ['--check', path.join(ROOT, file)], { encoding: 'utf8' });
      assert.equal(result.status, 0, `${file} 语法错误：${result.stderr}`);
    }
  });

  /* ---------------------------------------------------------------- */
  section('2/4 core.js 纯逻辑（data → 渲染 / 门禁 / 色号表 / 校验）');

  const samplePalette = [
    { code: 'A1', hex: '#FFF4AC' },
    { code: 'E12', hex: '#D5C0C5' },
    { code: 'G18', hex: '#D087B1' },
  ];
  const sampleModel = {
    version: 1,
    size: { w: 4, h: 3, d: 2 },
    axis: { x: 'right', y: 'front→back', z: 'up' },
    grid: { max_grid: 4, mode: 'relief', depth: 2 },
    palette: samplePalette,
    voxels: [
      [0, 0, 0, 0],
      [1, 0, 0, 1],
      [0, 1, 0, 2],
      [0, 0, 1, 1],
      [3, 2, 1, 2],
    ],
    front: [[0, 1, -1, -1], [2, -1, -1, -1]],
    stats: {
      beads_total: 5,
      colors_used: 3,
      by_color: [
        { code: 'E12', hex: '#D5C0C5', count: 2 },
        { code: 'A1', hex: '#FFF4AC', count: 2 },
        { code: 'G18', hex: '#D087B1', count: 1 },
      ],
      grid: { w: 4, h: 3 },
      depth: 2,
      boards_estimate: 1,
      bead_mm: 5.0,
    },
    warnings: [],
  };

  await test('buildVoxelScene：数据→渲染坐标映射 / 颜色 / 包围盒', async () => {
    const built = core.buildVoxelScene(sampleModel);
    assert.equal(built.voxels.length, 5);
    assert.equal(built.skipped, 0);
    const first = built.voxels[0];
    // 数据 (0,0,0) → 渲染格心 (0.5, 0.5, 0.5)
    assert.equal(first.x, 0.5);
    assert.equal(first.y, 0.5);
    assert.equal(first.z, 0.5);
    assert.equal(first.hex, '#FFF4AC');
    // 数据 (0,0,1)：y(深度)0、z(上)1 → 渲染 (0.5, 1.5, 0.5)
    const up = built.voxels.find((v) => v.ix === 0 && v.iz === 1);
    assert.equal(up.y, 1.5);
    assert.equal(up.z, 0.5);
    assert.deepEqual(built.bounds.min, [0, 0, 0]);
    assert.deepEqual(built.bounds.max, [4, 2, 3]);
  });

  await test('buildVoxelScene：非法体素被跳过并产生警告', async () => {
    const broken = {
      ...sampleModel,
      voxels: [[0, 0, 0, 0], [0.5, 0, 0, 1], [1, 1, 1, 99], [9, 0, 0, 1]],
    };
    const built = core.buildVoxelScene(broken);
    // 浮点坐标被跳过；调色板下标非法时用占位灰渲染（计入 skipped + 警告）；越界体素照常渲染并警告
    assert.equal(built.voxels.length, 3);
    assert.equal(built.skipped, 2);
    assert.ok(built.warnings.length >= 1);
    assert.ok(built.warnings.some((w) => w.includes('超出')));
  });

  await test('partVoxels：XZ 平面件 row0=最大 z、col0=最小 x', async () => {
    const part = {
      plane: 'XZ',
      cols: 3,
      rows: 2,
      origin: [5, 2, 9],
      grid: [
        [0, -1, 2],
        [1, 1, -1],
      ],
    };
    const voxels = core.partVoxels(part);
    assert.equal(voxels.length, 4);
    const topLeft = voxels.find((v) => v.idx === 0);
    assert.deepEqual([topLeft.x, topLeft.y, topLeft.z], [5, 2, 9]);
    const bottomLeft = voxels.find((v) => v.idx === 1);
    assert.deepEqual([bottomLeft.x, bottomLeft.y, bottomLeft.z], [5, 2, 8]);
    const topRight = voxels.find((v) => v.idx === 2);
    assert.deepEqual([topRight.x, topRight.y, topRight.z], [7, 2, 9]);
  });

  await test('partVoxels：YROD 销件横向/纵向两种写法都支持', async () => {
    const horizontal = core.partVoxels({
      plane: 'YROD',
      cols: 3,
      rows: 1,
      origin: [2, 0, 4],
      grid: [[0, 1, 0]],
    });
    assert.deepEqual(
      horizontal.map((v) => [v.x, v.y, v.z]),
      [
        [2, 0, 4],
        [2, 1, 4],
        [2, 2, 4],
      ],
    );
    const vertical = core.partVoxels({
      plane: 'YROD',
      cols: 1,
      rows: 3,
      origin: [2, 0, 4],
      grid: [[0], [1], [0]],
    });
    assert.deepEqual(vertical.map((v) => v.y), [0, 1, 2]);
  });

  await test('resolvePartPalette：局部下标（localPalette 计数吻合）', async () => {
    const part = {
      grid: [
        [0, 1],
        [2, -1],
      ],
      localPalette: [
        { code: 'A1', hex: '#FFF4AC', count: 1 },
        { code: 'E12', hex: '#D5C0C5', count: 1 },
        { code: 'G18', hex: '#D087B1', count: 1 },
      ],
    };
    const resolved = core.resolvePartPalette(part, samplePalette);
    assert.equal(resolved.mode, 'local');
    assert.equal(resolved.palette[1].hex, '#D5C0C5');
  });

  await test('resolvePartPalette：grid 下标超出局部表时退回全局调色板', async () => {
    const part = {
      grid: [[2, 2]],
      localPalette: [{ code: 'E12', hex: '#D5C0C5', count: 2 }],
    };
    const resolved = core.resolvePartPalette(part, samplePalette);
    assert.equal(resolved.mode, 'global');
    assert.equal(resolved.palette[2].hex, '#D087B1');
    assert.ok(resolved.warnings.length >= 1);
  });

  await test('resolvePartPalette：真实后端 localPalette[].p 全局下标映射', async () => {
    // server/pipeline/parts_build.py 的真实结构：grid 存全局调色板下标，
    // localPalette 按用量排序并带 p=全局下标。必须按 p 映射，不能按局部顺序。
    const part = {
      grid: [
        [2, 5],
        [5, -1],
      ],
      localPalette: [
        { code: 'F10', hex: '#8A4526', symbol: 'A', count: 2, p: 5 },
        { code: 'G17', hex: '#78524B', symbol: 'B', count: 1, p: 2 },
      ],
    };
    const resolved = core.resolvePartPalette(part, samplePalette);
    assert.equal(resolved.mode, 'global');
    // 有 model palette 时直接用全局表；grid=5 应取 model palette[5]（不存在时用 p 表兜底）
    const map = core.resolvePartPalette(
      { ...part, localPalette: part.localPalette.filter((e) => e.p < 3) },
      samplePalette,
    );
    assert.equal(map.mode, 'global');
    assert.equal(map.palette[2].hex, '#D087B1');
  });

  await test('大模型（9216 体素）buildVoxelScene 不展开参数、不爆栈', async () => {
    const W = 48;
    const H = 48;
    const D = 4;
    const palette = [{ code: 'A1', hex: '#FFFFFF' }, { code: 'A2', hex: '#000000' }];
    const voxels = [];
    for (let y = 0; y < D; y += 1) {
      for (let z = 0; z < H; z += 1) {
        for (let x = 0; x < W; x += 1) voxels.push([x, y, z, (x + z) % 2]);
      }
    }
    const big = core.buildVoxelScene({
      size: { w: W, h: H, d: D },
      palette,
      voxels,
      stats: { beads_total: voxels.length },
    });
    assert.equal(big.voxels.length, W * H * D);
    assert.deepEqual(big.bounds.min, [0, 0, 0]);
    assert.deepEqual(big.bounds.max, [W, H, D]);
    // 再跑一次零件解析路径（explode 的大型零件）
    const fakePart = {
      id: 'BIG',
      plane: 'XZ',
      origin: [0, 0, H - 1],
      cols: W,
      rows: H,
      grid: Array.from({ length: H }, (_, row) => Array.from({ length: W }, (_, col) => (row + col) % 2)),
      localPalette: [
        { code: 'A1', hex: '#FFFFFF', count: W * H / 2 },
        { code: 'A2', hex: '#000000', count: W * H / 2 },
      ],
    };
    const built = core.buildExplodeParts({ parts: [fakePart] }, { parts: [] }, null);
    assert.equal(built[0].beads, W * H);
  });

  await test('resolvePartPalette：缺少调色板时安全降级', async () => {
    const resolved = core.resolvePartPalette({ grid: [[0]] }, []);
    assert.equal(resolved.mode, 'fallback');
    assert.equal(resolved.palette.length, 0);
  });

  const partsDoc = {
    version: 1,
    parts: [
      {
        id: 'P01',
        name: '前层 0（XZ）',
        plane: 'XZ',
        layer: 0,
        qty: 1,
        cols: 3,
        rows: 2,
        origin: [0, 0, 1],
        grid: [
          [0, 1, -1],
          [1, -1, -1],
        ],
        localPalette: [
          { code: 'A1', hex: '#FFF4AC', count: 1 },
          { code: 'E12', hex: '#D5C0C5', count: 2 },
        ],
        assembleOrder: 1,
      },
      {
        id: 'N1',
        name: '贯穿销 1',
        plane: 'YROD',
        layer: null,
        qty: 1,
        cols: 2,
        rows: 1,
        origin: [1, 0, 0],
        grid: [[0, 1]],
        localPalette: [
          { code: 'A1', hex: '#FFF4AC', count: 1 },
          { code: 'E12', hex: '#D5C0C5', count: 1 },
        ],
        assembleOrder: 0,
      },
    ],
    stats: { parts_total: 2, beads_total: 5 },
  };
  const explodedDoc = {
    version: 1,
    parts: [
      { id: 'P01', kind: 'plate', offset: [0, -6, 0], order: 1 },
      { id: 'N1', kind: 'pin', offset: [0, -2, 0], order: 0 },
    ],
    camera: { target: [2, 1, 1], distance: 30 },
    assembly: [{ step: 1, text: '先穿销', parts: ['N1'] }],
  };

  await test('buildExplodeParts：每件体素数 / 偏移 / 装配顺序', async () => {
    const parts = core.buildExplodeParts(partsDoc, explodedDoc, null);
    assert.equal(parts.length, 2);
    const plate = parts.find((p) => p.id === 'P01');
    const pin = parts.find((p) => p.id === 'N1');
    assert.equal(plate.beads, 3);
    assert.equal(pin.beads, 2);
    assert.equal(pin.kind, 'pin');
    assert.deepEqual(plate.offset, [0, -6, 0]);
    assert.deepEqual(pin.offset, [0, -2, 0]);
    assert.equal(plate.order, 1);
    assert.equal(pin.order, 0);
  });

  await test('v2 零件 enum：PART_KIND_LABELS / normalizePartKind 兼容旧 plate/pin', async () => {
    assert.equal(core.PART_KIND_LABELS.panel, '主板');
    assert.equal(core.PART_KIND_LABELS.tie, '锁条');
    assert.equal(core.PART_KIND_LABELS.clip, '卡子');
    assert.equal(core.PART_KIND_LABELS.edge, '封边');
    assert.equal(core.PART_KIND_LABELS.key, '键');
    assert.equal(core.PART_KIND_LABELS.plate, '平板件');
    assert.equal(core.PART_KIND_LABELS.pin, '贯穿销');
    assert.equal(core.partKindLabel('panel'), '主板');
    assert.equal(core.partKindLabel('unknown-kind'), 'unknown-kind');
    assert.equal(core.normalizePartKind({ kind: 'tie', plane: 'YZ' }, null), 'tie');
    assert.equal(core.normalizePartKind({ plane: 'YZ' }, { kind: 'clip' }), 'clip');
    assert.equal(core.normalizePartKind({ plane: 'YROD' }, {}), 'pin'); // v1 兼容
    assert.equal(core.normalizePartKind({ plane: 'XZ' }, {}), 'plate'); // v1 兼容
    assert.equal(core.normalizePartKind({ kind: 'bogus', plane: 'XZ' }, null), 'plate');
  });

  await test('normalizeInterlocks / normalizeInsertDir 容错', async () => {
    const links = core.normalizeInterlocks([
      { with: 'P02', type: 'comb', seam: 4, teeth: 2 },
      { with: 3 },
      null,
      'bad',
    ]);
    assert.equal(links.length, 2);
    assert.equal(links[0].with, 'P02');
    assert.equal(links[0].seam, 4);
    assert.equal(links[1].with, '3');
    assert.deepEqual(core.normalizeInterlocks(undefined), []);
    assert.deepEqual(core.normalizeInsertDir([0, -1, 0]), [0, -1, 0]);
    assert.equal(core.normalizeInsertDir([0, 0, 0]), null);
    assert.equal(core.normalizeInsertDir('bad'), null);
  });

  await test('decompInfo：v2 解析 / v1 缺失返回 null / 部分字段容错', async () => {
    const decomp = core.decompInfo({
      decomp: {
        mode: 'box_shell',
        hollow_removed: 45,
        shell_beads: 601,
        panels: 6,
        ties: 2,
        clips: 3,
        edges: 4,
        keys: 1,
        interlock_edges: 14,
      },
    });
    assert.ok(decomp);
    assert.equal(decomp.mode, 'box_shell');
    assert.equal(decomp.hollow_removed, 45);
    assert.equal(decomp.shell_beads, 601);
    assert.equal(decomp.total_parts, 16);
    assert.equal(decomp.interlock_edges, 14);
    assert.equal(core.decompInfo({ parts: [] }), null); // v1
    assert.equal(core.decompInfo({ decomp: {} }), null);
    const partial = core.decompInfo({ decomp: { shell_beads: '12', hollow_removed: 'x' } });
    assert.equal(partial.shell_beads, 12);
    assert.equal(partial.hollow_removed, null);
    assert.equal(partial.mode, 'box_shell');
  });

  await test('buildExplodeParts v2：kind 透传 / interlocks / insert_dir / 3D offset', async () => {
    const v2parts = {
      version: 2,
      decomp: { mode: 'box_shell', hollow_removed: 0, shell_beads: 5, panels: 1, ties: 1, clips: 1, edges: 0, keys: 0, interlock_edges: 2 },
      parts: [
        {
          id: 'P01',
          name: '顶板（XY）',
          kind: 'panel',
          plane: 'XY',
          origin: [0, 0, 1],
          cols: 2,
          rows: 1,
          grid: [[0, 1]],
          localPalette: [{ code: 'A1', hex: '#FFF4AC', count: 1 }, { code: 'E12', hex: '#D5C0C5', count: 1 }],
          insert_dir: [0, 0, 1],
          interlocks: [{ with: 'P02', type: 'comb', seam: 2, teeth: 1 }],
        },
        {
          id: 'P02',
          name: '右锁条（YZ）',
          kind: 'tie',
          plane: 'YZ',
          origin: [1, 0, 1],
          cols: 1,
          rows: 2,
          grid: [[0], [1]],
          localPalette: [{ code: 'A1', hex: '#FFF4AC', count: 1 }, { code: 'E12', hex: '#D5C0C5', count: 1 }],
          insert_dir: [0, 1, 0],
          interlocks: [{ with: 'P01', type: 'comb', seam: 2, teeth: 1 }, { with: 'P03', type: 'clip', seam: 1, teeth: 1 }],
        },
        {
          id: 'P03',
          name: '卡子',
          kind: 'clip',
          plane: 'XZ',
          origin: [0, 0, 1],
          cols: 1,
          rows: 1,
          grid: [[0]],
          localPalette: [{ code: 'A1', hex: '#FFF4AC', count: 1 }],
          insert_dir: [1, 0, 0],
          interlocks: [{ with: 'P02', type: 'clip', seam: 1, teeth: 1 }],
        },
      ],
    };
    const v2exploded = {
      version: 2,
      gap: 2.5,
      parts: [
        { id: 'P01', kind: 'panel', offset: [0, -4, 2], order: 1 },
        { id: 'P02', kind: 'tie', offset: [6, 0, 0], order: 2 },
        { id: 'P03', kind: 'clip', offset: [0, 0, -5], order: 3 },
      ],
    };
    const built = core.buildExplodeParts(v2parts, v2exploded, null);
    assert.equal(built.length, 3);
    assert.deepEqual(built.map((p) => p.kind), ['panel', 'tie', 'clip']);
    assert.deepEqual(built.map((p) => p.kindLabel), ['主板', '锁条', '卡子']);
    assert.equal(built[0].interlockCount, 1);
    assert.equal(built[1].interlockCount, 2);
    assert.deepEqual(built[0].insertDir, [0, 0, 1]);
    assert.deepEqual(built[1].offset, [6, 0, 0]);
    assert.deepEqual(core.dataOffsetToRender(built[1].offset), [6, 0, 0]);
    assert.deepEqual(core.dataOffsetToRender([0, -4, 2]), [0, 2, -4]);
    const graph = core.checkInterlockGraph(built);
    assert.equal(graph.connected, true);
    assert.equal(graph.edges, 2);
  });

  await test('partVoxels：YZ 方向（x 层 / col→y / row→z 递减）', async () => {
    const voxels = core.partVoxels({
      plane: 'YZ',
      origin: [3, 1, 5],
      cols: 2,
      rows: 2,
      grid: [
        [7, 8],
        [9, -1],
      ],
    });
    const cells = voxels.map((v) => [v.x, v.y, v.z, v.idx]);
    assert.deepEqual(cells, [
      [3, 1, 5, 7],
      [3, 2, 5, 8],
      [3, 1, 4, 9],
    ]);
  });

  await test('partVoxels：XY 方向（z 层 / row 0 = 最前 y_min）', async () => {
    const voxels = core.partVoxels({
      plane: 'XY',
      origin: [2, 1, 7],
      cols: 2,
      rows: 2,
      grid: [
        [0, 1],
        [2, -1],
      ],
    });
    const cells = voxels.map((v) => [v.x, v.y, v.z, v.idx]);
    assert.deepEqual(cells, [
      [2, 1, 7, 0],
      [3, 1, 7, 1],
      [2, 2, 7, 2],
    ]);
  });

  await test('checkInterlockGraph：连通 / 孤立 / 未知引用', async () => {
    const connected = core.checkInterlockGraph([
      { id: 'A', interlocks: [{ with: 'B' }] },
      { id: 'B', interlocks: [{ with: 'A' }, { with: 'C' }] },
      { id: 'C', interlocks: [{ with: 'B' }] },
    ]);
    assert.equal(connected.parts, 3);
    assert.equal(connected.edges, 2);
    assert.equal(connected.connected, true);
    const isolated = core.checkInterlockGraph([
      { id: 'A', interlocks: [{ with: 'B' }] },
      { id: 'B', interlocks: [{ with: 'A' }] },
      { id: 'D', interlocks: [] },
    ]);
    assert.equal(isolated.connected, false);
    assert.deepEqual(isolated.isolated, ['D']);
    const missing = core.checkInterlockGraph([
      { id: 'A', interlocks: [{ with: 'X' }] },
      { id: 'B', interlocks: [] },
    ]);
    assert.deepEqual(missing.missingRefs, ['X']);
  });

  await test('checkPartsAssembly：v2 用 decomp.shell_beads；v1 用模型颗数', async () => {
    const v2doc = {
      decomp: { mode: 'box_shell', hollow_removed: 5, shell_beads: 4 },
      parts: [
        { plane: 'XZ', origin: [0, 0, 1], grid: [[0, 1], [2, 1]] },
      ],
    };
    const model = { size: { w: 3, h: 2, d: 2 }, stats: { beads_total: 9 }, voxels: [] };
    const v2check = core.checkPartsAssembly(v2doc, model);
    assert.equal(v2check.beads, 4);
    assert.equal(v2check.expected, 4);
    assert.equal(v2check.expectedSource, 'shell');
    assert.equal(v2check.hollowRemoved, 5);
    assert.equal(v2check.matches, true);
    const v1check = core.checkPartsAssembly(
      { parts: [{ plane: 'XZ', origin: [0, 0, 1], grid: [[0, 1], [2, 1]] }] },
      model,
    );
    assert.equal(v1check.expected, 9);
    assert.equal(v1check.expectedSource, 'model');
    assert.equal(v1check.matches, false);
  });

  await test('v1 旧数据优雅降级：无 kind/decomp/interlocks 也可渲染', async () => {
    const v1 = makeSampleParts(makeSampleModel().model, 2, 1);
    assert.equal(core.decompInfo(v1.parts), null);
    const built = core.buildExplodeParts(v1.parts, v1.exploded, makeSampleModel().model);
    assert.ok(built.length > 0);
    assert.ok(built.every((part) => part.kind === 'plate' || part.kind === 'pin'));
    assert.ok(built.every((part) => part.kindLabel));
    assert.ok(built.every((part) => part.interlockCount === 0));
    const graph = core.checkInterlockGraph(built);
    assert.equal(graph.edges, 0);
    assert.equal(graph.connected, false); // v1 无互锁数据，前端显示「未找到互锁连接记录」警告
  });

  await test('explodeShift：滑杆系数只缩放显示位移', async () => {
    assert.deepEqual(core.explodeShift(explodedDoc, 'P01', 1), [0, -6, 0]);
    assert.deepEqual(core.explodeShift(explodedDoc, 'P01', 0.5), [0, -3, 0]);
    assert.deepEqual(core.explodeShift(explodedDoc, 'P01', 0), [0, 0, 0]);
    assert.deepEqual(core.explodeShift(explodedDoc, '缺失件', 1), [0, 0, 0]);
  });

  await test('dataOffsetToRender / explodedCamera：数据坐标→three 坐标', async () => {
    assert.deepEqual(core.dataOffsetToRender([1, -9, 2]), [1, 2, -9]);
    const cam = core.explodedCamera(explodedDoc);
    assert.deepEqual(cam.target, [2, 1, 1]);
    assert.equal(cam.distance, 30);
  });

  await test('checkPartsAssembly：颗数守恒 / 无重复 / 无越界', async () => {
    const model = { size: { w: 3, h: 2, d: 2 }, stats: { beads_total: 5 }, voxels: new Array(5).fill([0, 0, 0, 0]) };
    const check = core.checkPartsAssembly(partsDoc, model);
    assert.equal(check.beads, 5);
    assert.equal(check.matches, true);
    assert.equal(check.duplicates.length, 0);
    assert.equal(check.outside.length, 0);
  });

  await test('checkPartsAssembly：能发现重复占格与越界', async () => {
    const dupDoc = {
      parts: [
        { plane: 'XZ', origin: [0, 0, 0], grid: [[0]] },
        { plane: 'XZ', origin: [0, 0, 0], grid: [[0]] },
      ],
    };
    const model = { size: { w: 1, h: 1, d: 1 }, stats: { beads_total: 1 } };
    const check = core.checkPartsAssembly(dupDoc, model);
    assert.equal(check.beads, 2);
    assert.equal(check.duplicates.length, 1);
    assert.equal(check.matches, false);
  });

  await test('三视图来源归一化 projectSources：sources 优先，旧项目 source 兜底', async () => {
    const legacy = { source: { file: 'source.png', w: 512, h: 512 }, steps: {} };
    assert.equal(core.projectSources(legacy).front.file, 'source.png');
    assert.equal(core.projectSources(legacy).right, undefined);
    const modern = {
      source: { file: 'source_front.png', w: 512, h: 512 },
      sources: {
        front: { file: 'source_front.png', w: 512, h: 512 },
        right: { file: 'source_right.png', w: 300, h: 512 },
      },
      steps: {},
    };
    const got = core.projectSources(modern);
    assert.deepEqual(Object.keys(got).sort(), ['front', 'right']);
    assert.equal(got.right.file, 'source_right.png');
  });

  await test('sourceModeHint：无图 / 单图 / 三视图 / 强制三视图缺失', async () => {
    assert.equal(core.sourceModeHint(null, {}).intended, 'none');
    const frontOnly = { sources: { front: { file: 'source_front.png' } } };
    assert.equal(core.sourceModeHint(frontOnly, { views_mode: 'auto' }).intended, 'single');
    assert.equal(core.sourceModeHint(frontOnly, { views_mode: 'single' }).intended, 'single');
    assert.equal(core.sourceModeHint(frontOnly, { views_mode: 'three_view' }).intended, 'three_view_missing');
    const withSide = {
      sources: {
        front: { file: 'source_front.png' },
        right: { file: 'source_right.png' },
      },
    };
    const hint = core.sourceModeHint(withSide, { views_mode: 'auto' });
    assert.equal(hint.intended, 'three_view');
    assert.deepEqual(hint.views, ['front', 'right']);
    assert.equal(hint.hasSide, true);
    assert.equal(core.sourceModeHint(withSide, { views_mode: 'single' }).intended, 'single');
  });

  await test('auto 模式自动多视图：back/left/bottom 或 ≥4 视图', async () => {
    const f = { file: 'x.png' };
    assert.equal(core.autoMultiView({ front: f, right: f, top: f }), false);
    assert.equal(core.autoMultiView({ front: f, back: f }), true); // 出现背面
    assert.equal(core.autoMultiView({ front: f, left: f }), true);
    assert.equal(core.autoMultiView({ front: f, bottom: f }), true);
    assert.equal(core.autoMultiView({ front: f, right: f, top: f, back: f }), true); // ≥4 也 true
    const settings = { views_mode: 'auto' };
    const autoThree = core.sourceModeHint({ sources: { front: f, right: f, top: f }, settings }, settings);
    assert.equal(autoThree.intended, 'three_view');
    assert.equal(autoThree.uploadMode, 'three_view');
    const autoMulti = core.sourceModeHint({ sources: { front: f, back: f, right: f, top: f }, settings }, settings);
    assert.equal(autoMulti.intended, 'multi_view');
    // 显式 three_view 优先，不因 back 触发 multi
    const forcedThree = core.sourceModeHint(
      { sources: { front: f, back: f, right: f }, settings: { views_mode: 'three_view' } },
      { views_mode: 'three_view' },
    );
    assert.equal(forcedThree.intended, 'three_view');
    // 视图校验字段（可选展示）：只检查 core 不伪造即可
    const info = core.modelingInfo({
      modeling: { mode: 'multi_view', views: ['front', 'left', 'top'], grid: { w: 8, h: 9, d: 5 } },
    });
    assert.equal(info.views.length, 3);
  });

  await test('modelingInfo：归一化 model.modeling（缺省/three_view/single）', async () => {
    assert.equal(core.modelingInfo({}), null);
    assert.equal(core.modelingInfo({ modeling: { mode: 'bogus' } }), null);
    const info = core.modelingInfo({
      modeling: { mode: 'three_view', views: ['front', 'right', 'bad'], grid: { w: 27, h: 29, d: 7 } },
    });
    assert.equal(info.mode, 'three_view');
    assert.deepEqual(info.views, ['front', 'right']);
    assert.deepEqual(info.grid, { w: 27, h: 29, d: 7 });
    const single = core.modelingInfo({ modeling: { mode: 'single', views: ['front'] } });
    assert.equal(single.mode, 'single');
    assert.equal(single.grid, null);
  });

  await test('modelingDisplayState：加载顺序状态机（不再误报旧版产物）', async () => {
    const threeViewModel = {
      modeling: { mode: 'three_view', views: ['front', 'right', 'top'], grid: { w: 24, h: 30, d: 10 } },
    };
    // 已拿到 model.modeling：任何加载状态都显示实际模式
    assert.equal(
      core.modelingDisplayState({ model: threeViewModel, modelLoad: 'idle', step1Done: true }).kind,
      'actual',
    );
    assert.equal(
      core.modelingDisplayState({ model: threeViewModel, modelLoad: 'loading', step1Done: true }).kind,
      'actual',
    );
    // 步骤1 已完成、model 尚未加载：不能直接报「旧版产物」
    assert.equal(core.modelingDisplayState({ model: null, modelLoad: 'loading', step1Done: true }).kind, 'loading');
    assert.equal(core.modelingDisplayState({ model: null, modelLoad: 'idle', step1Done: true }).kind, 'unloaded');
    // 模型已加载但没有 modeling 字段 → 才是旧版产物
    const legacyModel = { voxels: [], stats: {} };
    assert.equal(core.modelingDisplayState({ model: legacyModel, modelLoad: 'loaded', step1Done: true }).kind, 'legacy');
    // 其他边界
    assert.equal(core.modelingDisplayState({ model: null, modelLoad: 'error', step1Done: true }).kind, 'error');
    assert.equal(core.modelingDisplayState({ model: null, modelLoad: 'loaded', step1Done: false }).kind, 'idle');
  });

  await test('任意传图：六方向 SOURCE_ROLES / uploadModeOf / projectSources', async () => {
    assert.equal(core.SOURCE_ROLES.length, 6);
    assert.deepEqual(core.MULTI_VIEW_ROLES, ['front', 'back', 'left', 'right', 'top', 'bottom']);
    assert.equal(core.MULTI_VIEW_MAX, 6);
    assert.deepEqual(core.THREE_VIEW_ROLES, ['front', 'right', 'top']);
    assert.equal(core.sourceRoleLabel('front'), '正面');
    assert.equal(core.sourceRoleLabel('back'), '背面');
    assert.equal(core.sourceRoleLabel('left'), '左视');
    assert.equal(core.sourceRoleLabel('right'), '右视');
    assert.equal(core.sourceRoleLabel('top'), '俯视');
    assert.equal(core.sourceRoleLabel('bottom'), '仰视');
    assert.equal(core.uploadModeOf({ views_mode: 'multi_view' }), 'multi_view');
    assert.equal(core.uploadModeOf({ views_mode: 'three_view' }), 'three_view');
    assert.equal(core.uploadModeOf({ views_mode: 'auto' }), 'three_view');
    assert.equal(core.uploadModeOf(null), 'three_view');
    const meta = {
      sources: {
        back: { file: 'source_back.png' },
        left: { file: 'source_left.png' },
        bottom: { file: 'source_bottom.png' },
      },
      settings: { views_mode: 'multi_view' },
    };
    assert.deepEqual(Object.keys(core.projectSources(meta)).sort(), ['back', 'bottom', 'left']);
  });

  await test('sourceModeHint：任意传图 0/1/≥2 张；stepGate multi_view 允许无正面', async () => {
    const settings = { views_mode: 'multi_view' };
    const empty = core.sourceModeHint({ sources: {}, settings }, settings);
    assert.equal(empty.uploadMode, 'multi_view');
    assert.equal(empty.intended, 'none');
    assert.equal(empty.viewCount, 0);
    const one = core.sourceModeHint({ sources: { left: { file: 'source_left.png' } }, settings }, settings);
    assert.equal(one.intended, 'multi_view_single');
    const two = core.sourceModeHint(
      { sources: { left: { file: 'source_left.png' }, top: { file: 'source_top.png' } }, settings },
      settings,
    );
    assert.equal(two.intended, 'multi_view');
    assert.deepEqual(two.views, ['left', 'top']);
    // 门禁：multi_view 至少 1 张（不需要正面）
    const idleSteps = Object.fromEntries([1, 2, 3, 4, 5, 6].map((n) => [String(n), { status: 'idle' }]));
    const noSourceMeta = { sources: {}, settings };
    assert.equal(core.stepGate({ ...noSourceMeta, steps: idleSteps }, 1).ok, false);
    assert.match(core.stepGate({ ...noSourceMeta, steps: idleSteps }, 1).reason, /原图/);
    const leftOnlyMeta = { steps: idleSteps, sources: { left: { file: 'source_left.png' } }, settings };
    assert.equal(core.stepGate(leftOnlyMeta, 1).ok, true);
    assert.equal(core.runAllGate(leftOnlyMeta).ok, true);
    // 三视图回归：无正面仍不允许
    const threeViewMeta = {
      steps: idleSteps,
      sources: { left: { file: 'source_left.png' } },
      settings: { views_mode: 'three_view' },
    };
    assert.equal(core.stepGate(threeViewMeta, 1).ok, true); // 步骤① 只要任意原图，AI 会生成六视图
    // modelingInfo 支持 multi_view
    const info = core.modelingInfo({ modeling: { mode: 'multi_view', views: ['front', 'left', 'top'], grid: { w: 10, h: 12, d: 6 } } });
    assert.equal(info.mode, 'multi_view');
    assert.deepEqual(info.views, ['front', 'left', 'top']);
  });

  await test('推定视图 inferred_views：仅 three_view 且非空时展示', async () => {
    assert.equal(core.inferredViewLabel('left_from_right'), '左视←右视');
    assert.equal(core.inferredViewLabel('other_future'), 'other_future');
    const three = core.modelingInfo({
      modeling: { mode: 'three_view', views: ['front', 'right', 'top'], inferred_views: ['left_from_right'], grid: { w: 20, h: 24, d: 6 } },
    });
    assert.deepEqual(three.inferredViews, ['left_from_right']);
    const multi = core.modelingInfo({
      modeling: { mode: 'multi_view', views: ['front', 'right'], inferred_views: [] },
    });
    assert.deepEqual(multi.inferredViews, []);
    const legacy = core.modelingInfo({ modeling: { mode: 'single', views: ['front'] } });
    assert.deepEqual(legacy.inferredViews, []);
    // 缺省/非法值容错
    const weird = core.modelingInfo({ modeling: { mode: 'three_view', views: ['front'], inferred_views: ['left_from_right', 5, null] } });
    assert.deepEqual(weird.inferredViews, ['left_from_right']);
  });

  await test('DEFAULT_SETTINGS 包含三视图设置键（与 CONTRACT §3.2 一致）', async () => {
    assert.equal(core.DEFAULT_SETTINGS.views_mode, 'auto');
    assert.equal(core.DEFAULT_SETTINGS.right_flip, false);
    assert.equal(core.DEFAULT_SETTINGS.top_flip, false);
  });

  await test('门禁：步骤①需任意原图，2←1…6←5 链式前置', async () => {
    const idleSteps = () =>
      Object.fromEntries([1, 2, 3, 4, 5, 6].map((n) => [String(n), { status: 'idle' }]));
    const empty = { steps: idleSteps() };
    assert.equal(core.stepGate(empty, 1).ok, false);
    assert.match(core.stepGate(empty, 1).reason, /原图/);
    const withSource = { ...empty, source: { file: 'source.png' } };
    assert.equal(core.stepGate(withSource, 1).ok, true);
    const modern = { ...empty, sources: { front: { file: 'source_front.png' }, right: { file: 'source_right.png' } } };
    assert.equal(core.stepGate(modern, 1).ok, true);
    assert.equal(core.stepGate(withSource, 2).ok, false);
    assert.match(core.stepGate(withSource, 2).reason, /步骤 1/);
    const chain = { ...withSource };
    for (const n of [1, 2, 3, 4]) {
      chain.steps = { ...chain.steps, [n]: { status: 'done' } };
      assert.equal(core.stepGate(chain, n + 1).ok, true, `步骤 ${n} 完成后应可运行 ${n + 1}`);
      const next = { ...chain, steps: { ...chain.steps, [n + 1]: { status: 'idle' } } };
      assert.equal(core.stepGate(next, n + 2).ok, false, `步骤 ${n + 2} 不应提前放行`);
    }
    chain.steps = { ...chain.steps, 5: { status: 'done' } };
    assert.equal(core.stepGate(chain, 6).ok, true);
    assert.equal(core.runAllGate(empty).ok, false);
    assert.equal(core.runAllGate(chain).ok, true);
    assert.equal(core.STEPS.length, 6);
    assert.deepEqual(core.STEPS.map((step) => step.n), [1, 2, 3, 4, 5, 6]);
    assert.equal(core.firstIncompleteStep({ steps: { 1: { status: 'done' }, 2: { status: 'done' } } }), 3);
    assert.deepEqual(core.doneDownstreamSteps({ steps: { 1: { status: 'done' }, 2: { status: 'done' } } }, 1), [2]);
  });

  await test('深链步骤解析：step=1..6 均有效，step=6 落到第 6 步', async () => {
    // app.js urlIntent 用 STEPS.length 做上限；这里校验前端步骤表与 lookup 均支持 5
    assert.equal(core.STEPS.length, 6);
    for (const n of [1, 2, 3, 4, 5, 6]) {
      assert.ok(core.STEP_BY_N[n], `缺少步骤 ${n}`);
      assert.equal(core.STEP_BY_N[n].n, n);
    }
    assert.equal(core.STEP_BY_N[1].title, 'AI 主体解析 · 六视图');
    assert.equal(core.STEP_BY_N[2].title, '3D 立体建模');
    assert.equal(core.STEP_BY_N[3].title, '拆件 · 爆炸图');
    assert.equal(core.STEP_BY_N[4].title, '拼接顺序图');
    assert.equal(core.STEP_BY_N[5].title, '零件排版图');
    assert.equal(core.STEP_BY_N[6].title, '标准拼豆总图');
    // 模拟 openProject 的 initialStep 逻辑：合法步骤直接用，非法回落 firstIncompleteStep
    const allDoneMeta = {
      steps: Object.fromEntries([1, 2, 3, 4, 5, 6].map((n) => [String(n), { status: 'done' }])),
    };
    const resolve = (requested) => (core.STEP_BY_N[requested] ? requested : core.firstIncompleteStep(allDoneMeta));
    assert.equal(resolve(3), 3);
    assert.equal(resolve(4), 4);
    assert.equal(resolve(5), 5);
    assert.equal(resolve(6), 6);
    assert.equal(resolve(7), 1); // 超界回落到第一个未完成（全 done 时步骤1）
    assert.ok(!core.STEP_BY_N[7]);
  });

  await test('色号表解析：行/CSV/全角逗号/表头/重复/非法 HEX', async () => {
    const parsed = core.parsePaletteText(
      [
        'code,hex',
        'A1,#FFF4AC',
        'A2, #F7C59F',
        'B1，E8E3D9', // 全角逗号
        'C1,#abc', // 3 位 hex → #AABBCC
        'A1,#000000', // 重复 code
        'D1,not-a-color', // 非法 hex
        '# 注释行',
        '',
      ].join('\n'),
    );
    assert.equal(parsed.total, 4);
    assert.deepEqual(parsed.colors[0], { code: 'A1', hex: '#FFF4AC' });
    assert.deepEqual(parsed.colors[3], { code: 'C1', hex: '#AABBCC' });
    assert.ok(parsed.warnings.some((w) => w.includes('重复')));
    assert.ok(parsed.errors.some((e) => e.includes('HEX')));
    const empty = core.parsePaletteText('随便写点什么');
    assert.equal(empty.total, 0);
    assert.ok(empty.errors.length > 0);
  });

  await test('normalizePalette / normalizeHex', async () => {
    assert.equal(core.normalizeHex('abc'), '#AABBCC');
    assert.equal(core.normalizeHex('#fff'), '#FFFFFF');
    assert.equal(core.normalizeHex('xyz'), null);
    const palette = core.normalizePalette({
      name: '测试',
      colors: [
        { code: 'A1', hex: '#FFF4AC', rgb: [255, 244, 172] },
        { code: '坏', hex: 'nope' },
      ],
    });
    assert.equal(palette.name, '测试');
    assert.equal(palette.colors.length, 1);
  });

  await test('产物路径 / 下载清单 / 缓存戳（六步 artifacts 键）', async () => {
    const meta = {
      updated_at: '2026-11-15T00:00:00+08:00',
      source: { file: 'source_front.png' },
      sources: { front: { file: 'source_front.png' } },
      steps: {
        1: {
          status: 'done',
          finished_at: '2026-11-15T00:00:10+08:00',
          artifacts: {
            kit: 'step1/ai/kit.json',
            analysis: 'step1/ai/analysis.json',
            analysis_md: 'step1/ai/analysis.md',
            prompt: 'step1/ai/prompt.txt',
            log: 'step1/ai/codex.log',
            views: ['step1/ai/views/front.png', 'step1/ai/views/back.png'],
          },
        },
        2: { status: 'done', artifacts: { model: 'step2/model.json', front: 'step2/front.png', vox: 'step2/model.vox', stats: 'step2/stats.json' } },
        3: { status: 'done', artifacts: { parts: 'step3/parts.json', exploded: 'step3/exploded.json', assembled: 'step3/assembled_model.json', preview: 'step3/parts-preview.png' } },
        4: { status: 'done', artifacts: { png: 'step4/sequence-sheet.png', pdf: 'step4/sequence-sheet.pdf', sequence: 'step4/sequence.json' } },
        5: { status: 'done', artifacts: { png: 'step5/parts-sheet.png', pdf: 'step5/parts-sheet.pdf', layout: 'step5/layout.json' } },
        6: {
          status: 'done',
          artifacts: {
            png: 'step6/final-sheet.png',
            pdf: 'step6/final-sheet.pdf',
            legend: 'step6/legend.json',
            views: 'step6/views/front.png',
            view_files: { front: 'step6/views/front.png', right: 'step6/views/right.png' },
          },
        },
      },
    };
    const step1Artifacts = core.artifactsForStep(meta, 1);
    assert.equal(step1Artifacts.kit, 'step1/ai/kit.json');
    assert.equal(step1Artifacts.analysis_md, 'step1/ai/analysis.md');
    assert.equal(step1Artifacts.views.length, 2);
    assert.deepEqual(core.aiViewEntries(meta).map((e) => e.role), ['front', 'back']);
    const step4Artifacts = core.artifactsForStep(meta, 4);
    assert.equal(step4Artifacts.sequence, 'step4/sequence.json');
    assert.equal(step4Artifacts.png, 'step4/sequence-sheet.png');
    assert.equal(core.artifactsForStep(meta, 5).layout, 'step5/layout.json');
    assert.equal(core.artifactsForStep(meta, 6).legend, 'step6/legend.json');
    // 后端 key 命名不同（json）时优先用后端路径
    const customKeyMeta = {
      steps: { 4: { status: 'done', artifacts: { png: 'step4/sequence-sheet.png', json: 'step4/seq.json' } } },
    };
    assert.equal(core.artifactsForStep(customKeyMeta, 4).sequence, 'step4/seq.json');
    // 默认兜底
    const legacyMeta = {
      steps: { 4: { status: 'done', artifacts: { png: 'step4/sequence-sheet.png', pdf: 'step4/sequence-sheet.pdf' } } },
    };
    assert.equal(core.artifactsForStep(legacyMeta, 4).sequence, 'step4/sequence.json');
    // 下载清单 6 组；step6 的 view_files 展开；views 目录键跳过
    const groups = core.downloadEntries(meta);
    assert.equal(groups.length, 6);
    assert.deepEqual(groups.map((g) => g.step), [1, 2, 3, 4, 5, 6]);
    assert.ok(groups[0].items.some((item) => item.path === 'step1/ai/kit.json'));
    assert.ok(groups[1].items.some((item) => item.path === 'step2/model.vox'));
    assert.ok(groups[2].items.some((item) => item.path === 'step3/exploded.json'));
    assert.ok(groups[3].items.some((item) => item.path === 'step4/sequence.json'));
    assert.ok(groups[4].items.some((item) => item.path === 'step5/parts-sheet.pdf'));
    assert.ok(groups[5].items.some((item) => item.path === 'step6/final-sheet.pdf'));
    assert.ok(groups[5].items.some((item) => item.path === 'step6/views/front.png'));
    assert.equal(groups[5].items.filter((item) => item.path.startsWith('step6/views/')).length, 2);
    assert.ok(!groups.some((group) => group.items.some((item) => item.path.endsWith('views/'))));
    assert.equal(core.artifactBasename('step5/parts-sheet.pdf'), 'parts-sheet.pdf');
    const url = core.artifactUrl('p 1/测试', 'step4/带 空格.png');
    assert.ok(url.startsWith('/api/project/p%201%2F%E6%B5%8B%E8%AF%95/artifact/'));
    assert.ok(url.includes('step4/%E5%B8%A6%20%E7%A9%BA%E6%A0%BC.png'));
    assert.equal(core.artifactUrl('p1', '../etc/passwd'), '/api/project/p1/artifact/etc/passwd');
    assert.ok(core.withCacheBust('/x.png', 'v1').endsWith('?v=v1'));
    const stepUrl = core.stepArtifactUrl(meta, 'p1', 2, 'front');
    assert.ok(stepUrl.startsWith('/api/project/p1/artifact/step2/front.png?v='));
    const seqUrl = core.stepArtifactUrl(meta, 'p1', 4, 'png');
    assert.ok(seqUrl.includes('step4/sequence-sheet.png'));
  });

  await test('isUnitAxisVector / dirVecIssues：方向向量必须是单位轴向', async () => {
    assert.equal(core.isUnitAxisVector([0, -1, 0]), true);
    assert.equal(core.isUnitAxisVector([1, 0, 0]), true);
    assert.equal(core.isUnitAxisVector([0, 0, 1]), true);
    assert.equal(core.isUnitAxisVector([0, 0, 0]), false);
    assert.equal(core.isUnitAxisVector([1, 1, 0]), false);
    assert.equal(core.isUnitAxisVector([0, -1]), false);
    assert.equal(core.isUnitAxisVector([0, 0.5, 0]), false);
    assert.equal(core.isUnitAxisVector(null), false);
    const seq = core.normalizeSequence({
      stages: [
        {
          index: 1,
          parts: [
            { id: 'P01', dir: '-Y', dir_vec: [0, -1, 0] },
            { id: 'P02', dir: '?', dir_vec: [0, 0, 0] },
          ],
        },
      ],
    });
    assert.equal(seq.dirVecIssues.length, 1);
    assert.equal(seq.dirVecIssues[0].id, 'P02');
    // 老数据无 dir_vec 不算异常（兼容）
    const oldSeq = core.normalizeSequence({ stages: [{ index: 1, parts: [{ id: 'P01', dir: '+Z' }] }] });
    assert.equal(oldSeq.dirVecIssues.length, 0);
  });

  await test('normalizeInsertionSteps：逐件插入校验（dir/ok/blocker）容错', async () => {
    const steps = core.normalizeInsertionSteps([
      { id: 'T02', dir: [0, 1, 0], ok: true, blocker: null },
      { id: 'P01', dir: [1, 0], ok: false, blocker: 'P02' },
      null,
      'bad',
    ]);
    assert.equal(steps.length, 2);
    assert.deepEqual(steps[0].dir, [0, 1, 0]);
    assert.equal(steps[0].ok, true);
    assert.deepEqual(steps[1].dir, null);
    assert.equal(steps[1].ok, false);
    assert.equal(steps[1].blocker, 'P02');
    assert.deepEqual(core.normalizeInsertionSteps(undefined), []);
  });

  await test('normalizeSequence：stages/order/方向/进度/校验容错', async () => {
    assert.equal(core.normalizeSequence(null), null);
    const seq = core.normalizeSequence({
      feasible: false,
      principle: '反向拆卸法',
      order: ['P02', 'P01'],
      stages: [
        {
          index: 1,
          title: '先放底板',
          parts: [{ id: 'P02', kind: 'panel', dir: '+Z', text: '装入底板' }],
          image: 'step3/stage_01.png',
          assembled_parts: ['P02'],
        },
        {
          index: 2,
          title: '插入主片',
          parts: [{ id: 'P01', kind: 'tie', dir: '-Y', dir_vec: [0, -1, 0], text: '装入 P01，与 P02 咬合' }, { id: 'P03' }],
          image: 'step3/stage_02.png',
          assembled_parts: ['P02', 'P01'],
        },
      ],
      validation: {
        order_ok: true,
        no_collision: false,
        all_parts_covered: true,
        insertion_steps: [
          { id: 'P02', dir: [0, 0, 1], ok: true, blocker: null },
          { id: 'P01', dir: [0, -1, 0], ok: false, blocker: 'P02' },
        ],
        warnings: ['存在阻挡'],
      },
      warnings: ['测试 warning'],
    });
    assert.ok(seq);
    assert.equal(seq.feasible, false);
    assert.equal(seq.totalParts, 2);
    assert.equal(seq.stages.length, 2);
    assert.equal(seq.stages[0].assembledCount, 1);
    assert.equal(seq.stages[1].assembledCount, 2);
    assert.equal(seq.stages[1].parts[1].id, 'P03');
    assert.deepEqual(seq.stages[1].parts[0].dirVec, [0, -1, 0]);
    assert.equal(seq.stages[1].parts[0].text, '装入 P01，与 P02 咬合');
    assert.equal(seq.validation.insertionSteps.length, 2);
    assert.equal(seq.validation.insertionSteps[1].ok, false);
    assert.equal(seq.validation.insertionSteps[1].blocker, 'P02');
    assert.equal(seq.validation.orderOk, true);
    assert.equal(seq.validation.noCollision, false);
    assert.equal(seq.validation.allPartsCovered, true);
    assert.deepEqual(seq.warnings, ['测试 warning']);
    // order 缺失时用 stages.parts 并集兜底
    const fallback = core.normalizeSequence({ stages: [{ parts: [{ id: 'A' }, { id: 'B' }] }, { parts: [{ id: 'A' }] }] });
    assert.deepEqual(fallback.order, ['A', 'B']);
    assert.equal(fallback.validation.orderOk, null);
    // 方向中文标签
    assert.equal(core.sequenceDirLabel('+Z'), '上（+Z）');
    assert.equal(core.sequenceDirLabel('-Y'), '前（-Y）');
    assert.equal(core.sequenceDirLabel('bad'), 'BAD');
  });

  await test('formatNumber / formatDuration', async () => {
    assert.equal(core.formatNumber(2067), '2,067');
    assert.equal(core.formatNumber(0), '0');
    assert.equal(core.formatNumber('x'), '—');
    assert.equal(core.formatDuration(940), '940 ms');
    assert.equal(core.formatDuration(1832), '1.8 s');
    assert.equal(core.formatDuration(null), '—');
  });

  /* ---------------------------------------------------------------- */
  section('3/4 web/js/api.js × mock HTTP server（上传→六步→产物→下载）');

  const api = apiModule.createApi(base);

  let projectId = null;
  await test('健康检查 / 能力探测 / 色号表', async () => {
    const health = await api.health();
    assert.equal(health.ok, true);
    assert.equal(health.version, '0.1.0');
    const caps = await api.capabilities();
    assert.equal(caps.vengi.found, true);
    assert.equal(caps.blender.found, false);
    const palettes = await api.listPalettes();
    assert.equal(palettes.palettes[0].id, 'mard291');
    const palette = await api.getPalette();
    assert.ok(palette.palette.colors.length >= 8);
  });

  await test('创建项目 → 读取 meta（默认 settings / 六步 idle）', async () => {
    const projects = await api.listProjects();
    assert.deepEqual(projects.projects, []);
    const created = await api.createProject('角色 A');
    projectId = created.project.id;
    assert.ok(projectId);
    assert.equal(created.project.name, '角色 A');
    const fetched = await api.getProject(projectId);
    assert.equal(fetched.project.settings.max_grid, 29);
    assert.equal(fetched.project.settings.views_mode, 'auto');
    assert.equal(fetched.project.settings.right_flip, false);
    assert.equal(fetched.project.settings.top_flip, false);
    assert.deepEqual(fetched.project.sources, {});
    assert.equal(fetched.project.steps['1'].status, 'idle');
    assert.equal(fetched.project.steps['6'].status, 'idle');
    const list = await api.listProjects();
    assert.equal(list.projects.length, 1);
  });

  await test('上传正面原图（role=front）→ sources.front / source / mode_hint=single', async () => {
    const res = await api.uploadSource(projectId, '角色 原图.png', PNG_1X1.toString('base64'), { role: 'front' });
    assert.equal(res.ok, true);
    assert.equal(res.role, 'front');
    assert.equal(res.source.file, 'source_front.png');
    assert.equal(res.source.role, 'front');
    assert.equal(res.source.w, 512);
    assert.deepEqual(Object.keys(res.sources), ['front']);
    assert.equal(res.mode_hint, 'single');
    assert.deepEqual(res.views, ['front']);
    assert.equal(res.project.source.file, 'source_front.png');
    const meta = await api.getProject(projectId);
    assert.equal(meta.project.sources.front.file, 'source_front.png');
    assert.equal(meta.project.source.file, 'source_front.png');
    // 预览 URL 直接可用
    const thumb = await api.downloadArtifact(projectId, 'source_front.png');
    assert.ok(thumb.size > 0);
  });

  await test('设置合并（含 views_mode/flip）/ 自定义色号表', async () => {
    const settings = await api.updateSettings(projectId, { max_grid: 24, depth: 3, views_mode: 'auto', right_flip: false, top_flip: false });
    assert.equal(settings.settings.max_grid, 24);
    assert.equal(settings.settings.depth, 3);
    assert.equal(settings.settings.views_mode, 'auto');
    assert.equal(settings.settings.right_flip, false);
    assert.equal(settings.settings.top_flip, false);
    const palette = await api.updatePalette(projectId, '自定义色号表', [
      { code: 'A1', hex: '#FFF4AC' },
      { code: 'F4', hex: '#FF4B4B' },
    ]);
    assert.equal(palette.palette_used.custom, true);
    assert.equal(palette.palette_used.count, 2);
  });

  await test('步骤门禁：未完成步骤 1 时运行步骤 2 会返回可读错误', async () => {
    await assert.rejects(
      () => api.runStep(projectId, 2),
      (err) => {
        assert.match(err.message, /步骤 1/);
        return true;
      },
    );
  });

  await test('步骤① AI 解析 → kit/analysis/六视图产物 + stats', async () => {
    const res = await api.runStep(projectId, 1);
    assert.equal(res.ok, true);
    assert.equal(res.step, 1);
    assert.ok(res.artifacts.kit);
    assert.ok(res.artifacts.analysis);
    assert.ok(Array.isArray(res.artifacts.views) && res.artifacts.views.length === 6);
    assert.equal(res.stats.provider, 'codex');
    assert.equal(res.stats.views, 6);
    assert.ok(res.stats.subject);
    const meta = (await api.getProject(projectId)).project;
    const artifacts = core.artifactsForStep(meta, 1);
    assert.ok(artifacts.kit && artifacts.analysis && artifacts.analysis_md && artifacts.log);
    const entries = core.aiViewEntries(meta);
    assert.equal(entries.length, 6);
    assert.deepEqual(entries.map((e) => e.role), ['front', 'back', 'left', 'right', 'top', 'bottom']);
    assert.ok(entries.every((e) => e.path.startsWith('step1/ai/views/')));
    const kit = JSON.parse(await api.getArtifactText(projectId, 'step1/ai/kit.json'));
    assert.equal(kit.provider, 'codex');
    assert.equal(kit.views.length, 6);
    const analysis = JSON.parse(await api.getArtifactText(projectId, 'step1/ai/analysis.json'));
    assert.ok(analysis.subject_name);
    const md = await api.getArtifactText(projectId, 'step1/ai/analysis.md');
    assert.match(md, /主体分析/);
    const log = await api.getArtifactText(projectId, 'step1/ai/codex.log');
    assert.ok(log.length > 0);
    for (const rel of res.artifacts.views) {
      const png = await api.downloadArtifact(projectId, rel);
      assert.ok(png.size > 0);
    }
  });

  await test('运行步骤 2 → 读取 model.json（整数格 / 颗数一致 / 建模图源 AI）', async () => {
    const res = await api.runStep(projectId, 2);
    assert.equal(res.ok, true);
    assert.equal(res.step, 2);
    assert.ok(res.artifacts.model);
    const modelRes = await api.getModel(projectId);
    const model = modelRes.model;
    assert.ok(model.voxels.length > 0);
    assert.equal(model.stats.beads_total, model.voxels.length);
    for (const voxel of model.voxels) {
      assert.equal(Number.isInteger(voxel[0]), true);
      assert.equal(Number.isInteger(voxel[1]), true);
      assert.equal(Number.isInteger(voxel[2]), true);
      assert.ok(voxel[0] < model.size.w && voxel[1] < model.size.d && voxel[2] < model.size.h);
    }
    const built = core.buildVoxelScene(model);
    assert.equal(built.voxels.length, model.stats.beads_total);
    // 步骤② 建模图源：AI 六视图
    assert.equal(model.modeling.mode, 'multi_view');
    assert.deepEqual(model.modeling.views, ['front', 'back', 'left', 'right', 'top', 'bottom']);
    const srcInfo = core.modelingSourceInfo(model);
    assert.equal(srcInfo.kind, 'ai');
    assert.equal(srcInfo.aiViews, 6);
    assert.match(srcInfo.label, /AI 六视图/);
    const info = core.modelingInfo(model);
    assert.equal(info.mode, 'multi_view');
  });

  await test('上传右视图 → mode_hint=three_view / sources 更新 / 步骤状态被清空', async () => {
    const res = await api.uploadSource(projectId, '右视图.png', PNG_1X1.toString('base64'), { role: 'right' });
    assert.equal(res.ok, true);
    assert.equal(res.role, 'right');
    assert.ok(res.sources.front && res.sources.right);
    assert.equal(res.sources.right.file, 'source_right.png');
    assert.equal(res.mode_hint, 'three_view');
    assert.deepEqual(res.views, ['front', 'right']);
    // 服务端清空步骤状态
    for (const n of [1, 2, 3, 4, 5, 6]) assert.equal(res.project.steps[String(n)].status, 'idle');
    assert.equal(res.project.sources.right.w, 512);
    const meta = await api.getProject(projectId);
    for (const n of [1, 2, 3, 4, 5, 6]) assert.equal(meta.project.steps[String(n)].status, 'idle');
    await assert.rejects(() => api.getModel(projectId), (err) => /步骤 2|未完成/.test(err.message));
    const rightThumb = await api.downloadArtifact(projectId, 'source_right.png');
    assert.ok(rightThumb.size > 0);
  });

  await test('上传俯视图 / 删除右视图 / 删除后 sources 与 mode_hint 正确', async () => {
    let res = await api.uploadSource(projectId, '俯视图.png', PNG_1X1.toString('base64'), { role: 'top' });
    assert.equal(res.mode_hint, 'three_view');
    assert.deepEqual(res.views, ['front', 'right', 'top']);
    res = await api.removeSource(projectId, 'right');
    assert.equal(res.ok, true);
    assert.equal(res.removed, 'right');
    assert.deepEqual(Object.keys(res.sources).sort(), ['front', 'top']);
    const meta = await api.getProject(projectId);
    assert.equal(meta.project.sources.right, undefined);
    assert.equal(meta.project.sources.top.file, 'source_top.png');
    for (const n of [1, 2, 3, 4, 5, 6]) assert.equal(meta.project.steps[String(n)].status, 'idle');
    // 重新补回右视图，供后续三视图步骤1 使用
    res = await api.uploadSource(projectId, '右视图.png', PNG_1X1.toString('base64'), { role: 'right' });
    assert.equal(res.mode_hint, 'three_view');
  });

  await test('三视图：关 AI 后步骤1+2 → model.modeling.mode=three_view 且 views 正确', async () => {
    await api.updateSettings(projectId, { ai_provider: 'off' });
    const aiRun = await api.runStep(projectId, 1);
    assert.equal(aiRun.ok, true);
    assert.equal(aiRun.stats.provider, 'off');
    assert.equal(aiRun.artifacts.views, undefined);
    const run = await api.runStep(projectId, 2);
    assert.equal(run.ok, true);
    const model = (await api.getModel(projectId)).model;
    assert.equal(model.modeling.mode, 'three_view');
    assert.deepEqual(model.modeling.views, ['front', 'right', 'top']);
    assert.deepEqual(model.source.views, {
      front: 'source_front.png',
      right: 'source_right.png',
      top: 'source_top.png',
    });
    const info = core.modelingInfo(model);
    assert.equal(info.mode, 'three_view');
    assert.equal(core.modelingSourceInfo(model).kind, 'manual');
    const hint = core.sourceModeHint(
      (await api.getProject(projectId)).project,
      (await api.getProject(projectId)).project.settings,
    );
    assert.equal(hint.intended, 'three_view');
  });

  await test('views_mode=single 强制单图 → model.modeling.mode=single（有右/俯视也回退）', async () => {
    await api.updateSettings(projectId, { views_mode: 'single' });
    await api.runStep(projectId, 1);
    await api.runStep(projectId, 2);
    const model = (await api.getModel(projectId)).model;
    assert.equal(model.modeling.mode, 'single');
    assert.deepEqual(model.modeling.views, ['front']);
  });

  await test('views_mode 恢复 auto → 重跑步骤1+2 回到 three_view（供后续步骤）', async () => {
    await api.updateSettings(projectId, { views_mode: 'auto' });
    await api.runStep(projectId, 1);
    await api.runStep(projectId, 2);
    const model = (await api.getModel(projectId)).model;
    assert.equal(model.modeling.mode, 'three_view');
  });

  await test('运行步骤 3 → v2 parts（kind/interlocks/decomp/3D offset）可读且守恒', async () => {
    const res = await api.runStep(projectId, 3);
    assert.equal(res.ok, true);
    const { parts, exploded } = await api.getParts(projectId);
    assert.ok(parts.parts.length >= 2);
    assert.ok(exploded.parts.length === parts.parts.length);
    // v2 顶层 decomp
    const decomp = core.decompInfo(parts);
    assert.ok(decomp, '应返回 decomp');
    assert.equal(decomp.mode, 'box_shell');
    assert.ok(decomp.shell_beads > 0);
    assert.equal(decomp.panels + decomp.ties + decomp.clips + decomp.edges + decomp.keys, parts.parts.length);
    assert.ok(decomp.interlock_edges >= 1);
    // 每件 v2 字段
    for (const part of parts.parts) {
      assert.ok(typeof part.kind === 'string' && part.kind.length > 0, `${part.id} 缺 kind`);
      assert.ok(Array.isArray(part.interlocks), `${part.id} 缺 interlocks`);
      assert.equal(part.insert_dir.length, 3);
    }
    const model = (await api.getModel(projectId)).model;
    const check = core.checkPartsAssembly(parts, model);
    assert.equal(check.matches, true);
    assert.equal(check.expectedSource, 'shell');
    assert.equal(check.expected, decomp.shell_beads);
    assert.equal(check.duplicates.length, 0);
    assert.equal(check.outside.length, 0);
    const built = core.buildExplodeParts(parts, exploded, model);
    assert.equal(built.reduce((sum, p) => sum + p.beads, 0), decomp.shell_beads);
    assert.ok(built.every((p) => p.offset.length === 3));
    // 混合 plane + kind 覆盖
    const planes = new Set(built.map((p) => p.plane));
    assert.ok(planes.has('XYZ') === false);
    for (const plane of ['XY', 'YZ']) assert.ok(planes.has(plane), `缺少 ${plane} 平面件`);
    const kinds = new Set(built.map((p) => p.kind));
    for (const kind of ['panel', 'tie', 'clip', 'edge', 'key']) assert.ok(kinds.has(kind), `缺少 kind=${kind}`);
    assert.ok(built.every((p) => p.kindLabel && p.kindLabel.length > 0));
    // 3D 多方向爆炸：至少各有一个 ±X / ±Y / ±Z 位移
    assert.ok(built.some((p) => p.offset[0] > 0) && built.some((p) => p.offset[0] < 0), '缺少左右方向爆炸');
    assert.ok(built.some((p) => p.offset[1] > 0) && built.some((p) => p.offset[1] < 0), '缺少前后方向爆炸');
    assert.ok(built.some((p) => p.offset[2] > 0), '缺少上下方向爆炸');
    // 互锁图连通
    const graph = core.checkInterlockGraph(built);
    assert.equal(graph.connected, true);
    assert.ok(graph.edges >= 1);
  });

  await test('运行步骤 4 → 拼接顺序图 sequence.json / PNG / PDF / 阶段图', async () => {
    const step3 = await api.runStep(projectId, 4);
    assert.equal(step3.ok, true);
    assert.equal(step3.step, 4);
    const sequenceText = await api.getArtifactText(projectId, 'step4/sequence.json');
    const sequence = JSON.parse(sequenceText);
    assert.equal(sequence.feasible, true);
    assert.ok(sequence.order.length === sequence.stages.length);
    assert.ok(sequence.stages.length >= 2);
    assert.ok(sequence.stages.every((stage) => stage.image.startsWith('step4/stage_')));
    const sequencePng = await api.downloadArtifact(projectId, 'step4/sequence-sheet.png');
    assert.ok(sequencePng.size > 0);
    const sequencePdf = await api.downloadArtifact(projectId, 'step4/sequence-sheet.pdf');
    assert.ok(sequencePdf.size > 0);
    const stagePng = await api.downloadArtifact(projectId, sequence.stages[0].image);
    assert.ok(stagePng.size > 0);
    // 前端纯函数解析
    const normalized = core.normalizeSequence(sequence);
    assert.ok(normalized);
    assert.equal(normalized.stages.length, sequence.stages.length);
    assert.equal(normalized.validation.orderOk, true);
    // artifacts 键归一化
    const meta = (await api.getProject(projectId)).project;
    assert.equal(core.artifactsForStep(meta, 4).sequence, 'step4/sequence.json');
  });

  await test('运行步骤 5 / 6 → layout.json、legend.json、PNG/PDF/三视图产物', async () => {
    const step4 = await api.runStep(projectId, 5);
    assert.equal(step4.ok, true);
    assert.equal(step4.step, 5);
    const layout = JSON.parse(await api.getArtifactText(projectId, 'step5/layout.json'));
    assert.equal(layout.pages, 1);
    assert.equal(layout.paper.name, 'A3');
    assert.ok(layout.pieces.length >= 2);

    const step5 = await api.runStep(projectId, 6);
    assert.equal(step5.ok, true);
    assert.equal(step5.step, 6);
    const legend = JSON.parse(await api.getArtifactText(projectId, 'step6/legend.json'));
    assert.equal(legend.checks.geometry_verified, true);
    assert.ok(legend.symbols.length >= 1);
    const model = (await api.getModel(projectId)).model;
    assert.equal(legend.total, model.stats.beads_total);

    const png = await api.downloadArtifact(projectId, 'step6/final-sheet.png');
    assert.ok(png.size > 0);
    const pdf = await api.downloadArtifact(projectId, 'step5/parts-sheet.pdf');
    assert.ok(pdf.size > 0);
    const meta = await api.getProject(projectId);
    for (const n of [1, 2, 3, 4, 5, 6]) assert.equal(meta.project.steps[String(n)].status, 'done');
    const entries = core.downloadEntries(meta.project);
    assert.equal(entries.length, 6);
    assert.deepEqual(entries.map((group) => group.step), [1, 2, 3, 4, 5, 6]);
  });

  await test('再次运行全部 → 6 步全部成功、stopped_at 为空', async () => {
    const res = await api.runAll(projectId);
    assert.equal(res.stopped_at, null);
    assert.equal(res.steps.length, 6);
    assert.ok(res.steps.every((s) => s.ok === true));
    assert.ok(res.steps.every((s) => typeof s.duration_ms === 'number'));
  });

  await test('错误 / 404 处理：缺少产物、未知项目', async () => {
    await assert.rejects(
      () => api.downloadArtifact(projectId, 'step1/不存在.png'),
      (err) => {
        assert.ok(err.message.includes('产物') || err.message.includes('404'));
        return true;
      },
    );
    await assert.rejects(
      () => api.getProject('不存在项目'),
      (err) => {
        assert.match(err.message, /项目不存在/);
        return true;
      },
    );
  });

  await test('run-all 在没有原图时停在步骤 1（失败可读）', async () => {
    const second = await api.createProject('没有原图的项目');
    const res = await api.runAll(second.project.id);
    assert.equal(res.stopped_at, 1);
    assert.equal(res.steps[0].ok, false);
    assert.match(res.steps[0].error, /原图/);
    const meta = (await api.getProject(second.project.id)).project;
    assert.equal(core.stepGate(meta, 1).ok, false);
    assert.match(core.stepGate(meta, 1).reason, /原图/);
    await assert.rejects(
      () => api.getModel(second.project.id),
      (err) => {
        assert.match(err.message, /步骤|未完成/);
        return true;
      },
    );
  });

  await test('任意传图流程：无正面也可跑 / 六方向 role / multi_view modeling / 三视图门禁回归', async () => {
    const created = await api.createProject('任意传图测试');
    const pid = created.project.id;
    await api.updateSettings(pid, { views_mode: 'multi_view', ai_provider: 'off' });
    // 只上传非正面视图
    let res = await api.uploadSource(pid, 'left.png', PNG_1X1.toString('base64'), { role: 'left' });
    assert.equal(res.role, 'left');
    assert.equal(res.sources.left.file, 'source_left.png');
    let meta = (await api.getProject(pid)).project;
    assert.equal(meta.settings.views_mode, 'multi_view');
    assert.equal(core.stepGate(meta, 1).ok, true);
    assert.equal(core.runAllGate(meta).ok, true);
    assert.equal(core.sourceModeHint(meta, meta.settings).intended, 'multi_view_single');
    // 再加一张 → 多视图重建
    res = await api.uploadSource(pid, 'top.png', PNG_1X1.toString('base64'), { role: 'top' });
    assert.equal(res.sources.top.file, 'source_top.png');
    meta = (await api.getProject(pid)).project;
    assert.equal(core.sourceModeHint(meta, meta.settings).intended, 'multi_view');
    const run = await api.runStep(pid, 1);
    assert.equal(run.ok, true);
    await api.runStep(pid, 2);
    const model = (await api.getModel(pid)).model;
    assert.equal(model.modeling.mode, 'multi_view');
    assert.deepEqual(model.modeling.views, ['left', 'top']);
    // 六方向 role 都能上传且互不覆盖
    for (const role of ['front', 'back', 'right', 'bottom']) {
      const up = await api.uploadSource(pid, `${role}.png`, PNG_1X1.toString('base64'), { role });
      assert.equal(up.role, role);
    }
    meta = (await api.getProject(pid)).project;
    assert.equal(Object.keys(core.projectSources(meta)).length, 6);
    // 三视图模式回归：删除正面后门禁不放行（meta.source 兼容字段同步清空）
    await api.updateSettings(pid, { views_mode: 'three_view' });
    await api.removeSource(pid, 'front');
    meta = (await api.getProject(pid)).project;
    assert.equal(meta.sources.front, undefined);
    // 步骤① 只要任意上传原图即可（AI 会生成六视图）；三视图限制只影响步骤②建模
    assert.equal(core.stepGate(meta, 1).ok, true);
    assert.equal(core.stepGate(meta, 2).ok, false);
    // 清理该测试项目
    await api.deleteProject(pid);
  });

  await test('删除项目：DELETE /api/project/<id> → 列表减少 / 再次删除报不存在', async () => {
    const created = await api.createProject('待删除项目');
    const tempId = created.project.id;
    const before = await api.listProjects();
    assert.ok(before.projects.some((project) => project.id === tempId));
    const res = await api.deleteProject(tempId);
    assert.equal(res.ok, true);
    const after = await api.listProjects();
    assert.ok(!after.projects.some((project) => project.id === tempId));
    assert.equal(after.projects.length, before.projects.length - 1);
    await assert.rejects(
      () => api.deleteProject(tempId),
      (err) => /项目不存在/.test(err.message),
    );
    // 当前项目不受影响
    const current = await api.getProject(projectId);
    assert.equal(current.ok, true);
  });

  /* ---------------------------------------------------------------- */
  section('4/4 契约样本 × 前端渲染数据端到端（mock server 的 model/parts）');

  const realProject = mockState.projects.get(projectId);
  const realModel = JSON.parse(mockState.files.get(`${projectId}:step2/model.json`).toString('utf8'));
  const realParts = JSON.parse(mockState.files.get(`${projectId}:step3/parts.json`).toString('utf8'));
  const realExploded = JSON.parse(mockState.files.get(`${projectId}:step3/exploded.json`).toString('utf8'));

  await test('mock model 与契约字段一致（size/axis/grid/palette/voxels/front/stats）', async () => {
    assert.equal(realProject.steps['1'].status, 'done');
    assert.deepEqual(Object.keys(realModel).sort(), [
      'axis',
      'front',
      'grid',
      'modeling',
      'palette',
      'size',
      'source',
      'stats',
      'version',
      'voxels',
      'warnings',
    ]);
    assert.equal(realModel.modeling.mode, 'three_view');
    assert.ok(Array.isArray(realModel.modeling.views));
    assert.equal(realModel.stats.beads_total, realModel.voxels.length);
    assert.equal(realModel.front.length, realModel.size.h);
    assert.equal(realModel.front[0].length, realModel.size.w);
    assert.equal(realModel.grid.mode, 'relief');
    for (const voxel of realModel.voxels) {
      assert.ok(voxel[3] >= 0 && voxel[3] < realModel.palette.length);
    }
  });

  await test('前端渲染数据：v2 混合件（XY/YZ/YROD）+ 3D 爆炸滑杆', async () => {
    const voxelScene = core.buildVoxelScene(realModel);
    assert.equal(voxelScene.voxels.length, realModel.stats.beads_total);
    assert.ok(voxelScene.bounds.min.every((v, i) => v <= voxelScene.bounds.max[i]));

    const built = core.buildExplodeParts(realParts, realExploded, realModel);
    assert.equal(built.length, realParts.parts.length);
    assert.equal(built.reduce((sum, part) => sum + part.beads, 0), core.decompInfo(realParts).shell_beads);
    for (const part of built) {
      assert.ok(['local', 'global', 'fallback'].includes(part.paletteMode));
      assert.ok(part.voxels.length === part.beads);
      assert.ok(core.PART_KIND_LABELS[part.kind], `${part.id} kind 不在契约枚举内`);
      assert.equal(part.kindLabel, core.PART_KIND_LABELS[part.kind]);
      if (part.paletteMode === 'local') {
        assert.ok(part.palette.length >= Math.max(...part.voxels.map((v) => v.idx)) + 1);
      }
    }
    const kinds = new Set(built.map((part) => part.kind));
    for (const kind of ['panel', 'tie', 'clip', 'edge', 'key']) assert.ok(kinds.has(kind), `应有 kind=${kind}`);
    const key = built.find((part) => part.kind === 'key');
    assert.equal(key.beads, realModel.size.d);
    // 爆炸滑杆只乘原 offset（含三维方向）
    for (const part of built) {
      assert.deepEqual(core.explodeShift(realExploded, part.id, 0), [0, 0, 0]);
      const full = core.explodeShift(realExploded, part.id, 1);
      const half = core.explodeShift(realExploded, part.id, 0.5);
      assert.deepEqual(half, full.map((v) => v / 2));
      // 数据偏移 → 渲染坐标（x→x, y深度→z, z上→y）
      assert.deepEqual(core.dataOffsetToRender(full), [full[0], full[2], full[1]]);
    }
    const graph = core.checkInterlockGraph(built);
    assert.equal(graph.connected, true);
  });

  await test('mock 样本的下载菜单包含六步产物且不含目录项', async () => {
    const meta = (await api.getProject(projectId)).project;
    const groups = core.downloadEntries(meta);
    assert.equal(groups.length, 6);
    const allPaths = groups.flatMap((group) => group.items.map((item) => item.path));
    assert.ok(allPaths.includes('step1/ai/kit.json'));
    assert.ok(allPaths.includes('step2/model.vox'));
    assert.ok(allPaths.includes('step3/parts.json'));
    assert.ok(allPaths.includes('step4/sequence.json'));
    assert.ok(allPaths.includes('step4/sequence-sheet.pdf'));
    assert.ok(allPaths.includes('step5/parts-sheet.pdf'));
    assert.ok(allPaths.includes('step6/final-sheet.pdf'));
    // 真实后端 step6 会提供 view_files.{front,right,top,iso,exploded}
    assert.ok(allPaths.includes('step6/views/front.png'));
    assert.ok(allPaths.includes('step6/views/exploded.png'));
    assert.equal(allPaths.filter((p) => p.startsWith('step6/views/')).length, 5);
    assert.ok(!allPaths.some((p) => p.endsWith('/')));
  });

  /* ---------------------------------------------------------------- */
  server.close();
  await new Promise((resolve) => setTimeout(resolve, 20));

  console.log(`\n${'─'.repeat(64)}`);
  if (failures.length === 0) {
    console.log(`\x1b[32m全部通过：${passed} 项检查\x1b[0m`);
    console.log('命令：node scripts/test_web.mjs');
  } else {
    console.log(`\x1b[31m失败 ${failures.length} 项 / 通过 ${passed} 项\x1b[0m`);
    for (const failure of failures) {
      console.log(`  ✗ ${failure.name}`);
      console.log(`    ${failure.err && failure.err.stack ? failure.err.stack.split('\n').slice(0, 4).join('\n    ') : failure.err}`);
    }
    process.exitCode = 1;
  }
}

main().catch((err) => {
  console.error('测试运行器异常：', err);
  process.exitCode = 1;
});
