// Close-up of your satellite, in km, centred on its NORMAL spot (where it would be without
// manoeuvres). Two flat views: side (forward/up) and top (forward/left). Everything moves
// with the simulation clock, so you can watch the dodge, the pass and the return.
const Closeup = (() => {
  const C = { grid: '#141b27', axis: '#263042', text: '#8c97a8', me: '#3ddc97', danger: '#ff5c5c',
              close: '#f5c542', far: '#8c97a8', burn: '#ffb347' };
  const VIEWS = { side: [1, 0], top: [1, 2] };  // [x axis, y axis] in [up, forward, left]

  function at(track, t) {  // linear interpolation along a sampled track -> [up, forward, left] or null
    const f = (t - track.t0) / track.dt;
    if (f < 0 || f > track.pts.length - 1) return null;
    const i = Math.min(Math.floor(f), track.pts.length - 2), w = f - i;
    const a = track.pts[i], b = track.pts[i + 1];
    return [a[0] + (b[0] - a[0]) * w, a[1] + (b[1] - a[1]) * w, a[2] + (b[2] - a[2]) * w];
  }

  function setup(canvas) {
    const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
    if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
    const g = canvas.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    return [g, w, h];
  }

  let boom = { key: '', start: 0 };  // when the collision flash started (real time)

  function drawView(canvas, view, radar, simT, burns, hit) {
    const [g, w, h] = setup(canvas);
    const [ax, ay] = VIEWS[view];
    const scale = (Math.min(w, h) / 2 - 12) / radar.range_km;
    const X = p => w / 2 + p[ax] * scale, Y = p => h / 2 - p[ay] * scale;
    g.clearRect(0, 0, w, h);

    // grid: a ring every half range, and the normal spot
    g.strokeStyle = C.grid; g.lineWidth = 1;
    for (const k of [0.5, 1]) { g.beginPath(); g.arc(w / 2, h / 2, radar.range_km * k * scale, 0, 7); g.stroke(); }
    g.strokeStyle = C.axis;
    g.beginPath(); g.moveTo(0, h / 2); g.lineTo(w, h / 2); g.moveTo(w / 2, 0); g.lineTo(w / 2, h); g.stroke();
    g.fillStyle = C.text; g.font = '10px system-ui, sans-serif';
    g.fillText(view === 'side' ? 'up' : 'left', w / 2 + 4, 11);
    g.fillText('forward', w - 44, h / 2 - 4);
    g.fillText(`${radar.range_km / 2} km`, w / 2 + radar.range_km * 0.5 * scale * 0.71 + 2, h / 2 - radar.range_km * 0.5 * scale * 0.71);

    // your path: solid where you have been, dashed where you will go
    const plan = radar.plan;
    const split = Math.max(0, Math.min(plan.pts.length, Math.ceil((simT - plan.t0) / plan.dt)));
    g.strokeStyle = C.me; g.lineWidth = 1.5;
    g.globalAlpha = 0.45; poly(g, plan.pts.slice(0, split + 1), X, Y);
    g.globalAlpha = 0.9; g.setLineDash([4, 4]); poly(g, plan.pts.slice(Math.max(0, split - 1)), X, Y);
    g.setLineDash([]); g.globalAlpha = 1;

    for (const b of burns) {  // planned burns
      const p = at(plan, b.t);
      if (!p) continue;
      g.fillStyle = C.burn; g.beginPath(); g.arc(X(p), Y(p), 3.5, 0, 7); g.fill();
    }

    const me = at(plan, simT) || [0, 0, 0];
    const focus = radar.objects.filter(o => o.tca > simT - 5).sort((a, b) => a.tca - b.tca)[0];
    // nearby objects: their path past the normal spot, the gap at closest approach, where they are now
    for (const o of radar.objects) {
      const col = C[o.severity] || C.far;
      const gone = hit.dead && hit.key === o.key;  // destroyed in the collision
      g.strokeStyle = col; g.globalAlpha = 0.7; g.lineWidth = 1.2;
      poly(g, o.pts, X, Y);
      g.globalAlpha = 1;
      const pT = at(o, o.tca), mT = at(plan, o.tca);
      if (pT && mT && o === focus) {  // the gap at closest approach, for the next object only
        g.setLineDash([2, 3]); g.beginPath(); g.moveTo(X(mT), Y(mT)); g.lineTo(X(pT), Y(pT)); g.stroke(); g.setLineDash([]);
        g.fillStyle = col; g.fillText(`${o.miss_km.toFixed(1)} km`, (X(mT) + X(pT)) / 2 + 4, (Y(mT) + Y(pT)) / 2 - 4);
      }
      const now = gone ? null : at(o, simT);
      if (now) {
        const x = X(now), y = Y(now), m = 8;
        if (x > m && x < w - m && y > m && y < h - m) {
          g.fillStyle = col; g.beginPath(); g.arc(x, y, 4.5, 0, 7); g.fill();
        } else if (o.tca > simT) {  // still outside the view: an arrow on the edge shows where it comes from
          const ang = Math.atan2(y - h / 2, x - w / 2);
          const k = Math.min((w / 2 - m) / Math.abs(Math.cos(ang) || 1e-9), (h / 2 - m) / Math.abs(Math.sin(ang) || 1e-9));
          const ex = w / 2 + Math.cos(ang) * k, ey = h / 2 + Math.sin(ang) * k;
          g.save(); g.translate(ex, ey); g.rotate(ang + Math.PI);
          g.fillStyle = col; g.beginPath(); g.moveTo(6, 0); g.lineTo(-5, -5); g.lineTo(-5, 5); g.closePath(); g.fill();
          g.restore();
        }
      }
    }

    if (hit.dead) {  // destroyed: a burst that grows and fades, then a cross where it happened
      const k = Math.min((performance.now() - boom.start) / 1500, 1);
      g.globalAlpha = 1 - k; g.fillStyle = C.burn;
      g.beginPath(); g.arc(X(me), Y(me), 6 + 22 * k, 0, 7); g.fill();
      g.globalAlpha = 1; g.strokeStyle = C.danger; g.lineWidth = 2;
      g.beginPath(); g.moveTo(X(me) - 5, Y(me) - 5); g.lineTo(X(me) + 5, Y(me) + 5);
      g.moveTo(X(me) + 5, Y(me) - 5); g.lineTo(X(me) - 5, Y(me) + 5); g.stroke();
      return;
    }

    // you, with your safe distance around you
    g.strokeStyle = C.me; g.setLineDash([3, 3]); g.globalAlpha = 0.6;
    g.beginPath(); g.arc(X(me), Y(me), radar.safe_km * scale, 0, 7); g.stroke();
    g.setLineDash([]); g.globalAlpha = 1;
    g.fillStyle = C.me; g.beginPath(); g.arc(X(me), Y(me), 5, 0, 7); g.fill();
    g.strokeStyle = '#05070b'; g.lineWidth = 1.5; g.stroke();
  }

  function poly(g, pts, X, Y) {
    if (pts.length < 2) return;
    g.beginPath(); g.moveTo(X(pts[0]), Y(pts[0]));
    for (let i = 1; i < pts.length; i++) g.lineTo(X(pts[i]), Y(pts[i]));
    g.stroke();
  }

  // wreck: the collision from the backend, if there was one. An object on course to hit
  // (o.hit) counts from its closest approach, so the burst shows on time.
  function draw(side, top, radar, simT, burns, wreck) {
    const o = radar.objects.find(x => x.hit);
    const hit = wreck ? { at: wreck.t, key: wreck.key } : o ? { at: o.tca, key: o.key } : { at: Infinity, key: '' };
    hit.dead = simT >= hit.at;
    if (hit.dead && boom.key !== hit.key) boom = { key: hit.key, start: performance.now() };
    drawView(side, 'side', radar, simT, burns, hit);
    drawView(top, 'top', radar, simT, burns, hit);
  }

  return { draw, at };
})();
