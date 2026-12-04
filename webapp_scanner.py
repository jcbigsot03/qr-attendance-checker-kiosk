from thermal_printer import print_attendance_receipt, check_printer_ready, get_printer_diagnostics
from flask import Flask, render_template, render_template_string, send_file, request, redirect, url_for, jsonify, session, Response
from werkzeug.security import check_password_hash, generate_password_hash
import cv2
import numpy as np
import pyzbar.pyzbar as pyzbar
import urllib.request
import csv
import io
from datetime import datetime, timedelta
import threading
import time
import re
from functools import wraps
import os
import hmac
import hashlib
import ipaddress
import firebase_admin
from firebase_admin import credentials, firestore
from flask_cors import CORS

import sys
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

app = Flask(__name__)
# Session signing key: set FLASK_SECRET_KEY in the environment for sessions that survive restarts.
# If unset, a random key is generated at startup (admins must log in again after a restart).
app.secret_key = os.environ.get('FLASK_SECRET_KEY', '').strip() or os.urandom(32).hex()
CORS(app)

# --- FIREBASE INIT ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
cred_path = os.path.join(BASE_DIR, 'serviceAccountKey.json')

if not firebase_admin._apps:
    cred = credentials.Certificate(cred_path)
    firebase_admin.initialize_app(cred)

db = firestore.client()

# --- GLOBAL SYSTEM STATE ---
ESP32_CAM_URL = 'http://192.168.100.44/cam-hi.jpg'

latest_jpeg_frame = None
latest_frame_lock = threading.Lock()

# Mobile Admin Passcodes & Remote Controls
def _warn_if_default_pins():
    admin_env = os.environ.get('ADMIN_PIN')
    superadmin_env = os.environ.get('SUPERADMIN_PIN')
    if not admin_env or not admin_env.strip() or not superadmin_env or not superadmin_env.strip():
        print("⚠️ [SECURITY] ADMIN_PIN or SUPERADMIN_PIN not set in environment. Default PINs are in use.")
        return True
    return False

_warn_if_default_pins()

ADMIN_PIN = os.environ.get('ADMIN_PIN', '').strip() or '1234'
SUPERADMIN_PIN = os.environ.get('SUPERADMIN_PIN', '').strip() or '9999'

printer_master_enabled = True   # Superadmin master kill-switch
kiosk_photo_required = True     # Admin/Superadmin photo toggle
kiosk_reload_counter = 0        # Superadmin remote display reload signal

def get_effective_printer_status():
    if not printer_master_enabled:
        return {"ready": False, "reason": "DISABLED BY SUPERADMIN", "master_enabled": False}
    status = check_printer_ready()
    status["master_enabled"] = True
    return status

