#!/bin/sh
# In der App nie einen Mauszeiger zeigen. Im Installer bleibt er, dort hilft eine Maus.
[ -e /run/blindcontrol/rolle-server ] && export XCURSOR_PATH=/usr/share/blindcontrol/zeiger
# So erkennt cage Touchscreen und Maus gleich beim Start. Ohne Eingabegeraet beendet es sich dabei sofort.
cage -d -- /usr/local/lib/blindcontrol/anzeige.py
# Dann eben ohne. Dauerhaft gesetzt ginge sonst die erste Beruehrung verloren, erst sie macht den Touchscreen bekannt.
WLR_LIBINPUT_NO_DEVICES=1 exec cage -d -- /usr/local/lib/blindcontrol/anzeige.py
