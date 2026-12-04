# Kiosk Attendance Monitoring System
### NU Fairview — Elective 2 Capstone Project
**Developed by:** ELECTIVESPOGI  
*Bigsot | Sarmiento | Culla | Cabatic | Bismonte*

---

## Overview

A fully automated, hardware-integrated **attendance kiosk system** designed for schools,
offices, seminars, and events. Attendees self-register at a physical kiosk, receive a
printed QR-coded attendance slip, and scan it at exit to log their departure — all
without staff intervention.

---

## System Architecture

```
[Register Page (Browser)]
        |
        v
[Flask Web Server]  <-->  [Google Firestore Cloud DB]
        |
   +---------+----------+
   |         |          |
[ESP32-CAM] [Thermal] [Mobile Admin]
 (QR scan)  (Printer)  (Dashboard)
```

---

## File Structure

| File / Folder | Purpose |
|---|---|
| `webapp_scanner.py` | Main Flask application — all routes, QR scan logic, NFC, admin API |
| `thermal_printer.py` | ESC/POS thermal printer driver — receipt layout, QR raster generation, printer status |
| `register.html` | Legacy registration form (retained for reference) |
| `register2.html` | Active kiosk registration page — live camera, form, printer fallback display |
| `templates/admin_mobile.html` | Mobile-optimized admin & superadmin dashboard |
| `templates/admin_login.html` | Admin login page |
| `sketch_may9a/sketch_may9a.ino` | Arduino firmware for ESP32-CAM — WiFi JPEG server |
| `static/nu_logo.png` | NU Fairview logo used on printed receipts |
| `START_SYSTEM.bat` | One-click launcher for the entire system |
| `tests/test_characterization.py` | Unit tests — registration, QR checkout, CSV export, admin auth |
| `tests/test_nfc.py` | Unit tests — NFC config, hashing, routes, concurrency |

> **Note:** `serviceAccountKey.json` is a private Firebase credential file.
> It is NOT included when sharing this project.

---

## Technology Stack

| Layer | Technology |
|---|---|
| Backend | Python 3, Flask, Flask-CORS |
| Database | Google Cloud Firestore (Firebase) |
| Computer Vision | OpenCV (`cv2`), pyzbar (QR decoding) |
| Thermal Printing | win32print, ESC/POS raw commands, Pillow (PIL), qrcode |
| Frontend | Vanilla HTML/CSS/JavaScript (no framework) |
| Hardware — Camera | ESP32-CAM (AiThinker), Arduino/C++ firmware |
| Hardware — Printer | POS-58 thermal printer (58mm paper) |
| Hardware — NFC | USB MIFARE Classic 1K NFC reader (optional) |
| Security | HMAC-SHA256, ipaddress module, session-based RBAC |
| Testing | Python `unittest` (41 automated tests) |

---

## Core Modules Explained

### 1. `webapp_scanner.py` — Flask Application

The central server that ties all components together.

**Key responsibilities:**

- **`/kiosk`** — Serves the live kiosk registration page (`register2.html`)
- **`/register` (POST)** — Receives registration form data + live photo, writes to
  Firestore, triggers receipt printing, returns QR data for on-screen display
- **`/video_feed`** — MJPEG live stream of the ESP32-CAM feed for QR scanning loop
- **`/api/display`** — Kiosk polls this to get the latest popup state
  (green/amber/red) and whether to show a timeout event
- **`/api/latest_timeout`** — Returns the most recent checkout event data for
  the popup modal
- **`/api/printer_status`** — Returns live printer readiness from Windows spooler
- **`/api/kiosk_config`** — Returns runtime config (photo required toggle, etc.)
- **`/admin`** — Mobile admin dashboard (PIN-protected)
- **`/admin/login`** — Admin login with PIN
- **`/api/admin/dashboard_data`** — Live stats: total registered, inside count,
  timed-out count, full attendee list with photos
- **`/api/admin/manual_checkout` (POST)** — Admin can time out any attendee
  by name search without requiring a QR scan
- **`/api/admin/elevate` (POST)** — Promote current session to superadmin
- **`/api/admin/toggle_photo` (POST)** — Enable/disable live photo capture
  at registration (superadmin)
