/* Prashikshan OS — hero.js
   Real-time 3D ambience for the landing page and two lighter header bands.

   Opt in from a template:
     <div class="hero"> <canvas class="hero-canvas" data-hero="landing|home|pathway"></canvas> ... </div>
     <script type="module" src="{% static 'js/hero.js' %}"></script>

   The scene is ambience only. It
     - reads its colours from the theme's CSS variables and follows theme changes,
     - pauses when the tab is hidden or the canvas is off screen,
     - draws one still frame when the user asks for reduced motion,
     - on a working page (home, pathway) settles into place once and then stays still,
     - caps the pixel ratio, steps its quality down when frames are slow, and
     - replaces itself with a static SVG drawing when WebGL is missing or too slow.
   Add data-hero-force="fallback" to a canvas to see the static version.

   The picture: a spiral staircase of soft slabs, with a small light climbing
   it one step at a time. Training as an ascent. */

import * as THREE from '../vendor/three/three.module.min.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
const darkQuery = window.matchMedia('(prefers-color-scheme: dark)');

const VARIANTS = {
  landing: { steps: 30, dust: 260, maxRatio: 1.75, fps: 60, fov: 32, distance: 11 },
  // Bands sit beside working content: one settling-in, then a still picture (no loop).
  home: { steps: 20, dust: 0, maxRatio: 1.5, fps: 30, fov: 30, distance: 8.4, still: true },
  pathway: { steps: 0, dust: 0, maxRatio: 1.5, fps: 30, fov: 30, distance: 8.4, still: true }
};
const SETTLE = 2.6;   // seconds a band takes to settle into its still picture

/* ------------------------------------------------------------------ */
/* Colours from the theme                                              */
/* ------------------------------------------------------------------ */
function parseColor(value, fallback) {
  const c = new THREE.Color();
  try {
    c.setStyle((value || '').trim() || fallback);
  } catch (e) {
    c.setStyle(fallback);
  }
  return c;
}

function readPalette(host) {
  const cs = window.getComputedStyle(host);
  const get = (name) => cs.getPropertyValue(name);
  const bg = parseColor(get('--hero-bg') || get('--bg'), '#f5f5f7');
  const hsl = { h: 0, s: 0, l: 0 };
  bg.getHSL(hsl);
  return {
    bg,
    dark: hsl.l < 0.4,
    c1: parseColor(get('--hero-1'), '#6d5ef7'),
    c2: parseColor(get('--hero-2'), '#22b8cf'),
    c3: parseColor(get('--hero-3'), '#f27bb5'),
    ink: parseColor(get('--ink'), '#1d1d1f')
  };
}

/* A three-stop ramp: c1 at 0, c2 in the middle, c3 at 1. */
function ramp(p, t, out) {
  out = out || new THREE.Color();
  if (t < 0.5) { return out.copy(p.c1).lerp(p.c2, t * 2); }
  return out.copy(p.c2).lerp(p.c3, (t - 0.5) * 2);
}

