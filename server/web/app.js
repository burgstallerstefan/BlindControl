"use strict";
const $ = (s, r = document) => r.querySelector(s);
const kiosk = new URLSearchParams(location.search).has("kiosk");
document.body.classList.toggle("kiosk", kiosk);
const capture = (t, e) => { try { t.setPointerCapture(e.pointerId); } catch {} }; // weitergereichte Beruehrungen kennt der Browser nicht
if (kiosk && parent !== window) setInterval(() => parent.postMessage("arx", "*"), 5000); // Lebenszeichen fuer gedreht.html
const DAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
let S = null, version = null;

/* Baut Elemente ohne innerHTML, damit Geraetenamen nie als HTML gelten */
function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k in e) e[k] = v; else e.setAttribute(k, v);
  }
  e.append(...kids.filter(k => k != null && k !== false));
  return e;
}
function icon(id) {
  const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg"), u = document.createElementNS(ns, "use");
  u.setAttribute("href", "#i-" + id); s.append(u); return s;
}
let toastT;
function toast(t) {
  $("#toast").textContent = t; $("#toast").classList.add("show");
  clearTimeout(toastT); toastT = setTimeout(() => $("#toast").classList.remove("show"), 4500);
}
// Wer schon als nicht erreichbar gemeldet ist, braucht nicht bei jedem Befehl noch einen Hinweis
const gone = f => S?.blinds.some(b => b.online === false && f(b));
async function api(method, path, data) {
  let r, d;
  try {
    r = await fetch("/api/" + path, { method, headers: { "Content-Type": "application/json" }, body: data === undefined ? undefined : JSON.stringify(data) });
    d = await r.json();
  } catch { toast("Main-Pi nicht erreichbar"); return null; }
  if (!r.ok) { if (!/^blinds\/[^/]+\/(open|close|stop|position)$/.test(path) || !gone(b => path.startsWith(`blinds/${b.id}/`))) toast(d.error || "Fehler"); return null; }
  const fresh = (d.failed || []).filter(t => !gone(b => t.startsWith(label(b) + ": ")));
  if (fresh.length) toast("Nicht erreicht: " + fresh.join(", "));
  return d;
}

/* ---------- Dialog und Bildschirmtastatur ---------- */
const dlg = $("#dlg"), form = $("#dlg form");
let onLeave = null; // z. B. eine laufende Zeitmessung anhalten
function clearDialog() {
  const f = onLeave; onLeave = null; f?.();
  $("#kbd").hidden = true; form.classList.remove("kbd-open"); document.body.append($("#kbd")); form.replaceChildren();
}
function dialog(title, content, buttons) {
  clearDialog();
  form.replaceChildren(el("h2", { tabIndex: -1, autofocus: true }, title), ...content,
    el("div", { class: "end" }, el("button", { type: "button", onclick: () => dlg.close() }, "Abbrechen"), ...buttons));
  if (!dlg.open) dlg.showModal();
  dlg.scrollTop = 0; // der vorige Dialog war vielleicht weiter unten
}
form.addEventListener("submit", e => { e.preventDefault(); $(".primary", form)?.click(); });
// Das Ereignis kommt verzoegert: Ist inzwischen der naechste Dialog offen, darf er nicht geleert werden
dlg.addEventListener("close", () => { if (!dlg.open) clearDialog(); });
function confirmBox(title, text, yes, fn) {
  dialog(title, [el("p", {}, text)], [el("button", { type: "button", class: "primary", onclick: () => { dlg.close(); fn(); } }, yes)]);
}
function field(label, props) {
  const i = el("input", { autocomplete: "off", spellcheck: false, ...props });
  return [el("label", { class: "f" }, el("span", {}, label), i), i];
}
let target = null, shift = false, signs = false;
function drawKeyboard() {
  const rows = target.inputMode === "decimal" ? ["123", "456", "789", ",0⌫"]
    : signs ? ["1234567890", "!\"§$%&/()=?", "+*#'-_.:,;", "@€<>|\\[]{}⌫", "~^`´° ⇄"]
    : ["1234567890", "qwertzuiopü", "asdfghjklöä", "⇧yxcvbnmß⌫", "-_. ⇄"];
  const label = k => k === " " ? "Leer" : k === "⇄" ? (signs ? "ABC" : "#+=") : shift && !signs && k !== "ß" ? k.toUpperCase() : k;
  const press = k => {
    if (k === "⇧") { shift = !shift; return drawKeyboard(); }
    if (k === "⇄") { signs = !signs; return drawKeyboard(); }
    if (k === "⌫") target.value = target.value.slice(0, -1);
    else target.value += k === " " ? " " : label(k);
    target.dispatchEvent(new Event("input"));
    if (shift && k !== "⌫") { shift = false; drawKeyboard(); }
  };
  $("#kbd").replaceChildren(...rows.map(r => el("div", {}, ...[...r].map(k => el("button", {
    type: "button", tabIndex: -1, class: k === " " ? "space" : "", onpointerdown: e => { e.preventDefault(); press(k); }
  }, label(k))))));
}
/* Am Touchscreen ohne Tastatur gilt das Fenster dem Browser nicht als aktiv und focusin bleibt aus.
   Deshalb wird die Tastatur beim Antippen direkt geoeffnet. */
function openKeyboard(i) {
  if (!kiosk || i?.tagName !== "INPUT" || i.type === "file" || (i === target && !$("#kbd").hidden)) return;
  target?.classList.remove("typing"); i.classList.add("typing");
  target = i; signs = false; form.classList.add("kbd-open"); shift = !target.value && target.type === "text" && !target.inputMode;
  form.append($("#kbd")); $("#kbd").hidden = false; drawKeyboard();
  target.scrollIntoView({ block: "start" });
}
document.addEventListener("focusin", e => openKeyboard(e.target));
const secs = i => parseFloat(String(i.value).replace(",", ".")) || undefined;

/* ---------- Navigation ---------- */
function show(v) {
  for (const s of ["home", "plans", "cal", "setup"]) $("#" + s).hidden = s !== v;
  document.querySelectorAll("nav button").forEach(b => b.classList.toggle("on", b.dataset.view === v));
  $("#page").scrollTo(0, 0);
}
document.querySelectorAll("[data-view]").forEach(b => b.onclick = () => show(b.dataset.view));

/* ---------- Sperrbildschirm (nur am Touchscreen) ---------- */
const lock = $("#lock"), MODES = { both: "Alles im Wechsel", photos: "Nur Fotos", weather: "Nur Wetter", calendar: "Nur Kalender", clock: "Nur Uhr", black: "Bildschirm schwarz" };
let touched = Date.now(), photoNo = -1, photoT, turn = "", slideNo = 0;
/* Abwechselnd: ein Foto mit kleiner Uhr, die grosse Uhr mit Wetter, die naechsten Termine, dann das naechste Foto */
function nextSlide() {
  clearTimeout(photoT);
  const m = S.screen.mode, list = ["both", "photos"].includes(m) && S.sun.sky !== "night" ? S.photos : [];
  const kinds = [list.length && "photo", (m !== "photos" || !list.length) && m !== "calendar" && "clock", ["both", "calendar"].includes(m) && upcoming().length && "cal"].filter(Boolean);
  turn = kinds[(kinds.indexOf(turn) + 1) % kinds.length] || "clock";
  slideNo++;
  photoT = setTimeout(nextSlide, turn === "photo" ? 20000 : turn === "cal" ? 15000 : 12000);
  const [a, b] = [...lock.querySelectorAll(".slide")].sort((x, y) => x.classList.contains("on") - y.classList.contains("on"));
  lock.classList.toggle("cal", turn === "cal");
  if (turn === "cal") drawLockCal();
  if (turn !== "photo") { a.classList.remove("on"); b.classList.remove("on"); lock.classList.remove("photo"); return; }
  photoNo = (photoNo + 1) % list.length;
  const img = new Image(), no = ++slideNo;
  img.onload = () => {
    if (no !== slideNo || lock.hidden) return; // zu spaet geladen, inzwischen ist etwas anderes dran
    // Selbst gezeichnet in Bildschirmgroesse: Der Grafikchip des Pi zeigt grosse Bilder sonst mitunter nur schwarz
    const w = innerWidth, h = innerHeight, iw = img.naturalWidth, ih = img.naturalHeight, tall = iw < ih && w > h, soft = { willReadFrequently: true };
    const back = $("canvas", a).getContext("2d", soft), pic = $(".pic", a), k = tall ? Math.min(w / iw, h / ih) : Math.max(w / iw, h / ih);
    back.drawImage(img, 0, 0, 24, 14); back.fillStyle = "#0000008c"; back.fillRect(0, 0, 24, 14); // stark verkleinert als weicher Hintergrund
    pic.width = w; pic.height = h; // leert auch das vorige Foto
    const c = pic.getContext("2d", soft); c.imageSmoothingQuality = "high";
    c.drawImage(img, (w - iw * k) / 2, (h - ih * k) * (tall ? .5 : .35), iw * k, ih * k);
    a.classList.add("on"); b.classList.remove("on"); lock.classList.add("photo");
  };
  img.src = "/api/photos/" + list[photoNo];
}
function lockOn() {
  if (!lock.hidden || !S) return;
  dlg.close(); show("home"); lock.hidden = false; turn = "";
  drawLock(); nextSlide();
}
function lockOff() { lock.hidden = true; clearTimeout(photoT); touched = Date.now(); }
function drawLock() {
  if (lock.hidden) return;
  const m = S.screen.mode, w = ["both", "weather"].includes(m) && S.weather;
  lock.classList.toggle("black", m === "black"); lock.classList.toggle("night", S.sun.sky === "night");
  $("#lock-time").textContent = S.clock.text; $("#lock-date").textContent = longDate(); const al = alarms().filter(a => !muted(a)); $("#lock-next").textContent = [al.length ? word(al) : S.update.running && "Update wird eingespielt", $("#next").textContent].filter(Boolean).join(". ");
  const min = +S.clock.text.slice(3); // wandert leicht, damit sich nichts einbrennt
  $(".face", lock).style.transform = `translate(${(min % 5) * 4 - 8}px,${-(min % 4) * 4}px)`;
  if (turn === "cal") drawLockCal();
  if (changed("lockw", [w, S.clock.date])) $("#lock-weather").replaceChildren(...(w ? [
    el("div", {}, el("div", { class: "nowt" }, icon(w.icon), `${w.temp}°`), w.text),
    ...w.days.filter(d => d.date > S.clock.date).slice(0, 3).map(d => el("div", { class: "d" }, new Date(d.date + "T12:00").toLocaleDateString("de-AT", { weekday: "short" }), icon(d.icon), `${d.max}° / ${d.min}°`))] : []));
}
lock.addEventListener("click", lockOff); // erst beim Loslassen, damit der Tipp nichts darunter ausloest
/* Touch einstellen: Vier Ecken antippen, daraus entsteht eine affine Korrektur in Anteilen des ungedrehten Bildschirms */
let calib = null;
const grad = () => parent === window ? 0 : S?.screen.rotate || (innerWidth > innerHeight ? 180 : 90);
const toPanel = (x, y) => { const u = x / innerWidth, v = y / innerHeight; return { 0: [u, v], 90: [v, 1 - u], 180: [1 - u, 1 - v], 270: [1 - v, u] }[grad()]; };
const fromPanel = (p, q) => { const [u, v] = { 0: [p, q], 90: [1 - q, p], 180: [1 - p, 1 - q], 270: [q, 1 - p] }[grad()]; return [u * innerWidth, v * innerHeight]; };
const affine = ([a, b, c, d, e, f], p, q) => [a * p + b * q + c, d * p + e * q + f];
const clampTo = (v, max) => Math.max(0, Math.min(max - 1, v));
function corrected(x, y) {
  const t = S?.screen.touch;
  if (!t) return [x, y];
  const [u, v] = fromPanel(...affine(t, ...toPanel(x, y)));
  return [clampTo(u, innerWidth), clampTo(v, innerHeight)];
}
function fit(from, to) { // kleinste Quadrate
  const solve = k => {
    const m = [0, 1, 2].map(i => [0, 1, 2, 3].map(j => from.reduce((s, [p, q], n) => { const r = [p, q, 1, to[n][k]]; return s + r[i] * r[j]; }, 0)));
    for (let i = 0; i < 3; i++) for (let r = 0; r < 3; r++) if (r !== i) { const g = m[r][i] / m[i][i]; for (let j = 0; j < 4; j++) m[r][j] -= g * m[i][j]; }
    return m.map((r, i) => r[3] / r[i]);
  };
  return [...solve(0), ...solve(1)];
}
function calibrate(hint) {
  const spots = [[.1, .12], [.9, .12], [.9, .88], [.1, .88], [.5, .5]], got = [], box = $("#calib");
  let raw = [], timer, idle, at = Date.now();
  const end = text => { clearTimeout(timer); clearTimeout(idle); calib = null; box.hidden = true; if (text) toast(text); };
  const next = () => {
    const [u, v] = spots[got.length];
    $("i", box).style.left = u * 100 + "%"; $("i", box).style.top = v * 100 + "%";
    $("p", box).textContent = `${hint ? hint + " " : ""}Tipp genau auf die Mitte des Kreuzes (${got.length + 1} von ${spots.length}).`;
    raw = []; at = Date.now();
    clearTimeout(idle); idle = setTimeout(() => end("Touch nicht verändert"), 30000);
  };
  const take = () => {
    const mid = k => raw.map(r => r[k]).sort((a, b) => a - b)[raw.length >> 1], [u, v] = spots[got.length], x = mid(0), y = mid(1);
    if (Math.hypot(x / innerWidth - u, y / innerHeight - v) > .25) { hint = "Das war zu weit daneben."; return next(); }
    hint = ""; got.push(toPanel(x, y));
    if (got.length < spots.length) return next();
    const want = spots.map(([a, b]) => toPanel(a * innerWidth, b * innerHeight)), t = fit(got.slice(0, 4), want.slice(0, 4)), [p, q] = affine(t, ...got[4]);
    if (Math.hypot(p - want[4][0], q - want[4][1]) > .04) { end(); return calibrate("Das war noch ungenau, bitte noch einmal."); }
    end(); api("PUT", "screen", { touch: t }).then(r => r && toast("Touch ist eingestellt"));
  };
  calib = (type, x, y) => {
    touched = Date.now();
    if (at + 400 > Date.now()) return; // der vorige Tipp klingt noch nach
    clearTimeout(timer);
    if (type === "down" || type === "move") raw.push([x, y]);
    else if (raw.length) timer = setTimeout(take, 200);
  };
  box.hidden = false; next();
}
$("#do-touch").hidden = !kiosk;
$("#do-touch").onclick = () => calibrate();
const trail = []; // Rohdaten der letzten Beruehrungen fuer die Diagnose
/* Druckempfindliche Displays zittern, verlieren den Finger beim Wischen fuer Augenblicke und springen einzelne Male.
   Der Browser macht daraus falsche Klicks. Am Touchscreen entscheidet deshalb die App, was Tippen, Ziehen und Schieben ist.
   Bei gedrehtem Bildschirm liefert gedreht.html die Beruehrungen fertig umgerechnet. */
