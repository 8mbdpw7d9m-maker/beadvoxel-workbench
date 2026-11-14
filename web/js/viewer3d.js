/**
 * BeadVoxel 工作台 · three.js 视口
 *
 * - VoxelViewer：步骤 1 的整数体素 3D 模型（InstancedMesh，一格一个立方体，无平滑/无倒角）
 * - ExplodeViewer：步骤 2 的拆件爆炸图（每个零件一个 InstancedMesh Group，
 *   爆炸滑杆只乘 exploded.parts[].offset 的显示位移；点击拾取零件高亮）
 *
 * 依赖 web/vendor/ 下本地 three.js（index.html 的 importmap 把 `three`
 * 映射到 /vendor/three.module.js），不使用任何 CDN。
 *
 * 坐标映射：数据 (x,y,z) → 渲染 (x, z, y)，即 three 的 Y 轴向上。
 */

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { buildVoxelScene, buildExplodeParts, dataOffsetToRender, explodedCamera, clamp } from './core.js';

const BG_COLOR = 0x0e1116;
const GRID_COLOR = 0x323945;
const AXIS_LENGTH_MIN = 4;
const ACCENT = 0xff8a2a;

let _sharedLabelMeasure = null;

function disposeMaterial(material) {
  if (!material) return;
  if (Array.isArray(material)) {
    for (const m of material) disposeMaterial(m);
    return;
  }
  if (material.map && typeof material.map.dispose === 'function') material.map.dispose();
  if (typeof material.dispose === 'function') material.dispose();
}

function disposeObject3D(root) {
  if (!root) return;
  root.traverse((obj) => {
    if (obj.geometry && typeof obj.geometry.dispose === 'function') obj.geometry.dispose();
    if (obj.material) disposeMaterial(obj.material);
  });
}

class ThreeViewport {
  constructor(container, { onError } = {}) {
    this.container = container;
    this.onError = typeof onError === 'function' ? onError : () => {};
    this._active = false;
    this._raf = 0;
    this._home = null;
    this._helpers = null;
    this._gridLines = null;
    this._renderFailed = false;

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(BG_COLOR);
    this.camera = new THREE.PerspectiveCamera(45, 1, 0.1, 5000);

    this._addLights();
    this._initRenderer();
  }

  _addLights() {
    const hemi = new THREE.HemisphereLight(0xffffff, 0x262b34, 1.35);
    const key = new THREE.DirectionalLight(0xffffff, 2.1);
    key.position.set(0.55, 0.9, -0.7);
    const fill = new THREE.DirectionalLight(0xcddcff, 0.75);
    fill.position.set(-0.8, 0.45, 0.6);
    const rim = new THREE.DirectionalLight(0xffd7b0, 0.5);
    rim.position.set(0.1, 0.25, 0.95);
    this.scene.add(hemi, key, fill, rim);
  }

