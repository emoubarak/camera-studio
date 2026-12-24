const $ = (s) => document.querySelector(s), $$ = (s) => [...document.querySelectorAll(s)];
const COL = ["#0a84ff", "#30d158", "#ff9f0a", "#bf5af2", "#ff453a", "#64d2ff", "#ffd60a", "#ff6482"];
const SVG = {mute: '<path d="M4 9v6h4l5 4V5L8 9zM17 9l5 6M22 9l-5 6"/>', bin: '<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/>', dir: '<path d="M3 18V6h6l2 2h10v10z"/>'};
const SR = 48000;
// Framed by another page (a dashboard listed in CAMERA_FRAMES): class "embedded", and it may set the theme
// (never saved): the page says {hub: "ready"}, the frame answers {hub: "theme", theme: "light" | "dark" | "auto"}.
if (window.top !== window) {
  document.documentElement.classList.add("embedded");
  fetch("embed.json").then((r) => r.json()).then(({origins}) => {
    addEventListener("message", (e) => {
      if (e.source !== parent || !origins.includes(e.origin) || e.data?.hub !== "theme") return;
      const t = e.data.theme;
      if (t === "light" || t === "dark") document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme;
    });
    origins.forEach((o) => parent.postMessage({hub: "ready"}, o));
  }).catch(() => {});
}
const TAKES_SHOWN = 5;
let allTakes = false;
let ws, S = null, M = null, Mt = 0, seen = true, retry = 300, held = new Map();
const send = (...a) => ws?.readyState === 1 && ws.send(JSON.stringify(a));
window.camera = {send, get state() { return S; }};

// ---- connection: the computer owns everything, this page shows and commands
function connect() {
  ws = new WebSocket(location.href.replace(/^http/, "ws").replace(/[^/]*([?#].*)?$/, "ws"));
  ws.binaryType = "blob";
  ws.onopen = () => { retry = 300; seen = looking(); send("look", seen); };
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return picture(e.data);
    const d = JSON.parse(e.data);
    if (d.m) { M = d.m; Mt = performance.now(); meter(); }
    else if (d.s) { S = d.s; $("#off").hidden = true; paint(); }
    else if (d.toast) toast(d);
    else if (d.pong) camera.pong?.(d.pong[0]);
  };
  ws.onclose = () => { $("#off").hidden = false; setTimeout(connect, retry); retry = Math.min(4000, retry * 2); };
}
// The cameras are only held while this page is in sight (switching tab lets them go).
let inView = true;
const looking = () => inView && !document.hidden;
const look = () => { if (seen !== looking()) { seen = looking(); send("look", seen); } };
new IntersectionObserver((x) => { inView = x.at(-1).isIntersecting; look(); }).observe($("main"));
document.addEventListener("visibilitychange", look);

// ---- picture: the newest one only
let drawing = false, next = null;
const pic = $("#pic"), pctx = pic.getContext("2d");
async function picture(b) {
  next = b;
  if (drawing) return;
  drawing = true;
  while (next) {
    const x = next; next = null;
    try {
      const im = await createImageBitmap(x);
      if (pic.width !== im.width || pic.height !== im.height) { pic.width = im.width; pic.height = im.height; }
      pctx.drawImage(im, 0, 0); im.close(); camera.pictures = (camera.pictures || 0) + 1;
    } catch {}
  }
  drawing = false;
}

// ---- controls
const usable = (el, v) => { if (el.disabled === v) el.disabled = !v; };
const text = (el, t) => { if (el.textContent !== t) el.textContent = t; };
const show = (el, v) => { if (el.hidden === v) el.hidden = !v; };
function options(el, items, cur, none) {
  let list = items.length ? items : [["", none]];
  if (cur && !list.some((x) => x[0] === cur)) list = [...list, [cur, cur.replace(/^v4l2:/, "") + " (not plugged in)"]];
  const key = JSON.stringify(list);
  if (el.dataset.k !== key) {
    el.dataset.k = key;
    el.replaceChildren(...list.map(([v, l]) => new Option(l, v ?? "")));
  }
  if (el !== document.activeElement || el.value !== (cur ?? "")) el.value = cur ?? "";
}
const keep = (el, v) => { if (document.activeElement !== el && !(held.get(el) > performance.now()) && el.value !== String(v)) el.value = v; };
function slider(el, f) {
  let t = 0, p = null;
  el.addEventListener("input", () => {
    held.set(el, performance.now() + 1500);
    clearTimeout(p);
    const go = () => { t = performance.now(); f(Number(el.value)); };
    performance.now() - t > 60 ? go() : (p = setTimeout(go, 60));
  });
  el.addEventListener("pointerup", () => el.blur());
}
for (const k of ["cam", "cam2", "mic", "mic2", "out"]) $("#" + k).addEventListener("change", (e) => { send("pick", k, e.target.value || null); e.target.blur(); });
for (const g of $$("[data-set]")) g.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) send("set", g.dataset.set, b.dataset.v); });
for (const c of $$("[data-sw]")) c.addEventListener("change", () => { send("set", c.dataset.sw, c.checked); held.set(c, performance.now() + 600); });
function number(el, f) {
  el.addEventListener("change", () => {
    const v = Math.min(Number(el.max), Math.max(Number(el.min), Number(el.value)));
    if (el.value !== "" && Number.isFinite(v)) { el.value = v; held.set(el, performance.now() + 600); f(v); }
  });
  el.addEventListener("keydown", (e) => { if (e.key === "Enter") el.blur(); });
}
for (const n of $$("[data-num]")) number(n, (v) => send("set", n.dataset.num, Math.round(v)));
number($("#d0"), (v) => send("set_camdelay", 0, v)); number($("#d1"), (v) => send("set_camdelay", 1, v)); number($("#lat"), (v) => send("set_lat", v));
for (const v of $$("[data-vol]")) slider(v, (x) => send("set", v.dataset.vol, x));
slider($("#gain"), (x) => send("set_gain", x)); slider($("#gain2"), (x) => send("set_gain", x, 1));
for (const [id, ...c] of [["swap", "swap"], ["dir", "show_dir"], ["markb", "mark"], ["pauseb", "pause"], ["press", "press"], ["play", "toggle_play"],
  ["undo", "undo"], ["clear", "clear"], ["save", "save"]]) $("#" + id).addEventListener("click", () => send(...c));
