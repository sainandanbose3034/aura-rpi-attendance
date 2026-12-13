# AURA — Raspberry Pi Attendance & Control System

Headless classroom attendance and device management on Raspberry Pi Zero W using shared SPI0 (SSD1306 128x64 OLED + PN532 NFC), 5 hardware buttons, systemd daemons, and a Flask Teacher Web Dashboard.

## Hardware Pinout
- **SPI0 Shared Bus:** MOSI=GPIO 10, MISO=GPIO 9, SCLK=GPIO 11 (requires `dtoverlay=spi0-0cs`)
- **SSD1306 OLED:** DC=GPIO 23 (Pin 16), RES=GPIO 24 (Pin 18), CS=GPIO 8 (Pin 24)
- **PN532 NFC:** CS=GPIO 7 (Pin 26)
- **Buttons (Active-Low):** B1=GPIO 3 (Pin 5), B2=GPIO 14 (Pin 8), B3=GPIO 15 (Pin 10), B4=GPIO 18 (Pin 12), B5=GPIO 25 (Pin 22)
