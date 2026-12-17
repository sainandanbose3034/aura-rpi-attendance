#!/usr/bin/env python3
import datetime
import json
import queue
import random
import shutil
import signal
import subprocess
import threading
import time
import urllib.request

import gpiod
import spidev
from gpiod.line import Bias, Direction, Value
from PIL import Image, ImageDraw, ImageFont
import attendance_core as core

# ---------------- Hardware Pin Configuration ----------------
SETTINGS_FILE = "/home/rocket/oled_ui_settings.json"
PAGE_PIN = 14        # B2 (Pin 8)  : Next page
NAV_PIN = 15         # B3 (Pin 10) : Move selection down
OK_PIN = 18          # B4 (Pin 12) : Confirm / toggle value
HOTKEY_PIN = 25      # B5 (Pin 22) : Customizable action button
DC_PIN = 23          # OLED DC
RST_PIN = 24         # OLED RES
OLED_CS_PIN = 8      # OLED CS (CE0)
NFC_CS_PIN = 7       # PN532 CS (CE1)

IDLE_TO_SAVER = 15.0
SAVER_TO_OFF = 40.0
POPUP_SECONDS = 2.4
PAGE_SLIDE_SEC = 0.11
CURSOR_SNAP_SEC = 0.0

PAGES = ["Home", "Attend", "Reports", "WiFi", "Health", "Settings"]
ROW_Y = [15, 27, 39, 51]

BRIGHTNESS = [5, 40, 90, 150, 255]
VCOMH = [0x00, 0x20, 0x30]
CONTRAST_NAMES = ["Low", "Med", "High"]
ANIMATIONS = ["Stars", "Bounce", "Rain", "Matrix", "Clock"]
DEFAULTS = {"brightness": 3, "contrast": 1, "light": False, "animation": 4}

BIT_MASKS = [0x80 >> (x & 7) for x in range(128)]
BYTE_COLS = [x >> 3 for x in range(128)]

spi_lock = threading.Lock()
ui_busy = threading.Event()
stop_evt = threading.Event()


