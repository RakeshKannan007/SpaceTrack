// Page logic: polls the local server, fills the side panel, and drives the globe and close-up.
(() => {
  const $ = id => document.getElementById(id);
  const TYPE_NAMES = ['payload', 'rocket', 'debris', 'other'];
  const TYPE_LABEL = { payload: 'satellite', rocket: 'rocket body', debris: 'debris', other: 'other' };
  const FEATURED = [25544, 20580, 48274, 43013, 33591, 27424, 25994, 39084];
  const MOTOR_LABELS = ['M1 Pitch UP (SG90)', 'M2 Pitch DOWN (SG90)'];
  const COMPASS_LABELS = ['N', 'E', 'S', 'W'];

  let status = null, meta = null, metaVersion = -1, snap = null, snapAt = 0;
  let chooserOpen = false, lastEventKey = '', mineKey = '', hideSig = '';

  // ---------------------------------------------------------------- helpers
  async function api(path, body) {
    const opt = body === undefined ? {} :
      { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    const r = await fetch(path, opt);
    let data;
    try { data = await r.json(); } catch (e) { data = { ok: false, error: `Server answered HTTP ${r.status}` }; }
    if (!data.ok) throw new Error(data.error || `HTTP ${r.status}`);
    return data;
  }
  let toastTimer = 0;
  function toast(msg, bad = false) {
    const t = $('toast');
    t.textContent = msg; t.className = 'toast' + (bad ? ' bad' : ''); t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 6000 : 3000);
  }
  async function act(fn, okMsg) {
    try { await fn(); if (okMsg) toast(okMsg); pollSnapshot(true); } catch (e) { toast(e.message, true); }
  }
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  function setText(node, text) { if (node.textContent !== text) node.textContent = text; }
  function mmss(s) {
    const neg = s < 0; s = Math.abs(Math.round(s));
    const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = s % 60;
    const txt = h ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}` : `${m}:${String(sec).padStart(2, '0')}`;
    return neg ? `-${txt}` : txt;
  }
  function ago(s) {
    if (s == null) return 'never';
    if (s < 90) return 'just now';
    if (s < 5400) return `${Math.round(s / 60)} min ago`;
    if (s < 172800) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} days ago`;
  }
  const fmt = n => n.toLocaleString('en-US');

  function simNow() {
    if (!snap) return Date.now() / 1000;
    const s = snap.sim;
    return s.paused ? s.t : s.t + (performance.now() - snapAt) / 1000 * s.effective;
  }

  // ---------------------------------------------------------------- polling
  async function pollStatus() {
    try {
      status = await api('/api/status');
      renderData();
      if (status.catalog.count && status.catalog.version !== metaVersion) await loadMeta();
    } catch (e) { /* server restarting; try again */ }
    setTimeout(pollStatus, 3000);
  }

  async function loadMeta() {
    const m = await api('/api/catalog');
    meta = m; metaVersion = m.version;
    Globe.setCatalog(m);
    hideSig = '';  // a new catalogue: hide your satellite and destroyed objects again
    TYPE_NAMES.forEach((k, i) => Globe.setKindVisible(i, document.querySelector(`.legend input[data-kind="${k}"]`).checked));
    const counts = [0, 0, 0, 0];
    m.types.forEach(t => counts[t]++);
    TYPE_NAMES.forEach((k, i) => setText($('count-' + k), fmt(counts[i])));
    setText($('legend-total'), `(${fmt(m.ids.length)})`);
    renderSearch();
    pollPositions(true);
  }

  let posBusy = false;
  async function pollPositions(once) {
    if (meta && !posBusy) {
      posBusy = true;
      try {
        const r = await fetch('/api/positions');
        const buf = await r.arrayBuffer();
        if (Globe.setPositions(buf, parseFloat(r.headers.get('X-Time'))) === false) metaVersion = -1;
      } catch (e) { /* ignore one missed update */ }
      posBusy = false;
    }
    if (!once) setTimeout(pollPositions, 1000);
  }

  let snapBusy = false;
  async function pollSnapshot(once) {
    if (!snapBusy) {
      snapBusy = true;
      try {
        const s = await api('/api/snapshot');
        snap = s; snapAt = performance.now();
        Globe.setSnapshot(s);
        render();
      } catch (e) { /* ignore */ }
      snapBusy = false;
    }
    if (once !== true) setTimeout(pollSnapshot, 250);
  }

  // ---------------------------------------------------------------- every frame
  function loop() {
    const t = simNow();
    Globe.frame(t);
    const d = new Date(t * 1000);
    setText($('clock-time'), d.toISOString().slice(11, 19));
    if (snap && snap.primary && !$('closeup').hidden) {
      View3D.frame(snap, t);
      if (snap.radar) {
        const burns = snap.primary.burns.map(b => ({ t: snap.sim.t + b.in_s }));
        Closeup.draw($('view-side'), $('view-top'), snap.radar, t, burns, snap.primary.wreck);
      }
    }
    requestAnimationFrame(loop);
  }

  // ---------------------------------------------------------------- render from snapshot
  function render() {
    renderClock();
    renderMine();
    renderThreats();
    renderEvents();
    renderSettings();
    renderBoard();
    renderCloseupText();
  }

  function renderClock() {
    const s = snap.sim;
    const ahead = -s.behind_real_s;
    const live = Math.abs(ahead) < 3 && s.speed === 1 && !s.paused;
    setText($('clock-sub'), `${s.iso.slice(0, 10)} UTC · ` + (live ? 'live' :
      `simulated, ${ahead >= 0 ? mmss(ahead) + ' ahead of' : mmss(-ahead) + ' behind'} real time`));
    $('btn-pause').setAttribute('aria-pressed', String(s.paused));
    setText($('btn-pause'), s.paused ? 'Resume' : 'Pause');
    const box = $('speed-buttons');
    if (!box.children.length) {
      for (const v of snap.speeds) {
        const b = el('button', 'seg', `${v}×`);
        b.dataset.speed = v;
        b.title = `Run the simulation ${v} times faster than real time`;
        b.addEventListener('click', () => act(() => api('/api/clock', { speed: v, paused: false })));
        box.appendChild(b);
      }
    }
    for (const b of box.children) b.setAttribute('aria-pressed', String(Number(b.dataset.speed) === s.speed && !s.paused));
    const chip = $('chip-cap');
    if (!s.paused && s.effective < s.speed) {
      chip.hidden = false;
      setText(chip, s.effective < 1 ? 'Slow motion: object passing' : `Slowed to ${s.effective}× near an event`);
    } else chip.hidden = true;
  }

  function stat(label, id) {
    const d = el('div', 'stat'); d.append(el('span', null, label), el('span', null, '')); d.lastChild.id = id; return d;
  }

  function renderMine() {
    const p = snap.primary, box = $('mine');
    $('chooser').hidden = !!p && !chooserOpen;
    $('closeup').hidden = !p;
    $('fig-side').hidden = $('fig-top').hidden = !snap.radar;  // the flat views start once in orbit
    const hide = (snap.removed || []).slice();  // your own satellite, and anything destroyed
    if (p && typeof p.id === 'number') hide.push(p.id);
    if (hide.join() !== hideSig) { hideSig = hide.join(); Globe.hideIds(hide); }
    if (!p) { box.replaceChildren(); mineKey = ''; View3D.reset(); return; }
    if (mineKey !== String(p.id)) {
      mineKey = String(p.id);
      chooserOpen = false; $('chooser').hidden = true;
      const name = el('div', 'mine-name');
      name.append(el('span', null, p.name), el('span', 'pill', ''));
      name.lastChild.id = 'mine-status';
      if (p.simulated) name.append(el('span', 'pill', 'simulated'));
      const grid = el('div', 'mine-grid');
      grid.append(stat('Altitude', 'm-alt'), stat('Speed', 'm-speed'), stat('Over', 'm-latlon'), stat('One orbit', 'm-period'),
        stat('Away from normal orbit', 'm-off'), stat(typeof p.id === 'number' ? 'NORAD ID' : 'Launched from', 'm-id'));
      const prog = el('div', 'progress'); prog.id = 'm-progress'; prog.append(el('div'));
      const progText = el('p', 'hint'); progText.id = 'm-progress-text';
      const burns = el('ul', 'threats'); burns.id = 'm-burns';
      const row = el('div', 'row');
      const follow = el('button', null, 'Follow with camera'); follow.id = 'btn-follow';
      follow.addEventListener('click', () => { Globe.setFollow(!Globe.follow); follow.setAttribute('aria-pressed', String(Globe.follow)); setText(follow, Globe.follow ? 'Stop following' : 'Follow with camera'); });
      const change = el('button', 'ghost', 'Choose another');
      change.addEventListener('click', () => { chooserOpen = !$('chooser').hidden ? false : true; $('chooser').hidden = !chooserOpen; if (chooserOpen) $('search').focus(); });
      row.append(follow, change);
      box.replaceChildren(name, grid, prog, progText, burns, row);
      if (Globe.follow) Globe.setFollow(true); else Globe.focus();
    }
    const st = $('mine-status');
    setText(st, p.status);
    st.className = 'pill ' + (p.status === 'On normal orbit' ? 'ok' : p.status === 'Launching' ? '' :
      p.status === 'Destroyed' ? 'bad' : 'warn');
    setText($('m-alt'), `${fmt(Math.round(p.alt_km))} km`);
    setText($('m-speed'), `${p.speed_km_s.toFixed(2)} km/s`);
    setText($('m-latlon'), `${Math.abs(p.lat).toFixed(1)}°${p.lat >= 0 ? 'N' : 'S'} ${Math.abs(p.lon).toFixed(1)}°${p.lon >= 0 ? 'E' : 'W'}`);
    setText($('m-period'), `${p.period_min} min`);
    const off = Math.hypot(...p.offset_rtn_km);
    setText($('m-off'), `${off.toFixed(2)} km`);
    setText($('m-id'), typeof p.id === 'number' ? String(p.id) : (p.launch ? p.launch.site.split(',')[0] : 'simulation'));
    const L = p.launch, launching = L && L.progress < 1;
    $('m-progress').hidden = !launching;
    if (launching) $('m-progress').firstChild.style.width = `${(L.progress * 100).toFixed(1)}%`;
    setText($('m-progress-text'), launching ? `Climbing to orbit: ${Math.round(L.progress * 100)}%, in orbit in ${mmss(L.orbit_in_s)}` : '');
    const burns = $('m-burns');
    const btxt = p.burns.map(b => `Burn in ${mmss(b.in_s)}: ${b.dv_ms} m/s ${b.words} (${b.kind === 'dodge' ? 'dodge' : b.kind === 'return' ? 'start heading back' : 'back on the original orbit'})`);
    if (burns.dataset.sig !== btxt.join('|')) {
      burns.dataset.sig = btxt.join('|');
      burns.replaceChildren(...btxt.map(t => el('li', 'threat-meta', t)));
    }
  }

  const threatEls = new Map();
  function renderThreats() {
    const list = $('threats'), p = snap.primary;
    setText($('threat-window'), `next ${snap.settings.lookahead_min} min`);
    const items = snap.threats;
    let empty = list.querySelector('.empty-state');
    const msg = !p ? 'Choose or launch a satellite to watch for close approaches.' :
      p.launch && p.launch.progress < 1 ? 'Watching starts once the satellite reaches orbit.' :
      !items.length ? `Nothing comes within 50 km in the next ${snap.settings.lookahead_min} min. Send test debris to see a dodge.` : '';
    if (msg) { if (!empty) { empty = el('li', 'empty-state'); list.prepend(empty); } setText(empty, msg); }
    else if (empty) empty.remove();
    const keep = new Set();
    items.forEach(th => {
      keep.add(th.key);
      let li = threatEls.get(th.key);
      if (!li) {
        li = el('li', 'threat');
        const top = el('div', 'threat-top');
        top.append(el('span', 'threat-name', th.name), el('span', 'pill', ''));
        const metaLine = el('div', 'threat-meta'), dir = el('div', 'threat-meta');
        const actions = el('div', 'threat-actions');
        const btn = el('button', null, 'Dodge');
        btn.title = 'Plan a burn that moves your satellite further away from this object';
        btn.addEventListener('click', () => act(() => api('/api/dodge', { key: th.key }), 'Dodge planned'));
        actions.append(btn, el('span', 'muted', ''));
        li.append(top, metaLine, dir, actions);
        li._ = { pill: top.lastChild, metaLine, dir, btn, note: actions.lastChild };
        threatEls.set(th.key, li);
        list.appendChild(li);
      }
      const u = li._;
      li.className = 'threat ' + th.severity;
      setText(u.pill, th.severity === 'danger' ? 'Danger' : th.severity === 'close' ? 'Close' : 'Far');
      u.pill.className = 'pill ' + (th.severity === 'danger' ? 'bad' : th.severity === 'close' ? 'warn' : '');
      const typ = TYPE_LABEL[th.type] || th.type;
      setText(u.metaLine, `${th.in_s > 0 ? 'Closest in ' + mmss(th.in_s) : 'Passing now'} · ${th.miss_km < 10 ? th.miss_km.toFixed(2) : th.miss_km.toFixed(1)} km · ${th.rel_speed_km_s} km/s`);
      setText(u.dir, `${th.simulated ? 'simulated ' : ''}${typ}, from ${th.clock || 12} o'clock, ${th.vertical === 'level' ? 'level with you' : th.vertical}`);
      const canDodge = th.in_s > 15 && !th.dodged;
      u.btn.hidden = !canDodge;
      setText(u.note, th.dodged ? 'Dodge planned' : th.severity === 'danger' && snap.settings.auto_dodge && th.in_s > 15 ?
        'Autopilot will dodge' : th.hit ? 'On course to hit!' : '');
    });
    for (const [k, li] of threatEls) if (!keep.has(k)) { li.remove(); threatEls.delete(k); }
    const order = items.map(t => threatEls.get(t.key));
    const current = [...list.querySelectorAll('.threat')];
    if (order.some((li, i) => current[i] !== li)) order.forEach(li => list.appendChild(li));
  }

  function renderEvents() {
    const ev = snap.events;
    const key = ev.length ? ev[0].t + ev[0].text : '';
    if (key === lastEventKey) return;
    lastEventKey = key;
    $('events').replaceChildren(...ev.map(e => {
      const li = el('li', e.kind);
      li.append(el('time', null, e.time), document.createTextNode(e.text));
      return li;
    }));
  }

  function renderSettings() {
    const s = snap.settings;
    for (const [id, v] of [['safe-km', s.safe_km], ['warn-km', s.warn_km], ['look-min', s.lookahead_min]]) {
      const inp = $(id);
      if (document.activeElement !== inp && inp.dataset.v !== String(v)) { inp.value = v; inp.dataset.v = String(v); }
    }
    $('auto-dodge').checked = s.auto_dodge;
  }

  function renderCloseupText() {
    const p = snap.primary;
    if (!p) return;
    const w = p.wreck, L = p.launch;
    if (w && snap.sim.t >= w.t) {
      setText($('closeup-range'), 'destroyed');
      setText($('cap-3d'), '3D view: what is left');
      setText($('closeup-foot'), `${p.name} was destroyed by ${w.name} at ${w.time} UTC (simulated collision). ` +
        'Both were removed. Choose or launch another satellite, or press Live to bring everything back.');
      return;
    }
    setText($('cap-3d'), L && L.progress < 1 ? '3D view: your rocket. Drag to turn' : '3D view: drag to turn, scroll to zoom');
    if (!snap.radar) {
      setText($('closeup-range'), L ? 'climbing to orbit' : '');
      setText($('closeup-foot'), L ? `Climbing: ${Math.round(L.progress * 100)}%, ${fmt(Math.round(p.alt_km))} km up, ` +
        `${p.speed_km_s.toFixed(1)} km/s. In orbit in ${mmss(L.orbit_in_s)}; the side and top views start then.` : '');
      return;
    }
    const r = snap.radar;
    setText($('closeup-range'), `±${r.range_km} km around the normal spot`);
    const o = r.objects.filter(x => x.tca > snap.sim.t - 5).sort((a, b) => a.tca - b.tca)[0];
    const off = Math.hypot(...p.offset_rtn_km);
    const next = p.burns[0];
    let txt = o ? `${o.name}: closest in ${mmss(o.tca - snap.sim.t)}, planned gap ${o.miss_km.toFixed(2)} km (safe distance ${r.safe_km} km)` +
                  (o.hit ? `: closer than ${Math.round(snap.hit_km * 1000)} m, so it will HIT. ` : '. ')
                : 'Nothing nearby. ';
    txt += next ? `Next burn in ${mmss(next.in_s)}: ${next.dv_ms} m/s ${next.words}.` :
      off > 0.01 ? `You are ${off.toFixed(2)} km from your normal spot.` : 'You are on your normal orbit.';
    setText($('closeup-foot'), txt);
  }

  // ---------------------------------------------------------------- board
  const ledEls = [], motorEls = [];
  function buildBoardPreview() {
    const ring = $('led-ring');
    for (let i = 0; i < 4; i++) {
      const a = i * Math.PI / 2;
      const led = el('span', 'led');
      led.style.left = `${60 + 36 * Math.sin(a)}px`;
      led.style.top = `${60 - 36 * Math.cos(a)}px`;
      led.title = `${COMPASS_LABELS[i]} (${i * 90}°)`;
      const lbl = el('span', 'led-lbl', COMPASS_LABELS[i]);
      lbl.style.left = `${60 + 51 * Math.sin(a)}px`;
      lbl.style.top = `${60 - 51 * Math.cos(a)}px`;
      ring.append(led, lbl);
      ledEls.push(led);
    }
    MOTOR_LABELS.forEach(label => {
      const m = el('div', 'motor');
      const bar = el('div', 'bar');
      bar.append(el('div'));
      m.append(el('span', null, label), el('span', 'num', ''), bar);
      $('motors').appendChild(m);
      motorEls.push(m);
    });
  }

  function renderBoard() {
    const link = snap.board_link, f = link.frame || snap.board;
    const bits = (f.leds || '0000').padEnd(4, '0').slice(0, 4);
    bits.split('').forEach((c, i) => ledEls[i].classList.toggle('on', c === '1'));
    (f.angles || [90, 90]).slice(0, 2).forEach((a, i) => {
      const state = Math.abs(a - 90) > 3 ? 'Active' : 'Idle';
      setText(motorEls[i].children[1], `${state} · ${a}°`);
      motorEls[i].querySelector('.bar > div').style.left = `${a / 180 * 100}%`;
    });
    setText($('board-note'), f.note || '');
    const pill = $('board-pill');
    const [txt, cls] = link.mode === 'off' ? ['Off', ''] : link.error ? ['Problem', 'bad'] :
      link.connected ? ['Connected', 'ok'] : ['No reply', 'warn'];
    setText(pill, txt); pill.className = 'pill ' + cls;
    setText($('board-error'), link.error || (link.mode !== 'off' && !link.connected ?
      'Sending, but the board is not answering yet. Is the sketch uploaded and the right port/IP chosen?' : ''));
  }

  async function loadPorts() {
    try {
      const { ports } = await api('/api/board/ports');
      const sel = $('board-port'), cur = sel.value || (snap && snap.board_link.port);
      const list = ports.slice();
      if (cur && !list.some(p => p.device === cur)) list.push({ device: cur, description: 'saved, not plugged in?' });
      if (!list.length) list.push({ device: '', description: 'No USB ports found: plug the board in, then Refresh' });
      sel.replaceChildren(...list.map(p => {
        const o = el('option', null, p.device ? `${p.device} (${p.description})` : p.description); o.value = p.device; return o;
      }));
      if (cur) sel.value = cur;
    } catch (e) { toast(e.message, true); }
  }

  function boardModeChanged() {
    const m = $('board-mode').value;
    $('board-usb').hidden = m !== 'usb';
    $('board-wifi').hidden = m !== 'wifi';
  }

  // ---------------------------------------------------------------- Space-Track
  function renderData() {
    const c = status.catalog, first = !c.count;
    $('card-data-first').hidden = !first;
    const slot = first ? $('login-slot-first') : $('login-slot');
    let box = document.querySelector('.login');
    if (!box) {
      box = $('login-template').content.firstElementChild.cloneNode(true);
      box.querySelector('[data-role="form"]').addEventListener('submit', async e => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const err = box.querySelector('[data-role="error"]');
        err.textContent = '';
        try {
          await api('/api/login', { username: fd.get('username'), password: fd.get('password'), remember: fd.get('remember') === 'on' });
          e.target.reset();
          toast('Signed in. Getting the catalogue...');
          pollStatusOnce();
        } catch (ex) { err.textContent = ex.message; }
      });
      box.querySelector('[data-role="refresh"]').addEventListener('click', () =>
        act(() => api('/api/catalog/refresh', {}), 'Downloading the catalogue...'));
      box.querySelector('[data-role="logout"]').addEventListener('click', () =>
        act(async () => { await api('/api/logout', { forget: confirm('Also forget the saved password on this computer?') }); pollStatusOnce(); }, 'Signed out'));
    }
    if (box.parentElement !== slot) slot.appendChild(box);
    box.querySelector('[data-role="form"]').hidden = status.logged_in;
    box.querySelector('[data-role="signed-in"]').hidden = !status.logged_in;
    const lines = [];
    lines.push(status.logged_in ? `Signed in as ${status.username}.` : 'Not signed in.');
    lines.push(c.count ? `${fmt(c.count)} objects, downloaded ${ago(c.age_s)}.` : 'No catalogue yet.');
    if (c.busy) lines.push(c.busy + '...');
    setText(box.querySelector('[data-role="status"]'), lines.join(' '));
    const err = box.querySelector('[data-role="error"]');
    if (c.error && err.textContent !== c.error) err.textContent = c.error;
    const pill = $('data-pill');
    setText(pill, c.busy ? 'Working' : c.count ? `${fmt(c.count)} objects` : 'No data');
    pill.className = 'pill ' + (c.busy ? 'warn' : c.count ? 'ok' : 'bad');
    const sites = $('site');
    if (!sites.options.length) {
      for (const s of status.sites) { const o = el('option', null, s.name); o.value = s.key; o.dataset.lat = s.lat; sites.appendChild(o); }
      updateInclHint();
    }
  }
  async function pollStatusOnce() { try { status = await api('/api/status'); renderData(); } catch (e) { /* later */ } }

  function updateInclHint() {
    const o = $('site').selectedOptions[0];
    if (!o) return;
    const lat = Math.abs(Number(o.dataset.lat));
    setText($('incl-hint'), `From here the inclination must be between ${lat.toFixed(1)}° and ${(180 - lat).toFixed(1)}°. ` +
      `51.6° is the ISS orbit; about 97.5° is a sun-synchronous polar orbit.`);
  }

  // ---------------------------------------------------------------- search
  let searchTimer = 0;
  function renderSearch() {
    const q = $('search').value.trim().toUpperCase();
    const kinds = new Set([...document.querySelectorAll('.search-kind:checked')].map(c => TYPE_NAMES.indexOf(c.value)));
    const out = [];
    if (meta) {
      if (!q) {
        for (const id of FEATURED) { const i = meta.ids.indexOf(id); if (i >= 0) out.push(i); }
      } else {
        const digits = /^\d+$/.test(q);
        for (let i = 0; i < meta.ids.length && out.length < 40; i++) {
          if (!kinds.has(meta.types[i])) continue;
          if (digits ? String(meta.ids[i]).startsWith(q) : meta.names[i].toUpperCase().includes(q)) out.push(i);
        }
      }
    }
    const list = $('results');
    if (!meta) { list.replaceChildren(el('li', 'empty', 'The catalogue is not loaded yet.')); return; }
    if (!out.length) { list.replaceChildren(el('li', 'empty', q ? 'No match. Try part of the name or the NORAD ID.' : 'Type a name or NORAD ID.')); return; }
    list.replaceChildren(...out.map(i => {
      const li = el('li'), b = el('button');
      b.append(el('span', `dot ${TYPE_NAMES[meta.types[i]]}`), el('span', null, meta.names[i]), el('span', 'rid', String(meta.ids[i])));
      b.title = `Fly ${meta.names[i]} (${TYPE_LABEL[TYPE_NAMES[meta.types[i]]]})`;
      b.addEventListener('click', () => act(() => api('/api/primary', { id: meta.ids[i] }), `Now flying ${meta.names[i]}`));
      li.appendChild(b); return li;
    }));
  }

  // ---------------------------------------------------------------- wire up controls
  function wire() {
    View3D.init($('view-3d'));
    Globe.init($('globe'), $('labels'), pick => {
      const box = $('pick');
      if (!pick) { box.hidden = true; return; }
      setText($('pick-name'), pick.name);
      setText($('pick-meta'), `${TYPE_LABEL[TYPE_NAMES[pick.type]]} · NORAD ${pick.id}`);
      box.hidden = false;
      box.style.left = `${Math.min(pick.x + 12, window.innerWidth - 400)}px`;
      box.style.top = `${Math.min(pick.y + 12, window.innerHeight - 120)}px`;
      $('pick-fly').onclick = () => { box.hidden = true; act(() => api('/api/primary', { id: pick.id }), `Now flying ${pick.name}`); };
      $('pick-fly').focus();
    });
    $('pick-close').addEventListener('click', () => { $('pick').hidden = true; });

    document.querySelectorAll('.legend input').forEach(cb => cb.addEventListener('change', () =>
      Globe.setKindVisible(TYPE_NAMES.indexOf(cb.dataset.kind), cb.checked)));

    $('btn-pause').addEventListener('click', () => act(() => api('/api/clock', { paused: !snap.sim.paused })));
    $('btn-live').addEventListener('click', () => {
      if (snap && (snap.primary?.burns.length || snap.debris.length || snap.primary?.wreck) &&
          !confirm('Go back to the real time? Planned manoeuvres, test debris and collisions are cleared.')) return;
      act(() => api('/api/clock', { live: true }), 'Back to the real time');
    });
    document.addEventListener('keydown', e => {
      if (e.code === 'Space' && !/INPUT|SELECT|TEXTAREA|BUTTON/.test(document.activeElement.tagName) && snap) {
        e.preventDefault(); act(() => api('/api/clock', { paused: !snap.sim.paused }));
      }
      if (e.key === 'Escape') $('pick').hidden = true;
    });

    $('search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(renderSearch, 150); });
    document.querySelectorAll('.search-kind').forEach(cb => cb.addEventListener('change', renderSearch));

    $('site').addEventListener('change', updateInclHint);
    $('launch-form').addEventListener('submit', e => {
      e.preventDefault();
      const fd = new FormData(e.target);
      act(() => api('/api/primary', { launch: { name: fd.get('name'), site: fd.get('site'),
        alt_km: Number(fd.get('alt_km')), incl_deg: Number(fd.get('incl_deg')) } }), 'Launching...');
    });

    $('btn-debris').addEventListener('click', () => act(() => api('/api/debris', { action: 'spawn' })));
    $('btn-clear-debris').addEventListener('click', () => act(() => api('/api/debris', { action: 'clear' })));

    $('auto-dodge').addEventListener('change', e => act(() => api('/api/settings', { auto_dodge: e.target.checked })));
    for (const [id, key] of [['safe-km', 'safe_km'], ['warn-km', 'warn_km'], ['look-min', 'lookahead_min']]) {
      $(id).addEventListener('change', e => act(() => api('/api/settings', { [key]: Number(e.target.value) }), 'Saved'));
    }

    buildBoardPreview();
    $('board-mode').addEventListener('change', boardModeChanged);
    $('board-refresh').addEventListener('click', loadPorts);
    $('card-board').addEventListener('toggle', () => { if ($('card-board').open) loadPorts(); });
    $('board-apply').addEventListener('click', () => act(() => api('/api/board',
      { mode: $('board-mode').value, port: $('board-port').value, host: $('board-host').value }),
      $('board-mode').value === 'off' ? 'Board link off' : 'Board settings saved'));
    $('board-test').addEventListener('click', () => act(() => api('/api/board/test', {}), 'Board test running (about 12 s)'));
    api('/api/board').then(b => {
      $('board-mode').value = b.mode; $('board-host').value = b.host;
      boardModeChanged();
      if (b.port) { const o = el('option', null, b.port); o.value = b.port; $('board-port').appendChild(o); }
    }).catch(() => {});
  }

  wire();
  renderSearch();
  pollStatus();
  pollSnapshot();
  pollPositions();
  requestAnimationFrame(loop);
})();