def get_placeholder_frame():
    img = np.zeros((240, 320, 3), dtype=np.uint8)
    img[:] = (30, 23, 15)  # Dark slate #0f172a in BGR
    cv2.putText(img, "ESP32-CAM STANDBY", (38, 105), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (56, 189, 248), 2)
    cv2.putText(img, "Connecting to camera...", (48, 135), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (148, 163, 184), 1)
    cv2.circle(img, (160, 120), 45, (56, 189, 248), 1)
    ret, buf = cv2.imencode('.jpg', img, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
    return buf.tobytes() if ret else b''

def generate_camera_stream():
    while True:
        with latest_frame_lock:
            frame_bytes = latest_jpeg_frame if latest_jpeg_frame is not None else get_placeholder_frame()
        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
        time.sleep(0.08)

attendance_data = []   
last_scan_message = "SYSTEM READY\nAwaiting Scan..."
latest_timeout_event = None  # Holds checkout event data for the kiosk popup

cooldown_tracker = {} 
total_scans = 0  
error_scans = 0  
system_data_lock = threading.RLock()

# --- NFC CONFIGURATION & SECURITY HELPERS ---
NFC_SECRET = os.environ.get('NFC_SECRET', '').strip()
NFC_SHARED_TOKEN = os.environ.get('NFC_SHARED_TOKEN', '').strip()
_nfc_env_enabled = os.environ.get('NFC_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes')

if _nfc_env_enabled:
    if not NFC_SECRET:
        print("⚠️ [NFC] NFC_SECRET is not configured. NFC functionality disabled.")
        NFC_ENABLED = False
    elif len(NFC_SECRET) < 16:
        print("⚠️ [NFC] NFC_SECRET must be at least 16 characters. NFC functionality disabled.")
        NFC_ENABLED = False
    else:
        NFC_ENABLED = True
else:
    NFC_ENABLED = False

# Global NFC registration & reader status
pending_registration_uid = None     # Holds hashed UID awaiting registration
pending_registration_time = 0.0     # Timestamp of card tap
nfc_reader_status = {"connected": False, "mode": "none", "reader_name": ""}

def hash_nfc_uid(raw_uid, secret=None):
    """
    Computes an HMAC-SHA256 hex digest for a raw NFC card UID.
    Normalizes the UID (uppercase, strips colons/spaces/hyphens).
    Never logs or exposes raw UIDs.
    """
    if raw_uid is None:
        return None
    clean_uid = str(raw_uid).strip().replace(":", "").replace(" ", "").replace("-", "").upper()
    if not clean_uid:
        return None

    active_secret = secret if secret is not None else NFC_SECRET
    if not active_secret or len(active_secret) < 16:
        raise ValueError("NFC_SECRET is not configured or shorter than 16 characters")

    return hmac.new(active_secret.encode('utf-8'), clean_uid.encode('utf-8'), hashlib.sha256).hexdigest()

def is_localhost_or_authorized(req=None):
    """
    Verifies that the request originates from a loopback address OR carries a valid shared token.
    - Loopback requests (127.0.0.1, ::1, ::ffff:127.0.0.1) are always allowed without a token.
    - Non-loopback requests must provide a valid token matching NFC_SHARED_TOKEN via:
        * 'X-NFC-Token' header, or
        * 'Authorization: Bearer <token>' header.
    - Strictly inspects req.remote_addr only (never trusts X-Forwarded-For).
    """
    if req is None:
        req = request

    # Check loopback address via ipaddress
    remote_ip = (req.remote_addr or '').strip()
    if remote_ip:
        try:
            ip_obj = ipaddress.ip_address(remote_ip)
            if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
                ip_obj = ip_obj.ipv4_mapped
            if ip_obj.is_loopback:
                return True
        except ValueError:
            pass

    # For non-loopback requests, require a valid token matching NFC_SHARED_TOKEN
    if not NFC_SHARED_TOKEN:
        return False

    provided_token = req.headers.get('X-NFC-Token', '').strip()
    if not provided_token:
        auth_header = req.headers.get('Authorization', '').strip()
        if auth_header.startswith('Bearer '):
            provided_token = auth_header[7:].strip()

    if provided_token and hmac.compare_digest(provided_token, NFC_SHARED_TOKEN):
        return True

    return False
# --- RBAC HELPERS (ADMIN PORTAL) ---
def admin_login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        role = session.get('admin_role')
        if not role:
            if request.path.startswith('/api/admin'):
                return jsonify({'success': False, 'error': 'Authentication required. Please log in.'}), 401
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated_function

def superadmin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        role = session.get('admin_role')
        if role != 'super_admin':
            return jsonify({'success': False, 'error': 'Superadmin privileges required. Elevation needed.'}), 403
        return f(*args, **kwargs)
    return decorated_function

def process_attendee_timeout(identifier=None, allow_name_match=False, is_manual=False, nfc_uid_hash=None):
    """
    Core attendee checkout handler for QR code scans, mobile admin manual checkout, and NFC card taps.
    Returns tuple: (status_str, matched_entry_or_None, error_msg_or_None)
    status_str can be: 'success', 'already', 'not_found', 'invalid'
    """
    global total_scans, error_scans, latest_timeout_event, last_scan_message
    now_str = datetime.now().strftime("%Y-%m-%d %I:%M:%S %p")

    is_nfc = bool(nfc_uid_hash)
    if is_nfc:
        target = str(nfc_uid_hash).strip()
    else:
        target = str(identifier).strip() if identifier is not None else ''

    if not target:
        return 'invalid', None, 'Attendee identifier is required'

    matched_entry = None
    record_id = None

    with system_data_lock:
        if is_nfc:
            # NFC lookup preference: most recent record with status 'Inside'
            # Falls back to most recent matching record (for amber already-timed-out popup)
            inside_candidate = None
            fallback_candidate = None
            for entry in reversed(attendance_data):
                if entry.get('nfc_uid_hash') == target or entry.get('nfc_uid') == target:
                    if fallback_candidate is None:
                        fallback_candidate = entry
                    if entry.get('status') == 'Inside' or entry.get('time_out') == '-':
                        inside_candidate = entry
                        break
            matched_entry = inside_candidate or fallback_candidate
            if matched_entry:
                record_id = matched_entry.get('record_id')
        else:
            # Existing QR and manual checkout behavior (strictly preserved)
            for entry in attendance_data:
                if (entry.get('record_id') == target or 
                    entry.get('raw_data') == target or 
                    entry.get('user_id') == target or 
                    (allow_name_match and entry.get('name', '').strip().lower() == target.lower())):
                    matched_entry = entry
                    record_id = entry.get('record_id')
                    break

    # Firestore lookup outside lock if not found in memory
    if is_nfc:
        if not matched_entry:
            try:
                query = db.collection('attendees').where('nfc_uid_hash', '==', target)
                docs = list(query.get(timeout=5.0))
                if not docs:
                    query_legacy = db.collection('attendees').where('nfc_uid', '==', target)
                    docs = list(query_legacy.get(timeout=5.0))

                if docs:
                    chosen_doc = None
                    for d in reversed(docs):
                        d_data = d.to_dict()
                        if d_data.get('status') == 'Inside' or d_data.get('time_out') == '-':
                            chosen_doc = (d, d_data)
                            break
                    if not chosen_doc:
                        chosen_doc = (docs[-1], docs[-1].to_dict())

                    d_ref, att = chosen_doc
                    full_name = f"{att.get('first_name', '')} {att.get('last_name', '')}".strip()
                    candidate = {
                        'record_id': d_ref.id,
                        'name': full_name,
                        'org': att.get('org', '-'),
                        'user_id': att.get('student_id', '-'),
                        'email': att.get('email', '-'),
                        'time_in': att.get('time_in', '-'),
                        'time_out': att.get('time_out', '-'),
                        'status': att.get('status', 'Inside'),
                        'nfc_uid_hash': target,
                        'raw_data': d_ref.id
                    }
                    with system_data_lock:
                        for entry in reversed(attendance_data):
                            if entry.get('record_id') == d_ref.id:
                                matched_entry = entry
                                record_id = entry.get('record_id')
                                break
                        if not matched_entry:
                            attendance_data.append(candidate)
                            matched_entry = candidate
                            record_id = d_ref.id
            except Exception as firestore_err:
                print(f"Firestore NFC lookup error: {firestore_err}")
    else:
        allow_fs_lookup = not matched_entry and (is_manual or (not target.startswith("AUTH:") and "|" not in target and ";" not in target))
        if allow_fs_lookup:
            try:
                doc = db.collection('attendees').document(target).get(timeout=5.0)
                if doc.exists:
                    attendee = doc.to_dict()
                    full_name = f"{attendee.get('first_name', '')} {attendee.get('last_name', '')}".strip()
                    candidate = {
                        'record_id': doc.id,
                        'name': full_name,
                        'org': attendee.get('org', '-'),
                        'user_id': attendee.get('student_id', '-'),
                        'email': attendee.get('email', '-'),
                        'time_in': attendee.get('time_in', '-'),
                        'time_out': attendee.get('time_out', '-'),
                        'status': attendee.get('status', 'Inside'),
                        'raw_data': doc.id
                    }
                    with system_data_lock:
                        for entry in attendance_data:
                            if entry.get('record_id') == doc.id:
                                matched_entry = entry
                                record_id = entry.get('record_id')
                                break
                        if not matched_entry:
                            attendance_data.append(candidate)
                            matched_entry = candidate
                            record_id = doc.id
            except Exception as firestore_err:
                print(f"Firestore lookup error: {firestore_err}")

    rec_id_to_update = None
    with system_data_lock:
        if not matched_entry:
            if not is_manual:
                error_scans += 1
                if is_nfc:
                    latest_timeout_event = {
                        'status': 'not_found',
                        'name': 'Unregistered Card',
                        'time_out': now_str,
                        'id': 'NFC-UNLINKED'
                    }
                    print("❌ [NFC NOT FOUND] Card not registered")
                else:
                    latest_timeout_event = {
                        'status': 'not_found',
                        'name': 'Unregistered Code',
                        'time_out': now_str,
                        'id': target[:16]
                    }
                    print(f"❌ [NOT FOUND] QR Ticket not registered: {target}")
            return 'not_found', None, ('Card not registered' if is_nfc else f'Attendee "{target}" not found')

        if is_manual:
            is_already = (matched_entry.get('status') == 'Timed Out')
        else:
            is_already = not (matched_entry.get('status') == 'Inside' or matched_entry.get('time_out') == '-')

        if is_already:
            if not is_manual:
                error_scans += 1
                latest_timeout_event = {
                    'status': 'already',
                    'name': matched_entry['name'],
                    'time_out': matched_entry.get('time_out', now_str),
                    'id': matched_entry.get('user_id', '-')
                }
                if is_nfc:
                    print(f"⚠️ [NFC ALREADY TIMED OUT] {matched_entry['name']}")
                else:
                    print(f"⚠️ [ALREADY TIMED OUT] {matched_entry['name']}")
            return 'already', matched_entry, f'{matched_entry["name"]} has already timed out at {matched_entry.get("time_out", "-")}'

        matched_entry['time_out'] = now_str
        matched_entry['status'] = 'Timed Out'
        total_scans += 1
        latest_timeout_event = {
            'status': 'success',
            'name': matched_entry['name'],
            'time_out': now_str,
            'id': matched_entry.get('user_id', '-')
        }
        if not is_manual:
            last_scan_message = f"GOODBYE\n{matched_entry['name'][:15]}"

        rec_id_to_update = record_id or matched_entry.get('record_id')

    if rec_id_to_update:
        try:
            db.collection('attendees').document(rec_id_to_update).update({
                'time_out': now_str,
                'status': 'Timed Out'
            }, timeout=5.0)
        except Exception as upd_err:
            if is_manual:
                print(f"Manual checkout firestore update error: {upd_err}")
            elif is_nfc:
                print(f"NFC checkout firestore update error: {upd_err}")
            else:
                print(f"Firestore update error: {upd_err}")

    if is_manual:
        admin_name = 'Admin'
        try:
            admin_name = session.get('admin_name', 'Admin')
        except Exception:
            pass
        print(f"👋 [MANUAL TIMED OUT] {matched_entry['name']} by {admin_name}")
    elif is_nfc:
        print(f"👋 [NFC TIMED OUT] {matched_entry['name']} at {now_str}")
    else:
        print(f"👋 [TIMED OUT] {matched_entry['name']} at {now_str}")

    return 'success', matched_entry, None

def qr_scanner():
    global attendance_data, cooldown_tracker, last_scan_message, total_scans, error_scans, latest_timeout_event
    prev = ""
    no_detection_count = 0
    qr_detector = cv2.QRCodeDetector()

    while True:
        try:
            img_resp = urllib.request.urlopen(ESP32_CAM_URL, timeout=3)
            imgnp = np.array(bytearray(img_resp.read()), dtype=np.uint8)
            frame = cv2.imdecode(imgnp, -1)
            
            decodedObjects = []
            if frame is not None:
                display_frame = frame.copy()
                decodedObjects = pyzbar.decode(frame)
                if not decodedObjects:
                    # Grayscale fallback for pyzbar
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    decodedObjects = pyzbar.decode(gray)

                if not decodedObjects:
                    # OpenCV QRCodeDetector fallback
                    val, points, _ = qr_detector.detectAndDecode(frame)
                    if val and len(val.strip()) >= 4:
                        class PyzbarCompat:
                            def __init__(self, s, pts=None):
                                self.data = s.strip().encode('utf-8')
                                self.points = pts
                        decodedObjects = [PyzbarCompat(val, points)]

                # Visual feedback overlay: green scanning crosshair / bounding box
                for obj in decodedObjects:
                    try:
                        if hasattr(obj, 'polygon') and obj.polygon:
                            pts = np.array(obj.polygon, np.int32).reshape((-1, 1, 2))
                            cv2.polylines(display_frame, [pts], True, (0, 255, 0), 3)
                        elif hasattr(obj, 'rect') and obj.rect:
                            (rx, ry, rw, rh) = obj.rect
                            cv2.rectangle(display_frame, (rx, ry), (rx + rw, ry + rh), (0, 255, 0), 3)
                        elif hasattr(obj, 'points') and obj.points is not None:
                            pts = np.array(obj.points, np.int32).reshape((-1, 1, 2))
                            cv2.polylines(display_frame, [pts], True, (0, 255, 0), 3)
                    except Exception:
                        pass

                ret, jpeg_buf = cv2.imencode('.jpg', display_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                if ret:
                    with latest_frame_lock:
                        latest_jpeg_frame = jpeg_buf.tobytes()

            if not decodedObjects:
                no_detection_count += 1
                if no_detection_count >= 3:
                    prev = ""  # Reset debouncer so paper can be scanned again after pulling away
            else:
                no_detection_count = 0

            for obj in decodedObjects:
                qr_data = obj.data.decode('utf-8').strip()
                if prev != qr_data and len(qr_data) >= 4:
                    print(f"📷 [ESP32-CAM] Scanned QR payload: '{qr_data}'")
                    process_attendee_timeout(qr_data, allow_name_match=False, is_manual=False)
                    prev = qr_data
                    
        except Exception:
            pass 
        time.sleep(0.5)

# --- ROOT REDIRECT ---
@app.route('/')
def index():
    return redirect(url_for('admin_dashboard'))

@app.route('/kiosk')
def kiosk():
    kiosk_path = os.path.join(BASE_DIR, 'register2.html')
    with open(kiosk_path, 'r', encoding='utf-8') as f:
        return f.read()

@app.route('/register', methods=['POST'])
def register():
    global attendance_data, total_scans
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'Empty payload'}), 400

        now_str = datetime.now().strftime("%Y-%m-%d %I:%M:%S %p")
        
        first_name = data.get('first_name', '').strip().upper()
        last_name = data.get('last_name', '').strip().upper()
        full_name = f"{first_name} {last_name}".strip()
        org = data.get('org', '').strip()
        student_id = data.get('student_id', '').strip()
        email = data.get('email', '').strip()
        photo_b64 = data.get('photo_b64', '')

        # 1. Save to Firestore
        doc_ref = db.collection('attendees').document()
        doc_ref.set({
            'last_name': last_name,
            'first_name': first_name,
            'mi': data.get('mi', '').strip().upper(),
            'student_id': student_id,
            'org': org,
            'email': email,
            'photo_b64': photo_b64,
            'time_in': now_str,
            'time_out': '-',
            'status': 'Inside',
            'created_at': firestore.SERVER_TIMESTAMP
        })

        # 2. Add to local active log
        attendance_data.append({
            'record_id': doc_ref.id,
            'name': full_name,
            'org': org,
            'user_id': student_id,
            'email': email,
            'time_in': now_str,
            'time_out': '-',
            'status': 'Inside',
            'raw_data': doc_ref.id
        })

        # 3. Check printer status and trigger print only if ready
        status_info = get_effective_printer_status()
        printer_ready = status_info.get('ready', False)
        printer_reason = status_info.get('reason', 'READY')

        if printer_ready:
            threading.Thread(
                target=print_attendance_receipt,
                kwargs={
                    "student_name": full_name,
                    "student_id": student_id,
                    "program": org or "BSCpE",
                    "event_title": "CAMPUS ATTENDANCE PASS",
                    "qr_data": doc_ref.id,
                },
                daemon=True
            ).start()
        else:
            print(f"[PRINTER NOTICE] Skipping print for {full_name}: Printer {printer_reason}")

        total_scans += 1
        print(f"📥 [TIMED IN - REGISTRATION] {full_name} ({student_id}) at {now_str}")

        return jsonify({
            'success': True,
            'record_id': doc_ref.id,
            'printer_ready': printer_ready,
            'printer_reason': printer_reason
        })
    except Exception as e:
        print(f"Registration error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/photo_data/<record_id>')
def photo_data(record_id):
    if 'admin_role' not in session:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401
    try:
        doc = db.collection('attendees').document(record_id).get()
        if not doc.exists:
            return jsonify({'success': False, 'error': 'Not found'}), 404
        user_info = doc.to_dict()
        return jsonify({
            'success': True,
            'first_name': user_info.get('first_name'),
            'last_name': user_info.get('last_name'),
            'student_id': user_info.get('student_id'),
            'photo_b64': user_info.get('photo_b64')
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

def _sanitize_csv_cell(val):
    if val is None:
        return ''
    s = str(val)
    if s == '-':
        return s
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return f"'{s}"
    return s

@app.route('/download')
@admin_login_required
def download_csv():
    output = io.StringIO()
    fieldnames = ['time_in', 'time_out', 'status', 'name', 'org', 'user_id', 'email']
    writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction='ignore')
    writer.writeheader()

    with system_data_lock:
        data_copy = list(attendance_data)

    for row in data_copy:
        sanitized_row = {k: _sanitize_csv_cell(row.get(k, '')) for k in fieldnames}
        writer.writerow(sanitized_row)
            
    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8')),
        mimetype='text/csv',
        as_attachment=True,
        download_name=f'attendance_log_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
    )

# --- HARDWARE & POLLING APIS ---
@app.route('/video_feed')
def video_feed():
    return Response(generate_camera_stream(), mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/api/display')
def api_display():
    return last_scan_message

@app.route('/api/latest_timeout')
def api_latest_timeout():
    global latest_timeout_event
    data = latest_timeout_event
    latest_timeout_event = None  # Consume once so the modal doesn't re-trigger continuously
    return jsonify({'event': data})

@app.route('/api/printer_status')
def api_printer_status():
    status_info = get_effective_printer_status()
    return jsonify(status_info)

@app.route('/api/kiosk_config')
def api_kiosk_config():
    printer_st = get_effective_printer_status()
    return jsonify({
        'printer_ready': printer_st.get('ready', False),
        'printer_reason': printer_st.get('reason', 'UNKNOWN'),
        'photo_required': kiosk_photo_required,
        'reload_counter': kiosk_reload_counter,
        'master_enabled': printer_master_enabled
    })


# --- MOBILE ADMIN TOUCH DASHBOARD & RBAC ---
@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'GET':
        if session.get('admin_role'):
            return redirect(url_for('admin_dashboard'))
        return render_template('admin_login.html')

    data = request.get_json(silent=True) or {}
    pin = str(data.get('pin') or request.form.get('pin', '')).strip()

    if pin == SUPERADMIN_PIN:
        session['admin_role'] = 'super_admin'
        session['admin_name'] = 'Superadmin'
        if request.is_json:
            return jsonify({'success': True, 'role': 'super_admin', 'redirect': '/admin'})
        return redirect(url_for('admin_dashboard'))
    elif pin == ADMIN_PIN:
        session['admin_role'] = 'admin'
        session['admin_name'] = 'Admin Staff'
        if request.is_json:
            return jsonify({'success': True, 'role': 'admin', 'redirect': '/admin'})
        return redirect(url_for('admin_dashboard'))
    else:
        if request.is_json:
            return jsonify({'success': False, 'error': 'Invalid PIN passcode'}), 401
        return render_template('admin_login.html', error='Invalid PIN passcode')

@app.route('/admin/logout')
def admin_logout():
    session.pop('admin_role', None)
    session.pop('admin_name', None)
    return redirect(url_for('admin_login'))

@app.route('/admin')
@admin_login_required
def admin_dashboard():
    return render_template(
        'admin_mobile.html',
        user_role=session.get('admin_role', 'admin'),
        user_name=session.get('admin_name', 'Admin Staff'),
        photo_required=kiosk_photo_required,
        printer_master_enabled=printer_master_enabled
    )

@app.route('/api/admin/elevate', methods=['POST'])
@admin_login_required
def admin_elevate():
    data = request.get_json() or {}
    pin = str(data.get('pin', '')).strip()
    if pin == SUPERADMIN_PIN:
        session['admin_role'] = 'super_admin'
        session['admin_name'] = 'Superadmin'
        print(f"🛡️ [RBAC] Session elevated to Superadmin role")
        return jsonify({'success': True, 'role': 'super_admin'})
    return jsonify({'success': False, 'error': 'Incorrect Superadmin passkey'}), 403

@app.route('/api/admin/dashboard_data')
@admin_login_required
def admin_dashboard_data():
    total_reg = len(attendance_data)
    active_inside = sum(1 for a in attendance_data if a.get('status') == 'Inside')
    timed_out = sum(1 for a in attendance_data if a.get('status') == 'Timed Out')
    printer_st = get_effective_printer_status()

    return jsonify({
        'success': True,
        'role': session.get('admin_role', 'admin'),
        'stats': {
            'total_registrations': total_reg,
            'active_inside': active_inside,
            'completed_departures': timed_out,
            'printer_ready': printer_st.get('ready', False),
            'printer_reason': printer_st.get('reason', 'UNKNOWN')
        },
        'config': {
            'photo_required': kiosk_photo_required,
            'printer_master_enabled': printer_master_enabled,
            'reload_counter': kiosk_reload_counter
        },
        'attendees': list(reversed(attendance_data))
    })

@app.route('/api/admin/manual_checkout', methods=['POST'])
@admin_login_required
def admin_manual_checkout():
    data = request.get_json() or {}
    target = str(data.get('target', '')).strip()
    if not target:
        return jsonify({'success': False, 'error': 'Attendee identifier is required'}), 400

    status, matched_entry, err_msg = process_attendee_timeout(target, allow_name_match=True, is_manual=True)
    if status == 'not_found':
        return jsonify({'success': False, 'error': err_msg}), 404
    if status == 'already':
        return jsonify({'success': False, 'error': err_msg}), 400
    if status != 'success':
        return jsonify({'success': False, 'error': err_msg or 'Checkout failed'}), 400

    return jsonify({
        'success': True,
        'message': f"Successfully timed out {matched_entry['name']}",
        'attendee': matched_entry
    })

@app.route('/api/admin/toggle_photo', methods=['POST'])
@admin_login_required
def admin_toggle_photo():
    global kiosk_photo_required
    data = request.get_json() or {}
    if 'enabled' in data:
        kiosk_photo_required = bool(data['enabled'])
    else:
        kiosk_photo_required = not kiosk_photo_required
    print(f"📸 [CONFIG] Photo capture required: {kiosk_photo_required}")
    return jsonify({'success': True, 'photo_required': kiosk_photo_required})

@app.route('/api/admin/toggle_printer', methods=['POST'])
@admin_login_required
@superadmin_required
def admin_toggle_printer():
    global printer_master_enabled
    data = request.get_json() or {}
    if 'enabled' in data:
        printer_master_enabled = bool(data['enabled'])
    else:
        printer_master_enabled = not printer_master_enabled
    print(f"🖨️ [CONFIG] Printer master switch: {printer_master_enabled}")
    return jsonify({'success': True, 'printer_master_enabled': printer_master_enabled})

@app.route('/api/admin/refresh_kiosk', methods=['POST'])
@admin_login_required
@superadmin_required
def admin_refresh_kiosk():
    global kiosk_reload_counter
    kiosk_reload_counter += 1
    print(f"🔄 [CONFIG] Remote kiosk refresh requested. Reload counter: {kiosk_reload_counter}")
    return jsonify({'success': True, 'reload_counter': kiosk_reload_counter})

@app.route('/api/admin/clear_session', methods=['POST'])
@admin_login_required
@superadmin_required
def admin_clear_session():
    global attendance_data, total_scans, error_scans, cooldown_tracker
    attendance_data = []
    cooldown_tracker.clear()
    total_scans = 0
    error_scans = 0
    print(f"⚠️ [SYSTEM] Session attendance records cleared by Superadmin")
    return jsonify({'success': True, 'message': 'Active session records cleared'})

@app.route('/api/admin/printer_diagnostics')
@admin_login_required
@superadmin_required
def admin_printer_diagnostics():
    diag = get_printer_diagnostics()
    diag['master_enabled'] = printer_master_enabled
    return jsonify(diag)

# --- NFC API ROUTES ---
@app.route('/api/nfc_timeout', methods=['POST'])
def api_nfc_timeout():
    if not is_localhost_or_authorized():
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    if not NFC_ENABLED:
        return jsonify({'success': False, 'error': 'NFC functionality is disabled'}), 404

    data = request.get_json(silent=True) or {}
    raw_uid = data.get('raw_uid') or data.get('uid')
    if not isinstance(raw_uid, str):
        return jsonify({'success': False, 'error': 'Invalid card UID format'}), 400

    raw_uid = raw_uid.strip()
    if len(raw_uid) < 4 or len(raw_uid) > 64:
        return jsonify({'success': False, 'error': 'Invalid card UID length'}), 400

    try:
        hashed_uid = hash_nfc_uid(raw_uid)
    except ValueError:
        return jsonify({'success': False, 'error': 'NFC security configuration error'}), 500

    if not hashed_uid:
        return jsonify({'success': False, 'error': 'Invalid card UID'}), 400

    status, matched_entry, err_msg = process_attendee_timeout(nfc_uid_hash=hashed_uid)

    if status == 'not_found':
        return jsonify({'success': False, 'status': 'not_found', 'error': 'Card not registered'}), 404
    elif status == 'already':
        return jsonify({
            'success': False,
            'status': 'already',
            'error': err_msg,
            'attendee_name': matched_entry.get('name') if matched_entry else None
        }), 400
    elif status == 'success':
        return jsonify({
            'success': True,
            'status': 'success',
            'message': f"Timed out {matched_entry['name']}",
            'attendee_name': matched_entry['name']
        }), 200
    else:
        return jsonify({'success': False, 'error': err_msg or 'Checkout failed'}), 400

@app.route('/api/nfc_status', methods=['GET'])
def api_nfc_status():
    if not is_localhost_or_authorized():
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    if not NFC_ENABLED:
        return jsonify({'success': False, 'error': 'NFC functionality is disabled'}), 404

    now_ts = time.time()
    with system_data_lock:
        global pending_registration_uid, pending_registration_time
        if pending_registration_uid and (now_ts - pending_registration_time > 15.0):
            pending_registration_uid = None
            pending_registration_time = 0.0

        card_pending = bool(pending_registration_uid)
        reader_info = dict(nfc_reader_status)

    return jsonify({
        'success': True,
        'nfc_enabled': True,
        'card_pending': card_pending,
        'reader': reader_info
    })

@app.route('/api/nfc_clear_pending', methods=['POST'])
def api_nfc_clear_pending():
    if not is_localhost_or_authorized():
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    if not NFC_ENABLED:
        return jsonify({'success': False, 'error': 'NFC functionality is disabled'}), 404

    with system_data_lock:
        global pending_registration_uid, pending_registration_time
        pending_registration_uid = None
        pending_registration_time = 0.0

    return jsonify({'success': True, 'message': 'Pending NFC card cleared'})


if __name__ == '__main__':
    scanner_thread = threading.Thread(target=qr_scanner, daemon=True)
    scanner_thread.start()
    
    print("----------------------------------------")
    print("QR-Based Attendance Checker System Active")
    print("Electives Project - Backend Initialized")
    print("Admin Dashboard: http://localhost:5000/admin")
    print("----------------------------------------")
    app.run(host='0.0.0.0', port=5000, debug=False)