# ---------------- Shared SPI0 Hardware Drivers ----------------
class SharedHardware:
    def __init__(self):
        self.spi = spidev.SpiDev()
        self.spi.open(0, 0)
        self.spi.max_speed_hz = 16000000
        self.spi.mode = 0

        self.gpio = gpiod.request_lines(
            "/dev/gpiochip0",
            consumer="oled-nfc-ui",
            config={
                DC_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE),
                RST_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
                OLED_CS_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
                NFC_CS_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
            },
        )
        self.buf = bytearray(1024)
        self.nfc_ready = False
        self._nfc_err_count = 0
        self._init_oled()
        self._init_pn532()

    def _set(self, pin, high):
        self.gpio.set_value(pin, Value.ACTIVE if high else Value.INACTIVE)

    def _write_oled_cmd(self, cmd):
        self._set(DC_PIN, False)
        self._set(OLED_CS_PIN, False)
        self.spi.writebytes([cmd])
        self._set(OLED_CS_PIN, True)

    def _init_oled(self):
        with spi_lock:
            self._set(RST_PIN, True); time.sleep(0.01)
            self._set(RST_PIN, False); time.sleep(0.01)
            self._set(RST_PIN, True); time.sleep(0.01)
            for c in (0xAE, 0xD5, 0xF0, 0xA8, 0x3F, 0xD3, 0x00, 0x40,
                      0x8D, 0x14, 0x20, 0x00, 0xA1, 0xC8, 0xDA, 0x12,
                      0x81, 0xCF, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6, 0xAF):
                self._write_oled_cmd(c)

    def set_contrast(self, val):
        with spi_lock:
            self._write_oled_cmd(0x81)
            self._write_oled_cmd(val & 0xFF)

    def set_vcomh(self, val):
        with spi_lock:
            self._write_oled_cmd(0xDB)
            self._write_oled_cmd(val)

    def set_invert(self, inv):
        with spi_lock:
            self._write_oled_cmd(0xA7 if inv else 0xA6)

    def display_off(self):
        with spi_lock:
            self._write_oled_cmd(0xAE)

    def display_on(self):
        with spi_lock:
            self._write_oled_cmd(0xAF)

    def show_oled(self, img):
        raw = img.tobytes()
        buf = self.buf
        idx = 0
        for page in range(8):
            r0 = page * 128
            r1, r2, r3 = r0 + 16, r0 + 32, r0 + 48
            r4, r5, r6, r7 = r0 + 64, r0 + 80, r0 + 96, r0 + 112
            for x in range(128):
                col = BYTE_COLS[x]
                mask = BIT_MASKS[x]
                b = 0
                if raw[r0 + col] & mask: b |= 1
                if raw[r1 + col] & mask: b |= 2
                if raw[r2 + col] & mask: b |= 4
                if raw[r3 + col] & mask: b |= 8
                if raw[r4 + col] & mask: b |= 16
                if raw[r5 + col] & mask: b |= 32
                if raw[r6 + col] & mask: b |= 64
                if raw[r7 + col] & mask: b |= 128
                buf[idx] = b
                idx += 1

        with spi_lock:
            self.spi.mode = 0
            self.spi.max_speed_hz = 16000000
            for c in (0x21, 0, 127, 0x22, 0, 7):
                self._write_oled_cmd(c)
            self._set(DC_PIN, True)
            self._set(OLED_CS_PIN, False)
            self.spi.writebytes2(buf)
            self._set(OLED_CS_PIN, True)

    @staticmethod
    def _rev_bits(b):
        b = ((b & 0xF0) >> 4) | ((b & 0x0F) << 4)
        b = ((b & 0xCC) >> 2) | ((b & 0x33) << 2)
        b = ((b & 0xAA) >> 1) | ((b & 0x55) << 1)
        return b

    def _pn532_xfer(self, data):
        tx = [self._rev_bits(b) for b in data]
        rx = self.spi.xfer2(tx)
        return [self._rev_bits(b) for b in rx]

    def _pn532_write_frame(self, payload):
        length = len(payload) + 1
        lcs = (~length + 1) & 0xFF
        frame = [0x01, 0x00, 0x00, 0xFF, length, lcs, 0xD4] + list(payload)
        dcs = (~(0xD4 + sum(payload)) + 1) & 0xFF
        frame += [dcs, 0x00]
        self._set(NFC_CS_PIN, False)
        time.sleep(0.001)
        self._pn532_xfer(frame)
        self._set(NFC_CS_PIN, True)

    def _pn532_wait_ready(self, timeout=0.05):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self._set(NFC_CS_PIN, False)
            time.sleep(0.0002)
            res = self._pn532_xfer([0x02, 0x00])
            self._set(NFC_CS_PIN, True)
            if res[1] == 0x01:
                return True
            time.sleep(0.002)
        return False

    def _pn532_read_ack(self):
        self._set(NFC_CS_PIN, False)
        time.sleep(0.0005)
        raw = self._pn532_xfer([0x03] + [0x00] * 6)[1:]
        self._set(NFC_CS_PIN, True)
        if raw[:6] == [0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00]:
            return True
        if raw[:5] == [0x00, 0xFF, 0x00, 0xFF, 0x00]:
            return True
        return False

    def _pn532_read_frame(self, count=48):
        self._set(NFC_CS_PIN, False)
        time.sleep(0.0005)
        raw = self._pn532_xfer([0x03] + [0x00] * count)[1:]
        self._set(NFC_CS_PIN, True)
        for i in range(len(raw) - 5):
            if raw[i] == 0x00 and raw[i + 1] == 0xFF:
                length = raw[i + 2]
                lcs = raw[i + 3]
                if length == 0 or ((length + lcs) & 0xFF) != 0:
                    continue
                data_start = i + 4
                data_end = data_start + length
                if data_end + 1 <= len(raw):
                    data = raw[data_start:data_end]
                    dcs = raw[data_end]
                    if ((sum(data) + dcs) & 0xFF) == 0:
                        return data
        return None

    def _pn532_command(self, payload, resp_timeout=0.15, count=48):
        self.spi.mode = 0
        self.spi.max_speed_hz = 2000000
        self._pn532_write_frame(payload)
        if not self._pn532_wait_ready(0.05):
            return None
        if not self._pn532_read_ack():
            return None
        if not self._pn532_wait_ready(resp_timeout):
            return None
        return self._pn532_read_frame(count)

    def _init_pn532_locked(self):
        self.spi.mode = 0
        self.spi.max_speed_hz = 2000000
        for _ in range(3):
            self._set(NFC_CS_PIN, False)
            time.sleep(0.05)
            self._pn532_xfer([0x00, 0x00])
            self._set(NFC_CS_PIN, True)
            time.sleep(0.05)

            fw = self._pn532_command([0x02], resp_timeout=0.25, count=24)
            if not (fw and len(fw) >= 6 and fw[0] == 0xD5 and fw[1] == 0x03):
                continue

            sam = self._pn532_command([0x14, 0x01, 0x14, 0x00], resp_timeout=0.25, count=16)
            if not (sam and len(sam) >= 2 and sam[0] == 0xD5 and sam[1] == 0x15):
                continue

            # Limit passive activation retries so InListPassiveTarget completes in ~27ms
            rf = self._pn532_command([0x32, 0x05, 0xFF, 0x01, 0x01], resp_timeout=0.25, count=16)
            if not (rf and len(rf) >= 2 and rf[0] == 0xD5 and rf[1] == 0x33):
                continue

            self._pn532_write_frame([0x32, 0x05, 0xFF, 0x01, 0x02])
            if self._pn532_wait_ready(0.1): self._pn532_read_frame(16)
            if self._pn532_wait_ready(0.1): self._pn532_read_frame(16)
            self.nfc_ready = True
            self._nfc_err_count = 0
            print(f"PN532 ready on CE1 (IC=0x{fw[2]:02X} v{fw[3]}.{fw[4]})", flush=True)
            return True

        self.nfc_ready = False
        print("PN532 init failed on CE1", flush=True)
        return False

    def _init_pn532(self):
        try:
            with spi_lock:
                return self._init_pn532_locked()
        except Exception as e:
            self.nfc_ready = False
            print(f"PN532 init exception: {e}", flush=True)
            return False

    def ensure_pn532(self):
        if self.nfc_ready:
            return True
        return self._init_pn532()

    def poll_nfc_uid(self):
        if not self.nfc_ready or ui_busy.is_set():
            return None
        with spi_lock:
            if ui_busy.is_set():
                return None
            try:
                resp = self._pn532_command([0x4A, 0x01, 0x00], resp_timeout=0.15, count=48)
                if resp and len(resp) >= 3 and resp[0] == 0xD5 and resp[1] == 0x4B:
                    self._nfc_err_count = 0
                    if resp[2] >= 1 and len(resp) >= 8:
                        uid_len = resp[7]
                        if 8 + uid_len <= len(resp):
                            uid_bytes = resp[8:8 + uid_len]
                            return ":".join(f"{b:02X}" for b in uid_bytes)
                    return None
                self._nfc_err_count += 1
                if self._nfc_err_count >= 5:
                    print("PN532 poll stalled, resetting NFC state", flush=True)
                    self.nfc_ready = False
            except Exception as e:
                self._nfc_err_count += 1
                if self._nfc_err_count >= 5:
                    print(f"PN532 poll error ({e}), resetting NFC state", flush=True)
                    self.nfc_ready = False
        return None

    def close(self):
        try:
            self.show_oled(Image.new("1", (128, 64), 0))
            self.display_off()
        except Exception:
            pass
        try:
            self.gpio.release()
            self.spi.close()
        except Exception:
            pass


hw = SharedHardware()
font = ImageFont.load_default()
image = Image.new("1", (128, 64))
draw = ImageDraw.Draw(image)
page_buf_a = Image.new("1", (128, 64))
page_buf_b = Image.new("1", (128, 64))

events = queue.Queue()
refresh_evt = threading.Event()

