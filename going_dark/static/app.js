// DarkLink (package going_dark) — offline web UI for one node. No external dependencies.
// Everything shown about connectivity comes from /api/status, which reads the
// node's real local state. Nothing here invents peers, links or deliveries.
'use strict';

(() => {
  // ------------------------------------------------------------------ //
  // Small helpers
  // ------------------------------------------------------------------ //
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const main = $('#main');
  const CATS = ['help', 'hazard', 'resource'];
  const CAT_LABEL = { help: 'Help needed', hazard: 'Hazard', resource: 'Resource' };
  const CAT_HINT = { help: 'People who need assistance', hazard: 'Dangers to avoid', resource: 'Water, shelter, aid, power' };
  const CACHE_KEY = 'going-dark:last-reports';
  const DRAFT_KEY = 'going-dark:draft';
  const STATUS_POLL_MS = 5000;

  const ICON = {
    help: '<svg aria-hidden="true" viewBox="0 0 24 24"><path fill-rule="evenodd" d="M12 2a10 10 0 1 1 0 20 10 10 0 0 1 0-20zm-1.2 4.5h2.4l-.35 8h-1.7zM12 15.8a1.45 1.45 0 1 1 0 2.9 1.45 1.45 0 0 1 0-2.9z"/></svg>',
    hazard: '<svg aria-hidden="true" viewBox="0 0 24 24"><path fill-rule="evenodd" d="M10.3 3.2a2 2 0 0 1 3.4 0l8.6 15A2 2 0 0 1 20.6 21H3.4a2 2 0 0 1-1.7-2.8zM10.9 8.5h2.2l-.3 6.2h-1.6zM12 16a1.3 1.3 0 1 1 0 2.6 1.3 1.3 0 0 1 0-2.6z"/></svg>',
    resource: '<svg aria-hidden="true" viewBox="0 0 24 24"><path fill-rule="evenodd" d="M6 3h12a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3zm4.75 4v3.75H7v2.5h3.75V17h2.5v-3.75H17v-2.5h-3.75V7z"/></svg>',
    empty: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 5h16v2H4zm0 6h16v2H4zm0 6h10v2H4z"/></svg>',
    clock: '<svg aria-hidden="true" viewBox="0 0 24 24"><path fill-rule="evenodd" d="M12 2a10 10 0 1 1 0 20 10 10 0 0 1 0-20zm0 2a8 8 0 1 0 0 16 8 8 0 0 0 0-16zm-1 3h2v5.6l3.7 2.2-1 1.7L11 13.7z"/></svg>',
    pin: '<svg aria-hidden="true" viewBox="0 0 24 24"><path fill-rule="evenodd" d="M12 2a7 7 0 0 1 7 7c0 5.2-7 13-7 13S5 14.2 5 9a7 7 0 0 1 7-7zm0 4.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z"/></svg>',
    user: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 3a4 4 0 1 1 0 8 4 4 0 0 1 0-8zm0 10c4.4 0 8 2 8 4.5V21H4v-3.5C4 15 7.6 13 12 13z"/></svg>',
    relay: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 9.5a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5zM6.3 6.3l1.4 1.4a6 6 0 0 0 0 8.6l-1.4 1.4a8 8 0 0 1 0-11.4zm11.4 0a8 8 0 0 1 0 11.4l-1.4-1.4a6 6 0 0 0 0-8.6zM3.5 3.5l1.4 1.4a10 10 0 0 0 0 14.2l-1.4 1.4a12 12 0 0 1 0-17zm17 0a12 12 0 0 1 0 17l-1.4-1.4a10 10 0 0 0 0-14.2z"/></svg>',
    peers: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M8 4a3.5 3.5 0 1 1 0 7 3.5 3.5 0 0 1 0-7zm8 1a3 3 0 1 1 0 6 3 3 0 0 1 0-6zM8 13c3.9 0 7 1.8 7 4v3H1v-3c0-2.2 3.1-4 7-4zm8 .5c3.4 0 7 1.4 7 3.5v3h-6v-3c0-1.4-.7-2.6-1.9-3.5z"/></svg>',
    inbox: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 3a1 1 0 0 1 1 1v8l2.3-2.3 1.4 1.4L12 15.8l-4.7-4.7 1.4-1.4L11 12V4a1 1 0 0 1 1-1z"/></svg>',
    check: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="m9.5 16.2-4.2-4.2-1.4 1.4 5.6 5.6 11-11-1.4-1.4z"/></svg>',
    shield: '<svg aria-hidden="true" viewBox="0 0 24 24"><path fill-rule="evenodd" d="M12 2 4 5v6c0 5 3.4 9.7 8 11 4.6-1.3 8-6 8-11V5zm-1.1 13.6-3.6-3.6 1.4-1.4 2.2 2.2 4.9-4.9 1.4 1.4z"/></svg>',
    qr: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M3 3h8v8H3zm2 2v4h4V5zm8-2h8v8h-8zm2 2v4h4V5zM3 13h8v8H3zm2 2v4h4v-4zm8-2h3v3h-3zm5 0h3v3h-3zm-5 5h3v3h-3zm5 0h3v3h-3z"/></svg>',
    map: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M9 3 3 5.5v15.5l6-2.5 6 2.5 6-2.5V3l-6 2.5zm0 2.2 6 2.5v11.1l-6-2.5z"/></svg>',
    paste: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M9 2h6a1 1 0 0 1 1 1v1h3a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h3V3a1 1 0 0 1 1-1zm1 2v2h4V4zM7 10v2h10v-2zm0 4v2h7v-2z"/></svg>',
    plus: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M11 4h2v7h7v2h-7v7h-2v-7H4v-2h7z"/></svg>',
    minus: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 11h16v2H4z"/></svg>',
    target: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M11 2h2v3.07A7 7 0 0 1 18.93 11H22v2h-3.07A7 7 0 0 1 13 18.93V22h-2v-3.07A7 7 0 0 1 5.07 13H2v-2h3.07A7 7 0 0 1 11 5.07zm1 5a5 5 0 1 0 0 10 5 5 0 0 0 0-10zm0 3a2 2 0 1 1 0 4 2 2 0 0 1 0-4z"/></svg>',
  };

  // Tagged template that HTML-escapes every interpolated value unless it was
  // wrapped with raw(). All report text is untrusted community input.
  const RAW = Symbol('raw');
  const raw = (s) => ({ [RAW]: String(s) });
  const esc = (v) => String(v).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const part = (v) => {
    if (v === null || v === undefined || v === false) return '';
    if (Array.isArray(v)) return v.map(part).join('');
    if (typeof v === 'object' && RAW in v) return v[RAW];
    return esc(v);
  };
  const html = (strings, ...vals) => raw(strings.reduce((acc, s, i) => acc + s + (i < vals.length ? part(vals[i]) : ''), ''));
  const render = (el, tpl) => { el.innerHTML = tpl[RAW]; };

  function toast(msg, ms = 3500) {
    const t = $('#toast');
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { t.hidden = true; }, ms);
  }

  function ago(sec, nowSec) {
    const d = Math.round(nowSec - sec);
    if (d < 0) return 'just now';
    if (d < 60) return `${d} s ago`;
    if (d < 3600) return `${Math.floor(d / 60)} min ago`;
    if (d < 86400) return `${Math.floor(d / 3600)} h ago`;
    return `${Math.floor(d / 86400)} d ago`;
  }
  function inFuture(sec, nowSec) {
    const d = Math.round(sec - nowSec);
    if (d <= 0) return 'now';
    if (d < 3600) return `in ${Math.max(1, Math.floor(d / 60))} min`;
    if (d < 86400) return `in ${Math.floor(d / 3600)} h`;
    return `in ${Math.floor(d / 86400)} d`;
  }
  const absTime = (sec) => new Date(sec * 1000).toLocaleString();
  const fmtCoord = (lat, lon) => `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  const shortHash = (h) => (h && h.length > 12 ? `${h.slice(0, 6)}…${h.slice(-4)}` : h || '');

  // ------------------------------------------------------------------ //
  // API
  // ------------------------------------------------------------------ //
  class HttpError extends Error {
    constructor(status, message, data) { super(message); this.status = status; this.data = data; }
  }

  async function api(path, opts = {}) {
    const init = { headers: { Accept: 'application/json' }, cache: 'no-store' };
    if (opts.body !== undefined) {
      init.method = 'POST';
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    const resp = await fetch(path, init);
    let data = null;
    try { data = await resp.json(); } catch (_) { /* non-JSON */ }
    if (!resp.ok && !(opts.okStatuses || []).includes(resp.status)) {
      throw new HttpError(resp.status, (data && (data.error || data.reason)) || `HTTP ${resp.status}`, data);
    }
    return { status: resp.status, data };
  }

  const state = {
    status: null,         // last /api/status payload
    reachable: null,      // could we reach the node's web server?
    reports: null,        // last /api/reports payload
    reportsFromCache: false,
    filter: 'all',
  };

  async function loadStatus() {
    try {
      state.status = (await api('/api/status')).data;
      state.reachable = true;
    } catch (_) {
      state.reachable = false;
    }
    renderTopbar();
    return state.status;
  }

  async function loadReports() {
    try {
      state.reports = (await api('/api/reports')).data;
      state.reportsFromCache = false;
      try {
        localStorage.setItem(CACHE_KEY, JSON.stringify({ saved_at: Date.now(), data: state.reports }));
      } catch (_) { /* storage full or disabled */ }
    } catch (_) {
      state.reachable = false;
      renderTopbar();
      let cached = null;
      try { cached = JSON.parse(localStorage.getItem(CACHE_KEY) || 'null'); } catch (_) { cached = null; }
      state.reports = cached ? cached.data : null;
      state.reportsFromCache = cached ? cached.saved_at : false;
    }
    return state.reports;
  }

  // ------------------------------------------------------------------ //
  // Connectivity indicator (top bar)
  // ------------------------------------------------------------------ //
  function linkState() {
    if (state.reachable === null) return { cls: 'dot-unknown', text: 'Checking node…' };
    if (!state.reachable || !state.status) {
      return { cls: 'dot-bad', text: 'Node web server unreachable' };
    }
    const s = state.status;
    if (s.relay_process.state !== 'running') {
      return { cls: 'dot-warn', text: 'Relay stopped · reports stay on this device' };
    }
    const n = s.peers.heard_recently;
    if (n === 0) return { cls: 'dot-warn', text: 'Relay running · no peers heard recently' };
    return { cls: 'dot-ok', text: `Relay running · ${n} peer${n === 1 ? '' : 's'} heard recently` };
  }

  function renderTopbar() {
    const ls = linkState();
    render($('#link-status'), html`<span class="dot ${ls.cls}" aria-hidden="true"></span><span class="link-text">${ls.text}</span>`);
  }

  // ------------------------------------------------------------------ //
  // Shared fragments
  // ------------------------------------------------------------------ //
  const disclaimer = () => html`<div class="notice" role="note"><strong>Unverified.</strong>
    <span>${(state.status && state.status.disclaimer) || 'Reports are unverified community information. Delivery is NOT guaranteed.'}</span></div>`;

  function cachedNotice() {
    if (!state.reportsFromCache) return '';
    return html`<div class="notice notice-bad" role="alert"><strong>Cached copy.</strong>
      <span>The node could not be reached. Showing the list this browser saved ${ago(state.reportsFromCache / 1000, Date.now() / 1000)}.
      It may be out of date and some reports may have expired.</span></div>`;
  }

  function deliverySummary(r) {
    const d = r.deliveries || [];
    const acked = d.filter((x) => x.status === 'delivered').length;
    const inflight = d.filter((x) => x.status === 'inflight').length;
    const failed = d.filter((x) => x.status === 'failed').length;
    if (acked) return html`<span class="badge badge-ok" title="Peers that sent a signed ACK after storing it">ACKed by ${acked}</span>`;
    if (inflight) return html`<span class="badge badge-warn">Sending</span>`;
    if (failed) return html`<span class="badge badge-bad">Retrying</span>`;
    if (r.created_here) return html`<span class="badge badge-muted">Not yet delivered</span>`;
    return '';
  }

  function reportCard(r, now) {
    return html`<a class="report cat-${r.category}" href="#/report/${r.id}">
      <span class="report-icon" aria-hidden="true">${raw(ICON[r.category])}</span>
      <div class="report-body">
      <div class="report-top">
        <span class="badge badge-${r.category}">${CAT_LABEL[r.category]}</span>
        <span class="badge badge-unverified">Unverified</span>
        ${r.created_here ? html`<span class="badge badge-muted">Created here</span>` : html`<span class="badge badge-muted">Relayed · ${r.relay_hops} hop${r.relay_hops === 1 ? '' : 's'}</span>`}
        ${deliverySummary(r)}
      </div>
      <p class="report-text">${r.text}</p>
      <div class="report-meta">
        <span>${raw(ICON.user)}${r.origin}</span>
        <span title="${absTime(r.created_at)}">${raw(ICON.clock)}${ago(r.created_at, now)}</span>
        <span>Expires ${inFuture(r.expires_at, now)}</span>
        ${r.lat !== null && r.lat !== undefined ? html`<span>${raw(ICON.pin)}${fmtCoord(r.lat, r.lon)}</span>` : html`<span class="faint">No location</span>`}
      </div>
      </div>
    </a>`;
  }

  function hopTrail(trail, here) {
    return html`<div class="hops" aria-label="Relay path">${trail.map((h, i) => html`${i ? html`<span class="hop-arrow" aria-hidden="true">→</span>` : ''}<span class="hop ${h === here ? 'hop-here' : ''}">${h}</span>`)}</div>`;
  }

  const emptyArt = raw(`<svg class="empty-art" aria-hidden="true" viewBox="0 0 120 120">
    <circle cx="60" cy="60" r="56" class="ea-ring"/><circle cx="60" cy="60" r="38" class="ea-ring ea-ring-2"/>
    <circle cx="60" cy="60" r="20" class="ea-core"/><path class="ea-wave" d="M44 44a22 22 0 0 0 0 32M76 44a22 22 0 0 1 0 32"/>
    <circle cx="60" cy="60" r="5" class="ea-dot"/></svg>`);
  const empty = (msg, extra = '', title = '') => html`<div class="card empty">${emptyArt}
    ${title ? html`<h2 class="empty-title">${title}</h2>` : ''}<p>${msg}</p>${extra ? html`<div class="empty-actions">${extra}</div>` : ''}</div>`;
  const quickCreate = () => html`<a class="btn btn-help btn-sm" href="#/new?category=help">${raw(ICON.help)}Need help</a>
    <a class="btn btn-hazard btn-sm" href="#/new?category=hazard">${raw(ICON.hazard)}Hazard</a>
    <a class="btn btn-resource btn-sm" href="#/new?category=resource">${raw(ICON.resource)}Resource</a>`;

  // ------------------------------------------------------------------ //
  // Views
  // ------------------------------------------------------------------ //
  async function viewHome() {
    await Promise.all([loadStatus(), loadReports()]);
    const s = state.status;
    const rep = state.reports;
    const now = rep ? rep.server_time : Date.now() / 1000;
    const ls = linkState();
    const recent = rep ? rep.reports.slice(0, 4) : [];
    const byCat = s ? s.reports.by_category : CATS.reduce((o, c) => ({ ...o, [c]: rep ? rep.reports.filter((r) => r.category === c).length : 0 }), {});
    render(main, html`
      <section class="hero" aria-labelledby="h-hero">
        <div class="hero-text">
          <p class="eyebrow"><span class="dot ${ls.cls}" aria-hidden="true"></span>${s ? `Node ${s.node.label}` : 'DarkLink'} · offline mesh</p>
          <h1 id="h-hero">Situation overview</h1>
          <p class="tagline">When networks fail, we stay connected.</p>
          <p class="muted">Emergency reports relayed device to device, with no internet or mobile network.</p>
        </div>
        <div class="hero-counts" aria-label="Active reports by category">
          ${CATS.map((c) => html`<a class="hero-count cat-${c}" href="#/feed" data-cat="${c}"><span class="hc-icon" aria-hidden="true">${raw(ICON[c])}</span>
            <span class="hc-num">${byCat[c] ?? 0}</span><span class="hc-label">${CAT_LABEL[c]}</span></a>`)}
        </div>
      </section>
      ${disclaimer()}
      ${cachedNotice()}
      <section class="card card-flat" aria-labelledby="h-send">
        <div class="card-head"><h2 id="h-send">Send a report</h2><span class="muted small">Choose what you are reporting</span></div>
        <div class="quick-actions">
          ${CATS.map((c) => html`<a class="btn btn-${c}" href="#/new?category=${c}"><span class="qa-icon">${raw(ICON[c])}</span>
            <span class="qa-label">${c === 'help' ? 'Need help' : CAT_LABEL[c]}</span><span class="qa-hint">${CAT_HINT[c]}</span></a>`)}
        </div>
      </section>
      <section class="grid grid-4 stats" aria-label="Node status">
        <div class="card stat"><span class="stat-icon" aria-hidden="true">${raw(ICON.relay)}</span><span class="stat-label">Relay process</span>
          <span class="stat-value"><span class="dot big-dot ${ls.cls}" aria-hidden="true"></span>${s ? (s.relay_process.state === 'running' ? 'Running' : 'Stopped') : 'Unknown'}</span>
          <span class="stat-note">${s && s.relay_process.heartbeat_age_s !== null ? `Heartbeat ${Math.round(s.relay_process.heartbeat_age_s)} s ago` : 'No heartbeat seen'}</span></div>
        <div class="card stat"><span class="stat-icon" aria-hidden="true">${raw(ICON.peers)}</span><span class="stat-label">Peers heard</span>
          <span class="stat-value">${s ? s.peers.heard_recently : '–'}</span>
          <span class="stat-note">${s ? `in the last ${Math.round(s.peers.recent_window_s / 60)} min · ${s.peers.heard_total} ever` : '—'}</span></div>
        <div class="card stat"><span class="stat-icon" aria-hidden="true">${raw(ICON.empty)}</span><span class="stat-label">Active reports</span>
          <span class="stat-value">${s ? s.reports.active : (rep ? rep.reports.length : '–')}</span>
          <span class="stat-note">${s ? CATS.map((c) => `${s.reports.by_category[c]} ${c}`).join(' · ') : '—'}</span></div>
        <div class="card stat"><span class="stat-icon" aria-hidden="true">${raw(ICON.shield)}</span><span class="stat-label">Peer ACKs</span>
          <span class="stat-value">${s ? s.deliveries.acknowledged : '–'}</span>
          <span class="stat-note">${s ? `${s.deliveries.in_flight} sending · ${s.deliveries.failed_retrying} retrying` : '—'}</span></div>
      </section>
      ${s && s.relay_process.state !== 'running' ? html`<div class="notice notice-info" role="note"><strong>Relay stopped.</strong>
        <span>New reports are saved on this device and sent once the relay runs:
        <code>python -m going_dark run --node-dir …</code></span></div>` : ''}
      <section class="card" aria-labelledby="h-recent">
        <div class="card-head"><h2 id="h-recent">Latest reports</h2><a class="btn btn-sm btn-ghost" href="#/feed">View all</a></div>
        ${recent.length ? html`<div class="report-list two-col">${recent.map((r) => reportCard(r, now))}</div>`
          : rep ? html`<div class="empty empty-inline">${emptyArt}<h3 class="empty-title">All quiet</h3>
              <p>No active reports on this node. New reports from this device or from nearby peers appear here.</p>
              <div class="empty-actions">${quickCreate()}</div></div>`
            : html`<p class="muted">Reports could not be loaded.</p>`}
      </section>`);
    $$('.hero-count').forEach((a) => a.addEventListener('click', () => { state.filter = a.dataset.cat; }));
  }

  async function viewFeed() {
    await loadReports();
    const rep = state.reports;
    if (!rep) {
      render(main, html`<div class="page-head"><h1>Reports</h1></div>${empty('The node could not be reached and no cached copy is saved in this browser. Check that the node is running and this device is on the same network.', '', 'Node unreachable')}`);
      return;
    }
    const now = state.reportsFromCache ? Date.now() / 1000 : rep.server_time;
    const counts = { all: rep.reports.length };
    CATS.forEach((c) => { counts[c] = rep.reports.filter((r) => r.category === c).length; });
    const list = rep.reports.filter((r) => state.filter === 'all' || r.category === state.filter);
    render(main, html`
      <div class="page-head"><div><h1>Reports</h1><p class="muted">Sorted by urgency (help first), then newest.</p></div>
        <a class="btn btn-help" href="#/new">${raw(ICON.plus)}New report</a></div>
      ${disclaimer()}
      ${cachedNotice()}
      <div class="chips" role="group" aria-label="Filter by category">
        ${['all', ...CATS].map((c) => html`<button type="button" class="chip" data-filter="${c}" aria-pressed="${state.filter === c}">${c === 'all' ? 'All' : CAT_LABEL[c]}<span class="count">${counts[c]}</span></button>`)}
      </div>
      ${list.length ? html`<div class="report-list two-col">${list.map((r) => reportCard(r, now))}</div>`
        : rep.reports.length
          ? empty(`There are no active ${CAT_LABEL[state.filter].toLowerCase()} reports right now.`, html`<button type="button" class="btn btn-sm" data-filter="all">Show all reports</button>`, 'Nothing in this category')
          : empty('Reports created here or received from nearby peers will appear here, sorted by urgency. Reports expire automatically.', quickCreate(), 'No active reports')}`);
    $$('[data-filter]').forEach((b) => b.addEventListener('click', () => { state.filter = b.dataset.filter; viewFeed(); }));
  }

  // ---------------- New report ----------------
  function loadDraft() {
    try { return JSON.parse(sessionStorage.getItem(DRAFT_KEY) || '{}'); } catch (_) { return {}; }
  }
  function saveDraft(d) { try { sessionStorage.setItem(DRAFT_KEY, JSON.stringify(d)); } catch (_) { /* ignore */ } }

  async function viewNew(params) {
    if (!state.status) await loadStatus();
    const limits = (state.status && state.status.limits) || { max_text_chars: 280 };
    const draft = { category: 'help', text: '', lat: '', lon: '', ttl: 86400, ...loadDraft() };
    if (params.get('category') && CATS.includes(params.get('category'))) draft.category = params.get('category');
    const ttls = [[3600, '1 hour'], [6 * 3600, '6 hours'], [86400, '24 hours'], [3 * 86400, '3 days'], [7 * 86400, '7 days']];
    render(main, html`
      <div class="page-head"><div><h1>New report</h1><p class="muted">Saved on this node first, then offered to every peer the relay hears.</p></div></div>
      ${disclaimer()}
      <form class="card" id="report-form" novalidate>
        <fieldset class="form-row">
          <legend class="label">What kind of report?</legend>
          <div class="segmented">
            ${CATS.map((c) => html`<input type="radio" name="category" id="cat-${c}" value="${c}" ${raw(draft.category === c ? 'checked' : '')}>
              <label for="cat-${c}">${raw(ICON[c])}${CAT_LABEL[c]}</label>`)}
          </div>
        </fieldset>
        <div class="form-row">
          <label for="text">Message</label>
          <textarea id="text" name="text" maxlength="${limits.max_text_chars + 50}" required
            aria-describedby="text-hint text-count text-error" placeholder="What is happening, how many people, what is needed?">${draft.text}</textarea>
          <div class="counter" id="text-count" aria-live="polite"></div>
          <p class="hint" id="text-hint">Keep it short and specific. Do not include anything you would not want strangers to read.</p>
          <p class="field-error" id="text-error" hidden></p>
        </div>
        <div class="form-row">
          <span class="label" id="loc-label">Location (optional)</span>
          <div class="inline" role="group" aria-labelledby="loc-label">
            <div><label class="visually-hidden" for="lat">Latitude</label>
              <input type="text" inputmode="decimal" id="lat" name="lat" placeholder="Latitude e.g. 51.50070" value="${draft.lat}" autocomplete="off"></div>
            <div><label class="visually-hidden" for="lon">Longitude</label>
              <input type="text" inputmode="decimal" id="lon" name="lon" placeholder="Longitude e.g. -0.12460" value="${draft.lon}" autocomplete="off"></div>
          </div>
          <div class="inline">
            <button type="button" class="btn btn-sm" id="use-gps">${raw(ICON.target)}Use this device's location</button>
            <button type="button" class="btn btn-sm" id="pick-map">Pick on offline map</button>
            <button type="button" class="btn btn-sm btn-ghost" id="clear-loc">Clear</button>
          </div>
          <p class="hint" id="loc-hint">Device location works without internet only if this device has GPS. Coordinates are shared with every node that receives the report.</p>
          <p class="field-error" id="loc-error" hidden></p>
        </div>
        <div class="form-row">
          <label for="ttl">Keep relaying for</label>
          <select id="ttl" name="ttl">${ttls.map(([v, l]) => html`<option value="${v}" ${raw(Number(draft.ttl) === v ? 'selected' : '')}>${l}</option>`)}</select>
          <p class="hint">After this the report expires and every node deletes it.</p>
        </div>
        <p class="field-error" id="form-error" role="alert" hidden></p>
        <button type="submit" class="btn btn-help btn-block" id="submit">Save and relay report</button>
      </form>`);

    const form = $('#report-form');
    const text = $('#text');
    const count = $('#text-count');
    const max = limits.max_text_chars;
    const collect = () => ({
      category: (form.querySelector('input[name="category"]:checked') || {}).value || 'help',
      text: text.value, lat: $('#lat').value.trim(), lon: $('#lon').value.trim(), ttl: Number($('#ttl').value),
    });
    const updateCount = () => {
      const n = Array.from(text.value.trim()).length;
      count.textContent = `${n} / ${max}`;
      count.classList.toggle('over', n > max);
    };
    updateCount();
    form.addEventListener('input', () => { updateCount(); saveDraft(collect()); });
    form.addEventListener('change', () => saveDraft(collect()));

    const locErr = $('#loc-error');
    const showLocErr = (msg) => { locErr.textContent = msg; locErr.hidden = !msg; };
    $('#clear-loc').addEventListener('click', () => { $('#lat').value = ''; $('#lon').value = ''; showLocErr(''); saveDraft(collect()); });
    $('#pick-map').addEventListener('click', () => { saveDraft(collect()); location.hash = '#/map?pick=1'; });
    $('#use-gps').addEventListener('click', () => {
      if (!('geolocation' in navigator)) { showLocErr('This browser does not offer device location.'); return; }
      const btn = $('#use-gps');
      btn.disabled = true;
      navigator.geolocation.getCurrentPosition((pos) => {
        btn.disabled = false;
        $('#lat').value = pos.coords.latitude.toFixed(5);
        $('#lon').value = pos.coords.longitude.toFixed(5);
        showLocErr(pos.coords.accuracy > 1000 ? `Low accuracy (±${Math.round(pos.coords.accuracy)} m). Check before sending.` : '');
        saveDraft(collect());
      }, (err) => {
        btn.disabled = false;
        showLocErr(err.code === 1 ? 'Location permission was denied. Enter coordinates or pick on the map.'
          : 'Location unavailable on this device right now. Enter coordinates or pick on the map.');
      }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
    });

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const d = collect();
      const fErr = $('#form-error');
      const tErr = $('#text-error');
      fErr.hidden = true; tErr.hidden = true; showLocErr('');
      text.removeAttribute('aria-invalid');
      const n = Array.from(d.text.trim()).length;
      if (!n || n > max) {
        tErr.textContent = n ? `Message is ${n} characters; the limit is ${max}.` : 'Write a short message.';
        tErr.hidden = false; text.setAttribute('aria-invalid', 'true'); text.focus();
        return;
      }
      const body = { category: d.category, text: d.text, ttl_seconds: d.ttl };
      if (d.lat || d.lon) {
        const lat = Number(d.lat); const lon = Number(d.lon);
        if (!d.lat || !d.lon || !Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
          showLocErr('Enter both latitude (−90 to 90) and longitude (−180 to 180), or clear the location.');
          return;
        }
        body.lat = lat; body.lon = lon;
      }
      const btn = $('#submit');
      btn.disabled = true; btn.textContent = 'Saving…';
      try {
        const { data } = await api('/api/reports', { body });
        sessionStorage.removeItem(DRAFT_KEY);
        toast('Report saved on this node. It is sent when the relay hears a peer.');
        location.hash = `#/report/${data.id}`;
      } catch (e) {
        fErr.textContent = e instanceof HttpError ? `Not saved: ${e.message}`
          : 'Not saved: the node could not be reached. Your text is kept in this tab; try again.';
        fErr.hidden = false;
        btn.disabled = false; btn.textContent = 'Save and relay report';
      }
    });
  }

  // ---------------- Report detail ----------------
  async function viewReport(id) {
    if (!state.status) loadStatus();
    let r;
    try {
      r = (await api(`/api/reports/${encodeURIComponent(id)}`)).data;
    } catch (e) {
      const cached = state.reports && state.reports.reports.find((x) => x.id === id);
      if (!cached) {
        render(main, empty(e instanceof HttpError ? e.message : 'The node could not be reached.', html`<a class="btn" href="#/feed">Back to reports</a>`));
        return;
      }
      r = cached;
    }
    const now = Date.now() / 1000;
    const label = state.status ? state.status.node.label : null;
    const statusBadge = { delivered: 'badge-ok', inflight: 'badge-warn', failed: 'badge-bad', received: 'badge-muted' };
    const statusText = { delivered: 'ACK received', inflight: 'Sending', failed: 'Failed, will retry', received: 'Received from this peer' };
    render(main, html`
      <div class="page-head"><div><a href="#/feed" class="small">← Reports</a><h1>${CAT_LABEL[r.category]}</h1></div></div>
      ${disclaimer()}
      <div class="grid grid-2">
        <section class="card cat-${r.category}" aria-labelledby="h-msg">
          <div class="report-top"><span class="badge badge-${r.category}">${CAT_LABEL[r.category]}</span>
            <span class="badge badge-unverified">Unverified</span>${deliverySummary(r)}</div>
          <h2 id="h-msg" class="visually-hidden">Message</h2>
          <p class="report-text">${r.text}</p>
          <dl class="kv">
            <dt>Origin node</dt><dd>${r.origin}${r.created_here ? ' (this node)' : ''}</dd>
            <dt>Created</dt><dd>${absTime(r.created_at)} (${ago(r.created_at, now)})</dd>
            <dt>Expires</dt><dd>${absTime(r.expires_at)} (${inFuture(r.expires_at, now)})</dd>
            <dt>Location</dt><dd>${r.lat !== null && r.lat !== undefined ? html`${fmtCoord(r.lat, r.lon)} · <a href="#/map?focus=${r.id}">Show on map</a>${r.category !== 'hazard' ? html` · <a href="#/map?route=${r.id}">Route here</a>` : ''}` : 'Not given'}</dd>
            <dt>Report ID</dt><dd class="mono">${r.id}</dd>
          </dl>
          <h3>Relay path</h3>
          ${hopTrail(r.hop_trail, label)}
          <p class="hint">Each node appends its label when it stores the report. Labels are self-chosen and not authenticated.</p>
        </section>
        <section class="card" aria-labelledby="h-qr">
          <h2 id="h-qr">Share by QR code</h2>
          <p class="muted small">For a device that cannot connect to the mesh: scan this, or paste the text below into its QR / Import page.</p>
          <div class="qr-frame"><div class="qr-box"><img src="/api/reports/${r.id}/qr.svg" alt="QR code containing this report" width="360" height="360"></div></div>
          <div class="payload" id="payload" tabindex="0" aria-label="Report payload text">Loading…</div>
          <div class="inline">
            <button type="button" class="btn btn-sm" id="copy-payload">Copy text</button>
            <a class="btn btn-sm" href="/api/reports/${r.id}/qr.svg" download="darklink-${r.id}.svg">Download QR</a>
          </div>
          <p class="hint">QR scanning with phone cameras has not been verified yet.</p>
        </section>
      </div>
      <section class="card" aria-labelledby="h-del">
        <h2 id="h-del">Delivery to peers</h2>
        ${r.deliveries && r.deliveries.length ? html`<div class="table-wrap"><table>
          <thead><tr><th scope="col">Peer</th><th scope="col">State</th><th scope="col">Attempts</th><th scope="col">Updated</th></tr></thead>
          <tbody>${r.deliveries.map((d) => html`<tr><td>${d.peer_label || 'unknown'} <span class="muted mono tiny">${shortHash(d.peer_hash)}</span></td>
            <td><span class="badge ${statusBadge[d.status] || 'badge-muted'}">${statusText[d.status] || d.status}</span></td>
            <td>${d.attempts}</td><td>${ago(d.updated_at, now)}</td></tr>`)}</tbody></table></div>`
          : html`<p class="muted">No peer has been offered this report yet. It is offered when the relay process hears a peer announce.</p>`}
        <p class="hint">“ACK received” means that peer signed an acknowledgement after storing the report. It does not mean anyone has read it or acted on it.</p>
      </section>`);
    try {
      const resp = await fetch(`/api/reports/${encodeURIComponent(r.id)}/payload`, { cache: 'no-store' });
      $('#payload').textContent = resp.ok ? await resp.text() : 'Payload unavailable.';
    } catch (_) {
      const { deliveries, origin, created_here, relay_hops, verified, ...wire } = r; // eslint-disable-line no-unused-vars
      $('#payload').textContent = JSON.stringify(wire);
    }
    $('#copy-payload').addEventListener('click', async () => {
      const txt = $('#payload').textContent;
      try { await navigator.clipboard.writeText(txt); toast('Report text copied.'); } catch (_) {
        const sel = window.getSelection(); const rng = document.createRange();
        rng.selectNodeContents($('#payload')); sel.removeAllRanges(); sel.addRange(rng);
        toast('Selected. Press ⌘C / Ctrl+C to copy.');
      }
    });
  }

  // ---------------- Offline map ----------------
  // Web-Mercator in "world units" (0..1). Nothing is fetched from the
  // internet: the map is a coordinate grid, the bundled OpenStreetMap vector
  // basemap (/static/map/uom-basemap.json, if present), and an optional image
  // basemap the operator placed in <node-dir>/map/.
  const merc = {
    x: (lon) => (lon + 180) / 360,
    y: (lat) => {
      const s = Math.sin(Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI / 180);
      return 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI);
    },
    lon: (x) => x * 360 - 180,
    lat: (y) => (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI,
  };
  const NS = 'http://www.w3.org/2000/svg';
  const svgEl = (tag, attrs = {}, text) => {
    const el = document.createElementNS(NS, tag);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const metersPerWorld = (lat) => 40075016.686 * Math.cos((lat * Math.PI) / 180);

  // Bundled vector basemap, decoded once into a few big SVG paths. Path
  // coordinates are world units relative to the map origin, times VK.
  const VK = 2 ** 30;
  const LAYER_ORDER = ['green', 'water', 'waterway', 'buildings', 'rail', 'road_service', 'road_path', 'road_minor', 'road_major'];
  const CLOSED = new Set(['green', 'water', 'buildings']);
  let vmapPromise = null;
  function loadVectorMap() {
    if (!vmapPromise) {
      vmapPromise = fetch('/static/map/uom-basemap.json', { cache: 'no-cache' })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => (d ? decodeVectorMap(d) : null))
        .catch(() => null);
    }
    return vmapPromise;
  }
  function decodeVectorMap(d) {
    const S = d.scale;
    const ox0 = Math.round(d.origin.lon * S); const oy0 = Math.round(d.origin.lat * S);
    const ox = merc.x(d.origin.lon); const oy = merc.y(d.origin.lat);
    const paths = {};
    for (const layer of LAYER_ORDER) {
      const geoms = d.layers[layer] || [];
      const parts = [];
      for (const g of geoms) {
        let x = ox0; let y = oy0; let s = '';
        for (let i = 0; i < g.length; i += 2) {
          x += g[i]; y += g[i + 1];
          const px = ((merc.x(x / S) - ox) * VK).toFixed(1);
          const py = ((merc.y(y / S) - oy) * VK).toFixed(1);
          s += (i ? 'L' : 'M') + px + ' ' + py;
        }
        parts.push(CLOSED.has(layer) ? `${s}Z` : s);
      }
      paths[layer] = parts.join('');
    }
    const labels = d.labels.map(([name, dy, dx, kind]) => ({
      name, kind, wx: merc.x((ox0 + dx) / S), wy: merc.y((oy0 + dy) / S),
    }));
    return { meta: d, paths, labels, ox, oy };
  }

  // Distinct marker per category (shape + glyph, not colour alone).
  function markerShape(category, x, y) {
    const g = svgEl('g');
    if (category === 'hazard') {
      g.appendChild(svgEl('path', { class: 'core', d: `M${x} ${y - 12}L${x + 11} ${y + 7}H${x - 11}Z` }));
      g.appendChild(svgEl('text', { class: 'glyph', x, y: y + 5 }, '!'));
    } else if (category === 'resource') {
      g.appendChild(svgEl('rect', { class: 'core', x: x - 9, y: y - 9, width: 18, height: 18, rx: 4 }));
      g.appendChild(svgEl('text', { class: 'glyph', x, y: y + 5 }, '+'));
    } else {
      g.appendChild(svgEl('circle', { class: 'core', cx: x, cy: y, r: 10 }));
      g.appendChild(svgEl('text', { class: 'glyph', x, y: y + 5 }, '!'));
    }
    return g;
  }
  const legendIcon = (c) => {
    const shape = c === 'hazard' ? '<path d="M7 1 13 12H1Z"/>' : c === 'resource' ? '<rect x="1.5" y="1.5" width="11" height="11" rx="2.5"/>' : '<circle cx="7" cy="7" r="6"/>';
    return raw(`<svg class="legend-icon pin-${c}" viewBox="0 0 14 14" aria-hidden="true">${shape}</svg>`);
  };

  async function viewMap(params) {
    const picking = params.get('pick') === '1';
    const focusId = params.get('focus');
    const routeId = params.get('route');
    const fromParam = params.get('from');
    let routeFrom = null;
    if (fromParam) {
      const [la, lo] = fromParam.split(',').map(Number);
      if (Number.isFinite(la) && Number.isFinite(lo)) routeFrom = [la, lo];
    }
    const routePicking = Boolean(routeId) && !routeFrom;
    const [, mapCfgResp, vmap] = await Promise.all([loadReports(), api('/api/map').catch(() => null), loadVectorMap()]);
    const cfg = mapCfgResp ? mapCfgResp.data : { basemap: null, problem: null };
    const reports = (state.reports ? state.reports.reports : []).filter((r) => r.lat !== null && r.lat !== undefined);
    const withoutLoc = state.reports ? state.reports.reports.length - reports.length : 0;
    const now = state.reports ? state.reports.server_time : Date.now() / 1000;
    const target = routeId ? reports.find((r) => r.id === routeId) : null;

    let plan = null; let planError = null;
    if (routeId && routeFrom) {
      try {
        plan = (await api(`/api/route?from=${routeFrom[0].toFixed(6)},${routeFrom[1].toFixed(6)}&to=${encodeURIComponent(routeId)}`)).data;
      } catch (e) {
        planError = e instanceof HttpError ? e.message : 'The node could not be reached.';
      }
    }

    const title = picking ? 'Pick a location' : routeId ? 'Route guidance' : 'Offline map';
    const sub = picking ? 'Tap or click the map to set the report location.'
      : routePicking ? 'Tap the map where you are starting from.'
        : `${reports.length} report${reports.length === 1 ? '' : 's'} with a location${withoutLoc ? ` · ${withoutLoc} without` : ''}.`;
    const attribution = [vmap ? vmap.meta.attribution : '', cfg.basemap && cfg.basemap.attribution ? cfg.basemap.attribution : '']
      .filter(Boolean).join(' · ');
    render(main, html`
      <div class="page-head"><div><h1>${title}</h1><p class="muted">${sub}</p></div>
        ${picking ? html`<a class="btn" href="#/new">Cancel</a>` : ''}
        ${routeId ? html`<a class="btn" href="#/map">Close route</a>` : ''}</div>
      ${cachedNotice()}
      ${routeId ? html`<div class="notice notice-bad" role="alert"><strong>Unverified route.</strong>
        <span>Reports and route safety are not verified. The map does not know about closures, crowds, fire or
        flooding unless someone reported them. Use your own judgement and follow emergency services.</span></div>` : ''}
      ${routePicking ? html`<div class="card route-pick"><p>Route to <strong>${target ? target.text : 'the selected report'}</strong>.
        Tap your starting point on the map, or:</p>
        <div class="inline"><button type="button" class="btn btn-sm" id="route-gps">${raw(ICON.target)}Use this device's location</button></div>
        <p class="field-error" id="route-gps-error" hidden></p></div>` : ''}
      ${vmap || cfg.basemap ? '' : html`<div class="notice notice-info" role="note"><strong>No basemap.</strong><span>
        ${cfg.problem ? `Basemap not loaded: ${cfg.problem}. ` : ''}Showing a latitude/longitude grid only; no map data is downloaded.
        To add an offline basemap, put an image and <code>basemap.json</code> (image, north, south, east, west) in <code>&lt;node-dir&gt;/map/</code>.</span></div>`}
      <div class="map-wrap" id="map-wrap">
        <svg class="map-svg ${picking || routePicking ? 'picking' : ''}" id="map-svg" role="application" aria-label="Offline map. Drag to pan, scroll or use the buttons to zoom, Tab to move between report markers."></svg>
        <div class="map-controls">
          <button type="button" class="btn" id="zoom-in" aria-label="Zoom in">${raw(ICON.plus)}</button>
          <button type="button" class="btn" id="zoom-out" aria-label="Zoom out">${raw(ICON.minus)}</button>
          <button type="button" class="btn" id="zoom-fit" aria-label="Fit all reports">${raw(ICON.target)}</button>
        </div>
        <div class="map-legend" aria-hidden="true">${CATS.map((c) => html`<span>${legendIcon(c)}${CAT_LABEL[c]}</span>`)}
          ${plan ? html`<span><span class="legend-line route-shortest"></span>Shortest</span><span><span class="legend-line route-avoid"></span>Avoids hazards</span>` : ''}</div>
        ${attribution ? html`<div class="map-attrib">${attribution}</div>` : ''}
      </div>
      ${routeId && !routePicking ? routePanel(plan, planError, target) : ''}
      <p class="hint">Positions are as reported by the sender and are not verified. Do not rely on this map for route safety.</p>
      <section class="card" id="map-detail" aria-live="polite" hidden></section>
      <section class="card" aria-labelledby="h-maplist"><h2 id="h-maplist">Reports on the map</h2>
        ${reports.length ? html`<div class="report-list two-col">${reports.map((r) => reportCard(r, now))}</div>`
          : html`<div class="empty empty-inline">${emptyArt}<h3 class="empty-title">No reports on the map</h3>
            <p>Reports with a location appear here as markers. Add a location when you create a report.</p>
            <div class="empty-actions">${quickCreate()}</div></div>`}
      </section>`);

    const wrap = $('#map-wrap');
    const svg = $('#map-svg');
    const view = { cx: 0.5, cy: 0.5, scale: 512 }; // scale: pixels per world unit
    let selected = focusId || routeId || null;
    const size = () => ({ w: wrap.clientWidth, h: wrap.clientHeight });
    const clampView = () => {
      const { w, h } = size();
      view.scale = Math.max(Math.min(w, h) * 0.9, Math.min(view.scale, 2 ** 28));
      const halfW = w / 2 / view.scale; const halfH = h / 2 / view.scale;
      view.cx = halfW >= 0.5 ? 0.5 : Math.max(halfW, Math.min(1 - halfW, view.cx));
      view.cy = halfH >= 0.5 ? 0.5 : Math.max(halfH, Math.min(1 - halfH, view.cy));
    };
    const toScreen = (wx, wy) => {
      const { w, h } = size();
      return [(wx - view.cx) * view.scale + w / 2, (wy - view.cy) * view.scale + h / 2];
    };
    const toWorld = (sx, sy) => {
      const { w, h } = size();
      return [(sx - w / 2) / view.scale + view.cx, (sy - h / 2) / view.scale + view.cy];
    };

    // Persistent layers: built once, only their transform changes on pan/zoom.
    let baseGroup = null;
    if (vmap) {
      baseGroup = svgEl('g', { class: 'vmap' });
      for (const layer of LAYER_ORDER) {
        if (vmap.paths[layer]) baseGroup.appendChild(svgEl('path', { class: `vm-${layer}`, d: vmap.paths[layer] }));
      }
    }
    let overlayGroup = null;
    if (plan && vmap) {
      overlayGroup = svgEl('g', { class: 'route-overlay' });
      const toLocal = (lat, lon) => `${((merc.x(lon) - vmap.ox) * VK).toFixed(1)} ${((merc.y(lat) - vmap.oy) * VK).toFixed(1)}`;
      const radiusLocal = (lat) => (plan.hazard_radius_m / metersPerWorld(lat)) * VK;
      reports.filter((r) => r.category === 'hazard').forEach((r) => {
        const [x, y] = toLocal(r.lat, r.lon).split(' ');
        overlayGroup.appendChild(svgEl('circle', { class: 'hazard-zone', cx: x, cy: y, r: radiusLocal(r.lat).toFixed(1) }));
      });
      [...plan.routes].reverse().forEach((rt) => {
        const d = rt.coords.map(([la, lo], i) => (i ? 'L' : 'M') + toLocal(la, lo)).join('');
        overlayGroup.appendChild(svgEl('path', { class: 'route-casing', d }));
        overlayGroup.appendChild(svgEl('path', { class: `route-line route-${rt.id === 'shortest' ? 'shortest' : 'avoid'}`, d }));
      });
    }
    const setLocalTransform = (g) => {
      const [tx, ty] = toScreen(vmap.ox, vmap.oy);
      g.setAttribute('transform', `translate(${tx.toFixed(2)} ${ty.toFixed(2)}) scale(${(view.scale / VK).toExponential(6)})`);
    };

    function fit() {
      const { w, h } = size();
      let pts = [];
      if (plan) {
        plan.routes.forEach((rt) => rt.coords.forEach(([la, lo]) => pts.push([merc.x(lo), merc.y(la)])));
      } else {
        pts = reports.map((r) => [merc.x(r.lon), merc.y(r.lat)]);
        if (vmap) {
          const b = vmap.meta.bounds;
          const inside = reports.filter((r) => r.lat >= b.south && r.lat <= b.north && r.lon >= b.west && r.lon <= b.east);
          pts = inside.length ? inside.map((r) => [merc.x(r.lon), merc.y(r.lat)])
            : [[merc.x(b.west), merc.y(b.north)], [merc.x(b.east), merc.y(b.south)]];
        }
        if (cfg.basemap) {
          const b = cfg.basemap;
          pts.push([merc.x(b.west), merc.y(b.north)], [merc.x(b.east), merc.y(b.south)]);
        }
      }
      if (!pts.length) { view.cx = 0.5; view.cy = 0.5; view.scale = Math.min(w, h); clampView(); return; }
      const xs = pts.map((p) => p[0]); const ys = pts.map((p) => p[1]);
      const minX = Math.min(...xs); const maxX = Math.max(...xs); const minY = Math.min(...ys); const maxY = Math.max(...ys);
      view.cx = (minX + maxX) / 2; view.cy = (minY + maxY) / 2;
      const span = Math.max(maxX - minX, maxY - minY, 0.00002); // at least ~500 m across
      view.scale = Math.min(w, h) * (plan ? 0.8 : 0.7) / span;
      clampView();
    }

    function gridStep(degPerPx) {
      const target = degPerPx * 110; // aim for ~110 px between lines
      const steps = [0.0001, 0.0002, 0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 45];
      return steps.find((s) => s >= target) || 45;
    }

    function drawLabels() {
      const g = svgEl('g', { class: 'vm-labels' });
      const pxPerM = view.scale / metersPerWorld(vmap.meta.origin.lat);
      if (pxPerM < 0.22) return g;
      const { w, h } = size();
      const boxes = [];
      for (const l of vmap.labels) {
        if (l.kind === 'buildings' && pxPerM < 0.6) continue;
        const [x, y] = toScreen(l.wx, l.wy);
        if (x < -50 || y < -20 || x > w + 50 || y > h + 20) continue;
        const half = Math.min(l.name.length, 32) * 3.3;
        const box = [x - half, y - 9, x + half, y + 5];
        if (boxes.some((b) => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])) continue;
        boxes.push(box);
        g.appendChild(svgEl('text', { x, y, class: `vm-label vm-label-${l.kind}` }, l.name.length > 32 ? `${l.name.slice(0, 31)}…` : l.name));
        if (boxes.length > 90) break;
      }
      return g;
    }

    function draw() {
      const { w, h } = size();
      svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
      svg.replaceChildren();
      if (baseGroup) { setLocalTransform(baseGroup); svg.appendChild(baseGroup); }
      if (cfg.basemap) {
        const b = cfg.basemap;
        const [x0, y0] = toScreen(merc.x(b.west), merc.y(b.north));
        const [x1, y1] = toScreen(merc.x(b.east), merc.y(b.south));
        svg.appendChild(svgEl('image', { href: b.url, x: x0, y: y0, width: x1 - x0, height: y1 - y0, preserveAspectRatio: 'none', opacity: '0.9' }));
      }
      // Lat/lon grid
      const g = svgEl('g', { class: vmap ? 'map-grid map-grid-faint' : 'map-grid' });
      const [wl, wt] = toWorld(0, 0); const [wr, wb] = toWorld(w, h);
      const lonL = Math.max(-180, merc.lon(wl)); const lonR = Math.min(180, merc.lon(wr));
      const latT = Math.min(85, merc.lat(Math.max(0, wt))); const latB = Math.max(-85, merc.lat(Math.min(1, wb)));
      const stepLon = gridStep((lonR - lonL) / w);
      const stepLat = gridStep(Math.max(1e-9, (latT - latB)) / h);
      const decimals = (s) => Math.max(0, -Math.floor(Math.log10(s)));
      for (let lon = Math.ceil(lonL / stepLon) * stepLon; lon <= lonR; lon += stepLon) {
        const [x] = toScreen(merc.x(lon), 0);
        g.appendChild(svgEl('line', { x1: x, y1: 0, x2: x, y2: h }));
        g.appendChild(svgEl('text', { x: x + 3, y: 12 }, `${lon.toFixed(decimals(stepLon))}°`));
      }
      for (let lat = Math.ceil(latB / stepLat) * stepLat; lat <= latT; lat += stepLat) {
        const [, y] = toScreen(0, merc.y(lat));
        g.appendChild(svgEl('line', { x1: 0, y1: y, x2: w, y2: y }));
        g.appendChild(svgEl('text', { x: 3, y: y - 3 }, `${lat.toFixed(decimals(stepLat))}°`));
      }
      // World edge
      const [ex0, ey0] = toScreen(0, 0); const [ex1, ey1] = toScreen(1, 1);
      g.appendChild(svgEl('rect', { x: ex0, y: ey0, width: ex1 - ex0, height: ey1 - ey0, fill: 'none', stroke: '#2a3550' }));
      svg.appendChild(g);
      if (overlayGroup) { setLocalTransform(overlayGroup); svg.appendChild(overlayGroup); }
      if (vmap) svg.appendChild(drawLabels());
      // Draft location while picking
      const draft = loadDraft();
      if (picking && draft.lat && draft.lon && Number.isFinite(Number(draft.lat))) {
        const [x, y] = toScreen(merc.x(Number(draft.lon)), merc.y(Number(draft.lat)));
        const pg = svgEl('g', { class: 'pin pin-me' });
        pg.appendChild(svgEl('circle', { class: 'halo', cx: x, cy: y, r: 16 }));
        pg.appendChild(svgEl('circle', { class: 'core', cx: x, cy: y, r: 7 }));
        svg.appendChild(pg);
      }
      // Route start
      if (routeFrom) {
        const [x, y] = toScreen(merc.x(routeFrom[1]), merc.y(routeFrom[0]));
        const pg = svgEl('g', { class: 'pin pin-me', 'aria-label': 'Route start' });
        pg.appendChild(svgEl('circle', { class: 'halo', cx: x, cy: y, r: 16 }));
        pg.appendChild(svgEl('circle', { class: 'core', cx: x, cy: y, r: 7 }));
        svg.appendChild(pg);
      }
      // Report markers (help drawn last so it is on top)
      const order = { resource: 0, hazard: 1, help: 2 };
      [...reports].sort((a, b) => order[a.category] - order[b.category]).forEach((r) => {
        const [x, y] = toScreen(merc.x(r.lon), merc.y(r.lat));
        if (x < -20 || y < -20 || x > w + 20 || y > h + 20) return;
        const pg = svgEl('g', { class: `pin pin-${r.category}${selected === r.id ? ' selected' : ''}`, tabindex: '0', role: 'button',
          'data-id': r.id, 'aria-label': `${CAT_LABEL[r.category]}: ${r.text.slice(0, 80)}` });
        pg.appendChild(svgEl('circle', { class: 'halo', cx: x, cy: y, r: 17 }));
        pg.appendChild(markerShape(r.category, x, y));
        svg.appendChild(pg);
      });
    }

    function showDetail(id) {
      selected = id;
      const r = reports.find((x) => x.id === id);
      const box = $('#map-detail');
      if (!r) { box.hidden = true; draw(); return; }
      box.hidden = false;
      const canRoute = vmap && r.category !== 'hazard';
      render(box, html`<div class="card-head"><h2>${CAT_LABEL[r.category]}</h2>
        <button type="button" class="btn btn-sm btn-ghost" id="close-detail" aria-label="Close">✕</button></div>
        ${reportCard(r, now)}
        ${canRoute ? html`<div class="inline"><a class="btn btn-sm btn-primary" href="#/map?route=${r.id}">Route here</a>
          <span class="hint">Offline walking route from a point you choose. Unverified.</span></div>` : ''}`);
      $('#close-detail').addEventListener('click', () => showDetail(null));
      draw();
    }

    function zoomAt(factor, sx, sy) {
      const [wx, wy] = toWorld(sx, sy);
      view.scale *= factor;
      clampView();
      const [nx, ny] = toWorld(sx, sy);
      view.cx += wx - nx; view.cy += wy - ny;
      clampView();
      draw();
    }

    const setRouteStart = (lat, lon) => {
      location.hash = `#/map?route=${encodeURIComponent(routeId)}&from=${lat.toFixed(5)},${lon.toFixed(5)}`;
    };

    // Pointer handling: drag to pan, pinch to zoom, tap to select / pick.
    const pointers = new Map();
    let moved = false; let pinchDist = 0;
    svg.addEventListener('pointerdown', (e) => {
      svg.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, [e.clientX, e.clientY]);
      moved = false;
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        pinchDist = Math.hypot(a[0] - b[0], a[1] - b[1]);
      }
    });
    svg.addEventListener('pointermove', (e) => {
      if (!pointers.has(e.pointerId)) return;
      const prev = pointers.get(e.pointerId);
      pointers.set(e.pointerId, [e.clientX, e.clientY]);
      if (pointers.size === 1) {
        const dx = e.clientX - prev[0]; const dy = e.clientY - prev[1];
        if (Math.abs(dx) + Math.abs(dy) > 0) {
          if (!moved && Math.hypot(dx, dy) < 3) return;
          moved = true; svg.classList.add('dragging');
          view.cx -= dx / view.scale; view.cy -= dy / view.scale; clampView(); draw();
        }
      } else if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        const dist = Math.hypot(a[0] - b[0], a[1] - b[1]);
        const rect = svg.getBoundingClientRect();
        if (pinchDist > 0) zoomAt(dist / pinchDist, (a[0] + b[0]) / 2 - rect.left, (a[1] + b[1]) / 2 - rect.top);
        pinchDist = dist; moved = true;
      }
    });
    const endPointer = (e) => {
      if (!pointers.has(e.pointerId)) return;
      pointers.delete(e.pointerId);
      svg.classList.remove('dragging');
      if (pointers.size > 0 || moved || e.type === 'pointercancel') return;
      const rect = svg.getBoundingClientRect();
      const [wx, wy] = toWorld(e.clientX - rect.left, e.clientY - rect.top);
      if (routePicking) {
        if (wx < 0 || wx > 1 || wy < 0 || wy > 1) return;
        setRouteStart(merc.lat(wy), merc.lon(wx));
        return;
      }
      const pin = e.target.closest && e.target.closest('.pin[data-id]');
      if (pin && !picking) { showDetail(pin.dataset.id); return; }
      if (picking) {
        if (wx < 0 || wx > 1 || wy < 0 || wy > 1) return;
        const d = loadDraft();
        d.lat = merc.lat(wy).toFixed(5); d.lon = merc.lon(wx).toFixed(5);
        saveDraft(d);
        toast(`Location set to ${d.lat}, ${d.lon}`);
        location.hash = '#/new';
      } else if (selected) {
        showDetail(null);
      }
    };
    svg.addEventListener('pointerup', endPointer);
    svg.addEventListener('pointercancel', endPointer);
    svg.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = svg.getBoundingClientRect();
      zoomAt(Math.exp(-e.deltaY * 0.002), e.clientX - rect.left, e.clientY - rect.top);
    }, { passive: false });
    svg.addEventListener('keydown', (e) => {
      const pin = e.target.closest && e.target.closest('.pin[data-id]');
      if (pin && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); showDetail(pin.dataset.id); }
    });
    $('#zoom-in').addEventListener('click', () => { const { w, h } = size(); zoomAt(2, w / 2, h / 2); });
    $('#zoom-out').addEventListener('click', () => { const { w, h } = size(); zoomAt(0.5, w / 2, h / 2); });
    $('#zoom-fit').addEventListener('click', () => { fit(); draw(); });
    const gpsBtn = $('#route-gps');
    if (gpsBtn) {
      gpsBtn.addEventListener('click', () => {
        const err = $('#route-gps-error');
        const fail = (m) => { err.textContent = m; err.hidden = false; gpsBtn.disabled = false; };
        if (!('geolocation' in navigator)) { fail('This browser does not offer device location here. Tap the map instead.'); return; }
        gpsBtn.disabled = true;
        navigator.geolocation.getCurrentPosition((pos) => setRouteStart(pos.coords.latitude, pos.coords.longitude),
          (e) => fail(e.code === 1 ? 'Location permission was denied. Tap the map instead.' : 'Location unavailable. Tap the map instead.'),
          { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
      });
    }

    fit();
    const focus = reports.find((r) => r.id === focusId);
    if (focus) {
      view.cx = merc.x(focus.lon); view.cy = merc.y(focus.lat);
      view.scale = Math.max(view.scale, 2 ** 18); clampView();
      showDetail(focus.id);
    } else {
      draw();
    }
    const ro = new ResizeObserver(() => { clampView(); draw(); });
    ro.observe(wrap);
    cleanup.push(() => ro.disconnect());
  }

  function routePanel(plan, error, target) {
    if (error) {
      return html`<section class="card" id="route-panel"><h2>Route</h2><p class="field-error">${error}</p>
        <a class="btn btn-sm" href="#/map?route=${target ? target.id : ''}">Choose another start</a></section>`;
    }
    if (!plan) return '';
    const dest = plan.destination;
    return html`<section class="card" id="route-panel" aria-labelledby="h-route">
      <div class="card-head"><h2 id="h-route">Route to ${CAT_LABEL[dest.category] || 'report'}</h2>
        <a class="btn btn-sm btn-ghost" href="#/map?route=${dest.id}">Change start</a></div>
      <p class="report-text">${dest.text}</p>
      <div class="route-list">${plan.routes.map((rt) => html`<div class="route-item route-item-${rt.id === 'shortest' ? 'shortest' : 'avoid'}">
        <div class="route-head"><span class="legend-line route-${rt.id === 'shortest' ? 'shortest' : 'avoid'}"></span>
          <strong>${rt.label}</strong><span class="muted">${(rt.length_m / 1000).toFixed(2)} km · about ${rt.walk_minutes} min walk</span></div>
        ${rt.near_hazards.length ? html`<p class="route-warn">Passes within ${plan.hazard_radius_m} m of ${rt.near_hazards.length} reported hazard${rt.near_hazards.length === 1 ? '' : 's'}:
          ${rt.near_hazards.map((n) => html`<span class="route-hz">“${n.text.slice(0, 90)}” (${n.distance_m} m)</span>`)}</p>`
          : html`<p class="route-ok">Stays at least ${plan.hazard_radius_m} m from all reported hazards.</p>`}
        ${rt.note ? html`<p class="hint">${rt.note}</p>` : ''}</div>`)}</div>
      ${plan.notes.map((n) => html`<p class="hint">${n}</p>`)}
      <ul class="route-warnings">${plan.warnings.map((w) => html`<li>${w}</li>`)}</ul>
      <p class="hint">Start snapped ${plan.start.snap_m} m and destination ${plan.destination.snap_m} m to the nearest mapped path.
        Map data: ${plan.map.attribution}${plan.map.osm_timestamp ? `, ${plan.map.osm_timestamp.slice(0, 10)}` : ''}.</p>
    </section>`;
  }

  // ---------------- Network ----------------
  async function viewNetwork() {
    await Promise.all([loadStatus(), loadReports()]);
    const s = state.status;
    if (!s) {
      render(main, html`<div class="page-head"><h1>Network</h1></div>${empty('The node web server could not be reached, so no network state is available.')}`);
      return;
    }
    const rp = s.relay_process;
    const peers = s.peers.list;
    // Per-peer delivery counts from real delivery rows.
    const perPeer = {};
    (state.reports ? state.reports.reports : []).forEach((r) => (r.deliveries || []).forEach((d) => {
      const p = perPeer[d.peer_hash] || (perPeer[d.peer_hash] = { delivered: 0, inflight: 0, failed: 0, received: 0 });
      if (d.status in p) p[d.status] += 1;
    }));
    const edgeClass = (p) => {
      const c = perPeer[p.hash] || {};
      if (c.inflight) return 'edge-inflight';
      if (c.failed) return 'edge-failed';
      if (c.delivered) return 'edge-delivered';
      if (c.received) return 'edge-received';
      return p.recent ? 'edge-recent' : '';
    };

    render(main, html`
      <div class="page-head"><div><h1>Network</h1>
        <p class="muted">What this node has actually seen. Configured interfaces are not proof of a working link.</p></div>
        <button type="button" class="btn btn-sm" id="refresh">Refresh</button></div>
      <div class="grid grid-2">
        <section class="card" aria-labelledby="h-proc"><h2 id="h-proc">Relay process</h2>
          <div class="status-hero"><span class="dot big-dot ${rp.state === 'running' ? 'dot-ok' : 'dot-warn'}" aria-hidden="true"></span>
            <strong>${rp.state === 'running' ? 'Running' : 'Not running'}</strong></div>
          <dl class="kv">
            <dt>Node label</dt><dd>${s.node.label}</dd>
            <dt>Heartbeat</dt><dd>${rp.heartbeat_age_s !== null ? `${Math.round(rp.heartbeat_age_s)} s ago` : 'never seen'}</dd>
            <dt>Started</dt><dd>${rp.started_at ? absTime(rp.started_at) : '—'}</dd>
            <dt>LXMF address</dt><dd class="mono">${rp.lxmf_address || '—'}</dd>
            <dt>Announce every</dt><dd>${rp.announce_interval ? `${rp.announce_interval} s` : '—'}</dd>
          </dl>
          ${rp.state !== 'running' ? html`<p class="hint">Start it in another terminal: <code>python -m going_dark run --node-dir &lt;dir&gt;</code></p>` : ''}
        </section>
        <section class="card" aria-labelledby="h-if"><h2 id="h-if">Configured interfaces</h2>
          ${s.interfaces.configured ? html`<dl class="kv">
            <dt>Listening on</dt><dd class="mono">${s.interfaces.listen.length ? s.interfaces.listen.join(', ') : 'none'}</dd>
            <dt>Connecting to</dt><dd class="mono">${s.interfaces.connect.length ? s.interfaces.connect.join(', ') : 'none'}</dd></dl>`
            : html`<p class="muted">No Reticulum config found in the node directory.</p>`}
          <p class="hint">Only explicit TCP interfaces are used. Physical device links (hotspot, LoRa) are not verified.</p>
          <h3>Deliveries (active reports)</h3>
          <dl class="kv"><dt>ACKed by a peer</dt><dd>${s.deliveries.acknowledged}</dd>
            <dt>Sending</dt><dd>${s.deliveries.in_flight}</dd>
            <dt>Failed, will retry</dt><dd>${s.deliveries.failed_retrying}</dd>
            <dt>Received from a peer</dt><dd>${s.deliveries.received_from_peer}</dd></dl>
        </section>
      </div>
      <section class="card" aria-labelledby="h-graph"><h2 id="h-graph">Peers heard</h2>
        ${peers.length ? html`<svg class="graph" id="graph" role="img" aria-label="This node and the ${peers.length} peers it has heard"></svg>
          <div class="graph-legend">
            <span><span class="swatch" data-color="ok"></span>ACK received</span>
            <span><span class="swatch" data-color="accent"></span>Heard recently / sending</span>
            <span><span class="swatch" data-color="bad"></span>Failed, retrying</span>
            <span><span class="swatch" data-color="muted"></span>Heard earlier</span></div>
          <div class="table-wrap"><table><thead><tr><th scope="col">Peer</th><th scope="col">Last heard</th><th scope="col">ACKed</th><th scope="col">Retrying</th><th scope="col">Hash</th></tr></thead>
            <tbody>${peers.map((p) => html`<tr><td><span class="dot ${p.recent ? 'dot-ok' : 'dot-unknown'}" aria-hidden="true"></span> ${p.label}</td>
              <td>${ago(p.last_seen, s.server_time)}${p.recent ? '' : ' (stale)'}</td>
              <td>${(perPeer[p.hash] || {}).delivered || 0}</td><td>${(perPeer[p.hash] || {}).failed || 0}</td>
              <td class="mono tiny">${shortHash(p.hash)}</td></tr>`)}</tbody></table></div>`
          : html`<p class="muted">No peer announce has been heard yet. Peers appear here when the relay process receives their LXMF announce.</p>`}
      </section>
      <section class="card" aria-labelledby="h-ver"><h2 id="h-ver">Verification status</h2>
        <ul class="verify-list">${s.verification.map((v) => html`<li><span>${v.item}</span>
          <span class="badge ${v.status === 'unit-tested' ? 'badge-ok' : v.status.includes('simulation') ? 'badge-sim' : 'badge-warn'}">${v.status}</span></li>`)}</ul>
      </section>`);
    $('#refresh').addEventListener('click', viewNetwork);
    $$('.swatch[data-color]').forEach((el) => {
      el.style.borderTopColor = { ok: 'var(--ok)', accent: 'var(--accent)', bad: 'var(--bad)', muted: '#34405a' }[el.dataset.color];
    });
    const graph = $('#graph');
    if (!graph) return;
    // Draw at the real container width so text stays legible on phones.
    const W = Math.max(300, Math.min(680, graph.clientWidth || 640)); const H = peers.length > 6 ? 420 : 340;
    const cx = W / 2; const cy = H / 2;
    const RX = W / 2 - 48; const RY = H / 2 - 52;
    graph.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const pos = peers.map((p, i) => {
      const a = -Math.PI / 2 + (2 * Math.PI * i) / peers.length;
      return [cx + RX * Math.cos(a), cy + RY * Math.sin(a)];
    });
    peers.forEach((p, i) => graph.appendChild(svgEl('line', { class: `edge ${edgeClass(p)}`, x1: cx, y1: cy, x2: pos[i][0], y2: pos[i][1] })));
    peers.forEach((p, i) => {
      const g = svgEl('g', { class: p.recent ? '' : 'node-stale' });
      g.appendChild(svgEl('circle', { class: 'node-circle', cx: pos[i][0], cy: pos[i][1], r: 22 }));
      g.appendChild(svgEl('text', { x: pos[i][0], y: pos[i][1] + 5 }, p.label.slice(0, 6)));
      g.appendChild(svgEl('text', { class: 'sub', x: pos[i][0], y: pos[i][1] + 38 }, ago(p.last_seen, s.server_time)));
      graph.appendChild(g);
    });
    graph.appendChild(svgEl('circle', { class: 'node-circle node-self', cx, cy, r: 28 }));
    graph.appendChild(svgEl('text', { x: cx, y: cy + 5 }, s.node.label.slice(0, 6)));
    graph.appendChild(svgEl('text', { class: 'sub', x: cx, y: cy + 46 }, 'this node'));
  }

  // ---------------- QR: share & import ----------------
  async function viewQr() {
    await loadReports();
    const reports = state.reports ? state.reports.reports : [];
    const hasDetector = 'BarcodeDetector' in window;
    const canCamera = hasDetector && navigator.mediaDevices && navigator.mediaDevices.getUserMedia;
    render(main, html`
      <div class="page-head"><div><h1>QR hand-off</h1>
        <p class="muted">Move a report between devices with no network at all: show its QR code, or paste its text.</p></div></div>
      ${disclaimer()}
      <ol class="steps" aria-label="How QR hand-off works">
        <li><span class="step-num">1</span><span><strong>Show</strong> a report's QR code on one device</span></li>
        <li><span class="step-num">2</span><span><strong>Scan</strong> it with the other device's camera</span></li>
        <li><span class="step-num">3</span><span><strong>Paste</strong> the text below. It is verified, then relayed</span></li>
      </ol>
      <div class="grid grid-2">
        <section class="card" aria-labelledby="h-import"><div class="card-head"><h2 id="h-import"><span class="h-icon" aria-hidden="true">${raw(ICON.paste)}</span>Import a report</h2></div>
          <form id="import-form" novalidate>
            <div class="form-row"><label for="payload-in">Report text (JSON)</label>
              <textarea id="payload-in" spellcheck="false" autocapitalize="off" placeholder='{"v":1,"id":"…","category":"help",…}'></textarea>
              <p class="hint">Paste the text shown under a report's QR code, or the text a QR scanner app gave you.</p></div>
            <div class="inline">
              <button type="submit" class="btn btn-primary">Import report</button>
              <label class="btn btn-sm" for="file-in">Open file…</label>
              <input type="file" id="file-in" class="visually-hidden" accept=".json,.txt,application/json,text/plain${hasDetector ? ',image/*' : ''}">
              ${canCamera ? html`<button type="button" class="btn btn-sm" id="scan-btn">Scan with camera</button>` : ''}
            </div>
            <p class="field-error" id="import-error" role="alert" hidden></p>
          </form>
          <video class="scanner" id="scanner" playsinline muted hidden></video>
          <p class="hint">${hasDetector ? 'This browser can read QR codes from the camera or an image file.'
            : 'This browser has no built-in QR reader (Safari on macOS usually does not). Use the phone camera or a scanner app, then paste the text here.'}
            Imported reports are validated exactly like reports from a peer, then relayed.</p>
        </section>
        <section class="card" aria-labelledby="h-share"><div class="card-head"><h2 id="h-share"><span class="h-icon" aria-hidden="true">${raw(ICON.qr)}</span>Share a report</h2></div>
          ${reports.length ? html`<div class="form-row"><label for="share-sel">Report</label>
            <select id="share-sel">${reports.map((r) => html`<option value="${r.id}">${CAT_LABEL[r.category]} · ${r.text.slice(0, 60)}</option>`)}</select></div>
            <div class="qr-frame"><div class="qr-box"><img id="share-img" alt="QR code for the selected report" width="360" height="360"></div></div>
            <p class="hint">Open the report for its full details and copyable text.</p>
            <a class="btn btn-sm" id="share-open" href="#">Open report</a>`
            : html`<div class="empty empty-inline">${emptyArt}<h3 class="empty-title">Nothing to share yet</h3>
              <p>Create a report, then show its QR code here so another device can import it without any network.</p>
              <div class="empty-actions">${quickCreate()}</div></div>`}
        </section>
      </div>`);

    const sel = $('#share-sel');
    const updateShare = () => {
      if (!sel) return;
      $('#share-img').src = `/api/reports/${sel.value}/qr.svg`;
      $('#share-open').href = `#/report/${sel.value}`;
    };
    if (sel) { sel.addEventListener('change', updateShare); updateShare(); }

    const err = $('#import-error');
    const showErr = (m) => { err.textContent = m; err.hidden = !m; };
    const submitPayload = async (payload) => {
      showErr('');
      if (!payload.trim()) { showErr('Paste the report text first.'); return; }
      try {
        const { status, data } = await api('/api/import', { body: { payload }, okStatuses: [422] });
        if (status === 422) {
          showErr(data.status === 'conflict' ? 'Rejected: a different report with the same ID is already stored.'
            : `Not imported (${data.status}): ${data.reason || 'invalid report'}`);
          return;
        }
        toast(data.status === 'duplicate' ? 'This node already had that report.' : 'Report imported. It will be relayed to peers.');
        if (data.report) location.hash = `#/report/${data.report.id}`;
      } catch (e) {
        showErr(e instanceof HttpError ? `Not imported: ${e.message}` : 'The node could not be reached.');
      }
    };
    $('#import-form').addEventListener('submit', (e) => { e.preventDefault(); submitPayload($('#payload-in').value); });

    const detect = async (source) => {
      const det = new window.BarcodeDetector({ formats: ['qr_code'] });
      const codes = await det.detect(source);
      return codes.length ? codes[0].rawValue : null;
    };
    $('#file-in').addEventListener('change', async (e) => {
      const f = e.target.files[0];
      if (!f) return;
      try {
        if (f.type.startsWith('image/') && hasDetector) {
          const text = await detect(await createImageBitmap(f));
          if (!text) { showErr('No QR code found in that image.'); return; }
          $('#payload-in').value = text;
        } else {
          if (f.size > 16 * 1024) { showErr('That file is too large to be a report.'); return; }
          $('#payload-in').value = await f.text();
        }
        submitPayload($('#payload-in').value);
      } catch (_) {
        showErr('Could not read that file.');
      }
    });

    const scanBtn = $('#scan-btn');
    if (scanBtn) {
      let stream = null; let timer = null;
      const stop = () => {
        clearInterval(timer); timer = null;
        if (stream) stream.getTracks().forEach((t) => t.stop());
        stream = null; $('#scanner').hidden = true; scanBtn.textContent = 'Scan with camera';
      };
      cleanup.push(stop);
      scanBtn.addEventListener('click', async () => {
        if (stream) { stop(); return; }
        try {
          stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
        } catch (_) { showErr('Camera not available or permission denied.'); return; }
        const video = $('#scanner');
        video.srcObject = stream; video.hidden = false; await video.play();
        scanBtn.textContent = 'Stop camera';
        timer = setInterval(async () => {
          try {
            const text = await detect(video);
            if (text) { stop(); $('#payload-in').value = text; submitPayload(text); }
          } catch (_) { /* frame not ready */ }
        }, 400);
      });
    }
  }

  // ------------------------------------------------------------------ //
  // Router
  // ------------------------------------------------------------------ //
  let cleanup = [];
  const ROUTES = { home: viewHome, feed: viewFeed, new: viewNew, map: viewMap, network: viewNetwork, qr: viewQr };

  async function route() {
    cleanup.forEach((fn) => { try { fn(); } catch (_) { /* ignore */ } });
    cleanup = [];
    const hash = location.hash.replace(/^#\/?/, '') || 'home';
    const [pathPart, query = ''] = hash.split('?');
    const [name, arg] = pathPart.split('/');
    const params = new URLSearchParams(query);
    const navName = name === 'report' ? 'feed' : name;
    $$('.nav-item').forEach((a) => {
      if (a.dataset.route === navName) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    try {
      if (name === 'report' && arg) await viewReport(arg);
      else if (ROUTES[name]) await ROUTES[name](params);
      else render(main, empty('Page not found.', html`<a class="btn" href="#/home">Home</a>`));
    } catch (e) {
      console.error(e); // eslint-disable-line no-console
      render(main, empty('Something went wrong showing this page.', html`<a class="btn" href="#/home">Home</a>`));
    }
    const h1 = $('h1', main);
    document.title = h1 ? `${h1.textContent} · DarkLink` : 'DarkLink';
    if (route.navigated) main.focus({ preventScroll: true });
    route.navigated = true;
    window.scrollTo(0, 0);
  }

  window.addEventListener('hashchange', route);
  window.addEventListener('online', loadStatus);
  window.addEventListener('offline', loadStatus);
  setInterval(() => { if (!document.hidden) loadStatus(); }, STATUS_POLL_MS);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) loadStatus(); });

  if ('serviceWorker' in navigator) {
    // Works on http://localhost / 127.0.0.1 and https only; silently skipped elsewhere.
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
  route();
})();