if (kiosk) {
  const LIFT = 120, NEAR = 20, JUMP = 80; // ms ohne Finger, die noch dazugehoeren; px bis zum Schieben; px, die nur ein Ausreisser springt
  let g = null, glide = 0, lifted = 0, slid = -1e4, lastTouch = -1e4;
  const fire = (t, type, x, y) => t.dispatchEvent(new (type === "click" ? MouseEvent : PointerEvent)(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, pointerId: 1, isPrimary: true }));
  const box = t => { // was sich an dieser Stelle schieben laesst
    for (; t; t = t.parentElement) {
      const s = getComputedStyle(t);
      if (s.touchAction === "none") return null;
      if (/auto|scroll/.test(s.overflowY) && t.scrollHeight > t.clientHeight + 1) return t;
    }
    return null;
  };
  const roll = (b, v) => { b.scrollTop -= v; if (Math.abs(v *= .95) > .5) glide = requestAnimationFrame(() => roll(b, v)); };
  const finish = () => { // der Finger ist wirklich weg
    clearTimeout(lifted);
    const o = g; g = null;
    if (!o) return;
    if (o.slide) { slid = performance.now(); if (o.end - o.at < 80) roll(o.box, Math.max(-60, Math.min(60, o.v * 16))); return; }
    fire(o.t, "pointerup", o.x, o.y);
    if (o.far > NEAR || o.end - o.time > 1200 || (o.box && Math.abs(o.y - o.y0) > 12)) return; // zuletzt: ein kurzer Ansatz zum Schieben
    const t = o.t.isConnected ? o.t : document.elementFromPoint(o.x0, o.y0); // inzwischen neu gezeichnet
    if (!t || t.closest(":disabled")) return;
    const i = t.closest("input") || t.closest("label")?.control;
    if (i) { i.focus(); openKeyboard(i); }
    fire(t, "click", o.x0, o.y0);
  };
  const move = (x, y, now) => {
    if (Math.hypot(x - g.x, y - g.y) > JUMP && !g.odd) return g.odd = true; // erst glauben, wenn es dabei bleibt
    g.odd = false;
    g.far = Math.max(g.far, Math.hypot(x - g.x0, y - g.y0));
    if (!g.slide && g.box && Math.abs(y - g.y0) > NEAR) { fire(g.t, "pointercancel", x, y); g.slide = true; g.y = y; }
    if (g.slide) { g.box.scrollTop -= y - g.y; g.v = .6 * g.v + .4 * (y - g.y) / Math.max(1, now - g.at); }
    else fire(g.t, "pointermove", x, y);
    g.x = x; g.y = y; g.at = now;
  };
  const finger = (type, x, y) => {
    if (calib) return calib(type, x, y);
    if (x != null) [x, y] = corrected(x, y);
    const now = performance.now();
    if ($("#kbd").hidden) { trail.push([Math.round(now), type, Math.round(x), Math.round(y)].join(" ")); if (trail.length > 2500) trail.splice(0, 500); } // nie, was getippt wird
    if (type === "down") {
      clearTimeout(lifted);
      if (g && Math.hypot(x - g.x, y - g.y) < (g.key ? 25 : 150)) { if (g.slide) { g.x = x; g.y = y; g.at = now; } else move(x, y, now); return; } // nur kurz verloren
      finish();
      cancelAnimationFrame(glide);
      const t = document.elementFromPoint(x, y);
      if (!t) return;
      const key = !!t.closest("#kbd"), b = key ? null : box(t); // schnelles Tippen verschluckt keine Taste
      g = { t, key, x, y, x0: x, y0: y, time: now, at: now, far: 0, v: 0, box: b, slide: !!b && now - slid < 300 }; // gleich nach dem Schieben wird weitergeschoben
      if (!g.slide) fire(t, "pointerdown", x, y);
    } else if (!g) return;
    else if (type === "move") move(x, y, now);
    else if (type === "up") { g.end = now; clearTimeout(lifted); lifted = setTimeout(finish, LIFT); }
    else { clearTimeout(lifted); if (!g.slide) fire(g.t, "pointercancel", g.x, g.y); g = null; }
  };
  if (parent !== window) addEventListener("message", e => {
    if (e.source !== parent || !e.data?.glas) return;
    const { glas, x, y, dy } = e.data;
    if (glas !== "wheel") return finger(glas, x, y);
    const b = box(document.elementFromPoint(x, y)); if (b) b.scrollTop += dy;
  });
  const own = (type, fn) => addEventListener(type, e => { if (!e.isTrusted) return; e.preventDefault(); lastTouch = Date.now(); fn(e); }, { capture: true, passive: false });
  own("touchstart", e => finger(e.touches.length > 1 ? "cancel" : "down", e.changedTouches[0].clientX, e.changedTouches[0].clientY));
  own("touchmove", e => finger("move", e.touches[0].clientX, e.touches[0].clientY));
  own("touchend", () => finger("up"));
  own("touchcancel", () => finger("cancel"));
  const drop = e => { e.stopImmediatePropagation(); e.preventDefault(); }; // was der Browser selbst daraus macht, gilt nicht
  for (const t of ["pointerdown", "pointermove", "pointerup", "pointercancel"]) addEventListener(t, e => { if (e.isTrusted && e.pointerType === "touch") drop(e); }, true);
  for (const t of ["mousedown", "mouseup", "click"]) addEventListener(t, e => { if (e.isTrusted && Date.now() - lastTouch < 700) drop(e); }, true);
}
if (kiosk) {
  for (const t of ["pointerdown", "keydown"]) addEventListener(t, () => touched = Date.now(), true);
  addEventListener("keydown", () => { if (!lock.hidden) lockOff(); });
  setInterval(() => {
    const idle = Date.now() - touched;
    if (!S || S.job.running) return;
    if (S.screen.after && idle > S.screen.after * 6e4) lockOn();
    else if (idle > 3e5 && lock.hidden && $("#home").hidden) { dlg.close(); show("home"); }
  }, 1000);
}
function screenDialog() {
  const sc = S.screen, mode = new Set([sc.mode]), after = new Set([sc.after]), grid = el("div", { class: "photos" });
  const draw = () => grid.replaceChildren(...S.photos.map(n => el("button", { type: "button", "aria-label": "Foto löschen", onclick: () => confirmBox("Foto löschen", "Dieses Foto vom Sperrbildschirm entfernen?", "Löschen", async () => { await api("DELETE", "photos/" + n); S.photos = S.photos.filter(x => x !== n); screenDialog(); }) }, el("img", { src: "/api/photos/" + n, alt: "" }))));
  draw();
  const hint = !S.location ? "Für das Wetter bitte noch den Standort wählen." : !S.weather ? "Wetter gibt es, sobald der Main-Pi Internet hat." : "Wetter: Open-Meteo.com";
  dialog("Sperrbildschirm", [el("h3", {}, "Was wird gezeigt"), chips(Object.entries(MODES), mode, true), el("h3", {}, "Nach welcher Zeit"),
    chips([[0, "Nie"], ...[1, 2, 5, 10, 30].map(m => [m, m + " Min."])], after, true),
    el("h3", {}, S.photos.length ? `Fotos (${S.photos.length}), antippen zum Löschen` : "Fotos"), grid,
    kiosk ? el("p", { class: "muted" }, `Fotos hinzufügen: am Handy im selben WLAN http://${S.net.host} öffnen, dann Einstellungen, Sperrbildschirm.`)
      : el("div", { class: "chips" }, el("button", { type: "button", onclick: () => $("#photo-file").click() }, "Fotos hinzufügen")),
    el("p", { class: "muted" }, `Ein Tipp weckt den Bildschirm auf, ohne etwas zu bedienen. Nachts erscheint nur eine gedimmte Uhr. ${hint}`)],
    [el("button", { type: "button", class: "primary", onclick: async () => { if (await api("PUT", "screen", { mode: [...mode][0], after: [...after][0] })) dlg.close(); } }, "Speichern")]);
}
$("#do-screen").onclick = screenDialog;
/* Fotos schon am Handy verkleinern, das schont den Pi */
$("#photo-file").onchange = async e => {
  const files = [...e.target.files]; e.target.value = "";
  let done = 0;
  for (const f of files) {
    toast(`Foto ${done + 1} von ${files.length} …`);
    const img = new Image(), url = URL.createObjectURL(f);
    try { img.src = url; await img.decode(); } catch { URL.revokeObjectURL(url); toast(`${f.name} kann nicht gelesen werden`); continue; }
    const k = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight)), c = el("canvas", { width: Math.round(img.naturalWidth * k), height: Math.round(img.naturalHeight * k) });
    c.getContext("2d").drawImage(img, 0, 0, c.width, c.height); URL.revokeObjectURL(url);
    if (!await api("POST", "photos", { jpeg: c.toDataURL("image/jpeg", .82).split(",")[1] })) break;
    done++;
  }
  if (done) { toast(done === 1 ? "Foto hinzugefügt" : `${done} Fotos hinzugefügt`); setTimeout(screenDialog, 400); }
};
document.querySelectorAll("[data-all]").forEach(b => b.onclick = () => api("POST", "all/" + b.dataset.all, {}));