net = {"ssid": None, "ip": "-", "ap": False, "rssi": None, "signal_pct": None, "saved": [], "stamp": 0}
health = {"temp_c": 0.0, "load1": 0.0, "ram_used": 0, "ram_total": 0, "ram_pct": 0,
          "disk_free_gb": 0.0, "disk_pct": 0, "power_ok": True, "power_msg": "Power: OK"}
att = {"open_sess": None, "present": 0, "total": 0, "sections": ["Sec-A"], "manual_idx": 0,
       "today_sessions": 0, "unsent": 0, "last_event": "Ready", "teacher_name": "Unassigned"}

ui = {
    "mode": "active",
    "page": 0,
    "prev_page": 0,
    "slide_until": 0.0,
    "sel": [0, 0, 0, 0, 0, 0],
    "scroll": [0, 0, 0, 0, 0, 0],
    "cursor_y": float(ROW_Y[0]),
    "cursor_from": float(ROW_Y[0]),
    "cursor_to": float(ROW_Y[0]),
    "cursor_until": 0.0,
    "popup": None,
    "teacher_confirm_until": 0.0,
    "last_enroll_seen": 0.0,
    "last_input": time.time(),
    "last_render": 0.0,
    "dirty": True,
    "saver_start": 0.0,
    "anim": None,
    "net_stamp": 0,
    "prev_connected": None,
}


# ---------------- Settings ----------------
def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE) as f:
            s.update(json.load(f))
    except Exception:
        pass
    s["brightness"] = int(s["brightness"]) % len(BRIGHTNESS)
    s["contrast"] = int(s["contrast"]) % len(VCOMH)
    s["animation"] = int(s["animation"]) % len(ANIMATIONS)
    s["light"] = bool(s["light"])
    return s


def save_settings():
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(settings, f)
    except Exception:
        pass


settings = load_settings()


def apply_settings():
    hw.set_contrast(BRIGHTNESS[settings["brightness"]])
    hw.set_vcomh(VCOMH[settings["contrast"]])
    hw.set_invert(settings["light"])


def display_off():
    hw.show_oled(Image.new("1", (128, 64), 0))
    hw.display_off()


def display_on():
    hw.display_on()


# ---------------- Telemetry & Attendance State Sync ----------------
def sync_attendance_state():
    teacher = core.get_assigned_teacher()
    att["teacher_name"] = teacher["name"] if teacher else "Unassigned"
    secs = core.get_all_sections()
    att["sections"] = ["AUTO"] + secs
    if att["manual_idx"] >= len(att["sections"]):
        att["manual_idx"] = 0
    sess = core.get_open_session()
    att["open_sess"] = sess
    if sess:
        att["present"], att["total"] = core.get_session_counts(sess["id"], sess["section"])
    else:
        att["present"], att["total"] = 0, 0

    today = datetime.date.today().strftime("%Y-%m-%d")
    conn = core.get_db()
    att["today_sessions"] = conn.execute("SELECT COUNT(*) AS c FROM sessions WHERE date_str=?", (today,)).fetchone()["c"]
    conn.close()
    att["unsent"] = core.get_unsent_session_count(today)


def read_network():
    ssid, is_ap = None, False
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "TYPE,STATE,CONNECTION", "device"],
                             capture_output=True, text=True, timeout=4).stdout
        for line in out.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[0] == "wifi" and parts[1] == "connected":
                ssid, is_ap = ("Pi-Setup (AP)", True) if parts[2] == "Pi-Fallback-AP" else (parts[2], False)
                break
    except Exception:
        pass
    ip = "-"
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout.split()
        if out:
            ip = out[0]
    except Exception:
        pass
    rssi, sig_pct = None, None
    if ssid and not is_ap:
        try:
            iw = subprocess.run(["iw", "dev", "wlan0", "link"], capture_output=True, text=True, timeout=3).stdout
            for line in iw.splitlines():
                if line.strip().startswith("signal:"):
                    rssi = int(line.strip().split()[1])
                    sig_pct = max(0, min(100, 2 * (rssi + 100)))
                    break
        except Exception:
            pass
    saved = []
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"],
                             capture_output=True, text=True, timeout=4).stdout
        for line in out.splitlines():
            parts = line.split(":")
            if len(parts) >= 2 and parts[1] == "802-11-wireless" and parts[0] != "Pi-Fallback-AP":
                saved.append(parts[0])
    except Exception:
        pass
    return ssid, ip, is_ap, rssi, sig_pct, sorted(set(saved))


def read_health():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            health["temp_c"] = int(f.read().strip()) / 1000.0
    except Exception:
        pass
    try:
        with open("/proc/loadavg") as f:
            health["load1"] = float(f.read().split()[0])
    except Exception:
        pass
    try:
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                mem[k] = int(v.strip().split()[0])
        total_mb = mem.get("MemTotal", 1) // 1024
        avail_mb = mem.get("MemAvailable", 0) // 1024
        used_mb = max(0, total_mb - avail_mb)
        health["ram_total"], health["ram_used"] = total_mb, used_mb
        health["ram_pct"] = int(used_mb * 100 / max(1, total_mb))
    except Exception:
        pass
    try:
        usage = shutil.disk_usage("/")
        health["disk_free_gb"] = usage.free / (1024 ** 3)
        health["disk_pct"] = int(usage.used * 100 / max(1, usage.total))
    except Exception:
        pass
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2).stdout.strip()
        val = int(out.split("=")[1], 16)
        if val & 0x1:
            health["power_ok"], health["power_msg"] = False, "Power: UNDERVOLT!"
        elif val & 0x4:
            health["power_ok"], health["power_msg"] = False, "Power: THROTTLED!"
        else:
            health["power_ok"], health["power_msg"] = True, "Power: OK"
    except Exception:
        health["power_ok"], health["power_msg"] = True, "Power: OK"


def telemetry_worker():
    while not stop_evt.is_set():
        ssid, ip, is_ap, rssi, sig_pct, saved = read_network()
        net["ssid"], net["ip"], net["ap"] = ssid, ip, is_ap
        net["rssi"], net["signal_pct"], net["saved"] = rssi, sig_pct, saved
        net["stamp"] = time.time()
        read_health()
        sync_attendance_state()
        if refresh_evt.wait(2.5):
            refresh_evt.clear()