const film = () => send("film", !S.filming);
for (const x of ["#film", "#bigfilm"]) $(x).addEventListener("click", film);
for (const t of $$("[data-tab]")) t.addEventListener("click", () => send("set", "tab", t.dataset.tab));
$(".tabs").addEventListener("keydown", (e) => { if (/^Arrow(Left|Right)$/.test(e.key) && S) { const k = S.c.tab === "loop" ? "camera" : "loop"; send("set", "tab", k); $("#tab-" + k).focus(); } });
const dialog = (id) => { const d = $("#d-" + id); if (!d.open) d.showModal(); };
for (const b of $$("[data-close]")) b.addEventListener("click", () => b.closest("dialog").close());
for (const d of $$("dialog")) d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
$("#gear").addEventListener("click", () => dialog("settings"));
$("#bcal").addEventListener("click", () => { $("#d-settings").close(); dialog("calibrate"); });
$("#bmeas").addEventListener("click", () => { $("#d-settings").close(); dialog("measure"); });
$("#gocal").addEventListener("click", () => { $("#d-calibrate").close(); send("calibrate"); });
$("#gomeas").addEventListener("click", () => { $("#d-measure").close(); send("measure"); });
$("#open").addEventListener("click", () => {
  $("#saved").replaceChildren(...S.saved.map((n) => { const li = document.createElement("li"), b = document.createElement("button"); b.type = "button"; b.textContent = n;
    b.onclick = () => { $("#d-open").close(); send("load", n); }; li.append(b); return li; }));
  text($("#lose"), !S.saved.length ? "Nothing saved yet. Stack some loops, then press Save." : S.dirty && S.loop.layers.length ? "The loops on screen are not saved: opening others replaces them." : "");
  dialog("open");
});
// ---- a take, played here (the file is served as it is: H.264 and PCM play in Chromium)
let tk = null;
const clock = (s) => s == null ? "" : `${Math.floor(s / 3600) ? Math.floor(s / 3600) + ":" : ""}${String(Math.floor(s % 3600 / 60)).padStart(Math.floor(s / 3600) ? 2 : 1, "0")}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const extra = (x) => { const t = x.filter((f) => f.endsWith(".wav")).length; return [t ? `${t} track${t > 1 ? "s" : ""}` : "", x.includes("markers.txt") ? "markers" : ""].filter(Boolean).join(" · "); };
const size = (b) => b == null ? "" : b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`;
const url = (n, t, dl) => `take/${encodeURIComponent(S.token)}/${encodeURIComponent(n)}` + (t ? "/" + encodeURIComponent(t) : "") + (dl ? "?download" : "");
function openTake(t) {
  const [n, d, b, x] = t; tk = n;
  text($("#tk-name"), n); text($("#tk-info"), [clock(d), size(b), extra(x)].filter(Boolean).join(" · "));
  const m = document.createElement(n.endsWith(".wav") ? "audio" : "video"); m.controls = true; m.preload = "metadata"; m.src = url(n); $("#tk-media").replaceChildren(m);
  const a = (label, href) => Object.assign(document.createElement("a"), {className: "b", href, textContent: label});
  $("#tk-dl").replaceChildren(a("Download the take", url(n, null, true)), ...x.map((f) => a(f.endsWith(".wav") ? f.slice(0, -4) + " track" : "Markers", url(n, f, true))));
  dialog("take");
}
$("#d-take").addEventListener("close", () => { const m = $("#tk-media").firstChild; if (m) { m.pause(); m.removeAttribute("src"); m.load(); } $("#tk-media").replaceChildren(); tk = null; });
$("#tk-show").addEventListener("click", () => tk && send("show_take", tk));
$("#tk-trash").addEventListener("click", () => { if (tk) { send("trash_take", tk); $("#d-take").close(); } });
$("#banner button").addEventListener("click", () => { const c = S?.banner?.cmd; if (c) c[0] === "dialog" ? dialog(c[1]) : send(...c); });
function icon(name, label, cls, f) {
  const b = document.createElement("button"); b.type = "button"; b.className = "b ic " + cls; b.title = label; b.setAttribute("aria-label", label);
  b.innerHTML = `<svg viewBox="0 0 24 24">${SVG[name]}</svg>`; b.onclick = f; return b;
}
function toast(d) {
  const t = document.createElement("div"); t.className = "toast"; const s = document.createElement("span"); s.textContent = d.toast; t.append(s);
  if (d.label) { const b = document.createElement("button"); b.type = "button"; b.className = "b"; b.textContent = d.label; b.onclick = () => { send(...d.cmd); t.remove(); }; t.append(b); }
  $("#toasts").append(t); while ($("#toasts").children.length > 3) $("#toasts").firstChild.remove();
  setTimeout(() => t.remove(), d.label ? 8000 : 6000);
}