/* ---------- Stoerungen ---------- */
const pis = () => [["Main-Pi", S.system.main], ["Repeater", S.repeater ? S.system.repeater : null]].filter(p => p[1]);
const since = s => s < 3600 ? `${Math.floor(s / 60)} min` : s < 172800 ? s < 7200 ? "1 Stunde" : `${Math.floor(s / 3600)} Stunden` : `${Math.floor(s / 86400)} Tage`;
const hotspot = i => i.wlan === "In Ordnung" ? "ShellyAP läuft" : i.wlan ? `ShellyAP läuft nicht: ${i.wlan}` : "Noch nicht bekannt, wird geprüft";
function renderPis() {
  if (!changed("pis", [S.system, S.repeater, S.version])) return;
  const num = v => String(v).replace(".", ",");
  $("#pis").replaceChildren(...pis().map(([name, i]) => el("div", { class: "item pi" }, el("span", {}, el("b", {}, name), i.model && el("small", {}, i.model),
    el("dl", {}, ...[["Temperatur", i.temp != null && `${i.temp} °C`, i.hot], ["Strom", i.model && (i.low ? "Zu schwach" : "In Ordnung"), i.low], ["Hotspot", name === "Repeater" && hotspot(i), i.wlan && i.wlan !== "In Ordnung"], ["Version", i.version && i.version + (i.old && i.version !== S.version ? ", braucht einmal das neue Image" : "")], ["Läuft seit", i.uptime != null && since(i.uptime)],
      ["Speicher frei", i.free != null && `${num(i.free)} von ${num(i.total)} GB`], ["RAM belegt", i.mem != null && `${i.mem} %`], ["IP-Adresse", i.ip || S.net.ip]]
      .filter(r => r[1]).map(([t, v, bad]) => el("div", bad ? { class: "bad" } : {}, el("dt", {}, t), el("dd", {}, v))))))),
    ...(S.repeater ? S.system.repeater ? [] : ["Noch keine Werte erhalten"] : [S.repeater == null ? "Hat sich noch nie gemeldet" : "Nicht verbunden"]).map(t => el("div", { class: "item" }, el("span", {}, el("b", {}, "Repeater"), el("small", {}, t)))));
}
// [Titel, Text, Kennung, Stufe]: Alarm rot (Standard), "warn" gelb, "info" grau und von selbst wieder weg
function alarms() {
  const list = [];
  if (S.repeater === false) list.push(["Repeater", "Nicht verbunden. Ist er eingeschaltet, und steckt das LAN-Kabel? Die Wandtaster gehen weiter.", "repeater"]);
  for (const b of S.blinds.filter(b => b.jam && b.online !== false && !b.error)) list.push([label(b), "Motor klemmt. Der Shelly hat ihn angehalten. Bitte nachsehen, ob etwas im Weg ist, und dann neu fahren.", "klemmt:" + b.id]);
  for (const b of S.blinds.filter(b => b.online === false || b.error)) list.push([label(b), b.online === false ? `${status(b)}. Hat der Shelly Strom? (${b.ip})` : b.error, (b.online === false ? "offline:" : "fehler:") + b.id]);
  if (S.net.ssid && !S.net.wlan && !S.net.lan) list.push(["Internet", `${S.net.ssid} ist nicht erreichbar. Rollläden und Zeitpläne laufen trotzdem.`, "internet", "warn"]);
  for (const [name, i] of pis()) {
    const at = i === S.system.main ? "main" : "repeater";
    if (i.hot) list.push([name, `Zu heiß (${i.temp} °C). Für Luft sorgen, nicht in die Sonne oder ein geschlossenes Gehäuse.`, "hot:" + at, "warn"]);
    if (i.wlan && i.wlan !== "In Ordnung") list.push([name, `Der Hotspot ShellyAP läuft nicht, die Shellys können sich nicht verbinden. Ursache: ${i.wlan}`, "wlan:" + at]);
    if (i.low) list.push([name, "Zu wenig Strom. Netzteil mit 5 V und 2,5 A und ein kurzes Kabel verwenden.", "low:" + at, "warn"]);
  }
  if (!S.clock.ok) list.push(["Uhrzeit", "Nicht bestätigt, Zeitpläne pausieren.", "uhr"]);
  return list;
}
function infos() {
  const list = [], u = S.update.running, r = S.repeater && S.system.repeater;
  if (u) list.push(["Update", `Version ${u} wird gerade eingespielt. Bitte nicht ausschalten. Die Anzeige startet dabei einmal neu.`, "", "info"]);
  else if (S.update.searching) list.push(["Update", "Sucht nach einer neuen Version. Das kann bis zu 5 Minuten dauern.", "", "info"]);
  else if (r && r.wlan && !r.old && r.version && r.version !== S.version) list.push(["Update", `Der Repeater bekommt Version ${S.version}. Bitte nicht ausschalten.`, "", "info"]);
  return list;
}
const word = list => { // Wortwahl nach Stufe
  const n = list.length, all = l => list.every(a => (a[3] || "bad") === l);
  return `${n} ${all("bad") ? n === 1 ? "Störung" : "Störungen" : all("warn") ? n === 1 ? "Warnung" : "Warnungen" : n === 1 ? "Meldung" : "Meldungen"}`;
};
const muted = a => S.muted.includes(a[2]), mute = (keys, on) => api("PUT", "muted", { keys, on });
function openAlarm(on) { $("#alarm-list").hidden = !on; $("#alarm-bar").setAttribute("aria-expanded", String(on)); }
function renderAlarm() {
  const all = alarms().sort((a, b) => (a[3] === "warn") - (b[3] === "warn")), shown = all.filter(a => !muted(a)), hidden = all.length - shown.length, list = [...shown, ...infos()], main = shown.length ? shown : list, seenNow = S.blinds.filter(b => b.online).length, n = S.blinds.length;
  $("#alarm").hidden = !list.length;
  $("#alarm").className = list.some(a => !a[3]) ? "" : list.some(a => a[3] === "warn") ? "warn" : "info";
  $("#alarm-x").hidden = !shown.length;
  if (!list.length) openAlarm(false);
  $("#alarm-text").textContent = main.length === 1 ? `${main[0][0]}: ${main[0][1].split(". ")[0].replace(/\.$/, "")}` : `${word(main)}: ${[...new Set(main.map(a => a[0]))].join(", ")}`;
  if (changed("alarm", list)) $("#alarm-list").replaceChildren(...list.map(([t, d, key, level = "bad"]) => el("div", { class: "item" }, el("i", { class: "dot " + level }), el("span", {}, el("b", {}, t), el("small", {}, d)), key && el("button", { onclick: () => mute([key], true) }, "Ausblenden"))));
  $("nav [data-view=setup]").classList.toggle("fault", hidden > 0);
  $("#faults").hidden = !all.length; $("#do-faults").hidden = !hidden;
  if (changed("faults", [all, S.muted])) $("#faults .group").replaceChildren(...all.map(a => el("div", { class: "item" }, el("i", { class: "dot " + (a[3] || "bad") }), el("span", {}, el("b", {}, a[0]), el("small", {}, a[1])),
    el("button", { onclick: () => mute([a[2]], !muted(a)) }, muted(a) ? "Wieder anzeigen" : "Ausblenden"))));
  const line = (state, t, d) => el("div", { class: "item" }, el("i", { class: "dot " + state }), el("span", {}, el("b", {}, t), el("small", {}, d)));
  const net = S.net.lan || S.net.wlan;
  const radio = S.repeater && S.system.repeater, dead = radio && radio.wlan && radio.wlan !== "In Ordnung";
  if (changed("links", [seenNow, n, S.repeater, net, S.net, radio])) $("#links").replaceChildren(
    line(!n ? "none" : seenNow < n ? "bad" : "", "Shellys", n ? `${seenNow} von ${n} verbunden` : "Noch keine angelegt"),
    line(S.repeater == null ? "none" : S.repeater && !dead ? "" : "bad", "Repeater", S.repeater == null ? "Hat sich noch nie gemeldet" : S.repeater ? `Kabel verbunden. ${radio ? hotspot(radio) : ""}` : "Nicht verbunden"),
    line(net ? "" : S.net.ssid ? "bad" : "none", "Internet", net ? "Verbunden" : "Nicht verbunden, wird nur für Wetter, Uhrzeit und Updates gebraucht"),
    line(S.net.ip ? "" : "none", "App am Handy", S.net.ip ? `Im selben WLAN: http://${S.net.host} oder http://${S.net.ip}` : "Der Main-Pi ist noch nicht im Heimnetz. Unter Internet mit dem WLAN verbinden"));
}
{ // antippen oder herunterziehen
  const bar = $("#alarm-bar"); let y = null, dragged = false;
  bar.onpointerdown = e => { y = e.clientY; dragged = false; capture(bar, e); };
  bar.onpointermove = e => { if (y != null && Math.abs(e.clientY - y) > 24) { dragged = true; openAlarm(e.clientY > y); } };
  bar.onpointerup = bar.onpointercancel = () => y = null;
  $("#alarm-x").onclick = () => mute(alarms().map(a => a[2]), true).then(x => x && toast("Ausgeblendet. Nachlesen unter Einstellungen"));
  bar.onclick = () => { if (!dragged) openAlarm($("#alarm-list").hidden); };
}

