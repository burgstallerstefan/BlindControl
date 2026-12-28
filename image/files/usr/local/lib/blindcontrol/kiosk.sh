#!/bin/sh
# So erkennt cage Touchscreen und Maus gleich beim Start. Ohne Eingabegeraet beendet es sich dabei sofort.
cage -d -- /usr/local/lib/blindcontrol/anzeige.py
# Dann eben ohne. Dauerhaft gesetzt ginge sonst die erste Beruehrung verloren, erst sie macht den Touchscreen bekannt.
WLR_LIBINPUT_NO_DEVICES=1 exec cage -d -- /usr/local/lib/blindcontrol/anzeige.py