// ---- state
const adj = [0, 1].map((i) => {
  const d = document.createElement("div"); d.className = "item"; const n = document.createElement("b"), a = document.createElement("div"); a.className = "acts";
  const mk = (l, f) => { const b = document.createElement("button"); b.type = "button"; b.className = "b"; b.textContent = l; b.onclick = f; a.append(b); return b; };
  mk("Rotate", () => send("turn", i, 1)).title = "Quarter turn"; mk("Flip", () => send("turn", i, 2)).title = "Upside down";
  const m = mk("Mirror", () => send("turn", i, 0, !S.views[i][1])); m.title = "Left and right swapped, in the recording too";
  d.append(n, a); $("#adj").append(d); d.style.marginBottom = "8px";
  return {d, n, m, all: [...a.children]};
});
let takesKey = "";
const rows = new Map();
function paint() {
  const c = S.c, L = S.loop, free = !S.filming && !S.saving, two = c.layout !== "single", loop = c.tab === "loop";
  for (const t of $$("[data-tab]")) { const on = t.dataset.tab === c.tab; t.setAttribute("aria-selected", on); t.tabIndex = on ? 0 : -1; show($("#p-" + t.dataset.tab), on); }
  options($("#cam"), S.cams, c.cam, "Looking for cameras…"); options($("#cam2"), S.cams, c.cam2, "…"); options($("#mic"), S.mics, S.mic, "No microphone"); options($("#out"), S.outs, S.out, "No output");
  options($("#mic2"), [["", "None"], ...S.mics.filter((x) => x[0] !== S.mic)], S.mic2, "None"); usable($("#mic2"), free && !L.rec);
  text($("#soundwhy"), {raw: "The sound as it came in, only kept from clipping.", music: "Evened out to −14 LUFS, the level Spotify and YouTube play at, peaks under −1 dB.",
    podcast: "Low rumble cut, voice evened out, −16 LUFS as Apple Podcasts asks."}[c.sound] + (c.sound === "raw" ? "" : " The untouched tracks are kept next to the take."));
  show($("#lv2"), !!S.mic2); text($("#room"), S.room ? "· " + S.room : "");
  for (const g of $$("[data-set]")) for (const b of g.children) {
    b.setAttribute("aria-pressed", c[g.dataset.set] === b.dataset.v); usable(b, g.dataset.set === "mode" ? !L.layers.length : free);
  }
  for (const s of $$("[data-sw]")) if (!(held.get(s) > performance.now())) s.checked = c[s.dataset.sw];
  for (const n of $$("[data-num]")) { keep(n, c[n.dataset.num]); usable(n, n.dataset.num === "bars" || !L.layers.length); }
  for (const v of $$("[data-vol]")) keep(v, c[v.dataset.vol]);
  for (const id of ["cam", "cam2", "swap"]) usable($("#" + id), free);
  usable($("#mic"), free && !L.rec && !S.calib); usable($("#out"), !L.rec && !S.calib);
  show($("#row2"), two);
  adj.forEach((a, i) => {
    const id = c[i ? "cam2" : "cam"], on = !!id && (!i || two); show(a.d, on); if (!on) return;
    text(a.n, (S.cams.find((x) => x[0] === id) || ["", ""])[1]); a.m.setAttribute("aria-pressed", S.views[i][1]); a.m.classList.toggle("on", S.views[i][1]); a.all.forEach((b) => usable(b, free));
  });
  show(pic, S.live); show($("#nocam"), !c.cam && S.ready && !loop && !(L.base && L.playing)); text($("#camtext"), S.camtext); show($("#camtext"), !!S.camtext);
  usable($("#gain2"), !!S.gain2); if (S.gain2) { keep($("#gain2"), S.gain2[0]); text($("#gainv2"), S.gain2[1]); } else text($("#gainv2"), "");
  usable($("#gain"), !!S.gain); if (S.gain) { keep($("#gain"), S.gain[0]); text($("#gainv"), S.gain[1]); } else text($("#gainv"), "");
  const k = JSON.stringify([S.takes, allTakes]);
  if (k !== takesKey) {
    takesKey = k;
    const older = S.takes.length - TAKES_SHOWN;
    $("#oldtakes").hidden = older <= 0; text($("#oldtakes"), allTakes ? "Show the latest only" : `Show ${older} older take${older > 1 ? "s" : ""}`);
    $("#oldtakes").setAttribute("aria-expanded", allTakes); $("#oldtakes").onclick = () => { allTakes = !allTakes; paint(); };
    $("#takes").replaceChildren(...(S.takes.length ? (allTakes ? S.takes : S.takes.slice(0, TAKES_SHOWN)).map((t) => {
      const [n, d, sz, x] = t, li = document.createElement("li"), b = document.createElement("button"); b.type = "button"; b.className = "name"; b.title = "Play here";
      const nm = document.createElement("span"), meta = document.createElement("small"); nm.textContent = n.replace(/\.(mov|wav|mp4|mkv)$/, "") + (n.endsWith(".wav") ? " (sound)" : "");
      meta.textContent = [clock(d), size(sz), extra(x)].filter(Boolean).join(" · "); b.append(nm, meta); b.onclick = () => openTake(t);
      li.append(b, icon("dir", "Show in its folder, on the computer", "", () => send("show_take", n)), icon("bin", "Move to the trash", "del", () => send("trash_take", n))); return li;
    }) : [Object.assign(document.createElement("li"), {className: "none", textContent: "Nothing recorded yet."})]));
  }
  const b = S.banner; show($("#banner"), !!b); if (b) { text($("#banner span"), b.text); show($("#banner button"), !!b.label); text($("#banner button"), b.label || ""); }
  show($("#film"), loop || S.filming); $("#film").classList.toggle("on", S.filming); show($("#markb"), S.filming && !S.measuring);
  text($("#markb span"), S.marks ? `Marker ${S.marks + 1}` : "Marker");
  show($("#pauseb"), S.filming && !S.measuring); text($("#pauseb span"), S.paused ? "Go on" : "Pause"); $("#pauseb").classList.toggle("on", !!S.paused);
  for (const x of ["#film", "#bigfilm"]) usable($(x), !S.saving && !S.measuring);
  show($("#tempo"), c.mode === "tempo"); show($("#empty"), !L.layers.length);
  text($("#hint"), S.calib ? "Measuring, keep the earpiece on the microphone…" : L.hint); text($("#press span"), L.main); $("#press").className = "big " + L.css;
  usable($("#press"), !S.calib); text($("#play span"), L.playing ? "Stop" : "Play"); text($("#undo span"), L.rec ? "Cancel take" : "Undo");
  for (const x of ["#play", "#undo", "#clear", "#save"]) usable($(x), L.layers.length > 0);
  show($("#l-d0"), S.delays[0] != null); show($("#l-d1"), S.delays[1] != null); if (S.delays[0] != null) keep($("#d0"), S.delays[0]); if (S.delays[1] != null) keep($("#d1"), S.delays[1]);
  usable($("#bmeas"), S.measurable); text($("#measwhy"), S.measurable ? "" : "Show one camera, with its picture on screen, to measure."); usable($("#bcal"), !L.rec && free && !!S.out);
  keep($("#lat"), Math.round(S.lat)); text($("#latinfo"), S.latknown ? "Measured or set for this microphone and output" : "Estimated: calibrate so that stacked loops fall exactly in place");
  layers(L.layers); record();
}
function layers(list) {
  for (const [id, r] of rows) if (!list.some((l) => l.id === id)) { r.li.remove(); rows.delete(id); }
  list.forEach((l, i) => {
    let r = rows.get(l.id);
    if (!r) {
      const li = document.createElement("li"), top = document.createElement("div"), b = document.createElement("b"), v = document.createElement("input"), w = document.createElement("canvas");
      li.className = "item lay"; top.className = "top"; Object.assign(v, {type: "range", min: 0, max: 1.5, step: .05}); v.setAttribute("aria-label", "Volume"); slider(v, (x) => send("vol", l.id, x));
      const m = icon("mute", "Mute", "", () => send("mute", l.id)); top.append(b, v, m, icon("bin", "Delete this layer", "del", () => send("delete", l.id))); li.append(top, w);
      r = {li, b, v, m, w}; rows.set(l.id, r);
    }
    if ($("#layers").children[i] !== r.li) $("#layers").insertBefore(r.li, $("#layers").children[i] || null);
    r.l = l; text(r.b, `${l.n} · ${l.name}`); keep(r.v, l.vol); usable(r.v, l.ready); usable(r.m, l.ready);
    r.m.classList.toggle("on", l.mute); r.m.setAttribute("aria-pressed", l.mute); r.m.title = l.n < 10 ? `Mute (${l.n})` : "Mute"; r.li.classList.toggle("muted", l.mute);
  });
}
function record() {
  const s = M?.film, t = s == null ? "" : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
  const l = S.saving ? "Saving…" : S.measuring ? `Measuring… ${t}` : S.filming ? `Stop  ${t}` : S.c.cam ? "Record" : "Record sound";
  text($("#film span"), l); text($("#bigfilm span"), l); show($("#rectag"), S.filming); text($("#rectag span"), S.paused ? `Paused  ${t}` : t);
}
function meter() {
  $(".bar i").style.transform = `scaleX(${M.lvl})`; if (M.lvl2 != null) { $("#lv2 .bar i").style.transform = `scaleX(${M.lvl2})`; $("#lvl2").classList.toggle("clip", M.clip2); text($("#lvl2"), M.clip2 ? "Too loud, lower the gain" : "Second mic level"); } $("#lvl").classList.toggle("clip", M.clip); text($("#lvl"), M.clip ? "Too loud, lower the gain" : "Mic level");
  if (S) record();
}