/* ---------- Karten ---------- */
const longDate = (w = "long") => new Date(S.clock.date + "T12:00").toLocaleDateString("de-AT", { weekday: w, day: "numeric", month: "long" });
const cards = new Map();
function makeCard(b) {
  const c = { id: b.id, drag: false };
  c.name = el("h3"); c.st = el("div", { class: "st" }); c.shade = el("div", { class: "shade" }); c.out = el("output"); c.dir = el("span", { class: "dir" });
  c.win = el("div", { class: "win" }, c.shade, c.dir, c.out);
  const btn = (a, i, l) => el("button", { class: "b-" + a, "aria-label": l, onclick: () => api("POST", `blinds/${b.id}/${a}`, {}) }, icon(i));
  c.root = el("article", { class: "card" }, el("div", {}, c.name, c.st), c.win,
    el("div", { class: "btns" }, btn("open", "up", "Hoch"), btn("stop", "stop", "Stopp"), btn("close", "down", "Runter")));
  let moved = false, startY = 0;
  const pos = e => {
    const r = c.win.getBoundingClientRect(), p = 100 - (e.clientY - r.top) / r.height * 100;
    return Math.max(0, Math.min(100, Math.round(p / 5) * 5));
  };
  c.win.onpointerdown = e => { c.drag = true; moved = false; startY = e.clientY; capture(c.win, e); };
  c.win.onpointermove = e => {
    if (!c.drag || (!moved && Math.abs(e.clientY - startY) < (kiosk ? 16 : 6))) return;
    moved = true; c.root.classList.add("drag"); paint(c, pos(e));
  };
  c.win.onpointerup = e => {
    if (!c.drag) return;
    c.drag = false; c.root.classList.remove("drag");
    if (moved) api("POST", `blinds/${b.id}/position`, { pos: pos(e) }).then(() => render());
  };
  c.win.onpointercancel = () => { c.drag = false; c.root.classList.remove("drag"); render(); };
  return c;
}
function paint(c, pos) {
  c.shade.style.transform = `translateY(${-(pos ?? 50)}%)`;
  c.out.hidden = pos == null; c.out.textContent = pos == null ? "" : pos + " %";
}
function status(b) {
  if (b.online === false) return b.error && b.error !== "Shelly nicht erreichbar" ? b.error : "Nicht erreichbar";
  if (b.online == null) return "Verbinde …";
  if (b.error) return b.error;
  if (b.profile !== "cover") return "Im Schaltermodus, wird umgestellt …";
  if (b.state === "opening") return "Fährt hoch";
  if (b.state === "closing") return "Fährt runter";
  if (b.state === "calibrating") return "Misst sich ein";
  if (b.jam) return "Motor klemmt";
  return b.pos == null ? (b.calibrated || b.manual ? "Position unbekannt" : "Bitte einmessen") : b.pos >= 99 ? "Offen" : b.pos <= 1 ? "Geschlossen" : "Teilweise offen";
}
function render() {
  if (!S) return;
  $("#time").textContent = S.clock.text;
  $("#date").textContent = longDate("short");
  document.documentElement.dataset.sky = S.sun.sky;
  $("meta[name=theme-color]").content = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  const nx = S.next, when = nx && (nx.in_days === 0 ? "" : nx.in_days === 1 ? "Morgen " : new Date(nx.day + "T12:00").toLocaleDateString("de-AT", { weekday: "long" }) + " ");
  $("#next").textContent = !S.clock.ok ? "Uhrzeit nicht bestätigt, Zeitpläne pausieren" : nx ? `${when}${nx.time}: ${nx.who === "alle" ? "Alle" : nx.who} ${nx.pos === 100 ? "öffnen" : nx.pos === 0 ? "schließen" : `auf ${nx.pos} %`}` : "";
  const ids = new Set(S.blinds.map(b => b.id));
  for (const [id, c] of cards) if (!ids.has(id)) { c.root.remove(); cards.delete(id); }
  for (const b of S.blinds) {
    let c = cards.get(b.id);
    if (!c) { c = makeCard(b); cards.set(b.id, c); $("#cards").append(c.root); }
    c.name.textContent = b.name; c.dir.textContent = dirOf(b); c.st.textContent = status(b);
    c.root.classList.toggle("moving", ["opening", "closing", "calibrating"].includes(b.state));
    c.root.classList.toggle("bad", b.online === false || !!b.error || b.jam || b.profile === "switch");
    c.root.classList.toggle("gone", b.online === false);
    c.root.classList.toggle("unknown", b.pos == null);
    if (!c.drag) paint(c, b.pos);
  }
  const n = S.blinds.length, off = S.blinds.filter(b => b.online === false).length, mv = S.blinds.filter(b => ["opening", "closing"].includes(b.state)).length;
  $("#summary").textContent = [`${n} ${n === 1 ? "Rollladen" : "Rollläden"}`, mv && `${mv} in Bewegung`, off && `${off} nicht erreichbar`].filter(Boolean).join(", ");
  $("#empty").hidden = n > 0; $("#all").hidden = n === 0;
  $("#screen-text").textContent = S.screen.after ? `${MODES[S.screen.mode]}, nach ${S.screen.after} Min.` : "Aus";
  loadCal(); renderCal(); renderAlarm(); renderPis(); drawLock(); renderPlans(); renderSetup();
}
/* Listen nur bei echter Aenderung neu bauen, sonst gehen Beruehrungen verloren */
const seen = {};
function changed(key, data) { const j = JSON.stringify(data); if (seen[key] === j) return false; seen[key] = j; return true; }

/* ---------- Kalender (nur Anzeige) ---------- */
let CAL = [], calRev = null, calBusy = false;
async function loadCal() {
  const rev = S.calendar.rev;
  if (rev === calRev || calBusy) return;
  calBusy = true;
  try { const r = await fetch("/api/calendar"); if (r.ok) { CAL = (await r.json()).entries; calRev = rev; renderCal(); } } catch { /* naechster Versuch mit der naechsten Meldung */ }
  calBusy = false;
  if (calRev === rev && S.calendar.rev !== rev) loadCal();
}
const calTitle = t => (kiosk && t.replace(/\p{Extended_Pictographic}|[\u{1F1E6}-\u{1F1FF}\u{1F3FB}-\u{1F3FF}\uFE0F\u200D]/gu, "").trim()) || t; // der Pi hat keine Schrift fuer Smileys
const calTime = e => e.from && e.to ? `${e.from} – ${e.to}` : e.from || (e.to ? `bis ${e.to}` : "Ganztägig");
const isPast = e => e.date < S.clock.date || (e.date === S.clock.date && !e.more && !!(e.to || e.from) && (e.to || e.from) < S.clock.text);
const upcoming = () => CAL.filter(e => !isPast(e) && (!e.cont || e.date === S.clock.date)); // Mehrtaegiges nur einmal
function calDay(d) {
  const n = Math.round((new Date(d + "T12:00") - new Date(S.clock.date + "T12:00")) / 864e5), t = new Date(d + "T12:00").toLocaleDateString("de-AT", { weekday: "long", day: "numeric", month: "long" });
  return n === 0 ? `Heute, ${t}` : n === 1 ? `Morgen, ${t}` : t;
}
const calRow = e => [el("span", { class: "when" }, calTime(e)), el("i", { class: `dot c${e.cal % 5}`, hidden: S.calendar.list.length < 2 }), el("b", {}, calTitle(e.title))];
function renderCal() {
  const subs = S.calendar.list, bad = subs.find(c => c.error);
  $("#cal-empty").hidden = subs.length > 0; $("#cal-more").hidden = $("#cal-list").hidden = !subs.length;
  $("#cal-text").textContent = !subs.length ? "Google, iCloud und andere abonnieren, nur zum Ansehen" : bad ? `${bad.name}: ${bad.error}` : subs.map(c => c.name).join(", ");
  if (!changed("cal", [CAL, subs, S.clock.date, CAL.filter(e => e.date === S.clock.date && isPast(e)).length])) return;
  const days = [...new Set(CAL.filter(e => e.date >= S.clock.date).map(e => e.date))];
  $("#cal-list").replaceChildren(...subs.filter(c => c.error).map(c => el("div", { class: "note warn" }, el("span", {}, `${c.name}: ${c.error}${c.loaded ? ". Gezeigt wird der letzte Stand." : ""}`))),
    ...(days.length ? days.flatMap(d => [el("h2", {}, calDay(d)), el("div", { class: "group" }, ...CAL.filter(e => e.date === d).map(e => el("div", { class: "item ev" + (isPast(e) ? " past" : "") }, ...calRow(e))))])
      : [el("p", { class: "muted" }, subs.some(c => !c.loaded && !c.error) ? "Termine werden geladen …" : "In den nächsten zwei Monaten gibt es keine Termine.")]));
}
function drawLockCal() {
  const box = $("#lock-cal"), list = upcoming().slice(0, 14);
  if (!list.length) { lock.classList.remove("cal"); return; }
  if (!changed("lockcal", [list, S.clock.date, S.calendar.list.length, innerWidth, innerHeight])) return;
  let day = "";
  box.replaceChildren(...list.flatMap(e => [e.date !== day && el("h3", {}, calDay(day = e.date)), el("div", { class: "ev" }, ...calRow(e))]).filter(Boolean));
  while (box.scrollHeight > box.clientHeight + 1 && box.children.length > 2) box.lastChild.remove(); // nur ganze Zeilen
  if (box.lastChild.tagName === "H3") box.lastChild.remove();
}
function calDialog() {
  const subs = S.calendar.list;
  dialog("Kalender", [el("p", { class: "muted" }, "Nur zum Ansehen. Die Termine kommen alle 15 Minuten neu und erscheinen auch am Sperrbildschirm."),
    subs.length ? el("div", { class: "group" }, ...subs.map(c => el("div", { class: "item" }, el("i", { class: "dot " + (c.error ? "bad" : `c${subs.indexOf(c) % 5}`) }), el("span", {}, el("b", {}, c.name), c.error && el("small", {}, c.error)),
      el("button", { type: "button", onclick: () => confirmBox("Kalender entfernen", `„${c.name}“ hier nicht mehr anzeigen? Im Kalender selbst ändert sich nichts.`, "Entfernen", () => api("DELETE", "calendars/" + c.id)) }, "Entfernen")))) : ""],
    [el("button", { type: "button", class: "primary", onclick: calAdd }, "Abonnieren")]);
}
function calAdd() {
  const [f1, url] = field("Link oder CalDAV-Adresse", { placeholder: "https://…", maxLength: 1000, inputMode: "url", autocapitalize: "off" });
  const [f2, user] = field("Benutzername", { maxLength: 200, inputMode: "email", autocapitalize: "off" }), [f3, pw] = field("Passwort", { maxLength: 200, type: "password" });
  const go = el("button", { type: "button", class: "primary", onclick: async () => {
    if (!url.value.trim()) return toast("Bitte den Link eingeben");
    go.disabled = true; go.textContent = "Wird geholt …";
    const r = await api("POST", "calendars", { url: url.value, user: user.value, password: pw.value });
    go.disabled = false; go.textContent = "Abonnieren";
    if (r && go.isConnected) dlg.close();
    if (r) toast(`„${r.name}“ ist abonniert`);
  } }, "Abonnieren");
  dialog("Kalender abonnieren", [
    kiosk ? el("p", { class: "muted" }, `Am einfachsten geht das am Handy oder PC: http://${S.net.host} öffnen, dann Einstellungen, Kalender. Dort kannst du den Link einfügen.`) : "",
    el("p", { class: "muted" }, "Google: calendar.google.com am PC öffnen, Einstellungen des Kalenders, „Privatadresse im iCal-Format“ kopieren und hier einfügen."), f1,
    el("details", {}, el("summary", {}, "Mit Anmeldung (CalDAV, z. B. iCloud oder Nextcloud)"), el("p", { class: "muted" }, "iCloud: Adresse caldav.icloud.com, dazu deine Apple-ID und ein app-spezifisches Passwort."), f2, f3)], [go]);
}
$("#do-cal").onclick = $("#cal-more").onclick = calDialog; $("#cal-first").onclick = calAdd;

