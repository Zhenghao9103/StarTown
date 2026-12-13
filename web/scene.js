// 等距 3D 沙盘：只负责画面与点击，不做任何业务判断。
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { CSS2DRenderer, CSS2DObject } from 'three/addons/renderers/CSS2DRenderer.js';

// ---------------------------------------------------------------- 常量
import { ACTIONS, STAGES, NUMS, STAGE_COLORS, PILL, FLOW, SPRITE } from './town-data.js';
export { ACTIONS, PILL };

// 各站从山谷左侧依次向右展开，列车从站前经过。
const STOPS = [[-25, 0.4], [-13.8, -7.2], [-2, -12], [11, -10.2], [24, -3]];
const STATION_U = [0, 0.125, 0.25, 0.375, 0.5];
const LOOP = { y: 1.85 };
const LOTS = [[-27.6, 11.5], [-21, 16.4], [-14.4, 12.3],
  [-6.4, 12.6], [0, 16.5], [6.4, 12.2], [14.6, 12.8], [21, 16.5], [27.5, 11.8]];

// ---------------------------------------------------------------- 工具
function rng(seed) { return () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
  t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
const std = (color, o = {}) => new THREE.MeshStandardMaterial({ color, roughness: 0.78, metalness: 0.12, ...o });
const glow = (color, intensity = 2.5) => new THREE.MeshStandardMaterial({ color: 0x050505, emissive: color, emissiveIntensity: intensity, roughness: 0.6 });
function mesh(geo, mat, parent, x = 0, y = 0, z = 0, shadow = true) {
  // 楼顶用实色，避免把窗格贴图平铺在屋顶。
  if (geo.type === 'BoxGeometry' && mat.emissiveMap) {
    // 屋顶和底面采样窗格间的暗部，保留同一次绘制。
    for (let i = 8; i < 16; i++) geo.attributes.uv.setXY(i, 0, 0);
  }
  const m = new THREE.Mesh(geo, mat); m.position.set(x, y, z);
  if (shadow) { m.castShadow = true; m.receiveShadow = true; }
  parent?.add(m); return m;
}
function box(w, h, d, mat, parent, x = 0, y = 0, z = 0) { return mesh(new THREE.BoxGeometry(w, h, d), mat, parent, x, y + h / 2, z); }
function cyl(rt, rb, h, mat, parent, x = 0, y = 0, z = 0, seg = 20) { return mesh(new THREE.CylinderGeometry(rt, rb, h, seg), mat, parent, x, y + h / 2, z); }
// 用大面积、低强度的光晕模拟灯光在雾气和石板上的散射。
let falloff;
function halo(parent, color, x, y, z, size, opacity, floor = false) {
  if (!falloff) {
    const c = document.createElement('canvas'); c.width = c.height = 128;
    const ctx = c.getContext('2d'), g = ctx.createRadialGradient(64, 64, 0, 64, 64, 64);
    for (const k of [0, .08, .24, .5, .75, 1]) g.addColorStop(k, 'rgba(255,255,255,' + (1-k)**4 + ')');
    ctx.fillStyle = g; ctx.fillRect(0, 0, 128, 128); falloff = new THREE.CanvasTexture(c);
  }
  const opts = { color, map: falloff, transparent: true, depthWrite: false, opacity, blending: THREE.AdditiveBlending };
  if (floor) {
    const m = mesh(new THREE.PlaneGeometry(size, size), new THREE.MeshBasicMaterial(opts), parent, x, y, z, false);
    m.rotation.x = -Math.PI / 2;
  } else {
    const m = new THREE.Sprite(new THREE.SpriteMaterial(opts));
    m.scale.setScalar(size); m.position.set(x, y, z); parent.add(m);
  }
}
function band(parent, radius, y, mat, width = .06, x = 0, z = 0) {
  const m = mesh(new THREE.TorusGeometry(radius, width, 5, 40), mat, parent, x, y, z, false);
  m.rotation.x = Math.PI / 2; return m;
}
function rod(parent, mat, r, from, to) {
  const a = new THREE.Vector3(...from), b = new THREE.Vector3(...to);
  const m = mesh(new THREE.CylinderGeometry(r, r, a.distanceTo(b), 6), mat, parent);
  m.position.lerpVectors(a, b, .5); m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), b.sub(a).normalize());
  return m;
}

// 不同建筑共享一张低对比度细纹，避免大块纯色。
function grain(seed, size, depth) {
  const c = document.createElement('canvas'); c.width=c.height=size;
  const ctx = c.getContext('2d', {willReadFrequently:true}), pixels = ctx.createImageData(size,size), r=rng(seed);
  for (let i=0;i<pixels.data.length;i+=4) {
    const v=255-depth*(r()+r())*.5;
    pixels.data[i]=pixels.data[i+1]=pixels.data[i+2]=v; pixels.data[i+3]=255;
  }
  ctx.putImageData(pixels,0,0); return c;
}

// 每个可单独移动或拾取的分组内合并固定部件，保留各自的局部坐标、发光材质与动作。
function batchArchitecture(scene) {
  const surface = new THREE.CanvasTexture(grain(319,128,66));
  surface.wrapS=surface.wrapT=THREE.RepeatWrapping;
  const stone = new THREE.MeshLambertMaterial({vertexColors:true, map:surface});
  const p = new THREE.Vector3(), n = new THREE.Vector3(), normal = new THREE.Matrix3();
  const groups = [];
  scene.traverse(o => { if (o.isScene || o.isGroup) groups.push(o); });
  for (const group of groups) {
    const buckets = new Map();
    for (const child of group.children) {
      const m = child.material;
      if (!child.isMesh || child.isInstancedMesh || !m.isMeshStandardMaterial || m.transparent ||
          m.map || m.emissiveMap || m.side !== THREE.FrontSide || m.clippingPlanes ||
          child.geometry.type === 'TubeGeometry' || child.geometry.type === 'PlaneGeometry') continue;
      const key = m.emissive.getHex() ? m : stone;
      if (!buckets.has(key)) buckets.set(key,[]);
      buckets.get(key).push(child);
    }
    for (const [mat, parts] of buckets) {
      if (parts.length < 2) continue;
      const pos=[], normals=[], colors=[], uv=[], indices=[];
      for (const part of parts) {
        part.updateMatrix(); normal.getNormalMatrix(part.matrix);
        const {position,normal:srcNormal}=part.geometry.attributes;
        const offset=pos.length/3, index=part.geometry.index;
        for (let j=0;j<(index?.count ?? position.count);j++) indices.push(offset+(index ? index.getX(j) : j));
        for (let i=0;i<position.count;i++) {
          p.fromBufferAttribute(position,i).applyMatrix4(part.matrix);
          n.fromBufferAttribute(srcNormal,i).applyNormalMatrix(normal);
          pos.push(p.x,p.y,p.z); normals.push(n.x,n.y,n.z);
          if (mat===stone) {
            const color = part.material.color;
            const ao = .64+.55*THREE.MathUtils.smoothstep(p.y,.22,1.6);
            colors.push(color.r*ao,color.g*ao,color.b*ao);
            uv.push((Math.abs(n.x)>.7?p.z:p.x)/4,(Math.abs(n.y)>.7?p.z:p.y)/4);
          }
        }
        group.remove(part);
      }
      const geo = new THREE.BufferGeometry();
      geo.setIndex(indices); geo.setAttribute('position',new THREE.Float32BufferAttribute(pos,3));
      geo.setAttribute('normal',new THREE.Float32BufferAttribute(normals,3));
      if (mat===stone) {
        geo.setAttribute('color',new THREE.Float32BufferAttribute(colors,3));
        geo.setAttribute('uv',new THREE.Float32BufferAttribute(uv,2));
      }
      mesh(geo,mat,group,0,0,0,parts.some(part=>part.castShadow));
    }
  }
}

// 按地块内物体的落脚位置烘焙短阴影，避免实时环境光遮蔽通道。
function shadeLot(group,w,d) {
  const c=document.createElement('canvas'); c.width=160; c.height=144;
  const ctx=c.getContext('2d', {willReadFrequently:true});
  ctx.fillStyle='#656873'; ctx.fillRect(0,0,c.width,c.height);
  ctx.translate(80,72); ctx.scale(160/w,144/d);
  ctx.strokeStyle='#454850'; ctx.lineWidth=.021;
  for (let x=-3;x<=3;x++) ctx.strokeRect(x,-d/2,1,d);
  for (let z=-2.5;z<3;z++) ctx.strokeRect(-w/2,z,w,1);
  ctx.fillStyle='#283039ba'; ctx.shadowColor='#101727c0'; ctx.shadowBlur=9;
  ctx.shadowOffsetX=5; ctx.shadowOffsetY=4;
  for (const part of group.children) {
    if (!part.isMesh || part.material.transparent) continue;
    const {geometry}=part; geometry.computeBoundingBox(); part.updateMatrix();
    const bounds=geometry.boundingBox.clone().applyMatrix4(part.matrix);
    const {x,y,z}=bounds.getSize(new THREE.Vector3());
    if (bounds.max.y<=.4 || y<.32 || bounds.min.y>.65 || x*z<.2) continue;
    ctx.fillRect(bounds.min.x,bounds.min.z,x,z);
  }
  const map=new THREE.CanvasTexture(c); map.colorSpace=THREE.SRGBColorSpace;
  const floor=mesh(new THREE.PlaneGeometry(w-.2,d-.2),new THREE.MeshLambertMaterial({map}),group,0,.39,0,false);
  floor.rotation.x=-Math.PI/2; floor.receiveShadow=true;
}

// 在圆柱的展开坐标上绘制拉丝和反射带，不需要实时反射探针。
let steel;
function brushedSteel() {
  if (steel) return steel;
  const c=grain(912,128,36), g=c.getContext('2d');
  const gradient=g.createLinearGradient(0,0,c.width,0);
  ['#92959b','#d6d0bd','#7c8394','#adb2bb','#676c7b','#dfddd3','#777c89','#4b5162','#92959b']
    .forEach((v,i)=>gradient.addColorStop(i/8,v));
  g.globalCompositeOperation='multiply'; g.fillStyle=gradient; g.fillRect(0,0,128,128);
  g.globalCompositeOperation='source-over';
  for (let y=0;y<128;y+=32) {
    g.fillStyle='#29354299'; g.fillRect(0,y,128,1);
    g.fillStyle='#fff9e380'; g.fillRect(0,y+1,128,1);
  }
  const map=new THREE.CanvasTexture(c); map.colorSpace=THREE.SRGBColorSpace;
  steel = new THREE.MeshLambertMaterial({map,side:THREE.DoubleSide});
  return steel;
}

