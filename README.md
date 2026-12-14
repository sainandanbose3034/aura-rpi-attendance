# AURA — Automated Ubiquitous RollCall Architecture

Offline-capable, portable classroom attendance and device management system built on a **Raspberry Pi Zero W**, combining a shared SPI0 peripheral bus (128×64 SSD1306 OLED + PN532 NFC reader), a 5-button hardware interface, `systemd` daemons, and a PIN-protected Flask Teacher Web Dashboard.

---

## Core Capabilities

- **Offline-First Classroom Workflow:** Teachers tap their registered NFC card to open or close an attendance window; student taps validate against the active class section (auto-detected via weekly timetable or overridden manually).
- **Zero-Collision Shared SPI0 Bus:** Uses `dtoverlay=spi0-0cs` with direct `spidev` + `gpiod` v2 drivers and a thread lock (`ui_busy` gating) so NFC polling never degrades the 50+ FPS OLED animations.
- **6-Page OLED Interface:** `Home`, `Attend` (NFC window control & undo), `Reports` (instant email trigger), `WiFi` (saved network switcher & AP launcher), `Health` (SoC temp, RAM, disk, throttling), and `Settings` (brightness, contrast, light/dark mode, screensavers).
- **Teacher Web Dashboard (`http://rocket.local` or `http://10.42.0.1`):** Section worksheet tabs sorted by per-section Serial Number, 12-second "Tap Card to Enroll" UID capture, weekly timetable builder, and browser-to-Pi clock auto-sync.
- **Section-Wise `.xlsx` Email Reports:** Automatically generates individual styled Excel workbooks per section and emails them on schedule or on demand (with an offline retry queue).
- **Headless Fallback Hotspot (`Pi-Setup`):** Automatically spins up a captive portal AP on `10.42.0.1` if disconnected from known Wi-Fi for more than 20 seconds.

---

## Hardware Pinout (Raspberry Pi Zero W)

### Shared SPI0 Bus (`/dev/spidev0.0` with `dtoverlay=spi0-0cs`)

| Peripheral | Signal | BCM GPIO | Physical Pin |
| :--- | :--- | :--- | :--- |
| **Shared Bus** | MOSI / MISO / SCLK | GPIO 10 / 9 / 11 | Pin 19 / 21 / 23 |
| **SSD1306 OLED** | DC | GPIO 23 | Pin 16 |
| **SSD1306 OLED** | RES | GPIO 24 | Pin 18 |
| **SSD1306 OLED** | CS (CE0) | GPIO 8 | Pin 24 |
| **PN532 NFC** | CS (CE1) | GPIO 7 | Pin 26 |

### 5-Button Control Interface (Active-Low to GND, Internal Pull-Ups)

| Button | BCM GPIO | Physical Pin | Function |
| :--- | :--- | :--- | :--- |
| **B1** | GPIO 3 | Pin 5 | Bootloader power-on wake; double-press reboot / 2s hold shutdown (with 4-button confirmation) |
| **B2** | GPIO 14 | Pin 8 | Switch OLED pages |
| **B3** | GPIO 15 | Pin 10 | Navigate menu items |
| **B4** | GPIO 18 | Pin 12 | Confirm / select action |
| **B5** | GPIO 25 | Pin 22 | Configurable quick-action hotkey (Light/Dark mode, Window toggle, Report send) |

---

## Repository Structure

```text
aura-rpi-attendance/
├── README.md                     # Architecture overview, hardware pinout & installation guide
├── .gitignore                    # Excludes *.db, settings JSON, __pycache__, .env, *.xlsx
├── requirements.txt              # Python dependencies (flask, openpyxl, pillow, spidev)
├── src/                          # Core application scripts (symlinked to /home/rocket/)
│   ├── attendance_core.py        # SQLite WAL DB, timetable logic, Excel (.xlsx) & SMTP engine
│   ├── oled_ui.py                # 6-page 128x64 OLED UI + gated PN532 SPI0 driver
│   ├── oled_boot.py              # Early-boot logo, systemd progress bar & Wi-Fi alert daemon
│   ├── button_control.py         # B1 hardware power/wake & B2–B5 confirmation keypad
│   └── wifi_portal.py            # Port 80 Teacher Web Dashboard & Pi-Setup fallback AP
├── systemd/                      # Service unit definitions
│   ├── oled-boot.service
│   ├── oled-ui.service
│   ├── button-control.service
│   └── wifi-portal.service
├── system-config/                # OS-level hardware & networking configs
│   ├── boot-config-snippet.txt   # dtoverlay=spi0-0cs & SPI enablement notes
│   ├── captive-portal.conf       # /etc/NetworkManager/dnsmasq-shared.d/captive-portal.conf
│   └── 99-oled-wifi-alert        # /etc/NetworkManager/dispatcher.d/99-oled-wifi-alert
└── docs/                         # Printable manuals, wiring diagrams & architecture reports
