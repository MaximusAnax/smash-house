/* Smash House Board.
   Reading: the boards are a JSON file on the static host; the page never asks the Mac mini
   for a board, so it works whether or not the mini is up.
   Writing: calls to the mini read a camera frame, submit or settle a game, and control
   an optional match broadcast. Each needs the house code. Games logged while the mini is unreachable
   wait on this phone and are sent later. No image is kept anywhere. */
(() => {
  const LOCAL = ["localhost", "127.0.0.1"].includes(location.hostname);
  const API = LOCAL ? "http://localhost:8642" : (document.body.dataset.api || "").replace(/\/$/, "");
  // The board file sits at an address with a long random part. That part is not in this
  // page or the repo: it arrives in the link people are sent (…/#k=KEY) and is then
  // remembered on the phone.
  // A copy of the page saved to the iPhone Home Screen keeps its own storage, apart from
  // Safari's, and opens at the address it was saved from. What iOS keeps of that address is
  // only certain for the path and the query string, so the Home Screen copy is saved from a
  // real address of the form …/?install=1&k=KEY&u=TAG (see renderInstall). The key
  // and the player's tag then arrive again every time it opens, whatever happened to its
  // storage. A key in the query string is sent to the site's host when the page loads; that
  // is accepted for the Home Screen copy, where nothing else is reliable.
  const KEY_RE = /#k=([A-Za-z0-9_-]{3,})(?:&u=([^&#\s]{1,60}))?/;
  // True when running from the Home Screen icon rather than in a browser tab.
  const STANDALONE = navigator.standalone === true || (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
  const query = new URLSearchParams(location.search);
  const hashKey = location.hash.match(new RegExp("^" + KEY_RE.source + "$"));
  const queryKey = /^[A-Za-z0-9_-]{3,}$/.test(query.get("k") || "") ? [null, query.get("k"), query.get("u") || ""] : null;
  const keyInLink = hashKey ? [null, hashKey[1], hashKey[2] ? decodeURIComponent(hashKey[2]) : ""] : queryKey;
  // In a browser tab, the install address shows the "Add to Home Screen" steps and must stay
  // in the address bar while they are followed. Anywhere else the key is taken out at once.
  let installMode = !!(queryKey && query.get("install") && !STANDALONE);
  if (keyInLink) {
    try {
      localStorage.setItem("smash.key", JSON.stringify(keyInLink[1]));
      if (keyInLink[2] && localStorage.getItem("smash.me") === null) localStorage.setItem("smash.me", JSON.stringify(keyInLink[2].slice(0, 20)));
    } catch (e) { /* private mode */ }
    if (!installMode) history.replaceState(null, "", location.pathname + "#/");
  }
  const KEY = (keyInLink && keyInLink[1]) || (() => { try { return JSON.parse(localStorage.getItem("smash.key")); } catch (e) { return null; } })() || (LOCAL ? "dev" : "");
  const TEMPLATE = LOCAL ? "http://localhost:8642/export/{key}/state.json" : (document.body.dataset.state || "");
  const STATE_URL = TEMPLATE && KEY ? TEMPLATE.replace("{key}", KEY) : "";
  const app = document.getElementById("app");
  const banner = document.getElementById("banner");
  const tabs = document.getElementById("tabs");
  const whoBtn = document.getElementById("who");

  const store = {
    get(k, d) { try { const v = localStorage.getItem("smash." + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("smash." + k, JSON.stringify(v)); return true; } catch (e) { return false; } },
    del(k) { localStorage.removeItem("smash." + k); },
  };

  let state = store.get("state", null);
  let stale = false;       // true when the board file could not be fetched and a saved copy is shown
  let badKey = false;      // true when the host says there is no board at this key
  let notice = "";
  let draft = null;        // the game being logged
  let lastResult = null;   // what the "done" screen shows
  let boardKind = "current";
  let boardPrev = false;
  let streamTimer = null;
  let streamBusy = false;
  const historyTabs = new Map();
  let camera = null;       // the live camera stream while scanning
  const pushWorker = "serviceWorker" in navigator && window.isSecureContext
    ? navigator.serviceWorker.register(new URL("./sw.js", location.href)).catch(() => null) : Promise.resolve(null);
  let alertTimer = null;
  let alertOffline = true;

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const enc = encodeURIComponent;
  const same = (a, b) => String(a || "").trim().toLowerCase() === String(b || "").trim().toLowerCase();
  const me = () => store.get("me", "");
  const when = (iso) => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const mmss = (s) => (s ? Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") : "");
  const stocksText = (n) => (n === 1 ? "1 stock left" : n + " stocks left");
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const dayOf = (iso) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const timeOf = (iso) => new Date(iso).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });

  // ---------- drawing helpers: icons, avatars, league emblems, progress ring ----------
  const ICONS = {
    play: '<path d="m8 5 11 7-11 7z"/>',
    crown: '<path d="M3 8l4.5 4L12 5l4.5 7L21 8l-2 11H5z"/>',
    trophy: '<path d="M8 4h8v5a4 4 0 0 1-8 0z"/><path d="M8 6H5a3 3 0 0 0 3 4M16 6h3a3 3 0 0 1-3 4M12 13v4M8 20h8"/>',
    camera: '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>',
    list: '<path d="M9 6h11M9 12h11M9 18h11M4.500 6h.01M4.500 12h.01M4.500 18h.01"/>',
    users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.500 20a6.500 6.500 0 0 1 13 0M16 4.600a3.500 3.500 0 0 1 0 6.800M18 14.500a6.500 6.500 0 0 1 3.500 5.500"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    chev: '<path d="M9 6l6 6-6 6"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    pencil: '<path d="M4 20l1-4L16 5l3 3L8 19z"/>',
    flame: '<path d="M12 3c1 4 5 5 5 10a5 5 0 0 1-10 0c0-2 1-3 2-4 0 2 1 3 2 3 0-3-1-5 1-9z"/>',
    shield: '<path d="M12 3l8 3v6c0 4.500-3.200 7.800-8 9-4.800-1.200-8-4.500-8-9V6z"/>',
    gem: '<path d="M6 4h12l4 6-10 11L2 10z"/><path d="M2 10h20M9 4l-2 6 5 11 5-11-2-6"/>',
    down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
    up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
    swords: '<path d="M5 4l10 10M19 4L9 14M6 17l3 3M18 17l-3 3M4 20l4-4M20 20l-4-4"/>',
    flag: '<path d="M5 21V4M5 4h11l-2 4 2 4H5"/>',
    alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17h.01"/>',
    check: '<path d="M5 12l5 5 9-10"/>',
    hourglass: '<path d="M7 3h10M7 21h10M8 3c0 5 8 5 8 9s-8 4-8 9M16 3c0 5-8 5-8 9s8 4 8 9"/>',
    star: '<path d="M12 3l2.700 5.600 6.100.900-4.400 4.300 1 6.100L12 17l-5.400 2.900 1-6.100-4.400-4.300 6.100-.900z"/>',
    link: '<path d="M10 14a4 4 0 0 0 5.700 0l3-3a4 4 0 0 0-5.700-5.700l-1 1M14 10a4 4 0 0 0-5.700 0l-3 3a4 4 0 0 0 5.700 5.700l1-1"/>',
  };
  const icon = (name, cls) => `<svg class="i ${cls || ""}" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;
  const LEAGUE_ICON = ["down", "shield", "flame", "gem", "crown"];   // worst to best
  const emblem = (league, cls) => `<span class="emblem l${league} ${cls || ""}">${icon(LEAGUE_ICON[league] || "shield")}</span>`;
  const leagueOf = (tag) => { const p = state ? state.players.find((q) => same(q.tag, tag)) : null; return p && p.placed ? p.league : null; };
  const avatar = (tag, cls) => {
    const lg = leagueOf(tag);
    return `<span class="av ${lg == null ? "" : "l" + lg} ${cls || ""}" aria-hidden="true">${esc(String(tag).trim().slice(0, 2))}</span>`;
  };
  const ring = (done, total, label) => {
    const c = 2 * Math.PI * 26, part = total ? Math.min(1, done / total) : 0;
    return `<span class="ring"><svg viewBox="0 0 64 64" aria-hidden="true"><circle class="trk" cx="32" cy="32" r="26"/>
      <circle class="bar" cx="32" cy="32" r="26" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${(c * (1 - part)).toFixed(1)}"/></svg><b class="num">${label}</b></span>`;
  };
  const emptyHtml = (ic, title, text) => `<div class="card empty"><div class="ic">${icon(ic)}</div><b>${title}</b>${text}</div>`;

  async function api(path, body) {
    let res;
    try {
      res = await fetch(API + path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-House-Code": store.get("code", "") },
        body: JSON.stringify(body),
      });
    } catch (e) {
      throw { status: 0, message: "The server cannot be reached." };
    }
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) store.del("code");
    if (!res.ok) throw Object.assign({ status: res.status, message: data.error || "Something went wrong." }, data);
    return data;
  }

  async function refresh() {
    try {
      const res = await fetch(STATE_URL, { cache: "no-store" });
      badKey = res.status === 404;
      if (!res.ok) throw new Error("bad status");
      const fresh = await res.json();
      fresh.broadcast = newestBroadcast(state?.broadcast, fresh.broadcast);
      state = fresh;
      stale = false;
      alertOffline = false;
      store.set("state", state);
      drawChallengeAlert();
    } catch (e) {
      stale = true;
      alertOffline = true;
    }
    drawChallengeAlert();
    await flushQueue();
  }

  // The board file is published a few seconds after a change and the host may serve a copy
  // up to about ten seconds old, so after a write the page looks again a little later.
  function catchUp() {
    setTimeout(async () => {
      await refresh();
      if (!draft && !/^#\/(log|game|me|done)/.test(location.hash)) route();
    }, 15000);
  }

  // ---------- rating and league preview (same rules as rating.py) ----------

  function findPlayer(tag) { return state ? state.players.find((p) => same(p.tag, tag)) : null; }
  function points(rw, rl, stocks) {
    const exp = 1 / (1 + Math.pow(10, (rl - rw) / 400));
    return Math.max(1, Math.floor(state.config.k * (1 - exp) * state.config.stock_bonus[stocks] + 0.5));
  }
  function nextLeague(current, r) {
    const floors = state.config.league_floors;
    const natural = floors.slice(1).filter((f) => r >= f).length;
    if (natural > current) return natural;
    while (current > 0 && r < floors[current] - state.config.demote_buffer) current -= 1;
    return current;
  }

  function stakesHtml(a, b) {
    const pa = findPlayer(a), pb = findPlayer(b);
    if (state.launch && state.launch.active) {
      return `<div class="note">Placement game. No points move until everyone has played everyone twice; then all ratings are worked out together.</div>`;
    }
    if (!pa || !pb || !pa.placed || !pb.placed) {
      const who = [[a, pa], [b, pb]].filter(([, p]) => !p || !p.placed).map(([t]) => esc(t)).join(" and ");
      return `<div class="note">${who} ${!pa || !pb || (!pa.placed && !pb.placed) ? "are" : "is"} still in placement, so the points for this game stay hidden. It still counts.</div>`;
    }
    const hints = [];
    const side = (w, l) => {
      const lo = points(w.rating, l.rating, 1), hi = points(w.rating, l.rating, 3);
      const names = state.config.leagues;
      if (nextLeague(w.league, w.rating + lo) > w.league) hints.push(`A win promotes ${esc(w.tag)} to ${esc(names[nextLeague(w.league, w.rating + lo)])}.`);
      else if (nextLeague(w.league, w.rating + hi) > w.league) hints.push(`A 3-stock win promotes ${esc(w.tag)} to ${esc(names[nextLeague(w.league, w.rating + hi)])}.`);
      if (nextLeague(l.league, l.rating - lo) < l.league) hints.push(`A loss drops ${esc(l.tag)} to ${esc(names[nextLeague(l.league, l.rating - lo)])}.`);
      return `<div class="row"><span>If <b>${esc(w.tag)}</b> wins</span><b class="num up">+${lo} to +${hi}</b></div>`;
    };
    const lines = side(pa, pb) + side(pb, pa);
    return `<div class="card stakes">${lines}
      ${hints.map((h) => `<p class="hint">${icon("star")}<span>${h}</span></p>`).join("")}
      <p class="muted small">The loser drops by the same amount. The higher number is for a 3-stock.</p></div>`;
  }

  // ---------- games waiting on this phone ----------

  async function flushQueue() {
    if (!API || !store.get("code", "")) return;
    let queue = store.get("queue", []);
    while (queue.length) {
      try {
        await api("/games", queue[0]);
      } catch (e) {
        if (e.status === 0 || e.status === 401 || e.status === 429) break;
        if (e.code === "possible_duplicate") {
          notice = `A saved game (${queue[0].p1} vs ${queue[0].p2}) looks like one already logged, so it was not sent. Log it again if it was a different game.`;
        } else {
          notice = `A saved game (${queue[0].p1} vs ${queue[0].p2}) was not accepted: ${e.message}`;
        }
      }
      queue = queue.slice(1);
      store.set("queue", queue);
    }
  }

  // ---------- chrome ----------

  function chrome(tab) {
    document.title = "Smash House Board";
    document.body.classList.toggle("stream-page", tab === "stream");
    document.querySelector(".alerts-link").hidden = false;
    drawChallengeAlert();
    clearTimeout(streamTimer);
    stopCamera();
    const queued = store.get("queue", []).length;
    const parts = [];
    if (stale && state) parts.push(`The board could not be refreshed. This is how it stood on ${when(state.generated_at)}.`);
    if (queued) parts.push(`${plural(queued, "game")} saved on this phone, waiting to send.`);
    if (notice) parts.push(notice);
    banner.hidden = !parts.length;
    banner.textContent = parts.join(" ");
    tabs.hidden = false;
    tabs.querySelectorAll("a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
    whoBtn.hidden = false;
    whoBtn.className = "who" + (me() ? "" : " empty");
    whoBtn.innerHTML = me() ? `${avatar(me())}<span class="t">${esc(me())}</span>` : "Who are you?";
  }
  whoBtn.addEventListener("click", () => { location.hash = "#/me"; });
  // Tapping the name at the top fetches the boards again: a Home Screen app has no reload button.
  document.querySelector(".brand").addEventListener("click", () => { if (/^#\/?$/.test(location.hash || "#/")) start(); });

  // Logging and disputes need the house code; reading the boards does not.
  function needCode(msg) {
    if (store.get("code", "")) return false;
    chrome("");
    app.innerHTML = `<h1>House code</h1>
      <p class="lede">Needed to log a result, control a broadcast, or enable push alerts. Ask anyone who plays at the house.</p>
      <form id="gate"><label for="code">Code</label>
      <input id="code" type="password" autocomplete="off" required />
      <p class="error" role="alert">${esc(msg || "")}</p>
      <button class="btn go" type="submit">Continue</button></form>`;
    document.getElementById("gate").addEventListener("submit", (ev) => {
      ev.preventDefault();
      store.set("code", document.getElementById("code").value.trim());
      route();
    });
    return true;
  }

  // ---------- board ----------

  function podiumHtml(rows) {
    const slot = (r, cls) => (r ? `<a class="${cls}" href="#/p/${enc(r.tag)}">
        <span class="av ${leagueOf(r.tag) == null ? "" : "l" + leagueOf(r.tag)}">${cls === "p1" ? icon("crown", "crown") : ""}${esc(r.tag.trim().slice(0, 2))}</span>
        <span class="who-name">${esc(r.tag)}</span><span class="who-score num">${r.rating}</span>
        <span class="step">${r.rank}</span></a>` : `<span></span>`);
    return `<div class="card podium" aria-label="Top three">${slot(rows[1], "p2")}${slot(rows[0], "p1")}${slot(rows[2], "p3")}</div>`;
  }

  function rankRow(r, period) {
    const lg = leagueOf(r.tag);
    const sub = period ? `<span class="num">${r.wins}-${r.losses}</span>`
      : `${lg == null ? "" : emblem(lg, "sm")}${esc(r.label)} · <span class="num">${r.wins}-${r.losses}</span>`;
    const gain = period && r.gain ? `<small class="${r.gain > 0 ? "up" : "down"}">${r.gain > 0 ? "▲" : "▼"} ${Math.abs(r.gain)} overall</small>` : "";
    return `<li class="${same(r.tag, me()) ? "me" : ""}"><a href="#/p/${enc(r.tag)}">
      <span class="rank num">${r.rank}</span>${avatar(r.tag)}
      <span class="body"><span class="t">${esc(r.tag)}</span><span class="s">${sub}</span></span>
      <span class="end num">${r.rating}${gain}</span></a></li>`;
  }

  function boardRows(b, period) {
    if (!b.ranked.length) {
      return emptyHtml("trophy", period ? "Nobody on this board yet" : "Nobody is placed yet",
        period ? `It takes ${b.min_games} games in this period to appear.` : "Rankings appear once placement is finished.");
    }
    const rows = b.ranked.slice(0, 10);
    // Top three stand on the podium; the list carries on from fourth. With fewer than three, everyone is in the list.
    const showPodium = rows.length >= 3;
    const rest = showPodium ? rows.slice(3) : rows;
    const mine = showPodium && rows.slice(0, 3).find((r) => same(r.tag, me()));
    return `${showPodium ? podiumHtml(rows) : ""}
      ${mine ? `<ol class="card list">${rankRow(mine, period)}</ol>` : ""}
      ${rest.length ? `<ol class="card list" style="margin-top:10px">${rest.map((r) => rankRow(r, period)).join("")}</ol>` : ""}`;
  }

  function leaguesHtml() {
    const names = state.config.leagues, floors = state.config.league_floors;
    const mine = leagueOf(me());
    const rows = names.map((name, i) => {
      const lo = floors[i], hi = floors[i + 1];
      const range = lo == null ? `Under ${hi}` : hi == null ? `${lo}+` : `${lo}–${hi - 1}`;
      const count = state.players.filter((q) => q.placed && q.league === i).length;
      return `<li class="${mine === i ? "here" : ""}"><div>${emblem(i)}<span class="name">${esc(name)}</span>
        <span class="range num">${range}</span>${mine === i ? `<span class="you">You</span>` : `<span class="muted small num">${count || ""}</span>`}</div></li>`;
    }).reverse();
    return `<h2>Leagues <span class="count">3 ranks in each, 3 is best</span></h2><ol class="card list levels">${rows.join("")}</ol>`;
  }

  function awardsHtml(a) {
    if (!a) return "";
    const card = (ic, k, v, d) => `<div class="card award"><span class="ic">${icon(ic)}</span><div><p class="k">${k}</p><div class="v">${v}</div><div class="muted small">${d}</div></div></div>`;
    const cards = [];
    if (a.most_improved) cards.push(card("up", "Most improved", esc(a.most_improved.tag), `+${a.most_improved.value} rating`));
    if (a.most_wins) cards.push(card("trophy", "Most wins", esc(a.most_wins.tag), plural(a.most_wins.value, "win")));
    if (a.most_stocks) cards.push(card("shield", "Most stocks kept", esc(a.most_stocks.tag), plural(a.most_stocks.value, "stock")));
    if (a.biggest_upset) cards.push(card("flame", "Biggest upset", esc(a.biggest_upset.tag), `over ${esc(a.biggest_upset.over)}, +${a.biggest_upset.value}`));
    return cards.length ? `<h2>Awards</h2><div style="display:grid;gap:10px">${cards.join("")}</div>` : "";
  }

  function placementText(p) {
    const pl = p.placement;
    return `${pl.games} of ${pl.need_games} games, ${pl.opponents} of ${pl.need_opponents} opponents`;
  }

  // `mine` rows are the reader's own matchups: they show the opponent.
  function pairRow(r, mine) {
    return `<li><a href="#/vs/${enc(r.a)}/${enc(r.b)}">${avatar(mine ? r.b : r.a)}
      <span class="body"><span class="t">${mine ? "vs " + esc(r.b) : esc(r.a) + " vs " + esc(r.b)}</span><span class="s">${plural(r.left, "game")} left</span></span>
      ${icon("chev", "chev")}</a></li>`;
  }

  function placementHtml() {
    const L = state.launch;
    if (L && L.active) {
      const mine = me() ? L.remaining.filter((r) => same(r.a, me()) || same(r.b, me())) : [];
      const others = L.remaining.filter((r) => !mine.includes(r));
      const myLeft = mine.reduce((t, r) => t + r.left, 0);
      return `<h2>Placement in progress</h2>
        <div class="card progress">${ring(L.done, L.total, Math.round((100 * L.done) / (L.total || 1)) + "%")}
          <div><div class="t"><span class="num">${L.done}</span> of <span class="num">${L.total}</span> games played</div>
          <div class="s">Everyone plays everyone twice. Ratings and leagues stay hidden, then all appear together.</div></div></div>
        ${me() ? `<h2>Your games left <span class="count num">${myLeft}</span></h2>
          ${mine.length ? `<ul class="card list">${mine.map((r) => pairRow(same(r.a, me()) ? r : { a: r.b, b: r.a, left: r.left }, true)).join("")}</ul>`
            : `<div class="note">You have played all your placement games.</div>`}` : ""}
        ${others.length ? `<h2>${me() ? "Everyone else" : "Games left"} <span class="count num">${others.reduce((t, r) => t + r.left, 0)}</span></h2>
          <ul class="card list">${others.map((r) => pairRow(r)).join("")}</ul>` : ""}`;
    }
    const waiting = state.players.filter((p) => !p.placed && p.games);
    if (!waiting.length) return "";
    return `<h2>In placement <span class="count">10 games, 5 opponents</span></h2><ul class="card list">${waiting.map((p) => `<li><a href="#/p/${enc(p.tag)}">
      ${avatar(p.tag)}<span class="body"><span class="t">${esc(p.tag)}</span><span class="s">${placementText(p)}</span></span>
      <span class="end num">${p.wins}-${p.losses}</span></a></li>`).join("")}</ul>`;
  }

  function renderBoard() {
    chrome("board");
    const period = boardKind === "week" || boardKind === "month";
    const b = state.boards[period && boardPrev ? "last_" + boardKind : boardKind];
    const names = { current: "Now", week: "Week", month: "Month", alltime: "All time" };
    const explain = {
      current: `Ongoing rating, for placed players with a game in the last ${state.config.active_days} days.`,
      week: "Everyone starts level each week. Only this week's games count.",
      month: "Everyone starts level each month. Only this month's games count.",
      alltime: "Ongoing rating from every game since placement.",
    }[boardKind];
    app.innerHTML = `${state.config.stream_controls || state.broadcast ? '<p><a class="btn" href="#/stream">House stream</a></p>' : ""}
      ${installCardHtml()}
      <div class="seg" role="group" aria-label="Board">${Object.keys(names).map((k) =>
        `<button type="button" data-kind="${k}" aria-pressed="${k === boardKind}">${names[k]}</button>`).join("")}</div>
      ${state.launch && state.launch.active && !period ? "" : `<div class="sub"><strong>${esc(b.label)}</strong>
        ${period ? `<button class="link" type="button" id="prev">${boardPrev ? "Show current" : "Show previous"}</button>` : ""}</div>
      <p class="muted small" style="margin-bottom:12px">${explain}</p>`}
      ${state.launch && state.launch.active && !period ? "" : boardRows(b, period)}
      ${period && b.short.length ? `<h2>Still qualifying</h2><ul class="card list">${b.short.map((r) =>
        `<li><a href="#/p/${enc(r.tag)}">${avatar(r.tag)}<span class="body"><span class="t">${esc(r.tag)}</span>
         <span class="s">${plural(r.needs, "more game")} to appear</span></span><span class="end num">${r.wins}-${r.losses}</span></a></li>`).join("")}</ul>` : ""}
      ${period ? awardsHtml(b.awards) : placementHtml() + leaguesHtml()}`;
    app.querySelectorAll("[data-kind]").forEach((btn) => btn.addEventListener("click", () => {
      boardKind = btn.dataset.kind; boardPrev = false; renderBoard();
    }));
    const prev = document.getElementById("prev");
    if (prev) prev.addEventListener("click", () => { boardPrev = !boardPrev; renderBoard(); });
  }

  function youtubeIdFromLink(value) {
    try {
      const url = new URL(value);
      if (url.protocol !== "https:") return null;
      let id = null;
      if (url.hostname === "youtu.be") id = url.pathname.slice(1);
      else if (["youtube.com", "www.youtube.com", "m.youtube.com"].includes(url.hostname)) {
        if (url.pathname === "/watch") id = url.searchParams.get("v");
        else id = url.pathname.match(/^\/live\/([A-Za-z0-9_-]{11})\/?$/)?.[1];
      }
      return /^[A-Za-z0-9_-]{11}$/.test(id || "") ? id : null;
    } catch { return null; }
  }

  const challengeActive = () => state.broadcast && !["ended", "cancelled"].includes(state.broadcast.status);

  // Published state can lag behind a direct response from the mini. Never turn a live
  // match back into 'starting', or replace a new challenge with an older published one.
  function newestBroadcast(previous, next) {
    if (!previous) return next || null;
    if (next?.revision !== undefined) {
      return Number(next.revision) >= Number(previous.revision ?? previous.changed_at ?? 0) ? next : previous;
    }
    if (!next || Number(previous.created_at) > Number(next.created_at)) return previous;
    if (previous.id === next.id && Number(previous.changed_at || 0) > Number(next.changed_at || 0)) return previous;
    return next;
  }

  function setBroadcast(match) {
    state.broadcast = newestBroadcast(state.broadcast, match);
    alertOffline = false;
    store.set("state", state);
    drawChallengeAlert();
  }

  function drawChallengeAlert() {
    const box = document.getElementById("challenge-alert");
    const match = state?.broadcast;
    const active = match && (match.mode === "manual" ? match.status === "live" : ["creating", "starting", "waiting", "live"].includes(match.status));
    box.hidden = !active;
    const signature = active ? match.id + ":" + match.status + ":" + match.p1 + ":" + match.p2 + ":" + alertOffline : "";
    if (box.dataset.match === signature) return;
    box.dataset.match = signature;
    box.innerHTML = active ? `<a href="#/stream"><span class="pill ${match.status === "live" && !alertOffline ? "live-pill" : ""}">${alertOffline ? "Last known match" : match.status === "live" ? "Live now" : "Challenge starting"}</span>
      <span>${match.mode === "manual" ? "House stream is live" : esc(match.p1) + " vs. " + esc(match.p2)}</span><b>Watch ${icon("chev")}</b></a>` : "";
  }

  async function pollChallengeAlerts() {
    clearTimeout(alertTimer);
    try {
      if (!STATE_URL || !state || document.visibilityState !== "visible" || location.hash.startsWith("#/stream")) return;
      const response = await fetch(STATE_URL, { cache: "no-store" });
      if (!response.ok) throw new Error("Could not refresh challenge status");
      const fresh = await response.json();
      setBroadcast(fresh.broadcast);
    } catch { alertOffline = true; drawChallengeAlert(); }
    finally { alertTimer = setTimeout(pollChallengeAlerts, 10000); }
  }

  async function renderNotifications() {
    chrome("me");
    const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const supported = "PushManager" in window && "Notification" in window && "serviceWorker" in navigator && window.isSecureContext;
    const needsInstall = ios && !STANDALONE;
    const configured = !!state.config.push?.enabled;
    app.innerHTML = `<h1>Challenge alerts</h1><p class="lede">Know when a challenge starts, when the fight goes live, and when a manual house stream is live.</p>
      <div class="card notification-card"><h2>In the website</h2><p>When a match is starting or live, a Watch banner appears on every page. No permission needed.</p></div>
      <div class="card notification-card"><h2>On this device</h2><p>Get push alerts even when Smash House is closed. Tap an alert to open House stream.</p>
      ${needsInstall ? '<p>Add Smash House to your Home Screen, open it from that icon, then enable alerts here.</p><a class="btn" href="#/install">Add to Home Screen</a>' : ""}
      ${!supported && !needsInstall ? '<p>This browser does not support push alerts. In-app alerts still work.</p>' : ""}
      ${!configured ? '<p>House push alerts are not available yet. In-app alerts still work.</p>' : ""}
      <p id="push-status" role="status">${supported && !needsInstall ? "Checking this device…" : ""}</p>
      <p class="error" id="push-error" role="alert"></p>
      <button class="btn" id="push-enable" ${!supported || needsInstall || !configured ? "hidden" : ""} disabled>Enable push alerts</button>
      <button class="btn quiet" id="push-disable" hidden>Turn off push alerts</button></div>
      <p class="muted small">Alerts are optional, apply to this device, and cover house challenges and manual streams going live. Your phone's notification and Focus settings control how they appear.</p>`;
    if (!supported || needsInstall) return;
    const registration = await pushWorker;
    if (location.hash !== "#/notifications") return;
    const status = document.getElementById("push-status");
    const enable = document.getElementById("push-enable"), disable = document.getElementById("push-disable");
    if (!registration) { status.textContent = "Could not prepare notifications. Reload and try again."; return; }
    // Registration must be active before the user taps Enable (Safari requires a user gesture).
    let subscription;
    try {
      await navigator.serviceWorker.ready;
      subscription = await registration.pushManager.getSubscription();
    } catch {
      if (status.isConnected) status.textContent = "Could not check notifications. Check this browser's settings and reload.";
      return;
    }
    if (!status.isConnected) return;
    status.textContent = subscription && store.get("push-enabled", false) ? "Push alerts are enabled on this device."
      : Notification.permission === "denied" ? "Notifications are blocked. Allow them in your browser or device settings, then return here." : "Push alerts are off on this device.";
    enable.hidden = !configured || (subscription && store.get("push-enabled", false));
    enable.disabled = Notification.permission === "denied";
    disable.hidden = !subscription;
    enable.onclick = async () => {
      if (needCode()) return;
      enable.disabled = true;
      try {
        // subscribe() requests permission directly from this button's user gesture.
        const key = Uint8Array.from(atob(state.config.push.public_key.replace(/-/g, "+").replace(/_/g, "/") + "="), (c) => c.charCodeAt(0));
        subscription = subscription || await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
        await api("/notifications", { action: "subscribe", subscription: subscription.toJSON() });
        store.set("push-enabled", true);
        if (location.hash === "#/notifications") renderNotifications();
      } catch (error) {
        if (status.isConnected) document.getElementById("push-error").textContent = error.message || "Could not enable alerts. Check this device's notification settings and try again.";
        enable.disabled = false;
      }
    };
    disable.onclick = async () => {
      disable.disabled = true;
      const saved = subscription.toJSON();
      try {
        await subscription.unsubscribe();
        store.del("push-enabled");
        // Browser unsubscribe takes effect even if the mini cannot currently be reached.
        await api("/notifications", { action: "unsubscribe", subscription: saved }).catch(() => {});
        if (location.hash === "#/notifications") renderNotifications();
      } catch {
        if (status.isConnected) document.getElementById("push-error").textContent = "Could not turn alerts off. Try again or use this device's notification settings.";
        disable.disabled = false;
      }
    };
  }

  function renderChallenge() {
    if (!me()) { location.hash = "#/me"; return; }
    if (needCode()) return;
    chrome("players");
    if (challengeActive() && state.broadcast.mode !== "manual") {
      app.innerHTML = `<h1>Challenge</h1><p>${esc(state.broadcast.p1)} and ${esc(state.broadcast.p2)} have the current match.</p>
        <a class="btn go" href="#/stream">Open House stream</a>`;
      return;
    }
    const joinsHouseStream = state.broadcast?.mode === "manual" && state.broadcast.status === "live";
    const streamStarting = challengeActive() && state.broadcast?.mode === "manual" && !joinsHouseStream;
    const opponents = state.players.filter((player) => !same(player.tag, me()));
    const pending = store.get("challenge-request", null);
    app.innerHTML = `<h1>Challenge</h1><p class="lede">Who are you playing, ${esc(me())}?</p>
      <form id="challenge-form">
        <label for="opponent">Choose a player</label>
        <select id="opponent" required><option value="">Choose a player</option>${opponents.map((player) =>
          `<option value="${esc(player.tag)}" ${pending && same(pending.p2, player.tag) ? "selected" : ""}>${esc(player.tag)}</option>`).join("")}</select>
        <p>${joinsHouseStream ? "This challenge joins the house stream without interrupting it. The house stream cannot be ended until the challenge finishes or is cancelled." : streamStarting ? "Wait for the house stream to show Live before starting a challenge." : "This challenge starts its own match stream. If the result is not read automatically, use Finish manually to save the replay and review the result."} Start your fight once the page shows Live, then leave both players' stats visible at the end.</p>
        ${!state.config.stream_controls ? '<p class="note">The Mac mini needs its YouTube and results-reader setup before challenges can go live.</p>' : ""}
        <p class="error" id="challenge-error" role="alert"></p>
        <button class="btn go" type="submit" ${!state.config.stream_controls || streamStarting || !opponents.length ? "disabled" : ""}>Challenge player</button>
      </form><p><a href="#/players">Back to players</a></p>`;
    document.getElementById("challenge-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const opponent = document.getElementById("opponent").value;
      if (!opponent) return;
      const previous = store.get("challenge-request", null);
      const request = previous && same(previous.p1, me()) && same(previous.p2, opponent)
        ? previous : { p1: me(), p2: opponent, client_id: crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(36).slice(2) };
      store.set("challenge-request", request);
      const button = event.target.querySelector("button");
      button.disabled = true;
      try {
        const out = await api("/broadcast", { action: "challenge", ...request });
        store.del("challenge-request");
        setBroadcast(out.broadcast);
        location.hash = "#/stream";
      } catch (error) {
        if (error.status === 401) return renderChallenge();
        if (error.status === 409) {
          const out = await api("/broadcast", { action: "status" }).catch(() => null);
          if (out?.broadcast) {
            setBroadcast(out.broadcast);
            location.hash = "#/stream";
            return;
          }
        }
        const message = document.getElementById("challenge-error");
        if (message) message.textContent = error.message;
        button.disabled = false;
      }
    });
  }

  function challengeHistoryHtml(matches) {
    if (!matches.length) return "";
    return `<h2>Challenge results and replays</h2>${matches.map((match) => {
      const valid = /^[A-Za-z0-9_-]{11}$/.test(match.youtube_id || "");
      const start = Number.isInteger(match.replay_start_s) ? match.replay_start_s : null;
      const end = Number.isInteger(match.replay_end_s) ? match.replay_end_s : null;
      const range = valid && start !== null && end !== null && end > start;
      const id = "history-" + match.id;
      const replay = historyTabs.get(match.id) === "replay";
      const duration = match.result?.duration_s;
      return `<section class="card challenge-history" data-challenge-history="${esc(match.id)}">
        <header class="history-heading"><div><span class="history-eyebrow">House challenge</span>
          <h3>${esc(match.p1)} <span>vs.</span> ${esc(match.p2)}</h3></div>
          <span class="history-status">${match.game_id ? "Final" : match.status === "cancelled" ? "Cancelled" : "Needs review"}</span></header>
        <div class="history-tabs" role="tablist" aria-label="${esc(match.p1)} vs. ${esc(match.p2)} details">
          <button role="tab" id="${id}-result-tab" aria-selected="${!replay}" tabindex="${replay ? -1 : 0}" aria-controls="${id}-result" data-replay-tab="result">${icon("flag")}Results</button>
          <button role="tab" id="${id}-replay-tab" aria-selected="${replay}" tabindex="${replay ? 0 : -1}" aria-controls="${id}-replay" data-replay-tab="replay">${icon("play")}Replay</button>
        </div>
        <div class="history-panel" role="tabpanel" tabindex="0" id="${id}-result" aria-labelledby="${id}-result-tab" ${replay ? "hidden" : ""}>
          ${match.game_id ? `<div class="history-winner">${icon("crown")}<div><span class="history-eyebrow">Winner</span><strong>${esc(match.result?.winner || "Winner")}</strong></div></div>
            <dl class="history-stats"><div><dt>Stocks remaining</dt><dd>${match.result?.stocks || "—"}</dd></div><div><dt>Match length</dt><dd>${mmss(duration) || "—"}</dd></div></dl>
            <a class="history-action" href="#/game/${match.game_id}">Full match result ${icon("chev")}</a>`
            : `<p class="history-empty">${match.status === "cancelled" ? "This challenge was cancelled. No result was logged." : "Review the result to finish this challenge."}</p>`}
        </div>
        <div class="history-panel" role="tabpanel" tabindex="0" id="${id}-replay" aria-labelledby="${id}-replay-tab" ${replay ? "" : "hidden"}>
          ${range ? `<div class="history-replay-meta"><span>Match replay</span><span class="history-range">${mmss(start) || "0:00"} – ${mmss(end)}</span></div>
            <iframe class="match-video" title="${esc(match.p1)} vs. ${esc(match.p2)} replay" allowfullscreen loading="lazy"
              ${replay ? "src" : "data-replay-src"}="https://www.youtube-nocookie.com/embed/${match.youtube_id}?start=${start}&amp;end=${end}"></iframe>
            <a class="history-action" href="https://www.youtube.com/watch?v=${match.youtube_id}&amp;t=${start}s" target="_blank" rel="noopener">Watch on YouTube ${icon("chev")}</a>
            <details class="history-replay-note"><summary>About this replay</summary><p>This plays the match's section of the house stream. Timing is approximate, and YouTube may need time to make the replay available.</p></details>` : '<p class="history-empty">Replay timing is unavailable for this challenge.</p>'}
        </div></section>`;
    }).join("")}`;
  }

  function renderStream() {
    chrome("stream");
    const match = state.broadcast;
    const manual = match?.mode === "manual";
    const session = match?.house_stream;
    const video = session || match;
    if (match) document.title = (manual ? "House stream" : match.p1 + " vs. " + match.p2) + " | Smash House";
    const labels = { creating: "Preparing your YouTube broadcast", starting: "Starting the stream",
      waiting: "Waiting for YouTube", live: "Live", stopping: "Saving the replay and result",
      needs_result: "Replay saved · result needs review", ended: "Match finished", cancelled: "Challenge cancelled" };
    const canControl = store.get("code", "") && challengeActive();
    app.innerHTML = `<h1>${match && !manual ? esc(match.p1) + " vs. " + esc(match.p2) : "House stream"}</h1>
      ${match ? `<p role="status">${match.parent_id && match.status === "creating" ? "Preparing challenge on the house stream" : manual && match.status === "ended" ? "Stream ended · replay saved" : manual && match.status === "stopping" ? "Ending stream and saving replay" : labels[match.status] || "Preparing"}</p>` : "<p>Create a challenge from Players to start a match stream.</p>"}
      ${video?.youtube_id && /^[A-Za-z0-9_-]{11}$/.test(video.youtube_id) && video.status !== "cancelled" ? `
        <div class="stream-layout"><section aria-label="Match video"><iframe class="match-video" title="House match" allowfullscreen
          src="https://www.youtube-nocookie.com/embed/${video.youtube_id}"></iframe>
        <p><a href="https://www.youtube.com/watch?v=${video.youtube_id}" target="_blank" rel="noopener">Watch on YouTube</a></p></section>
        ${["starting", "waiting", "live"].includes(video.status) ? `<section class="card stream-chat" aria-labelledby="chat-heading">
          <h2 id="chat-heading">Match chat</h2><iframe class="chat-frame" title="YouTube live chat" referrerpolicy="origin"
            src="https://www.youtube.com/live_chat?v=${video.youtube_id}&amp;embed_domain=${enc(location.hostname)}"></iframe>
          <p class="chat-mobile">YouTube's embedded chat is not available on mobile. Join the conversation on YouTube.</p>
          <p class="chat-help">If chat does not load, open the match on YouTube. A YouTube sign-in may be needed to post.</p>
          <a class="btn quiet" href="https://www.youtube.com/watch?v=${video.youtube_id}" target="_blank" rel="noopener">Open YouTube chat</a>
        </section>` : ""}</div>` : ""}
      ${video?.archive_warning ? '<p class="note" role="status">This house stream has reached 10 hours. End it between challenges before 12 hours to protect the replay archive. YouTube may not save longer streams.</p>' : ""}
      ${match?.error ? `<p class="note" role="status">${esc(match.error)}</p>` : ""}
      ${match?.status === "live" && !manual ? "<p>Play your match. At the end, press A to show both stats panels and leave them visible for a few seconds. The result will be read automatically.</p>" : ""}
      <p class="error" id="stream-error" role="alert"></p>
      ${canControl ? `
        ${match.error ? '<button class="btn" data-stream="retry">Retry connection</button>' : ""}
        ${manual && ["creating", "starting", "waiting", "live"].includes(match.status) ? '<button class="btn" data-stream="stop">End stream</button>' : ""}
        ${!manual && ["creating", "starting", "waiting", "live"].includes(match.status) ? `<button class="btn" data-stream="${match.parent_id ? "finish_challenge" : "stop"}">${match.parent_id ? "Finish challenge" : "Finish manually"}</button>` : ""}
        ${match.status === "needs_result" ? '<button class="btn go" id="stream-result">Review result</button>' : ""}
        ${!manual ? '<p><button class="btn quiet" data-stream="cancel">Cancel challenge</button></p>' : ""}` : ""}
      ${!store.get("code", "") && challengeActive() ? '<a class="btn" href="#/stream/manage">Manage stream or challenge</a>' : ""}
      ${match?.game_id ? `<p><a class="btn go" href="#/game/${match.game_id}">View result</a></p>` : ""}
      ${!challengeActive() || manual ? '<p><a class="btn" href="#/challenge">Challenge a player</a></p>' : ""}
      ${!challengeActive() && state.config.stream_controls && state.config.manual_streams === true ? '<button class="btn go" data-stream="go_live">Go live</button><p>Stream freely until you choose End stream. Challenges can run inside this stream without interrupting it.</p>' : ""}
      ${!challengeActive() && state.config.stream_controls && state.config.manual_streams !== true ? '<p class="muted">Manual streams will be available after the house streaming setup is updated.</p>' : ""}
      ${manual && challengeActive() ? '<p>This stream stays live across challenges. End stream is unavailable while a challenge is active.</p>' : ""}
      ${!manual && match?.parent_id && challengeActive() ? '<p>Finish challenge keeps the house stream live and lets you review the result. Cancel challenge discards the match. Anyone with the house code can use these recovery controls.</p>' : ""}
      ${session ? challengeHistoryHtml(match.recent_challenges || []) : ""}
      <p><a href="#/players">Players</a></p>`;
    app.querySelectorAll("[data-stream]").forEach((button) =>
      button.addEventListener("click", () => streamCommand(button.dataset.stream)));
    app.querySelectorAll("[data-replay-tab]").forEach((button) => {
      const activate = (target) => {
        const box = target.closest("[data-challenge-history]");
        historyTabs.set(box.dataset.challengeHistory, target.dataset.replayTab);
        box.querySelectorAll("[role=tab]").forEach((tab) => {
          tab.setAttribute("aria-selected", String(tab === target));
          tab.tabIndex = tab === target ? 0 : -1;
        });
        box.querySelectorAll("[role=tabpanel]").forEach((panel) => {
          panel.hidden = panel.id !== target.getAttribute("aria-controls");
          if (!panel.hidden) panel.querySelectorAll("[data-replay-src]").forEach((frame) => {
            frame.src = frame.dataset.replaySrc;
            delete frame.dataset.replaySrc;
          });
        });
      };
      button.addEventListener("click", () => activate(button));
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const tabs = [...button.parentElement.querySelectorAll("[role=tab]")];
        const next = event.key === "Home" ? tabs[0] : event.key === "End" ? tabs[tabs.length - 1]
          : tabs[(tabs.indexOf(button) + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
        activate(next);
        next.focus();
      });
    });
    const result = document.getElementById("stream-result");
    if (result) result.addEventListener("click", () => {
      const fields = match.suggested_result || {};
      draft = newDraft({ p1: fields.p1 || match.p1, p2: fields.p2 || match.p2, challenge_id: match.id,
        winner: fields.winner || "", stocks: fields.stocks || null,
        length: mmss(fields.duration_s), stats: fields.stats || null,
        replay: match.youtube_id ? "https://www.youtube.com/watch?v=" + match.youtube_id : "" });
      location.hash = "#/log";
    });
    streamTimer = setTimeout(pollStream, 5000);
  }

  async function pollStream() {
    if (!location.hash.startsWith("#/stream")) return;
    const viewKey = (match) => {
      const { changed_at, revision, house_stream, ...view } = match || {};
      if (house_stream) {
        const { changed_at: sessionChanged, ...sessionView } = house_stream;
        view.house_stream = sessionView;
      }
      return JSON.stringify(view);
    };
    const previous = viewKey(state.broadcast);
    if (store.get("code", "")) {
      const out = await api("/broadcast", { action: "status" }).catch(() => null);
      if (out) {
        setBroadcast(out.broadcast);
        if (out.result && !state.games.some((game) => game.id === out.result.id)) {
          state.games.push(out.result);
          catchUp();
        }
        store.set("state", state);
      }
    } else await refresh();
    if (!location.hash.startsWith("#/stream")) return;
    if (previous !== viewKey(state.broadcast)) renderStream();
    else streamTimer = setTimeout(pollStream, 5000);
  }

  async function streamCommand(action) {
    if (needCode()) return;
    if (streamBusy) return;
    streamBusy = true;
    clearTimeout(streamTimer);
    app.querySelectorAll("[data-stream]").forEach((button) => { button.disabled = true; });
    try {
      let client_id = store.get("manual-stream-request", "");
      if (action === "go_live" && !client_id) {
        client_id = crypto.randomUUID();
        store.set("manual-stream-request", client_id);
      }
      const out = await api("/broadcast", { action, client_id, challenge_id: state.broadcast?.id });
      if (action === "go_live") store.del("manual-stream-request");
      setBroadcast(out.broadcast);
      if (location.hash.startsWith("#/stream")) renderStream();
    } catch (error) {
      if (location.hash.startsWith("#/stream")) {
        const message = document.getElementById("stream-error");
        if (message) message.textContent = error.message;
        streamTimer = setTimeout(pollStream, 5000);
      }
    } finally {
      streamBusy = false;
      app.querySelectorAll("[data-stream]").forEach((button) => { button.disabled = false; });
    }
  }

  // ---------- logging a game ----------

  function stopCamera() {
    if (camera) { camera.getTracks().forEach((t) => t.stop()); camera = null; }
  }

  function newDraft(extra) {
    return Object.assign({ p1: me(), p2: "", winner: "", stocks: null, length: "", char1: null, char2: null, stats: null, note: "" }, extra);
  }

  function renderLogStart(msg) {
    if (needCode()) return;
    chrome("log");
    const canScan = state.config.scan && navigator.mediaDevices && navigator.mediaDevices.getUserMedia;
    app.innerHTML = `<h1>Log a game</h1>
      <p class="lede">One on one, no items, three stocks. Scan while the stats screen is still up.</p>
      ${canScan ? `<button class="btn go big" type="button" id="scan">${icon("camera")}Scan the results screen<small>Hold your phone up to the TV</small></button>` : ""}
      <button class="btn ${canScan ? "" : "go big"}" type="button" id="manual">${icon("pencil")}Type it in</button>
      ${canScan ? "" : `<p class="muted small">Scanning is not available right now, so results are typed in.</p>`}
      <p class="error" role="alert">${esc(msg || "")}</p>`;
    document.getElementById("manual").addEventListener("click", () => { draft = newDraft(); renderLog(); });
    const scan = document.getElementById("scan");
    if (scan) scan.addEventListener("click", renderScan);
  }

  // Live scan. One frame is not trusted: frames are read one after another and the result
  // is accepted only when the same complete result (winner, loser, stocks, Out-at time) has
  // been read SCAN_NEED times and is at least SCAN_LEAD times as common as any other
  // complete result. A frame that misses a field does not reset anything. The server still
  // sees one frame in, one read out; the agreement is here. Settings come from a live test
  // on a phone: about 1.3 frames a second, a normal game locking in about 5 seconds.
  const SCAN_NEED = 3, SCAN_LEAD = 3, SCAN_GAP_MS = 250, SCAN_MAX_MS = 45000, SCAN_WIDTH = 1920;
  const SCAN_FIELDS = ["winner", "loser", "stocks", "duration_s"];
  const SCAN_AIM = "Fill the preview with the TV screen, with both player panels and the stat rows in view.";
  const SCAN_HINTS = {
    tags: "No known players on this screen yet. Fill the preview with the TV and hold steady. If someone is new, type this result in.",
    stocks: "Can't read the KOs and Falls numbers. Move closer so the stat rows are larger.",
    "out at": "Can't see the \"Out at\" time. If a panel shows extra detail, flip it back.",
    winner: "Can't tell who won. Make sure both panels are fully in view.",
    duration_s: "Can't see the \"Out at\" time. If a panel shows extra detail, flip it back.",
  };

  async function renderScan() {
    chrome("log");
    app.innerHTML = `<h1>Point at the stats screen</h1>
      <div class="camwrap"><video class="cam" id="cam" autoplay playsinline muted></video></div>
      <div class="card scan" aria-live="polite">
        <p class="scan-status" id="status">Opening the camera</p>
        <p class="muted small" id="hint">${SCAN_AIM} You can start before the stats are up. Frames are read and thrown away; no picture is saved.</p>
        <div class="dots" id="dots" aria-hidden="true"></div>
        <div class="read">
          <div><span>Winner</span><b id="f_w">–</b></div>
          <div><span>Loser</span><b id="f_l">–</b></div>
          <div><span>Stocks left</span><b class="num" id="f_s">–</b></div>
          <div><span>Out at</span><b class="num" id="f_t">–</b></div>
        </div>
      </div>
      <div class="dock">
        <button class="btn go" type="button" id="partial" hidden>Use what was read and fill in the rest</button>
        <div class="row2"><button class="btn" type="button" id="stop" hidden>Stop</button>
          <button class="btn" type="button" id="again" hidden>Scan again</button>
          <button class="btn quiet" type="button" id="manual">Type it in</button></div>
      </div>`;
    const el = (id) => document.getElementById(id);
    const video = el("cam");
    const status = (text, cls) => { el("status").textContent = text; el("status").className = "scan-status " + (cls || ""); };
    const dots = (n) => { el("dots").innerHTML = Array.from({ length: SCAN_NEED }, (_, i) => `<span class="${i < n ? "on" : ""}"></span>`).join(""); };
    const show = (f) => {
      el("f_w").textContent = f.winner || "–"; el("f_l").textContent = f.loser || "–";
      el("f_s").textContent = f.stocks ?? "–"; el("f_t").textContent = mmss(f.duration_s) || "–";
    };
    const known = (t) => (findPlayer(t) || {}).tag || t || "";
    const scanId = Math.random().toString(36).slice(2, 12);
    let frames = 0, started = 0, best = null;
    const toDraft = (f, stats, outcome, note) => newDraft({
      p1: known(f.winner), p2: known(f.loser), winner: known(f.winner), stocks: f.stocks, length: mmss(f.duration_s),
      char1: f.char1 || null, char2: f.char2 || null, stats: stats || null, note,
      // Sent with the game so the server can log what the person changed from the read.
      scan: { id: scanId, outcome, frames, seconds: +((Date.now() - started) / 1000).toFixed(1),
        read: { winner: f.winner || null, loser: f.loser || null, stocks: f.stocks ?? null, duration_s: f.duration_s ?? null } },
    });
    el("manual").addEventListener("click", () => { draft = newDraft(); renderLog(); });
    el("again").addEventListener("click", renderScan);
    el("partial").addEventListener("click", () => {
      if (best) { draft = toDraft(best, null, "partial", "Some fields could not be read. Fill them in from the screen."); renderLog(); }
    });
    dots(0);

    let stream;
    try {
      // Ask for the sharpest picture the camera has: the text on a TV across the room is small.
      stream = await navigator.mediaDevices.getUserMedia({ audio: false,
        video: { facingMode: { ideal: "environment" }, width: { ideal: 3840 }, height: { ideal: 2160 } } });
    } catch (e) {
      status("Camera blocked", "down");
      el("hint").textContent = "Allow camera access for this page, or type the result in.";
      return;
    }
    if (document.getElementById("cam") !== video) { stream.getTracks().forEach((t) => t.stop()); return; }   // left this screen meanwhile
    camera = stream;
    video.srcObject = stream;
    status("Looking for the results screen", "warn");
    el("stop").hidden = false;

    const canvas = document.createElement("canvas");
    let sent = "", cam = "";
    const grab = () => {
      const vw = video.videoWidth, vh = video.videoHeight;
      if (!vw) return null;
      // Send what the preview shows (the 16:9 box, cropped the way the page crops it), not the
      // whole sensor frame: held upright, most of a phone's frame is wall around the TV.
      const box = 16 / 9;
      let sw = vw, sh = vh;
      if (vw / vh > box) sw = Math.round(vh * box); else sh = Math.round(vw / box);
      const k = Math.min(1, SCAN_WIDTH / sw);
      canvas.width = Math.round(sw * k); canvas.height = Math.round(sh * k);
      canvas.getContext("2d").drawImage(video, Math.round((vw - sw) / 2), Math.round((vh - sh) / 2), sw, sh, 0, 0, canvas.width, canvas.height);
      sent = canvas.width + "x" + canvas.height; cam = vw + "x" + vh;
      return canvas.toDataURL("image/jpeg", 0.85);
    };
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    const fieldsOf = (s) => ({ winner: s.winner, loser: s.winner ? (same(s.winner, s.p1) ? s.p2 : s.p1) : null,
      stocks: s.stocks, duration_s: s.duration_s });
    const sig = (f) => SCAN_FIELDS.map((k) => String(f[k]).toLowerCase()).join("/");
    const seen = {}, tally = {};     // complete results by signature; every value seen, per field
    const consensus = () => {
      // Per field, the most common value, only if seen twice and twice as often as the runner-up,
      // so one odd frame cannot put a wrong name on screen.
      const out = {};
      let any = false;
      for (const k of SCAN_FIELDS) {
        const e = Object.values(tally[k] || {}).sort((a, b) => b.n - a.n);
        out[k] = e.length && e[0].n >= 2 && (e.length < 2 || e[0].n >= 2 * e[1].n) ? e[0].v : null;
        any = any || out[k] != null;
      }
      if (out.winner && same(out.winner, out.loser)) out.loser = null;
      return any ? out : null;
    };
    const stopScan = (why) => {
      stopCamera();
      el("stop").hidden = true; el("again").hidden = false; dots(0);
      best = consensus();
      const head = why === "timeout" ? "No steady read after 45 seconds" : "Stopped";
      if (best) {
        show(best);
        const gaps = [["winner", "winner"], ["loser", "loser"], ["stocks", "stocks left"], ["duration_s", "Out at time"]]
          .filter(([k]) => best[k] == null).map(([, n]) => n);
        status(head, "warn");
        el("hint").textContent = gaps.length ? `The best read so far is shown. Not read: ${gaps.join(", ")}.` : "The best read so far is shown. Check it against the screen.";
        el("partial").hidden = false;
      } else {
        show({});
        status(why === "timeout" ? "Nothing read after 45 seconds" : "Stopped", "warn");
        el("hint").textContent = "Nothing was read. Scan again, or type the result in.";
      }
    };
    el("stop").addEventListener("click", () => { if (camera === stream) stopScan("stopped"); });
    started = Date.now();            // the clock starts when scanning starts, often before the stats are up

    while (camera === stream) {     // chrome() and stopScan() clear `camera`
      if (Date.now() - started > SCAN_MAX_MS) return stopScan("timeout");
      const image = grab();
      if (!image) { await wait(200); continue; }
      frames++;
      let s = null, problem = null;
      try { s = await api("/read", { image, scan: { id: scanId, frame: frames, size: sent, camera: cam } }); } catch (e) { problem = e; }
      if (camera !== stream) return;
      if (problem) {
        if (problem.status === 401) return renderLogStart();
        if (problem.status === 422) {
          // Expected while the stats are not up yet, so no alarm unless it is a screen that will never work.
          const cpu = problem.code === "cpu";
          status(cpu ? "CPU games aren't ranked" : problem.code === "other" ? "Looking for the results screen" : "Not the stats screen yet", cpu ? "down" : "warn");
          el("hint").textContent = problem.code === "other" ? SCAN_AIM : problem.message;
        } else if (problem.status === 429) {
          status("Pausing for a moment", "warn");
          el("hint").textContent = "Too many frames at once. Scanning resumes in a few seconds.";
          await wait(5000);
        } else {
          // The reader or the server failed (not the screen): stop and open the typed form,
          // keeping whatever had already been read steadily.
          stopCamera();
          const kept = consensus();
          const why = problem.status === 0
            ? "The server cannot be reached, so the screen cannot be scanned. Type the result in: it is saved on this phone and sent when the server is back."
            : problem.message;
          draft = kept ? toDraft(kept, null, "partial", why) : newDraft({ note: why });
          return renderLog();
        }
        await wait(SCAN_GAP_MS);
        continue;
      }
      const f = fieldsOf(s);
      for (const k of SCAN_FIELDS) {
        if (f[k] == null) continue;
        const slot = ((tally[k] = tally[k] || {})[String(f[k]).toLowerCase()] ||= { v: f[k], n: 0 });
        slot.n++;
      }
      show(f);
      if (!s.missing.length) {
        const k = sig(f);
        seen[k] = (seen[k] || 0) + 1;
        const others = Object.entries(seen).reduce((m, [key, n]) => (key === k ? m : Math.max(m, n)), 0);
        dots(Math.min(seen[k], SCAN_NEED));
        if (seen[k] >= SCAN_NEED && seen[k] >= SCAN_LEAD * others) {
          stopCamera();
          const flip = !same(s.winner, s.p1);     // the draft lists the winner first
          const st = s.stats && s.stats.p1 ? (flip ? { p1: s.stats.p2, p2: s.stats.p1 } : s.stats) : null;
          draft = toDraft(Object.assign(f, { char1: flip ? s.char2 : s.char1, char2: flip ? s.char1 : s.char2 }), st, "locked",
            `${SCAN_NEED} matching reads. Check it against the screen, then submit.`);
          return renderLog();
        }
        status("Reading… hold still", "warn");
        el("hint").textContent = "Got a full read, checking it against the next frames.";
      } else {
        status("Looking for the results screen", "warn");
        el("hint").textContent = SCAN_HINTS[s.why] || SCAN_HINTS[s.missing.find((m) => SCAN_HINTS[m])] || SCAN_AIM;
      }
      await wait(SCAN_GAP_MS);
    }
  }

  // The "Out at" time is picked on two wheels, minutes and seconds, dragged like the iOS time
  // picker. A typed m:ss needed a colon, which the phone's number pad does not have. The first
  // stop on the minutes wheel is "–", meaning no time was given.
  const WHEEL_ROW = 48;   // px; must match .wheel > div in smash.css
  function wheelParts(length) {
    const m = String(length || "").trim().match(/^(\d{1,2}):([0-5]\d)$/);
    return m ? { min: +m[1], sec: +m[2] } : null;
  }
  function wheelsHtml(length) {
    const at = wheelParts(length);
    const minutes = ["–"].concat(Array.from({ length: Math.max(20, at ? at.min + 1 : 0) }, (_, i) => String(i)));
    const seconds = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, "0"));
    const wheel = (id, name, rows) => `<div class="wheel" id="${id}" tabindex="0" role="spinbutton" aria-label="${name}">${rows.map((r) => `<div>${r}</div>`).join("")}</div>`;
    return `<div class="wheels" role="group" aria-labelledby="lenlab">${wheel("wm", "Minutes", minutes)}<span class="colon" aria-hidden="true">:</span>${wheel("ws", "Seconds", seconds)}</div>`;
  }
  function wheelIndex(w) { return Math.max(0, Math.min(w.children.length - 1, Math.round(w.scrollTop / WHEEL_ROW))); }
  function wheelsValue() {
    const wm = document.getElementById("wm"), ws = document.getElementById("ws");
    if (!wm || !ws) return draft ? draft.length : "";
    const m = wheelIndex(wm);
    return m === 0 ? "" : (m - 1) + ":" + String(wheelIndex(ws)).padStart(2, "0");
  }
  function wheelsStart(length) {
    const at = wheelParts(length);
    [["wm", at ? at.min + 1 : 0], ["ws", at ? at.sec : 0]].forEach(([id, start]) => {
      const w = document.getElementById(id);
      const mark = () => {
        const i = wheelIndex(w);
        Array.from(w.children).forEach((c, n) => c.classList.toggle("on", n === i));
        w.setAttribute("aria-valuetext", w.children[i].textContent);
        w.parentNode.classList.toggle("unset", wheelIndex(document.getElementById("wm")) === 0);
      };
      const go = (i, smooth) => w.scrollTo({ top: i * WHEEL_ROW, behavior: smooth ? "smooth" : "auto" });
      go(start, false); mark();
      w.addEventListener("scroll", mark, { passive: true });
      w.addEventListener("click", (ev) => { const n = Array.from(w.children).indexOf(ev.target); if (n >= 0) go(n, true); });
      w.addEventListener("keydown", (ev) => {
        const step = { ArrowUp: -1, ArrowDown: 1 }[ev.key];
        if (step) { ev.preventDefault(); go(wheelIndex(w) + step, false); }
      });
    });
  }

  function renderLog() {
    if (needCode()) return;
    if (!draft) return renderLogStart();
    chrome("log");
    const d = draft;
    const both = d.p1.trim() && d.p2.trim() && !same(d.p1, d.p2);
    const newTags = [d.p1, d.p2].filter((t) => t.trim() && !findPlayer(t));
    app.innerHTML = `<h1>Confirm the result</h1>
      ${d.note ? `<div class="note">${esc(d.note)}</div>` : ""}
      <form id="log">
        <div class="row2">
          <div><label for="p1">Player 1 tag</label><input id="p1" type="text" list="tags" maxlength="20" autocomplete="off" value="${esc(d.p1)}" /></div>
          <div><label for="p2">Player 2 tag</label><input id="p2" type="text" list="tags" maxlength="20" autocomplete="off" value="${esc(d.p2)}" /></div>
        </div>
        <datalist id="tags">${state.players.map((p) => `<option value="${esc(p.tag)}">`).join("")}</datalist>
        ${newTags.length ? `<p class="muted small">New to the board: ${newTags.map(esc).join(", ")}. Check the spelling matches the in-game tag.</p>` : ""}
        <label>Winner</label>
        <div class="pick">${[d.p1, d.p2].map((t, i) => `<button type="button" data-winner="${i}" ${t.trim() ? "" : "disabled"}
          aria-pressed="${!!t.trim() && same(t, d.winner)}">${esc(t.trim() || "Player " + (i + 1))}</button>`).join("")}</div>
        <label>Winner's stocks left</label>
        <div class="pick stocks">${[1, 2, 3].map((n) => `<button type="button" data-stocks="${n}" aria-pressed="${d.stocks === n}">${n}</button>`).join("")}</div>
        <label id="lenlab">Loser's "Out at" time, if you have it</label>
        ${wheelsHtml(d.length)}
        <p class="muted small">Drag each number. Leave the minutes on – if you don't have the time.</p>
        <label for="replay">YouTube replay link (optional)</label>
        <input id="replay" type="url" value="${esc(d.replay || "")}" />
        ${both ? stakesHtml(d.p1.trim(), d.p2.trim()) : ""}
        <p class="muted small" style="margin-top:14px">The game counts as soon as you submit. The player who lost has ${state.config.dispute_hours} hours to dispute it.</p>
        <p class="error" role="alert" id="err"></p>
        <div id="dup"></div>
        <div class="dock"><button class="btn go" type="submit">${icon("check")}Submit game</button>
          <button class="btn quiet" type="button" id="cancel">Start over</button></div>
      </form>`;
    const read = () => {
      d.p1 = document.getElementById("p1").value; d.p2 = document.getElementById("p2").value;
      d.length = wheelsValue();
      d.replay = document.getElementById("replay").value.trim();
    };
    wheelsStart(d.length);
    ["p1", "p2"].forEach((id) => document.getElementById(id).addEventListener("change", () => { read(); renderLog(); }));
    app.querySelectorAll("[data-winner]").forEach((b) => b.addEventListener("click", () => {
      read(); d.winner = [d.p1, d.p2][+b.dataset.winner].trim(); renderLog();
    }));
    app.querySelectorAll("[data-stocks]").forEach((b) => b.addEventListener("click", () => {
      read(); d.stocks = +b.dataset.stocks; renderLog();
    }));
    document.getElementById("cancel").addEventListener("click", () => { draft = null; renderLogStart(); });
    document.getElementById("log").addEventListener("submit", (ev) => { ev.preventDefault(); read(); submitGame(false); });
  }

  async function submitGame(notDuplicate) {
    const d = draft, err = document.getElementById("err"), button = app.querySelector("button[type=submit]");
    const fail = (m) => { err.textContent = m; button.disabled = false; };
    const p1 = d.p1.trim(), p2 = d.p2.trim();
    if (!p1 || !p2) return fail("Enter both player tags.");
    if (same(p1, p2)) return fail("A game needs two different players.");
    if (!same(d.winner, p1) && !same(d.winner, p2)) return fail("Pick the winner.");
    if (![1, 2, 3].includes(d.stocks)) return fail("Pick how many stocks the winner had left.");
    let duration = null;
    if (d.length.trim()) {
      const m = d.length.trim().match(/^(\d{1,2}):([0-5]\d)$/);
      if (!m) return fail("Set the time on the two wheels, or leave the minutes on – for no time.");
      duration = +m[1] * 60 + +m[2] || null;
    }
    const youtubeId = youtubeIdFromLink(d.replay);
    if (d.replay && !youtubeId) return fail("Enter a YouTube watch, live, or share link.");
    if (!d.body) {
      d.body = { played_at: new Date().toISOString(), client_id: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random()) };
    }
    const body = Object.assign(d.body, {
      p1, p2, winner: same(d.winner, p1) ? p1 : p2, stocks: d.stocks, duration_s: duration,
      char1: d.char1, char2: d.char2, stats: d.stats, logged_by: me() || null, not_duplicate: !!notDuplicate,
      scan: d.scan || null, youtube_id: youtubeId, challenge_id: d.challenge_id || null,
    });
    button.disabled = true;
    try {
      const out = await api("/games", body);
      lastResult = out.duplicate ? { duplicate: true, p1, p2 } : out.result;
    } catch (e) {
      if (e.status === 401) return renderLog();
      if (e.code === "possible_duplicate") {
        button.disabled = false;
        document.getElementById("dup").innerHTML = `<div class="card stakes"><p style="margin-top:0"><b>${esc(e.message)}</b></p>
          <p class="muted small">Already logged: ${esc(e.existing.winner)} won with ${stocksText(e.existing.stocks)}, ${when(e.existing.at)}.</p>
          <button class="btn" type="button" id="different">Yes, a different game</button>
          <button class="btn" type="button" id="samegame">No, it is the same game</button></div>`;
        document.getElementById("different").addEventListener("click", () => submitGame(true));
        document.getElementById("samegame").addEventListener("click", () => { draft = null; location.hash = "#/games"; });
        return;
      }
      if (e.status !== 0) return fail(e.message);
      if (!store.set("queue", store.get("queue", []).concat([body]))) {
        return fail("The server cannot be reached and this phone has no room to save the game. Try again shortly.");
      }
      lastResult = { queued: true, p1, p2 };
    }
    draft = null;
    location.hash = "#/done";
    refresh().then(() => { if (location.hash === "#/done") chrome("log"); });
    catchUp();
  }

  const EVENT_TEXT = {
    placed: (e) => `placed in ${e.label}`, promoted: (e) => `▲ promoted to ${e.label}`,
    demoted: (e) => `▼ dropped to ${e.label}`, rank_up: (e) => `▲ up to ${e.label}`, rank_down: (e) => `▼ down to ${e.label}`,
  };
  const eventClass = (e) => (e.kind === "demoted" || e.kind === "rank_down" ? "down" : "up");

  function renderDone() {
    chrome("log");
    const r = lastResult;
    if (!r) return renderLogStart();
    const again = `<div class="row2"><a class="btn go" href="#/log">Log another</a><a class="btn" href="#/">See the board</a></div>`;
    if (r.queued) {
      app.innerHTML = `${emptyHtml("hourglass", "Saved on this phone", `<p>The server cannot be reached, so ${esc(r.p1)} vs ${esc(r.p2)} is waiting here. It is sent the next time this page opens with the server back.</p>`)}${again}`;
      return;
    }
    if (r.duplicate) {
      app.innerHTML = `${emptyHtml("check", "Already logged", `<p>That exact game between ${esc(r.p1)} and ${esc(r.p2)} is already on the board, so it was not added twice.</p>`)}${again}`;
      return;
    }
    const move = (m) => {
      if (m.from === null) return `<span>${esc(m.tag)}</span><span class="up">▲ joins the Now board at #${m.to}</span>`;
      if (m.to === null) return `<span>${esc(m.tag)}</span><span class="down">▼ off the Now board</span>`;
      const up = m.to < m.from;
      return `<span>${esc(m.tag)}</span><span class="${up ? "up" : "down"}">${up ? "▲" : "▼"} #${m.from} to #${m.to}</span>`;
    };
    const ratingLine = (tag, before, sign) => (before === null || r.delta === null ? ""
      : `<li><span>${esc(tag)}</span><span class="num">${before} to ${before + sign * r.delta}</span></li>`);
    app.innerHTML = `<div class="card result">
        ${r.phase === "launch" ? `<span class="emblem">${icon("flag")}</span><div class="delta small-delta">Placement game logged</div>` : `<div class="delta num">+${r.delta}</div>`}
        <p><b>${esc(r.winner)}</b> beat ${esc(r.loser)} with ${stocksText(r.stocks)}.</p>
        <p class="muted">${esc(r.reason)}</p>
      </div>
      <ul class="moves">
        ${r.events.map((e) => `<li class="${e.kind === "promoted" || e.kind === "placed" ? "promo" : ""}"><span>${esc(e.tag)}</span><span class="${eventClass(e)}">${esc(EVENT_TEXT[e.kind](e))}</span></li>`).join("")}
        ${ratingLine(r.winner, r.w_before, 1)}${ratingLine(r.loser, r.l_before, -1)}
        ${r.moves.map((m) => `<li>${move(m)}</li>`).join("")}
      </ul>
      <p class="muted small">${esc(r.loser)} has ${state.config.dispute_hours} hours to dispute this. The boards catch up shortly.</p>${again}`;
  }

  // ---------- games ----------

  // `pov` is the player whose page this row is on: the row then reads from their side
  // ("Beat X" in green, "Lost to X" in red). Without it the row names both players.
  function gameRow(g, pov) {
    const flag = state.proposals[g.id] ? " · change proposed" : "";
    const lost = pov && same(g.loser, pov);
    const title = pov ? (lost ? `Lost to ${esc(g.winner)}` : `Beat ${esc(g.loser)}`) : `${esc(g.winner)} beat ${esc(g.loser)}`;
    const end = g.delta === null ? `<span class="pill">placement</span>`
      : `<span class="end num ${lost ? "down" : "up"}">${lost ? "−" : "+"}${g.delta}</span>`;
    return `<li><a href="#/game/${g.id}">
      <span class="date">${dayOf(g.at)}<br>${timeOf(g.at)}</span>
      <span class="body"><span class="t">${title}</span>
        <span class="s">${stocksText(g.stocks)}${g.duration_s ? " · " + mmss(g.duration_s) : ""}${flag}</span></span>
      ${end}</a></li>`;
  }

  function renderGames() {
    chrome("games");
    const list = state.games.slice(-60).reverse();
    app.innerHTML = `<h1>Games</h1>
      ${state.frozen.length ? `<h2>Disputed <span class="count">not counting until settled</span></h2><ul class="card list">${state.frozen.map((g) => `<li><a href="#/game/${g.id}">
        <span class="date">${dayOf(g.at)}<br>${timeOf(g.at)}</span>
        <span class="body"><span class="t">${esc(g.winner)} beat ${esc(g.loser)}</span><span class="s">${stocksText(g.stocks)} · disputed by ${esc(g.disputed_by)}</span></span>
        <span class="pill down">disputed</span></a></li>`).join("")}</ul><h2>Counted</h2>` : ""}
      ${list.length ? `<ul class="card list">${list.map((g) => gameRow(g)).join("")}</ul>`
        : emptyHtml("swords", "No games yet", `<p>Log the first one when a match ends.</p>`) + `<a class="btn go" href="#/log">${icon("camera")}Log a game</a>`}`;
  }

  function renderGame(id) {
    chrome("games");
    const frozen = state.frozen.find((x) => x.id === +id);
    const g = frozen || state.games.find((x) => x.id === +id);
    if (!g) { app.innerHTML = emptyHtml("alert", "Game not found", `<p>It may have been removed, or the board has not caught up yet.</p>`); return; }
    const proposal = frozen ? frozen.proposal : state.proposals[g.id];
    const iPlayed = me() && (same(me(), g.p1) || same(me(), g.p2));
    const hoursLeft = frozen ? 0 : state.config.dispute_hours - (Date.now() - new Date(g.posted_at)) / 36e5;
    const canDispute = !frozen && same(me(), g.loser) && hoursLeft > 0;
    const describe = (p) => (p.kind === "void" ? "remove this game" : p.kind === "keep" ? "keep the result as logged"
      : `change it to: <b>${esc(p.new_winner)}</b> won with ${stocksText(p.new_stocks)}`);

    let actions = "";
    if (proposal) {
      actions = `<h2>Proposed</h2><p>${esc(proposal.by)} proposed to ${describe(proposal)}. The other player has to agree.</p>
        ${iPlayed && !same(me(), proposal.by) ? `<div class="row2"><button class="btn go" type="button" data-act="approve">Agree</button>
          <button class="btn" type="button" data-act="reject">Refuse</button></div>` : ""}`;
    } else if (iPlayed) {
      actions = `<h2>${frozen ? "Settle it" : "Something wrong?"}</h2>
        <p class="muted small">Whatever you propose applies only when the other player agrees.</p>
        ${canDispute ? `<button class="btn" type="button" data-act="dispute">Dispute this game (${Math.ceil(hoursLeft)}h left)</button>
          <p class="muted small">Disputing takes the game off the boards until you both agree.</p>` : ""}
        <label>Winner</label><div class="pick">${[g.p1, g.p2].map((t) => `<button type="button" data-w="${esc(t)}" aria-pressed="${t === g.winner}">${esc(t)}</button>`).join("")}</div>
        <label>Winner's stocks left</label><div class="pick stocks">${[1, 2, 3].map((n) => `<button type="button" data-s="${n}" aria-pressed="${n === g.stocks}">${n}</button>`).join("")}</div>
        <button class="btn" type="button" data-propose="change">Propose this correction</button>
        <button class="btn" type="button" data-propose="void">Propose removing the game</button>
        ${frozen ? `<button class="btn" type="button" data-propose="keep">Propose keeping it as logged</button>` : ""}`;
    } else {
      actions = `<p class="muted small">${me() ? "Only the two players in a game can dispute or change it." : "Tell the page who you are (top right) to dispute or change a game you played."}</p>`;
    }

    app.innerHTML = `<div class="card versus">
        <a class="side" href="#/p/${enc(g.winner)}">${avatar(g.winner, "lg")}<div class="t">${esc(g.winner)}</div>
          <div class="${g.delta === null ? "muted small" : "up num"}">${g.delta === null ? "won" : "+" + g.delta}</div></a>
        <div class="mid">beat</div>
        <a class="side" href="#/p/${enc(g.loser)}">${avatar(g.loser, "lg")}<div class="t">${esc(g.loser)}</div>
          <div class="${g.delta === null ? "muted small" : "down num"}">${g.delta === null ? "lost" : "−" + g.delta}</div></a></div>
      ${g.youtube_id && /^[A-Za-z0-9_-]{11}$/.test(g.youtube_id) ? `<h2>Match replay</h2>
        <iframe title="Match replay" loading="lazy" style="width:100%;aspect-ratio:16/9;border:0" allowfullscreen
          src="https://www.youtube-nocookie.com/embed/${g.youtube_id}${Number.isInteger(g.replay_start_s) ? "?start=" + g.replay_start_s + (Number.isInteger(g.replay_end_s) ? "&amp;end=" + g.replay_end_s : "") : ""}"></iframe>
        <a href="https://www.youtube.com/watch?v=${g.youtube_id}">Watch on YouTube</a>` : ""}
      <p class="muted small" style="text-align:center;margin-top:10px">${when(g.at)} · ${stocksText(g.stocks)}${g.duration_s ? " · out at " + mmss(g.duration_s) : ""}${g.logged_by ? " · logged by " + esc(g.logged_by) : ""}</p>
      ${frozen ? `<div class="note down"><b>Disputed by ${esc(g.disputed_by)}</b> on ${when(g.disputed_at)}. It does not count until both players agree.</div>`
        : `<div class="note">${esc(g.reason)}</div>`}
      ${g.char1 && g.char2 ? `<p class="muted small">${esc(g.p1)} played ${esc(g.char1)}, ${esc(g.p2)} played ${esc(g.char2)}.</p>` : ""}
      ${actions}<p class="error" role="alert" id="err"></p>`;

    let w = g.winner, s = g.stocks;
    const press = (sel, val) => app.querySelectorAll(sel).forEach((b) => b.setAttribute("aria-pressed", String(val(b))));
    app.querySelectorAll("[data-w]").forEach((b) => b.addEventListener("click", () => { w = b.dataset.w; press("[data-w]", (x) => x.dataset.w === w); }));
    app.querySelectorAll("[data-s]").forEach((b) => b.addEventListener("click", () => { s = +b.dataset.s; press("[data-s]", (x) => +x.dataset.s === s); }));
    const send = async (body) => {
      if (needCode()) return;
      try {
        await api("/resolve", Object.assign({ game_id: g.id, by: me() }, body));
        await refresh();
        catchUp();
        notice = "Recorded. If this page still shows the old state, the board has not caught up yet.";
        renderGame(id);
      } catch (e) {
        if (e.status === 401) return needCode("That is not the code.");
        document.getElementById("err").textContent = e.message;
      }
    };
    app.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => send({ action: b.dataset.act })));
    app.querySelectorAll("[data-propose]").forEach((b) => b.addEventListener("click", () =>
      send({ action: "propose", kind: b.dataset.propose, winner: w, stocks: s })));
  }

  // ---------- players ----------

  function renderPlayers() {
    chrome("players");
    app.innerHTML = `<div class="page-heading"><h1>Players</h1><a class="btn" href="#/challenge">Challenge</a></div>${state.players.length ? `<ul class="card list">${state.players.map((p) =>
      `<li class="${same(p.tag, me()) ? "me" : ""}"><a href="#/p/${enc(p.tag)}">${avatar(p.tag)}
       <span class="body"><span class="t">${esc(p.tag)}</span>
       <span class="s">${p.placed ? emblem(p.league, "sm") + esc(p.label) + " · " : ""}<span class="num">${p.wins}-${p.losses}</span>${p.last ? "" : " · no games yet"}</span></span>
       ${p.placed ? `<span class="end num">${p.rating}</span>` : `<span class="pill">placement</span>`}</a></li>`).join("")}</ul>`
      : emptyHtml("users", "Nobody yet", `<p>A player appears the first time their tag is in a logged game.</p>`)}`;
  }

  function historyOf(tag) {
    // Only games where this player's rating was already public.
    const pts = [];
    state.games.forEach((g) => {
      if (g.delta === null) return;
      if (g.winner === tag && g.w_before !== null) {
        if (!pts.length) pts.push({ r: g.w_before, label: "Placed" });
        pts.push({ r: g.w_before + g.delta, label: `Beat ${g.loser}, +${g.delta}`, at: g.at });
      } else if (g.loser === tag && g.l_before !== null) {
        if (!pts.length) pts.push({ r: g.l_before, label: "Placed" });
        pts.push({ r: g.l_before - g.delta, label: `Lost to ${g.winner}, −${g.delta}`, at: g.at });
      }
    });
    return pts;
  }

  function chartHtml(pts) {
    if (pts.length < 3) return `<p class="muted small">The rating chart appears after two games as a placed player.</p>`;
    const W = 320, H = 150, L = 36, R = 10, T = 10, B = 10;
    const rs = pts.map((p) => p.r);
    const lo = Math.floor((Math.min(...rs) - 10) / 10) * 10, hi = Math.ceil((Math.max(...rs) + 10) / 10) * 10;
    const x = (i) => L + (i * (W - L - R)) / (pts.length - 1);
    const y = (r) => T + ((hi - r) * (H - T - B)) / (hi - lo);
    const floors = state.config.league_floors.slice(1).filter((f) => f > lo && f < hi);
    const ticks = [...new Set([lo, ...floors, hi])];
    const all = state.config.league_floors, names = state.config.leagues;
    const cls = (t) => (floors.includes(t) ? "floor f" + all.indexOf(t) : "grid");
    return `<div class="card chart" data-chart>
      <div class="tip"><span data-tip-l></span><b class="num" data-tip-r></b></div>
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Rating after each game, from ${pts[0].r} to ${pts[pts.length - 1].r}">
        ${ticks.map((t) => `<line class="${cls(t)}" x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}"/><text class="axis" x="${L - 6}" y="${y(t) + 3.5}" text-anchor="end">${t}</text>`).join("")}
        <path class="path" d="${pts.map((p, i) => (i ? "L" : "M") + x(i).toFixed(1) + " " + y(p.r).toFixed(1)).join(" ")}"/>
        ${pts.length <= 24 ? pts.map((p, i) => `<circle class="pt" r="2" cx="${x(i).toFixed(1)}" cy="${y(p.r).toFixed(1)}"/>`).join("") : ""}
        <line class="cross" data-cross y1="${T}" y2="${H - B}" x1="0" x2="0" visibility="hidden"/>
        <circle class="dot" data-dot r="5" cx="${x(pts.length - 1)}" cy="${y(pts[pts.length - 1].r)}"/>
      </svg>
      ${floors.length ? `<div class="legend">${floors.map((f) => `<span class="f${all.indexOf(f)}"><i></i>${esc(names[all.indexOf(f)])} at ${f}</span>`).join("")}</div>` : ""}</div>`;
  }

  function wireChart(pts) {
    const box = app.querySelector("[data-chart]");
    if (!box) return;
    const svg = box.querySelector("svg"), dot = box.querySelector("[data-dot]"), cross = box.querySelector("[data-cross]");
    const W = 320, L = 36, R = 10;
    const coords = svg.querySelector(".path").getAttribute("d").split(/[ML]/).filter(Boolean).map((s) => s.trim().split(" "));
    const show = (i, hover) => {
      const p = pts[i];
      box.querySelector("[data-tip-l]").textContent = (p.at ? when(p.at) + " · " : "") + p.label;
      box.querySelector("[data-tip-r]").textContent = p.r;
      dot.setAttribute("cx", coords[i][0]); dot.setAttribute("cy", coords[i][1]);
      cross.setAttribute("x1", coords[i][0]); cross.setAttribute("x2", coords[i][0]);
      cross.setAttribute("visibility", hover ? "visible" : "hidden");
    };
    const at = (ev) => {
      const b = svg.getBoundingClientRect();
      const vx = ((ev.clientX - b.left) / b.width) * W;
      show(Math.max(0, Math.min(pts.length - 1, Math.round(((vx - L) / (W - L - R)) * (pts.length - 1)))), true);
    };
    svg.addEventListener("pointermove", at);
    svg.addEventListener("pointerdown", at);
    svg.addEventListener("pointerleave", () => show(pts.length - 1, false));
    show(pts.length - 1, false);
  }

  function versus(a, b) {
    const games = state.games.filter((g) => (g.winner === a && g.loser === b) || (g.winner === b && g.loser === a));
    return { games, aWins: games.filter((g) => g.winner === a).length, bWins: games.filter((g) => g.winner === b).length };
  }

  function renderPlayer(raw, tab) {
    chrome(tab || "players");
    const p = findPlayer(raw);
    if (!p) { app.innerHTML = `<div class="hero">${avatar(raw, "lg")}<h1>${esc(raw)}</h1></div>${emptyHtml("swords", "No games yet", `<p>Nothing is logged under this tag so far.</p>`)}
      ${same(raw, me()) ? `<a class="btn quiet" href="#/me">Not you? Switch player</a>` : ""}`; return; }
    const now = state.boards.current.ranked.find((r) => r.tag === p.tag);
    const card = (k, v, d, word) => `<div class="card tile"><div class="v num ${word ? "word" : ""}">${v}</div><div class="k">${k}</div><div class="d">${d}</div></div>`;
    const played = state.games.filter((g) => g.winner === p.tag || g.loser === p.tag);
    const opps = [...new Set(played.map((g) => (g.winner === p.tag ? g.loser : g.winner)))];
    const pts = p.placed ? historyOf(p.tag) : [];
    const launching = state.launch && state.launch.active;
    const isMe = same(p.tag, me());
    app.innerHTML = `<div class="hero">${avatar(p.tag, "lg")}<div style="min-width:0">
        <h1>${esc(p.tag)}</h1>
        <div class="meta">${p.placed ? `<span class="chip">${emblem(p.league, "sm")}${esc(p.label)}</span>` : `<span class="chip plain">In placement</span>`}
          ${now ? `<span class="chip plain num">#${now.rank} now</span>` : ""}${isMe ? `<span class="chip plain">You</span>` : ""}</div></div></div>
      ${p.placed ? (now ? "" : `<div class="note">Placed, but no game recently enough for the Now board.</div>`)
        : launching ? `<div class="note">In launch placement. Rating and league appear when everyone has played everyone twice.</div>`
        : `<div class="card progress">${ring(p.placement.games, p.placement.need_games, p.placement.games + "/" + p.placement.need_games)}
            <div><div class="t">In placement</div><div class="s">${placementText(p)}. Rating stays hidden until then.</div></div></div>`}
      <div class="tiles" style="margin-top:12px">
        ${p.placed ? card("Rating", p.rating, now ? "#" + now.rank + " on the Now board" : "not on the Now board") : card("Rating", "Hidden", "until placed", true)}
        ${card("Record", `${p.wins}-${p.losses}`, p.games ? Math.round((100 * p.wins) / p.games) + "% won" : "no games")}
        ${card("Stocks kept", p.stocks_kept, p.wins ? (p.stocks_kept / p.wins).toFixed(1) + " per win" : "in wins")}
        ${card("Opponents", opps.length, "different players")}
      </div>
      ${me() && !isMe ? `<a class="btn go" href="#/vs/${enc(me())}/${enc(p.tag)}">${icon("swords")}You vs ${esc(p.tag)}</a>` : ""}
      ${isMe ? `<a class="btn quiet" href="#/me">Not you? Switch player</a>` : ""}
      ${isMe && !STANDALONE ? `<a class="btn quiet" href="#/install">${icon("plus")}Add to your Home Screen</a>` : ""}
      ${p.placed ? `<h2>Rating after each game</h2>${chartHtml(pts)}` : ""}
      ${opps.length ? `<h2>Head to head</h2><ul class="card list">${opps.map((o) => { const v = versus(p.tag, o); return `<li><a href="#/vs/${enc(p.tag)}/${enc(o)}">
        ${avatar(o)}<span class="body"><span class="t">vs ${esc(o)}</span><span class="s">${plural(v.games.length, "game")}</span></span>
        <span class="end num">${v.aWins}-${v.bWins}</span></a></li>`; }).join("")}</ul>` : ""}
      ${played.length ? `<h2>Recent games</h2><ul class="card list">${played.slice(-8).reverse().map((g) => gameRow(g, p.tag)).join("")}</ul>` : ""}`;
    wireChart(pts);
  }

  function renderVs(rawA, rawB) {
    chrome("players");
    const pa = findPlayer(rawA), pb = findPlayer(rawB);
    const a = pa ? pa.tag : rawA, b = pb ? pb.tag : rawB;
    const v = versus(a, b);
    const side = (tag, p, wins) => `<a class="side" href="#/p/${enc(tag)}">${avatar(tag, "lg")}<div class="t">${esc(tag)}</div>
      <div class="w num">${wins}</div><div class="muted small">${p && p.placed ? esc(p.label) : "in placement"}</div></a>`;
    app.innerHTML = `<h1>Head to head</h1>
      <div class="card versus">${side(a, pa, v.aWins)}<div class="mid">vs</div>${side(b, pb, v.bWins)}</div>
      <h2>What is at stake</h2>${stakesHtml(a, b)}
      ${v.games.length ? `<h2>Their games <span class="count num">${v.games.length}</span></h2><ul class="card list">${v.games.slice().reverse().map((g) => gameRow(g)).join("")}</ul>`
        : emptyHtml("swords", "No games yet", `<p>They have not played each other.</p>`)}`;
  }

  // Everyone the page can offer as "you": players with a logged game, plus the launch roster,
  // which is all there is before the first game.
  function knownTags() {
    const tags = state.players.map((q) => q.tag);
    const L = state.launch;
    if (L && L.remaining) L.remaining.forEach((r) => [r.a, r.b].forEach((t) => { if (!tags.some((x) => same(x, t))) tags.push(t); }));
    return tags.sort((x, y) => x.localeCompare(y, undefined, { sensitivity: "base" }));
  }

  // `first` is the welcome screen a new phone sees before anything else.
  function renderMe(first) {
    chrome(first ? "" : "me");
    if (first) { tabs.hidden = true; whoBtn.hidden = true; }
    const tags = knownTags();
    app.innerHTML = `<h1>${first ? "Welcome. Who are you?" : "Who are you?"}</h1>
      <p class="lede">${first ? "Pick your in-game tag to get started. " : ""}This phone remembers your tag so the page can show your games and let you dispute your own results. It is not a password.</p>
      ${tags.length ? `<div class="mepick">${tags.map((t) => `<button type="button" data-me="${esc(t)}" aria-pressed="${same(t, me())}">${avatar(t)}<span>${esc(t)}</span></button>`).join("")}</div>` : ""}
      <form id="newme"><label for="tag">${tags.length ? "Not listed? Enter your in-game tag exactly" : "Enter your in-game tag exactly"}</label>
        <input id="tag" type="text" maxlength="20" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" />
        <button class="btn" type="submit">Use this tag</button></form>
      ${first ? `<button class="link" type="button" id="watch">I'm just watching</button>` : ""}
      ${!first && store.get("code", "") ? `<button class="link" type="button" id="lock">Forget the house code on this phone</button>` : ""}`;
    const pick = (t) => { store.set("me", t); store.del("watching"); if (first && /^#\/?$/.test(location.hash || "#/")) route(); else location.hash = first ? "#/" : "#/you"; };
    app.querySelectorAll("[data-me]").forEach((b) => b.addEventListener("click", () => pick(b.dataset.me)));
    document.getElementById("newme").addEventListener("submit", (ev) => {
      ev.preventDefault();
      const t = document.getElementById("tag").value.trim().replace(/\s+/g, " ");
      if (t) pick(knownTags().find((x) => same(x, t)) || t);
    });
    const watch = document.getElementById("watch");
    if (watch) watch.addEventListener("click", () => { store.set("watching", true); route(); });
    const lock = document.getElementById("lock");
    if (lock) lock.addEventListener("click", () => { store.del("code"); renderMe(); });
  }

  // ---------- Home Screen ----------

  // Saving the page to the Home Screen saves the address it was loaded from. So this screen
  // first reloads the page at an address that carries the key and the player's tag, and the
  // Home Screen copy opens already knowing both. Leaving the screen clears the address.
  function renderInstall() {
    if (!installMode) {
      if (!KEY) return renderBoard();
      location.replace(location.pathname + "?install=1&k=" + enc(KEY) + (me() ? "&u=" + enc(me()) : ""));
      return;
    }
    chrome("me");
    const leave = () => { installMode = false; history.replaceState(null, "", location.pathname + "#/"); route(); };
    app.innerHTML = `<h1>Add to your Home Screen</h1>
      <p class="lede">Open the board like an app, full screen, with one tap.</p>
      <ol class="steps">
        <li class="card"><span class="n">1</span><div><b>Tap the Share button</b><span>The square with an arrow, in Safari's toolbar. Stay on this screen while you do it.</span></div></li>
        <li class="card"><span class="n">2</span><div><b>Choose "Add to Home Screen"</b><span>Scroll down the list if you do not see it.</span></div></li>
        <li class="card"><span class="n">3</span><div><b>Tap Add</b><span>Then open Smash House from your Home Screen. It asks for the house code once, the first time you log a game.</span></div></li>
      </ol>
      <div class="note">Add it from this screen, not from another page: this is the one that carries your invite and your tag across. If you added it before, delete that icon first.</div>
      <button class="btn go" type="button" id="installed">Done</button>
      <button class="btn quiet" type="button" id="notnow">Not now</button>`;
    document.getElementById("installed").addEventListener("click", () => { store.set("installHint", "done"); leave(); });
    document.getElementById("notnow").addEventListener("click", leave);
  }

  // Shown once on the board in a browser tab: the nudge to add the page to the Home Screen.
  function installCardHtml() {
    if (STANDALONE || store.get("installHint", "") || !("ontouchstart" in window)) return "";
    return `<div class="card progress" id="installcard">
      <span class="emblem">${icon("plus")}</span>
      <div style="flex:1;min-width:0"><div class="t">Put this on your Home Screen</div><div class="s">Opens like an app, one tap away.</div></div>
      <a class="btn go" style="width:auto;margin:0;min-height:48px;padding:8px 14px" href="#/install">Show me</a></div>`;
  }

  // The screen a phone sees when it has no key: in a browser tab, or in a Home Screen copy
  // that was saved without one. Pasting the invite link here gets it in.
  function renderNoKey(msg) {
    tabs.hidden = true; whoBtn.hidden = true;
    app.innerHTML = `${emptyHtml("link", "Open your invite link", `<p>This board opens from the link you were sent by someone at the house.</p>`)}
      <form id="paste"><label for="invite">${STANDALONE ? "Using the Home Screen app? Paste your invite link here" : "Or paste the invite link here"}</label>
        <input id="invite" type="text" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://…/#k=…" />
        <p class="error" role="alert">${esc(msg || "")}</p>
        <button class="btn go" type="submit">Open the board</button></form>`;
    document.getElementById("paste").addEventListener("submit", (ev) => {
      ev.preventDefault();
      const text = document.getElementById("invite").value.trim();
      const m = text.match(KEY_RE) || text.match(/[?&]k=([A-Za-z0-9_-]{3,})(?:&u=([^&#\s]{1,60}))?/) || text.match(/^([A-Za-z0-9_-]{20,})$/);
      if (!m) return renderNoKey("That does not look like the invite link. Copy the whole link from the group chat and paste it here.");
      store.set("key", m[1]);
      if (m[2] && !me()) store.set("me", decodeURIComponent(m[2]));
      location.reload();
    });
  }

  // ---------- router ----------

  function route() {
    if (!STATE_URL) {
      if (TEMPLATE) return renderNoKey();
      app.innerHTML = emptyHtml("alert", "Not connected yet", `<p>The address of the board data has not been set for this page.</p>`);
      return;
    }
    if (!state && badKey) return renderNoKey("That invite link is no longer valid. Ask for the current one in the group chat.");
    if (!state) {
      stopCamera();
      tabs.hidden = true;
      app.innerHTML = `${emptyHtml("alert", "Board unavailable", `<p>The board could not be loaded and this phone has no saved copy. Try again in a bit.</p>`)}
        <button class="btn go" type="button" id="retry">Try again</button>`;
      document.getElementById("retry").addEventListener("click", start);
      return;
    }
    // While the install screen is up the address carries the key; anything that redraws the
    // page then must redraw that screen, unless the person has moved on to another section.
    if (installMode) {
      if (/^#?\/?$/.test(location.hash)) return renderInstall();
      installMode = false; history.replaceState(null, "", location.pathname + location.hash);
    }
    const parts = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
    window.scrollTo(0, 0);
    // A new phone says who it is before anything else, unless it chose to just watch.
    if (!me() && !store.get("watching", false)) return renderMe(true);
    switch (parts[0]) {
      case "challenge": return renderChallenge();
      case "notifications": return renderNotifications();
      case "stream":
        if (parts[1] === "manage" && needCode()) return;
        return renderStream();
      case "log": return renderLog();
      case "done": return renderDone();
      case "games": return renderGames();
      case "game": return renderGame(parts[1]);
      case "players": return renderPlayers();
      case "p": return renderPlayer(parts[1] || "");
      case "vs": return renderVs(parts[1] || "", parts[2] || "");
      case "me": return renderMe();
      case "you": return me() ? renderPlayer(me(), "me") : renderMe();
      case "install": return renderInstall();
      default: return renderBoard();
    }
  }

  async function start() {
    if (STATE_URL) await refresh();
    route();
  }

  window.addEventListener("hashchange", () => { notice = ""; route(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return stopCamera();
    // Coming back to the tab: pick up games other people logged, unless a form is open.
    if (!draft && !installMode && !/^#\/(log|game|me|install)/.test(location.hash)) start();
    pollChallengeAlerts();
  });
  if (state && STATE_URL) route();   // show the saved board at once, then update it
  start();
  drawChallengeAlert();
  alertTimer = setTimeout(pollChallengeAlerts, 10000);
})();
