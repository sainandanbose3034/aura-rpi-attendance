#!/usr/bin/env python3
import random
import signal
import subprocess
import time
import gpiod
import spidev
from gpiod.line import Bias, Direction, Value
from PIL import Image, ImageDraw, ImageFont

B1_PIN = 3   # Pin 5  - Power (Double press = reboot, 2s hold = shutdown, wake from halt)
B2_PIN = 14  # Pin 8  - Confirm 1
B3_PIN = 15  # Pin 10 - Confirm 2
B4_PIN = 18  # Pin 12 - Confirm 3
B5_PIN = 25  # Pin 22 - Confirm 4

CONFIRM_PINS = {B2_PIN: "B2", B3_PIN: "B3", B4_PIN: "B4", B5_PIN: "B5"}
DC_PIN, RST_PIN, CS_PIN = 23, 24, 8

LONG_PRESS_SEC = 2.0
DOUBLE_CLICK_WINDOW = 0.45
CONFIRM_TIMEOUT_SEC = 15.0
DEBOUNCE_SEC = 0.04

font = ImageFont.load_default()
image = Image.new("1", (128, 64))
draw = ImageDraw.Draw(image)


class TemporaryOLED:
    def __init__(self):
        self.spi = spidev.SpiDev()
        self.spi.open(0, 0)
        self.spi.max_speed_hz = 8000000
        self.spi.mode = 0
        self.gpio = gpiod.request_lines(
            "/dev/gpiochip0",
            consumer="button-oled",
            config={
                DC_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE),
                RST_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
                CS_PIN: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.ACTIVE),
            },
        )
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
            self.show(Image.new("1", (128, 64), 0))
            self.write_cmd(0xAE)
        except Exception:
            pass
        try:
            self.gpio.release()
            self.spi.close()
        except Exception:
            pass


def clear_canvas():
    draw.rectangle((0, 0, 127, 63), fill=0)


def center_text(y, text, fill=1):
    w = draw.textlength(text, font=font)
    draw.text(((128 - int(w)) // 2, y), text, font=font, fill=fill)


def pause_display_services():
    was_ui = subprocess.run(["systemctl", "is-active", "--quiet", "oled-ui.service"]).returncode == 0
    if was_ui:
        subprocess.run(["systemctl", "stop", "oled-ui.service"])
    subprocess.run(["systemctl", "stop", "oled-boot.service"])
    time.sleep(0.25)
    return was_ui


def resume_display_services(was_ui):
    if was_ui:
        subprocess.run(["systemctl", "start", "oled-ui.service"])


def handle_power_confirmation(b1_req, action):
    was_ui = pause_display_services()
    oled = None
    for _ in range(10):
        try:
            oled = TemporaryOLED()
            break
        except OSError:
            time.sleep(0.2)
    if not oled:
        resume_display_services(was_ui)
        return

    confirm_req = gpiod.request_lines(
        "/dev/gpiochip0",
        consumer="power-confirm",
        config={p: gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP) for p in CONFIRM_PINS},
    )

    choices = list(CONFIRM_PINS.keys())
    seq_pins = [random.choice(choices) for _ in range(4)]
    seq_labels = [CONFIRM_PINS[p] for p in seq_pins]
    idx = 0
    deadline = time.time() + CONFIRM_TIMEOUT_SEC
    all_pins = [B1_PIN] + choices
    last_press = {p: 0.0 for p in all_pins}
    prev_state = {p: (b1_req.get_value(p) if p == B1_PIN else confirm_req.get_value(p)) for p in all_pins}
    title = "CONFIRM REBOOT" if action == "reboot" else "CONFIRM SHUTDOWN"

    try:
        while time.time() < deadline:
            rem = int(deadline - time.time()) + 1
            clear_canvas()
            draw.rectangle((0, 0, 127, 13), fill=1)
            center_text(2, title, fill=0)
            center_text(18, "Press sequence:")
            tokens = [f"[{lbl}]" if i < idx else lbl for i, lbl in enumerate(seq_labels)]
            center_text(33, " ".join(tokens))
            center_text(50, f"B1=Cancel ({rem}s)")
            oled.show(image)

            now = time.time()
            for p in all_pins:
                val = b1_req.get_value(p) if p == B1_PIN else confirm_req.get_value(p)
                if prev_state[p] == Value.ACTIVE and val == Value.INACTIVE and (now - last_press[p] > DEBOUNCE_SEC):
                    last_press[p] = now
                    if p == B1_PIN:
                        clear_canvas(); center_text(26, "Action Cancelled"); oled.show(image)
                        time.sleep(1.2); return
                    elif p == seq_pins[idx]:
                        idx += 1
                        if idx == len(seq_pins):
                            clear_canvas()
                            center_text(26, "Rebooting now..." if action == "reboot" else "Shutting down...")
                            oled.show(image); time.sleep(1.0)
                            confirm_req.release(); oled.close()
                            subprocess.run(["systemctl", action])
                            return
                    else:
                        idx = 0
                prev_state[p] = val
            time.sleep(0.02)
        clear_canvas(); center_text(26, "Timed Out"); oled.show(image); time.sleep(1.0)
    finally:
        confirm_req.release()
        oled.close()
        resume_display_services(was_ui)


def main():
    running = True
    signal.signal(signal.SIGTERM, lambda s, f: globals().update(running=False))
    signal.signal(signal.SIGINT, lambda s, f: globals().update(running=False))

    b1_req = gpiod.request_lines(
        "/dev/gpiochip0",
        consumer="power-b1",
        config={B1_PIN: gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP)},
    )

    b1_prev = b1_req.get_value(B1_PIN)
    b1_down_time = None
    long_triggered = False
    click_count = 0
    last_release_time = 0.0

    try:
        while running:
            now = time.time()
            b1_val = b1_req.get_value(B1_PIN)
            if b1_prev == Value.ACTIVE and b1_val == Value.INACTIVE:
                if now - last_release_time > DEBOUNCE_SEC:
                    b1_down_time = now
                    long_triggered = False
            elif b1_val == Value.INACTIVE and b1_down_time is not None and not long_triggered:
                if now - b1_down_time >= LONG_PRESS_SEC:
                    long_triggered = True
                    click_count = 0
                    handle_power_confirmation(b1_req, "poweroff")
                    while b1_req.get_value(B1_PIN) == Value.INACTIVE and running:
                        time.sleep(0.05)
                    b1_val = Value.ACTIVE
                    b1_down_time = None
            elif b1_prev == Value.INACTIVE and b1_val == Value.ACTIVE:
                last_release_time = now
                if b1_down_time is not None and not long_triggered:
                    click_count += 1
                    if click_count == 2:
                        click_count = 0
                        handle_power_confirmation(b1_req, "reboot")
                b1_down_time = None

            if click_count == 1 and b1_val == Value.ACTIVE and (now - last_release_time > DOUBLE_CLICK_WINDOW):
                click_count = 0

            b1_prev = b1_val
            time.sleep(0.02)
    finally:
        b1_req.release()


if __name__ == "__main__":
    main()
