# Arx

Rollladensteuerung für Shelly Plus 2PM mit zwei Raspberry Pis.

| | Main Application | Repeater Application |
|---|---|---|
| Aufgabe | Touchscreen mit der App, Steuerung, Zeitpläne, Heimnetz (eingebautes WLAN) | Hotspot für die Shellys (eingebautes WLAN) |
| Aufstellort | wo bedient wird, z. B. Erdgeschoss | nahe bei den Shellys, z. B. Dachboden |
| Adresse im LAN | 192.168.10.2 | 192.168.10.3 |

Beide sind mit einem LAN-Kabel direkt verbunden. Der Main-Pi erreicht die Shellys über den Repeater (NAT) und lässt ihn die WLAN-Befehle zum Einrichten neuer Shellys ausführen. Ohne Repeater gehen nur die Wandtaster. Alles startet nach dem Einschalten von selbst.

## Installieren

Ein USB-Stick genügt für beide Pis. Ausführlich mit Bildern: [Anleitung](anleitung/Arx-Anleitung.pdf), als [Heft zum Drucken und Falten](anleitung/Arx-Anleitung-Heft-zum-Falten.pdf) (beidseitig, an der kurzen Kante spiegeln). English: [manual](anleitung/Arx-Manual.pdf), [booklet](anleitung/Arx-Manual-Booklet.pdf).