function windowTexture(cols, rows, lit, seed, color = '#ffd18c') {
  const r=rng(seed), c=document.createElement('canvas'); c.width=cols*24; c.height=rows*28;
  const g=c.getContext('2d');
  g.fillStyle='#000'; g.fillRect(0,0,c.width,c.height);
  for (let i=0;i<cols;i++) for (let j=0;j<rows;j++) {
    const x=i*24,y=j*28, on=r()<lit;
    g.globalAlpha=1;
    g.fillStyle='#303744'; g.fillRect(x,y+3,24,1);
    g.fillStyle='#111a28'; g.fillRect(x+2,y+7,20,16);
    g.fillStyle=on ? (r()<.87 ? color : '#b1dcff') : '#455774';
    g.globalAlpha=on ? .64+r()*.36 : .42;
    g.fillRect(x+3,y+8,18,12);
    g.fillStyle='#101624'; g.globalAlpha=.75;
    g.fillRect(x+12,y+8,1,12); g.fillRect(x+3,y+10,18,1);
    if (on && r()<.4) g.fillRect(x+3,y+15,5+r()*10,5);
    g.fillStyle='#7b808d'; g.fillRect(x,y+23,24,1);
  }
  const t=new THREE.CanvasTexture(c); t.colorSpace=THREE.SRGBColorSpace; return t;
}
function windowed(color, cols, rows, lit, seed, tint) {
  return new THREE.MeshStandardMaterial({ color, roughness: 0.7, metalness: 0.2,
    emissive: 0xffffff, emissiveMap: windowTexture(cols, rows, lit, seed, tint), emissiveIntensity: 1.1 });
}
function label(html, cls, parent, x, y, z) {
  const el = document.createElement('div'); el.className = cls; el.innerHTML = html;
  const o = new CSS2DObject(el); o.position.set(x, y, z); parent.add(o); return o;
}

function panel(html, cls, id) {
  const element = document.createElement('div'); element.className = cls; element.innerHTML = html;
  document.getElementById(id).append(element); return { element };
}

// ---------------------------------------------------------------- World
export class World {
  constructor(stageEl, labelEl, { onAction, onConfig, onMascot } = {}) {
    this.cb = { onAction, onConfig, onMascot };
    this.lastFrame = 0; this.time = 0;
    this.view = null;
    this.visible = true;
    this.actions = {}; this.stations = []; this.anim = [];
    this.hover = null;

    // 资源解码与 WebGL 初始化并行，避免每到一张贴图就重绘场景。
    const manager = new THREE.LoadingManager();
    manager.onLoad = () => { this.ready = true; this.dirty = true; };
    const textures = new THREE.TextureLoader(manager);
    this.terrain = textures.load('assets/land.webp');
    this.canopy = textures.load('assets/grove.webp');
    this.character = textures.load('assets/minimax-tako/spritesheet.png');

    const w = innerWidth, h = innerHeight;
    const r = this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
    // 软渲染时由 CPU 绘制每个像素，只在画面内容变化时提交新帧。
    const gl = r.getContext(), info = gl.getExtension('WEBGL_debug_renderer_info');
    this.onDemand = !!info && /swiftshader|llvmpipe|software|basic render/i.test(gl.getParameter(info.UNMASKED_RENDERER_WEBGL));
    this.dirty = true;
    this.sizeRenderer(w, h);
    r.shadowMap.enabled = !this.onDemand;
    r.shadowMap.autoUpdate = false; r.shadowMap.needsUpdate = true; r.shadowMap.type = THREE.PCFShadowMap;
    r.toneMapping = THREE.ACESFilmicToneMapping; r.toneMappingExposure = 1.22;
    stageEl.appendChild(r.domElement);
    this.labels = new CSS2DRenderer({ element: labelEl }); this.labels.setSize(w, h);

    const s = this.scene = new THREE.Scene();
    s.background = new THREE.Color(0x566588); s.fog = new THREE.Fog(0x8194ab, 109, 173);
    this.camera = new THREE.PerspectiveCamera(21, w / h, 1, 400);
    this.home = { pos: new THREE.Vector3(-15, 69, 87), target: new THREE.Vector3(0, 0, 2.25) };
    this.frameTown(w, h);
    this.camera.position.copy(this.home.pos);
    const c = this.controls = new OrbitControls(this.camera, r.domElement);
    c.target.copy(this.home.target); c.dampingFactor = 0.08;
    c.minPolarAngle = 0.45; c.maxPolarAngle = 1.05;
    c.minAzimuthAngle = -0.7; c.maxAzimuthAngle = 0.7;
    c.minDistance = 40; c.maxDistance = 120; c.screenSpacePanning = false; c.panSpeed = 0.6;
    c.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
    c.enableDamping = !this.onDemand;
    c.addEventListener('change', () => { this.dirty = true; this.movingUntil = performance.now() + 160; });
    c.update();

    this.buildLights(); this.buildGround(); this.buildMonorail();
    this.buildStations(); this.buildActions(); this.buildEntrance(); this.buildPlaza();
    this.buildForest(); this.buildLamps(); this.buildGreenery(); this.buildCars(); this.buildMascot();

    batchArchitecture(s);
    // 固定场景只生成一次阴影，动态物体不留下静止的投影。
    for (const obj of [this.train, this.orbit, ...this.cars]) obj.traverse(child => { child.castShadow = false; });
    this.raycaster = new THREE.Raycaster(); this.pointer = new THREE.Vector2();
    r.domElement.addEventListener('pointermove', (e) => this.onMove(e));
    r.domElement.addEventListener('pointerdown', (e) => { this.down = [e.clientX, e.clientY]; });
    r.domElement.addEventListener('pointerup', (e) => this.onClick(e));
    r.domElement.addEventListener('pointerleave', () => this.setHover(null));
    addEventListener('resize', () => this.resize());
    this.loop = this.loop.bind(this); requestAnimationFrame(this.loop);
  }

  sizeRenderer(w, h) {
    // 只缩放 WebGL 绘图缓冲，文字和按钮保留原生清晰度。
    const ratio = Math.min(devicePixelRatio, 1.25, Math.sqrt((this.onDemand ? 960000 : 1440000) / (w * h)));
    this.renderer.setPixelRatio(ratio);
    this.renderer.setSize(w, h);
  }
  frameTown(w, h) {
    const aspect = w / h;
    this.camera.fov = THREE.MathUtils.radToDeg(2 * Math.atan(Math.max(46.5, 81 / aspect) / 224));
    this.camera.updateProjectionMatrix();
  }
  resize() {
    const w = innerWidth, h = innerHeight;
    this.dirty = true;
    this.camera.aspect = w / h; this.frameTown(w, h);
    this.sizeRenderer(w, h); this.labels.setSize(w, h);
  }
  resetView() {
    this.camTween = { t: 0, fromP: this.camera.position.clone(), fromT: this.controls.target.clone() };
    // 清空拖拽残留惯性，确保复位动画最后一帧落在原构图。
    this.controls.enableDamping = false;
    this.controls.update();
    this.controls.enableDamping = !this.onDemand;
  }

  // ------------------------------------------------------------ 场景搭建
  buildLights() {
    const s = this.scene;
    s.add(new THREE.HemisphereLight(0xd2e2ff, 0x947966, 1.25));
    const moon = new THREE.DirectionalLight(0xffdaab, 2.22);
    moon.position.set(-35, 46, -30); moon.castShadow = true;
    moon.shadow.mapSize.set(1024, 1024); Object.assign(moon.shadow.camera, { left: -48, right: 48, top: 40, bottom: -40, near: 10, far: 140 });
    moon.shadow.bias = -0.0005; s.add(moon);
    const fill = new THREE.DirectionalLight(0xbed9f1, 1.14);
    fill.position.set(18, 30, 60); s.add(fill);
    this.activeLight = new THREE.PointLight(0xff3d8b, 0, 22, 1.6); this.activeLight.position.set(0, 6, 0); s.add(this.activeLight);
  }

  buildGround() {
    // 与地表贴图一致的道路中心线用于车辆、植被避让和路灯。
    this.roadSegs = [];
    const road = (points, loop = false) => {
      if (loop) points.push(points[0]);
      for (let i=1;i<points.length;i++) this.roadSegs.push([...points[i-1], ...points[i]]);
    };
    road([[-33,-19],[33,-19],[33,22],[-33,22]], true);
    road([[-33,6.3],[-14,6.3],[-9,7.2],[7,7.2],[14,6.3],[33,6.3]]);
    for (const x of [-10.5,10.5]) road([[x,7],[x,22]]);
    road([[-33,-5],[-20,-5],[-20,-19]]);
    road([[18,-19],[18,-3],[18,6.3]]);
    road([[-7,-19],[-7,-5],[8,-5],[8,-19]]);
    road([[-55,-42],[-44,-19],[-27,-19]]);
    road([[32,12],[40,12],[50,4],[58,4]]);
    road([[-10.5,22],[-10.5,29],[-18,37],[-18,60]]);
    // 道路纹理、树荫和草地离线烘焙，避免在首屏上逐像素绘制。
    const size = 100, map = this.terrain;
    map.colorSpace = THREE.SRGBColorSpace;
    map.anisotropy = Math.min(2, this.renderer.capabilities.getMaxAnisotropy());
    const lawn = mesh(new THREE.PlaneGeometry(size,size), new THREE.MeshLambertMaterial({map}), this.scene, 0,.06,0,false);
    lawn.rotation.x = -Math.PI/2; lawn.receiveShadow = true;
    const ground = mesh(new THREE.PlaneGeometry(600,600), std(0x213748), this.scene, 0,0,0,false);
    ground.rotation.x = -Math.PI/2;
  }

  buildMonorail() {
    const s = this.scene;
    const route = [[-29,3],[-24,4],[-16,2.5],[-10,1],[-6,2],[0,4.7],[8,4.4],
      [17,2.7],[25,2.6],[29,0],[30,-7],[27,-14],[17,-16],[0,-17],[-14,-15],[-23,-7],[-29,-3]];
    this.curve = new THREE.CatmullRomCurve3(route.map(([x,z])=>new THREE.Vector3(x,LOOP.y,z)),true);
    const rail = (r,y,mat) => mesh(new THREE.TubeGeometry(this.curve,176,r,6,true),mat,s,0,y,0);
    rail(.39,0,std(0x243045)); rail(.38,.15,std(0x9cabbc)); rail(.34,.24,std(0x263650));
    this.progressTube = rail(.115,.53,glow(0xff478f,2.1));
    this.progressTube.geometry.setDrawRange(0,0);
    rail(.09,.52,glow(0x8fd5f5,.85));
    const support = std(0x667384), foot = std(0x364155);
    for(let i=0;i<32;i++) {
      const p=this.curve.getPointAt(i/32);
      cyl(.15,.22,LOOP.y-.2,support,s,p.x,0,p.z,8);
      cyl(.32,.38,.24,foot,s,p.x,0,p.z,8);
    }
    // 流动光点
    this.flowCount = 46;
    this.flowMat = new THREE.MeshBasicMaterial({ color: 0xff3d8b }); this.flowMat.color.multiplyScalar(4);
    this.flow = new THREE.InstancedMesh(new THREE.OctahedronGeometry(.14), this.flowMat, this.flowCount);
    this.flow.frustumCulled = false; s.add(this.flow);
    // 列车
    const train = this.train = new THREE.Group(); s.add(train);
    const bodyMat = std(0xe8e5d8), winMat = windowed(0x162539, 6, 1, .85, 62);
    for (let i = 0; i < 3; i++) {
      const car = new THREE.Group(); car.position.x = -i * 1.75;
      mesh(new THREE.CapsuleGeometry(0.45, 1.1, 4, 10), bodyMat, car).rotation.z = Math.PI / 2;
      mesh(new THREE.BoxGeometry(1.35, 0.27, 0.90), winMat, car, 0, 0.12, 0, false);
      train.add(car);
    }
    this.trainU = 0; this.trainChildren = train.children;
  }