/* ---------- Zeitplaene ---------- */
const posText = p => p === 100 ? "Öffnen" : p === 0 ? "Schließen" : `Auf ${p} %`;
const dayText = d => d.length === 7 ? "Täglich" : d.join() === "0,1,2,3,4" ? "Montag bis Freitag" : d.join() === "5,6" ? "Wochenende" : d.map(i => DAYS[i]).join(", ");
const savePlans = p => api("PUT", "schedules", { schedules: p });
const kind = p => p.when || "time";
const FACING = [[0, "Norden"], [45, "Nordosten"], [90, "Osten"], [135, "Südosten"], [180, "Süden"], [225, "Südwesten"], [270, "Westen"], [315, "Nordwesten"]];
const facingText = f => FACING.find(x => x[0] === f)?.[1];
// Kurz dazugesetzt, damit zwei Fenster gleich heissen duerfen; steht sie schon im Namen, nicht doppelt
const dirOf = b => { const d = facingText(b.facing)?.slice(0, -2); return d && !b.name.toLowerCase().split(/[\s-]+/).includes(d.toLowerCase()) ? d : ""; };
const label = b => dirOf(b) ? `${b.name} ${dirOf(b)}` : b.name;
/* Angeordnet wie auf der Windrose, Norden oben */
const compass = sel => { const c = chips([315, 0, 45, 270, null, 90, 225, 180, 135].map(d => [d, d == null ? "Egal" : facingText(d)]), sel, true); c.classList.add("compass"); return c; };
/* Himmelsrichtung eines Fensters; get() liefert Grad oder null */
function facingField(b) {
  const sel = new Set([b.facing ?? null]);
  return [[el("h3", {}, "Wohin schaut das Fenster?"), el("p", { class: "muted" }, b.sun?.length ? `Heute scheint die Sonne hier ${b.sun.map(x => x.replace("–", " bis ")).join(" und ")}.` : "Für Zeitpläne nach Himmelsrichtung oder Sonnenstand. Kompass am Handy: vom Zimmer aus nach draußen halten."),
    compass(sel)], () => [...sel][0]];
}
const SUN = { sunrise: "Sonnenaufgang", sunset: "Sonnenuntergang" };
const sunText = (w, o) => o ? `${Math.abs(o)} Min. ${o < 0 ? "vor" : "nach"} ${SUN[w]}` : `bei ${SUN[w]}`;
const limitText = (w, l) => (w !== "sunset" ? "frühestens " : "spätestens ") + l;
const pct = t => (+t.slice(0, 2) * 60 + +t.slice(3)) / 14.4;
function renderPlans() {
  $("#clock-warn").hidden = S.clock.ok;
  const names = Object.fromEntries(S.blinds.map(b => [b.id, label(b)]));
  if (changed("day", [S.sun, S.today, S.schedules, S.clock.text, S.location])) {
    $("#day").hidden = !S.location || !S.sun.rise;
    if (S.sun.rise) {
      const a = pct(S.sun.rise), z = pct(S.sun.set), wd = (new Date(S.clock.date + "T12:00").getDay() + 6) % 7;
      const band = el("div", { class: "band" }, ...S.schedules.map((p, i) => p.on && p.days.includes(wd) && S.today[i] && el("i", { style: `left:${pct(S.today[i])}%` })), el("i", { class: "now", style: `left:${pct(S.clock.text)}%` }));
      band.style.background = `linear-gradient(90deg,#1b2d47 ${a - 3}%,#f3b98a ${a}%,#9fd0ee ${a + 4}%,#9fd0ee ${z - 4}%,#e58f62 ${z}%,#1b2d47 ${z + 3}%)`;
      $("#day").replaceChildren(band, el("div", { class: "hours" }, el("span", {}, "0 Uhr"), el("span", {}, `Sonne ${S.sun.rise} bis ${S.sun.set}`), el("span", {}, "24 Uhr")));
    }
  }
  if (!changed("plans", [S.schedules, S.today, names])) return;
  $("#plan-list").replaceChildren(...(S.schedules.length ? S.schedules.map((p, i) => {
    const w = kind(p), who = p.all ? "alle" : p.blinds.map(b => names[b]).join(", ");
    return el("div", { class: "row plan" + (p.on ? "" : " off") },
      el("button", { class: "edit", onclick: () => planDialog(i) }, icon(w === "sunrise" ? "rise" : w === "sunset" ? "set" : w === "sun" ? "clear" : "clock"),
        el("span", { class: "at" }, w === "time" ? p.time : S.today[i] || "–"),
        el("span", { class: "t" }, el("b", {}, `${posText(p.pos)}, ${who}`), el("span", {}, [dayText(p.days), w === "sun" ? `sobald die Sonne aufs Fenster scheint, danach ${p.after == null ? "bleibt es so" : posText(p.after).toLowerCase()}` : w !== "time" && sunText(w, p.offset), p.limit && limitText(w, p.limit)].filter(Boolean).join(", ")))),
      toggle(p.on, "Aktiv", () => savePlans(S.schedules.map((q, j) => j === i ? { ...q, on: !q.on } : q))));
  }) : [el("p", { class: "muted" }, "Noch keine Zeitpläne. Lass die Rollläden zum Beispiel bei Sonnenuntergang schließen.")]));
}
function toggle(on, label, fn) {
  return el("button", { type: "button", class: "sw", role: "switch", "aria-checked": String(!!on), "aria-label": label, onclick: fn }, el("i", { class: "switch" }));
}
function chips(items, sel, single) {
  const box = el("div", { class: "chips" });
  for (const [v, t] of items) box.append(el("button", { type: "button", class: sel.has(v) ? "on" : "", onclick: e => {
    if (single) { sel.clear(); sel.add(v); box.querySelectorAll("button").forEach(x => x.classList.toggle("on", x === e.currentTarget)); }
    else {
      sel.has(v) ? sel.delete(v) : sel.add(v);
      if (v === "*") { sel.clear(); sel.add("*"); } else sel.delete("*"); // „Alle“ schließt einzelne aus
      [...box.children].forEach((x, k) => x.classList.toggle("on", sel.has(items[k][0])));
    }
  } }, t));
  return box;
}
const two = n => String(n).padStart(2, "0");
function clockStep(text, onset) {
  let [h, m] = text.split(":").map(Number);
  const t = el("span", {}, text), add = (dh, dm) => () => { h = (h + dh + 24) % 24; m = (m + dm + 60) % 60; t.textContent = two(h) + ":" + two(m); onset(t.textContent); };
  const b = (l, a, f) => el("button", { type: "button", "aria-label": a, onclick: f }, l);
  return el("div", { class: "step" }, b("−", "Stunde zurück", add(-1, 0)), b("+", "Stunde vor", add(1, 0)), t, b("−", "Minuten zurück", add(0, -5)), b("+", "Minuten vor", add(0, 5)));
}
function planDialog(i, draft) {
  const p = draft || (i == null ? { when: "time", time: "07:00", offset: 0, limit: null, days: [0, 1, 2, 3, 4, 5, 6], all: true, blinds: [], pos: 100, after: null, on: true }
    : { ...S.schedules[i], when: kind(S.schedules[i]), offset: S.schedules[i].offset || 0, time: S.schedules[i].time || "07:00" });
  const days = new Set(p.days), pos = new Set([p.pos]), after = new Set([p.after ?? null]), who = new Set(p.all ? ["*"] : p.blinds);
  const collect = () => Object.assign(p, { days: [...days], all: who.has("*"), blinds: [...who].filter(x => x !== "*"), pos: [...pos][0], after: p.when === "sun" ? [...after][0] : null });
  const box = el("div");
  const limitRow = (name, sub, std, txt) => [el("div", { class: "group" }, el("button", { type: "button", class: "item", role: "switch", "aria-checked": String(!!p.limit), onclick: () => { p.limit = p.limit ? null : std; draw(); } },
    el("span", {}, el("b", {}, name), el("small", {}, sub)), el("i", { class: "switch" }))),
    ...(p.limit ? [clockStep(p.limit, t => { p.limit = t; txt?.(); })] : [])];
  const later = el("div"), what = el("h3");
  const draw = () => {
    what.textContent = p.when === "sun" ? "Wenn die Sonne kommt" : "Was passiert"; later.replaceChildren(...(p.when === "sun" ? [el("h3", {}, "Wenn sie wieder weg ist"), chips([[null, "Nichts tun"], ...opts], after, true)] : []));
    if (p.when === "sun") return box.replaceChildren(el("p", { class: "muted" }, S.blinds.some(b => b.facing != null) ? "Die Uhrzeit wird für jedes Fenster aus seiner Himmelsrichtung berechnet. Wolken erkennt das System nicht." : "Stell zuerst unter Einstellungen bei den Rollläden ein, wohin die Fenster schauen."),
      ...limitRow("Nicht früher als", "Damit morgens niemand zu früh wach wird", "08:00"));
    if (p.when === "time") return box.replaceChildren(clockStep(p.time, t => p.time = t));
    const words = el("span", { class: "words" }), base = S.sun[p.when === "sunrise" ? "rise" : "set"];
    const txt = () => {
      let min = +base.slice(0, 2) * 60 + +base.slice(3) + p.offset;
      if (p.limit) { const l = +p.limit.slice(0, 2) * 60 + +p.limit.slice(3); min = p.when === "sunrise" ? Math.max(min, l) : Math.min(min, l); }
      words.replaceChildren(sunText(p.when, p.offset).replace(/^b/, "B"), el("small", {}, `Heute um ${two(Math.floor(min / 60))}:${two(min % 60)}`));
    };
    const b = (l, a, d) => el("button", { type: "button", "aria-label": a, onclick: () => { p.offset = Math.max(-180, Math.min(180, p.offset + d)); txt(); } }, l);
    const name = p.when === "sunrise" ? "Nicht früher als" : "Nicht später als";
    txt();
    box.replaceChildren(el("p", { class: "muted" }, p.when === "sunrise" ? "Startet jeden gewählten Tag, wenn die Sonne aufgeht. Mit − und + entsprechend früher oder später." : "Startet jeden gewählten Tag, wenn die Sonne untergeht. Mit − und + entsprechend früher oder später."),
      el("div", { class: "step" }, b("−", "Früher", -5), words, b("+", "Später", 5)),
      ...limitRow(name, p.when === "sunrise" ? "Damit im Sommer niemand zu früh wach wird" : "Damit es im Sommer nicht zu spät wird", p.when === "sunrise" ? "07:00" : "20:00", txt));
  };
  const seg = el("div", { class: "seg four" }, ...[["time", "Uhrzeit"], ["sunrise", "Aufgang"], ["sunset", "Untergang"], ["sun", "Sonne am Fenster"]].map(([v, t]) => el("button", { type: "button", class: p.when === v ? "on" : "", onclick: e => {
    const first = v === "sun" && i == null && p.when !== v; if (first) { collect(); p.pos = 25; p.after = 100; }  // ueblicher Sonnenschutz als Vorschlag
    if (v !== "time" && !S.location) { if (!first) collect(); p.when = v; p.limit = null; return placeDialog(() => planDialog(i, p)); }
    if (first) { p.when = v; p.limit = null; return planDialog(i, p); }
    if (p.when !== v) p.limit = null;
    p.when = v; [...seg.children].forEach(x => x.classList.toggle("on", x === e.currentTarget)); draw();
  } }, t)));
  const opts = [...new Set([100, 75, 50, 25, 0, p.pos])].sort((a, c) => c - a).map(v => [v, posText(v)]);
  // Himmelsrichtungen waehlen alle Fenster aus, die dorthin schauen. Norden und Osten zusammen nehmen Nordosten mit.
  const has = f => S.blinds.filter(b => b.facing === f).map(b => b.id), full = f => has(f).every(id => who.has(id));
  const near = f => [(f + 45) % 360, (f + 315) % 360], dirs = new Set(FACING.map(x => x[0]).filter(f => has(f).length && full(f)));
  const turn = f => {
    const old = [...dirs], next = f % 90 ? [] : near(f);
    who.delete("*");
    if (dirs.has(f)) for (const d of [f, ...next]) dirs.delete(d);
    else { dirs.add(f); for (const d of next) if (near(d).every(n => dirs.has(n))) dirs.add(d); }
    for (const d of old) for (const id of has(d)) who.delete(id);
    for (const d of dirs) for (const id of has(d)) who.add(id);
    drawWho();
  };
  const whoBox = el("div"), drawWho = () => {
    const names = chips([["*", "Alle"], ...S.blinds.map(x => [x.id, label(x)])], who), known = S.blinds.some(b => b.facing != null);
    names.addEventListener("click", () => { for (const d of [...dirs]) if (!full(d)) dirs.delete(d); drawWho(); });
    whoBox.replaceChildren(names, el("p", { class: "muted" }, known ? "Oder nach Himmelsrichtung, auch mehrere:" : "Auswahl nach Himmelsrichtung: Stell dafür zuerst unter Einstellungen bei den Rollläden ein, wohin die Fenster schauen."),
      el("div", { class: "chips dirs" }, ...[0, 90, 180, 270, 45, 135, 225, 315].map(f => el("button", { type: "button", class: dirs.has(f) ? "on" : "", disabled: !known, onclick: () => turn(f) }, facingText(f)))));
  };
  drawWho();
  const save = del => async () => {
    const list = S.schedules.filter((_, j) => j !== i);
    if (!del) { collect(); list.push(p); }
    if (await savePlans(list)) dlg.close();
  };
  draw();
  dialog(i == null ? "Neuer Zeitplan" : "Zeitplan bearbeiten", [seg, box, what, chips(opts, pos, true), later, el("h3", {}, "Welche Rollläden"),
    whoBox, el("h3", {}, "An welchen Tagen"), chips(DAYS.map((d, j) => [j, d]), days)],
    [i != null && el("button", { type: "button", class: "danger", onclick: save(true) }, "Löschen"),
     el("button", { type: "button", class: "primary", onclick: save(false) }, "Speichern")].filter(Boolean));
}
$("#plan-new").onclick = () => planDialog(null);
$("#clock-set").onclick = () => {
  if (!kiosk) return api("POST", "clock", { epoch: Date.now() / 1000 }).then(r => r && toast("Uhr übernommen"));
  const d = new Date(S.clock.date + "T" + S.clock.text), out = el("span"), draw = () => out.textContent = d.toLocaleString("de-AT", { dateStyle: "medium", timeStyle: "short" });
  const mk = (l, f) => el("div", { class: "step" }, el("button", { type: "button", onclick: () => { f(-1); draw(); } }, "−"), el("span", {}, l), el("button", { type: "button", onclick: () => { f(1); draw(); } }, "+"));
  draw();
  dialog("Uhr stellen", [el("div", { class: "step" }, out), mk("Jahr", n => d.setFullYear(d.getFullYear() + n)), mk("Monat", n => d.setMonth(d.getMonth() + n)), mk("Tag", n => d.setDate(d.getDate() + n)), mk("Stunde", n => d.setHours(d.getHours() + n)), mk("Minute", n => d.setMinutes(d.getMinutes() + n))],
    [el("button", { type: "button", class: "primary", onclick: async () => { if (await api("POST", "clock", { epoch: d / 1000 })) dlg.close(); } }, "Übernehmen")]);
};

