AURA — Automated Ubiquitous RollCall Architecture
​AURA (Automated Ubiquitous RollCall Architecture) is an offline-capable, portable classroom attendance and device management system built on a Raspberry Pi Zero W. It combines a shared SPI0 peripheral bus (128×64 SSD1306 OLED + PN532 NFC reader), a 5-button hardware interface, systemd background daemons, and a PIN-protected Flask Teacher Web Dashboard.
​Core Capabilities
​Offline-First Classroom Workflow: Teachers tap their registered NFC card to open or close an attendance window; student taps validate against the active class section (auto-detected via weekly timetable or overridden manually on the device).
​Zero-Collision Shared SPI0 Bus: Uses dtoverlay=spi0-0cs with direct spidev and gpiod v2 drivers plus thread locking (ui_busy gating) so NFC polling never degrades OLED frame rendering.
​6-Page OLED Interface: Home, Attend (NFC window control and undo), Reports (instant email trigger), WiFi (saved network switcher and AP launcher), Health (SoC temp, RAM, disk, throttling), and Settings (brightness, contrast, light/dark mode, screensavers).
​Teacher Web Dashboard (http://rocket.local or http://10.42.0.1): Section worksheet tabs sorted by per-section Serial Number, 12-second "Tap Card to Enroll" UID capture, weekly timetable builder, Light/Dark theme toggle, and browser-to-Pi clock auto-sync.
​Section-Wise .xlsx Email Reports: Generates individual formatted Excel workbooks per section (sorted ascending by Serial Number) and emails them on schedule or on demand via SMTP, with automatic offline queuing and retry.
​Headless Fallback Hotspot (Pi-Setup): Automatically activates a captive portal AP on 10.42.0.1 when disconnected from known Wi-Fi for more than 20 seconds.
​Repository Structure