  stationBase(group, w, d, color) {
    box(w, 0.35, d, std(0x2b3c50), group, 0, 0, 0);

    const ring = glow(color, 1.2);
    [[w, 0.08, 0.08, 0, d / 2], [w, 0.08, 0.08, 0, -d / 2], [0.08, 0.08, d, w / 2, 0], [0.08, 0.08, d, -w / 2, 0]]
      .forEach(([a, b, c, x, z]) => mesh(new THREE.BoxGeometry(a, b, c), ring, group, x, 0.4, z, false));
    return ring;
  }

  buildStations() {
    const builders = [this.stCheck, this.stGrab, this.stEnv, this.stWeights, this.stUi];
    STAGES.forEach((name, i) => {
      const g = new THREE.Group(), [x,z] = STOPS[i];
      g.position.set(x,0,z); g.scale.setScalar(1.26); g.rotation.y = [-.22,-.12,.12,-.2,.18][i]; this.scene.add(g);
      const ring = this.stationBase(g, 7, 6, STAGE_COLORS[i]);
      const parts = builders[i].call(this, g, STAGE_COLORS[i]);
      this.finishStation(g,i);
      shadeLot(g,7,6);
      const sign = label(`<b>0${i+1}</b>${name}<small></small>`, 'sign sign--station future', g,
        i===1 ? -1 : 0, [5.1,6.9,4.7,6.7,5.2][i], -1.8);
      sign.element.style.setProperty('--ac',STAGE_COLORS[i]);
      halo(g, STAGE_COLORS[i], 0, .45, 1.1, 8, .36, true);
      this.stations.push({ g, ring, sign, ...parts });
    });
  }
  // ① 查资格：扫描关卡
  stCheck(g, c) {
    const wall = std(0x3b4a5c), glass = glow(c, 1.5);
    box(1.6, 2.2, 2.2, windowed(0x445566, 3, 3, 0.7, 11), g, -2.4, 0.35, 0.6);
    box(1.6, 2.2, 2.2, windowed(0x445566, 3, 3, 0.7, 12), g, 2.4, 0.35, 0.6);
    box(6.4, 0.5, 2.6, wall, g, 0, 2.55, 0.6);
    const scan = mesh(new THREE.PlaneGeometry(3, 2), new THREE.MeshBasicMaterial({ color: new THREE.Color(c).multiplyScalar(2.5), transparent: true, opacity: 0.35, side: THREE.DoubleSide, depthWrite: false }), g, 0, 1.4, 0.6, false);
    box(3.2, 0.12, 0.12, glass, g, 0, 2.45, 1.85);
    const arm = box(2.4, 0.12, 0.12, glow(0xff5050, 1.6), g, -0.4, 1.0, 2.6);
    box(4, 1.4, 1.6, windowed(0x394658, 6, 2, 0.6, 13), g, 0, 0.35, -1.9);
    return { lights: [glass], tick: (t, k) => { scan.material.opacity = 0.15 + 0.3 * k * (0.5 + 0.5 * Math.sin(t * 5)); arm.rotation.z = k > 0.9 ? 0.6 : 0; } };
  }
  // ② 抢卡：GPU 枢纽
  stGrab(g, c) {
    const rackMat = windowed(0x222739, 3, 10, 0.85, 21, '#ff5aa0'), lights = [glow(c, 2)];
    for (let i = 0; i < 4; i++) box(0.9, 2.6, 1.2, rackMat, g, -2.6 + i * 1.05, 0.35, -1.6);
    const chip = box(1.4, 0.25, 1.4, lights[0], g, 0.9, 0.35, 1.0);
    const arms = [];
    [[-0.8, 1.1], [2.6, 1.1]].forEach(([x, z]) => {
      const a = new THREE.Group(); a.position.set(x, 0.35, z); g.add(a);
      cyl(0.2, 0.28, 0.4, std(0xff9a1f), a, 0, 0, 0, 10);
      const paint = std(0xf3992f), dark = std(0x30384d);
      const side = x<0 ? 1 : -1;
      rod(a,paint,.15,[0,.33,0],[-side*.34,1.36,0]);
      rod(a,paint,.16,[-side*.34,1.36,0],[side*.71,1.84,0]);
      rod(a,dark,.08,[side*.71,1.84,0],[side*.97,1.26,0]);
      mesh(new THREE.SphereGeometry(.23,10,8),dark,a,-side*.34,1.36,0);
      arms.push(a);
    });
    // 塔吊
    const crane = new THREE.Group(); crane.position.set(2.8, 0.35, -2.2); g.add(crane);
    const ym = std(0xe0a51e, { metalness: 0.3 }); for (const x of [-.21,.21]) box(.1,6.5,.33,ym,crane,x,0,0);
    for (let i=0;i<12;i++) box(.06,.69,.12,ym,crane,0,i*.54,0).rotation.z = i%2?.67:-.67;
    const jib = new THREE.Group(); jib.position.y = 6.5; crane.add(jib); box(5, 0.25, 0.25, ym, jib, -1.6, 0, 0);
    rod(jib,ym,.05,[-4,0,0],[0,.92,0]); rod(jib,ym,.05,[0,.92,0],[1,0,0]);
    box(.045,2.75,.045,std(0x283041),jib,-3.8,-2.75,0);
    box(.26,.25,.24,ym,jib,-3.8,-2.95,0);
    box(0.8, 0.5, 0.5, std(0x666666), jib, 0.9, -0.1, 0);
    return { lights, tick: (t, k) => { arms.forEach((a, i) => a.rotation.y = k * Math.sin(t * 3 + i * 2) * 1.2); jib.rotation.y = Math.sin(t * 0.4) * 0.6;
      chip.scale.y = 1 + 0.6 * k * (0.5 + 0.5 * Math.sin(t * 8)); } };
  }
  // ③ 装环境：玻璃穹顶工坊
  stEnv(g, c) {
    box(4.6, 1.8, 3, windowed(0x4a4f5e, 8, 3, 0.55, 31), g, -0.6, 0.35, -0.8);
    for (let i = 0; i < 4; i++) { const r = box(1.15, 0.6, 3, std(0x5b6170), g, -2.35 + i * 1.15, 2.15, -0.8); r.rotation.z = 0.5; }
    const dome = mesh(new THREE.SphereGeometry(1.5, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2),
      new THREE.MeshStandardMaterial({ color: 0x9fd6ff, transparent: true, opacity: 0.35, roughness: 0.1, metalness: 0.6, emissive: c, emissiveIntensity: 0.25 }), g, 2.2, 0.35, 1.2);
    const core = glow(c, 2); cyl(0.5, 0.5, 0.9, core, g, 2.2, 0.35, 1.2);
    const gears = [];
    [[-1.6, 1.6, 0.8], [-0.3, 1.9, 0.55]].forEach(([x, z, r]) => {
      const gr = new THREE.Group(); gr.position.set(x, 0.35 + r, z); g.add(gr);
      mesh(new THREE.CylinderGeometry(r, r, 0.25, 16), std(0x9a8a6a, { metalness: 0.7 }), gr).rotation.x = Math.PI / 2;
      for (let k = 0; k < 10; k++) { const tth = box(0.18, 0.3, 0.26, std(0x9a8a6a, { metalness: 0.7 }), gr, 0, 0, 0);
        tth.position.set(Math.cos(k / 10 * 6.283) * r, Math.sin(k / 10 * 6.283) * r, 0); tth.rotation.z = k / 10 * 6.283; }
      gears.push(gr);
    });
    return { lights: [core], tick: (t, k, dt) => { gears[0].rotation.z += dt * k * 1.2; gears[1].rotation.z -= dt * k * 1.75; dome.material.emissiveIntensity = 0.15 + 0.5 * k; } };
  }
  // ④ 权重：储罐与数据塔，罐体亮灯数=已下载权重
  stWeights(g, c) {
    const tankMat = brushedSteel(); this.tankRings = [];
    [[-2.3, 1.2], [-0.7, 1.6], [-2.3, -0.6]].forEach(([x, z]) => {
      cyl(0.75, 0.75, 2.6, tankMat, g, x, 0.35, z); mesh(new THREE.SphereGeometry(0.75, 16, 8, 0, 6.283, 0, 1.57), tankMat, g, x, 2.95, z);
    });
    for (let i = 0; i < 7; i++) {
      const m = glow(c, 0.15), r = mesh(new THREE.TorusGeometry(0.78, 0.05, 6, 24), m, g, -0.7, 0.7 + i * 0.32, 1.6, false);
      r.rotation.x = Math.PI / 2; this.tankRings.push(m);
    }
    box(1.5, 5.5, 1.5, windowed(0x2b3445, 4, 14, 0.7, 41, '#9fd8ff'), g, 1.6, 0.35, -1.2);
    box(1.3, 4.2, 1.3, windowed(0x2b3445, 4, 11, 0.6, 42), g, 2.4, 0.35, 1.2);
    const top = glow(c, 2); box(0.3, 0.8, 0.3, top, g, 1.6, 5.85, -1.2);
    return { lights: [top], tick: () => {} };
  }
  // ⑤ 开界面：测地线穹顶 + 光束
  stUi(g, c) {
    const geo = new THREE.IcosahedronGeometry(2.52, 1);
    const dome = mesh(geo, new THREE.MeshStandardMaterial({ color: 0x6397b5, transparent: true, opacity: 0.34, roughness: 0.05, metalness: 0.5, emissive: c, emissiveIntensity: 0.3 }), g, 0, 0.35, 0);
    const wire = new THREE.LineSegments(new THREE.WireframeGeometry(geo), new THREE.LineBasicMaterial({ color: new THREE.Color(c).multiplyScalar(1.5) }));
    dome.position.y=1.17; wire.position.copy(dome.position); g.add(wire);
    const clip = new THREE.Plane(new THREE.Vector3(0, 1, 0), -1.4); dome.material.clippingPlanes = [clip]; wire.material.clippingPlanes = [clip];
    this.renderer.localClippingEnabled = true;
    const core = glow(c, 2.2); cyl(0.8, 1.1, 1.2, core, g, 0, 0.35, 0);
    const beamMat = new THREE.MeshBasicMaterial({ color: new THREE.Color(c).multiplyScalar(2), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending });
    const beam = mesh(new THREE.CylinderGeometry(0.35, 0.9, 14, 20, 1, true), beamMat, g, 0, 9, 0, false);
    const dishes = [];
    [[-3, 2], [3, 2], [3, -2.2]].forEach(([x, z], i) => {
      const d = new THREE.Group(); d.position.set(x, 0.35, z); g.add(d); cyl(0.08, 0.1, 1.1, std(0x99a), d);
      const dish = mesh(new THREE.SphereGeometry(0.55, 14, 6, 0, 6.283, 0, 1.0), std(0xdde4ee, { side: THREE.DoubleSide }), d, 0, 1.3, 0);
      dish.rotation.x = -0.9; dishes.push(d);
    });
    return { lights: [core], beam, tick: (t, k) => { dishes.forEach((d, i) => d.rotation.y = Math.sin(t * 0.3 + i) * 0.8); beamMat.opacity = this.uiBeam * (0.35 + 0.1 * Math.sin(t * 3)); } };
  }

