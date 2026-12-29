"""Einstellungen aus Umgebungsvariablen (im Image aus blindcontrol.txt erzeugt)."""
import ipaddress
import os


STANDARD = "shellypass"  # Auslieferpasswort des Hotspots, bewusst oeffentlich, wie in setup.py


class Settings:
    def __init__(self, env=os.environ):
        self.host = env.get("BC_HOST", "0.0.0.0")
        self.port = int(env.get("BC_PORT", "80"))
        self.data_dir = env.get("BC_DATA", "/var/lib/blindcontrol")
        self.import_file = env.get("BC_IMPORT", "")
        self.sim = env.get("BC_SIM", "") == "1"
        self.sim_home = ""
        self.repeater_ip = env.get("BC_REPEATER_IP", "")
        self.wifi_iface = env.get("BC_WIFI_IFACE", "funk0")
        self.internet_iface = env.get("BC_INTERNET_IFACE", "funk0")
        self.update_state = env.get("BC_UPDATE_STATE", "/var/lib/blindcontrol-update/status.json")
        self.app_dir = env.get("BC_APP_DIR", "/opt/blindcontrol/aktuell")
        self.places_url = env.get("BC_PLACES_URL", "https://geocoding-api.open-meteo.com/v1/search")
        self.weather_url = env.get("BC_WEATHER_URL", "https://api.open-meteo.com/v1/forecast")
        self.hotspot_con = env.get("BC_HOTSPOT_CON", "blindcontrol-hotspot")
        self.hotspot_ssid = env.get("BC_HOTSPOT_SSID", "ShellyAP")
        self.hotspot_password = ""  # steht nur auf dem Geraet, siehe Store.load_hotspot
        self.hotspot_ip = env.get("BC_HOTSPOT_IP", "192.168.8.1")
        self.clock_trusted = env.get("BC_CLOCK_TRUSTED", "") == "1"
        nets = env.get("BC_SCAN_NETS", "192.168.8.0/24,192.168.10.0/24")
        if self.sim:
            self.hotspot_ip = "127.0.8.1"
            nets = "127.0.8.0/24"
            self.sim_home = "127.0.9.171"  # Adresse des Main-Pi im nachgestellten Heimnetz
            self.clock_trusted = True
            self.hotspot_password = "simulation"
        self.scan_nets = [ipaddress.ip_network(n.strip(), strict=False)
                          for n in nets.split(",") if n.strip()]
        # Eigene Adresse am LAN-Kabel zum Repeater: Nur von dort aus werden Shellys angesprochen
        self.lan_ip = ""
        if self.repeater_ip and not self.sim:
            for n in filter(None, map(str.strip, nets.split(","))):
                i = ipaddress.IPv4Interface(n)
                if ipaddress.IPv4Address(self.repeater_ip) in i.network and i.ip != i.network.network_address:
                    self.lan_ip = str(i.ip)
        self.shelly_net = ipaddress.ip_network(self.hotspot_ip + "/24", strict=False)

    def check_ip(self, ip):
        """Nur Geraete in den bekannten Netzen ansprechen."""
        try:
            addr = ipaddress.IPv4Address(str(ip).strip())
        except ValueError:
            raise ValueError(f"Ungültige IP-Adresse: {ip}")
        if not any(addr in n for n in [*self.scan_nets, self.shelly_net]):
            raise ValueError(f"{addr} liegt in keinem bekannten Shelly-Netz")
        return str(addr)
