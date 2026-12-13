#!/usr/bin/env python3
import os
import signal
import subprocess
import time
import gpiod
import spidev
from gpiod.line import Direction, Value
from PIL import Image, ImageDraw, ImageFont

MAX_BOOT_WAIT = 120
LOGO_SECONDS = 3
SELF_UNIT = "oled-boot.service"
SUFFIXES = (".service", ".target", ".mount", ".socket", ".device",
            ".path", ".timer", ".swap", ".slice")

DC_PIN, RST_PIN, CS_PIN = 23, 24, 8

font = ImageFont.load_default()
image = Image.new("1", (128, 64))
draw = ImageDraw.Draw(image)


class FastSSD1306:
    def __init__(self):
        while not (os.path.exists("/dev/spidev0.0") and os.path.exists("/dev/gpiochip0")):
            time.sleep(0.2)
        self.spi = spidev.SpiDev()
        self.spi.open(0, 0)
        self.spi.max_speed_hz = 8000000
        self.spi.mode = 0
        while True:
            try:
                self.gpio = gpiod.request_lines(
                    "/dev/gpiochip0",
                    consumer="oled-boot",
                    config={
                        DC_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE),
                        RST_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
                        CS_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
                    },
                )
                break
            except OSError:
                time.sleep(0.3)
        self.reset()
        for c in (0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40,
                  0x8D, 0x14, 0x20, 0x00, 0xA1, 0xC8, 0xDA, 0x12,
                  0x81, 0xCF, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6, 0xAF):
            self.write_cmd(c)

    def _set(self, pin, high):
        self.gpio.set_value(pin, Value.ACTIVE if high else Value.INACTIVE)

    def reset(self):
        self._set(RST_PIN, True); time.sleep(0.01)
        self._set(RST_PIN, False); time.sleep(0.01)
        self._set(RST_PIN, True); time.sleep(0.01)

    def write_cmd(self, cmd):
        self._set(DC_PIN, False); self._set(CS_PIN, False)
        self.spi.writebytes([cmd])
        self._set(CS_PIN, True)

    def show(self, img):
        for c in (0x21, 0, 127, 0x22, 0, 7):
            self.write_cmd(c)
        raw = img.tobytes()
        buf = bytearray(1024)
        for page in range(8):
            for x in range(128):
                byte = 0
                for bit in range(8):
                    y = page * 8 + bit
                    if raw[y * 16 + (x >> 3)] & (0x80 >> (x & 7)):
                        byte |= (1 << bit)
                buf[page * 128 + x] = byte
        self._set(DC_PIN, True); self._set(CS_PIN, False)
        self.spi.writebytes2(buf)
        self._set(CS_PIN, True)

    def close(self):
        try:
            self.gpio.release()
            self.spi.close()
        except Exception:
            pass


def uptime():
    with open("/proc/uptime") as f:
        return float(f.read().split()[0])


def clear_canvas():
    draw.rectangle((0, 0, 127, 63), fill=0)


def center_text(y, text):
    w = draw.textlength(text, font=font)
    draw.text(((128 - int(w)) // 2, y), text, font=font, fill=1)


def clean(unit):
    unit = unit.replace("\\x2d", "-")
    for s in SUFFIXES:
        if unit.endswith(s):
            return unit[:-len(s)]
    return unit


def wrap_name(name):
    name = name[:40]
    if len(name) <= 20:
        return [name]
    cut = max(name.rfind(c, 0, 20) for c in "-_@.")
    if cut < 5:
        cut = 19
    return [name[:cut + 1], name[cut + 1:cut + 21]]


def screen_logo(oled):
    clear_canvas()
    draw.ellipse((15, 3, 29, 13), outline=1, fill=0)
    draw.ellipse((31, 3, 45, 13), outline=1, fill=0)
    draw.line((30, 6, 30, 16), fill=1)
    for y, xs in [(20, (22, 31, 40)), (28, (17, 26, 35, 44)),
                  (36, (22, 31, 40)), (44, (26, 35)), (52, (31,))]:
        for x in xs:
            draw.ellipse((x - 4, y - 4, x + 4, y + 4), outline=1, fill=0)
    draw.text((62, 20), "Raspberry", font=font, fill=1)
    draw.text((62, 34), "Pi", font=font, fill=1)
    oled.show(image)


def screen_progress(oled, name, pct, tick):
    clear_canvas()
    lines = wrap_name(name)
    y = 10 if len(lines) == 2 else 18
    for line in lines:
        center_text(y, line)
        y += 14
    draw.rectangle((4, 50, 92, 60), outline=1, fill=0)
    fill_w = int(86 * pct / 100)
    if fill_w > 0:
        draw.rectangle((5, 51, 5 + fill_w, 59), fill=1)
    if pct < 100:
        start_x = 5 + fill_w + 1
        offset = (tick * 2) % 8
        for x in range(start_x - 8, 91, 8):
            sx = x + offset
            for step in range(4):
                px, py = sx + step, 58 - step * 2
                if start_x <= px <= 90 and 51 <= py <= 59:
                    draw.point((px, py), fill=1)
                    if px + 1 <= 90:
                        draw.point((px + 1, py), fill=1)
    draw.text((98, 50), f"{pct}%", font=font, fill=1)
    oled.show(image)


def system_state():
    try:
        return subprocess.run(["systemctl", "is-system-running"],
                              capture_output=True, text=True, timeout=3).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def get_jobs():
    try:
        out = subprocess.run(["systemctl", "list-jobs", "--no-pager", "--plain"],
                             capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return []
    return [(p[1], p[2], p[3]) for line in out.splitlines()
            if len(p := line.split()) >= 4 and p[0].isdigit()]


def main():
    signal.signal(signal.SIGTERM, lambda s, f: (_ for _ in ()).throw(SystemExit(0)))
    oled = FastSSD1306()
    try:
        screen_logo(oled)
        time.sleep(LOGO_SECONDS)
        peak, progress, cycle = 1, 0, 0
        while system_state() not in ("running", "degraded") and uptime() < MAX_BOOT_WAIT:
            others = [j for j in get_jobs() if j[0] != SELF_UNIT]
            peak = max(peak, len(others))
            progress = max(progress, min(99, (peak - len(others)) * 100 // peak))
            running = [j for j in others if j[1] == "start" and j[2] == "running"]
            unit = running[cycle % len(running)][0] if running else (others[0][0] if others else "finishing up")
            screen_progress(oled, clean(unit), progress, cycle)
            cycle += 1
            time.sleep(0.2)
        screen_progress(oled, "Ready", 100, cycle)
        time.sleep(0.8)
    finally:
        oled.close()


if __name__ == "__main__":
    main()