  finishStation(g, i) {
    const ivory = std(0xe7dbbd), iron = std(0x23324a), gold = std(0xe3a85e);
    const warm = glow(0xffcc89,1.9), cyan=glow(0x6ddfff,2.4);
    if (i===0) {
      box(6.78,.18,2.86,iron,g,0,3.05,.6);
      box(6.68,.085,2.75,glow(0x57ffc6,2),g,0,3.24,.6);
      box(6.36,.13,2.57,ivory,g,0,3.32,.6);
      for (const x of [-1.38,1.38]) {
        box(.12,1.3,.14,ivory,g,x,.35,2.65);
        box(.14,.15,.16,warm,g,x,1.65,2.65);
      }
      for (const x of [-2.45,2.45]) {
        box(1.1,.2,.9,iron,g,x,3.45,.52);
        for(let j=0;j<6;j++) box(.08,.06,.72,std(0x7b8791),g,x-.4+j*.16,3.65,.52);
      }
      for(let j=0;j<9;j++) box(.03,.035,2.54,std(0xada69b),g,-1.63+j*.41,3.45,.6);
    } else if (i===1) {
      box(2,.14,2,iron,g,.9,.4,1);
      box(1.36,.035,1.36,glow(0xff5cb1,2.6),g,.9,.63,1);
      for(let j=0;j<8;j++) for(const d of [-1,1]) box(.09,.12,.33,gold,g,.2+j*.2,.54,1+d*.83);
      halo(g,0xff349c,.9,.92,1.1,5,.78);
      for (let j=0;j<4;j++) {
        box(.94,.16,1.25,iron,g,-2.6+j*1.05,2.95,-1.6);
        box(.6,.07,.85,std(0x627484),g,-2.6+j*1.05,3.12,-1.6);
      }
    } else if (i===2) {
      for(const x of [-2.42,-1.28,-.14,1]) {
        box(1.12,.08,3.24,iron,g,x,2.71,-.8).rotation.z=.5;
        box(.1,.15,3.2,warm,g,x-.51,2.34,-.8);
      }
      for(const x of [-2.32,-1.72]) {
        cyl(.22,.32,1.8,iron,g,x,2.48,-1.68);
        cyl(.25,.25,.15,ivory,g,x,4.19,-1.68);
        cyl(.19,.19,.08,iron,g,x,4.34,-1.68);
      }
      for (const [y,r] of [[.64,1.52],[1.22,1.24],[1.68,.71]]) band(g,r,y,gold,.05,2.2,1.2);
      for (let k=0;k<5;k++) {
        const arch=mesh(new THREE.TorusGeometry(1.52,.036,5,28,Math.PI),ivory,g,2.2,.35,1.2);
        arch.rotation.y=k*Math.PI/5;
      }
      halo(g,0xffb453,2.2,1.4,1.9,4,.5);
    } else if (i===3) {
      for(const [x,z,y,w] of [[1.6,-1.2,5.85,1.5],[2.4,1.2,4.55,1.3]]) {
        box(w+.14,.21,w+.14,iron,g,x,y,z);
        box(w-.32,.25,w-.32,std(0x929197),g,x,y+.21,z);
        box(w-.57,.15,w-.57,iron,g,x,y+.46,z);
        for(const d of [-1,1]) box(.11,y,.11,ivory,g,x+w*d/2,.36,z+w/2);
      }
      for(const z of [1.2,-.6]) {
        for(const y of [.68,2,2.91]) band(g,.76,y,y===2?warm:iron,.061,-2.3,z);
        cyl(.23,.27,.2,iron,g,-2.3,3.63,z);
      }
      box(1.62,1.28,2,windowed(0x576278,5,2,.88,46),g,-.55,.35,-1.65);
      for(const z of [-2,-1.6]) rod(g,ivory,.12,[-1,1.82,z],[1.1,1.82,z]);
    } else {
      cyl(2.62,2.74,.83,windowed(0x36465f,34,1,.86,48),g,0,.37,0,48);
      for (const y of [.48,1.25]) band(g,2.67,y,iron,.12);
      band(g,2.55,1.4,cyan,.06); band(g,1.38,1.56,cyan,.045);
      mesh(new THREE.OctahedronGeometry(.72),glow(0x85ebff,3),g,0,2.26,0);
      for(let j=0;j<3;j++) box(1.4,.19,.24,ivory,g,0,.38+j*.17,3-j*.2);
      halo(g,0x42d8ff,0,2.2,1,8,.86);
    }
  }

  finishLot(g, key, color) {
    const metal=std(0x647489), dark=std(0x242d42), ivory=std(0xd1c5b4), trim=glow(color,1.55);
    const vent = (x,y,z,r) => {
      box(r*2.4,.19,r*2.4,metal,g,x,y,z);
      cyl(r,r,.09,dark,g,x,y+.19,z,12);
      for(let j=0;j<4;j++) box(r*1.64,.04,.045,metal,g,x,y+.28,z+r*(j-1.5)*.38);
    };
    switch(key) {
      case 'auto':
        for(const x of [-1.5,0,1.5]) for(let j=0;j<4;j++) cyl(.17,.21,.1,dark,g,x,1.71+j*.19,-.6);
        for(const x of [-1.6,-.86,-.12]) {
          box(.31,1.1,.82,metal,g,x,.38,1.63);
          box(.14,.72,.84,trim,g,x,.55,1.64);
        }
        break;
      case 'l4':
        box(4.14,.22,3.16,dark,g,0,2.74,-.4);
        for(const x of [-1.27,0,1.27]) vent(x,2.96,-.44,.47);
        for(const x of [-1.86,1.86]) box(.24,2.2,3.1,metal,g,x,.37,-.4);
        break;
      case 'a100':
        vent(-1,5.06,-.6,.61); vent(1.2,3.75,.4,.54);
        for (const x of [-1.86,-.14]) box(.1,4.7,.1,metal,g,x,.35,.31);
        break;
      case 'open':
        for(let j=0;j<4;j++) box(2.1,.15,.37,ivory,g,0,.4+j*.12,2.25-j*.36);
        for(const x of [-1.71,1.71]) {
          box(.14,2.9,.09,trim,g,x,.74,.48);
          box(.57,1.95,.86,metal,g,x*1.27,.37,.34);
        }
        box(2.7,.13,.12,trim,g,0,4.22,.56);
        halo(g,0x48caff,0,2.1,.4,5,.52); break;
      case 'upload':
        for (let j=0;j<3;j++) box(.46,.48,.43,std(0xb78c53),g,.72+j*.54,.36,1.75);
        for (const x of [-1.25,-.22]) box(.92,1.35,.12,dark,g,x,.36,.96);
        break;
      case 'reconnect':
        for (const z of [-1.27,-.72,-.17,.38]) {
          const rib=mesh(new THREE.TorusGeometry(2.34,.073,5,20,Math.PI),metal,g,0,.37,z); rib.scale.y=.77;
        }
        for(const z of [2.33,2.04,1.75]) mesh(new THREE.TorusGeometry(1.29,.115,6,24,Math.PI),metal,g,0,.36,z);
        for(const x of [-1.6,1.6]) box(.4,1.23,1.4,dark,g,x,.38,1.41);
        for(const y of [3.6,4,4.4]) box(.5,.08,.48,ivory,g,1.6,y,-.8);
        break;
      case 'cancel':
        box(2.72,.09,2.1,trim,g,-.6,2.32,-.4);
        box(2.61,.12,2.0,metal,g,-.6,2.41,-.4);
        vent(-1.39,2.55,-.72,.31);
        for(const x of [-1.85,.65]) box(.15,1.82,.18,ivory,g,x,.36,.61);
        box(1.15,.58,1.4,dark,g,1.65,.36,-.82);
        break;
      case 'release':
        for(const [x,z] of [[-1.1,-.4],[1.2,.4]]) {
          band(g,1.16,3.96,dark,.11,x,z); band(g,1.02,3.53,trim,.09,x,z);
          cyl(.87,.87,.03,dark,g,x,3.52,z);
        }
        break;
      case 'check':
        for (const k of [-1,1]) for (let j=0;j<4;j++)
          rod(g,metal,.055,[k*.54,.38+j*1.09,.54],[-k*.54,1.47+j*1.09,.54]);
        cyl(.85,.85,.13,dark,g,0,4.73,0);
        break;
    }
  }