  _initRenderer() {
    try {
      const renderer = new THREE.WebGLRenderer({
        antialias: true,
        alpha: false,
        powerPreference: 'high-performance',
      });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      renderer.toneMapping = THREE.NoToneMapping;
      renderer.setClearColor(BG_COLOR, 1);
      renderer.domElement.className = 'three-canvas';
      renderer.domElement.setAttribute('aria-label', '3D 体素预览，可拖拽旋转');
      this.container.appendChild(renderer.domElement);
      this.renderer = renderer;

      const controls = new OrbitControls(this.camera, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.09;
      controls.screenSpacePanning = true;
      controls.zoomToCursor = true;
      controls.maxPolarAngle = Math.PI * 0.495;
      controls.minDistance = 1;
      controls.maxDistance = 4000;
      controls.target.set(0, 0, 0);
      this.controls = controls;

      this._resizeObserver = new ResizeObserver(() => this.resize());
      this._resizeObserver.observe(this.container);
      this._onVisibility = () => {
        if (document.hidden) {
          this._cancelLoop();
        } else if (this._active) {
          this.start();
        }
      };
      document.addEventListener('visibilitychange', this._onVisibility);
      this.resize();
    } catch (err) {
      this._renderFailed = true;
      this.renderer = null;
      this.controls = null;
      this.container.classList.add('viewer-failed');
      this.onError(new Error(`3D 视图初始化失败（WebGL 不可用）：${err && err.message ? err.message : err}`));
    }
  }

  resize() {
    if (!this.renderer) return;
    const rect = this.container.getBoundingClientRect();
    const w = Math.max(1, Math.floor(rect.width));
    const h = Math.max(1, Math.floor(rect.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (this.renderer.getPixelRatio() !== dpr) this.renderer.setPixelRatio(dpr);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this._render();
  }

  _render() {
    if (!this.renderer) return;
    this.renderer.render(this.scene, this.camera);
  }

  start() {
    if (!this.renderer || this._raf) return;
    this._active = true;
    this.resize();
    this._raf = requestAnimationFrame(this._tick);
  }

  _tick = () => {
    this._raf = 0;
    if (!this._active || !this.renderer) return;
    if (this.controls) this.controls.update();
    this._render();
    this._raf = requestAnimationFrame(this._tick);
  };

  _cancelLoop() {
    if (this._raf) {
      cancelAnimationFrame(this._raf);
      this._raf = 0;
    }
  }

  stop() {
    this._active = false;
    this._cancelLoop();
  }

  /** 用包围盒 + 观察方向摆放相机（方向是「相机相对目标」的方向）。 */
  frameBounds(box, direction, padding = 1.25) {
    if (!this.controls || box.isEmpty()) return;
    const center = box.getCenter(new THREE.Vector3());
    const sphere = box.getBoundingSphere(new THREE.Sphere());
    const radius = Math.max(sphere.radius, 0.75);
    const fovRad = (this.camera.fov * Math.PI) / 180;
    const distance = (radius / Math.sin(fovRad / 2)) * padding;
    const dir = direction.clone().normalize();
    this.camera.position.copy(center).addScaledVector(dir, distance);
    this.camera.near = Math.max(0.05, distance / 500);
    this.camera.far = Math.max(500, distance * 40);
    this.controls.minDistance = Math.max(0.8, radius * 0.12);
    this.controls.maxDistance = Math.max(30, distance * 10);
    this.controls.target.copy(center);
    this.camera.updateProjectionMatrix();
    this.controls.update();
    this._home = { position: this.camera.position.clone(), target: center.clone() };
    this._render();
  }

  /** 直接给相机目标 + 距离（exploded.json 的 camera 用）。 */
  setCameraView(target, distance, direction) {
    if (!this.controls || !Array.isArray(target) || !(distance > 0)) return;
    const t = new THREE.Vector3(target[0], target[1], target[2]);
    const dir = direction.clone().normalize();
    this.camera.position.copy(t).addScaledVector(dir, distance);
    this.camera.near = Math.max(0.05, distance / 500);
    this.camera.far = Math.max(500, distance * 40);
    this.controls.minDistance = Math.max(0.8, distance * 0.05);
    this.controls.maxDistance = Math.max(30, distance * 12);
    this.controls.target.copy(t);
    this.camera.updateProjectionMatrix();
    this.controls.update();
    this._home = { position: this.camera.position.clone(), target: t.clone() };
    this._render();
  }

  resetCamera() {
    if (!this.controls || !this._home) return;
    this.camera.position.copy(this._home.position);
    this.controls.target.copy(this._home.target);
    this.controls.update();
    if (!this._raf) this._render();
  }

  /** 地面格网 + 坐标轴（整数格对齐）。 */
  rebuildHelpers({ minX, maxX, minZ, maxZ }, maxDimension) {
    this._disposeHelpers();
    const group = new THREE.Group();
    group.name = 'helpers';

    const x0 = Math.floor(minX);
    const x1 = Math.ceil(maxX);
    const z0 = Math.floor(minZ);
    const z1 = Math.ceil(maxZ);
    const span = Math.max(x1 - x0, z1 - z0);
    const step = Math.max(1, Math.ceil(span / 160));
    const positions = [];
    for (let x = x0; x <= x1; x += step) positions.push(x, 0, z0, x, 0, z1);
    for (let z = z0; z <= z1; z += step) positions.push(x0, 0, z, x1, 0, z);
    const gridGeo = new THREE.BufferGeometry();
    gridGeo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    const gridMat = new THREE.LineBasicMaterial({
      color: GRID_COLOR,
      transparent: true,
      opacity: 0.9,
      depthWrite: false,
    });
    const grid = new THREE.LineSegments(gridGeo, gridMat);
    grid.position.y = -0.02;
    grid.renderOrder = -1;
    group.add(grid);
    this._gridLines = grid;

    const axisLen = Math.max(AXIS_LENGTH_MIN, Math.min(16, maxDimension * 0.32));
    const axes = new THREE.AxesHelper(axisLen);
    axes.position.set(x0 - 1, 0.002, z0 - 1);
    axes.material.depthTest = true;
    group.add(axes);

    this._helpers = group;
    this.scene.add(group);
  }

  _disposeHelpers() {
    if (!this._helpers) return;
    this.scene.remove(this._helpers);
    disposeObject3D(this._helpers);
    this._helpers = null;
    this._gridLines = null;
  }

  dispose() {
    this.stop();
    if (this._resizeObserver) this._resizeObserver.disconnect();
    if (this._onVisibility) document.removeEventListener('visibilitychange', this._onVisibility);
    this._disposeHelpers();
    if (this.controls) this.controls.dispose();
    if (this.renderer) {
      this.renderer.dispose();
      if (this.renderer.domElement && this.renderer.domElement.parentNode) {
        this.renderer.domElement.parentNode.removeChild(this.renderer.domElement);
      }
    }
    this.renderer = null;
  }
}

/* ------------------------------------------------------------------ */
/* 步骤 1：整数体素模型                                                */
/* ------------------------------------------------------------------ */

export class VoxelViewer extends ThreeViewport {
  constructor(container, opts = {}) {
    super(container, opts);
    this._mesh = null;
    this._group = new THREE.Group();
    this.scene.add(this._group);
    this._normalMaterial = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.9,
      metalness: 0.0,
      flatShading: true,
    });
    this._lastBuilt = null;
  }

  get available() {
    return Boolean(this.renderer);
  }

  /**
   * 载入 model.json。返回 { voxels, bounds, skipped, warnings }（含渲染失败时）。
   */
  setModel(model) {
    const built = buildVoxelScene(model);
    this.clearContent();
    this._lastBuilt = built;
    if (!built.voxels.length) {
      this._home = null;
      return built;
    }

    this.rebuildHelpers(
      {
        minX: built.bounds.min[0] - 2,
        maxX: built.bounds.max[0] + 2,
        minZ: built.bounds.min[2] - 2,
        maxZ: built.bounds.max[2] + 2,
      },
      Math.max(
        built.bounds.max[0] - built.bounds.min[0],
        built.bounds.max[1] - built.bounds.min[1],
        built.bounds.max[2] - built.bounds.min[2],
      ),
    );

    const geometry = new THREE.BoxGeometry(1, 1, 1);
    const mesh = new THREE.InstancedMesh(geometry, this._normalMaterial, built.voxels.length);
    mesh.instanceMatrix.setUsage(THREE.StaticDrawUsage);
    const dummy = new THREE.Object3D();
    const color = new THREE.Color();
    built.voxels.forEach((v, i) => {
      dummy.position.set(v.x, v.y, v.z);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);
      color.set(v.hex);
      mesh.setColorAt(i, color);
    });
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    mesh.computeBoundingSphere();
    mesh.name = 'voxels';
    this._mesh = mesh;
    this._group.add(mesh);

    const box = new THREE.Box3(
      new THREE.Vector3(built.bounds.min[0], built.bounds.min[1], built.bounds.min[2]),
      new THREE.Vector3(built.bounds.max[0], built.bounds.max[1], built.bounds.max[2]),
    );
    // 从「前右上方」看：渲染 -Z 是数据的前脸方向。
    this.frameBounds(box, new THREE.Vector3(0.82, 0.6, -1.0), 1.3);
    return built;
  }