const hex = (c) => '#' + c.getHexString();
const smooth = (a, b, x) => {
  const t = Math.min(1, Math.max(0, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};
const easeOut = (t) => 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);

/* ------------------------------------------------------------------ */
/* Static fallback: an SVG drawing built with DOM calls (CSP-safe)     */
/* ------------------------------------------------------------------ */
function svgEl(name, attrs) {
  const node = document.createElementNS(SVG_NS, name);
  Object.keys(attrs || {}).forEach((k) => node.setAttribute(k, attrs[k]));
  return node;
}

let glowCount = 0;

function drawFallback(host, variant) {
  glowCount += 1;
  const glowId = 'hero-glow-' + glowCount;
  const old = host.querySelector('.hero-fallback');
  if (old) { old.remove(); }
  const p = readPalette(host);
  const svg = svgEl('svg', {
    class: 'hero-fallback',
    viewBox: '0 0 440 440',
    preserveAspectRatio: 'xMidYMid meet',
    'aria-hidden': 'true',
    focusable: 'false'
  });
  const defs = svgEl('defs');
  const glow = svgEl('radialGradient', { id: glowId });
  glow.appendChild(svgEl('stop', { offset: '0', 'stop-color': hex(p.c3), 'stop-opacity': '0.95' }));
  glow.appendChild(svgEl('stop', { offset: '0.35', 'stop-color': hex(p.c3), 'stop-opacity': '0.35' }));
  glow.appendChild(svgEl('stop', { offset: '1', 'stop-color': hex(p.c3), 'stop-opacity': '0' }));
  defs.appendChild(glow);
  svg.appendChild(defs);

  const shade = (c, k) => hex(c.clone().lerp(p.dark ? new THREE.Color(0x000000) : p.ink, k));

  if (variant === 'pathway') {
    const n = 6;
    const pts = [];
    for (let i = 0; i < n; i += 1) {
      pts.push([50 + i * 68, 250 - Math.sin(i * 1.1) * 46 - i * 14]);
    }
    let d = 'M' + pts[0][0] + ' ' + pts[0][1];
    for (let i = 1; i < n; i += 1) {
      const a = pts[i - 1];
      const b = pts[i];
      d += ' C' + (a[0] + 34) + ' ' + a[1] + ' ' + (b[0] - 34) + ' ' + b[1] + ' ' + b[0] + ' ' + b[1];
    }
    svg.appendChild(svgEl('path', { d, fill: 'none', stroke: hex(p.c1), 'stroke-width': '5', 'stroke-linecap': 'round', opacity: '0.55' }));
    pts.forEach((pt, i) => {
      const c = ramp(p, i / (n - 1));
      if (i % 3 === 2) {
        svg.appendChild(svgEl('circle', { cx: pt[0], cy: pt[1], r: 27, fill: 'none', stroke: hex(c), 'stroke-width': '4', opacity: '0.6' }));
      }
      svg.appendChild(svgEl('circle', { cx: pt[0], cy: pt[1], r: 16, fill: hex(c) }));
      svg.appendChild(svgEl('circle', { cx: pt[0] - 5, cy: pt[1] - 5, r: 5, fill: '#ffffff', opacity: '0.35' }));
    });
    svg.appendChild(svgEl('circle', { cx: pts[3][0], cy: pts[3][1] - 34, r: 34, fill: 'url(#' + glowId + ')' }));
  } else {
    const n = variant === 'home' ? 7 : 9;
    const dx = 30;
    const dy = 30;
    const x0 = 220 - ((n - 1) * dx + 120) / 2;
    const y0 = 220 + ((n - 1) * dy) / 2 + 6;
    svg.appendChild(svgEl('ellipse', { cx: 220, cy: y0 + 44, rx: 150, ry: 16, fill: hex(p.ink), opacity: p.dark ? '0.35' : '0.08' }));
    // Far steps first so nearer ones overlap them.
    for (let i = n - 1; i >= 0; i -= 1) {
      const c = ramp(p, i / (n - 1));
      const x = x0 + i * dx;
      const y = y0 - i * dy;
      const g = svgEl('g');
      g.appendChild(svgEl('polygon', { points: [x, y, x + 44, y + 20, x + 44, y + 34, x, y + 14].join(' '), fill: shade(c, 0.22) }));
      g.appendChild(svgEl('polygon', { points: [x + 44, y + 20, x + 120, y - 6, x + 120, y + 8, x + 44, y + 34].join(' '), fill: shade(c, 0.38) }));
      g.appendChild(svgEl('polygon', { points: [x, y, x + 76, y - 26, x + 120, y - 6, x + 44, y + 20].join(' '), fill: hex(c) }));
      svg.appendChild(g);
    }
    const k = Math.round(n * 0.6);
    const ox = x0 + k * dx + 60;
    const oy = y0 - k * dy - 30;
    svg.appendChild(svgEl('circle', { cx: ox, cy: oy, r: 44, fill: 'url(#' + glowId + ')' }));
    svg.appendChild(svgEl('circle', { cx: ox, cy: oy, r: 9, fill: '#ffffff' }));
  }
  host.appendChild(svg);
}

/* ------------------------------------------------------------------ */
/* Scene pieces                                                        */
/* ------------------------------------------------------------------ */
function slabGeometry(length, width, height) {
  const r = Math.min(width, length) * 0.32;
  const x = -length / 2;
  const y = -width / 2;
  const s = new THREE.Shape();
  s.moveTo(x + r, y);
  s.lineTo(x + length - r, y);
  s.quadraticCurveTo(x + length, y, x + length, y + r);
  s.lineTo(x + length, y + width - r);
  s.quadraticCurveTo(x + length, y + width, x + length - r, y + width);
  s.lineTo(x + r, y + width);
  s.quadraticCurveTo(x, y + width, x, y + width - r);
  s.lineTo(x, y + r);
  s.quadraticCurveTo(x, y, x + r, y);
  const g = new THREE.ExtrudeGeometry(s, {
    depth: height,
    bevelEnabled: true,
    bevelThickness: 0.025,
    bevelSize: 0.025,
    bevelSegments: 3,
    curveSegments: 10
  });
  g.rotateX(-Math.PI / 2);
  g.center();
  return g;
}

function dotTexture() {
  const size = 64;
  const c = document.createElement('canvas');
  c.width = size;
  c.height = size;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
  g.addColorStop(0, 'rgba(255,255,255,1)');
  g.addColorStop(0.25, 'rgba(255,255,255,0.55)');
  g.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

/* A tiny lit room in the theme colours, baked once into reflections. */
function bakeEnvironment(renderer, p) {
  const room = new THREE.Scene();
  room.background = p.dark ? new THREE.Color(0x07070c) : p.bg.clone().multiplyScalar(0.6);
  const box = new THREE.BoxGeometry(1, 1, 1);
  const mats = [];
  const panel = (color, gain, px, py, pz, sx, sy, sz) => {
    const m = new THREE.MeshBasicMaterial({ color: color.clone().multiplyScalar(gain) });
    mats.push(m);
    const mesh = new THREE.Mesh(box, m);
    mesh.position.set(px, py, pz);
    mesh.scale.set(sx, sy, sz);
    room.add(mesh);
  };
  const white = new THREE.Color(0xffffff);
  panel(white, p.dark ? 2.2 : 2.4, 0, 9, 0, 12, 0.5, 12);
  panel(p.c1, 3.2, -9, 1, 2, 0.5, 8, 10);
  panel(p.c2, 3.2, 9, 0, -2, 0.5, 8, 10);
  panel(p.c3, 2.6, 0, -1, 9, 10, 5, 0.5);
  panel(white, p.dark ? 0.5 : 0.9, 0, -9, 0, 12, 0.5, 12);
  const pmrem = new THREE.PMREMGenerator(renderer);
  const target = pmrem.fromScene(room, 0.04);
  pmrem.dispose();
  box.dispose();
  mats.forEach((m) => m.dispose());
  return target;
}

/* ------------------------------------------------------------------ */
/* One hero instance per canvas                                        */
/* ------------------------------------------------------------------ */
class Hero {
  constructor(canvas) {
    this.canvas = canvas;
    this.host = canvas.closest('.hero') || canvas.parentElement;
    this.variant = VARIANTS[canvas.dataset.hero] ? canvas.dataset.hero : 'landing';
    this.cfg = VARIANTS[this.variant];
    this.pointer = { x: 0, y: 0, tx: 0, ty: 0 };
    this.clock = 0;
    this.last = 0;
    this.raf = 0;
    this.visible = true;
    this.onScreen = true;
    this.samples = [];
    this.quality = 2;
    this.stalls = 0;
    this.dead = false;
    this.settled = false;
    this.disposables = [];

    if (canvas.dataset.heroForce === 'fallback') { this.fallback(); return; }

    try {
      this.renderer = new THREE.WebGLRenderer({
        canvas,
        antialias: true,
        alpha: true,
        powerPreference: 'high-performance',
        failIfMajorPerformanceCaveat: true
      });
    } catch (e) {
      this.fallback();
      return;
    }

    try {
      this.setup();
    } catch (e) {
      this.fallback();
      return;
    }

    this.frame = this.frame.bind(this);
    this.bind();
    this.resize();
    this.recolor();
    this.host.classList.add('is-live');
    this.host.classList.remove('is-fallback');
    this.start();
  }

  setup() {
    const r = this.renderer;
    r.setClearColor(0x000000, 0);
    r.toneMapping = THREE.ACESFilmicToneMapping;
    r.toneMappingExposure = 1.0;
    this.ratio = Math.min(window.devicePixelRatio || 1, this.cfg.maxRatio);
    r.setPixelRatio(this.ratio);

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(this.cfg.fov, 1, 0.1, 60);
    this.camera.position.set(0, 0.6, this.cfg.distance);
    this.camera.lookAt(0, 0, 0);

    this.hemi = new THREE.HemisphereLight(0xffffff, 0x444444, 0.7);
    this.key = new THREE.DirectionalLight(0xffffff, 2.0);
    this.key.position.set(4, 7, 5);
    this.fill = new THREE.PointLight(0xffffff, 40, 0, 2);
    this.fill.position.set(-4, 1.5, 3.5);
    this.scene.add(this.hemi, this.key, this.fill);

    this.rig = new THREE.Group();      // placed on screen by layout()
    this.turn = new THREE.Group();     // spins and tilts
    this.rig.add(this.turn);
    this.scene.add(this.rig);

    this.dot = dotTexture();
    this.disposables.push(this.dot);

    if (this.variant === 'pathway') { this.buildPathway(); } else { this.buildStair(); }
    if (this.cfg.dust) { this.buildDust(); }
  }

  /* --- the staircase ------------------------------------------------ */
  buildStair() {
    const n = this.cfg.steps;
    this.stair = { n, dTheta: 0.34, rise: 0.14, radius: 1.15, length: 1.7, width: 0.62, height: 0.1 };
    const geo = slabGeometry(this.stair.length, this.stair.width, this.stair.height);
    this.slabMat = new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      roughness: 0.3,
      metalness: 0.04,
      clearcoat: 0.85,
      clearcoatRoughness: 0.22
    });
    this.slabs = new THREE.InstancedMesh(geo, this.slabMat, n);
    this.slabs.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    this.turn.add(this.slabs);
    this.disposables.push(geo, this.slabMat);
    this.dummy = new THREE.Object3D();
    this.placeSlabs(1);

    // The climber: a small light with a soft halo.
    const orbGeo = new THREE.SphereGeometry(0.12, 24, 16);
    this.orbMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
    this.orb = new THREE.Mesh(orbGeo, this.orbMat);
    this.haloMat = new THREE.SpriteMaterial({ map: this.dot, transparent: true, depthWrite: false, opacity: 0.9 });
    this.halo = new THREE.Sprite(this.haloMat);
    this.halo.scale.setScalar(1.3);
    this.orbLight = new THREE.PointLight(0xffffff, 6, 5, 2);
    this.climber = new THREE.Group();
    this.climber.add(this.orb, this.halo, this.orbLight);
    this.turn.add(this.climber);
    this.disposables.push(orbGeo, this.orbMat, this.haloMat);
    this.placeClimber(n * 0.55);
  }

  stepY(i) {
    return (i - (this.stair.n - 1) / 2) * this.stair.rise;
  }

  /* intro: 0..1, the steps settle into place one after another */
  placeSlabs(intro) {
    const s = this.stair;
    const d = this.dummy;
    for (let i = 0; i < s.n; i += 1) {
      const local = easeOut(intro * (1.6 + s.n * 0.05) - i * 0.05);
      const a = i * s.dTheta;
      d.position.set(Math.cos(a) * s.radius, this.stepY(i) - (1 - local) * 0.7, Math.sin(a) * s.radius);
      d.rotation.set(0, -a, 0);
      d.scale.setScalar(0.001 + local * 0.999);
      d.updateMatrix();
      this.slabs.setMatrixAt(i, d.matrix);
    }
    this.slabs.instanceMatrix.needsUpdate = true;
  }

  placeClimber(f) {
    const s = this.stair;
    const span = s.n - 1;
    f = ((f % span) + span) % span;
    const i = Math.floor(f);
    const u = smooth(0.15, 0.85, f - i);     // rest, hop, rest
    const a = (i + u) * s.dTheta;
    const r = s.radius + 0.25;
    const y = this.stepY(i) + u * s.rise + s.height / 2 + 0.14 + Math.sin(Math.PI * u) * 0.2;
    this.climber.position.set(Math.cos(a) * r, y, Math.sin(a) * r);
    const fade = smooth(0, 1.2, f) * smooth(span, span - 1.2, f);
    this.climber.scale.setScalar(Math.max(0.001, fade));
    this.orbLight.intensity = 6 * fade;
  }

  /* --- the pathway --------------------------------------------------- */
  buildPathway() {
    const n = Math.min(12, Math.max(3, parseInt(this.canvas.dataset.nodes, 10) || 7));
    const pts = [];
    for (let i = 0; i < n; i += 1) {
      const t = i / (n - 1);
      pts.push(new THREE.Vector3((t - 0.5) * 7.2, Math.sin(t * Math.PI * 2.2) * 0.55 + (t - 0.5) * 1.1, Math.cos(t * Math.PI * 1.6) * 0.8));
    }
    this.curve = new THREE.CatmullRomCurve3(pts);
    const tubeGeo = new THREE.TubeGeometry(this.curve, 160, 0.028, 8, false);
    this.tubeMat = new THREE.MeshStandardMaterial({ roughness: 0.4, metalness: 0.1 });
    this.turn.add(new THREE.Mesh(tubeGeo, this.tubeMat));

    const nodeGeo = new THREE.SphereGeometry(0.2, 32, 20);
    const ringGeo = new THREE.TorusGeometry(0.36, 0.022, 10, 48);
    this.nodeMats = [];
    pts.forEach((pt, i) => {
      const m = new THREE.MeshPhysicalMaterial({ roughness: 0.25, metalness: 0.05, clearcoat: 1, clearcoatRoughness: 0.2 });
      this.nodeMats.push(m);
      const node = new THREE.Mesh(nodeGeo, m);
      node.position.copy(pt);
      this.turn.add(node);
      if (i % 3 === 2) {
        const ring = new THREE.Mesh(ringGeo, m);
        ring.position.copy(pt);
        ring.lookAt(this.curve.getPointAt(Math.min(1, i / (n - 1) + 0.02)));
        this.turn.add(ring);
      }
    });

    const orbGeo = new THREE.SphereGeometry(0.09, 20, 14);
    this.orbMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
    this.orb = new THREE.Mesh(orbGeo, this.orbMat);
    this.haloMat = new THREE.SpriteMaterial({ map: this.dot, transparent: true, depthWrite: false, opacity: 0.9 });
    this.halo = new THREE.Sprite(this.haloMat);
    this.halo.scale.setScalar(1.0);
    this.orbLight = new THREE.PointLight(0xffffff, 4, 4, 2);
    this.climber = new THREE.Group();
    this.climber.add(this.orb, this.halo, this.orbLight);
    this.climber.position.copy(this.curve.getPointAt(0.5));
    this.turn.add(this.climber);
    this.disposables.push(tubeGeo, this.tubeMat, nodeGeo, ringGeo, orbGeo, this.orbMat, this.haloMat, ...this.nodeMats);
  }

  /* --- drifting dust ------------------------------------------------- */
  buildDust() {
    const n = this.cfg.dust;
    const pos = new Float32Array(n * 3);
    let seed = 7;
    const rand = () => {              // small deterministic generator: same sky every visit
      seed = (seed * 16807) % 2147483647;
      return seed / 2147483647;
    };
    for (let i = 0; i < n; i += 1) {
      pos[i * 3] = (rand() - 0.5) * 22;
      pos[i * 3 + 1] = (rand() - 0.5) * 11;
      pos[i * 3 + 2] = (rand() - 0.5) * 10 - 2;
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    this.dustMat = new THREE.PointsMaterial({ size: 0.07, map: this.dot, transparent: true, depthWrite: false, sizeAttenuation: true });
    this.dust = new THREE.Points(geo, this.dustMat);
    this.scene.add(this.dust);
    this.disposables.push(geo, this.dustMat);
  }

  /* --- colours -------------------------------------------------------- */
  recolor() {
    if (this.dead) { return; }
    const p = readPalette(this.host);
    this.palette = p;
    const tmp = new THREE.Color();
    const white = new THREE.Color(0xffffff);

    if (this.envTarget) { this.envTarget.dispose(); }
    this.envTarget = bakeEnvironment(this.renderer, p);
    this.scene.environment = this.envTarget.texture;
    this.scene.environmentIntensity = p.dark ? 0.7 : 0.5;

    this.hemi.color.copy(white);
    this.hemi.groundColor.copy(p.bg).lerp(p.c1, 0.25);
    this.hemi.intensity = p.dark ? 0.25 : 0.45;
    this.key.intensity = p.dark ? 1.3 : 1.45;
    this.fill.color.copy(p.c1);
    this.fill.intensity = p.dark ? 55 : 18;

    if (this.slabs) {
      for (let i = 0; i < this.stair.n; i += 1) {
        ramp(p, i / (this.stair.n - 1), tmp);
        // Keep the colour rich: the gloss and the lights add the brightness.
        tmp.multiplyScalar(p.dark ? 0.85 : 0.95);
        this.slabs.setColorAt(i, tmp);
      }
      this.slabs.instanceColor.needsUpdate = true;
    }
    if (this.nodeMats) {
      this.nodeMats.forEach((m, i) => {
        ramp(p, i / (this.nodeMats.length - 1), m.color);
        if (!p.dark) { m.color.lerp(white, 0.12); }
      });
      this.tubeMat.color.copy(p.c1).lerp(p.dark ? white : p.ink, 0.25);
    }
    if (this.orbMat) {
      this.orbMat.color.copy(p.c3).lerp(white, p.dark ? 0.75 : 0.55);
      this.haloMat.color.copy(p.c3).lerp(white, p.dark ? 0.2 : 0);
      this.haloMat.blending = p.dark ? THREE.AdditiveBlending : THREE.NormalBlending;
      this.haloMat.opacity = p.dark ? 0.9 : 0.55;
      this.haloMat.needsUpdate = true;
      this.orbLight.color.copy(p.c3).lerp(white, 0.3);
    }
    if (this.dustMat) {
      this.dustMat.color.copy(p.dark ? white : p.c1).lerp(p.c2, p.dark ? 0.35 : 0.3);
      this.dustMat.blending = p.dark ? THREE.AdditiveBlending : THREE.NormalBlending;
      this.dustMat.opacity = p.dark ? 0.6 : 0.4;
      this.dustMat.needsUpdate = true;
    }
    this.render();
  }

  /* --- layout --------------------------------------------------------- */
  resize() {
    if (this.dead) { return; }
    const w = Math.max(1, this.host.clientWidth);
    const h = Math.max(1, this.host.clientHeight);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();

    // How much of the world the camera sees at the origin.
    const viewH = 2 * this.cfg.distance * Math.tan((this.cfg.fov * Math.PI) / 360);
    const viewW = viewH * this.camera.aspect;
    const narrow = w < 800;
    if (this.variant === 'landing') {
      if (narrow) {
        this.rig.position.set(0, viewH * 0.2, 0);
        this.rig.scale.setScalar(Math.min(0.62, viewW / 5.4));
      } else {
        // Between a tablet and a small laptop the words need more of the width:
        // the scene sits further right and a little smaller, clear of the sign-in card.
        const mid = w < 1100;
        this.rig.position.set(viewW * (mid ? 0.28 : 0.22), 0, 0);
        this.rig.scale.setScalar(Math.min(1, viewW / (mid ? 11.5 : 9)));
      }
    } else {
      // Bands are wide and short: fit the height, sit to the right.
      const fit = this.variant === 'pathway' ? Math.min(viewH / 3.2, (viewW * 0.52) / 7.6) : viewH / 4.9;
      this.rig.scale.setScalar(fit);
      this.rig.position.set(narrow ? 0 : viewW * (this.variant === 'pathway' ? 0.2 : 0.29), narrow ? viewH * 0.16 : 0, 0);
      if (narrow) { this.rig.scale.multiplyScalar(0.62); }
    }
    this.render();
  }

  /* --- time ----------------------------------------------------------- */
  bind() {
    this.onPointer = (ev) => {
      this.pointer.tx = (ev.clientX / window.innerWidth) * 2 - 1;
      this.pointer.ty = (ev.clientY / window.innerHeight) * 2 - 1;
    };
    this.onVisibility = () => {
      this.visible = !document.hidden;
      if (this.visible) { this.start(); } else { this.stop(); }
    };
    this.onTheme = () => window.requestAnimationFrame(() => this.recolor());
    this.onMotion = () => { this.stop(); this.start(); };
    this.onLost = (ev) => { ev.preventDefault(); this.fallback(); };

    // Only the landing scene leans towards the pointer; a band never moves once settled.
    if (!this.cfg.still) { window.addEventListener('pointermove', this.onPointer, { passive: true }); }
    document.addEventListener('visibilitychange', this.onVisibility);
    document.addEventListener('ui:themechange', this.onTheme);
    darkQuery.addEventListener('change', this.onTheme);
    motionQuery.addEventListener('change', this.onMotion);
    this.canvas.addEventListener('webglcontextlost', this.onLost);

    this.themeWatch = new MutationObserver(this.onTheme);
    this.themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-mode'] });

    if ('ResizeObserver' in window) {
      this.sizeWatch = new ResizeObserver(() => this.resize());
      this.sizeWatch.observe(this.host);
    } else {
      this.onResize = () => this.resize();
      window.addEventListener('resize', this.onResize);
    }
    if ('IntersectionObserver' in window) {
      this.screenWatch = new IntersectionObserver((entries) => {
        this.onScreen = entries[0].isIntersecting;
        if (this.onScreen) { this.start(); } else { this.stop(); }
      });
      this.screenWatch.observe(this.canvas);
    }
  }

  start() {
    if (this.dead || this.raf || !this.visible || !this.onScreen) { return; }
    if (motionQuery.matches) {
      // Reduced motion: the finished picture, once.
      if (this.slabs) { this.placeSlabs(1); }
      this.pose(0);
      this.render();
      return;
    }
    if (this.settled) {
      // A band that has already settled: redraw the still picture, nothing more.
      this.render();
      return;
    }
    this.last = 0;
    this.raf = window.requestAnimationFrame(this.frame);
  }

  stop() {
    if (this.raf) { window.cancelAnimationFrame(this.raf); this.raf = 0; }
  }

  pose(t) {
    const px = this.pointer.x;
    const py = this.pointer.y;
    if (this.variant === 'pathway') {
      this.turn.rotation.set(0.12 + py * 0.06, Math.sin(t * 0.25) * 0.22 + px * 0.18, 0);
      this.turn.position.y = Math.sin(t * 0.6) * 0.05;
      const u = (t * 0.07) % 1;
      this.climber.position.copy(this.curve.getPointAt(u));
      const fade = smooth(0, 0.06, u) * smooth(1, 0.94, u);
      this.climber.scale.setScalar(Math.max(0.001, fade));
      this.orbLight.intensity = 4 * fade;
      return;
    }
    this.turn.rotation.set(0.3 + py * 0.1, t * 0.14 + px * 0.4, 0);
    this.turn.position.y = Math.sin(t * 0.55) * 0.08;
    this.placeClimber(this.stair.n * 0.55 + t * 1.15);
    if (this.dust) {
      this.dust.rotation.y = t * 0.012 + px * 0.03;
      this.dust.position.y = Math.sin(t * 0.2) * 0.2;
    }
  }

  frame(now) {
    this.raf = window.requestAnimationFrame(this.frame);
    if (!this.last) { this.last = now; return; }
    const dt = now - this.last;
    // Bands run at half rate: they are ambience beside working content.
    if (this.cfg.fps < 60 && dt < 1000 / this.cfg.fps - 2) { return; }
    this.last = now;
    if (dt > 250) {
      // A stall: a tab switch, a debugger, or a browser that is throttling us.
      // Keep the picture moving a little, but do not judge speed by it unless
      // the window really is in front and this keeps happening.
      // Time still passes at its real pace (capped), so the opening never drags on
      // a slow or throttled screen.
      this.clock += Math.min(dt, 600) / 1000;
      this.stalls += 1;
      if (this.stalls > 40 && document.hasFocus()) { this.fallback(); return; }
    } else {
      this.stalls = 0;
      this.clock += dt / 1000;
      this.measure(dt);
      if (this.dead) { return; }
    }

    this.pointer.x += (this.pointer.tx - this.pointer.x) * 0.045;
    this.pointer.y += (this.pointer.ty - this.pointer.y) * 0.045;
    if (this.slabs && this.clock < 2.6) { this.placeSlabs(this.clock / 2.4); }
    if (this.cfg.still) {
      // Ease time itself to a stop, so the settling-in ends without a jolt.
      const done = this.clock >= SETTLE;
      this.pose(SETTLE * easeOut(this.clock / SETTLE));
      if (done && this.slabs) { this.placeSlabs(1); }
      this.render();
      if (done) { this.settled = true; this.stop(); }
      return;
    }
    this.pose(this.clock);
    this.render();
  }

  /* Watch frame times; step down once, then give up gracefully. */
  measure(dt) {
    if (this.clock < 0.8) { return; }      // ignore warm-up (shader compile, env bake)
    this.samples.push(dt);
    if (this.samples.length < 50) { return; }
    const sorted = this.samples.slice().sort((a, b) => a - b);
    const median = sorted[Math.floor(sorted.length / 2)];
    this.samples = [];
    const budget = 1000 / this.cfg.fps;
    if (median > budget * 3.2 || (this.quality === 1 && median > budget * 2.2)) {
      this.fallback();
    } else if (this.quality === 2 && median > budget * 1.9) {
      this.quality = 1;
      this.ratio = 1;
      this.renderer.setPixelRatio(1);
      if (this.dust) { this.dust.visible = false; }
      this.resize();
    }
  }

  render() {
    if (this.dead || !this.renderer) { return; }
    this.renderer.render(this.scene, this.camera);
  }

  /* --- leaving -------------------------------------------------------- */
  fallback() {
    this.dispose();
    this.host.classList.remove('is-live');
    this.host.classList.add('is-fallback');
    drawFallback(this.host, this.variant);
    // Keep the drawing in step with the theme.
    const redraw = () => window.requestAnimationFrame(() => drawFallback(this.host, this.variant));
    document.addEventListener('ui:themechange', redraw);
    darkQuery.addEventListener('change', redraw);
  }

  dispose() {
    if (this.dead) { return; }
    this.dead = true;
    this.stop();
    if (this.onPointer) {
      window.removeEventListener('pointermove', this.onPointer);
      document.removeEventListener('visibilitychange', this.onVisibility);
      document.removeEventListener('ui:themechange', this.onTheme);
      darkQuery.removeEventListener('change', this.onTheme);
      motionQuery.removeEventListener('change', this.onMotion);
      this.canvas.removeEventListener('webglcontextlost', this.onLost);
      if (this.onResize) { window.removeEventListener('resize', this.onResize); }
    }
    [this.themeWatch, this.sizeWatch, this.screenWatch].forEach((w) => { if (w) { w.disconnect(); } });
    this.disposables.forEach((d) => { try { d.dispose(); } catch (e) { /* already gone */ } });
    if (this.envTarget) { this.envTarget.dispose(); }
    if (this.renderer) {
      try { this.renderer.dispose(); } catch (e) { /* context already lost */ }
    }
  }
}

function boot() {
  document.querySelectorAll('canvas.hero-canvas[data-hero]').forEach((canvas) => {
    if (canvas.__hero) { return; }
    try {
      canvas.__hero = new Hero(canvas);
    } catch (e) {
      const host = canvas.closest('.hero') || canvas.parentElement;
      host.classList.add('is-fallback');
      drawFallback(host, canvas.dataset.hero);
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot);
} else {
  boot();
}

export { Hero, boot };