1. `arx-installer.img.xz` aus dem [neuesten Release](https://github.com/burgstallerstefan/BlindControl/releases/latest) laden (GitHub Actions baut sie bei jedem Stand, das dauert nach dem Release noch etwas) und mit dem [Raspberry Pi Imager](https://www.raspberrypi.com/software/) („Eigenes Image“) auf einen USB-Stick schreiben. **Der Inhalt des Sticks wird gelöscht.** Die Frage nach Anpassungen mit „Nein“ beantworten.
2. Den Pi **ohne SD-Karte** vom Stick starten. Steckt eine alte Karte mit System, startet der Pi sonst von ihr.
3. Wenn der Installer es verlangt, die SD-Karte einstecken, **Main Application** (Touchscreen und Steuerung) oder **Repeater Application** (Hotspot für die Shellys) wählen und bestätigen. **Die SD-Karte wird gelöscht.** Bei der Main Application fragt der Installer, womit sie starten soll: mit den **bisherigen Einstellungen** der Karte (werden vorher auf den Stick gesichert), mit einem **Backup vom Stick** (Datei `backup.zip` auf `BCSTICK`) oder **leer**.
4. Stick abziehen. Der Pi startet von selbst neu, diesmal von der SD-Karte.
5. Dasselbe am zweiten Pi.

Auf dem Laufwerk `BCSTICK` liegt `blindcontrol.txt` mit Hotspot, IP-Adressen, Bildschirmdrehung und SSH. Änderungen dort gelten für jede Installation. Nach der Installation liegt dieselbe Datei auf der SD-Karte (`BCBOOT`). Ohne Bildschirm: `automatisch=repeater` (oder `server`) eintragen, oder von einem PC im selben Netz `http://192.168.10.4` öffnen.

### Pi 3B startet nicht vom Stick?

Der **3B+** kann das ab Werk. Beim **3B ohne Plus** eine SD-Karte mit installierter Main Application (Image ab 2.0.33) einstecken und einmal **Einstellungen → Start vom USB-Stick freischalten** wählen. Der Pi startet neu und zeigt, ob es geklappt hat. In einem laufenden Raspberry Pi OS geht es auch von Hand: `f=/boot/firmware/config.txt; [ -f $f ] || f=/boot/config.txt; echo program_usb_boot_mode=1 | sudo tee -a $f && sudo reboot`. Oder mit Starthilfe: Eine SD-Karte mit FAT32 formatieren und nur die Datei `bootcode.bin` vom Laufwerk `BCSTICK` darauf kopieren, dazu eine leere Datei namens `timeout`. Diese Karte und den Stick einstecken und einschalten. Der Installer überschreibt die Karte danach mit dem fertigen System. (Eine alte Karte mit wichtigem `Config.json` dafür nicht formatieren, sondern die Datei vorher kopieren.)

## Einrichten

Am Touchscreen oder im Browser unter `http://192.168.10.2` (im Heimnetz auch `http://arx-home.local`) auf **Einstellungen**.

**Rollläden → Hinzufügen**

- *Neuer Shelly* findet Geräte im Auslieferungszustand und bindet sie in den Hotspot ein. Der Hotspot ist dabei kurz aus.
- *Shelly ist schon im Netz* sucht alle Geräte am Hotspot.
- *Im Heimnetz suchen* findet Shellys, die schon im eigenen WLAN hängen. Der Main-Pi sucht über den Router, ändert dabei nichts und holt nur die ausgewählten zum Hotspot. Vorher stellt er sie auf Rollladen um. Hängt ein schon angelegter Shelly wieder dort, bringt ihn *Zurückholen* unter seiner alten Adresse zurück, Name, Fahrzeiten und Zeitpläne bleiben.
- *Alle anlegen* übernimmt mehrere gefundene auf einmal.

Danach geht es immer gleich weiter: **Kurz runter** tippen und schauen, welcher Rollladen sich bewegt, **Namen eingeben**, **Einmessen**. Der Rollladen fährt dabei ganz auf und zu, der Shelly erkennt die Endschalter selbst. Danach ist er sofort startklar.

**Rollladen-Modus:** Sobald ein Shelly angelegt ist, und noch einmal vor jeder Bedienung, prüft BlindControl den Modus und stellt ihn bei Bedarf selbst um (der Shelly startet dabei neu). Erst in diesem Modus verriegelt das Gerät beide Richtungen und stoppt auch ohne Main-Pi. Geräte, die nur gefunden, aber nicht angelegt sind, bleiben unverändert. Antwortet unter der Adresse ein anderer Shelly, wird er weder umgestellt noch gefahren.

Vor jeder Fahrt muss der Shelly den Rollladen-Modus frisch bestätigen, sonst wird nicht gefahren. Stellt ihn jemand auf Schalter, wird er grau, *Im Schaltermodus, wird umgestellt*, und BlindControl stellt ihn ohne Fahrt zurück. Nach einem Werksreset ist er nicht erreichbar: über *Neuer Shelly* wieder einrichten, der alte Eintrag bleibt.

**Nur die Verdrahtung schützt ganz:** Bis zum Anlegen und nach einem Werksreset steht der Shelly auf Schalter und reagiert ohne BlindControl auf die Wandtaster. Auch ein Fehler im Gerät selbst lässt sich nicht per Software abfangen. Deshalb gegenseitig verriegelte Taster verwenden, für vollen Schutz ein Verriegelungs- oder Trennrelais vor dem Motor, und die Taster erst nach dem Anlegen benutzen.

„Alle“ und Zeitpläne starten die Motoren im Abstand von 0,4 Sekunden, damit nicht alle Anlaufströme zusammenfallen. Stopp wirkt sofort auf alle.

**Position:** Nach dem *Einmessen* kennt der Shelly seine Position selbst, auch bei Fahrten am Wandtaster. BlindControl zeigt genau diesen Wert und rechnet nicht parallel. Nach einem Tausch oder Werksreset den einen Rollladen neu einmessen, Name und Zeitpläne liegen auf dem Main-Pi und bleiben.

**Motor ohne Endschalter:** Schlägt das Einmessen fehl, lässt sich dieser Weg beim Rollladen bewusst wählen. *Zeiten messen* stoppt hoch und runter mit, du tippst jeweils am Anschlag, und BlindControl rechnet die Position daraus. Das ist ungenauer. Rollläden aus früheren Versionen laufen so weiter, bis sie eingemessen sind.

**Wandtaster:** Ohne Auswahl bleibt alles, wie es im Shelly eingestellt ist. Beim Rollladen unter *Wandtaster* stehen zur Wahl: zwei Taster, zwei Schalter (oder Taster zum Gedrückthalten), ein Taster für alles (auf, stopp, zu, stopp) und ohne Wandtaster, dazu der Anschluss an S1 und S2. Nach einem Werksreset stellt BlindControl die Auswahl wieder her.

**Klemmschutz:** Beim *Einmessen* bestimmt der Shelly die Grenze selbst. Zieht der Motor später mehr, hält der Shelly ihn an und die App meldet *Motor klemmt*, bis er wieder fährt. Bei *Zeiten messen* merkt sich BlindControl die höchste Leistung und setzt die Grenze 25 % darüber. Das schützt den Motor, **nicht Personen oder Tiere**. Einen gerissenen Gurt oder einen leer drehenden Motor erkennt es nicht.

**Zeitpläne** laufen nach Uhrzeit oder nach Sonnenauf- und -untergang, auf Wunsch versetzt („30 Min. nach Sonnenuntergang“) und begrenzt („nicht früher als 07:00“). Dafür einmal den **Standort** wählen, gerechnet wird ohne Internet. 

**Sonne am Fenster:** Bei jedem Rollladen lässt sich die Himmelsrichtung einstellen, in die das Fenster schaut. Ein Zeitplan „Sonne am Fenster“ fährt dann jedes Fenster genau, wenn die Sonne dort ankommt, und auf Wunsch wieder zurück, wenn sie weg ist. Gerechnet wird mit der Sonne ab 5° Höhe und bis 75° schräg aufs Fenster. Wolken, Nachbarhäuser und Bäume kennt das System nicht. Wer den Rollladen inzwischen selbst bewegt hat, dem fährt der Plan ihn nicht wieder auf, und ein weiter geschlossener Rollladen wird nie zum Beschatten geöffnet.

Ohne Internet muss die Uhr nach einem Stromausfall unter „Zeitpläne“ gestellt werden.

**Störungen:** Ist ein Shelly, der Repeater oder das Internet-WLAN nicht erreichbar, erscheint oben eine rote Leiste. Antippen oder herunterziehen zeigt alle Einzelheiten, das betroffene Fenster ist ausgegraut. Unter *Einstellungen → Verbindungen* steht, wie viele Shellys verbunden sind und ob der Repeater da ist.

**Sperrbildschirm:** Zeigt nach einigen Minuten abwechselnd ein eigenes Foto mit kleiner Uhr eine große Uhr mit Wetter und nächster Fahrt und die nächsten Termine aus dem Kalender. Ein Tipp weckt auf, ohne etwas zu bedienen. Nachts erscheint nur eine gedimmte Uhr. Fotos am Handy unter *Einstellungen → Sperrbildschirm* hinzufügen. Das Wetter kommt von [Open-Meteo](https://open-meteo.com) (CC BY 4.0); dafür wird der auf etwa 1 km gerundete Standort übertragen.

**Kalender:** Unter Einstellungen, Kalender lassen sich Kalender abonnieren, nur zum Ansehen: per Link (ICS, bei Google die „Privatadresse im iCal-Format“) oder mit Anmeldung per CalDAV (z. B. iCloud mit app-spezifischem Passwort, Nextcloud). Die Links bleiben auf dem Main-Pi und stehen nur im Backup.

**Bildschirm drehen:** *Einstellungen → Bildschirm drehen* dreht Bild und Berührung am Touchscreen, auch dauerhaft nach einem Neustart.

**Am Handy:** Ist der Main-Pi unter *Einstellungen → Internet* mit dem Heim-WLAN verbunden, öffnet jedes Handy im selben WLAN `http://arx-home.local`. Kennt ein Gerät den Namen nicht, geht die IP-Adresse unter *Einstellungen → Verbindungen*. Der Name lässt sich in `blindcontrol.txt` ändern (`name=`).

**Logo beim Hochfahren:** `server/web/logo.png` (PNG mit 8 Bit je Farbe, am besten 880 Pixel breit) kommt mit den Updates auf den Main-Pi. Alle Fassungen des Logos liegen in `logo/`.

Unter *Einstellungen → Raspberry Pis* stehen für beide Pis Temperatur, Stromversorgung, Version, Laufzeit, freier Speicher, RAM und IP-Adresse. Ab 75 °C und bei Unterspannung erscheint eine Warnung.

## Backup

*Einstellungen → Auf USB-Stick sichern* schreibt `backup.zip` auf einen Stick am Main-Pi (FAT32 oder exFAT, die vorige Fassung bleibt als `backup-alt.zip`). Liegt sie auf dem Installer-Stick, bietet der Installer sie zur Auswahl an. *Backup herunterladen* lädt eine ZIP-Datei mit Rollläden, Fahrzeiten, Zeitplänen, Standort, Fotos und dem Hotspot-Passwort herunter. **Privat aufbewahren und nicht in dieses Repo legen.** *Vom USB-Stick wiederherstellen* oder *Backup hochladen* ersetzt damit alles. Das Hotspot-Passwort wird nur übernommen, wenn gerade keine Shellys verbunden sind, sonst verlören sie den Hotspot. Das Passwort des Internet-WLANs ist nicht enthalten.

## Internet und Updates

Der Main-Pi verbindet sich mit seinem eingebauten WLAN mit dem Heimnetz: *Einstellungen → Internet*.

Jeder Push auf `main` läuft durch die Tests und wird danach von GitHub Actions als neue Version veröffentlicht. Der Main-Pi sieht alle fünf Minuten nach und spielt sie sofort ein, außer es fährt gerade ein Rollladen. Dabei gibt es zwei Plätze (A/B): Die neue Version kommt in den freien Platz. Startet sie nicht sauber, läuft automatisch die vorige weiter. Der Repeater bekommt dieselbe Version danach über das LAN-Kabel vom Main-Pi. Abschalten: *Einstellungen → Automatische Updates*.

Aktualisiert wird die Anwendung, nicht das Linux darunter. Dafür den Installer neu ausführen; die Einstellungen bleiben erhalten.

Das Repo muss öffentlich lesbar bleiben, sonst finden die Pis die Updates nicht. Wer auf `main` schreiben darf, bestimmt, was auf den Pis läuft.

### Versionen

- **Erste Zahl** (2.0.x → 3.0.x): Das Grundsystem hat sich geändert. Das Online-Update erneuert nur die App, deshalb müssen beide Pis einmal mit dem neuen Image installiert werden, mit „Bisherige Einstellungen behalten“.
- **Letzte Zahl**: Nur die App hat sich geändert, das Online-Update genügt.

Zum Grundsystem gehört alles unter `image/`, was nicht über `image/programme.sh` ins Update-Paket kommt: Pakete, Dienste, Startdateien, Installer. Wer dort etwas ändert, erhöht im selben Commit die erste Zahl in `.github/workflows/build.yml`.

### Für später vorgemerkt

Bei der nächsten Änderung am Grundsystem prüfen, ob auch das Grundsystem online aktualisiert werden kann, damit niemand mehr neu installieren muss. Bedingungen: wie bei der App mit Rückfall auf den vorigen Stand, auch nach einem Stromausfall mitten im Update, und der Repeater bekommt es über das LAN-Kabel. Offen ist vor allem der Rückfall bei Kernel und Startdateien, weil es davon auf der SD-Karte nur einen Stand gibt.

## Vor der Inbetriebnahme zu klären

- [ ] **Wie sind die Wandtaster verkabelt?** Richtig ist: Taster an die Eingänge S1 und S2 des Shelly, nur der Shelly schaltet den Motor. Dann verriegelt er beide Richtungen, und die Anzeige bekommt jede Fahrt mit. Hängen die Taster direkt am Motor, können Taster und Shelly gleichzeitig verschiedene Richtungen einschalten. Das kann den Motor zerstören. In diesem Fall die Steuerung nicht verwenden, bis eine Elektrofachkraft umverdrahtet hat.
- [ ] **Taster (federt zurück) oder Schalter (rastet ein)?** Beim Rollladen unter *Wandtaster* einstellen und am ersten Fenster prüfen.

## Am PC testen

```
docker compose up --build
```

Dann `http://localhost:8080` öffnen. Fünf vorhandene und zwei neue Shellys sind simuliert. Hotspot, Installer und Updates lassen sich so nicht testen.

## Sicherheit

Es gibt keine Anmeldung: Wer im LAN oder im Hotspot ist, kann die Rollläden bedienen.

Eine neue Installation verwendet das Auslieferpasswort des Hotspots (`STANDARD` in `server/blindcontrol/config.py` und `setup.py`). Es ist öffentlich: Wer in Reichweite ist, kommt damit in den Hotspot. Ein eigenes gibt man unter *Einstellungen → Hotspot-Passwort*, in `blindcontrol.txt` unter `hotspot_passwort` oder beim Bauen in der Umgebungsvariable `HOTSPOT_PASSWORT` an.

**Ändern:** *Einstellungen → Hotspot-Passwort*. Das neue Passwort geht zuerst an alle Shellys, danach startet der Hotspot damit neu. Kommt ein Shelly nicht wieder, gilt das alte weiter. Alle Shellys müssen dabei eingeschaltet sein.

## Entwicklung

```
pip install aiohttp pytest pytest-asyncio
tests/stories.sh            # User Stories im Browser (braucht Node und Playwright), nicht gleichzeitig mit pytest
TEST=tests/dialoge.js tests/stories.sh Bilderordner   # alle Fenster in vier Bildschirmgrößen
python -m pytest            # Port 80 auf 127.0.8.x wird gebraucht
sudo image/build.sh         # baut den Installer nach out/, mit BACKUP=/pfad/backup.zip nur fuer private Images
image/paket.sh 2.0.99       # baut nur das Update-Paket
```

`tests/emulator/start.sh NAME 192.168.8` stellt in Docker beide Pis, Heimrouter, NAS, Handy und vier Shellys nach, hier mit einem Heimnetz im selben Adressbereich wie der Hotspot. `test.sh NAME 192.168.8` fährt dann Rollläden und zieht dabei WLAN und Kabel ab, `start.sh NAME` ohne Netz räumt auf. Funk und echte Pi-Hardware sind nicht dabei.

`tests/labor/labor.ps1 -Installer arx-installer.img.xz` stellt beide Raspberry Pi vollständig nach: Sie starten vom virtuellen USB-Stick, installieren auf eine virtuelle SD-Karte und haben Touchscreen, LAN-Kabel und simuliertes WLAN. Dazu kommen Heimrouter, NAS, Handy und Shelly Plus 2PM mit Motor, bedient unter http://127.0.0.1:8100. Nach der Installation auf beiden Pis friert `labor.ps1 -Stories -Vorbereiten` den Ausgangsstand ein und fährt alle User Stories aus `stories.py` mit dem Code aus dem Ordner, später genügt `-Stories`, geänderter Code wird erkannt und neu eingefroren. Nachgestellt ist die Schnittstelle der Shellys, nicht ihre Firmware, und die Pis sind keine echte Pi-Hardware.

`server/` Steuerung und Oberfläche, `image/` Images. Die erste Version liegt in der Git-Historie (`df86626`).

Home Assistant kann dieselben Shellys zusätzlich über seine eingebaute Shelly-Integration steuern.