- **`/api/admin/toggle_printer` (POST)** — Master kill-switch for printing
  (superadmin)
- **`/api/admin/refresh_kiosk` (POST)** — Remotely reload the kiosk display
- **`/api/admin/clear_session` (POST)** — Clear the current kiosk session
- **`/api/admin/printer_diagnostics`** — Full printer diagnostic report
- **`/download`** — CSV export of all attendance records (admin only)
- **`/admin/photo_data/<record_id>`** — Serve captured photo for a given record
- **`/api/nfc_timeout`, `/api/nfc_status`, `/api/nfc_clear_pending`** —
  NFC card tap endpoints (disabled by default; see NFC section)

**Thread safety:**  
All reads and writes to the shared `attendance_data` list are protected by
`system_data_lock` (a `threading.RLock`). Firestore calls happen outside the lock
with a 5-second timeout to avoid blocking.

**QR scan pipeline (background thread):**  
Continuously fetches JPEG frames from the ESP32-CAM → decodes with pyzbar
(color + grayscale) → falls back to OpenCV `QRCodeDetector` → debounces for
3 empty frames → calls `process_attendee_timeout()` on match.

**Checkout logic (`process_attendee_timeout`):**  
- Checks in-memory `attendance_data` first, then falls back to Firestore lookup
- Returns one of four statuses: `success`, `already`, `not_found`, `invalid`
- Sets `latest_timeout_event` which the kiosk polls to show the correct popup
- Updates Firestore record with `time_out` and `status: 'TimedOut'`

---

### 2. `thermal_printer.py` — Printer Driver

Handles all thermal printer communication using raw ESC/POS byte commands via
the Windows print spooler (`win32print`).

**Key functions:**

- **`generate_logo_raster()`** — Opens `nu_logo.png`, handles transparency, scales
  proportionally, converts to 1-bit monochrome, encodes as ESC/POS `GS v 0`
  raster bytes centered on a 384-dot wide canvas (58mm paper)
- **`generate_qr_raster(data)`** — Generates a QR code image for the given data
  string, dynamically maximizes QR module size to fill ~340 of 384 printhead dots
  for reliable camera scanning. Converts to 1-bit raster bytes with bitwise
  inversion (`~b & 0xFF`) for correct thermal polarity
- **`print_attendance_receipt(...)`** — Assembles and sends the complete receipt:
  logo → header → name/ID/course/date → QR code → "SCAN TO TIME-OUT" label →
  developer footer → paper feed
- **`check_printer_ready()`** — Queries Windows spooler status flags (paper out,
  jam, door open, offline) and job queue for blocking errors. Returns
  `{"ready": bool, "reason": str}`
- **`get_printer_diagnostics()`** — Extended version of the above; returns full
  driver name, port, job list, and all status/attribute bit flags

---

### 3. `sketch_may9a.ino` — ESP32-CAM Firmware

Arduino/C++ firmware for the AiThinker ESP32-CAM board.

**What it does:**
- Connects to the local WiFi network on boot
- Initializes the OV2640 camera at 800×600 (SVGA) via the `esp32cam` library
- Starts an HTTP server on port 80 serving three JPEG endpoints:
  - `/cam-lo.jpg` — 320×240
  - `/cam-mid.jpg` — 640×480
  - `/cam-hi.jpg` — 800×600
- Each request: changes camera resolution → captures a JPEG frame → sends it
  over WiFi to the Flask server

**Key implementation notes:**
- `cfg.setPins(pins::AiThinker)` — correct pin mapping for AiThinker board
- `cfg.setBufferCount(1)` — single frame buffer to reduce PSRAM usage at hi-res
- Camera init is guarded: if `Camera.begin()` fails, the sketch halts with a
  clear error message instead of silently failing on every capture
- WiFi credentials and camera IP address are configured in the sketch before flashing

---

### 4. Admin & Security

**Role-based access (RBAC):**
- Two roles: `admin` and `super_admin`
- PINs are read from environment variables (`ADMIN_PIN`, `SUPERADMIN_PIN`)
- A startup warning is printed if either PIN is not set in the environment
- `admin_login_required` decorator protects all admin routes
- `superadmin_required` decorator protects destructive controls (printer kill,
  photo toggle, session clear)