// ---- ring and waves, between two messages the timeline runs on
function fit(c) {
  const d = devicePixelRatio, w = Math.round(c.clientWidth * d), h = Math.round(c.clientHeight * d);
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  const x = c.getContext("2d"); x.setTransform(d, 0, 0, d, 0, 0); x.clearRect(0, 0, w, h); return [x, w / d, h / d];
}
function frame() {
  requestAnimationFrame(frame);
  if (!S || !M || !looking()) return;
  const L = S.loop, t = M.t + (L.playing || L.rec ? Math.min(300, performance.now() - Mt) * SR / 1000 : 0);
  ring(L, t);
  if (S.c.tab === "loop") for (const r of rows.values()) wave(r, L, t);
}
function wave(r, L, t) {
  const [x, w, h] = fit(r.w), l = r.l, n = l.env.length; if (!n) return;
  x.fillStyle = l.ready ? COL[l.col] : "#ff453a";
  for (let i = 0; i < n; i++) { const y = Math.max(1.5, l.env[i] * (h - 4)); x.fillRect(i * w / n, (h - y) / 2, Math.max(1, w / n - 1), y); }
  if (l.ready && L.playing) { x.fillStyle = getComputedStyle(document.body).color; x.fillRect((((t - l.off) % l.len + l.len) % l.len) / l.len * w - 1, 0, 2, h); }
}
function ring(L, t) {
  const [x, w, h] = fit($("#ring")), live = S.live, base = L.base;
  if (S.c.tab !== "loop" && !(base && L.playing)) return;
  if (live && !base && !L.rec) return;
  const R = Math.min(w, h) * (live ? .11 : .34), cx = live ? w - R - 24 : w / 2, cy = live ? h - R - 24 : h / 2;
  const arc = (a, b, s) => { x.beginPath(); x.strokeStyle = s; x.arc(cx, cy, R, a, b); x.stroke(); };
  if (live) { x.fillStyle = "rgba(0,0,0,.6)"; x.beginPath(); x.arc(cx, cy, R + 12, 0, 7); x.fill(); }
  x.lineWidth = Math.max(8, R * .1); x.lineCap = "round"; arc(0, 7, "rgba(255,255,255,.16)");
  const c = L.rec && !L.armed ? "#ff453a" : L.rec ? "#ff9f0a" : "#0a84ff"; let s = "";
  if (base && L.playing) {
    if (t >= 0) arc(-Math.PI / 2, -Math.PI / 2 + Math.max(.02, t % base / base * 2 * Math.PI), c);
    if (t < 0 && L.beatlen) s = -t <= L.beatlen * S.c.beats ? String(Math.ceil(-t / L.beatlen)) : "…";
    else if (L.beatlen) s = String(Math.floor(t % base / L.beatlen % S.c.beats) + 1);
  } else if (L.rec) { arc(0, 7, c); s = (Math.max(0, t) / SR).toFixed(1); }
  s ||= base ? `${(base / SR).toFixed(1)} s` : live ? "" : "Ready";
  x.fillStyle = "#fff"; x.font = `700 ${R * (s.length > 4 ? .42 : .6)}px InterVar,sans-serif`; x.textAlign = "center"; x.textBaseline = "middle"; x.fillText(s, cx, cy + R * .03);
}

