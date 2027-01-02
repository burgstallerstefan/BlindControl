/* Oeffnet jedes Dialogfenster in mehreren Groessen, prueft Ueberlauf, Griffflaechen und Lesbarkeit und macht Bilder.
   Aufruf: node tests/dialoge.js http://127.0.0.1:8095 Bilderordner */
const { chromium } = require("playwright"); const U = process.argv[2], OUT = process.argv[3];
const call = (m, p, d) => fetch(U + "/api/" + p, { method: m, headers: { "Content-Type": "application/json" }, body: JSON.stringify(d || {}) }).then(r => r.json());
(async () => {
  const b = await chromium.launch(); let bad = 0;
  await call("PUT", "location", { name: "Vöcklabruck" });
  for (const [ip, name, facing] of [["127.0.8.2", "Küche", 180], ["127.0.8.3", "Wohnzimmer großes Fenster Süd", 135], ["127.0.8.4", "Bad", null], ["127.0.8.5", "Schlafzimmer", 90]]) { const r = await call("POST", "setup/adopt", ip === "127.0.8.2" ? { ip, name } : { ip, name, up: 9, down: 8 }); if (r.id) await call("PATCH", "blinds/" + r.id, { facing }); }
  await call("PUT", "schedules", { schedules: [{ when: "sun", days: [0, 1, 2, 3, 4, 5, 6], all: true, pos: 25, after: 100, limit: "08:00" }, { when: "sunset", offset: 30, days: [0, 1, 2, 3, 4, 5, 6], all: true, pos: 0 }] });
  const day = d => new Date(Date.now() + d * 864e5).toISOString().slice(0, 10).replace(/-/g, ""), srv = require("http").createServer((q, r) => r.end(`BEGIN:VCALENDAR\r\nX-WR-CALNAME:Kalender der ganzen Familie ${q.url}\r\n` + [1, 1, 2, 5].map((d, i) => `BEGIN:VEVENT\r\nDTSTART:${day(d)}T1${i}0000\r\nDTEND:${day(d)}T1${i}4500\r\nSUMMARY:Elternabend Volksschule und danach noch Musikschulanmeldung ${i}\r\nEND:VEVENT\r\n`).join("") + "END:VCALENDAR")).listen(8097, "127.0.0.1");
  for (const n of [1, 2]) await call("POST", "calendars", { url: "http://127.0.0.1:8097/" + n });
  const D = { kalender: ["cal"], abos: ["setup", "#do-cal"], abo: ["setup", "#do-cal", "#dlg >> text=Abonnieren"], abo_dav: ["setup", "#do-cal", "#dlg >> text=Abonnieren", "#dlg summary"],
    rolllaeden: ["home"], zeitplaene: ["plans"], einstellungen: ["setup"],
    fenster: ["setup", "#manage .item >> nth=1"], fenster_neu: ["setup", "#manage .item >> nth=0"], handzeiten: ["setup", "#manage .item >> nth=0", "#dlg >> text=Motor ohne Endschalter"], einmessen: ["setup", "#manage .item >> nth=0", "#dlg .item >> nth=0"], wandtaster: ["setup", "#manage .item >> nth=0", "#dlg >> text=Art der Taster"], messen: ["setup", "#manage .item >> nth=0", "#dlg >> text=Motor ohne Endschalter", "#dlg >> text=Zeiten messen"], uebernehmen: ["setup", "#manage .item >> nth=2", "#dlg >> text=Motor ohne Endschalter", "#dlg >> text=Auch für andere"],
    loeschen: ["setup", "#manage .item >> nth=0", "#dlg >> text=Rollladen löschen"], hinzufuegen: ["setup", "#do-add"], neuer: ["setup", "#do-add", "text=Neuer Shelly"],
    plan_zeit: ["plans", "#plan-new"], plan_aufgang: ["plans", "#plan-new", "#dlg .seg >> text=Aufgang", "#dlg >> text=Nicht früher als"], plan_sonne: ["plans", "#plan-new", "#dlg .seg >> text=Sonne am Fenster", "#dlg >> text=Nicht früher als"],
    ort: ["setup", "#do-place"], sperre: ["setup", "#do-screen"], drehen: ["setup", "#do-rotate"], internet: ["setup", "#do-net"], passwort: ["setup", "#do-pass"], usb: ["setup", "#usb-save"], usb_laden: ["setup", "#usb-load"], diagnose: ["setup", "#usb-report"], freischalten: ["setup", "#usb-start"], ssh: ["setup", "#do-ssh"], heim: ["setup", "#do-home"],
  };
  await Promise.all([[360, 640, 0], [390, 844, 0], [1024, 600, 1], [800, 480, 1], [480, 800, 1], [600, 1024, 1]].map(async ([w, h, kiosk]) => {
    const p = await b.newPage({ viewport: { width: w, height: h } }); p.setDefaultTimeout(5000); await p.addInitScript(() => { const f = JSON.parse; JSON.parse = (...a) => { const d = f(...a); if (d?.system?.main) d.system.main.model = "Raspberry Pi 3 Model B Rev 1.2"; return d; }; }); p.on("pageerror", e => { bad++; console.log("JS-Fehler", e.message); });
    for (const [n, [view, ...steps]] of Object.entries(D)) if (kiosk || n !== "ssh") try { // SSH geht nur am Touchscreen einzuschalten
      await p.goto(U + (kiosk ? "/?kiosk=1" : "/")); await p.waitForSelector("#time:not(:text('--:--'))"); await p.click(`nav [data-view=${view}]`); for (const s of steps) await p.click(s); await p.waitForTimeout(150);
      const f = await p.evaluate(open => {
        const out = [], root = open ? document.querySelector("#dlg form") : document.querySelector("#page"), vis = e => e.getClientRects().length && getComputedStyle(e).visibility !== "hidden";
        const box = open ? document.querySelector("#dlg") : root; if (box.scrollWidth > box.clientWidth + 1) out.push(`Inhalt ${box.scrollWidth} breiter als ${box.clientWidth}`);
        for (const e of root.querySelectorAll("button,a,input")) { if (!vis(e)) continue; const r = e.getBoundingClientRect(); if (r.left < -1 || r.right > innerWidth + 1) out.push("ragt hinaus: " + e.textContent.slice(0, 25)); if (r.height < 38 || r.width < 30) out.push(`zu klein (${Math.round(r.width)}x${Math.round(r.height)}): ${e.textContent.slice(0, 25) || e.id || e.ariaLabel}`); if (e.scrollWidth > e.clientWidth + 2 && e.tagName !== "INPUT") out.push("abgeschnitten: " + e.textContent.slice(0, 25)); }
        const T = [...root.querySelectorAll("b,small,.at,h2,h3,.st,label")].filter(vis).filter(e => e.textContent.trim()), box2 = e => { const q = document.createRange(); q.selectNodeContents(e); return q.getBoundingClientRect(); };
        for (let i = 0; i < T.length; i++) for (let j = i + 1; j < T.length; j++) { if (T[i].contains(T[j]) || T[j].contains(T[i]) || T[i].closest(".card") || T[i].closest(".end") || T[j].closest(".end")) continue; const x = box2(T[i]), y = box2(T[j]); if (x.right > y.left + 2 && y.right > x.left + 2 && x.bottom > y.top + 4 && y.bottom > x.top + 4) out.push(`überdeckt: ${T[i].textContent.slice(0, 15)} / ${T[j].textContent.slice(0, 15)}`); }
        if (open) { const r = document.querySelector("#dlg").getBoundingClientRect(); if (r.top < 0 || r.bottom > innerHeight + 1) out.push("Fenster höher als Bildschirm"); const q = document.querySelector("#dlg .end").getBoundingClientRect(); if (q.bottom > innerHeight + 1) out.push("Knöpfe nicht sichtbar"); }
        return [...new Set(out)];
      }, steps.length > 0);
      if (f.length) { bad++; console.log(`${w}x${h} ${n}: ${f.slice(0, 5).join(" | ")}`); }
      if (OUT) await p.screenshot({ path: `${OUT}/dlg-${w}-${n}.png` });
    } catch (e) { bad++; console.log(`${w}x${h} ${n}: ${e.message.split("\n")[0]}`); }
  }));
  await b.close(); console.log(bad ? `${bad} Auffälligkeiten` : "alle Fenster in Ordnung"); process.exit(bad ? 1 : 0);
})();
