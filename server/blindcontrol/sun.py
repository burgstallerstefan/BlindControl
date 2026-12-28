"""Sonnenauf- und -untergang (NOAA-Naeherung, Genauigkeit etwa eine Minute) ohne Internet."""
from datetime import datetime, timedelta, timezone
from math import acos, asin, cos, degrees, radians, sin

PLACES = {
    "Wien": (48.21, 16.37), "Graz": (47.07, 15.44), "Linz": (48.31, 14.29), "Salzburg": (47.80, 13.05),
    "Innsbruck": (47.27, 11.39), "Klagenfurt": (46.62, 14.31), "Villach": (46.61, 13.85), "Wels": (48.16, 14.03),
    "St. Pölten": (48.20, 15.63), "Dornbirn": (47.41, 9.74), "Bregenz": (47.50, 9.75), "Feldkirch": (47.24, 9.60),
    "Bludenz": (47.15, 9.82), "Eisenstadt": (47.85, 16.52), "Oberwart": (47.29, 16.21), "Güssing": (47.06, 16.32),
    "Jennersdorf": (46.94, 16.14), "Oberpullendorf": (47.50, 16.51), "Neusiedl am See": (47.95, 16.84),
    "Wiener Neustadt": (47.81, 16.24), "Baden": (48.01, 16.23), "Mödling": (48.09, 16.29), "Krems": (48.41, 15.61),
    "Amstetten": (48.12, 14.87), "Tulln": (48.33, 16.06), "Mistelbach": (48.57, 16.57), "Zwettl": (48.61, 15.17),
    "Gmünd": (48.77, 14.99), "Horn": (48.66, 15.66), "Neunkirchen": (47.72, 16.08), "Steyr": (48.04, 14.42),
    "Gmunden": (47.92, 13.80), "Vöcklabruck": (48.00, 13.66), "Ried im Innkreis": (48.21, 13.49),
    "Braunau": (48.26, 13.04), "Schärding": (48.46, 13.43), "Freistadt": (48.51, 14.50), "Bad Ischl": (47.71, 13.62),
    "Leoben": (47.38, 15.09), "Kapfenberg": (47.44, 15.29), "Bruck an der Mur": (47.41, 15.27),
    "Hartberg": (47.28, 15.97), "Fürstenfeld": (47.05, 16.08), "Feldbach": (46.95, 15.89), "Leibnitz": (46.78, 15.54),
    "Deutschlandsberg": (46.82, 15.21), "Weiz": (47.22, 15.62), "Judenburg": (47.17, 14.66), "Murau": (47.11, 14.17),
    "Liezen": (47.57, 14.24), "Wolfsberg": (46.84, 14.84), "Spittal an der Drau": (46.80, 13.50),
    "Hermagor": (46.63, 13.37), "St. Veit an der Glan": (46.77, 14.36), "Lienz": (46.83, 12.77),
    "Kufstein": (47.58, 12.17), "Kitzbühel": (47.45, 12.39), "Schwaz": (47.35, 11.71), "Imst": (47.24, 10.74),
    "Landeck": (47.14, 10.57), "Reutte": (47.49, 10.72), "Zell am See": (47.32, 12.80), "Hallein": (47.68, 13.10),
    "St. Johann im Pongau": (47.35, 13.20), "Tamsweg": (47.13, 13.81),
    "München": (48.14, 11.58), "Berlin": (52.52, 13.40), "Zürich": (47.37, 8.54), "Bozen": (46.50, 11.35),
}


def sun_times(day, lat, lon):
    """(Aufgang, Untergang) in Ortszeit des Rechners; None, wenn die Sonne nicht auf- oder untergeht."""
    n = day.toordinal() - datetime(2000, 1, 1).toordinal()
    noon = n - lon / 360                              # mittlerer Sonnenmittag, Tage seit J2000
    m = radians((357.5291 + 0.98560028 * noon) % 360)
    center = 1.9148 * sin(m) + 0.02 * sin(2 * m) + 0.0003 * sin(3 * m)
    ecl = radians((280.460 + 0.9856474 * noon + center) % 360)
    transit = 2451545.0 + noon + 0.0053 * sin(m) - 0.0069 * sin(2 * ecl)
    decl = asin(sin(ecl) * sin(radians(23.44)))
    c = (sin(radians(-0.833)) - sin(radians(lat)) * sin(decl)) / (cos(radians(lat)) * cos(decl))
    if not -1 <= c <= 1:
        return None, None
    half = degrees(acos(c)) / 360

    def local(jd):
        utc = datetime(2000, 1, 1, 12, tzinfo=timezone.utc) + timedelta(days=jd - 2451545.0)
        return utc.astimezone().replace(tzinfo=None)
    return local(transit - half), local(transit + half)