/* ---------- Einrichtung ---------- */
const choice = (t, sub, fn) => el("button", { type: "button", class: "item", onclick: fn }, el("span", {}, el("b", {}, t), el("small", {}, sub)), icon("next"));
function addDialog() {
  const go = p => () => { dlg.close(); show("setup"); $("#page").scrollTo(0, 0); api("POST", p, {}); };
  dialog("Rollladen hinzufügen", [el("div", { class: "group" },
    choice("Neuer Shelly", "Frisch ausgepackt oder zurückgesetzt", () => confirmBox("Neue Shellys suchen", "Der Hotspot ist dafür etwa eine Minute aus. Vorhandene Rollläden lassen sich so lange nur am Wandtaster bedienen.", "Suchen", go("setup/wifi-scan"))),
    choice("Shelly ist schon im Netz", "Sucht alle, die mit dem Hotspot am Repeater verbunden sind", go("setup/scan")),
    choice("Im Heimnetz suchen", "Holt Shellys aus deinem eigenen WLAN zum Hotspot", go("setup/home-scan")))], []);
}
$("#do-add").onclick = $("#empty-add").onclick = addDialog;
$("#do-home").onclick = () => confirmBox("Alle in Ausgangsposition", "Alle eingerichteten Rollläden fahren nacheinander versetzt ganz auf, bis zum Anschlag. Das dauert bis zu zwei Minuten. Anhalten geht jederzeit mit Stopp auf der Seite Rollläden. Bitte nur starten, wenn nichts im Weg ist.", "Alle auffahren", async () => {
  const r = await api("POST", "setup/home", {}); if (r && !r.failed.length) toast("Alle fahren auf");
});
$("#do-faults").onclick = async () => { if (await mute(S.muted, false)) { $("#page").scrollTo(0, 0); openAlarm(true); } };
$("#do-update").onclick = () => api("POST", "update-now", {});
$("#do-auto").onclick = () => api("PUT", "auto-update", { on: !S.auto_update });
async function placeDialog(then) {
  const first = await api("GET", "places");
  if (!first) return;
  const save = async d => { if (await api("PUT", "location", d)) { S.location = d; dlg.close(); then?.(); } };
  const [f, i] = field("Dein Ort", { placeholder: "Ort eintippen" }), box = el("div", { class: "group places" });
  let asked = 0;
  const draw = r => box.replaceChildren(...r.places.map(p => el("button", { type: "button", class: "item", onclick: () => save({ name: p.name, lat: p.lat, lon: p.lon }) }, el("span", {}, el("b", {}, p.name), p.info && el("small", {}, p.info)))),
    ...(r.online === false ? [el("p", { class: "muted" }, "Ohne Internet gibt es nur die größeren Orte. Der nächste genügt, das macht nur ein bis zwei Minuten aus.")] : r.places.length ? [] : [el("p", { class: "muted" }, "Kein Ort gefunden")]));
  i.addEventListener("input", () => { const n = ++asked; setTimeout(async () => { if (n !== asked || !dlg.open) return; const r = await api("GET", "places?q=" + encodeURIComponent(i.value)); if (r && n === asked) draw(r); }, 350); });
  draw(first);
  dialog("Standort wählen", [el("p", { class: "muted" }, "Daraus wird berechnet, wann die Sonne auf- und untergeht."), f, box,
    el("details", {}, el("summary", {}, "Koordinaten eingeben"), ...(() => {
      const [a, lat] = field("Breitengrad", { inputMode: "decimal", placeholder: "47,29" }), [b, lon] = field("Längengrad", { inputMode: "decimal", placeholder: "16,21" });
      return [el("div", { class: "two" }, a, b), el("button", { type: "button", onclick: () => { const x = secs(lat), y = secs(lon); x && y ? save({ lat: x, lon: y }) : toast("Bitte beide Werte eingeben"); } }, "Übernehmen")];
    })())], []);
}
$("#do-place").onclick = () => placeDialog();
/* Suche und Verbinden laufen sichtbar im selben Fenster */
let netBox = null;
function netDialog(path, data) {
  netBox = el("div", { class: "list" });
  dialog("WLAN auswählen", [netBox], [el("button", { type: "button", id: "net-again", onclick: () => netDialog("internet/scan", {}) }, "Neu suchen")]);
  drawNet(true);
  api("POST", path, data).then(x => x || (S.job.running && S.job.kind.startsWith("internet")) ? drawNet() : dlg.close()); // laeuft schon: einfach mitansehen
}
function drawNet(fresh) {
  if (!netBox?.isConnected) return;
  const j = S.job, busy = fresh || j.running || !j.kind.startsWith("internet");
  $("#net-again").disabled = busy;
  const text = busy ? (!fresh && j.text) || "Einen Moment …" : j.error || j.text;
  netBox.replaceChildren(...[text && el("div", { class: "note" + (!busy && j.error ? " err" : "") }, busy && el("span", { class: "spin" }), el("span", {}, text)),
    ...(busy ? [] : j.results).map(r => el("div", { class: "row" }, el("div", { class: "t" }, el("b", {}, r.ssid), el("span", {}, `Signal ${r.signal} %${r.secured ? "" : ", ohne Passwort"}`)),
      el("div", { class: "acts" }, el("button", { type: "button", class: "primary", onclick: () => {
        const go = password => netDialog("internet/connect", { ssid: r.ssid, password });
        if (!r.secured) return go("");
        const [f, i] = field("WLAN-Passwort", { autocapitalize: "off", maxLength: 63 });
        dialog(r.ssid, [f], [el("button", { type: "button", class: "primary", onclick: () => go(i.value) }, "Verbinden")]);
        openKeyboard(i);
      } }, "Verbinden"))))].filter(Boolean));
}
/* Heimnetz und Shelly-Netz mit denselben Adressen: Arx muss dann je Befehl den Anschluss waehlen */
const apartText = a => a === true ? "Aktiv: Dein Heimnetz verwendet dieselben Adressen wie das Netz der Shellys. Arx hält beide auseinander, du musst nichts tun."
  : a === false ? "Nicht nötig: Heimnetz und Shellys haben verschiedene Adressen."
  : a ? "Fehlgeschlagen: Dein Heimnetz verwendet dieselben Adressen wie das Netz der Shellys. Arx versucht es alle 30 Sekunden erneut." : "Wird geprüft";
$("#do-net").onclick = () => {
  const n = S.net, scan = () => netDialog("internet/scan", {});
  if (!n.radio) return dialog("Internet", [el("p", {}, n.lan ? "Der Main-Pi ist per Kabel mit dem Internet verbunden." : "Der Main-Pi hat keinen Internetzugang."),
    el("p", { class: "muted" }, n.lan ? "Mehr ist nicht nötig." : n.funk && n.funk !== "bereit" ? `Das WLAN des Main-Pi geht nicht: ${n.funk}` : "Das WLAN des Main-Pi ist noch nicht bereit. Bitte kurz warten oder ihn neu starten.")], []);
  dialog("Internet", [el("p", {}, n.wlan ? `Verbunden mit ${n.ssid || "WLAN"}.` : n.ssid ? `${n.ssid} ist gerade nicht erreichbar.` : n.lan ? "Per Kabel verbunden." : "Noch nicht verbunden."),
    n.wlan && el("p", { id: "net-apart" }, el("b", {}, "Netztrennung: "), apartText(n.apart))].filter(Boolean),
    [n.ssid && el("button", { type: "button", class: "danger", onclick: () => { dlg.close(); api("POST", "internet/forget", {}); } }, "Trennen"),
     el("button", { type: "button", class: "primary", onclick: scan }, "WLAN suchen")].filter(Boolean));
};
$("#do-pass").onclick = () => {
  const abc = "abcdefghkmnpqrstuvwxyz23456789", rnd = crypto.getRandomValues(new Uint32Array(14));
  const [f, i] = field("Neues Passwort, zufälliger Vorschlag (8 bis 63 Zeichen)", { value: [...rnd].map(x => abc[x % abc.length]).join(""), maxLength: 63, autocapitalize: "off" });
  const now = el("b", {}, "••••••••"), show = el("button", { type: "button", onclick: async () => { const r = await api("GET", "setup/password"); if (r) { now.textContent = r.password || "Noch keines"; show.hidden = true; } } }, "Anzeigen");
  dialog("Hotspot-Passwort", [el("div", { class: "row" }, el("div", { class: "t" }, el("span", {}, "Derzeit gültig für ShellyAP"), now), show), f, el("p", { class: "muted" }, "Am besten jetzt notieren. Alle Shellys müssen eingeschaltet und verbunden sein, auch noch nicht angelegte. Der Vorgang dauert einige Minuten, bitte so lange nichts ausschalten.")],
    [el("button", { type: "button", class: "primary", onclick: async () => { if (await api("POST", "setup/password", { password: i.value })) { dlg.close(); $("#page").scrollTo(0, 0); } } }, "Ändern")]);
};
$("#do-rotate").onclick = () => {
  const sel = new Set([S.screen.rotate ?? 0]);
  dialog("Bildschirm drehen", [el("p", {}, "Dreht den Touchscreen, auch dauerhaft nach einem Neustart. Er startet dafür kurz neu."), chips([[0, "Normal"], [90, "90°"], [180, "180° (Kopf)"], [270, "270°"]], sel, true)],
    [el("button", { type: "button", class: "primary", onclick: async () => { if (await api("PUT", "screen", { rotate: [...sel][0] })) dlg.close(); } }, "Drehen")]);
};
$("#usb-save").onclick = () => confirmBox("Auf USB-Stick sichern", "Steck einen USB-Stick am Main-Pi an (FAT32 oder exFAT, vorhandene Dateien bleiben). Mit dem Installer-Stick steht das Backup bei der nächsten Installation gleich zur Auswahl.", "Sichern", () => { $("#page").scrollTo(0, 0); api("POST", "usb/save", {}); });
$("#usb-load").onclick = () => confirmBox("Vom USB-Stick wiederherstellen", "Alle Rollläden, Zeitpläne, Fotos und Einstellungen werden durch das Backup auf dem Stick am Main-Pi ersetzt.", "Wiederherstellen", () => { $("#page").scrollTo(0, 0); api("POST", "usb/restore", {}); });
$("#usb-start").onclick = () => confirmBox("Start vom USB-Stick freischalten", "Gilt für den Pi, in dem diese SD-Karte gerade steckt. Er startet dafür einmal neu. Danach steht hier, ob es geklappt hat.", "Freischalten", () => { $("#page").scrollTo(0, 0); api("POST", "usb/start", {}); });
$("#do-ssh").onclick = () => {
  if (S.ssh) return api("PUT", "ssh", { on: false }).then(d => d && toast("Fernzugriff ist aus"));
  if (!kiosk) return toast("Einschalten geht nur am Touchscreen");
  confirmBox("Fernzugriff einschalten", "Damit kann sich ein Computer im selben Netz für die Fehlersuche anmelden. Beim nächsten Neustart ist er wieder aus.", "Einschalten", async () => {
    const d = await api("PUT", "ssh", { on: true });
    if (d) dialog("Fernzugriff ist an", [el("p", {}, "Befehl am Computer:"), el("p", {}, el("b", {}, `ssh pi@${d.host || d.ip}`)), d.ip && el("p", { class: "muted" }, `oder ssh pi@${d.ip}`), el("p", {}, "Passwort:"), el("p", {}, el("b", {}, d.password)),
      el("p", { class: "muted" }, "Das Passwort wird nur jetzt gezeigt. Beim nächsten Einschalten gibt es ein neues.")].filter(Boolean), []);
  });
};
$("#usb-report").onclick = () => confirmBox("Diagnose auf USB-Stick", "Steck einen USB-Stick am Main-Pi an. Darauf kommen die Protokolle beider Pis für die Fehlersuche, ohne Passwörter.", "Speichern", () => { $("#page").scrollTo(0, 0); api("PUT", "touch-log", { log: trail }).then(() => api("POST", "usb/report", {})); });
$("#do-report").onclick = async () => {
  const b = $("#do-report"); b.disabled = true; toast("Diagnose wird gesammelt, das dauert bis zu einer Minute …");
  try {
    const r = await fetch("/api/diagnose", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    if (!r.ok) return toast((await r.json()).error || "Fehler");
    const a = el("a", { href: URL.createObjectURL(await r.blob()), download: `Arx-Diagnose-${new Date().toISOString().slice(0, 10)}.zip` });
    a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  } catch { toast("Main-Pi nicht erreichbar"); } finally { b.disabled = false; }
};
$("#do-import").onclick = () => $("#file").click();
$("#file").onchange = async e => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  if (/\.zip$/i.test(f.name)) return confirmBox("Backup wiederherstellen", "Alle Rollläden, Zeitpläne, Fotos und Einstellungen werden durch das Backup ersetzt.", "Wiederherstellen", async () => {
    let r, d; try { r = await fetch("/api/restore", { method: "POST", headers: { "Content-Type": "application/zip" }, body: f }); d = await r.json(); } catch { return toast("Main-Pi nicht erreichbar"); }
    if (!r.ok) toast(d.error || "Fehler"); else $("#page").scrollTo(0, 0);
  });
  let d; try { d = JSON.parse(await f.text()); } catch { return toast("Die Datei ist kein gültiges JSON"); }
  const r = await api("POST", "import", d);
  if (r) toast(`${r.added} übernommen` + (r.skipped.length ? `, ${r.skipped.length} übersprungen (${r.skipped[0]})` : ""));
};