  clearContent() {
    for (const child of [...this._group.children]) {
      this._group.remove(child);
      child.traverse((obj) => {
        if (obj.geometry && typeof obj.geometry.dispose === 'function') obj.geometry.dispose();
        if (obj.isInstancedMesh && typeof obj.dispose === 'function') obj.dispose();
      });
    }
    this._mesh = null;
  }

  dispose() {
    this.clearContent();
    this._normalMaterial.dispose();
    super.dispose();
  }
}

/* ------------------------------------------------------------------ */
/* 步骤 2：拆件爆炸图                                                  */
/* ------------------------------------------------------------------ */

const VIEW_DIR = new THREE.Vector3(0.78, 0.55, -1.0);

export class ExplodeViewer extends ThreeViewport {
  constructor(container, opts = {}) {
    super(container, opts);
    this.onSelect = typeof opts.onSelect === 'function' ? opts.onSelect : () => {};
    this._root = new THREE.Group();
    this._labelGroup = new THREE.Group();
    this._labelGroup.name = 'labels';
    this.scene.add(this._root, this._labelGroup);

    this._normalMaterial = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.9,
      metalness: 0.0,
      flatShading: true,
    });
    this._selectedMaterial = new THREE.MeshStandardMaterial({
      color: 0xffd9b0,
      emissive: 0xff7a1a,
      emissiveIntensity: 0.55,
      roughness: 0.55,
      metalness: 0.0,
      flatShading: true,
    });

    this._parts = [];
    this._partMap = new Map();
    this._selectedId = null;
    this._explode = 1;
    this._labelsVisible = true;
    this._labelWorldHeight = 1.3;
    this._selectionBox = null;
    this._raycaster = new THREE.Raycaster();
    this._pointer = new THREE.Vector2();
    this._downPoint = null;

    this._bindPicking();
  }

  get available() {
    return Boolean(this.renderer);
  }

  get partCount() {
    return this._parts.length;
  }

  get selectedId() {
    return this._selectedId;
  }

  _bindPicking() {
    if (!this.renderer) return;
    const el = this.renderer.domElement;
    el.addEventListener('pointerdown', (e) => {
      this._downPoint = { x: e.clientX, y: e.clientY, button: e.button };
    });
    el.addEventListener('pointerup', (e) => {
      const down = this._downPoint;
      this._downPoint = null;
      if (!down || down.button !== 0) return;
      if (Math.hypot(e.clientX - down.x, e.clientY - down.y) > 5) return;
      this._pickAt(e.clientX, e.clientY);
    });
  }

  _pickAt(clientX, clientY) {
    if (!this.renderer) return;
    const rect = this.renderer.domElement.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    this._pointer.x = ((clientX - rect.left) / rect.width) * 2 - 1;
    this._pointer.y = -((clientY - rect.top) / rect.height) * 2 + 1;
    this._raycaster.setFromCamera(this._pointer, this.camera);
    const meshes = this._parts.map((p) => p.mesh).filter(Boolean);
    const hits = this._raycaster.intersectObjects(meshes, false);
    if (hits.length > 0) {
      const partId = hits[0].object.userData.partId || null;
      this.select(partId, { emit: true });
    } else {
      this.select(null, { emit: true });
    }
  }

  /**
   * 载入 parts.json + exploded.json（可带 model.json 以解析全局调色板）。
   * 返回 buildExplodeParts 的结果数组。
   */
  setData(partsDoc, explodedDoc, model, { explode = 1 } = {}) {
    this.clearContent();
    const parts = buildExplodeParts(partsDoc, explodedDoc, model);
    if (!parts.length) return parts;

    // 整体尺度：标签大小 & 相机取景用
    let maxDimension = 1;
    for (const p of parts) {
      if (!p.bounds) continue;
      maxDimension = Math.max(maxDimension, p.bounds.size[0], p.bounds.size[1], p.bounds.size[2]);
    }
    this._labelWorldHeight = Math.max(0.9, maxDimension * 0.05);

    const unionBox = new THREE.Box3();
    unionBox.makeEmpty();
    this._parts = parts.map((p) => {
      const offsetRender = dataOffsetToRender(p.offset);
      const group = new THREE.Group();
      group.name = `part-${p.id}`;
      group.position.set(offsetRender[0] * explode, offsetRender[1] * explode, offsetRender[2] * explode);

      let mesh = null;
      if (p.voxels.length) {
        const geometry = new THREE.BoxGeometry(1, 1, 1);
        mesh = new THREE.InstancedMesh(geometry, this._normalMaterial, p.voxels.length);
        mesh.instanceMatrix.setUsage(THREE.StaticDrawUsage);
        const dummy = new THREE.Object3D();
        const color = new THREE.Color();
        p.voxels.forEach((v, i) => {
          // 数据 → 渲染：rx = x+0.5, ry = z+0.5, rz = y+0.5
          dummy.position.set(v.x + 0.5, v.z + 0.5, v.y + 0.5);
          dummy.updateMatrix();
          mesh.setMatrixAt(i, dummy.matrix);
          const entry = p.palette && p.palette[v.idx];
          color.set(entry && entry.hex ? entry.hex : '#B0B4BC');
          mesh.setColorAt(i, color);
        });
        mesh.instanceMatrix.needsUpdate = true;
        if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
        mesh.computeBoundingSphere();
        mesh.frustumCulled = false;
        mesh.userData.partId = p.id;
        mesh.name = p.id;
        group.add(mesh);
      }
      this._root.add(group);

      let label = null;
      let baseLabel = null;
      if (p.bounds) {
        const centerX = (p.bounds.min[0] + p.bounds.max[0] + 1) / 2;
        const centerZ = (p.bounds.min[1] + p.bounds.max[1] + 1) / 2;
        const topY = p.bounds.max[2] + 1 + this._labelWorldHeight * 0.6;
        baseLabel = new THREE.Vector3(centerX, topY, centerZ);
        label = this._makeLabel(p.id);
        label.position.set(
          baseLabel.x + offsetRender[0] * explode,
          baseLabel.y + offsetRender[1] * explode,
          baseLabel.z + offsetRender[2] * explode,
        );
        label.visible = this._labelsVisible;
        this._labelGroup.add(label);
      }

      if (p.bounds) {
        const bmin = new THREE.Vector3(p.bounds.min[0], p.bounds.min[2], p.bounds.min[1]);
        const bmax = new THREE.Vector3(p.bounds.max[0] + 1, p.bounds.max[2] + 1, p.bounds.max[1] + 1);
        bmin.x += group.position.x;
        bmin.y += group.position.y;
        bmin.z += group.position.z;
        bmax.x += group.position.x;
        bmax.y += group.position.y;
        bmax.z += group.position.z;
        unionBox.expandByPoint(bmin);
        unionBox.expandByPoint(bmax);
      }

      return {
        data: p,
        group,
        mesh,
        label,
        offsetRender,
        baseLabel,
      };
    });

    this._partMap = new Map(this._parts.map((p) => [p.data.id, p]));
    this._explode = clamp(explode, 0, 1);

    // 地面网格 / 坐标轴：按装配状态的整体范围（再留出爆炸扩散的余量）
    let minX = Infinity;
    let maxX = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;
    for (const p of parts) {
      if (!p.bounds) continue;
      minX = Math.min(minX, p.bounds.min[0]);
      maxX = Math.max(maxX, p.bounds.max[0] + 1);
      minZ = Math.min(minZ, p.bounds.min[1]);
      maxZ = Math.max(maxZ, p.bounds.max[1] + 1);
      const off = dataOffsetToRender(p.offset);
      minX = Math.min(minX, p.bounds.min[0] + off[0]);
      maxX = Math.max(maxX, p.bounds.max[0] + 1 + off[0]);
      minZ = Math.min(minZ, p.bounds.min[1] + off[2]);
      maxZ = Math.max(maxZ, p.bounds.max[1] + 1 + off[2]);
    }
    if (!Number.isFinite(minX)) {
      minX = 0;
      maxX = 1;
      minZ = 0;
      maxZ = 1;
    }
    this.rebuildHelpers({ minX: minX - 3, maxX: maxX + 3, minZ: minZ - 3, maxZ: maxZ + 3 }, maxDimension);

    // 相机：优先用 exploded.json 的 camera（数据坐标 → 渲染坐标）
    const cam = explodedCamera(explodedDoc);
    if (cam && cam.distance > 0) {
      this.setCameraView(cam.target, cam.distance, VIEW_DIR);
    } else if (!unionBox.isEmpty()) {
      this.frameBounds(unionBox, VIEW_DIR, 1.35);
    }

    this._updateSelectionBox();
    if (!this._raf) this._render();
    return parts;
  }

  /** 爆炸系数 0–1：只改显示位移，不动几何。 */
  setExplode(t) {
    const k = clamp(t, 0, 1);
    this._explode = k;
    for (const part of this._parts) {
      part.group.position.set(
        part.offsetRender[0] * k,
        part.offsetRender[1] * k,
        part.offsetRender[2] * k,
      );
      if (part.label && part.baseLabel) {
        part.label.position.set(
          part.baseLabel.x + part.offsetRender[0] * k,
          part.baseLabel.y + part.offsetRender[1] * k,
          part.baseLabel.z + part.offsetRender[2] * k,
        );
      }
    }
    this._updateSelectionBox();
    if (!this._raf) this._render();
  }

  getExplode() {
    return this._explode;
  }

  setLabelsVisible(visible) {
    this._labelsVisible = Boolean(visible);
    for (const part of this._parts) {
      if (part.label) part.label.visible = this._labelsVisible;
    }
    if (!this._raf) this._render();
  }

  getLabelsVisible() {
    return this._labelsVisible;
  }

  select(partId, { emit = false, scrollIntoView = false } = {}) {
    const id = partId == null ? null : String(partId);
    this._selectedId = id;
    for (const part of this._parts) {
      if (!part.mesh) continue;
      const selected = part.data.id === id;
      part.mesh.material = selected ? this._selectedMaterial : this._normalMaterial;
      if (part.label) part.label.material.color.set(selected ? ACCENT : 0xffffff);
    }
    this._updateSelectionBox();
    if (!this._raf) this._render();
    if (emit) this.onSelect(id, { scrollIntoView });
  }

  _updateSelectionBox() {
    if (this._selectionBox) {
      this.scene.remove(this._selectionBox);
      disposeObject3D(this._selectionBox);
      this._selectionBox = null;
    }
    if (!this._selectedId) return;
    const part = this._partMap.get(this._selectedId);
    if (!part || !part.data.bounds) return;
    const b = part.data.bounds;
    const box = new THREE.Box3(
      new THREE.Vector3(b.min[0], b.min[2], b.min[1]),
      new THREE.Vector3(b.max[0] + 1, b.max[2] + 1, b.max[1] + 1),
    );
    box.translate(part.group.position);
    box.expandByScalar(0.22);
    const helper = new THREE.Box3Helper(box, new THREE.Color(ACCENT));
    helper.material.depthTest = false;
    helper.material.transparent = true;
    helper.material.opacity = 0.95;
    helper.renderOrder = 6;
    this._selectionBox = helper;
    this.scene.add(helper);
  }

  _makeLabel(text) {
    const scale = 2;
    const fontSize = 40;
    const padX = 18;
    const padY = 10;
    const font = `600 ${fontSize}px system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif`;
    if (!_sharedLabelMeasure) {
      _sharedLabelMeasure = document.createElement('canvas').getContext('2d');
    }
    const measure = _sharedLabelMeasure;
    measure.font = font;
    const textWidth = Math.ceil(measure.measureText(String(text)).width);
    const cssW = textWidth + padX * 2;
    const cssH = fontSize + padY * 2;
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(8, Math.round(cssW * scale));
    canvas.height = Math.max(8, Math.round(cssH * scale));
    const ctx = canvas.getContext('2d');
    ctx.scale(scale, scale);
    const radius = 8;
    ctx.beginPath();
    ctx.moveTo(radius, 0);
    ctx.lineTo(cssW - radius, 0);
    ctx.quadraticCurveTo(cssW, 0, cssW, radius);
    ctx.lineTo(cssW, cssH - radius);
    ctx.quadraticCurveTo(cssW, cssH, cssW - radius, cssH);
    ctx.lineTo(radius, cssH);
    ctx.quadraticCurveTo(0, cssH, 0, cssH - radius);
    ctx.lineTo(0, radius);
    ctx.quadraticCurveTo(0, 0, radius, 0);
    ctx.closePath();
    ctx.fillStyle = 'rgba(13, 16, 22, 0.88)';
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = 'rgba(255, 138, 42, 0.7)';
    ctx.stroke();
    ctx.font = font;
    ctx.fillStyle = '#f2f5fa';
    ctx.textBaseline = 'middle';
    ctx.fillText(String(text), padX, cssH / 2 + 1);

    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = 2;
    const material = new THREE.SpriteMaterial({
      map: texture,
      transparent: true,
      depthTest: false,
      depthWrite: false,
    });
    const sprite = new THREE.Sprite(material);
    const h = this._labelWorldHeight;
    sprite.scale.set((h * cssW) / cssH, h, 1);
    sprite.renderOrder = 10;
    return sprite;
  }

  clearContent() {
    for (const part of this._parts) {
      if (part.mesh) {
        part.mesh.geometry.dispose();
        if (typeof part.mesh.dispose === 'function') part.mesh.dispose();
      }
      if (part.label) {
        if (part.label.material.map) part.label.material.map.dispose();
        part.label.material.dispose();
      }
    }
    this._parts = [];
    this._partMap = new Map();
    this._selectedId = null;
    for (const child of [...this._root.children]) this._root.remove(child);
    for (const child of [...this._labelGroup.children]) {
      this._labelGroup.remove(child);
      if (child.material) {
        if (child.material.map) child.material.map.dispose();
        child.material.dispose();
      }
    }
    if (this._selectionBox) {
      this.scene.remove(this._selectionBox);
      disposeObject3D(this._selectionBox);
      this._selectionBox = null;
    }
    this._home = null;
  }

  dispose() {
    this.clearContent();
    this._normalMaterial.dispose();
    this._selectedMaterial.dispose();
    super.dispose();
  }
}