// ---- keys
addEventListener("keydown", (e) => {
  if (!S || e.ctrlKey || e.altKey || e.metaKey || document.querySelector("dialog[open]")) return;
  const f = document.activeElement, num = f?.matches?.("input[type=number]"), go = e.code === "Space" || e.key === "PageDown";
  if (num && !go) return;
  if (f?.matches?.("select") && !go) return;
  const mark = () => S.filming && send("mark"), pause = () => S.filming && send("pause");
  const K = S.c.tab === "camera" ? {" ": film, PageDown: film, v: film, k: mark, p: pause} :
    {k: mark, p: pause, " ": () => send("press"), PageDown: () => send("press"), Enter: () => send("toggle_play"), PageUp: () => send("toggle_play"), Backspace: () => send("undo"), Delete: () => send("clear"), m: () => send("metro"), v: film};
  const d = S.c.tab === "loop" && /^Digit[1-9]$/.test(e.code) ? Number(e.code[5]) : 0;
  const k = K[e.key.length === 1 ? e.key.toLowerCase() : e.key] || (d && (() => send("mute_n", d)));
  if (!k || (e.key === "Enter" && f?.matches?.("button,a"))) return;
  e.preventDefault(); if (e.repeat) return;
  if (num || f !== document.body) f.blur();      // a number being typed is kept, then the key acts
  k();
}, true);
// a button keeps Space for itself on keyup: the key above already acted
addEventListener("keyup", (e) => { if (e.code === "Space" && document.activeElement?.matches?.("button,input[type=checkbox]") && !document.querySelector("dialog[open]")) e.preventDefault(); }, true);
addEventListener("pointerup", () => setTimeout(() => { if (document.activeElement?.matches?.("button") && !document.querySelector("dialog[open]")) document.activeElement.blur(); }));

connect(); requestAnimationFrame(frame);
