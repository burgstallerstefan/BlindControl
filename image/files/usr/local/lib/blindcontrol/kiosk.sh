#!/bin/sh
# BC_ROTATE enthaelt bewusst mehrere Argumente
exec cage -d $BC_ROTATE -- /usr/local/lib/blindcontrol/anzeige.py
