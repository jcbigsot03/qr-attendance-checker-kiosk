# QR Based Attendance Monitoring System

A self-service attendance kiosk for schools, offices, seminars and events.
Attendees register at the kiosk, get a printed QR attendance slip, and scan it
at exit to log their time-out. Built as an Elective 2 / Elective 3 capstone project at NU Fairview.

## Features

- **Self-service registration** - name, department/organization, ID and live photo capture
- **Automatic slip printing** - POS-58 thermal printer with a large, camera-friendly QR code (ESC/POS)
- **QR time-out scanning** - ESP32-CAM streams frames; the server decodes with pyzbar and an OpenCV fallback
- **Color-coded kiosk popups with audio** - green (timed out), amber (already timed out), red (unregistered)
- **Printer-down fallback** - on-screen QR to photograph, with a hands-free countdown
- **Mobile admin dashboard** - live stats, manual checkout, photo viewer, remote controls
- **Admin and Superadmin roles** - PIN login with role-based access
- **CSV export** - with spreadsheet formula-injection protection
- **Cloud database** - Google Firestore
- **Optional NFC time-out** - disabled by default; card UIDs are stored only as HMAC-SHA256 hashes
- **Automated tests** - `python -m unittest discover tests`

## Tech Stack

Python, Flask, Firebase Firestore, OpenCV, pyzbar, qrcode, Pillow, pywin32,
ESP32-CAM (Arduino/C++), vanilla HTML/CSS/JavaScript.

## Hardware

- Windows PC (thermal printing uses `win32print`)
- POS-58 thermal printer installed in Windows as **"QR GENERATOR RECEIPT"**
- AiThinker ESP32-CAM on the same local network
- Optional: USB NFC reader (MIFARE Classic 1K)

## Setup

### 1. Python dependencies

```
pip install flask flask-cors opencv-python pyzbar firebase-admin pywin32 "qrcode[pil]" Pillow numpy
```

### 2. Firebase

1. Create a Firebase project with Firestore enabled.
2. In Project Settings -> Service accounts, generate a private key.
3. Save it as `serviceAccountKey.json` in the project root.

> **Never commit this file.** It is listed in `.gitignore`.

### 3. Environment variables

| Variable | Purpose |
|---|---|
| `ADMIN_PIN` | Admin dashboard PIN |
| `SUPERADMIN_PIN` | Superadmin PIN |
| `FLASK_SECRET_KEY` | Session signing key (random per start if unset) |
| `NFC_ENABLED` | `true` to enable the NFC routes (default off) |
| `NFC_SECRET` | HMAC secret for NFC UIDs, at least 16 characters |
| `NFC_SHARED_TOKEN` | Token for non-local NFC clients |

If the PINs are not set, the app prints a warning and falls back to default
PINs. Set your own before real use.

### 4. ESP32-CAM

1. Copy `sketch_may9a/secrets.example.h` to `sketch_may9a/secrets.h` and enter your WiFi details.
2. In Arduino IDE choose Board **AI Thinker ESP32-CAM** and set PSRAM to **Enabled**.
3. Flash the sketch and note the IP shown in the Serial Monitor (115200 baud).
4. Set `ESP32_CAM_URL` in `webapp_scanner.py` to that address.

### 5. Run

```
python webapp_scanner.py
```

or double-click `START_SYSTEM.bat`.

- Kiosk: http://127.0.0.1:5000/kiosk
- Admin: http://127.0.0.1:5000/admin

## Project Structure

| Path | Purpose |
|---|---|
| `webapp_scanner.py` | Flask app: routes, QR scan loop, admin API, NFC |
| `thermal_printer.py` | ESC/POS printing and printer status |
| `register2.html` | Kiosk registration page |
| `templates/` | Admin login and dashboard pages |
| `sketch_may9a/` | ESP32-CAM firmware |
| `tests/` | Unit tests |
| `PROJECT_SUMMARY.md` | Detailed technical overview |

## Security Notes

- Secrets (Firebase key, WiFi credentials, PINs) are never stored in the repository.
- Run the kiosk on a trusted network. The server listens on all interfaces (`0.0.0.0`).

## Team

Developed by **ELECTIVESPOGI** - Bigsot, Sarmiento, Culla, Cabatic, Bismonte.

## License

MIT - see [LICENSE](LICENSE).