function testButtons(ip) {
  const t = d => () => toast("Moment …") || api("POST", "setup/test", { ip, dir: d }).then(r => r && toast("Fährt 1,5 Sekunden"));
  return [el("button", { type: "button", onclick: t("open") }, "Kurz hoch"), el("button", { type: "button", onclick: t("close") }, "Kurz runter")];
}
/* Neuer Rollladen: kurz fahren, benennen, einmessen */
let awaiting = false;
const adopted = r => S.blinds.find(b => r.home ? b.mac === r.mac : b.ip === r.ip);
function manyDialog(list) { // im Heimnetz ist nichts vorausgewaehlt, dort haengt vielleicht auch eine Lueftung
  const id = r => r.mac || r.ssid, home = list.some(r => r.home), sel = new Set(home ? [] : list.map(id));
  const go = el("button", { type: "button", class: "primary", onclick: async () => { if (await api("POST", "setup/many", { ids: [...sel] })) dlg.close(); } });
  const rows = list.map(r => el("button", { type: "button", class: "item", role: "switch", onclick: () => { sel.has(id(r)) ? sel.delete(id(r)) : sel.add(id(r)); draw(); } }, el("span", {}, el("b", {}, r.name || r.ssid || r.model || "Shelly"), el("small", {}, r.ssid ? `Signal ${r.signal} %` : `${r.ip}, ${r.profile === "cover" ? "Rollladen-Modus" : "noch im Schalter-Modus"}`)), el("i", { class: "switch" })));
  const draw = () => { rows.forEach((b, i) => b.setAttribute("aria-checked", String(sel.has(id(list[i]))))); go.textContent = `${sel.size} anlegen`; go.disabled = !sel.size; };
  draw();
  dialog("Alle anlegen", [el("p", {}, `Nur auswählen, was einen Rollladen steuert. ${home ? "Eine Lüftung oder Ähnliches bitte ausgeschaltet lassen. " : ""}Die gewählten werden auf Rollladen umgestellt${home ? " und wechseln zum Hotspot" : ""}.`), el("div", { class: "group" }, ...rows)],
    [el("button", { type: "button", onclick: () => { list.forEach(r => sel.add(id(r))); draw(); } }, "Alle auswählen"), go]);
}
async function adopt(r) { // der Main-Pi antwortet erst, wenn der Shelly wirklich umgestellt ist
  toast("Wird auf Rollladen eingestellt …");
  const x = await api("POST", "setup/adopt", { ip: r.ip, name: r.name || "" });
  if (x) { toast("Eingestellt"); whichWindow({ id: x.id, ip: r.ip, name: r.name || "" }); }
}
function whichWindow(b) {
  const [f, name] = field("Name des Fensters", { value: /^Rollladen \d+$/.test(b.name) ? "" : b.name, placeholder: "z. B. Küche", maxLength: 40 });
  const [ff, facing] = facingField(b), save = async () => {
    if (!name.value.trim()) return toast("Bitte einen Namen eingeben");
    return await api("PATCH", "blinds/" + b.id, { name: name.value, facing: facing() });
  };
  dialog("Welches Fenster ist das?", [el("p", {}, "Lass den Rollladen kurz fahren und schau, welcher sich bewegt."),
    el("div", { class: "chips" }, ...testButtons(b.ip).reverse(), el("button", { type: "button", onclick: async () => { if (await api("POST", `blinds/${b.id}/invert`, {})) toast("Richtung getauscht"); } }, "Fährt verkehrt herum")), f, ...ff],
    [el("button", { type: "button", onclick: async () => { if (await save()) dlg.close(); } }, "Später"),
     el("button", { type: "button", onclick: async () => { if (await save()) manualDialog({ ...b, name: name.value.trim(), facing: facing() }); } }, "Ohne Endschalter"),
     el("button", { type: "button", class: "primary", onclick: async () => { if (await save()) calibrateBlind({ ...b, name: name.value.trim(), facing: facing() }); } }, "Einmessen")]);
}
function measureDialog(b) {
  const STEPS = [["open", "Zuerst ganz nach oben", "Damit die Messung am Anschlag beginnt."], ["close", "Jetzt nach unten", "Die Zeit läuft mit."], ["open", "Und wieder nach oben", "Die Zeit läuft mit."]];
  const head = el("h3"), text = el("p", { class: "muted" }), clock = el("div", { class: "step" }), go = el("button", { type: "button", class: "primary" });
  const again = el("button", { type: "button", hidden: true, onclick: () => { since = halted = 0; draw(); } }, "Nein, nochmal");
  let step = 0, since = 0, halted = 0, seen = false, times = [];
  const stop = () => api("POST", `blinds/${b.id}/stop`, {});
  const draw = () => {
    const [dir, t, sub] = STEPS[step], end = dir === "open" ? "oben" : "unten";
    head.textContent = `Schritt ${step + 1} von 3: ${t}`;
    text.textContent = halted ? `Der Rollladen hat angehalten. Steht er ganz ${end}?` : since ? `Tippe genau dann, wenn der Rollladen ganz ${end} steht.` : sub;
    clock.textContent = since ? `${(((halted || performance.now()) - since) / 1000).toFixed(1).replace(".", ",")} s` : "–";
    go.textContent = halted ? "Ja" : since ? `Ist ganz ${end}` : "Fahrt starten"; again.hidden = !halted;
  };
  const next = async () => {
    since = halted = 0; go.disabled = true;
    const r = await api("POST", `blinds/${b.id}/measured`, {});
    go.disabled = false;
    if (r) { times[step] = r.seconds; if (++step === 3) return done(); }
    draw();
  };
  const done = () => {
    const [down, up] = [times[1], times[2]];
    dialog("Fertig gemessen", [el("p", {}, `„${label(b)}“: runter ${String(down).replace(".", ",")} s, hoch ${String(up).replace(".", ",")} s.`)],
      [S.blinds.length > 1 && el("button", { type: "button", onclick: () => timesDialog(b, up, down) }, "Auch für andere Fenster …"),
       el("button", { type: "button", class: "primary", onclick: async () => { if (await api("PUT", "times", { blinds: [b.id], up, down })) { dlg.close(); toast("Gespeichert"); } } }, "Speichern")].filter(Boolean));
  };
  go.onclick = async () => {
    if (since) return next();
    go.disabled = true;
    const r = await api("POST", `blinds/${b.id}/measure`, { dir: STEPS[step][0] });
    go.disabled = false;
    if (!head.isConnected) return r && stop(); // inzwischen abgebrochen
    if (r) { since = performance.now(); seen = false; draw(); }
  };
  dialog(`${label(b)}: Zeiten messen`, [head, text, clock], [again, go]);
  const timer = setInterval(() => {
    if (!since || halted) return;
    touched = Date.now(); // der Sperrbildschirm wartet so lange
    const now = S.blinds.find(x => x.id === b.id);
    if (["opening", "closing"].includes(now?.state)) seen = true;
    else if (seen) halted = performance.now(); // Shelly hat den Anschlag selbst erkannt oder jemand hat gestoppt
    draw();
  }, 100);
  onLeave = () => { clearInterval(timer); if (since) stop(); };
  draw();
}
function renderSetup() {
  $("#do-home").hidden = !S.blinds.length;
  const j = S.job;
  if (awaiting && !j.running && ["onboard", "home-move"].includes(j.kind)) {
    awaiting = false;
    const b = S.blinds.find(x => x.id === j.blind);
    if (b && !dlg.open) whichWindow(b);
  }
  if (changed("net", [j.kind, j.running, j.text, j.error, j.results])) drawNet();
  $("#job").hidden = (!j.text && !j.error) || (j.kind.startsWith("internet") && !!netBox?.isConnected);
  $("#job").classList.toggle("err", !!j.error); $("#job .spin").hidden = !j.running;
  $("#job-text").textContent = j.error || j.text;
  const noEnd = j.kind === "calibrate" && j.error && S.blinds.find(x => x.id === j.blind && !x.calibrated);
  $("#job-manual").hidden = !noEnd; $("#job-manual").onclick = () => manualDialog(noEnd);
  for (const b of ["#do-add", "#do-net", "#do-pass", "#usb-save", "#usb-load", "#usb-report", "#usb-start"]) $(b).disabled = j.running;
  $("#usb-start").hidden = !/3 Model B Rev/.test(S.system.main?.model || "");  // der 3B+ kann es ab Werk
  $("#pass-warn").hidden = S.password_changed;
  $("#place-text").textContent = S.location ? `${S.location.name}, Sonne heute ${S.sun.rise} bis ${S.sun.set}` : "Für Zeitpläne nach Sonnenauf- und -untergang";
  const n = S.net, u = S.update;
  $("#net-text").textContent = n.lan ? "Verbunden per Kabel" : n.wlan ? `Verbunden mit ${n.ssid || "WLAN"}${n.apart === true ? ", Netztrennung aktiv" : n.apart ? ", Netztrennung fehlgeschlagen" : ""}` : n.ssid ? `${n.ssid} nicht erreichbar` : "Nicht verbunden";
  $("#do-update").hidden = S.auto_update; $("#do-update").disabled = !!(u.searching || u.running);
  $("#now-text").textContent = u.running ? `Version ${u.running} wird eingespielt` : u.searching ? "Sucht nach einer neuen Version, bis zu 5 Minuten" : u.checked && u.check ? `Zuletzt: ${u.check}` : "Sucht einmal nach einer neuen Version und spielt sie ein";
  $("#do-auto").setAttribute("aria-checked", String(S.auto_update));
  $("#do-ssh").setAttribute("aria-checked", String(S.ssh));
  $("#ssh-text").textContent = S.ssh ? `An, bis zum nächsten Neustart. Adresse ${S.net.host || S.net.ip}` : kiosk ? "Für die Fehlersuche vom Computer aus" : "Einschalten geht nur am Touchscreen";
  $("#rotate-text").textContent = S.screen.rotate ? `${S.screen.rotate}° gedreht` : "Nicht gedreht";
  if (kiosk && S.screen.rotate != null) window.webkit?.messageHandlers?.drehung?.postMessage(String(S.screen.rotate));
  $("#update-text").textContent = [`Version ${S.version}`, u.running ? `Version ${u.running} wird gerade eingespielt` : S.auto_update && u.check, u.last, S.repeater && "Gilt für beide Pis"].filter(Boolean).join(". ");
  if (changed("results", [j.kind, j.running, j.results, S.blinds.map(b => b.ip)])) { const list = j.kind.startsWith("internet") ? [] : j.results, free = list.filter(r => r.ssid || !adopted(r) && ["switch", "cover"].includes(r.profile)); $("#results").replaceChildren(...(free.length > 1 && !j.running ? [el("button", { class: "primary", onclick: () => manyDialog(free) }, "Alle anlegen …")] : []), ...list.map(r => {
    if (r.ssid) return el("div", { class: "row" }, el("div", { class: "t" }, el("b", {}, r.ssid), el("span", {}, `Signal ${r.signal} %`)),
      el("div", { class: "acts" }, el("button", { class: "primary", onclick: () => {
        const go = async pw => { if (await api("POST", "setup/onboard", { ssid: r.ssid, password: pw })) { dlg.close(); awaiting = true; } };
        if (!r.secured) return go("");
        const [f, i] = field("Passwort des Shelly-WLANs", { type: "password" });
        dialog(r.ssid, [f], [el("button", { type: "button", class: "primary", onclick: () => go(i.value) }, "Einrichten")]);
      } }, "Einrichten")));
    const mine = adopted(r);
    return el("div", { class: "row" }, el("div", { class: "t" }, el("b", {}, mine ? label(mine) : r.name || r.model || "Shelly"), el("span", {}, `${r.ip}, ${r.mac}`)),
      el("div", { class: "acts" }, mine && r.home ? el("button", { class: "primary", onclick: () => api("POST", "setup/home-move", { ip: r.ip, mac: r.mac, name: "" }) }, "Zurückholen") : mine ? el("button", { disabled: true }, "Angelegt") :
        el("button", { class: "primary", onclick: () => r.home ? confirmBox("Steuert er einen Rollladen?", `„${r.name || r.model || "Shelly"}“ (${r.ip}) wird auf Rollladen umgestellt und wechselt vom Heimnetz zum Hotspot. Steuert er etwas anderes, zum Beispiel eine Lüftung, bitte abbrechen.`, "Ja, übernehmen", async () => { if (await api("POST", "setup/home-move", { ip: r.ip, mac: r.mac, name: r.name || "" })) awaiting = true; }) : r.profile === "cover" ? adopt(r) : confirmBox("Steuert er einen Rollladen?", `„${r.name || r.model || "Shelly"}“ (${r.ip}) wird jetzt auf Rollladen umgestellt. Erst danach kannst du ihn fahren. Steuert er etwas anderes, zum Beispiel eine Lüftung, bitte abbrechen.`, "Ja, umstellen", () => adopt(r)) }, "Anlegen")));
  })); }
  if (changed("manage", S.blinds.map(b => [b.id, b.name, b.ip, b.up, b.down, b.facing, b.sun, b.calibrated, b.manual, b.online, b.profile, b.error, b.jam, b.guard]))) $("#manage").replaceChildren(...(S.blinds.length ? S.blinds.map(b =>
    choice(b.name, `${b.ip}, ${b.online === false || b.error || b.jam ? status(b) : b.calibrated ? "eingemessen" : b.manual ? `hoch ${b.up} s, runter ${b.down} s, ${b.guard ? `Klemmschutz ab ${b.guard} W` : "ohne Klemmschutz"}` : "noch nicht eingemessen"}${b.facing != null ? ", " + facingText(b.facing) : ""}`, () => editDialog(b))) : [el("p", { class: "item muted" }, "Noch keine angelegt.")]));
}
function timesDialog(b, up, down) {
  const others = S.blinds.filter(o => o.id !== b.id), sel = new Set(), box = chips(others.map(o => [o.id, `${label(o)} (${o.up}/${o.down} s)`]), sel);
  dialog("Zeiten übernehmen", [el("p", {}, `Hoch ${String(up).replace(".", ",")} s, runter ${String(down).replace(".", ",")} s, auch für „${label(b)}“ selbst. Für welche Fenster noch?`), box],
    [el("button", { type: "button", onclick: () => { others.forEach(o => sel.add(o.id)); [...box.children].forEach(c => c.classList.add("on")); } }, "Alle wählen"),
     el("button", { type: "button", class: "primary", onclick: async () => {
       if (!sel.size) return toast("Bitte mindestens ein Fenster wählen");
       if (await api("PUT", "times", { blinds: [b.id, ...sel], up, down })) { dlg.close(); toast("Fahrzeiten übernommen"); }
     } }, "Übernehmen")]);
}
/* Art der Wandtaster, gezeigt wird immer, was im Shelly gerade eingestellt ist */
const BUTTONS = [["taster", "Zwei Taster", "Federn zurück, auch als Kipptaster. Drücken fährt, nochmal drücken stoppt."],
  ["schalter", "Zwei Schalter", "Rasten ein. Der Rollladen fährt, solange eingeschaltet ist. Auch für Taster, die man gedrückt halten soll."],
  ["ein", "Ein Taster", "Jeder Druck macht das Nächste: auf, stopp, zu, stopp."],
  ["aus", "Ohne Wandtaster", "Die Eingänge haben keine Wirkung. Fällt der Repeater aus, lässt sich der Rollladen dann nicht bedienen."]];
