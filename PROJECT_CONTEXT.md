# Electives : Qr Based Attendance Monitoring System
- Hardware: 11.6" non-touch display, POS-58 thermal printer ("QR GENERATOR RECEIPT"), USB NFC Reader (MIFARE Classic 1K), ESP32-CAM.
- Backend: Python Flask (`webapp_scanner.py`), Firestore database, `thermal_printer.py`.
- System Workflow: Streamlined single-mode attendance terminal for schools, offices, seminars, and events.
  1. Check-In / Registration: Attendee registers at the kiosk (Name, Dept/Org, ID, live photo capture).
  2. Slip Printing: POS-58 printer automatically prints Attendance Pass with attendee details and high-contrast centered raster QR code (`doc_ref.id`).
  3. Time-Out Departure: Attendee scans printed QR slip in front of ESP32-CAM. System logs departure in Firestore, updates local active log, and triggers real-time visual popup and audio chime on kiosk screen.
- Printing: Silent raw ESC/POS printing via `win32print` with raster QR generation (`qrcode`, `PIL`). Uses standard ESC/POS raster command `GS v 0` centered on 384 dots width (48 bytes) with bitwise inversion (`~b & 0xFF`) for proper 1-bit thermal printhead polarity.
- Scanner & Kiosk Status:
  - Enlarged QR code generation: dynamically scales `box_size` up to ~340 dots (319x319 dots for Firestore IDs / 40mm wide) so ESP32-CAM camera easily resolves modules.
  - Multi-stage QR decoding in `webapp_scanner.py`: `pyzbar` (color & grayscale) + OpenCV `QRCodeDetector` fallback.
  - Scanner debouncing: automatically resets after 3 empty frames (~1.5s) to allow rescanning.
  - Linked `doc_ref.id` in `webapp_scanner.py` (`register` route) directly to `print_attendance_receipt(..., qr_data=doc_ref.id)`.
  - Multi-status Kiosk Modal Indicator:
    - Green popup (👋): Successful new Time Out recorded.
    - Amber popup (⚠️): Already Timed Out (displays original checkout time).
    - Red popup (❌): Unregistered / Invalid QR code.
    - Includes distinct audio tones (success chime, warning double-tone, buzz) and manual dismiss button.
- Real-Time Printer Status & Non-Touch Kiosk Fallback:
  - `check_printer_ready()` in `thermal_printer.py` inspects Windows print spooler for paper out, paper jam, cover open, or offline states.
  - Route `GET /api/printer_status` returns `{"ready": true/false, "reason": "READY" | "OUT_OF_PAPER" | "OFFLINE"}`.
  - Pre-Registration Warning Banner in `register2.html`: Polled every 10s. If printer is unavailable, displays an amber/red warning instructing attendees to prepare their phone camera.
  - Post-Registration Non-Touch Fallback: If printer is out of paper/offline, displays high-contrast "PLEASE PHOTOGRAPH THIS QR CODE NOW FOR TIME-OUT" with on-screen scannable QR code and a hands-free 12-second countdown progress bar that resets automatically without requiring touch.