  buildActions() {
    const builders = { auto: this.bSubstation, l4: this.bServer, a100: this.bCompute, open: this.bPortal, upload: this.bWarehouse,
      reconnect: this.bTunnel, cancel: this.bBooth, release: this.bCooling, check: this.bRadar };
    ACTIONS.forEach(([key, text, desc, color], i) => {
      const g = new THREE.Group(); g.position.set(LOTS[i][0], 0, LOTS[i][1]); g.rotation.y = i % 3 === 2 ? -.36 : .12; this.scene.add(g);
      g.userData.owner = key;
      const ring = this.stationBase(g, 5, 4.6, color);
      const parts = builders[key].call(this, g, color);
      this.finishLot(g,key,color);
      shadeLot(g,5,4.6);
      const sign = label(text, 'sign sign--action', g, 0, .55, 3.08);
      sign.element.style.setProperty('--ac', color);
      halo(g,color,0,.46,1.75,6,.45,true);
      sign.element.addEventListener('mouseenter', () => this.setHover(key));
      sign.element.addEventListener('mouseleave', () => this.setHover(null));
      sign.element.addEventListener('click', () => this.trigger(key));
      this.actions[key] = { key, text, desc, color, g, ring, sign, enabled: false, level: 0.2, ...parts };
    });
  }
  bSubstation(g, c) {
    const L = [glow(c, 2.2)], m = std(0x5d6475, { metalness: 0.5 });
    for (let i = 0; i < 3; i++) { box(0.9, 1.3, 1.1, m, g, -1.5 + i * 1.5, 0.35, -0.6); cyl(0.08, 0.08, 0.9, L[0], g, -1.5 + i * 1.5, 1.65, -0.6, 6); }
    const fr = std(0x8892a2, { metalness: 0.6 });
    [-2, 2].forEach((x) => box(0.15, 3.4, 0.15, fr, g, x, 0.35, 1.2)); box(4.2, 0.15, 0.15, fr, g, 0, 3.6, 1.2);
    for (let i = 0; i < 5; i++) box(0.06, 0.06, 2, L[0], g, -1.6 + i * 0.8, 3.4, 0.3);
    box(1.8, 1.6, 1.2, windowed(0x3d4456, 4, 3, 0.6, 51), g, 1.2, 0.35, 1.4);
    return { lights: L };
  }
  bServer(g, c) {
    const L = [glow(c, 2)];
    box(4, 2.2, 3, windowed(0x2d3243, 10, 4, 0.75, 61, '#ff7ab8'), g, 0, 0.35, -0.4);
    box(4.1, 0.2, 3.1, L[0], g, 0, 2.55, -0.4);
    for (let i = 0; i < 4; i++) box(0.6, 1.4, 0.8, windowed(0x161a24, 2, 6, 0.9, 62 + i, '#ff7ab8'), g, -1.5 + i * 1, 0.35, 1.7);
    return { lights: L };
  }
  bCompute(g, c) {
    const L = [glow(c, 2)];
    box(1.8, 4.6, 1.8, windowed(0x262b3c, 4, 12, 0.7, 71, '#d08aff'), g, -1, 0.35, -0.6);
    box(1.6, 3.4, 1.6, windowed(0x262b3c, 4, 9, 0.7, 72, '#d08aff'), g, 1.2, 0.35, 0.4);
    [1.5, 3, 4.5].forEach((y) => box(1.9, 0.1, 1.9, L[0], g, -1, 0.35 + y, -0.6));
    box(3.6, 0.8, 1.2, windowed(0x3a3f50, 8, 1, 0.5, 73), g, 0, 0.35, 1.7);
    return { lights: L };
  }
  bPortal(g, c) {
    const L = [glow(c, 2.4)], st = std(0x6c7a90, { metalness: 0.4 });
    box(0.9, 3.6, 0.9, st, g, -1.7, 0.35, 0); box(0.9, 3.6, 0.9, st, g, 1.7, 0.35, 0); box(4.3, 0.7, 1.1, st, g, 0, 3.95, 0);
    const ring = mesh(new THREE.TorusGeometry(1.25, 0.12, 8, 32), L[0], g, 0, 2.05, 0.1, false);
    const cv = document.createElement('canvas'); cv.width = cv.height = 128; const x = cv.getContext('2d');
    const gr = x.createRadialGradient(64, 64, 4, 64, 64, 64); gr.addColorStop(0, '#ffffff'); gr.addColorStop(0.35, c); gr.addColorStop(1, 'rgba(0,0,0,0)');
    x.fillStyle = gr; x.fillRect(0, 0, 128, 128);
    for (let i = 0; i < 5; i++) { x.strokeStyle = 'rgba(255,255,255,.5)'; x.beginPath(); x.arc(64, 64, 14 + i * 9, i, i + 2.4); x.stroke(); }
    const t2 = new THREE.CanvasTexture(cv); t2.colorSpace = THREE.SRGBColorSpace;
    const discMat = new THREE.MeshBasicMaterial({ map: t2, transparent: true, depthWrite: false, side: THREE.DoubleSide, blending: THREE.AdditiveBlending });
    const disc = mesh(new THREE.CircleGeometry(1.15, 32), discMat, g, 0, 2.05, 0.1, false);
    box(3.4, 0.25, 2.6, std(0x3b4558), g, 0, 0.35, 1.2);
    return { lights: L, tick: (t, k, dt) => { disc.rotation.z -= dt * (0.4 + 2.5 * k); discMat.opacity = 0.15 + 0.85 * k; ring.rotation.z += dt * 0.3 * k; } };
  }
  bWarehouse(g, c) {
    const L = [glow(c, 1.6)];
    box(4, 1.9, 2.8, windowed(0x5a6070, 6, 2, 0.4, 81), g, 0, 0.35, -0.5);
    for(const side of [-1,1]) {
      const pitch = side*.37;
      box(4.32,.13,1.76,std(0x475f76),g,0,2.46,-.5+side*.8).rotation.x=pitch;
      for(let i=0;i<16;i++) box(.035,.045,1.75,std(0x81939a),g,-2+i*.267,2.59,-.5+side*.8).rotation.x=pitch;
    }
    box(4.4,.12,.18,std(0x87949c),g,0,2.84,-.5);
    // Drive 三色标
    const cv = document.createElement('canvas'); cv.width = cv.height = 128; const x = cv.getContext('2d');
    const P = (pts, col) => { x.fillStyle = col; x.beginPath(); pts.forEach(([a, b], i) => i ? x.lineTo(a, b) : x.moveTo(a, b)); x.closePath(); x.fill(); };
    P([[44, 14], [84, 14], [124, 84], [104, 118]], '#ffcd40'); P([[44, 14], [4, 84], [24, 118], [64, 48]], '#0f9d58'); P([[24, 118], [104, 118], [124, 84], [44, 84]], '#4285f4');
    const t = new THREE.CanvasTexture(cv); t.colorSpace = THREE.SRGBColorSpace;
    const logo = mesh(new THREE.PlaneGeometry(1.2, 1.2), new THREE.MeshStandardMaterial({ map: t, transparent: true, emissive: 0xffffff, emissiveMap: t, emissiveIntensity: 0.9 }), g, 1.1, 1.4, 0.92, false);
    L.push(logo.material);
    box(3, 0.08, 0.08, L[0], g, -0.4, 2.3, 0.92);
    const truck = new THREE.Group(); truck.position.set(-1.2, 0.35, 1.8); g.add(truck);
    box(1.4, 0.9, 0.8, std(0xe8a33a), truck, -0.2, 0.15, 0); box(0.6, 0.7, 0.8, std(0x3c6ea8), truck, 0.85, 0.15, 0);
    return { lights: L };
  }
  bTunnel(g, c) {
    const L = [glow(c, 2)], rock = std(0x697a87, { roughness: 1 });
    const hill = mesh(new THREE.SphereGeometry(2.4, 16, 10, 0, 6.283, 0, 1.4), rock, g, 0, 0.35, -0.6); hill.scale.set(1, 0.75, 0.8);
    const arch = mesh(new THREE.CylinderGeometry(1.1, 1.1, 2.8, 20, 1, true, 0, Math.PI), std(0x6d7684, { side: THREE.DoubleSide }), g, 0, 0.35, 0.9);
    arch.rotation.set(Math.PI / 2, 0, Math.PI / 2);
    const mouth = mesh(new THREE.CircleGeometry(1.0, 20, 0, Math.PI), glow(0xffd28a, 1.3), g, 0, 0.36, 2.25, false);
    const rim = mesh(new THREE.TorusGeometry(1.12, 0.09, 6, 20, Math.PI), L[0], g, 0, 0.36, 2.3, false);
    box(0.12, 4, 0.12, std(0x9aa3b0), g, 1.6, 1.6, -0.8);
    const blink = glow(0xff4040, 3); mesh(new THREE.SphereGeometry(0.16, 8, 6), blink, g, 1.6, 5.7, -0.8, false);
    return { lights: L, tick: (t) => { blink.emissiveIntensity = Math.sin(t * 4) > 0 ? 3.5 : 0.2; } };
  }
  bBooth(g, c) {
    const L = [glow(c, 2.2)];
    box(2.6, 1.8, 2, windowed(0x4a3a40, 4, 2, 0.8, 91, '#ff8a8a'), g, -0.6, 0.35, -0.4);
    box(2.8, 0.2, 2.2, std(0x30333d), g, -0.6, 2.15, -0.4);
    const beacon = new THREE.Group(); beacon.position.set(-0.6, 2.35, -0.4); g.add(beacon);
    mesh(new THREE.CylinderGeometry(0.25, 0.25, 0.4, 12), L[0], beacon, 0, 0.2, 0, false);
    const lamp = new THREE.SpotLight(0xff3030, 0, 10, 0.5, 0.6); lamp.position.set(0, 0.3, 0); lamp.target.position.set(4, -2, 0); beacon.add(lamp, lamp.target);
    // STOP 牌
    const post = std(0x888888); box(0.08, 1.6, 0.08, post, g, 1.6, 0.35, 1.2);
    const stop = mesh(new THREE.CylinderGeometry(0.5, 0.5, 0.06, 8), L[0], g, 1.6, 2.2, 1.2, false); stop.rotation.x = Math.PI / 2;
    for (let i = 0; i < 4; i++) box(0.5, 0.5, 0.06, std(0xe0b030), g, -1.9 + i * 0.6, 0.35, 1.6).rotation.z = i % 2 ? 0.3 : -0.3;
    return { lights: L, tick: (t, k, dt) => { beacon.rotation.y += dt * 4 * k; lamp.intensity = 25 * k; } };
  }
  bCooling(g, c) {
    const pts = []; for (let i = 0; i <= 10; i++) { const y = i / 10 * 3.6; pts.push(new THREE.Vector2(1.05 - 0.45 * Math.sin(i / 10 * Math.PI) + 0.12 * i / 10, y)); }
    const geo = new THREE.LatheGeometry(pts, 24), m = brushedSteel();
    const L = [glow(c, 1.8)];
    [[-1.1, -0.4], [1.2, 0.4]].forEach(([x, z]) => { mesh(geo, m, g, x, 0.35, z); mesh(new THREE.TorusGeometry(1.0, 0.06, 6, 24), L[0], g, x, 1.0, z, false).rotation.x = Math.PI / 2; });
    // 蒸汽
    const cv = document.createElement('canvas'); cv.width = cv.height = 64; const x = cv.getContext('2d');
    const gr = x.createRadialGradient(32, 32, 2, 32, 32, 32); gr.addColorStop(0, 'rgba(255,255,255,.8)'); gr.addColorStop(1, 'rgba(255,255,255,0)'); x.fillStyle = gr; x.fillRect(0, 0, 64, 64);
    const tex = new THREE.CanvasTexture(cv), puffs = [];
    for (let i = 0; i < 14; i++) { const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false, opacity: 0.4, color: 0xbfcbe0 }));
      s.userData = { x: i % 2 ? -1.1 : 1.2, z: i % 2 ? -0.4 : 0.4, ph: i / 14 }; g.add(s); puffs.push(s); }
    return { lights: L, tick: (t, k) => puffs.forEach((p) => { const f = (t * 0.25 + p.userData.ph) % 1;
      p.position.set(p.userData.x + f * 0.6, 3.9 + f * 2.8, p.userData.z); p.scale.setScalar(0.8 + f * 1.8); p.material.opacity = (1 - f) * (0.12 + 0.38 * k); }) };
  }
  bRadar(g, c) {
    const L = [glow(c, 2)], st = std(0x8a93a3, { metalness: 0.5 });
    const legs = [[-0.8, -0.8], [0.8, -0.8], [0.8, 0.8], [-0.8, 0.8]];
    legs.forEach(([x, z]) => { const l = box(0.12, 4.4, 0.12, st, g, x * 0.7, 0.35, z * 0.7); l.rotation.set(z * 0.08, 0, -x * 0.08); });
    for (let i = 1; i < 4; i++) box(1.3 - i * 0.12, 0.08, 1.3 - i * 0.12, st, g, 0, 0.35 + i * 1.1, 0);
    const head = new THREE.Group(); head.position.set(0, 4.8, 0); g.add(head);
    const dish = mesh(new THREE.SphereGeometry(1, 16, 6, 0, 6.283, 0, 0.9), std(0xe4e9f0, { side: THREE.DoubleSide }), head, 0, 0.3, 0); dish.rotation.x = -1.2;
    mesh(new THREE.SphereGeometry(0.14, 8, 6), L[0], head, 0, 0.5, 0.7, false);
    box(1.8, 1.2, 1.4, windowed(0x394252, 4, 2, 0.6, 99), g, -1.2, 0.35, 1.3);
    return { lights: L, tick: (t, k, dt) => { head.rotation.y += dt * (0.4 + 2.6 * (this.view?.action === 'check' ? 1 : 0)) * Math.max(k, 0.3); } };
  }

  buildEntrance() {
    const g = new THREE.Group(); g.position.set(-32, 0, -17.8); g.rotation.y = -.48; this.scene.add(g);
    const st = std(0x6b7385), L = glow(0x5fe1ff, 2.4);
    [-2.2, 2.2].forEach((z) => { box(1, 4.4, 1, st, g, 0, 0, z); box(1.1, 0.25, 1.1, L, g, 0, 4.4, z); });
    box(1, 0.8, 5.4, st, g, 0, 4.4, 0); box(0.2, 0.12, 5.2, L, g, 0.55, 4.8, 0);

    for (const z of [-2.2,2.2]) {
      box(.09,3.24,.49,L,g,.52,.48,z);
      box(1.31,.28,1.31,st,g,0,.08,z);
    }
    for(let i=-2;i<=2;i++) box(1.15,.105,.065,st,g,0,5.24,i);

    // 吉祥物家：发光圆台
    const home = new THREE.Group(); home.position.set(-26, 0, -13); this.scene.add(home);
    cyl(2.9, 3.05, 0.5, std(0x7a8298), home, 0, 0, 0, 40); cyl(2.92, 2.92, 0.08, std(0xd3b0a8), home, 0, 0.5, 0, 40);
    const inset = glow(0xffca76,2.3);
    for (let i=0;i<12;i++) {
      const a = i/12*Math.PI*2;
      cyl(.12,.15,.16,inset,home,Math.cos(a)*3.24,.1,Math.sin(a)*3.24,8);
    }
    band(home,2.88,.53,glow(0xffca76,3),.09);
    halo(home,0xff9966,0,.16,0,13,.65,true);
    this.homeSpot = new THREE.Vector3(-26, 0.58, -13);
    // 参数检查站
    const cp = new THREE.Group(); cp.position.set(-29.4, 0, 2.5); this.scene.add(cp);
    box(1.6, 1.8, 1.6, windowed(0x4c5568, 2, 2, 0.9, 7), cp, 0, 0, 0); box(1.9, 0.2, 1.9, std(0x30333d), cp, 0, 1.8, 0);
    box(0.1, 3.4, 0.1, std(0x888888), cp, 1.2, 0, 0.6);
    this.configSigns = ['unlimited', 'interval', 'preset'].map((k, i) => {
      const o = panel('', 'sign sign--config', 'settings');
      o.element.addEventListener('click', (e) => { e.stopPropagation(); this.cb.onConfig?.(o.element); });
      return o;
    });
  }

  buildPlaza() {
    // 黄铜天球仪和水镜。两道交叉轨道围着发光星核。
    const g = new THREE.Group(); g.position.set(0, 0, -.35); this.scene.add(g);
    const brass = std(0xf0aa54, {metalness:.28, roughness:.35}), navy = std(0x2a3d56);
    const porcelain = std(0xd7c6ac), light = glow(0xffba64, 2.8);
    cyl(4.68,4.8,.25,navy,g,0,0,0,72);
    cyl(4.4,4.55,.12,std(0x14637b,{metalness:.35,roughness:.2}),g,0,.25,0,72);
    band(g,4.52,.3,brass,.12); band(g,4.25,.4,glow(0x6af4ff,1.6));
    for(let i=0;i<32;i++) {
      const a=i*Math.PI/16;
      const node=box(.12,.12,i%4===0?.48:.24,i%4===0?light:brass,g,Math.sin(a)*3.94,.36,Math.cos(a)*3.94);
      node.rotation.y=a;
    }
    for (const [r,y,h,m] of [[2.6,.37,.24,porcelain],[2.32,.61,.23,navy],[2,.84,.18,brass],[1.7,1.02,.32,navy]]) {
      cyl(r,r+.1,h,m,g,0,y,0,48);
    }
    this.plazaRing = glow(0xff3d8b, 1.5);
    band(g,2.35,.77,this.plazaRing,.08);
    this.projector = glow(0xff3d8b, 2.5);
    cyl(1.38,1.5,.16,this.projector,g,0,1.34,0,48);
    const orbit = this.orbit = new THREE.Group(); orbit.position.y=4.8; g.add(orbit);
    for(const [radius,tilt,twist] of [[3.3,.35,-.65],[2.9,1.02,.55],[2.25,-.64,.48]]) {
      const hoop = new THREE.Group(); hoop.rotation.set(tilt,twist,.2); orbit.add(hoop);
      mesh(new THREE.TorusGeometry(radius,.083,6,64),brass,hoop);
      mesh(new THREE.TorusGeometry(radius-.12,.024,4,64),light,hoop);
      mesh(new THREE.SphereGeometry(.24,16,12),light,hoop,-radius,0,0);
    }
    mesh(new THREE.IcosahedronGeometry(1.2,1),glow(0xffc372,3.25),orbit);
    const ray = glow(0xffdd89,2);
    for(let i=0;i<10;i++) {
      const a = i*Math.PI/5;
      mesh(new THREE.OctahedronGeometry(.17),ray,orbit,Math.sin(a)*1.57,Math.cos(a)*1.57,0).scale.y = i%5===0?3:1;
    }
    halo(g,0xffa54a,0,4.8,1,11,.94);
    halo(g,0xfbb456,0,1.56,0,11,.6,true);
    this.ribbon = panel('<div class="tele"></div><div class="note"></div>', 'ribbon', 'readout');
  }

  buildForest() {
    // 每个树冠只用两个三角形。图集内已绘制枝叶和明暗，镜头改变时只更新朝向。
    const rand = rng(42), trees = [];
    for (let i = 0; i < 1370; i++) {
      const x = rand()*102-51, z = rand()*68-38;
      if (Math.abs(x)<35 && z>-21 && z<25.4) continue;
      if (z>24 && x>-13 && x<-8 || x>32 && Math.abs(z-12)<2.3 || x<-32 && Math.abs(z+19)<2.3) continue;
      const autumn = Math.sin(x*.54)+Math.cos(z*.67)>1.28;
      trees.push([x,z,.72+rand()*1.22,autumn ? 6+Math.floor(rand()*2) : Math.floor(rand()*6)]);
    }
    for (const [x,z] of [[-30,-7],[-31,-11],[-21,1],[-17,-1],[-16,-14],[-10,-13],[-10,-12],[-6,-3],[6,-3],
      [9,-3],[13,-3],[15,-4],[20,-12],[24,-10],[28,-8],[30,-6],[30,3],[30,16],[13,18],[-30,17],[-16,18]]) {
      for (let i=0;i<4;i++) trees.push([x+rand()*2-1,z+rand()*2-1,.46+rand()*.59,i===0?6:Math.floor(rand()*6)]);
    }
    const atlas = this.canopy;
    atlas.colorSpace = THREE.SRGBColorSpace;
    const geo = new THREE.PlaneGeometry(1,1).translate(0,.475,0);
    const tile = new THREE.InstancedBufferAttribute(new Float32Array(trees.length*2),2);
    geo.setAttribute('tile',tile);
    const mat = new THREE.MeshBasicMaterial({ map:atlas, alphaTest:.43, toneMapped:false });
    mat.onBeforeCompile = shader => {
      shader.vertexShader = 'attribute vec2 tile;\n' + shader.vertexShader.replace('#include <uv_vertex>',
        '#include <uv_vertex>\n vMapUv = (vMapUv*.99+.005+tile)*vec2(.25,.5);');
    };
    const m = new THREE.InstancedMesh(geo,mat,trees.length);
    m.frustumCulled=false;
    this.scene.add(m);
    const o = new THREE.Object3D(), col = new THREE.Color();
    const sizes = trees.map(([x,z,s,k],i) => {
      tile.setXY(i,k%4,1-Math.floor(k/4));
      const shade = (.54 + rand()*.38) * (k > 5 ? .78 : 1);
      m.setColorAt(i,col.setRGB(shade*.81,shade*.9,shade));
      const h = s*(k<3 ? 4.35 : 3.6);
      return [h*(k<3 ? .67 : .94)*(.83+rand()*.26),h];
    });
    const facing = new THREE.Quaternion();
    const faceTrees = () => {
      if (facing.angleTo(this.camera.quaternion) < .001) return;
      facing.copy(this.camera.quaternion);
      o.quaternion.copy(this.camera.quaternion);
      trees.forEach(([x,z],i) => {
        o.position.set(x,.08,z); o.scale.set(...sizes[i],1); o.updateMatrix();
        m.setMatrixAt(i,o.matrix);
      });
      m.instanceMatrix.needsUpdate=true;
    };
    faceTrees();
    this.controls.addEventListener('change',faceTrees);
  }

  buildLamps() {
    const pos = [];
    this.roadSegs.forEach(([x1, z1, x2, z2]) => {
      const len = Math.hypot(x2 - x1, z2 - z1), n = Math.max(1, Math.round(len / 7)), nx = -(z2 - z1) / len, nz = (x2 - x1) / len;
      for (let i = 0; i < n; i++) { const t = (i+.5) / n, side = i % 2 ? 1 : -1;
        pos.push([x1 + (x2 - x1) * t + nx * 1.95 * side, z1 + (z2 - z1) * t + nz * 1.95 * side, -nx * side, -nz * side]); }
    });
    this.lampPos = pos;
    const metal = std(0x39404c, { metalness: 0.4 });
    const post = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.05, 0.08, 2.6, 6), metal, pos.length);
    const arm = new THREE.InstancedMesh(new THREE.BoxGeometry(0.75, 0.06, 0.06), metal, pos.length);
    const head = new THREE.InstancedMesh(new THREE.BoxGeometry(0.28, 0.22, 0.24), glow(0xffb665, 3.1), pos.length);
    const cv = document.createElement('canvas'); cv.width = cv.height = 128; const g = cv.getContext('2d');
    const gr = g.createRadialGradient(64, 64, 2, 64, 64, 64);
    gr.addColorStop(0, 'rgba(255,214,150,.9)'); gr.addColorStop(0.4, 'rgba(255,180,90,.32)'); gr.addColorStop(1, 'rgba(255,160,60,0)');
    g.fillStyle = gr; g.fillRect(0, 0, 128, 128);
    const tex = new THREE.CanvasTexture(cv); tex.colorSpace = THREE.SRGBColorSpace;
    const pool = new THREE.InstancedMesh(new THREE.PlaneGeometry(5.6, 5.6),
      new THREE.MeshBasicMaterial({ map: tex, transparent: true, opacity: 0.34, depthWrite: false, blending: THREE.AdditiveBlending }), pos.length);
    const mist = new THREE.InstancedMesh(new THREE.PlaneGeometry(2.1,2.1),
      new THREE.MeshBasicMaterial({map:tex,transparent:true,opacity:.65,depthWrite:false,blending:THREE.AdditiveBlending}),pos.length);
    const o = new THREE.Object3D();
    pos.forEach(([x, z, ax, az], i) => {
      o.rotation.set(0, Math.atan2(-az, ax), 0); o.scale.setScalar(1);
      o.position.set(x, 1.3, z); o.updateMatrix(); post.setMatrixAt(i, o.matrix);
      o.position.set(x + ax * 0.34, 2.58, z + az * 0.34); o.updateMatrix(); arm.setMatrixAt(i, o.matrix);
      o.position.set(x + ax * 0.7, 2.52, z + az * 0.7); o.updateMatrix(); head.setMatrixAt(i, o.matrix);
      o.rotation.set(-.75,0,0); o.updateMatrix(); mist.setMatrixAt(i,o.matrix);
      o.position.set(x + ax * 0.7, 0.11, z + az * 0.7); o.rotation.set(-Math.PI / 2, 0, 0); o.updateMatrix(); pool.setMatrixAt(i, o.matrix);
    });
    post.castShadow = true;
    this.scene.add(post, arm, head, pool, mist);
  }

  // 撒点占位：道路、站点底座、操作牌底座、入口、圆台、中心广场
  isFree(x, z, pad = 0) {
    for (const [x1, z1, x2, z2] of this.roadSegs) {
      const dx = x2 - x1, dz = z2 - z1, t = Math.max(0, Math.min(1, ((x - x1) * dx + (z - z1) * dz) / (dx * dx + dz * dz)));
      if (Math.hypot(x - x1 - dx * t, z - z1 - dz * t) < 1.9 + pad) return false;
    }
    for (const [cx, cz, hw, hd] of this.blockRects) if (Math.abs(x - cx) < hw + pad && Math.abs(z - cz) < hd + pad) return false;
    return true;
  }
  buildGreenery() {
    const R = this.blockRects = [];
    this.stations.forEach((s) => R.push([s.g.position.x, s.g.position.z, 4.2, 3.6]));
    Object.values(this.actions).forEach((a) => R.push([a.g.position.x, a.g.position.z, 3.2, 3.0]));
    R.push([-28, -17.8, 2.6, 4], [-29.4, 2.5, 1.8, 1.8], [this.homeSpot.x, this.homeSpot.z, 4.4, 4.4], [0, -3, 4.4, 4.4]);
    const r = rng(77), o = new THREE.Object3D(), col = new THREE.Color();
    // 草簇
    const blades = [];
    for (let i = 0; i < 1000 && blades.length < 900; i++) {
      const x = -35 + r() * 70, z = -20 + r() * 44;
      if (!this.isFree(x, z)) continue;
      for (let k = 0, n = 3 + Math.floor(r() * 3); k < n; k++) blades.push([x + (r() - 0.5) * 0.32, z + (r() - 0.5) * 0.32, 0.7 + r() * 0.7, r(), r()]);
    }
    const grass = new THREE.InstancedMesh(new THREE.ConeGeometry(0.055, 0.34, 4), std(0xffffff, { roughness: 1 }), blades.length);
    blades.forEach(([x, z, s, h, tilt], i) => {
      o.position.set(x, 0.06 + 0.25 * s, z); o.scale.setScalar(s); o.rotation.set((tilt - 0.5) * 0.5, h * 6, (h - 0.5) * 0.5); o.updateMatrix();
      grass.setMatrixAt(i, o.matrix); col.setHSL(0.27 + h * 0.15, 0.26, 0.32 + h * 0.18, THREE.SRGBColorSpace); grass.setColorAt(i, col);
    });
    grass.receiveShadow = true; this.scene.add(grass);
    // 灌木：沿路两侧
    const bushes = [];
    this.roadSegs.forEach(([x1, z1, x2, z2]) => {
      const len = Math.hypot(x2 - x1, z2 - z1), n = Math.max(1, Math.floor(len / 5.5)), nx = -(z2 - z1) / len, nz = (x2 - x1) / len;
      for (let i = 0; i < n; i++) { const t = (i + 0.5) / n, side = i % 2 ? 1 : -1;
        const x = x1 + (x2 - x1) * t + nx * 2.6 * side, z = z1 + (z2 - z1) * t + nz * 2.6 * side;
        if (Math.abs(x) > 35.5 || z < -20.5 || z > 24) continue;
        if (!this.isFree(x, z, -0.5) || this.lampPos.some(([lx, lz]) => Math.hypot(lx - x, lz - z) < 1.3)) continue;
        bushes.push([x, z, 0.7 + r() * 0.6, r()]); }
    });
    const bush = new THREE.InstancedMesh(new THREE.IcosahedronGeometry(0.55, 0), std(0xffffff, { roughness: 0.95 }), bushes.length);
    bushes.forEach(([x, z, s, h], i) => {
      o.position.set(x, 0.06 + 0.32 * s, z); o.scale.set(s, s * 0.78, s); o.rotation.set(0, h * 6, 0); o.updateMatrix();
      bush.setMatrixAt(i, o.matrix); col.setHSL(0.3 + h * 0.07, 0.55, 0.24 + h * 0.1, THREE.SRGBColorSpace); bush.setColorAt(i, col);
    });
    bush.castShadow = bush.receiveShadow = true; this.scene.add(bush);
    // 小花
    const flowers = [], FC = [0xffe066, 0xffffff, 0xff9fd0, 0xc9a0ff];
    for (let i = 0; i < 400 && flowers.length < 260; i++) {
      const x = -34 + r() * 68, z = -19 + r() * 42;
      if (!this.isFree(x, z, 0.3)) continue;
      const c = Math.floor(r() * 4);
      for (let k = 0, n = 5 + Math.floor(r() * 5); k < n; k++) { const a = r() * 6.283, d = r() * 1.1; flowers.push([x + Math.cos(a) * d, z + Math.sin(a) * d, c]); }
    }
    const bloom = new THREE.InstancedMesh(new THREE.OctahedronGeometry(.1), std(0xffffff, { roughness: 0.6 }), flowers.length);
    flowers.forEach(([x, z, c], i) => { o.position.set(x, 0.16, z); o.scale.setScalar(1); o.rotation.set(0, 0, 0); o.updateMatrix(); bloom.setMatrixAt(i, o.matrix); bloom.setColorAt(i, col.set(FC[c])); });
    this.scene.add(bloom);
  }

  buildCars() {
    this.cars = []; const r = rng(9), cols = [0xd84040, 0xe8c040, 0x4080d8, 0xe0e0e0, 0x40b070];
    const lanes = [[-33, 33, 6.2], [33, -33, 6.9], [-33, 33, 21.2], [33, -33, 22.5], [-33, 33, -19.5]];
    for (let i = 0; i < 11; i++) {
      const lane = lanes[i % lanes.length], g = new THREE.Group();
      const paint=std(cols[i%5]), glass=std(0x314358), rubber=std(0x111820);
      box(1.28,.29,.61,paint,g,0,.12,0);
      box(.71,.23,.54,glass,g,-.06,.39,0);
      box(.55,.065,.54,paint,g,-.08,.61,0);
      for (const side of [-1,1]) {
        box(.19,.23,.67,rubber,g,side*.41,.02,0);
        box(.22,.32,.55,glass,g,-.07+side*.33,.28,0).rotation.z=side*.56;
      }
      mesh(new THREE.BoxGeometry(.055,.095,.48), glow(0xffe7b0,3),g,.64,.31,0,false);
      mesh(new THREE.BoxGeometry(.055,.095,.46), glow(0xff3430,2),g,-.64,.31,0,false);
      g.userData = { lane, t: r(), speed: 0.025 + r() * 0.02 }; this.scene.add(g); this.cars.push(g);
    }
  }

  buildMascot() {
    const tex = this.character;
    tex.colorSpace = THREE.SRGBColorSpace; tex.repeat.set(1 / SPRITE.cols, 1 / SPRITE.rows); tex.magFilter = THREE.LinearFilter;
    const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, alphaTest: 0.08, toneMapped: false, fog: false });
    const s = this.mascot = new THREE.Sprite(mat); s.center.set(0.5, 0.02);
    const H = 9.0; s.scale.set(H * 192 / 208, H, 1); s.position.copy(this.homeSpot ?? new THREE.Vector3());
    s.userData.owner = 'mascot'; this.scene.add(s);
    const sh = mesh(new THREE.CircleGeometry(1.9, 24), new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.32, depthWrite: false }), this.scene, 0, 0.62, 0, false);
    sh.rotation.x = -Math.PI / 2; this.mascotShadow = sh;
    this.mascotLight = new THREE.PointLight(0xff9fd0, 6, 9, 1.5); this.scene.add(this.mascotLight);
    const b = this.bubble = panel('<span class="st">待机</span><div class="steps"></div><div class="more"></div>', 'bubble', 'progress');
    b.element.addEventListener('click', () => b.element.classList.toggle('open'));
    this.mascotState = { row: 0, frame: 0, acc: 0 };
  }

  // ------------------------------------------------------------ 交互
  pick(e) {
    const rect = this.renderer.domElement.getBoundingClientRect();
    this.pointer.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    this.raycaster.setFromCamera(this.pointer, this.camera);
    const targets = [...Object.values(this.actions).map((a) => a.g), this.mascot];
    const hit = this.raycaster.intersectObjects(targets, true)[0];
    let o = hit?.object; while (o && !o.userData.owner) o = o.parent;
    return o?.userData.owner ?? null;
  }
  onMove(e) {
    if (e.buttons || e.timeStamp - this.lastPick < 32) return;
    this.lastPick = e.timeStamp;
    const k = this.pick(e);
    this.setHover(k === 'mascot' ? null : k, e);
    this.renderer.domElement.style.cursor = k ? 'pointer' : 'grab';
  }
  onClick(e) {
    if (!this.down || Math.hypot(e.clientX - this.down[0], e.clientY - this.down[1]) > 5) return;
    const k = this.pick(e);
    if (k === 'mascot') this.bubble.element.classList.toggle('open');
    else if (k) this.trigger(k);
  }
  trigger(key) {
    const a = this.actions[key]; if (!a) return;
    if (!a.enabled) { a.sign.element.classList.remove('shake'); void a.sign.element.offsetWidth; a.sign.element.classList.add('shake'); return; }
    this.cb.onAction?.(key);
  }
  setHover(key, e) {
    if (this.hover && this.hover !== key) this.actions[this.hover]?.sign.element.classList.remove('hover');
    this.hover = key; const tip = document.getElementById('tooltip');
    if (!key) { tip.hidden = true; return; }
    const a = this.actions[key]; a.sign.element.classList.add('hover');
    tip.innerHTML = `<b>${a.text}</b><br>${a.desc}${a.enabled ? '' : '<br><span class="off">当前不可用</span>'}`;
    tip.hidden = false;
    if (e) { tip.style.left = Math.min(e.clientX + 16, innerWidth - 270) + 'px'; tip.style.top = (e.clientY + 18) + 'px'; }
    else { const r = a.sign.element.getBoundingClientRect(); tip.style.left = r.left + 'px'; tip.style.top = (r.bottom + 8) + 'px'; }
  }

  // ------------------------------------------------------------ 状态 → 画面
  setView(v) {
    const prev = this.view; this.view = v;
    // 日志、倒计时由 DOM 独立刷新，不触发整座小镇重绘。
    if (!prev || ['state', 'stage', 'progress', 'weights_total', 'weights_done', 'action'].some(k => v[k] !== prev[k])) {
      this.dirty = true;
    }
    const state = v.state, stage = v.stage || 0, flow = new THREE.Color(FLOW[state] || '#3a5a8a');
    // 按钮
    ACTIONS.forEach(([key]) => { const a = this.actions[key], on = !!v.buttons?.[key];
      if (a.enabled !== on) this.dirty = true;
      a.enabled = on; a.sign.element.classList.toggle('disabled', !on); });
    if (this.hover) this.setHover(this.hover);
    // 站点
    const cls = state === '异常' ? 'error' : state === '已取消' ? 'cancelled' : state === '运行中' ? 'ready' : '';
    this.stations.forEach((st, i) => {
      const n = i + 1, e = st.sign.element;
      const mode = state === '运行中' ? 'done' : n < stage ? 'done' : n === stage ? 'current' : 'future';
      e.className = `sign sign--station ${mode} ${mode === 'current' ? cls : ''}`;
      if (state === '运行中' && n === 5) e.className = 'sign sign--station current ready';
      e.querySelector('small').textContent = n === 1 ? (v.qualifications || '') : (mode === 'current' && n === stage ? `阶段 ${stage}/5` : '');
      st.mode = mode; st.k = mode === 'current' ? 1 : mode === 'done' ? 0.35 : 0.08;
    });
    // 权重罐
    const wt = v.weights_total || 0, wd = v.weights_done || 0;
    this.tankRings.forEach((m, i) => { m.emissiveIntensity = i < wt && i < wd ? 2.6 : i < wt ? 0.35 : 0.05; });
    // 单轨进度与光点颜色
    this.flowMat.color.copy(flow).multiplyScalar(3.5);
    this.progressTube.material.emissive.copy(flow);
    this.targetU = state === '运行中' ? 0.5 : STATION_U[Math.max(0, stage - 1)];
    this.progressU = Math.min(0.5, (v.progress || 0) / 100 * 0.5);
    this.flowOn = ['抢卡中', '部署中', '上传中'].includes(state);
    this.uiBeamTarget = state === '运行中' ? 1 : 0;
    this.activeLight.color.copy(flow);
    const cur = stage ? this.stations[stage - 1] : null;
    if (cur) { this.activeLight.position.set(cur.g.position.x, 6, cur.g.position.z); this.activeLight.intensity = state === '待机' ? 0 : 60; }
    else this.activeLight.intensity = 0;
    this.plazaRing.emissive.copy(flow); this.projector.emissive.copy(flow);
    // 文字带
    const rb = this.ribbon.element; rb.style.setProperty('--rc', FLOW[state] || '#3a5a8a');
    rb.querySelector('.tele').textContent = v.telemetry || ''; rb.querySelector('.note').textContent = v.notice || '';
    // 吉祥物
    const [pb, pf] = PILL[state] || PILL['待机'], be = this.bubble.element;
    be.style.setProperty('--pb', pb); be.style.setProperty('--pf', pf);
    be.querySelector('.st').textContent = state; be.querySelector('.more').textContent = v.telemetry || '';
    be.querySelector('.steps').innerHTML = STAGES.map((name, i) => {
      const n = i + 1, mode = state === '运行中' ? (n === 5 ? 'cur' : 'done') : n < stage ? 'done' : n === stage ? 'cur' : 'todo';
      return `<span class="s ${mode}${mode === 'cur' ? ` ${cls}` : ''}">${NUMS[i]}${name}</span>`;
    }).join('');
    // 参数牌
    const c = v.config || {}, [s1, s2, s3] = this.configSigns.map((o) => o.element);
    s1.textContent = c.unlimited ? '☑ 不限时一直抢' : `☐ 不限时 · 等 ${c.minutes} 分钟`; s1.classList.toggle('off', !c.unlimited);
    s2.textContent = `重试间隔 ${c.interval || ''}`; s3.textContent = `预设 ${c.preset || ''}`;
  }

  // ------------------------------------------------------------ 动画循环
  loop(now) {
    requestAnimationFrame(this.loop);
    if (!this.ready || !this.visible || document.hidden) { this.lastFrame = 0; return; }
    if (this.onDemand && !this.dirty && !this.camTween) return;
    // 静置时只驱动低频动画。拖动和复位镜头时提高刷新率。
    const fps = this.camTween || now < this.movingUntil ? 30 : this.flowOn ? 20 : 12;
    if (this.lastFrame && now - this.lastFrame < 1000 / fps - 1) return;
    const dt = this.lastFrame ? Math.min((now - this.lastFrame) / 1000, .15) : 0;
    // 实际帧耗时持续过高时也切到按需绘制，避免一直占满设备。
    if (!this.onDemand && this.lastFrame && !this.camTween) {
      this.slowFrames = now - this.lastFrame > 160 ? (this.slowFrames || 0) + 1 : 0;
      if (this.slowFrames >= 4) {
        this.onDemand = true;
        this.controls.enableDamping = false;
        this.sizeRenderer(innerWidth, innerHeight);
      }
    }
    const updateLabels = this.dirty;
    this.dirty = false;
    this.lastFrame = now;
    const t = this.time += dt;
    if (this.camTween) {
      const k = this.camTween.t = this.onDemand ? 1 : Math.min(1, this.camTween.t + dt * 1.8), e = 1 - Math.pow(1 - k, 3);
      this.camera.position.lerpVectors(this.camTween.fromP, this.home.pos, e); this.controls.target.lerpVectors(this.camTween.fromT, this.home.target, e);
      if (k >= 1) this.camTween = null;
    }
    this.controls.update();
    if (this.onDemand) {
      this.trainU = this.targetU ?? 0;
      this.shownProgress = this.progressU ?? 0;
      this.uiBeam = this.uiBeamTarget ?? 0;
    }
    // 站点
    this.stations.forEach((st) => { const k = st.k ?? 0.08; st.ring.emissiveIntensity = 0.3 + 2.2 * k * (st.mode === 'current' ? 0.75 + 0.25 * Math.sin(t * 4) : 1);
      st.lights.forEach((m) => { m.emissiveIntensity = 0.25 + 2.5 * k; }); st.tick?.(t, st.mode === 'current' ? 1 : st.mode === 'done' ? 0.25 : 0, dt); });
    this.uiBeam = THREE.MathUtils.lerp(this.uiBeam ?? 0, this.uiBeamTarget ?? 0, dt * 2);
    // 操作建筑
    Object.values(this.actions).forEach((a) => {
      const goal = a.enabled ? (!this.onDemand && this.hover === a.key ? 1.6 : 1) : 0.08; a.level = this.onDemand ? goal : THREE.MathUtils.lerp(a.level, goal, dt * 6);
      a.ring.emissiveIntensity = 0.2 + 2.2 * a.level; a.lights.forEach((m) => { m.emissiveIntensity = 0.39 + 1.8 * a.level; });
      a.tick?.(t, Math.min(1, a.level), dt);
    });
    // 单轨
    if (this.targetU !== undefined) {
      let d = this.targetU - this.trainU; if (d < -0.001) d += 1;
      this.trainU = (this.trainU + Math.min(d, dt * 0.08)) % 1;
    }
    this.trainChildren.forEach((car, i) => { const u = (this.trainU - i * 0.0135 + 1) % 1, p = this.curve.getPointAt(u), tg = this.curve.getTangentAt(u);
      car.position.copy(p).setY(LOOP.y + 0.75); car.rotation.y = -Math.atan2(tg.z, tg.x); });
    const geo = this.progressTube.geometry; this.shownProgress = THREE.MathUtils.lerp(this.shownProgress ?? 0, this.progressU ?? 0, dt * 3);
    geo.setDrawRange(0, Math.floor(geo.index.count * this.shownProgress / 6) * 6);
    this.flow.visible = this.flowOn;
    const o = this.tmpObj ??= new THREE.Object3D(), span = Math.max(0.02, Math.max(this.progressU ?? 0, this.trainU <= 0.5 ? this.trainU : 0));
    for (let i = 0; this.flowOn && i < this.flowCount; i++) {
      const f = ((t * 0.12 + i / this.flowCount) % 1);
      o.position.copy(this.curve.getPointAt((f * span) % 1)).setY(LOOP.y + 0.45);
      o.updateMatrix(); this.flow.setMatrixAt(i, o.matrix);
    }
    if (this.flowOn) this.flow.instanceMatrix.needsUpdate = true;
    // 车辆
    this.cars.forEach((c) => { const u = c.userData; u.t = (u.t + dt * u.speed) % 1; const [a, b, z] = u.lane;
      const x = a + (b - a) * u.t;
      c.position.set(x, .09, z < 8 && z>0 ? z + .85 * THREE.MathUtils.clamp((14 - Math.abs(x))/6,0,1) : z); c.rotation.y = b > a ? 0 : Math.PI; });
    this.orbit.rotation.y = t * .12;
    this.updateMascot(dt);
    this.renderer.render(this.scene, this.camera);
    if (updateLabels || this.camTween || this.dirty || now <= this.movingUntil) {
      this.labels.render(this.scene, this.camera);
    }
  }

  updateMascot(dt) {
    const m = this.mascotState, s = this.mascot;
    const row = SPRITE.row[this.view?.state] ?? 0;
    if (row !== m.row) { m.row = row; m.frame = 0; m.acc = 0; }
    m.acc += dt * 5;
    if (m.acc >= 1) { m.acc %= 1; m.frame = (m.frame + 1) % SPRITE.frames[m.row]; }
    s.material.map.offset.set(m.frame / SPRITE.cols, 1 - (m.row + 1) / SPRITE.rows);
    this.mascotShadow.position.set(s.position.x, s.position.y + 0.02, s.position.z);
    this.mascotLight.position.set(s.position.x, s.position.y + 4.5, s.position.z + 2.6);
  }
}