def nfc_worker():
    last_uid = None
    last_uid_time = 0.0
    last_reinit = 0.0
    while not stop_evt.is_set():
        now = time.time()
        enroll_until = float(core.get_config("enroll_scan_until", "0") or 0)
        confirming = now < ui["teacher_confirm_until"]
        enrolling = now < enroll_until
        window_open = att["open_sess"] is not None

        if enrolling and enroll_until != ui["last_enroll_seen"]:
            ui["last_enroll_seen"] = enroll_until
            events.put(("enroll_popup",))

        if not hw.nfc_ready and (now - last_reinit) >= 5.0 and not ui_busy.is_set():
            last_reinit = now
            hw.ensure_pn532()

        if hw.nfc_ready and (window_open or confirming or enrolling) and not ui_busy.is_set():
            uid = hw.poll_nfc_uid()
            if uid and (uid != last_uid or (now - last_uid_time) > 1.2):
                last_uid = uid
                last_uid_time = now
                if enrolling:
                    core.set_config("last_scanned_uid", uid)
                    core.set_config("last_scanned_at", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                    core.set_config("enroll_scan_until", "0")
                    events.put(("nfc_popup", "CARD CAPTURED", uid))
                else:
                    chosen = att["sections"][att["manual_idx"]]
                    manual_sec = None if chosen == "AUTO" else chosen
                    title, line1, line2 = core.process_nfc_tap(
                        uid,
                        manual_section=manual_sec,
                        require_teacher_confirm=confirming,
                    )
                    ui["teacher_confirm_until"] = 0.0
                    sync_attendance_state()
                    att["last_event"] = f"{title}: {line1}"
                    events.put(("nfc_popup", title, f"{line1} ({line2})"))
            elif not uid and (now - last_uid_time) > 1.0:
                last_uid = None
            stop_evt.wait(0.06)
        else:
            last_uid = None
            stop_evt.wait(0.15)


def uptime_text():
    with open("/proc/uptime") as f:
        secs = int(float(f.read().split()[0]))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return "{}h {:02d}m {:02d}s".format(h, m, s)


# ---------------- Drawing & Pill Background Helpers ----------------
SCROLL_KEYS = set()


def fit(d, text, max_w):
    while text and d.textlength(text, font=font) > max_w:
        text = text[:-1]
    return text


def text_at(d, x, y, text, max_w=124, fill=1, scroll=True):
    w = int(d.textlength(text, font=font))
    if w <= max_w or not scroll:
        d.text((x, y), fit(d, text, max_w), font=font, fill=fill)
        return

    SCROLL_KEYS.add((ui["page"], y))
    overflow = w - max_w
    pause = 1.2
    speed = 22.0
    travel = overflow / speed
    cycle = pause + travel + pause
    t = time.time() % cycle

    if t < pause:
        offset = 0
    elif t < pause + travel:
        offset = int(round((t - pause) * speed))
    else:
        offset = overflow

    strip_h = 10
    strip = Image.new("1", (max_w, strip_h), 1 - fill)
    sd = ImageDraw.Draw(strip)
    sd.text((-offset, 0), text, font=font, fill=fill)
    mask = Image.new("1", (max_w, strip_h), 1)
    d._image.paste(strip, (x, y), mask)


def center(d, y, text, max_w=124, fill=1):
    text = fit(d, text, max_w)
    w = d.textlength(text, font=font)
    d.text(((128 - int(w)) // 2, y), text, font=font, fill=fill)


def right(d, y, text, fill=1):
    w = d.textlength(text, font=font)
    d.text((126 - int(w), y), text, font=font, fill=fill)


def draw_header(d, page):
    text_at(d, 2, 0, PAGES[page], scroll=False)
    right(d, 0, "{}/{}".format(page + 1, len(PAGES)))
    d.line((0, 12, 127, 12), fill=1)


def draw_pill_bg(d, y_float):
    y = int(round(y_float))
    top = max(13, y - 1)
    bot = min(63, y + 9)
    if bot > top:
        d.rounded_rectangle((1, top, 126, bot), radius=2, fill=1)


def get_selected_section_label():
    chosen = att["sections"][att["manual_idx"]]
    if chosen == "AUTO":
        auto_sec = core.detect_timetable_section()
        return f"Auto ({auto_sec})" if auto_sec else "Auto (None)"
    return f"Manual ({chosen})"


def get_wifi_items():
    items = [("Enter setup mode", "ap"), ("Refresh status", "refresh")]
    for s in net["saved"]:
        label = ("* " + s) if s == net["ssid"] else ("+ " + s)
        items.append((label, ("connect", s)))
    return items


def get_option_count(page):
    if page == 1:
        return 3
    if page == 2:
        return 2
    if page == 3:
        return len(get_wifi_items())
    if page == 5:
        return 4
    return 0


def draw_home(d):
    text_at(d, 2, ROW_Y[0], "By: " + att["teacher_name"])
    ssid = net["ssid"]
    text_at(d, 2, ROW_Y[1], "WiFi: " + (ssid if ssid else "Offline"))
    text_at(d, 2, ROW_Y[2], "IP:   " + net["ip"])
    sess = att["open_sess"]
    if sess:
        text_at(d, 2, ROW_Y[3], f"OPEN: {sess['section']} ({att['present']}/{att['total']})")
    else:
        text_at(d, 2, ROW_Y[3], f"Up:{uptime_text()} | Tdy:{att['today_sessions']}")


def draw_attend(d, sel, cursor_y, is_current_page):
    sess = att["open_sess"]
    if sess:
        text_at(d, 2, ROW_Y[0], f"OPEN:{sess['section']} ({att['present']}/{att['total']})")
        options = [
            f"Sec: {sess['section']} (Active)",
            "Close Window Now",
            "Undo Last Student",
        ]
    else:
        text_at(d, 2, ROW_Y[0], "By: " + att["teacher_name"])
        options = [
            f"Sec: {get_selected_section_label()}",
            "Open Window Now",
            "Last: " + att["last_event"],
        ]

    if is_current_page:
        draw_pill_bg(d, cursor_y)
    for i, label in enumerate(options):
        ry = ROW_Y[1 + i]
        fill = 0 if (is_current_page and abs(ry - cursor_y) < 5.5) else 1
        prefix = ">" if i == sel else " "
        text_at(d, 3, ry, prefix + " " + label, 120, fill=fill)


def draw_reports(d, sel, cursor_y, is_current_page):
    text_at(d, 2, ROW_Y[0], f"Today:{att['today_sessions']}  Unsent:{att['unsent']}")
    auto_on = core.get_config("auto_email_enabled", "1") == "1"
    auto_t = core.get_config("auto_email_time", "17:00")
    options = [
        "Send All Reports Now",
        f"Auto-Send: {'ON ' + auto_t if auto_on else 'OFF'}",
    ]
    if is_current_page:
        draw_pill_bg(d, cursor_y)
    for i, label in enumerate(options):
        ry = ROW_Y[1 + i]
        fill = 0 if (is_current_page and abs(ry - cursor_y) < 5.5) else 1
        prefix = ">" if i == sel else " "
        text_at(d, 3, ry, prefix + " " + label, 120, fill=fill)
    recip = core.get_config("report_email", "")
    text_at(d, 2, ROW_Y[3], "To: " + (recip if recip else "Set in web UI"))


def draw_wifi(d, sel, scroll, cursor_y, is_current_page):
    items = get_wifi_items()
    if net["ap"]:
        text_at(d, 2, ROW_Y[0], "AP: Pi-Setup (10.42.0.1)")
    elif net["ssid"]:
        sig_str = " {}%".format(net["signal_pct"]) if net["signal_pct"] is not None else ""
        text_at(d, 2, ROW_Y[0], "Net: " + net["ssid"] + sig_str)
    else:
        text_at(d, 2, ROW_Y[0], "Net: Disconnected")

    visible_rows = 3
    if is_current_page:
        draw_pill_bg(d, cursor_y)
    for slot in range(visible_rows):
        idx = scroll + slot
        if idx >= len(items):
            break
        ry = ROW_Y[1 + slot]
        fill = 0 if (is_current_page and abs(ry - cursor_y) < 5.5) else 1
        prefix = ">" if idx == sel else " "
        text_at(d, 3, ry, prefix + " " + items[idx][0], 118, fill=fill)

    if len(items) > visible_rows:
        bar_h = max(6, int(34 * visible_rows / len(items)))
        bar_y = 26 + int((34 - bar_h) * scroll / max(1, len(items) - visible_rows))
        d.line((127, bar_y, 127, bar_y + bar_h), fill=1)


def draw_health(d):
    text_at(d, 2, ROW_Y[0], "CPU: {:.1f}C  Ld:{:.2f}".format(health["temp_c"], health["load1"]))
    text_at(d, 2, ROW_Y[1], "RAM: {}/{}M ({}%)".format(
        health["ram_used"], health["ram_total"], health["ram_pct"]))
    text_at(d, 2, ROW_Y[2], "Disk: {:.1f}GB free ({}%)".format(
        health["disk_free_gb"], health["disk_pct"]))
    if not health["power_ok"]:
        d.rectangle((1, ROW_Y[3] - 1, 126, ROW_Y[3] + 9), fill=1)
        text_at(d, 3, ROW_Y[3], health["power_msg"], 122, fill=0)
    else:
        text_at(d, 2, ROW_Y[3], health["power_msg"])


def draw_settings(d, sel, cursor_y, is_current_page):
    rows = [
        ("Brightness", "{}/{}".format(settings["brightness"] + 1, len(BRIGHTNESS))),
        ("Contrast", CONTRAST_NAMES[settings["contrast"]]),
        ("Mode", "Light" if settings["light"] else "Dark"),
        ("Animation", ANIMATIONS[settings["animation"]]),
    ]
    if is_current_page:
        draw_pill_bg(d, cursor_y)
    for i, (name, value) in enumerate(rows):
        fill = 0 if (is_current_page and abs(ROW_Y[i] - cursor_y) < 5.5) else 1
        marker = ">" if i == sel else " "
        text_at(d, 3, ROW_Y[i], marker + " " + name, 78, fill=fill)
        right(d, ROW_Y[i], value, fill=fill)


def render_page_into(buf_img, page, is_current_page=True):
    d = ImageDraw.Draw(buf_img)
    d.rectangle((0, 0, 127, 63), fill=0)
    draw_header(d, page)
    if page == 0:
        draw_home(d)
    elif page == 1:
        draw_attend(d, ui["sel"][1], ui["cursor_y"], is_current_page)
    elif page == 2:
        draw_reports(d, ui["sel"][2], ui["cursor_y"], is_current_page)
    elif page == 3:
        draw_wifi(d, ui["sel"][3], ui["scroll"][3], ui["cursor_y"], is_current_page)
    elif page == 4:
        draw_health(d)
    else:
        draw_settings(d, ui["sel"][5], ui["cursor_y"], is_current_page)


def draw_popup(line1, line2):
    draw.rectangle((4, 14, 123, 50), outline=1, fill=0)
    draw.rectangle((6, 16, 121, 48), outline=1, fill=0)
    center(draw, 20, line1, 110)
    center(draw, 34, line2, 110)


def ease_out_cubic(t):
    return 1.0 - pow(1.0 - t, 3)


def render_active(now):
    SCROLL_KEYS.clear()
    if now < ui["slide_until"]:
        t = 1.0 - ((ui["slide_until"] - now) / PAGE_SLIDE_SEC)
        eased = ease_out_cubic(max(0.0, min(1.0, t)))
        offset = int(round(128 * eased))
        render_page_into(page_buf_a, ui["prev_page"], is_current_page=False)
        render_page_into(page_buf_b, ui["page"], is_current_page=True)
        draw.rectangle((0, 0, 127, 63), fill=0)
        image.paste(page_buf_a, (-offset, 0))
        image.paste(page_buf_b, (128 - offset, 0))
    else:
        render_page_into(image, ui["page"], is_current_page=True)

    if now < ui["teacher_confirm_until"]:
        rem = int(ui["teacher_confirm_until"] - now) + 1
        draw_popup("TAP TEACHER CARD", f"{att['teacher_name']} ({rem}s)")
    elif ui["popup"]:
        draw_popup(ui["popup"][0], ui["popup"][1])
    hw.show_oled(image)


# ---------------- Fluid Screensaver Animations ----------------
def new_star(far=False):
    return {"x": random.uniform(-1, 1), "y": random.uniform(-1, 1),
            "z": random.uniform(0.3, 1.0) if far else random.uniform(0.85, 1.0)}


def anim_init(name):
    if name == "Stars":
        return {"stars": [new_star(True) for _ in range(45)]}
    if name == "Bounce":
        return {"x": 20.0, "y": 12.0, "vx": 1.6, "vy": 0.9}
    if name == "Matrix":
        cols = []
        for x in range(2, 126, 8):
            length = random.randint(4, 8)
            cols.append({"x": x, "y": random.uniform(-64, 0), "v": random.uniform(1.4, 3.0),
                         "digits": [str(random.randint(0, 9)) for _ in range(length)]})
        return {"cols": cols}
    if name == "Clock":
        return {"x": 14.0, "y": 12.0, "vx": 0.35, "vy": 0.22}
    return {"cols": [{"x": x, "y": random.uniform(-60, 0), "v": random.uniform(1.5, 3.5),
                      "len": random.randint(6, 15)} for x in range(1, 128, 4)]}


SEG_MAP = {
    "0": (1, 1, 1, 1, 1, 1, 0), "1": (0, 1, 1, 0, 0, 0, 0),
    "2": (1, 1, 0, 1, 1, 0, 1), "3": (1, 1, 1, 1, 0, 0, 1),
    "4": (0, 1, 1, 0, 0, 1, 1), "5": (1, 0, 1, 1, 0, 1, 1),
    "6": (1, 0, 1, 1, 1, 1, 1), "7": (1, 1, 1, 0, 0, 0, 0),
    "8": (1, 1, 1, 1, 1, 1, 1), "9": (1, 1, 1, 1, 0, 1, 1),
}


def draw_big_digit(x, y, ch, w=11, h=20):
    segs = SEG_MAP.get(ch)
    if not segs:
        return
    mid, bot, r = y + h // 2, y + h, x + w
    if segs[0]: draw.line((x + 1, y, r - 1, y), fill=1, width=2)
    if segs[1]: draw.line((r, y + 1, r, mid - 1), fill=1, width=2)
    if segs[2]: draw.line((r, mid + 1, r, bot - 1), fill=1, width=2)
    if segs[3]: draw.line((x + 1, bot, r - 1, bot), fill=1, width=2)
    if segs[4]: draw.line((x, mid + 1, x, bot - 1), fill=1, width=2)
    if segs[5]: draw.line((x, y + 1, x, mid - 1), fill=1, width=2)
    if segs[6]: draw.line((x + 1, mid, r - 1, mid), fill=1, width=2)


def anim_frame(name, st):
    if name == "Stars":
        for s in st["stars"]:
            s["z"] -= 0.015
            if s["z"] <= 0.25:
                s.update(new_star()); continue
            k = 0.28 / s["z"]
            sx, sy = int(64 + s["x"] * 64 * k), int(32 + s["y"] * 32 * k)
            if sx < 0 or sx > 126 or sy < 0 or sy > 62:
                s.update(new_star()); continue
            draw.point((sx, sy), fill=1)
            if s["z"] < 0.55:
                draw.rectangle((sx, sy, sx + 1, sy + 1), fill=1)
    elif name == "Bounce":
        bw = int(draw.textlength("AURA", font=font)) + 10
        bh = 18
        st["x"] += st["vx"]; st["y"] += st["vy"]
        if st["x"] <= 0 or st["x"] + bw >= 127: st["vx"] = -st["vx"]
        if st["y"] <= 0 or st["y"] + bh >= 63: st["vy"] = -st["vy"]
        x, y = int(round(st["x"])), int(round(st["y"]))
        draw.rounded_rectangle((x, y, x + bw, y + bh), radius=3, outline=1, fill=0)
        draw.text((x + 5, y + 3), "AURA", font=font, fill=1)
    elif name == "Matrix":
        for c in st["cols"]:
            c["y"] += c["v"]
            if random.random() < 0.35:
                c["digits"][random.randrange(len(c["digits"]))] = str(random.randint(0, 9))
            head_y = int(round(c["y"]))
            for i, ch in enumerate(c["digits"]):
                cy = head_y - i * 9
                if -8 <= cy <= 64:
                    if i == 0:
                        draw.rectangle((c["x"] - 1, cy, c["x"] + 5, cy + 8), fill=1)
                        draw.text((c["x"], cy), ch, font=font, fill=0)
                    else:
                        draw.text((c["x"], cy), ch, font=font, fill=1)
            if head_y - len(c["digits"]) * 9 > 64:
                c["y"] = random.uniform(-32, -4)
                c["v"] = random.uniform(1.4, 3.0)
                c["digits"] = [str(random.randint(0, 9)) for _ in range(random.randint(4, 8))]
    elif name == "Clock":
        box_w, box_h = 98, 36
        st["x"] += st["vx"]; st["y"] += st["vy"]
        if st["x"] <= 2 or st["x"] + box_w >= 125: st["vx"] = -st["vx"]
        if st["y"] <= 2 or st["y"] + box_h >= 61: st["vy"] = -st["vy"]
        bx, by = int(round(st["x"])), int(round(st["y"]))
        lt = time.localtime()
        hhmm = time.strftime("%H%M", lt)
        for i, d_ch in enumerate(hhmm):
            draw_big_digit(bx + [0, 15, 36, 51][i], by, d_ch, w=11, h=20)
        if lt.tm_sec % 2 == 0:
            draw.rectangle((bx + 30, by + 6, bx + 32, by + 8), fill=1)
            draw.rectangle((bx + 30, by + 13, bx + 32, by + 15), fill=1)
        draw.text((bx + 67, by + 9), time.strftime(":%S", lt), font=font, fill=1)
        draw.text((bx, by + 25), "{} | {:.0f}C".format(time.strftime("%a %d %b", lt), health["temp_c"]), font=font, fill=1)
    else:
        for c in st["cols"]:
            c["y"] += c["v"]
            if c["y"] - c["len"] > 63:
                c["y"] = random.uniform(-30, 0)
                c["v"] = random.uniform(1.5, 3.5)
                c["len"] = random.randint(6, 15)
            cy = int(round(c["y"]))
            draw.line((c["x"], cy - c["len"], c["x"], cy), fill=1)
            draw.point((c["x"] + 1, cy), fill=1)


def render_saver():
    draw.rectangle((0, 0, 127, 63), fill=0)
    anim_frame(ANIMATIONS[settings["animation"]], ui["anim"])
    hw.show_oled(image)


# ---------------- Button & Page Actions ----------------
def popup(line1, line2="", seconds=POPUP_SECONDS):
    ui["popup"] = (line1, line2, time.time() + seconds)
    ui["dirty"] = True


def target_cursor_y():
    page = ui["page"]
    if page in (1, 2):
        return float(ROW_Y[1 + ui["sel"][page]])
    if page == 3:
        slot = max(0, min(2, ui["sel"][3] - ui["scroll"][3]))
        return float(ROW_Y[1 + slot])
    if page == 5:
        return float(ROW_Y[ui["sel"][5]])
    return float(ROW_Y[0])


def snap_cursor_now():
    ty = target_cursor_y()
    ui["cursor_y"] = ty
    ui["cursor_from"] = ty
    ui["cursor_to"] = ty
    ui["cursor_until"] = 0.0


def trigger_setup_mode():
    try:
        urllib.request.urlopen("http://127.0.0.1/start-ap", timeout=3)
        refresh_evt.set()
        popup("Pi-Setup AP", "Starting now...")
    except Exception:
        popup("Setup mode", "Portal service down")


def connect_saved_ssid(ssid):
    popup("Connecting...", ssid, 4.0)
    subprocess.run(["nmcli", "connection", "down", "Pi-Fallback-AP"], capture_output=True)
    res = subprocess.run(["nmcli", "connection", "up", ssid, "ifname", "wlan0"], capture_output=True, timeout=20)
    refresh_evt.set()
    popup("Connected!" if res.returncode == 0 else "Failed", ssid)


def attend_action(index):
    sess = att["open_sess"]
    if index == 0:
        if not sess:
            att["manual_idx"] = (att["manual_idx"] + 1) % len(att["sections"])
    elif index == 1:
        if not core.get_assigned_teacher():
            popup("NO TEACHER SET", "Assign in web UI")
            return
        ui["teacher_confirm_until"] = time.time() + 12.0
        ui["dirty"] = True
    elif index == 2 and sess:
        undone = core.undo_last_tap(sess["id"])
        sync_attendance_state()
        popup("Removed Tap" if undone else "Nothing to Undo", undone or "")


def send_email_task():
    popup("Sending Reports", "Please wait...", 8.0)
    ok, info = core.send_daily_report(force_all=True)
    sync_attendance_state()
    popup("Email Sent!" if ok else "Report Status", info)


def reports_action(index):
    if index == 0:
        threading.Thread(target=send_email_task, daemon=True).start()
    elif index == 1:
        cur = core.get_config("auto_email_enabled", "1") == "1"
        core.set_config("auto_email_enabled", "0" if cur else "1")


def wifi_action(index):
    items = get_wifi_items()
    if index >= len(items):
        return
    action = items[index][1]
    if action == "ap":
        threading.Thread(target=trigger_setup_mode, daemon=True).start()
    elif action == "refresh":
        refresh_evt.set()
        popup("WiFi", "Refreshing...", 1.2)
    elif isinstance(action, tuple) and action[0] == "connect":
        threading.Thread(target=connect_saved_ssid, args=(action[1],), daemon=True).start()


def change_setting(index):
    if index == 0:
        settings["brightness"] = (settings["brightness"] + 1) % len(BRIGHTNESS)
    elif index == 1:
        settings["contrast"] = (settings["contrast"] + 1) % len(VCOMH)
    elif index == 2:
        settings["light"] = not settings["light"]
    else:
        settings["animation"] = (settings["animation"] + 1) % len(ANIMATIONS)
    apply_settings()
    save_settings()


def toggle_light_dark():
    settings["light"] = not settings["light"]
    apply_settings()
    save_settings()
    popup("Display Mode", "Light Mode" if settings["light"] else "Dark Mode", 1.3)


def execute_b5_action():
    action = core.get_config("b5_action", "toggle_mode")
    if action == "open_close":
        ui["page"] = 1
        ui["sel"][1] = 1
        snap_cursor_now()
        attend_action(1)
    elif action == "send_email":
        threading.Thread(target=send_email_task, daemon=True).start()
    elif action == "undo_tap":
        sess = att["open_sess"]
        if sess:
            undone = core.undo_last_tap(sess["id"])
            sync_attendance_state()
            popup("Removed Tap" if undone else "Nothing to Undo", undone or "")
        else:
            popup("Undo Tap", "No open session")
    elif action == "start_ap":
        threading.Thread(target=trigger_setup_mode, daemon=True).start()
    else:
        toggle_light_dark()


def handle(ev, now):
    page = ui["page"]
    if ev == "hotkey":
        execute_b5_action()
        return
    if ev == "page":
        ui["prev_page"] = page
        ui["page"] = (page + 1) % len(PAGES)
        ui["slide_until"] = now + PAGE_SLIDE_SEC
        snap_cursor_now()
    elif ev == "nav":
        count = get_option_count(page)
        if count:
            new_sel = (ui["sel"][page] + 1) % count
            ui["sel"][page] = new_sel
            if page == 3:
                if new_sel < ui["scroll"][3]:
                    ui["scroll"][3] = new_sel
                elif new_sel >= ui["scroll"][3] + 3:
                    ui["scroll"][3] = new_sel - 2
    elif ev == "ok":
        if page == 1:
            attend_action(ui["sel"][1])
        elif page == 2:
            reports_action(ui["sel"][2])
        elif page == 3:
            wifi_action(ui["sel"][3])
        elif page == 5:
            change_setting(ui["sel"][5])


def button_poller(btn_req):
    pins = {PAGE_PIN: "page", NAV_PIN: "nav", OK_PIN: "ok", HOTKEY_PIN: "hotkey"}
    prev = {p: btn_req.get_value(p) for p in pins}
    last_press = {p: 0.0 for p in pins}
    while not stop_evt.is_set():
        now = time.time()
        for p, ev_name in pins.items():
            val = btn_req.get_value(p)
            if prev[p] == Value.ACTIVE and val == Value.INACTIVE and (now - last_press[p] > 0.045):
                last_press[p] = now
                ui_busy.set()
                events.put(ev_name)
            prev[p] = val
        stop_evt.wait(0.005)


def on_term(signum, frame):
    raise SystemExit(0)


# ---------------- Fluid Main Loop ----------------
def main():
    signal.signal(signal.SIGTERM, on_term)
    apply_settings()
    sync_attendance_state()

    btn_req = gpiod.request_lines(
        "/dev/gpiochip0",
        consumer="oled-ui-buttons",
        config={
            p: gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP)
            for p in (PAGE_PIN, NAV_PIN, OK_PIN, HOTKEY_PIN)
        },
    )

    workers = [
        threading.Thread(target=button_poller, args=(btn_req,), daemon=True),
        threading.Thread(target=telemetry_worker, daemon=True),
        threading.Thread(target=nfc_worker, daemon=True),
    ]
    for w in workers:
        w.start()

    try:
        while True:
            try:
                ev = events.get(timeout=0.008)
            except queue.Empty:
                ev = None
            now = time.time()

            if ev:
                if isinstance(ev, tuple) and ev[0] == "enroll_popup":
                    if ui["mode"] == "off":
                        display_on()
                    ui["mode"] = "active"
                    popup("TAP CARD TO ENROLL", "Waiting 12s...", 12.0)
                elif isinstance(ev, tuple) and ev[0] == "nfc_popup":
                    if ui["mode"] == "off":
                        display_on()
                    ui["mode"] = "active"
                    ui["page"] = 1
                    snap_cursor_now()
                    popup(ev[1], ev[2], 2.5)
                elif ui["mode"] == "off":
                    # Option B: Wake screen first without executing B5 action
                    display_on()
                    ui["mode"] = "active"
                    ui["page"] = 0
                    ui["sel"] = [0, 0, 0, 0, 0, 0]
                    ui["scroll"] = [0, 0, 0, 0, 0, 0]
                    snap_cursor_now()
                elif ui["mode"] == "saver":
                    # Option B: Wake from screensaver first without executing B5 action
                    ui["mode"] = "active"
                elif now < ui["teacher_confirm_until"]:
                    ui["teacher_confirm_until"] = 0.0
                    popup("Cancelled", "Teacher tap not seen", 1.5)
                elif ui["popup"]:
                    ui["popup"] = None
                else:
                    handle(ev, now)
                ui["last_input"] = now
                ui["dirty"] = True

            if net["stamp"] and net["stamp"] != ui["net_stamp"]:
                ui["net_stamp"] = net["stamp"]
                connected = net["ssid"] is not None
                prev = ui["prev_connected"]
                if prev is not None and connected != prev and ui["mode"] == "active":
                    if connected:
                        popup("WiFi connected", net["ssid"])
                    else:
                        popup("WiFi disconnected", "Offline mode active")
                ui["prev_connected"] = connected
                ui["dirty"] = True

            if ui["mode"] == "active":
                if ui["teacher_confirm_until"] > 0 and now >= ui["teacher_confirm_until"]:
                    ui["teacher_confirm_until"] = 0.0
                    popup("Timed Out", "Teacher card not tapped", 1.8)

                if ui["popup"] and now > ui["popup"][2]:
                    ui["popup"] = None
                    ui["dirty"] = True

                ty = target_cursor_y()
                if CURSOR_SNAP_SEC <= 0.0:
                    snap_cursor_now()
                    animating_cursor = False
                else:
                    if ty != ui["cursor_to"]:
                        ui["cursor_from"] = ui["cursor_y"]
                        ui["cursor_to"] = ty
                        ui["cursor_until"] = now + CURSOR_SNAP_SEC
                    animating_cursor = now < ui["cursor_until"]
                    if animating_cursor:
                        t = 1.0 - ((ui["cursor_until"] - now) / CURSOR_SNAP_SEC)
                        ui["cursor_y"] = ui["cursor_from"] + (ty - ui["cursor_from"]) * ease_out_cubic(max(0.0, min(1.0, t)))
                        ui["dirty"] = True
                    else:
                        ui["cursor_y"] = ty

                sliding = now < ui["slide_until"]
                if sliding or animating_cursor:
                    ui_busy.set()
                else:
                    ui_busy.clear()

                confirming = now < ui["teacher_confirm_until"]
                scrolling = bool(SCROLL_KEYS) and not sliding
                if sliding or animating_cursor or confirming or ui["dirty"] or (scrolling and (now - ui["last_render"] >= 0.05)) or (now - ui["last_render"] >= 1.0):
                    render_active(now)
                    ui["last_render"] = now
                    ui["dirty"] = False

                if not confirming and (now - ui["last_input"] >= IDLE_TO_SAVER):
                    ui_busy.clear()
                    ui["mode"] = "saver"
                    ui["saver_start"] = now
                    ui["anim"] = anim_init(ANIMATIONS[settings["animation"]])
            elif ui["mode"] == "saver":
                ui_busy.clear()
                render_saver()
                if now - ui["saver_start"] >= SAVER_TO_OFF:
                    display_off()
                    ui["mode"] = "off"
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        stop_evt.set()
        refresh_evt.set()
        for w in workers:
            w.join(timeout=0.5)
        try:
            btn_req.release()
        except Exception:
            pass
        hw.close()


main()
