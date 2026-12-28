#!/usr/bin/python3
"""Sorgt dafuer, dass das eingebaute WLAN als funk0 da ist, und schreibt sonst auf, woran es liegt."""
import glob
import os
import re
import subprocess
import time

REPORT = "/run/blindcontrol/funk.txt"
CHIP = "/sys/bus/platform/devices/*.mmcnr"
DRIVERS = "/sys/bus/platform/drivers/"


def wireless():
    return [os.path.basename(os.path.dirname(p)) for p in sorted(glob.glob("/sys/class/net/*/phy80211"))]


def wait(seconds):
    end = time.monotonic() + seconds
    while not (found := wireless()) and time.monotonic() < end:
        time.sleep(1)
    return found


def rename(names):
    """Uebrig gebliebener Name wlan0: Alles andere rechnet mit funk0."""
    if names and "funk0" not in names:
        for cmd in (["down"], ["name", "funk0"], ["up"]):
            subprocess.run(["ip", "link", "set", names[0] if cmd != ["up"] else "funk0", *cmd], check=False)
    return wireless()


def rebind(driver):
    """Startet die Leitung zum WLAN-Chip mit diesem Treiber neu."""
    for dev in glob.glob(CHIP):
        name = os.path.basename(dev)
        try:
            if os.path.exists(dev + "/driver"):
                with open(dev + "/driver/unbind", "w", encoding="ascii") as f:
                    f.write(name)
                time.sleep(1)
            with open(f"{DRIVERS}{driver}/bind", "w", encoding="ascii") as f:
                f.write(name)
            print(f"WLAN: {name} mit {driver} neu gestartet", flush=True)
        except OSError as e:
            print(f"WLAN: {driver}: {e}", flush=True)


def reason(kernel):
    """Kurze Ursache samt letzter passender Meldung des Kernels."""
    lines = [re.sub(r"^\[[^]]*\]\s*", "", line) for line in kernel.splitlines()
             if re.search(r"brcmf|mmcnr|mmc1\b|ieee80211", line)]
    bad = [line for line in lines if re.search(r"err|fail|timeout|timed out|-\d+", line, re.I)]
    what = "Treiber startet nicht" if glob.glob("/sys/bus/sdio/devices/*") else "Chip meldet sich nicht"
    return what + (f" ({(bad or lines)[-1][:110]})" if lines else "")


def report(text):
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    with open(REPORT + ".neu", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(REPORT + ".neu", REPORT)
    print("WLAN:", text, flush=True)


def main():
    subprocess.run(["rfkill", "unblock", "wifi"], check=False) if os.path.exists("/usr/sbin/rfkill") else None
    found = wait(25)
    if not found and glob.glob("/sys/bus/sdio/devices/*"):
        found = wait(60)  # der Chip ist da, der Treiber laedt noch
    for driver in ("sdhci-iproc", "mmc-bcm2835") * 2:
        if found:
            break
        report("wird gesucht …")
        subprocess.run(["modprobe", "bcm2835_mmc"], check=False)
        rebind(driver)
        found = wait(25)
    if "funk0" in rename(found):
        return report("bereit")
    report(reason(subprocess.run(["dmesg"], capture_output=True, text=True, check=False).stdout))


if __name__ == "__main__":
    main()
