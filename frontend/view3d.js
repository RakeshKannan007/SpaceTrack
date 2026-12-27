// 3D close-up: a small camera that follows your satellite (or your rocket while it climbs).
//
// It uses the same frame as the side and top views: km, centred on your satellite's NORMAL
// spot (where it would be without manoeuvres). In Three.js axes: x = forward, y = up (away
// from the Earth), z = right. The models are drawn far bigger than real life so you can see
// them; the distances between objects are true. Drag to turn the camera, scroll to zoom.
const View3D = (() => {
  const MU = 398600.8, OMEGA_EARTH = 7.292115e-5;
  const SEVERITY = { danger: 0xff5c5c, close: 0xf5c542, far: 0x8c97a8 };
  const SKY = new THREE.Color(0x5d93c9), SPACE = new THREE.Color(0x05070b);
  const reduceMotion = !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);

  let canvas = null, renderer, scene, camera, controls, earth, stars, sun;
  let model = null, kind = '', flyingId = null, spent = null;
  let pathLine = null, pathSig = '';
  const rocks = new Map();       // threat key -> { line, rock, sig }
  let size = 0, lastSize = 0, camReady = false, lastReal = 0, fitW = 0, fitH = 0;
  let boom = null, boomKey = ''; // the explosion that is playing, and which collision it is for

  // TEME (the backend's axes) -> this view, and the globe's axes -> TEME
  const toLocal = new THREE.Matrix4(), m4 = new THREE.Matrix4(), tmp4 = new THREE.Matrix4();
  const TEME_FROM_GLOBE = new THREE.Matrix4().set(1, 0, 0, 0, 0, 0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1);
  const bg = new THREE.Color();

  // ---------------------------------------------------------------- small helpers
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const unit = a => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
  const local = p => new THREE.Vector3(p[1], p[0], -p[2]);   // [up, forward, left] -> this view
  const clamp01 = x => Math.max(0, Math.min(1, x));
  const easeOut = k => 1 - (1 - k) * (1 - k);
  const phong = (color, extra = {}) => new THREE.MeshPhongMaterial({ color, shininess: 30, ...extra });
  const glow = (color, opacity) => new THREE.MeshBasicMaterial({ color, transparent: true, opacity,
    blending: THREE.AdditiveBlending, depthWrite: false });

  function rng(seed) {  // repeatable random numbers, so a rock keeps its shape
    let s = (seed >>> 0) || 1;
    return () => (s = (Math.imul(s, 1664525) + 1013904223) >>> 0) / 4294967296;
  }
  function hash(text) {
    let h = 2166136261;
    for (const ch of String(text)) h = Math.imul(h ^ ch.charCodeAt(0), 16777619);
    return h >>> 0;
  }
  function dispose(obj) {
    if (!obj) return;
    if (obj.parent) obj.parent.remove(obj);
    obj.traverse(c => {
      if (c.geometry) c.geometry.dispose();
      if (c.material) [].concat(c.material).forEach(m => { if (m.map) m.map.dispose(); m.dispose(); });
    });
  }

  // ---------------------------------------------------------------- models (1 unit long)
  function makeRocket() {  // a generic rocket, nose along +y, with a flame for the climb
    const g = new THREE.Group();
    const white = phong(0xeef1f5), dark = phong(0x2b313b), metal = phong(0x7d8590, { shininess: 80 });
    const add = (geo, mat, y) => { const m = new THREE.Mesh(geo, mat); m.position.y = y; g.add(m); return m; };
    add(new THREE.CylinderGeometry(0.07, 0.07, 0.62, 24), white, 0.03);      // body
    add(new THREE.ConeGeometry(0.07, 0.2, 24), white, 0.44);                 // nose
    add(new THREE.CylinderGeometry(0.072, 0.072, 0.035, 24), dark, 0.2);     // band between the stages
    add(new THREE.CylinderGeometry(0.072, 0.072, 0.035, 24), dark, -0.22);   // band at the base
    add(new THREE.CylinderGeometry(0.03, 0.055, 0.07, 20), metal, -0.315);   // engine bell
    for (let i = 0; i < 4; i++) {                                            // four fins
      const a = i * Math.PI / 2;
      const fin = new THREE.Mesh(new THREE.BoxGeometry(0.006, 0.13, 0.08), dark);
      fin.position.set(Math.cos(a) * 0.11, -0.22, Math.sin(a) * 0.11);
      fin.rotation.y = Math.PI / 2 - a;
      g.add(fin);
    }
    const flame = new THREE.Group();                                         // engine flame
    const outer = new THREE.Mesh(new THREE.ConeGeometry(0.05, 0.34, 20, 1, true), glow(0xff8a2a, 0.8));
    const inner = new THREE.Mesh(new THREE.ConeGeometry(0.028, 0.2, 16, 1, true), glow(0xfff3c4, 0.95));
    outer.position.y = 0.17; inner.position.y = 0.1;
    flame.add(outer, inner);
    flame.rotation.x = Math.PI;      // tip pointing down, away from the engine
    flame.position.y = -0.35;
    flame.visible = false;
    g.add(flame);
    g.userData.flame = flame;
    return g;
  }

  function panelTexture() {
    const c = document.createElement('canvas');
    c.width = 64; c.height = 128;
    const g = c.getContext('2d');
    g.fillStyle = '#2a4f9e'; g.fillRect(0, 0, 64, 128);
    g.strokeStyle = '#8fb0e8'; g.lineWidth = 2;
    for (let x = 0; x <= 64; x += 16) { g.beginPath(); g.moveTo(x, 0); g.lineTo(x, 128); g.stroke(); }
    for (let y = 0; y <= 128; y += 16) { g.beginPath(); g.moveTo(0, y); g.lineTo(64, y); g.stroke(); }
    return new THREE.CanvasTexture(c);
  }

  function makeSatellite() {  // a generic satellite: gold box, two solar wings, a dish facing the Earth
    const g = new THREE.Group();
    const gold = phong(0xc9a227, { shininess: 90, specular: 0x665522 });
    const white = phong(0xe8ecf2, { side: THREE.DoubleSide }), metal = phong(0x8a929e, { shininess: 80 });
    g.add(new THREE.Mesh(new THREE.BoxGeometry(0.34, 0.26, 0.24), gold));
    const lid = new THREE.Mesh(new THREE.BoxGeometry(0.345, 0.02, 0.245), white);
    lid.position.y = 0.13; g.add(lid);
    const panelMat = new THREE.MeshPhongMaterial({ map: panelTexture(), shininess: 60, specular: 0x334466,
      emissive: 0x0d1a3a });
    const wings = [];
    for (const side of [1, -1]) {
      const wing = new THREE.Group();          // hinged on the side of the box, so it can unfold
      wing.position.z = side * 0.12;
      const arm = new THREE.Mesh(new THREE.CylinderGeometry(0.008, 0.008, 0.1, 8), metal);
      arm.rotation.x = Math.PI / 2; arm.position.z = side * 0.05;
      const panel = new THREE.Mesh(new THREE.BoxGeometry(0.26, 0.008, 0.48), panelMat);
      panel.position.z = side * 0.34;
      wing.add(arm, panel);
      g.add(wing); wings.push(wing);
    }
    const dish = new THREE.Mesh(new THREE.SphereGeometry(0.1, 20, 8, 0, Math.PI * 2, 0, Math.PI * 0.35), white);
    dish.position.y = -0.25;                   // the bowl opens downwards, towards the Earth
    const feed = new THREE.Mesh(new THREE.CylinderGeometry(0.006, 0.006, 0.08, 6), metal);
    feed.position.y = -0.19;
    const nozzle = new THREE.Mesh(new THREE.CylinderGeometry(0.02, 0.035, 0.05, 12), metal);
    nozzle.rotation.z = Math.PI / 2; nozzle.position.x = -0.195;
    g.add(dish, feed, nozzle);
    g.userData.wings = wings;
    return g;
  }

  function makeRock(seed, color = 0x9aa3ad) {  // a lumpy piece of debris
    const geo = new THREE.IcosahedronGeometry(0.5, 1);
    const r = rng(seed), pos = geo.attributes.position, bumps = new Map();
    for (let i = 0; i < pos.count; i++) {
      const key = `${pos.getX(i).toFixed(3)},${pos.getY(i).toFixed(3)},${pos.getZ(i).toFixed(3)}`;
      if (!bumps.has(key)) bumps.set(key, 0.65 + 0.5 * r());  // same bump for shared corners: no cracks
      const f = bumps.get(key);
      pos.setXYZ(i, pos.getX(i) * f, pos.getY(i) * f * 0.8, pos.getZ(i) * f);
    }
    geo.computeVertexNormals();
    return new THREE.Mesh(geo, new THREE.MeshPhongMaterial({ color, flatShading: true, shininess: 10 }));
  }

  // ---------------------------------------------------------------- set-up
  function init(el) {
    canvas = el;
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, logarithmicDepthBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(45, 1, 0.001, 60000);
    controls = new THREE.OrbitControls(camera, canvas);
    controls.enableDamping = true;
    controls.dampingFactor = 0.1;
    controls.enablePan = false;
    controls.rotateSpeed = 0.7;

    const tex = new THREE.TextureLoader().load('vendor/earth-blue-marble.jpg');
    tex.anisotropy = renderer.capabilities.getMaxAnisotropy();
    earth = new THREE.Mesh(new THREE.SphereGeometry(1, 192, 128),
      new THREE.MeshPhongMaterial({ map: tex, shininess: 4, specular: 0x111111 }));
    earth.matrixAutoUpdate = false;  // placed by hand every frame
    earth.add(new THREE.Mesh(new THREE.SphereGeometry(1.015, 96, 64), new THREE.MeshBasicMaterial({
      color: 0x4ea8ff, transparent: true, opacity: 0.12, side: THREE.BackSide, depthWrite: false })));
    scene.add(earth);
    scene.add(new THREE.AmbientLight(0xffffff, 0.5));
    sun = new THREE.DirectionalLight(0xffffff, 0.95);
    scene.add(sun);

    const n = 900, pts = new Float32Array(n * 3), r = rng(7);
    for (let i = 0; i < n; i++) {    // stars, fixed in space
      const u = r() * 2 - 1, a = r() * Math.PI * 2, s = Math.sqrt(1 - u * u);
      pts.set([s * Math.cos(a) * 30000, u * 30000, s * Math.sin(a) * 30000], i * 3);
    }
    const sg = new THREE.BufferGeometry();
    sg.setAttribute('position', new THREE.BufferAttribute(pts, 3));
    stars = new THREE.Points(sg, new THREE.PointsMaterial({ color: 0x8090a8, size: 1.2, sizeAttenuation: false,
      transparent: true, opacity: 0.8 }));
    stars.matrixAutoUpdate = false;
    stars.frustumCulled = false;
    scene.add(stars);
  }

  function fit() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (w && h && (w !== fitW || h !== fitH)) {
      fitW = w; fitH = h;
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    }
  }

  function reset() {  // a different satellite: start the view again
    dispose(model); model = null; kind = '';
    if (spent) { dispose(spent.obj); spent = null; }
    for (const e of rocks.values()) { dispose(e.line); dispose(e.rock); }
    rocks.clear();
    dispose(pathLine); pathLine = null; pathSig = '';
    dropBoom(); boomKey = '';
    size = 0; camReady = false;
  }

  function setModel(want, p) {
    const wasClimbing = kind === 'ascent';
    if (model && wasClimbing && want === 'satellite') {  // orbit reached: the spent stage drifts away
      if (spent) dispose(spent.obj);
      model.userData.body.userData.flame.visible = false;
      model.traverse(c => { if (c.material) c.material.transparent = true; });
      spent = { obj: model, start: performance.now() };
    } else dispose(model);
    kind = want;
    const body = want === 'satellite' ? makeSatellite() : want === 'rock' ? makeRock(hash(p.id)) : makeRocket();
    if (want === 'rocket') body.rotation.z = -Math.PI / 2;  // an old rocket body: nose forward
    const spin = new THREE.Group();
    spin.add(body);
    model = new THREE.Group();
    model.add(spin);
    model.userData = { body, spin, born: performance.now(), unfold: wasClimbing };
    scene.add(model);
  }

  // ---------------------------------------------------------------- every frame
  function frame(snap, simT) {
    if (!canvas || !snap || !snap.primary) return;
    const p = snap.primary, radar = snap.radar, wreck = p.wreck;
    const nowReal = performance.now(), dt = Math.min(0.1, (nowReal - (lastReal || nowReal)) / 1000);
    lastReal = nowReal;
    fit();
    if (flyingId !== p.id) { flyingId = p.id; reset(); }

    // where we are now (TEME km and km/s), moved on from the last snapshot
    const age = simT - snap.sim.t;
    const r0 = Math.hypot(p.pos[0], p.pos[1], p.pos[2]), gr = -MU / (r0 * r0 * r0);
    const r = p.pos.map((x, i) => x + p.vel[i] * age + 0.5 * gr * x * age * age);
    const v = p.vel.map((x, i) => x + gr * p.pos[i] * age);
    const R = unit(r), N = unit(cross(r, v)), T = cross(N, R);
    toLocal.set(T[0], T[1], T[2], 0, R[0], R[1], R[2], 0, -N[0], -N[1], -N[2], 0, 0, 0, 0, 1);

    const climbing = !!(p.launch && simT < snap.sim.t + p.launch.orbit_in_s);
    const want = climbing ? 'ascent' : p.type === 'payload' ? 'satellite' : p.type === 'rocket' ? 'rocket' : 'rock';
    if (want !== kind) setModel(want, p);

    // offset from the normal spot (the dodge): the same numbers the side and top views use
    const inOrbit = radar && !climbing;
    const off = inOrbit ? (Closeup.at(radar.plan, simT) || [0, 0, 0]) : [0, 0, 0];
    const here = local(off);
    const rNow = Math.hypot(r[0], r[1], r[2]);
    const alt = p.alt_km + (rNow - r0);

    // how big to draw the models: bigger when the view covers more km
    let wantSize = climbing ? Math.min(6, 0.04 + Math.max(0, alt) * 0.01) : inOrbit ? radar.range_km * 0.12 : (size || 0.3);
    if (wreck) wantSize = size || wantSize;  // hold still while the wreck drifts
    size = size ? size + (wantSize - size) * (1 - Math.exp(-dt * 1.5)) : wantSize;

    // the Earth, turned so the right continents are under you, with its surface at your altitude
    const ground = r0 - p.alt_km;
    m4.copy(toLocal).multiply(TEME_FROM_GLOBE);
    const sunDir = Globe.sunDir(simT).applyMatrix4(m4);
    sun.position.copy(sunDir).multiplyScalar(1000);
    m4.multiply(tmp4.makeRotationY(Globe.gmst(simT)));
    earth.matrix.makeTranslation(0, -(rNow - off[0]), 0).multiply(m4).multiply(tmp4.makeScale(ground, ground, ground));
    earth.matrixWorldNeedsUpdate = true;
    stars.matrix.copy(toLocal);
    stars.matrixWorldNeedsUpdate = true;
    const air = clamp01(alt / 70);           // blue sky low down, black space higher up
    renderer.setClearColor(bg.copy(SKY).lerp(SPACE, air));
    stars.material.opacity = 0.8 * clamp01((alt - 25) / 60);

    // your rocket or satellite
    model.position.copy(here);
    model.scale.setScalar(size);
    const ud = model.userData;
    if (kind === 'ascent') {    // point the nose the way it is climbing (relative to the ground)
      const vg = [v[0] + OMEGA_EARTH * r[1], v[1] - OMEGA_EARTH * r[0], v[2]];
      const fwd = dot(vg, T), up = dot(vg, R);
      const pitch = Math.hypot(fwd, up) < 0.02 ? Math.PI / 2 : Math.atan2(up, fwd);
      ud.body.rotation.z = pitch - Math.PI / 2;
      const flame = ud.body.userData.flame;
      flame.visible = p.launch.progress > 0;
      flame.scale.set(1, 0.8 + 0.4 * Math.random(), 1);
    } else if (kind === 'rocket' || kind === 'rock') {
      ud.spin.rotation.x += dt * 0.25;      // old rocket bodies and debris tumble slowly
      ud.spin.rotation.y += dt * 0.17;
    } else if (ud.unfold) {
      const k = easeOut(clamp01((nowReal - ud.born) / 1800));
      ud.body.userData.wings.forEach(w => { w.scale.z = Math.max(0.03, k); });
    }
    if (spent) {
      const k = (nowReal - spent.start) / 5000;
      if (k >= 1) { dispose(spent.obj); spent = null; } else {
        spent.obj.position.copy(here).add(new THREE.Vector3(-2.4 * k, -0.7 * k, 0).multiplyScalar(size));
        spent.obj.scale.setScalar(size);
        spent.obj.userData.spin.rotation.z += dt * 0.4;
        spent.obj.traverse(c => { if (c.material) c.material.opacity = 1 - k; });
      }
    }

    // your planned path, and each object passing close with its track
    if (inOrbit) {
      const sig = `${radar.plan.t0}:${radar.plan.pts.length}`;
      if (sig !== pathSig) {
        pathSig = sig;
        dispose(pathLine);
        pathLine = new THREE.Line(new THREE.BufferGeometry().setFromPoints(radar.plan.pts.map(local)),
          new THREE.LineBasicMaterial({ color: 0x3ddc97, transparent: true, opacity: 0.6 }));
        scene.add(pathLine);
      }
    }
    if (pathLine) pathLine.visible = inOrbit && !wreck;
    const seen = new Set();
    for (const o of inOrbit ? radar.objects : []) {
      seen.add(o.key);
      let e = rocks.get(o.key);
      const sig = `${o.t0}:${o.severity}`;
      if (!e || e.sig !== sig) {
        if (e) { dispose(e.line); dispose(e.rock); }
        const color = SEVERITY[o.severity] || SEVERITY.far;
        e = { sig, rock: makeRock(hash(o.key)),
              line: new THREE.Line(new THREE.BufferGeometry().setFromPoints(o.pts.map(local)),
                new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.55 })) };
        e.rock.material.emissive = new THREE.Color(color).multiplyScalar(0.35);
        scene.add(e.line, e.rock);
        rocks.set(o.key, e);
      }
      const at = Closeup.at(o, simT);
      const gone = (o.hit && simT >= o.tca) || (wreck && wreck.key === o.key && simT >= wreck.t);
      e.rock.visible = !!at && !gone;
      if (at) e.rock.position.copy(local(at));
      e.rock.scale.setScalar(size * 0.35);
      e.rock.rotation.x += dt * 1.3;
      e.rock.rotation.y += dt * 0.9;
    }
    for (const [key, e] of rocks) if (!seen.has(key)) { dispose(e.line); dispose(e.rock); rocks.delete(key); }

    // a collision: the satellite (and what hit it) disappear in an explosion
    let hitAt = null, hitKey = '';
    if (wreck) { hitAt = wreck.t; hitKey = wreck.key; } else if (inOrbit) {
      const o = radar.objects.find(x => x.hit);   // on course to hit: show it on time, the backend confirms
      if (o) { hitAt = o.tca; hitKey = o.key; }
    }
    const dead = hitAt !== null && simT >= hitAt;
    model.visible = !dead;
    const key = `${p.id}:${hitKey}`;
    if (dead && boomKey !== key) {
      boomKey = key;
      if (simT - hitAt < 20) startBoom(here, size, kind);
    }
    if (boom) animateBoom(nowReal, here, dt);

    // the camera follows, keeping the angle and zoom you chose
    if (!camReady) {
      controls.target.copy(here);
      camera.position.copy(here).add(new THREE.Vector3(-2.2, 1.6, 2.0).multiplyScalar(size));
      camReady = true;
    } else {
      const rel = camera.position.clone().sub(controls.target).multiplyScalar(size / lastSize);
      controls.target.copy(here);
      camera.position.copy(here).add(rel);
    }
    lastSize = size;
    controls.minDistance = size * 1.2;
    controls.maxDistance = size * 60;
    controls.update();
    renderer.render(scene, camera);
  }

  // ---------------------------------------------------------------- the explosion
  const PIECE_COLORS = { satellite: [0xc9a227, 0xe8ecf2, 0x1b2f63, 0x8a929e], rocket: [0xeef1f5, 0x2b313b, 0x7d8590],
                         rock: [0x9aa3ad, 0x6b737e] };

  function startBoom(at, S, what) {
    dropBoom();
    const g = new THREE.Group();
    g.position.copy(at);
    g.scale.setScalar(S);              // everything below is in model sizes
    scene.add(g);
    const rand = rng(hash(boomKey));
    const dir = () => {
      const u = rand() * 2 - 1, a = rand() * Math.PI * 2, s = Math.sqrt(1 - u * u);
      return new THREE.Vector3(s * Math.cos(a), u, s * Math.sin(a));
    };
    const ball = new THREE.SphereGeometry(1, 18, 12);
    const flash = new THREE.Mesh(ball, glow(0xffffff, 1));     // the first bright flash
    g.add(flash);
    const fire = [], smoke = [], pieces = [];
    const flat = (color, opacity) => new THREE.MeshBasicMaterial({ color, transparent: true, opacity, depthWrite: false });
    for (let i = 0; i < 12; i++) {                             // the fireball: a hot core, then orange flames
      const core = i < 3;
      const m = new THREE.Mesh(ball, core ? glow(0xfff0b0, 0.9) : flat([0xffb347, 0xff7a1a, 0xe2541b][i % 3], 0.95));
      m.userData = { d: dir().multiplyScalar(core ? 0.05 : 0.2 + 0.25 * rand()), big: core ? 0.3 : 0.22 + 0.3 * rand(),
                     delay: core ? 0 : 0.15 * rand(), life: core ? 0.6 : 1.1 + 0.4 * rand() };
      m.renderOrder = core ? 3 : 2;
      g.add(m); fire.push(m);
    }
    for (let i = 0; i < 7; i++) {                              // dark smoke that lingers after the flames
      const m = new THREE.Mesh(ball, flat(0x2f3238, 0));
      m.userData = { d: dir().multiplyScalar(0.25 + 0.3 * rand()), big: 0.28 + 0.28 * rand() };
      m.renderOrder = 1;
      g.add(m); smoke.push(m);
    }
    const ring = new THREE.Mesh(new THREE.RingGeometry(0.9, 1, 64), glow(0xffc27a, 0.7));  // shock ring
    ring.material.side = THREE.DoubleSide;
    ring.rotation.x = -Math.PI / 2;
    g.add(ring);
    const n = 160, sparkPos = new Float32Array(n * 3), vel = [];
    for (let i = 0; i < n; i++) vel.push(dir().multiplyScalar(1.0 + 1.6 * rand()));
    const sg = new THREE.BufferGeometry();
    sg.setAttribute('position', new THREE.BufferAttribute(sparkPos, 3));
    const sparks = new THREE.Points(sg, new THREE.PointsMaterial({ color: 0xffd9a0, size: 2.5, sizeAttenuation: false,
      transparent: true, blending: THREE.AdditiveBlending, depthWrite: false }));
    sparks.frustumCulled = false;
    sparks.userData.vel = vel;
    g.add(sparks);
    const colors = PIECE_COLORS[what] || PIECE_COLORS.rocket;    // broken pieces fly apart
    const shapes = [new THREE.BoxGeometry(1, 0.4, 0.7), new THREE.TetrahedronGeometry(0.7), new THREE.BoxGeometry(1, 0.08, 1)];
    for (let i = 0; i < 34; i++) {
      const m = new THREE.Mesh(shapes[i % 3], new THREE.MeshPhongMaterial({ color: colors[i % colors.length],
        flatShading: true, transparent: true }));
      m.scale.setScalar(0.05 + 0.1 * rand());
      m.userData = { v: dir().multiplyScalar(0.3 + 1.2 * rand()),
                     spin: new THREE.Vector3(rand() * 6 - 3, rand() * 6 - 3, rand() * 6 - 3) };
      g.add(m); pieces.push(m);
    }
    boom = { g, t0: performance.now(), flash, fire, smoke, ring, sparks, pieces };
  }

  function animateBoom(now, at, dt) {
    const t = (now - boom.t0) / 1000;
    if (t > 8) { dropBoom(); return; }
    boom.g.position.copy(at);                                  // the cloud keeps flying along the orbit
    const f = boom.flash;
    f.scale.setScalar(0.2 + 0.8 * easeOut(clamp01(t / 0.2)));
    f.material.opacity = (reduceMotion ? 0.4 : 1) * Math.max(0, 1 - t / 0.3);
    f.visible = f.material.opacity > 0;
    for (const m of boom.fire) {
      const k = clamp01((t - m.userData.delay) / m.userData.life);
      m.visible = t >= m.userData.delay && k < 1;
      m.position.copy(m.userData.d).multiplyScalar(0.3 + easeOut(k));
      m.scale.setScalar(m.userData.big * (0.35 + 0.9 * easeOut(k)));
      m.material.opacity = 0.95 * Math.pow(1 - k, 1.3);
    }
    for (const m of boom.smoke) {
      const k = clamp01((t - 0.5) / 4);
      m.visible = k > 0 && k < 1;
      m.position.copy(m.userData.d).multiplyScalar(0.4 + 1.0 * k);
      m.scale.setScalar(m.userData.big * (0.5 + 1.0 * k));
      m.material.opacity = 0.5 * Math.sin(Math.PI * k);
    }
    const kr = clamp01(t / 1.2);
    boom.ring.scale.setScalar(0.2 + 2.0 * easeOut(kr));
    boom.ring.material.opacity = 0.7 * (1 - kr);
    boom.ring.visible = kr < 1;
    const arr = boom.sparks.geometry.attributes.position.array;
    const travel = t * (1 - 0.12 * Math.min(t, 3));            // the sparks slow down a little
    boom.sparks.userData.vel.forEach((w, i) => { arr[i * 3] = w.x * travel; arr[i * 3 + 1] = w.y * travel; arr[i * 3 + 2] = w.z * travel; });
    boom.sparks.geometry.attributes.position.needsUpdate = true;
    boom.sparks.material.opacity = Math.max(0, 1 - t / 2);
    const fade = t < 3.5 ? 1 : Math.max(0, 1 - (t - 3.5) / 4);
    for (const m of boom.pieces) {
      m.position.copy(m.userData.v).multiplyScalar(t);
      m.rotation.x += m.userData.spin.x * dt;
      m.rotation.y += m.userData.spin.y * dt;
      m.rotation.z += m.userData.spin.z * dt;
      m.material.opacity = fade;
    }
  }

  function dropBoom() {
    if (boom) { dispose(boom.g); boom = null; }
  }

  return { init, frame, reset };
})();