async function buttonsDialog(b) {
  const now = await api("GET", `blinds/${b.id}/buttons`); if (!now) return;
  const kind = new Set(now.kind ? [now.kind] : []), swap = new Set([now.swap]), wires = el("div");
  const rows = BUTTONS.map(([k, t, sub]) => el("button", { type: "button", class: "item", role: "radio", onclick: () => { kind.clear(); kind.add(k); draw(); } }, el("span", {}, el("b", {}, t), el("small", {}, sub)), el("i", { class: "radio" })));
  const draw = () => {
    const k = [...kind][0];
    rows.forEach((r, i) => r.setAttribute("aria-checked", String(BUTTONS[i][0] === k)));
    wires.hidden = !k || k === "aus";
    wires.replaceChildren(el("h3", {}, "Anschluss am Shelly"), chips(k === "ein" ? [[false, "Taster an S1"], [true, "Taster an S2"]] : [[false, "S1 hoch, S2 runter"], [true, "S1 runter, S2 hoch"]], swap, true));
  };
  draw();
  dialog(`${label(b)}: Wandtaster`, [!now.kind && el("p", { class: "muted" }, "Im Shelly ist gerade etwas anderes eingestellt."), el("div", { class: "group", role: "radiogroup" }, ...rows), wires, el("p", { class: "muted" }, "Nach dem Speichern am Wandtaster ausprobieren.")].filter(Boolean),
    [el("button", { type: "button", class: "primary", onclick: async () => {
      if (!kind.size) return toast("Bitte eine Art wählen");
      if (await api("PUT", `blinds/${b.id}/buttons`, { kind: [...kind][0], swap: [...swap][0] })) { dlg.close(); toast("Gespeichert"); }
    } }, "Speichern")]);
}
/* Der Normalfall: Der Shelly misst sich selbst ein und kennt danach Position, Zeiten und Klemmgrenze */
const calibrateBlind = b => confirmBox("Einmessen", `„${label(b)}“ fährt ganz auf und zu, der Shelly erkennt dabei die Endschalter selbst. Bitte nur starten, wenn nichts im Weg ist.`, "Starten", () => { show("setup"); $("#page").scrollTo(0, 0); api("POST", `blinds/${b.id}/calibrate`, {}); });
/* Ausweichweg, den man bewusst waehlt: Erst mit gespeicherten Zeiten rechnet Arx die Position selbst */
function manualDialog(b) {
  const x = (t, c, f) => el("button", { type: "button", class: c, onclick: f }, t);
  const [f2, up] = field("Hoch (Sekunden)", { value: b.manual ? b.up : "", inputMode: "decimal", placeholder: "30" });
  const [f3, down] = field("Runter (Sekunden)", { value: b.manual ? b.down : "", inputMode: "decimal", placeholder: "30" });
  const both = fn => () => secs(up) && secs(down) ? fn(secs(up), secs(down)) : toast("Bitte zuerst beide Fahrzeiten eingeben");
  dialog(`${label(b)}: Motor ohne Endschalter`, [el("p", {}, "Nur wählen, wenn das Einmessen nicht klappt. Arx rechnet die Position dann aus den Fahrzeiten, das ist ungenauer."),
    el("div", { class: "group" }, choice("Zeiten messen", "Der Rollladen fährt, du tippst am Anschlag. Schaltet auch den Klemmschutz ein.", () => measureDialog(b))),
    el("h3", {}, "Oder Fahrzeiten eintragen"), el("div", { class: "two" }, f2, f3),
    S.blinds.length > 1 && el("div", { class: "chips" }, x("Auch für andere Fenster …", "", both((u, d) => timesDialog(b, u, d))))].filter(Boolean),
    [x("Speichern", "primary", both(async (u, d) => { if (await api("PUT", "times", { blinds: [b.id], up: u, down: d })) { dlg.close(); toast("Gespeichert"); } }))]);
}
function editDialog(b) {
  const cover = b.profile === "cover", group = (...c) => el("div", { class: "group" }, ...c.filter(Boolean));
  const [f1, name] = field("Name", { value: b.name || "", placeholder: "z. B. Küche", maxLength: 40 });
  const [ff, facing] = facingField(b);
  const save = () => api("PATCH", "blinds/" + b.id, { name: name.value, facing: facing() });
  // Wer von hier weitergeht, verliert nicht, was er gerade eingegeben hat
  const then = fn => async () => { if ((name.value === b.name && facing() === (b.facing ?? null)) || await save()) fn({ ...b, name: name.value.trim(), facing: facing() }); };
  dialog(b.name, [f1, ...ff,
    cover && el("h3", {}, "Position und Klemmschutz"),
    cover && group(choice(b.calibrated ? "Neu einmessen" : "Einmessen", b.calibrated ? "Eingemessen, der Shelly kennt Position, Zeiten und Klemmgrenze" : "Der Rollladen fährt einmal ganz auf und zu, der Rest geht von selbst", then(calibrateBlind)),
      !b.calibrated && choice("Motor ohne Endschalter", b.manual ? `Gewählt: hoch ${b.up} s, runter ${b.down} s, ${b.guard ? `Klemmschutz ab ${b.guard} W` : "ohne Klemmschutz"}` : "Nur wenn das Einmessen nicht klappt", then(manualDialog))),
    el("h3", {}, "Motor und Wandtaster"),
    el("div", { class: "chips" }, ...testButtons(b.ip)),
    cover && group(choice("Richtung tauschen", "Wenn der Rollladen verkehrt herum fährt", async () => { if (await api("POST", `blinds/${b.id}/invert`, {})) toast("Richtung getauscht"); }),
      choice("Wandtaster", "Art der Taster und Anschluss am Shelly", then(buttonsDialog))),
    group(el("button", { type: "button", class: "item danger", onclick: () => confirmBox("Löschen", `„${label(b)}“ aus der Liste entfernen? Am Shelly selbst ändert sich nichts.`, "Löschen", () => api("DELETE", "blinds/" + b.id)) }, el("span", {}, el("b", {}, "Rollladen löschen"))))].filter(Boolean),
    [el("button", { type: "button", class: "primary", onclick: async () => { if (await save()) dlg.close(); } }, "Speichern")]);
}

/* ---------- Live-Verbindung ---------- */
let es, last = 0;
function connect() {
  es?.close(); last = Date.now();
  es = new EventSource("/api/events");
  es.onmessage = e => {
    S = JSON.parse(e.data); last = Date.now(); $("#offline").hidden = true;
    if (version && version !== S.version) return location.reload();
    version = S.version; render();
  };
}
connect();
setInterval(() => { if (Date.now() - last > 12000) { $("#offline").hidden = false; connect(); } }, 4000);
