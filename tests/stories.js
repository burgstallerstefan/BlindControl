/* User Stories im echten Browser gegen den Simulator (BC_SIM=1).
   Aufruf: node tests/stories.js http://127.0.0.1:8095 [Bilderordner] */
const { chromium } = require("playwright"), fs = require("fs"), os = require("os"), path = require("path");
const U = process.argv[2], OUT = process.argv[3];
const state = async () => (await fetch(U + "/api/state")).json();
const call = (m, p, d) => fetch(U + "/api/" + p, { method: m, headers: { "Content-Type": "application/json" }, body: d ? JSON.stringify(d) : "{}" });
const until = async (f, what, ms = 25000) => { for (const t = Date.now(); Date.now() - t < ms;) { const r = await f(); if (r) return r; await new Promise(r => setTimeout(r, 150)); } throw Error("Zeit abgelaufen: " + what); };
const eq = (a, b, what) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw Error(`${what}: ${JSON.stringify(a)} statt ${JSON.stringify(b)}`); };
const jobDone = () => until(async () => !(await state()).job.running, "Vorgang", 45000);
const blind = async n => (await state()).blinds.find(b => b.name === n);
const JPG = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q==";

(async () => {
  const b = await chromium.launch(); let failed = 0; const errors = [];
  const open = async (kiosk, w, h) => {
    const p = await b.newPage({ viewport: { width: w, height: h }, acceptDownloads: true }); p.setDefaultTimeout(6000);
    p.on("pageerror", e => errors.push(e.message)); p.on("console", m => m.type() === "error" && !/Failed to load resource/.test(m.text()) && errors.push(m.text()));
    await p.goto(U + (kiosk ? "/?kiosk=1" : "/")); await p.waitForSelector("#time:not(:text('--:--'))"); return p;
  };
  const touch = await open(true, 1024, 600), phone = await open(false, 390, 844);
  const nav = (p, v) => p.click(`nav [data-view=${v}]`);
  const story = async (name, f) => {
    const n = errors.length, t = Date.now();
    try { await f(); if (errors.length > n) throw Error("JS-Fehler: " + errors.slice(n).join("; ")); console.log(`ok     ${name} (${((Date.now() - t) / 1000).toFixed(1)} s)`); }
    catch (e) {
      failed++; console.log(`FEHLER ${name}: ${e.message.split("\n")[0]}`);
      if (OUT) { await touch.screenshot({ path: `${OUT}/story-${failed}-touch.png` }); await phone.screenshot({ path: `${OUT}/story-${failed}-handy.png` }); }
      for (const p of [touch, phone]) await p.evaluate(() => { lockOff(); dlg.close(); });
    }
  };
  const type = async (p, text) => { for (const ch of text) await p.locator("#kbd button", { hasText: new RegExp("^" + ch.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "$", "i") }).first().dispatchEvent("pointerdown"); };

  await story("Neuling: leeres System fuehrt zur Einrichtung", async () => {
    await touch.waitForSelector("#empty:visible"); await touch.click("#empty-add"); await touch.click("text=Shelly ist schon im Netz"); await jobDone();
    await until(async () => await touch.locator("#results .row").count() === 5, "5 gefundene Shellys");
  });
  const measure = async (p, sec) => { for (const end of ["oben", "unten", "oben"]) { await p.click("#dlg >> text=Fahrt starten"); await p.waitForSelector(`#dlg >> text=Ist ganz ${end}`); await p.waitForTimeout(sec * 1000); await p.click(`#dlg >> text=Ist ganz ${end}`); } };
  await story("Shelly anlegen, erkennen, benennen (Bildschirmtastatur), Zeiten messen", async () => {
    await touch.locator("#results .row").filter({ hasText: "127.0.8.2" }).locator("text=Anlegen").click();
    await touch.click("#dlg >> text=Kurz runter"); await touch.waitForSelector("#toast.show >> text=Fährt 1,5 Sekunden"); await touch.waitForTimeout(1700);
    await touch.click("#dlg >> text=Ohne Endschalter"); await touch.waitForSelector("#toast.show >> text=Bitte einen Namen");
    await touch.locator("#dlg input").click(); await touch.evaluate(() => { shift = true; drawKeyboard(); }); await type(touch, "küche"); eq(await touch.locator("#dlg input").inputValue(), "Küche", "Tastatur");
    await touch.click("#dlg >> text=Ohne Endschalter"); await touch.click("#dlg >> text=Zeiten messen"); await measure(touch, 2); await touch.click("#dlg >> text=Speichern");
    const k = await until(async () => { const k = await blind("Küche"); return k && k.up < 4 && k; }, "Küche"); if (!(k.up >= 1.9 && k.down >= 1.9 && k.down < 3)) throw Error(`gemessen ${k.up}/${k.down}`);
    await call("PATCH", "blinds/" + k.id, { up: 4.5, down: 4 });
  });
  await story("Messung abbrechen haelt den Rollladen an", async () => {
    await touch.locator("#manage .item", { hasText: "Küche" }).click(); await touch.click("#dlg >> text=Motor ohne Endschalter"); await touch.click("#dlg >> text=Zeiten messen"); await touch.click("#dlg >> text=Fahrt starten");
    await until(async () => (await blind("Küche")).state === "opening", "faehrt"); await touch.click("#dlg >> text=Abbrechen");
    await until(async () => (await blind("Küche")).state === "stopped", "haelt an", 3000); eq((await blind("Küche")).up, 4.5, "Zeit unveraendert");
  });
  await story("Shelly haelt waehrend der Messung selbst an: Nachfrage", async () => {
    await touch.locator("#manage .item", { hasText: "Küche" }).click(); await touch.click("#dlg >> text=Motor ohne Endschalter"); await touch.click("#dlg >> text=Zeiten messen"); await touch.click("#dlg >> text=Fahrt starten");
    await touch.waitForTimeout(1500); await call("POST", `blinds/${(await blind("Küche")).id}/stop`); await touch.click("#dlg >> text=Nein, nochmal"); await touch.waitForSelector("#dlg >> text=Fahrt starten"); await touch.click("#dlg >> text=Abbrechen");
  });
  await story("Schalter-Shelly wird beim Anlegen von selbst umgestellt", async () => {
    await call("POST", "setup/adopt", { ip: "127.0.8.6", name: "Terrasse", up: 4, down: 4 });
    await until(async () => (await blind("Terrasse")).profile === "cover", "Rollladen-Modus");
    for (const [ip, name] of [["127.0.8.4", "Bad"], ["127.0.8.5", "Büro"]]) await call("POST", "setup/adopt", { ip, name, up: 4, down: 4 });
  });
  await story("Neuer Shelly aus der Schachtel", async () => {
    await nav(touch, "setup"); await touch.click("#do-add"); await touch.click("text=Neuer Shelly"); await touch.click("#dlg .primary"); await jobDone();
    await touch.locator("#results >> text=Einrichten").first().click(); await touch.waitForSelector("#dlg >> text=Welches Fenster ist das?", { timeout: 45000 });
    await touch.locator("#dlg input").fill("Dachboden"); await touch.click("#dlg >> text=Später"); await until(() => blind("Dachboden"), "Dachboden"); eq([(await blind("Dachboden")).manual, (await blind("Dachboden")).pos], [false, null], "rechnet nicht selbst");
    await touch.locator("#manage .item", { hasText: "Dachboden" }).locator("text=noch nicht eingemessen").waitFor(); await touch.locator("#manage .item", { hasText: "Dachboden" }).click(); await touch.waitForSelector("#dlg >> text=Nur wenn das Einmessen nicht klappt"); await touch.click("#dlg >> text=Abbrechen");
    await call("PATCH", "blinds/" + (await blind("Dachboden")).id, { up: 4, down: 4 }); eq((await blind("Dachboden")).up, 4, "Fahrzeit");
  });
  await story("Alltag: ein Fenster hoch, Stopp, ganz zu", async () => {
    await nav(touch, "home"); const c = touch.locator(".card").filter({ hasText: "Küche" });
    await c.locator(".b-close").click(); await until(async () => (await blind("Küche")).pos === 0, "geschlossen");
    await c.locator(".b-open").click(); await until(async () => (await blind("Küche")).state === "opening", "faehrt"); await touch.waitForTimeout(1500);
    await c.locator(".b-stop").click(); const k = await until(async () => { const k = await blind("Küche"); return k.state === "stopped" && k; }, "gestoppt");
    if (!(k.pos > 15 && k.pos < 75)) throw Error("Position nach Stopp " + k.pos);
  });
  await story("Fenster auf Position ziehen", async () => {
    const box = await touch.locator(".card").filter({ hasText: "Küche" }).locator(".win").boundingBox();
    await touch.mouse.move(box.x + 60, box.y + 10); await touch.mouse.down(); await touch.mouse.move(box.x + 60, box.y + box.height * .4, { steps: 6 }); await touch.mouse.up();
    await touch.waitForTimeout(500); const k = await until(async () => { const k = await blind("Küche"); return k.state === "stopped" && k; }, "angekommen");
    if (Math.abs(k.pos - 60) > 8) throw Error("Position " + k.pos + " statt 60");
  });
  await story("Alle runter, sofort Stopp: keiner startet nach", async () => {
    await call("POST", "all/open"); await until(async () => (await state()).blinds.every(b => b.state === "stopped" || b.state === "open"), "alle offen", 30000);
    await touch.click("[data-all=close]"); await touch.waitForTimeout(500); await touch.click("[data-all=stop]"); await touch.waitForTimeout(3000);
    if ((await state()).blinds.some(b => b.state === "closing")) throw Error("faehrt nach Stopp weiter");
  });
  await story("Unbekannte Position: kein Fragezeichen, nur der Hinweis darunter", async () => {
    await nav(touch, "home");
    eq(await touch.evaluate(() => { const c = [...cards.values()][0], look = p => { paint(c, p); return [c.out.checkVisibility(), c.out.textContent]; }, r = [look(null), look(40)]; render(); return r; }), [[false, ""], [true, "40 %"]], "Prozentfeld");
  });
  await story("Handy und Touchscreen zeigen dasselbe", async () => {
    await nav(phone, "home"); await phone.locator(".card").filter({ hasText: "Bad" }).locator(".b-open").click();
    await touch.locator(".card").filter({ hasText: "Bad" }).locator("text=/Fährt hoch|Offen/").waitFor();
  });
  await story("Zeitplan: 30 Min. nach Sonnenuntergang, Standort fehlt noch", async () => {
    await nav(touch, "plans"); await touch.click("#plan-new"); await touch.click("#dlg .seg >> text=Untergang");
    await touch.locator("#dlg .places button", { hasText: "Graz" }).click();
    await touch.waitForSelector("#dlg >> text=Neuer Zeitplan"); for (let i = 0; i < 6; i++) await touch.click("#dlg [aria-label='Später']");
    await touch.locator("#dlg .chips button", { hasText: "Schließen" }).click(); await touch.locator("#dlg .primary").click();
    const s = await until(async () => { const s = await state(); return s.schedules.length === 1 && s; }, "gespeichert");
    eq([s.schedules[0].when, s.schedules[0].offset, s.schedules[0].pos, s.schedules[0].all, s.location.name], ["sunset", 30, 0, true, "Graz"], "Zeitplan");
  });
  await story("Zeitplan: nur ein Fenster, nur Wochenende, pausieren, loeschen", async () => {
    await nav(phone, "plans"); await phone.click("#plan-new"); await phone.locator("#dlg .chips button", { hasText: "Küche" }).click();
    for (const d of ["Mo", "Di", "Mi", "Do", "Fr"]) await phone.locator("#dlg .chips button", { hasText: new RegExp(`^${d}$`) }).click();
    await phone.locator("#dlg .primary").click(); await until(async () => (await state()).schedules.length === 2, "zweiter Plan");
    const p = (await state()).schedules.find(x => x.when === "time"); eq([p.days, p.all, p.blinds.length], [[5, 6], false, 1], "Auswahl");
    const row = phone.locator(".plan").filter({ hasText: "Wochenende" }); await row.locator(".sw").click();
    await until(async () => (await state()).schedules.some(x => !x.on), "pausiert"); await row.locator(".edit").click(); await phone.click("#dlg >> text=Löschen");
    await until(async () => (await state()).schedules.length === 1, "geloescht");
  });
  await story("Sonnenschutz: Himmelsrichtung waehlen, Zeitplan nach Sonne", async () => {
    await nav(phone, "plans"); await phone.click("#plan-new"); await phone.click("#dlg .seg >> text=Sonne am Fenster"); await phone.waitForSelector("#dlg >> text=Stell zuerst unter Einstellungen");
    await phone.locator("#dlg .primary").click(); await phone.waitForSelector("#toast.show >> text=Himmelsrichtung"); await phone.click("#dlg >> text=Abbrechen");
    await nav(touch, "setup"); await touch.locator("#manage .item", { hasText: "Büro" }).click(); await touch.locator("#dlg .chips button", { hasText: /^Süden$/ }).click(); await touch.locator("#dlg .primary").click();
    await touch.locator("#manage .item", { hasText: "Büro" }).locator("text=Süden").waitFor(); const o = await blind("Büro"); eq(o.facing, 180, "Richtung"); if (o.sun.length !== 1) throw Error("keine Sonnenzeit im Süden");
    await phone.click("#plan-new"); await phone.click("#dlg .seg >> text=Sonne am Fenster"); await phone.locator("#dlg .chips >> nth=0 >> text=Auf 25 %").click(); await phone.locator("#dlg .chips >> nth=1 >> text=Öffnen").click();
    await phone.locator("#dlg .primary").click(); const s = await until(async () => { const s = await state(); return s.schedules.length === 2 && s; }, "gespeichert"), p = s.schedules.find(x => x.when === "sun"); eq([p.pos, p.after, p.all], [25, 100, true], "Plan");
    await phone.locator(".plan", { hasText: "sobald die Sonne aufs Fenster scheint, danach öffnen" }).locator(".edit").click(); eq(await phone.locator("#dlg .chips >> nth=1 >> .on").textContent(), "Öffnen", "beim Bearbeiten"); await phone.click("#dlg >> text=Löschen"); await until(async () => (await state()).schedules.length === 1, "geloescht");
  });
  await story("Einmessen: der Shelly misst selbst, danach keine Handzeiten mehr", async () => {
    await nav(touch, "setup"); const item = touch.locator("#manage .item", { hasText: "Bad" }); await item.click();
    await touch.locator("#dlg input").fill("Badezimmer"); await touch.locator("#dlg .item", { hasText: "fährt einmal ganz auf" }).click(); await touch.waitForSelector("#dlg >> text=erkennt dabei die Endschalter"); await touch.locator("#dlg .primary").click(); await until(async () => (await blind("Badezimmer"))?.calibrated, "eingemessen", 20000); await jobDone();
    eq((await state()).blinds.some(x => x.name === "Badezimmer"), true, "Name nicht verloren"); await call("PATCH", "blinds/" + (await blind("Badezimmer")).id, { name: "Bad" }); await item.locator("text=eingemessen").waitFor(); await item.click(); await touch.waitForSelector("#dlg >> text=Neu einmessen"); eq(await touch.locator("#dlg >> text=Motor ohne Endschalter").count(), 0, "keine Handzeiten"); await touch.click("#dlg >> text=Abbrechen");
    await call("POST", `blinds/${(await blind("Bad")).id}/position`, { pos: 40 }); await until(async () => { const b = await blind("Bad"); return b.pos === 40 && b.state === "stopped"; }, "40 Prozent", 15000);
  });
  await story("Wandtaster: Art waehlen, bleibt gespeichert", async () => {
    const open = async () => { await nav(touch, "setup"); await touch.locator("#manage .item", { hasText: "Büro" }).click(); await touch.click("#dlg >> text=Art der Taster"); await touch.waitForSelector("#dlg h2 >> text=: Wandtaster"); };
    await open(); eq(await touch.locator("#dlg [aria-checked=true] b").textContent(), "Zwei Taster", "Vorgabe");
    await touch.click("#dlg >> text=Ein Taster"); await touch.waitForSelector("#dlg >> text=auf, stopp, zu, stopp"); await touch.click("#dlg >> text=Taster an S2"); await touch.locator("#dlg .primary").click(); await touch.waitForSelector("#toast.show >> text=Gespeichert");
    await open(); eq([await touch.locator("#dlg [aria-checked=true] b").textContent(), await touch.locator("#dlg .chips .on").textContent()], ["Ein Taster", "Taster an S2"], "gespeichert");
    await touch.click("#dlg >> text=Ohne Wandtaster"); eq(await touch.locator("#dlg >> text=Anschluss am Shelly").isVisible(), false, "Anschluss ausgeblendet"); await touch.click("#dlg >> text=Abbrechen");
  });
  await story("Alle in Ausgangsposition: fahren auf, lassen sich stoppen", async () => {
    await nav(touch, "setup"); await touch.click("#do-home"); await touch.click("#dlg >> text=Alle auffahren"); await until(async () => (await state()).blinds.filter(x => x.online).every(x => x.state === "opening" || x.pos === 100), "alle fahren");
    await nav(touch, "home"); await call("POST", "all/stop", {}); await until(async () => (await state()).blinds.every(x => x.state !== "opening"), "gestoppt"); await touch.waitForTimeout(2500);
  });
  await story("Zeitplan nach Himmelsrichtung: alle Fenster im Sueden und Osten", async () => {
    const all = (await state()).blinds, id = n => all.find(x => x.name === n).id, [ne, w] = all.filter(x => x.name !== "Büro"); await call("PATCH", "blinds/" + ne.id, { facing: 45 }); await call("PATCH", "blinds/" + w.id, { facing: 270 }); await phone.waitForTimeout(400);
    await phone.click("#plan-new"); const dir = t => phone.locator("#dlg .dirs button", { hasText: new RegExp(`^${t}$`) }).click(), on = async () => (await phone.locator("#dlg .dirs .on").allTextContents()).sort().join();
    await dir("Osten"); eq(await on(), "Osten", "nur Osten"); await dir("Norden"); eq(await on(), "Norden,Nordosten,Osten", "Nordosten kommt mit"); await dir("Westen"); await dir("Westen"); await dir("Süden");
    await phone.locator("#dlg .primary").click(); const p = (await until(async () => { const s = await state(); return s.schedules.length === 2 && s; }, "gespeichert")).schedules.find(x => !x.all); eq([...p.blinds].sort(), [id("Büro"), ne.id].sort(), "Auswahl");
    await call("PUT", "schedules", { schedules: (await state()).schedules.filter(x => x.all) }); for (const x of [ne, w]) await call("PATCH", "blinds/" + x.id, { facing: x.facing });
  });
  await story("Bildschirm drehen: Wahl geht an den Touchscreen", async () => {
    await touch.evaluate(() => { window.webkit = { messageHandlers: { drehung: { postMessage: x => window.gedreht = x } } }; });
    await nav(phone, "setup"); await phone.click("#do-rotate"); await phone.locator("#dlg .chips button", { hasText: /^90°$/ }).click(); await phone.locator("#dlg .primary").click();
    await touch.waitForFunction(() => window.gedreht === "90"); eq((await state()).screen.mode, "both", "uebrige Einstellung"); await call("PUT", "screen", { rotate: 0 }); await touch.waitForFunction(() => window.gedreht === "0"); await nav(phone, "plans");
  });
  await story("Gedrehter Touchscreen: Bild und Beruehrung passen zusammen", async () => {
    const file = "file://" + require("path").resolve(__dirname, "../image/files/usr/share/blindcontrol/gedreht.html"), W = 1024, H = 600;
    // Gleiche Umrechnung wie beim Logo (test_boot_logo_and_rotation)
    for (const deg of [90, 180, 270]) {
      const page = await b.newPage({ viewport: { width: W, height: H } });
      await page.goto(`${file}?server=${new URL(U).host}&grad=${deg}`);
      const f = page.frameLocator("#f"); await f.locator("#time:not(:text('--:--'))").waitFor(); // erst dann ist die App bereit
      const inner = page.frames().find(x => x.url().includes("kiosk")), size = await inner.evaluate(() => [innerWidth, innerHeight]);
      eq(size, deg === 180 ? [W, H] : [H, W], `Groesse bei ${deg}`);
      const at = await inner.evaluate(() => { const r = document.querySelector("nav [data-view=setup]").getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; });
      const [x, y] = deg === 90 ? [at[1], H - at[0]] : deg === 180 ? [W - at[0], H - at[1]] : [W - at[1], at[0]];
      await inner.evaluate(() => { window.taps = []; for (const t of ["pointerdown", "click"]) addEventListener(t, e => taps.push([t, e.clientX, e.clientY, e.target.tagName, e.target.id]), true); });
      await page.mouse.click(x, y);
      try { await f.locator("#manage").waitFor({ timeout: 5000 }); }
      catch { throw Error(`Tippen auf ${at} bei ${deg} kam nicht an: ` + JSON.stringify(await inner.evaluate(() => [taps, [...document.querySelectorAll("dialog[open]")].map(d => d.innerText)]))); }
      const r = await page.locator("#f").boundingBox(); eq([r.x, r.y, r.width, r.height], [0, 0, W, H], `Rahmen bei ${deg}`);
      await page.close();
    }
  });
  await story("Zitternder Touchscreen: ein Tipp ist genau ein Klick, Wischen keiner", async () => {
    const c = await b.newContext({ viewport: { width: 800, height: 480 }, hasTouch: true }), p = await c.newPage(), cdp = await c.newCDPSession(p); p.setDefaultTimeout(5000);
    await p.goto(U + "/?kiosk=1"); await p.waitForSelector("#time:not(:text('--:--'))");
    await p.evaluate(() => { window.clicks = 0; document.querySelector("nav").addEventListener("click", () => clicks++); });
    const finger = async (type, x, y) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: type === "touchEnd" ? [] : [{ x, y }] }), wait = ms => p.waitForTimeout(ms);
    const tap = async (sel, moves) => { const r = await p.locator(sel).boundingBox(), x = r.x + r.width / 2, y = r.y + r.height / 2; await finger("touchStart", x, y); for (const [dx, dy] of moves) await finger("touchMove", x + dx, y + dy); await finger("touchEnd"); return [x, y]; };
    await tap("nav [data-view=setup]", []); await p.waitForSelector("#setup:visible"); await wait(400); eq(await p.evaluate(() => clicks), 1, "ruhiger Tipp");
    await tap("nav [data-view=plans]", [[9, -12], [-8, 14], [15, 3]]); await p.waitForSelector("#plan-new:visible"); await wait(400); eq(await p.evaluate(() => clicks), 2, "zittriger Tipp");
    const [x, y] = await tap("nav [data-view=home]", []); await finger("touchStart", x, y); await finger("touchEnd"); await wait(400); eq(await p.evaluate(() => clicks), 3, "geprellter Tipp");
    await tap("nav [data-view=setup]", [[0, -20], [0, -45], [0, -70]]); await wait(400); eq(await p.evaluate(() => clicks), 3, "Wischen");
    await tap("nav [data-view=setup]", []); await p.waitForSelector("#setup:visible"); await wait(200);
    // Beim Schieben geht der Finger kurz verloren, und ein Wert springt: kein Klick, es wird weitergeschoben
    await p.evaluate(() => { window.wrong = 0; document.querySelector("#page").addEventListener("click", () => wrong++); });
    const top = () => p.evaluate(() => document.querySelector("#page").scrollTop);
    await finger("touchStart", 400, 420); for (const y of [414, 408]) await finger("touchMove", 400, y); await finger("touchEnd"); await wait(30);
    await finger("touchStart", 402, 400); for (const y of [380, 350, 320]) { await finger("touchMove", 400, y); await wait(15); }
    await finger("touchMove", 90, 40); await finger("touchMove", 400, 300); await finger("touchEnd"); await wait(40);
    const mid = await top(); await finger("touchStart", 398, 290); for (const y of [270, 240, 210]) { await finger("touchMove", 400, y); await wait(15); } await finger("touchEnd"); await wait(150);
    await finger("touchStart", 400, 205); await finger("touchEnd"); await wait(500);
    const low = await top(); if (mid < 50 || mid > 140 || low < mid + 50) throw Error(`Schieben mit Aussetzern: ${mid}, ${low}`);
    await wait(400); await finger("touchStart", 400, 300); for (const y of [294, 288, 284]) await finger("touchMove", 400, y); await finger("touchEnd"); await wait(250); // kurzer Ansatz zum Schieben
    if (await p.evaluate(() => trail.length) < 30) throw Error("Rohdaten fehlen");
    eq(await p.evaluate(() => wrong), 0, "Klick beim Schieben"); if (!await p.locator("#setup").isVisible() || await p.locator("dialog[open]").count()) throw Error("beim Schieben etwas geoeffnet");
    await c.close();
  });
  await story("Gedreht am Touchscreen: Tippen, Schieben und Ziehen in die richtige Richtung", async () => {
    const file = "file://" + require("path").resolve(__dirname, "../image/files/usr/share/blindcontrol/gedreht.html"), W = 800, H = 480;
    for (const deg of [90, 180, 270]) {
      const c = await b.newContext({ viewport: { width: W, height: H }, hasTouch: true }), p = await c.newPage(), cdp = await c.newCDPSession(p); p.on("pageerror", e => errors.push(e.message));
      await p.goto(`${file}?server=${new URL(U).host}&grad=${deg}`);
      const f = p.frameLocator("#f"); await f.locator("#time:not(:text('--:--'))").waitFor(); const app = p.frames().find(x => x.url().includes("kiosk"));
      const glass = (x, y) => deg === 90 ? { x: y, y: H - x } : deg === 180 ? { x: W - x, y: H - y } : { x: W - y, y: x };
      const swipe = async (x, y, moves) => { const send = (type, q) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: q ? [glass(...q)] : [] }); await send("touchStart", [x, y]); for (const [dx, dy] of moves) { await send("touchMove", [x + dx, y + dy]); await p.waitForTimeout(20); } await send("touchEnd"); await p.waitForTimeout(250); };
      const mid = sel => app.evaluate(s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }, sel);
      await swipe(...await mid(".card .win"), [[0, -8], [0, -20], [0, -32]]); // Ziehen am Fenster stellt die Position ein
      await swipe(...await mid("nav [data-view=setup]"), [[8, -9], [-6, 11]]); await f.locator("#setup").waitFor({ timeout: 5000 });
      const top = () => app.evaluate(() => document.querySelector("#page").scrollTop);
      eq(await top(), 0, "Anfang"); await swipe(...await mid("#page"), [[0, -30], [0, -60], [0, -90], [0, -120]]); const low = await top();
      if (low < 80) throw Error(`Schieben nach oben bei ${deg}: ${low}`);
      await swipe(...await mid("#page"), [[0, 30], [0, 60], [0, 90]]); if (await top() >= low) throw Error(`Schieben nach unten bei ${deg}`);
      await c.close();
    }
    await call("POST", "all/stop", {});
  });
  await story("Zeitplan ohne Tage wird verstaendlich abgelehnt", async () => {
    await phone.click("#plan-new"); for (const d of ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]) await phone.locator("#dlg .chips button", { hasText: new RegExp(`^${d}$`) }).click();
    await phone.locator("#dlg .primary").click(); await phone.waitForSelector("#toast.show >> text=mindestens einen Tag"); await phone.click("#dlg >> text=Abbrechen"); eq((await state()).schedules.length, 1, "Anzahl");
  });
  await story("Fahrzeiten auf andere Fenster uebernehmen", async () => {
    await nav(touch, "setup"); await touch.locator("#manage .item", { hasText: "Küche" }).click(); await touch.click("#dlg >> text=Motor ohne Endschalter"); await touch.click("text=Auch für andere Fenster …");
    await touch.locator("#dlg .chips button", { hasText: "Büro" }).click(); await touch.locator("#dlg .primary").click();
    await until(async () => (await blind("Büro")).up === 4.5, "Zeit"); eq((await blind("Bad")).up, 4, "Bad unveraendert");
  });
  await story("Shelly faellt aus: Leiste, ausgegraut, uebrige gehen weiter", async () => {
    await call("POST", "import", { blinds: [{ ip: "127.0.8.12", name: "Keller" }] });
    await nav(touch, "home"); await touch.waitForSelector("#alarm:visible >> text=Keller"); await touch.click("#alarm-bar"); await touch.waitForSelector("#alarm-list >> text=Hat der Shelly Strom");
    await touch.locator(".card.gone", { hasText: "Keller" }).waitFor(); await touch.click("#alarm-bar"); 
    const quiet = touch.waitForResponse(r => r.url().endsWith("/api/all/open"), { timeout: 20000 }); await touch.click("[data-all=open]"); eq((await (await quiet).json()).failed.some(t => t.startsWith("Keller")), true, "gemeldet");
    await touch.waitForTimeout(300); eq(await touch.locator("#toast.show", { hasText: "Keller" }).count(), 0, "kein doppelter Hinweis");
    if (!["opening", "open", "stopped"].includes((await blind("Büro")).state)) throw Error("Büro faehrt nicht");
    if (await touch.locator("#alarm-list").isVisible()) await touch.click("#alarm-bar");
    await touch.click("#alarm-x"); await touch.waitForSelector("#alarm", { state: "hidden" }); await phone.waitForSelector("#alarm", { state: "hidden" });
    await touch.waitForSelector("nav .fault"); await nav(touch, "setup"); await touch.locator("#faults .item", { hasText: "Keller" }).waitFor();
    eq(await touch.evaluate(() => [...document.querySelectorAll("nav button")].every(b => b.scrollWidth <= b.clientWidth)), true, "Leiste passt");
    if (OUT) await touch.screenshot({ path: `${OUT}/ausgeblendet.png` });
    await touch.click("#do-faults"); await touch.waitForSelector("#alarm-list:visible >> text=Keller"); await touch.waitForSelector("#do-faults", { state: "hidden" }); await touch.click("#alarm-bar"); if (OUT) await touch.screenshot({ path: `${OUT}/balken.png` }); await nav(touch, "home");
    await call("DELETE", "blinds/" + (await blind("Keller")).id); await touch.waitForSelector("#alarm", { state: "hidden" });
  });
  await story("Sperrbildschirm: Tipp weckt nur auf", async () => {
    await call("POST", "photos", { jpeg: JPG }); await until(async () => (await state()).photos.length === 1, "Foto");
    await touch.waitForTimeout(400); await touch.evaluate(() => { touched = Date.now() - 6 * 60000; }); await touch.waitForSelector("#lock:visible");
    let posts = 0; const count = r => { if (r.method() === "POST") posts++; }; touch.on("request", count);
    await touch.mouse.click(790, 64); await touch.waitForSelector("#lock", { state: "hidden" }); await touch.waitForTimeout(400); touch.off("request", count); eq(posts, 0, "Befehle beim Aufwecken");
  });
  await story("Im Heimnetz suchen: einzeln uebernehmen, dann mehrere, die Lueftung bleibt", async () => {
    const before = (await state()).blinds.length;
    await nav(phone, "setup"); await phone.click("#do-add"); await phone.click("#dlg >> text=Im Heimnetz suchen"); await jobDone(); await phone.waitForSelector("#job-text >> text=3 Shellys im Heimnetz gefunden");
    const row = n => phone.locator("#results .row", { hasText: n });
    await row("Kabinett").locator("button").click(); await phone.waitForSelector("#dlg >> text=zum Beispiel eine Lüftung"); if (OUT) await phone.screenshot({ path: OUT + "/heimnetz-frage.png" });
    await phone.click("#dlg button >> text=Abbrechen"); eq((await state()).blinds.length, before, "Abbrechen aendert nichts");
    await row("Kabinett").locator("button").click(); await phone.locator("#dlg .primary").click(); await phone.waitForSelector("#dlg >> text=Welches Fenster ist das?", { timeout: 30000 });
    await phone.locator("#dlg input").first().fill("Kabinett"); await phone.click("#dlg >> text=Später"); const k = await until(() => blind("Kabinett"), "Kabinett"); eq(k.ip.startsWith("127.0.8."), true, "am Hotspot");
    await phone.click("#results >> text=Alle anlegen"); await phone.waitForSelector("#dlg >> text=Lüftung"); eq(await phone.locator("#dlg [aria-checked=true]").count(), 0, "nichts vorausgewaehlt"); eq(await phone.locator("#dlg .primary").isDisabled(), true, "Knopf gesperrt");
    // Laeuft die Suche nach dem letzten Treffer noch weiter, muss der Knopf am Ende trotzdem kommen
    eq(await phone.evaluate(() => { const was = S.job.running, all = () => /Alle anlegen/.test($("#results").textContent); S.job.running = true; render(); const during = all(); S.job.running = false; render(); const after = all(); S.job.running = was; return [during, after]; }), [false, true], "Alle anlegen nach der Suche");
    await phone.locator("#dlg .item", { hasText: "Stiege" }).click(); await phone.waitForSelector("#dlg .primary >> text=1 anlegen"); await phone.waitForTimeout(400); if (OUT) await phone.screenshot({ path: OUT + "/alle-anlegen.png" });
    await phone.locator("#dlg .primary").click(); await until(() => blind("Stiege"), "Stiege", 30000); await jobDone(); await phone.waitForSelector("#job-text >> text=1 von 1 angelegt");
    eq(await phone.locator("#results .row").count(), 1, "nur die Lueftung bleibt uebrig"); await row("Lüftung").waitFor(); eq(!!(await blind("Lüftung")), false, "Lueftung nicht angelegt");
    for (const n of ["Kabinett", "Stiege"]) await call("DELETE", "blinds/" + (await blind(n)).id);
  });
  await story("Kalender abonnieren, ansehen, am Sperrbildschirm, entfernen", async () => {
    const pad = n => String(n).padStart(2, "0"), now = (await state()).clock.date, plus = d => { const t = new Date(now + "T12:00Z"); t.setUTCDate(t.getUTCDate() + d); return t.toISOString().slice(0, 10).replace(/-/g, ""); };
    const ev = (...l) => `BEGIN:VEVENT\r\n${l.join("\r\n")}\r\nEND:VEVENT\r\n`, file = name => `BEGIN:VCALENDAR\r\nX-WR-CALNAME:${name}\r\n` + ev(`DTSTART:${plus(1)}T083000`, `DTEND:${plus(1)}T093000`, "SUMMARY:Zahnarzt 🦷") + ev(`DTSTART;VALUE=DATE:${plus(2)}`, `DTEND;VALUE=DATE:${plus(6)}`, "SUMMARY:Urlaub am Meer mit der ganzen Familie und den Großeltern")
      + ev(`DTSTART:${plus(-20)}T190000`, `DTEND:${plus(-20)}T203000`, "RRULE:FREQ=DAILY", "SUMMARY:<b>Yoga</b>") + "END:VCALENDAR\r\n";
    const srv = require("http").createServer((q, r) => { r.writeHead(q.url.startsWith("/k") ? 200 : 404); r.end(file(q.url.includes("2") ? "Arbeit" : "Familie")); }); await new Promise(r => srv.listen(8097, "127.0.0.1", r));
    try {
      await nav(phone, "setup"); await phone.click("#do-cal"); await phone.waitForSelector("#dlg >> text=Nur zum Ansehen"); await phone.click("#dlg >> text=Abbrechen");
      await nav(touch, "cal"); await touch.waitForSelector("#cal-empty:visible"); await touch.screenshot({ path: OUT + "/kalender-leer.png" }); await touch.click("#cal-first"); await touch.waitForSelector("#dlg >> text=Privatadresse"); await touch.click("#dlg >> text=Abbrechen");
      await nav(phone, "cal"); await phone.click("#cal-first");
      await phone.locator("#dlg input").first().fill("http://127.0.0.1:8097/falsch"); await phone.locator("#dlg .primary").click(); await phone.waitForSelector("#toast.show >> text=gibt es keinen Kalender");
      await phone.locator("#dlg input").first().fill("http://127.0.0.1:8097/k1"); await phone.locator("#dlg .primary").click(); await phone.waitForSelector("#toast.show >> text=Familie"); await phone.waitForSelector("#dlg", { state: "hidden" });
      await nav(phone, "cal"); await phone.waitForSelector("#cal >> text=Zahnarzt 🦷"); await phone.waitForSelector("#cal >> text=08:30 – 09:30"); await phone.waitForSelector("#cal >> text=Morgen,"); await phone.locator("#cal b", { hasText: "<b>Yoga</b>" }).first().waitFor();
      eq(await phone.locator("#cal-list button, #cal input").count(), 0, "nur Anzeige"); await phone.screenshot({ path: OUT + "/kalender-handy.png" });
      await call("POST", "calendars", { url: "http://127.0.0.1:8097/k2" }); await nav(touch, "cal"); await touch.waitForSelector("#cal .dot.c1:visible"); await touch.waitForTimeout(200); await touch.screenshot({ path: OUT + "/kalender.png" });
      eq(await touch.locator("#cal b", { hasText: "🦷" }).count(), 0, "Smileys am Pi");
      // Sperrbildschirm: Foto, Uhr, Kalender im Wechsel
      const turns = await touch.evaluate(async () => { const out = []; S.sun.sky = "day"; lockOn(); for (let i = 0; i < 7; i++) { out.push(turn); nextSlide(); } while (turn !== "cal") nextSlide(); return out; });
      eq(turns.slice(0, 6), ["photo", "clock", "cal", "photo", "clock", "cal"], "Reihenfolge"); await touch.waitForSelector("#lock.cal #lock-cal >> text=Zahnarzt"); await touch.waitForTimeout(1500); await touch.screenshot({ path: OUT + "/sperre-kalender.png" });
      const cut = await touch.evaluate(() => { const b = document.querySelector("#lock-cal"), r = b.getBoundingClientRect(); return [...b.children].filter(c => c.getBoundingClientRect().bottom > r.bottom + 2).length; }); eq(cut, 0, "abgeschnittene Zeilen");
      eq(await touch.locator("#lock-cal b", { hasText: "Urlaub" }).count() <= 2, true, "Mehrtaegiges nur einmal je Kalender");
      await touch.evaluate(() => lockOff()); await call("PUT", "screen", { mode: "calendar" }); await until(() => touch.evaluate(() => S.screen.mode === "calendar"), "Nur Kalender");
      eq(await touch.evaluate(() => { lockOn(); const a = turn; nextSlide(); const b = turn; lockOff(); return [a, b]; }), ["cal", "cal"], "nur Kalender"); await call("PUT", "screen", { mode: "both" });
      for (let i = 0; i < 2; i++) { await nav(phone, "setup"); await phone.click("#do-cal"); await phone.locator("#dlg >> text=Entfernen").first().click(); await phone.locator("#dlg .primary").click(); await until(() => phone.evaluate(i => S.calendar.list.length === 1 - i, i), "entfernt"); }
      await nav(touch, "cal"); await touch.waitForSelector("#cal-empty:visible");
      eq(await touch.evaluate(() => { S.sun.sky = "day"; lockOn(); const o = []; for (let i = 0; i < 4; i++) { o.push(turn); nextSlide(); } lockOff(); return o; }), ["photo", "clock", "photo", "clock"], "ohne Kalender wie bisher");
    } finally { srv.close(); }
  });
  await story("Verschobener Touch wird eingestellt, Tastatur kommt auch ohne aktives Fenster", async () => {
    const c = await b.newContext({ viewport: { width: 800, height: 480 }, hasTouch: true }), p = await c.newPage(), cdp = await c.newCDPSession(p); p.setDefaultTimeout(6000);
    await p.addInitScript(() => addEventListener("focusin", e => e.stopImmediatePropagation(), true)); // wie am Pi ohne Tastatur
    await p.goto(U + "/?kiosk=1"); await p.waitForSelector("#time:not(:text('--:--'))");
    const skew = (x, y) => [(x - 40) * .92 + 10, (y - 6) * .96 + .02 * x], send = (type, pts) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: pts });
    const tap = async (x, y, ms = 0) => { const [u, v] = skew(x, y); await send("touchStart", [{ x: Math.max(0, u), y: Math.max(0, v) }]); await p.waitForTimeout(30); await send("touchEnd", []); await p.waitForTimeout(ms); };
    const on = async (l, ms = 250) => { await l.scrollIntoViewIfNeeded(); const r = await l.boundingBox(); await tap(r.x + r.width / 2, r.y + r.height / 2, ms); };
    await p.evaluate(() => { show("setup"); document.querySelector("#do-touch").click(); }); await p.waitForTimeout(450);
    for (const [u, v] of [[.1, .12], [.9, .12], [.9, .88], [.1, .88], [.5, .5]]) await tap(u * 800, v * 480, 700);
    await p.waitForSelector("#calib", { state: "hidden" }); await until(async () => (await state()).screen.touch, "Korrektur gespeichert"); await p.waitForTimeout(300);
    await on(p.locator("#do-net")); await on(p.locator("#dlg >> text=WLAN suchen")); const row = p.locator("#dlg .row", { hasText: "Zuhause" }); await row.waitFor(); await on(row.locator("button"));
    await p.waitForSelector("#kbd:visible"); const key = k => p.locator("#kbd button", { hasText: new RegExp(`^${k}$`, "i") });
    for (const k of "werter") await on(key(k), 0); // schnell hintereinander
    await p.waitForTimeout(300); eq((await p.locator("#dlg input").inputValue()).toLowerCase(), "werter", "getippt");
    await call("PUT", "screen", { touch: [1, 0, 0, 0, 1, 0] }); await c.close();
  });
  await story("Internet: falsches, dann richtiges Passwort", async () => {
    const go = async pw => { await nav(touch, "setup"); await touch.click("#do-net"); await touch.click("text=WLAN suchen"); await jobDone(); const row = touch.locator("#dlg .row", { hasText: "Zuhause" }); await row.waitFor(); const y = (await row.boundingBox()).y; if (y < 0 || y > 480) throw Error("Liste nicht sichtbar"); await row.locator("button").click(); await touch.locator("#dlg input").fill(pw); await touch.locator("#dlg .primary").click(); await touch.waitForTimeout(300); await jobDone(); };
    await go("falsch123"); await touch.waitForSelector("#dlg .note.err >> text=Stimmt das Passwort"); await touch.click("#dlg >> text=Abbrechen"); await go("richtig1"); await touch.waitForSelector("#dlg >> text=Mit Zuhause verbunden"); await touch.click("#dlg >> text=Abbrechen"); await touch.waitForSelector("#net-text >> text=Verbunden mit Zuhause");
  });
  let zip;
  await story("Backup am Handy speichern", async () => {
    await nav(phone, "setup"); const [d] = await Promise.all([phone.waitForEvent("download"), phone.click("text=Backup herunterladen")]);
    zip = path.join(os.tmpdir(), "bc-story-backup.zip"); await d.saveAs(zip); if (fs.statSync(zip).size < 500) throw Error("Backup zu klein");
  });
  await story("Missgeschick: alles geloescht, Backup holt es zurueck", async () => {
    const before = await state(); for (const x of before.blinds) await call("DELETE", "blinds/" + x.id); await touch.evaluate(() => show("home")); await touch.waitForSelector("#empty:visible");
    await phone.setInputFiles("#file", zip); await phone.click("#dlg >> text=Wiederherstellen >> nth=-1"); await until(async () => (await state()).blinds.length === before.blinds.length, "zurueck"); await jobDone();
    const now = await state(), core = s => [s.blinds.map(x => [x.id, x.name, x.ip, x.up, x.down]), s.schedules, s.location, s.screen, s.photos]; eq(core(now), core(before), "Inhalt");
    await touch.locator(".card", { hasText: "Küche" }).waitFor();
  });
  await story("Falsche Datei als Backup: klare Meldung, nichts geaendert", async () => {
    const n = (await state()).blinds.length, f = path.join(os.tmpdir(), "bc-kaputt.zip"); fs.writeFileSync(f, "kein zip"); await phone.setInputFiles("#file", f);
    await phone.click("#dlg >> text=Wiederherstellen >> nth=-1"); await phone.waitForSelector("#toast.show >> text=kein gültiges"); eq((await state()).blinds.length, n, "Anzahl");
  });
  await story("Hotspot-Passwort aendern", async () => {
    await nav(touch, "setup"); await touch.click("#do-pass"); await touch.locator("#dlg input").fill("kurz"); await touch.locator("#dlg .primary").click(); await touch.waitForSelector("#toast.show");
    await touch.locator("#dlg input").fill("sehr-geheim-1"); await touch.locator("#dlg .primary").click(); await touch.waitForTimeout(300); await jobDone(); await touch.waitForSelector("#job >> text=Passwort geändert");
  });
  await story("Doppeltippen und zwei Geraete gleichzeitig schaden nicht", async () => {
    await nav(touch, "home"); await nav(phone, "home"); const c = touch.locator(".card", { hasText: "Bad" }), d = phone.locator(".card", { hasText: "Bad" });
    await c.locator(".b-open").dblclick(); await Promise.all([c.locator(".b-close").click(), d.locator(".b-stop").click(), c.locator(".b-open").click()]); await call("POST", `blinds/${(await blind("Bad")).id}/stop`);
    await until(async () => ["stopped", "open", "closed"].includes((await blind("Bad")).state), "Ruhe");
  });
  await story("Raspberry Pis: Werte beider Geraete, Warnung bei Hitze und schwachem Netzteil", async () => {
    const ip = Object.values(os.networkInterfaces()).flat().find(i => i.family === "IPv4" && !i.internal).address, far = U.replace("127.0.0.1", ip);
    const send = d => fetch(`${far}/api/repeater`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d) });
    const info = { temp: 52, uptime: 266400, mem: 41, free: 11.2, total: 14.8, model: "Raspberry Pi 3 Model B Rev 1.2", version: "2.0.11", hot: false, low: false };
    await nav(touch, "setup"); await nav(phone, "setup"); await touch.waitForSelector("#pis >> text=Main-Pi");
    await touch.waitForSelector("#pis >> text=Hat sich noch nie gemeldet"); await send(info);
    for (const p of [touch, phone]) for (const t of ["52 °C", "In Ordnung", "3 Tage", "11,2 von 14,8 GB", "41 %", "2.0.11", ip]) await p.waitForSelector(`#pis .pi:nth-child(2) >> text=${t}`);
    await send({ ...info, temp: 83, hot: true, low: true }); await phone.waitForSelector("#alarm-text >> text=2 Warnungen"); eq(await phone.evaluate(() => alarm.className), "warn", "Farbe"); await phone.click("#alarm-bar");
    await phone.waitForSelector("#alarm-list >> text=Zu heiß (83 °C)"); await phone.waitForSelector("#alarm-list >> text=Zu wenig Strom"); await phone.click("#alarm-bar");
    if (OUT) for (const [p, n] of [[touch, "touch"], [phone, "handy"]]) { await p.locator("#pis").scrollIntoViewIfNeeded(); await p.screenshot({ path: `${OUT}/pis-${n}.png` }); }
    await send(info); await until(async () => !(await phone.locator("#pis .bad").count()), "Warnung weg");
    await send({ ...info, wlan: "Chip meldet sich nicht (mmc1: error -110)" }); await phone.waitForSelector("#alarm-text >> text=Hotspot ShellyAP läuft nicht"); eq(await phone.evaluate(() => alarm.className), "", "Farbe");
    await phone.waitForSelector("#pis >> text=ShellyAP läuft nicht: Chip"); await phone.waitForSelector("#links >> text=Kabel verbunden. ShellyAP läuft nicht");
    if (OUT) await phone.screenshot({ path: `${OUT}/hotspot.png` });
    const v = (await state()).version; await send({ ...info, wlan: "In Ordnung" }); await phone.waitForSelector("#alarm-text >> text=Der Repeater bekommt"); eq(await phone.evaluate(() => [alarm.className, $("#alarm-x").hidden]), ["info", true], "Info");
    if (OUT) await phone.screenshot({ path: `${OUT}/info.png` });
    await send({ ...info, version: v, wlan: "In Ordnung" }); await phone.waitForSelector("#alarm", { state: "hidden" }); // von selbst wieder weg
  });
  await story("Hotspot-Passwort nachsehen", async () => {
    await nav(phone, "setup"); await phone.click("#do-pass"); await phone.click("#dlg >> text=Anzeigen"); await until(async () => !(await phone.locator("#dlg >> text=••••").count()), "Passwort sichtbar");
    if (OUT) await phone.screenshot({ path: `${OUT}/passwort.png` }); await phone.keyboard.press("Escape"); await phone.waitForSelector("#dlg", { state: "hidden" });
  });
  await story("Seiten passen auf alle Bildschirmgroessen", async () => {
    for (const [w, h] of [[800, 480], [1024, 600], [1280, 800], [1920, 1080], [360, 640]]) { await phone.setViewportSize({ width: w, height: h });
      for (const v of ["home", "plans", "setup"]) { await nav(phone, v); const o = await phone.evaluate(() => [document.documentElement.scrollWidth > innerWidth, page.scrollWidth > page.clientWidth]); eq(o, [false, false], `${w}x${h} ${v}`); } }
  });
  console.log(failed ? `${failed} FEHLGESCHLAGEN` : "alle bestanden"); await b.close(); process.exit(failed ? 1 : 0);
})();
