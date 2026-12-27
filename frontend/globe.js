// The 3D globe. 1 scene unit = 1 Earth radius.
// The backend sends TEME km (z = north). Three.js is y-up, so (x, y, z) -> (x, z, -y).
// The Earth mesh is turned by the Greenwich sidereal angle so the continents sit right.
const Globe = (() => {
  const RE = 6378.135;
  const MU = 398600.8;
  const TYPE_COLORS = [0x4ea8ff, 0xf5a524, 0xc3cad5, 0x7a8597]; // payload, rocket, debris, other
  const ACCENT = 0x3ddc97, DANGER = 0xff5c5c, CLOSE = 0xf5c542, BURN = 0xffb347;

  let scene, camera, renderer, controls, earth, earthMesh, sun, container, labelLayer;
  let cloud = null;            // all catalogue objects
  let mine = null, minePath = null, burnGroup = null, markerGroup = null, siteMarker = null;
  let follow = false, lastMine = null, wantFocus = false;
  let wreckFx = null;          // the flash where your satellite was destroyed
  const handlers = { pick: () => {} };
  const tmp = new THREE.Vector3();

  const toScene = (p, out = new THREE.Vector3()) => out.set(p[0] / RE, p[2] / RE, -p[1] / RE);

  function gmst(t) {  // radians; good to a fraction of a degree, plenty for drawing
    const d = t / 86400 + 2440587.5 - 2451545.0;
    return ((280.46061837 + 360.98564736629 * d) % 360) * Math.PI / 180;
  }

  function sunDir(t) {  // unit vector to the Sun in scene axes (low-precision solar formula)
    const d = t / 86400 + 2440587.5 - 2451545.0;
    const g = (357.529 + 0.98560028 * d) * Math.PI / 180;
    const L = (280.459 + 0.98564736 * d) * Math.PI / 180;
    const lam = L + (1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * Math.PI / 180;
    const eps = 23.439 * Math.PI / 180;
    return new THREE.Vector3(Math.cos(lam), Math.sin(eps) * Math.sin(lam), -Math.cos(eps) * Math.sin(lam));
  }

  function discTexture(draw) {
    const c = document.createElement('canvas');
    c.width = c.height = 64;
    draw(c.getContext('2d'));
    const tex = new THREE.CanvasTexture(c);
    tex.minFilter = THREE.LinearFilter;
    return tex;
  }
  const DOT = discTexture(g => { g.fillStyle = '#fff'; g.beginPath(); g.arc(32, 32, 28, 0, 7); g.fill(); });
  const RING = discTexture(g => { g.strokeStyle = '#fff'; g.lineWidth = 7; g.beginPath(); g.arc(32, 32, 26, 0, 7); g.stroke(); });
  const MINE = discTexture(g => {
    g.fillStyle = '#fff'; g.beginPath(); g.arc(32, 32, 12, 0, 7); g.fill();
    g.strokeStyle = '#fff'; g.lineWidth = 4; g.beginPath(); g.arc(32, 32, 27, 0, 7); g.stroke();
  });

  function sprite(tex, color, size) {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, color, sizeAttenuation: false, depthTest: true, transparent: true }));
    s.scale.set(size, size, 1);
    return s;
  }

  function latLon(lat, lon, r = 1.002) {
    const la = lat * Math.PI / 180, lo = lon * Math.PI / 180;
    return new THREE.Vector3(r * Math.cos(la) * Math.cos(lo), r * Math.sin(la), -r * Math.cos(la) * Math.sin(lo));
  }

  // ---------------------------------------------------------------- set-up
  function init(el, labels, onPick) {
    container = el; labelLayer = labels; handlers.pick = onPick;
    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(45, 1, 0.005, 200);
    camera.position.set(0.8, 1.2, 3.6);
    renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setClearColor(0x05070b);
    el.appendChild(renderer.domElement);

    controls = new THREE.OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.minDistance = 1.08;
    controls.maxDistance = 14;
    controls.enablePan = false;
    controls.rotateSpeed = 0.5;
    controls.zoomSpeed = 0.8;

    earth = new THREE.Group();
    const tex = new THREE.TextureLoader().load('vendor/earth-blue-marble.jpg');
    tex.anisotropy = renderer.capabilities.getMaxAnisotropy();
    earthMesh = new THREE.Mesh(new THREE.SphereGeometry(1, 96, 64),
      new THREE.MeshPhongMaterial({ map: tex, shininess: 4, specular: 0x111111 }));
    earth.add(earthMesh);
    scene.add(earth);
    scene.add(new THREE.Mesh(new THREE.SphereGeometry(1.018, 64, 48),
      new THREE.MeshBasicMaterial({ color: 0x4ea8ff, transparent: true, opacity: 0.07, side: THREE.BackSide })));
    scene.add(new THREE.AmbientLight(0xffffff, 0.42));
    sun = new THREE.DirectionalLight(0xffffff, 0.95);
    scene.add(sun);
    addStars();

    burnGroup = new THREE.Group(); markerGroup = new THREE.Group();
    scene.add(burnGroup, markerGroup);

    resize();
    window.addEventListener('resize', resize);
    setupPicking();
  }

  function addStars() {
    const n = 1500, pos = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      const v = new THREE.Vector3().randomDirection ? new THREE.Vector3().randomDirection() :
        new THREE.Vector3(Math.random() - 0.5, Math.random() - 0.5, Math.random() - 0.5).normalize();
      v.multiplyScalar(80).toArray(pos, i * 3);
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    scene.add(new THREE.Points(g, new THREE.PointsMaterial({ color: 0x8090a8, size: 1.2, sizeAttenuation: false, transparent: true, opacity: 0.6 })));
  }

  function resize() {
    const w = container.clientWidth, h = container.clientHeight;
    renderer.setSize(w, h);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }

  // ---------------------------------------------------------------- catalogue cloud
  function setCatalog(meta) {
    if (cloud) { scene.remove(cloud.points); cloud.points.geometry.dispose(); }
    const n = meta.ids.length;
    const geo = new THREE.BufferGeometry();
    const pos = new Float32Array(n * 3), col = new Float32Array(n * 3);
    const c = new THREE.Color();
    for (let i = 0; i < n; i++) { c.setHex(TYPE_COLORS[meta.types[i]]); c.toArray(col, i * 3); }
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
    const points = new THREE.Points(geo, new THREE.PointsMaterial({
      size: 3, sizeAttenuation: false, vertexColors: true, map: DOT, alphaTest: 0.5, transparent: false }));
    points.frustumCulled = false;
    scene.add(points);
    cloud = { points, n, ids: meta.ids, names: meta.names, types: Int8Array.from(meta.types),
              state: null, t: 0, shown: [true, true, true, true], lastT: NaN, hide: new Set() };
  }

  function setPositions(buf, t) {
    if (!cloud) return;
    const arr = new Float32Array(buf);
    if (arr.length !== cloud.n * 6) return false;   // catalogue changed; caller reloads names
    cloud.state = arr; cloud.t = t; cloud.lastT = NaN;
    return true;
  }

  function setKindVisible(kind, on) {
    if (!cloud) return;
    cloud.shown[kind] = on; cloud.lastT = NaN;
  }

  function hideIds(ids) {  // e.g. don't draw your own satellite twice
    if (!cloud) return;
    cloud.hide = new Set(ids); cloud.lastT = NaN;
  }

  function updateCloud(simT) {
    if (!cloud || !cloud.state || simT === cloud.lastT) return;
    cloud.lastT = simT;
    const s = cloud.state, pos = cloud.points.geometry.attributes.position.array;
    const dt = simT - cloud.t, hdt = 0.5 * dt * dt;
    for (let i = 0; i < cloud.n; i++) {
      const k = i * 6, j = i * 3;
      const x = s[k], y = s[k + 1], z = s[k + 2];
      if (!cloud.shown[cloud.types[i]] || x !== x || cloud.hide.has(cloud.ids[i])) {  // x !== x: NaN
        pos[j] = pos[j + 1] = pos[j + 2] = 0;  // the centre of the Earth hides it
        continue;
      }
      const r2 = x * x + y * y + z * z, f = -MU / (r2 * Math.sqrt(r2)) * hdt;
      // position + velocity * dt + half gravity * dt^2, converted to scene axes
      pos[j] = (x + s[k + 3] * dt + f * x) / RE;
      pos[j + 1] = (z + s[k + 5] * dt + f * z) / RE;
      pos[j + 2] = -(y + s[k + 4] * dt + f * y) / RE;
    }
    cloud.points.geometry.attributes.position.needsUpdate = true;
  }

  // ---------------------------------------------------------------- your satellite and threats
  function extrap(p, v, dt) {
    if (!v) return p;
    const r = Math.hypot(p[0], p[1], p[2]), f = -MU / (r * r * r) * 0.5 * dt * dt;
    return [p[0] + v[0] * dt + f * p[0], p[1] + v[1] * dt + f * p[1], p[2] + v[2] * dt + f * p[2]];
  }

  let snap = null, snapT = 0;
  function setSnapshot(s) {
    snap = s; snapT = s.sim.t;
    const p = s.primary;
    // path line
    if (minePath) { scene.remove(minePath); minePath.geometry.dispose(); minePath = null; }
    burnGroup.children.forEach(m => m.material.dispose());
    burnGroup.clear();
    if (siteMarker) { earth.remove(siteMarker); siteMarker = null; }
    if (!p) { if (mine) { scene.remove(mine); mine = null; } return; }
    if (!mine) { mine = sprite(MINE, ACCENT, 0.024); mine.renderOrder = 3; scene.add(mine); }
    if (p.wreck) return;  // destroyed: no path and no burns any more
    const pts = p.path.map(q => toScene(q));
    minePath = new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts),
      new THREE.LineBasicMaterial({ color: ACCENT, transparent: true, opacity: 0.75 }));
    scene.add(minePath);
    for (const b of p.burns) {
      const m = sprite(DOT, BURN, 0.011);
      toScene(b.pos, m.position);
      burnGroup.add(m);
    }
    if (p.launch && p.launch.progress < 1) {
      siteMarker = sprite(RING, ACCENT, 0.016);
      siteMarker.position.copy(latLon(p.launch.lat, p.launch.lon));
      earth.add(siteMarker);
    }
  }

  function setFollow(on) {
    follow = on;
    if (on && mine) {
      const target = mine.position.clone();
      controls.target.copy(target);
      camera.position.copy(target.clone().multiplyScalar(1.35).add(new THREE.Vector3(0, 0.15, 0)));
      controls.minDistance = 0.05;
    } else if (!on) {
      controls.target.set(0, 0, 0);
      controls.minDistance = 1.08;
      if (camera.position.length() < 1.6) camera.position.setLength(3.4);
    }
    lastMine = mine ? mine.position.clone() : null;
  }

  function placeLabel(el, v3) {
    const behindEarth = isOccluded(v3);  // (uses tmp, so it runs before the projection below)
    tmp.copy(v3).project(camera);
    if (tmp.z > 1 || behindEarth) { el.style.display = 'none'; return; }
    el.style.display = '';
    el.style.left = ((tmp.x + 1) / 2 * container.clientWidth) + 'px';
    el.style.top = ((1 - tmp.y) / 2 * container.clientHeight) + 'px';
  }

  function isOccluded(v3) {  // is the point hidden behind the Earth from the camera?
    const o = camera.position, d = tmp.copy(v3).sub(o);
    const len = d.length(); d.divideScalar(len);
    const b = o.dot(d), c = o.lengthSq() - 1, disc = b * b - c;
    if (disc < 0) return false;
    const t = -b - Math.sqrt(disc);
    return t > 0 && t < len;
  }

  const ringPool = [], dotPool = [];
  function pooled(pool, i, tex, size) {  // reuse marker sprites instead of making new ones each frame
    if (!pool[i]) { pool[i] = sprite(tex, 0xffffff, size); pool[i].renderOrder = 2; markerGroup.add(pool[i]); }
    pool[i].visible = true;
    return pool[i];
  }

  const labelEls = new Map();
  function label(key, text, cls, v3, used) {
    let el = labelEls.get(key);
    if (!el) { el = document.createElement('div'); labelLayer.appendChild(el); labelEls.set(key, el); }
    el.className = 'label ' + cls;
    if (el.textContent !== text) el.textContent = text;
    placeLabel(el, v3.clone());
    used.add(key);
  }

  function frame(simT) {
    if (!renderer) return;
    earth.rotation.y = gmst(simT);
    sun.position.copy(sunDir(simT)).multiplyScalar(10);
    updateCloud(simT);
    const used = new Set();
    if (snap && snap.primary && mine) {
      const p = snap.primary;
      toScene(extrap(p.pos, p.vel, simT - snapT), mine.position);
      const w = p.wreck, gone = !!w && simT >= w.t;
      mine.visible = !gone;
      if (gone) {  // a flash that grows and fades where it was hit, then nothing
        const key = `${p.id}:${w.key}`;
        if (!wreckFx || wreckFx.key !== key) {
          if (wreckFx) { scene.remove(wreckFx.s); wreckFx.s.material.dispose(); }
          wreckFx = { key, start: performance.now(), s: sprite(DOT, 0xffa040, 0.02) };
          wreckFx.s.renderOrder = 4;
          scene.add(wreckFx.s);
        }
        const age = (performance.now() - wreckFx.start) / 1000, k = Math.min(age / 2.5, 1);
        wreckFx.s.position.copy(mine.position);
        wreckFx.s.scale.setScalar(0.02 + 0.07 * k);
        wreckFx.s.material.opacity = 1 - k;
        wreckFx.s.visible = k < 1;
        if (age < 8) label('mine', `${p.name} destroyed`, 'danger', mine.position, used);
      } else label('mine', p.name, 'mine', mine.position, used);
      if (wantFocus && !follow) {  // turn the globe so your satellite faces the camera
        wantFocus = false;
        const dist = Math.max(camera.position.length(), 2.6);
        camera.position.copy(mine.position).normalize().multiplyScalar(dist).add(new THREE.Vector3(0, 0.35, 0));
      }
      if (follow) {
        if (lastMine) {
          const d = mine.position.clone().sub(lastMine);
          camera.position.add(d); controls.target.add(d);
        }
        lastMine = mine.position.clone();
      }
    }
    let nRing = 0, nDot = 0;
    if (snap) {
      const keys = new Set();
      snap.threats.forEach((th, i) => {
        if (!th.pos || th.severity === 'far') return;
        const m = pooled(ringPool, nRing++, RING, 0.018);
        m.material.color.setHex(th.severity === 'danger' ? DANGER : CLOSE);
        toScene(extrap(th.pos, th.vel, simT - snapT), m.position);
        keys.add(th.key);
        if (i < 3) label('th' + th.key, `${th.name} · ${th.miss_km.toFixed(1)} km`, th.severity, m.position, used);
      });
      for (const d of snap.debris) {
        const m = pooled(dotPool, nDot++, DOT, 0.011);
        m.material.color.setHex(DANGER);
        toScene(extrap(d.pos, d.vel, simT - snapT), m.position);
        if (!keys.has(d.id)) label('d' + d.id, d.name, 'danger', m.position, used);
      }
    }
    ringPool.forEach((m, i) => { m.visible = i < nRing; });
    dotPool.forEach((m, i) => { m.visible = i < nDot; });
    for (const [k, el] of labelEls) if (!used.has(k)) { el.remove(); labelEls.delete(k); }
    controls.update();
    renderer.render(scene, camera);
  }

  // ---------------------------------------------------------------- click a dot
  function setupPicking() {
    const ray = new THREE.Raycaster();
    const mouse = new THREE.Vector2();
    let down = null;
    renderer.domElement.addEventListener('pointerdown', e => { down = [e.clientX, e.clientY]; });
    renderer.domElement.addEventListener('pointerup', e => {
      if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4 || !cloud) return;
      const r = renderer.domElement.getBoundingClientRect();
      mouse.set((e.clientX - r.left) / r.width * 2 - 1, -(e.clientY - r.top) / r.height * 2 + 1);
      ray.setFromCamera(mouse, camera);
      ray.params.Points.threshold = 0.006 * camera.position.distanceTo(controls.target) + 0.004;
      const hits = ray.intersectObject(cloud.points);
      const earthHit = ray.intersectObject(earthMesh)[0];
      const best = hits
        .filter(h => !earthHit || h.distance < earthHit.distance)
        .filter(h => cloud.points.geometry.attributes.position.array[h.index * 3] !== 0 ||
                     cloud.points.geometry.attributes.position.array[h.index * 3 + 1] !== 0)
        .sort((a, b) => a.distanceToRay - b.distanceToRay)[0];
      if (best) {
        const i = best.index;
        handlers.pick({ id: cloud.ids[i], name: cloud.names[i], type: cloud.types[i], x: e.clientX, y: e.clientY });
      } else handlers.pick(null);
    });
  }

  function focus() { wantFocus = true; }

  return { init, setCatalog, setPositions, setKindVisible, hideIds, setSnapshot, setFollow, frame, focus,
           gmst, sunDir, get follow() { return follow; } };
})();