**NFC security (optional, disabled by default):**
- Enabled only if `NFC_ENABLED=true` and `NFC_SECRET` (≥16 chars) are set in env
- Raw NFC card UIDs are **never logged or stored** — only HMAC-SHA256 hashes
- NFC routes are restricted to loopback addresses or token-authenticated requests
- `is_localhost_or_authorized()` unwraps IPv4-mapped IPv6 addresses
  (e.g., `::ffff:127.0.0.1`) using the `ipaddress` module

**CSV export security:**
- `_sanitize_csv_cell()` prefixes any cell starting with `=`, `+`, `-` (followed
  by text), `@`, tab (`\t`), or carriage return (`\r`) with a single quote to
  prevent spreadsheet formula injection
- The plain `-` marker (meaning "not yet timed out") is never modified

---

### 5. Kiosk UX Details

**`register2.html` — Registration Page:**
- Displays live camera feed from the ESP32-CAM via `/video_feed` MJPEG stream
- Polls `/api/printer_status` every 10 seconds; shows an amber/red warning banner
  if the printer is unavailable so attendees know to prepare their phone camera
- After successful registration:
  - If printer is ready: shows "Receipt Printed" confirmation
  - If printer is down: shows a **large on-screen QR code** with "PLEASE
    PHOTOGRAPH THIS QR CODE NOW FOR TIME-OUT" and a 12-second hands-free
    countdown that resets the page automatically — no touch required

**Popup system (kiosk scan feedback):**
- Kiosk polls `/api/display` every ~500ms
- On a scan event, displays a full-screen color-coded modal:
  - 🟢 **Green (👋 Wave)** — New time-out recorded successfully
  - 🟡 **Amber (⚠️ Warning)** — Already timed out; shows original exit time
  - 🔴 **Red (❌ Error)** — Unregistered or invalid QR
- Each color plays a distinct audio tone
- Modal auto-dismisses or can be closed manually

---

## Environment Variables (Required for Production)

| Variable | Purpose | Default if unset |
|---|---|---|
| `ADMIN_PIN` | Admin dashboard PIN | `1234` (prints warning) |
| `SUPERADMIN_PIN` | Superadmin elevation PIN | `9999` (prints warning) |
| `NFC_SECRET` | HMAC secret for NFC UID hashing (≥16 chars) | NFC disabled |
| `NFC_ENABLED` | Set to `true` to activate NFC routes | `false` |
| `NFC_SHARED_TOKEN` | Bearer token for remote NFC clients | None |

> **Never commit actual PIN or secret values to source control.**
> Set them in a `.env` file or system environment before running.

---

## Setup Requirements

### Python Dependencies
```
flask
flask-cors
opencv-python
pyzbar
firebase-admin
pywin32
qrcode[pil]
Pillow
numpy
```

### Hardware Requirements
- Windows PC (required for `win32print` thermal printing)
- POS-58 thermal printer installed as Windows printer named **"QR GENERATOR RECEIPT"**
- AiThinker ESP32-CAM on the same local network
- USB NFC reader (optional — MIFARE Classic 1K, if NFC is enabled)

### Arduino IDE Settings for ESP32-CAM
- Board: **AI Thinker ESP32-CAM**
- PSRAM: **Enabled**
- Baud Rate: **115200**

---

## Running the System

```
# One-click launch (Windows):
START_SYSTEM.bat

# Or manually:
python webapp_scanner.py
```

The server starts on `http://0.0.0.0:5000`.  
Open `http://localhost:5000/kiosk` on the kiosk display.  
Open `http://<server-ip>:5000/admin` on any phone or device for admin access.

---

## Running Tests

```
python -m unittest discover tests
```

**41 tests** covering:
- Registration and Firestore write flow
- QR timeout (green / amber / red popup logic)
- Manual checkout by name
- CSV export content and formula sanitization
- Admin and superadmin authentication
- Printer status handling
- NFC config, HMAC hashing, route protection, and concurrency

---

*This document is safe to share publicly. No credentials, keys, PINs, or WiFi
passwords are included. See `.gitignore` / exclude `serviceAccountKey.json` and
any `.env` files before sharing or publishing the repository.*

