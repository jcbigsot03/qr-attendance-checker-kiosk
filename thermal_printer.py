import os
import datetime
import win32print
import qrcode
from PIL import Image

PRINTER_NAME = "QR GENERATOR RECEIPT"


def generate_logo_raster(
    logo_path=None,
    target_width: int = 384,
    max_desired_width: int = 340,
) -> bytes:
    """Reads nu_logo.png, handles transparency, scales proportionally to fit POS-58
    (384 dots printhead width), centers it horizontally, and converts to pure 1-bit monochrome
    ESC/POS GS v 0 raster byte sequence.
    """
    if logo_path is None:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        candidates = [
            os.path.join(base_dir, "static", "nu_logo.png"),
            os.path.join(base_dir, "nu_logo.png"),
            "static/nu_logo.png",
            "nu_logo.png",
        ]
        for c in candidates:
            if os.path.exists(c):
                logo_path = c
                break

    if not logo_path or not os.path.exists(logo_path):
        print(f"[PRINTER LOGO] Warning: Logo not found at {logo_path}")
        return b""

    try:
        img = Image.open(logo_path)

        # Handle alpha channel / transparency by compositing onto a pure white canvas
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode != "RGBA":
                img = img.convert("RGBA")
            bg.paste(img, mask=img.split()[3])
            img = bg

        # Proportionally scale to max_desired_width
        scale = min(max_desired_width / img.width, 1.0)
        new_w = max(1, int(img.width * scale))
        new_h = max(1, int(img.height * scale))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

        # High-contrast 1-bit monochrome thresholding
        img_gray = img.convert("L")
        img_mono = img_gray.point(lambda p: 255 if p > 195 else 0, mode="1")

        # Center on target_width canvas (384 dots)
        canvas = Image.new("1", (target_width, new_h), 1)  # 1 = White canvas
        x_offset = max(0, (target_width - new_w) // 2)
        canvas.paste(img_mono, (x_offset, 0))

        # Convert to ESC/POS raster format (1 = black dot, 0 = white)
        raw_bytes = canvas.tobytes()
        raster_bytes = bytes(~b & 0xFF for b in raw_bytes)

        width_bytes = target_width // 8
        xL = width_bytes % 256
        xH = width_bytes // 256
        yL = new_h % 256
        yH = new_h // 256

        # GS v 0 m xL xH yL yH d1...dk
        header = b"\x1d\x76\x30\x00" + bytes([xL, xH, yL, yH])
        return header + raster_bytes
    except Exception as e:
        print(f"[PRINTER LOGO ERROR] {e}")
        return b""


def generate_qr_raster(
    data: str,
    target_width: int = 384,
    box_size: int = None,
    border: int = 2,
) -> bytes:
    """Generates an ESC/POS GS v 0 raster bit-image byte sequence

    for a given data string, horizontally centered on target_width (384 dots for POS-58).
    If box_size is None, dynamically calculates the largest box_size (up to ~340 dots wide)
    so the QR code is prominently sized for fast, reliable scanning by cameras.
    """
    if not data:
        return b""

    # Dynamically select box_size to maximize QR size for camera scanning
    if box_size is None:
        temp_qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=1,
            border=border,
        )
        temp_qr.add_data(data)
        temp_qr.make(fit=True)
        modules = temp_qr.modules_count + (2 * border)
        max_desired_width = 340  # Leaves comfortable ~22-30 dots margin on POS-58
        box_size = max(4, max_desired_width // modules)

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(data)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("1")

    # If QR code width exceeds target_width, resize to fit
    if qr_img.width > target_width:
        qr_img = qr_img.resize((target_width, target_width))

    height = qr_img.height
    canvas = Image.new("1", (target_width, height), 1)  # 1 = White canvas
    x_offset = max(0, (target_width - qr_img.width) // 2)
    canvas.paste(qr_img, (x_offset, 0))

    # Convert to ESC/POS raster format (1 = print black dot, 0 = white)
    raw_bytes = canvas.tobytes()
    raster_bytes = bytes(~b & 0xFF for b in raw_bytes)

    width_bytes = target_width // 8
    xL = width_bytes % 256
    xH = width_bytes // 256
    yL = height % 256
    yH = height // 256

    # GS v 0 m xL xH yL yH d1...dk
    header = b"\x1d\x76\x30\x00" + bytes([xL, xH, yL, yH])
    return header + raster_bytes


def print_attendance_receipt(
    student_name,
    student_id,
    program="BSCpE",
    event_title="ELECTIVE 3 CAPSTONE ATTENDANCE",
    qr_data=None,
    box_size=None,
    printer_name=PRINTER_NAME,
):
    """Prints a formatted attendance slip directly to the POS-58 printer

    with attendee details and an optional scannable raster QR code.
    """
    # ESC/POS byte commands
    ESC = b"\x1b"
    GS = b"\x1d"

    INIT = ESC + b"@"  # Reset/initialize printer
    ALIGN_CENTER = ESC + b"a\x01"  # Center align
    ALIGN_LEFT = ESC + b"a\x00"  # Left align
    BOLD_ON = ESC + b"E\x01"  # Bold text on
    BOLD_OFF = ESC + b"E\x00"  # Bold text off
    DOUBLE_HEIGHT = ESC + b"!\x10"  # Double height font
    NORMAL_TEXT = ESC + b"!\x00"  # Normal font
    FEED_TEAR = b"\n\n\n\n\n"  # Feed lines past the manual tear bar

    timestamp = datetime.datetime.now().strftime("%b %d, %Y  %I:%M %p")

    # Construct receipt layout (max 32 characters per line for 58mm paper)
    receipt_parts = [
        INIT,
        ALIGN_CENTER,
    ]

    # 1. NU Fairview Raster Logo at top of receipt
    logo_raster = generate_logo_raster()
    if logo_raster:
        receipt_parts.extend([
            logo_raster,
            b"\n",
        ])

    receipt_parts.extend([
        BOLD_ON,
        DOUBLE_HEIGHT,
        b"NATIONAL UNIVERSITY\n",
        NORMAL_TEXT,
        "NU FAIRVIEW — ELECTIVE 3\n".encode("utf-8"),
        event_title.encode("utf-8") + b"\n",
        BOLD_OFF,
        b"--------------------------------\n",
        ALIGN_LEFT,
        f"NAME   : {student_name}\n".encode("utf-8"),
        f"ID NO  : {student_id}\n".encode("utf-8"),
        f"COURSE : {program}\n".encode("utf-8"),
        f"DATE   : {timestamp}\n".encode("utf-8"),
        b"--------------------------------\n",
        ALIGN_CENTER,
        BOLD_ON,
        b"STATUS: VERIFIED ENTRY\n",
        BOLD_OFF,
    ])

    if qr_data:
        qr_raster = generate_qr_raster(
            str(qr_data), target_width=384, box_size=box_size, border=2
        )
        receipt_parts.extend([
            b"--------------------------------\n",
            qr_raster,
            b"\n",
            ALIGN_CENTER,
            BOLD_ON,
            b"SCAN TO TIME-OUT\n",
            BOLD_OFF,
            f"REF: {qr_data}\n".encode("utf-8"),
            b"--------------------------------\n",
        ])
    else:
        receipt_parts.append(b"--------------------------------\n")

    # Group Roster Footer
    receipt_parts.extend([
        ALIGN_CENTER,
        ESC + b"!\x01",  # Compact Font B for clean fit
        b"System Developed by: ELECTIVESPOGI\n",
        b"Bigsot | Sarmiento | Culla | Cabatic | Bismonte\n",
        NORMAL_TEXT,
    ])

    receipt_parts.append(FEED_TEAR)
    receipt = b"".join(receipt_parts)

    try:
        h_printer = win32print.OpenPrinter(printer_name)
        try:
            win32print.StartDocPrinter(
                h_printer, 1, ("AttendanceReceipt", None, "RAW")
            )
            win32print.StartPagePrinter(h_printer)
            win32print.WritePrinter(h_printer, receipt)
            win32print.EndPagePrinter(h_printer)
            win32print.EndDocPrinter(h_printer)
            print(f"[PRINTER] Receipt printed successfully for {student_name} ({student_id})")
            return True
        finally:
            win32print.ClosePrinter(h_printer)
    except Exception as e:
        print(f"[PRINTER ERROR] Failed to print receipt for {student_name}: {e}")
        return False


def check_printer_ready(printer_name=PRINTER_NAME):
    """Queries Windows print spooler to determine if the thermal printer is online and loaded with paper.

    Returns:
        dict: {"ready": bool, "reason": "READY" | "OUT_OF_PAPER" | "OFFLINE"}
    """
    try:
        h_printer = win32print.OpenPrinter(printer_name)
        try:
            p_info = win32print.GetPrinter(h_printer, 2)
            attributes = p_info.get("Attributes", 0)
            status = p_info.get("Status", 0)

            # Check if printer is flagged as offline in Windows
            if attributes & win32print.PRINTER_ATTRIBUTE_WORK_OFFLINE:
                return {"ready": False, "reason": "OFFLINE"}

            # Check paper status bits (paper out, jam, problem, door open)
            paper_mask = (
                win32print.PRINTER_STATUS_PAPER_OUT
                | win32print.PRINTER_STATUS_PAPER_JAM
                | win32print.PRINTER_STATUS_PAPER_PROBLEM
                | win32print.PRINTER_STATUS_DOOR_OPEN
            )
            if status & paper_mask:
                return {"ready": False, "reason": "OUT_OF_PAPER"}

            # Check general offline or hardware error bits
            offline_mask = (
                win32print.PRINTER_STATUS_OFFLINE
                | win32print.PRINTER_STATUS_NOT_AVAILABLE
                | win32print.PRINTER_STATUS_ERROR
            )
            if status & offline_mask:
                return {"ready": False, "reason": "OFFLINE"}

            # Check active print jobs in queue for paper-out or offline faults
            jobs = win32print.EnumJobs(h_printer, 0, 10, 2)
            for job in jobs:
                j_status = job.get("Status", 0)
                if j_status & (win32print.JOB_STATUS_PAPEROUT | win32print.JOB_STATUS_BLOCKED_DEVQ):
                    return {"ready": False, "reason": "OUT_OF_PAPER"}
                if j_status & (win32print.JOB_STATUS_OFFLINE | win32print.JOB_STATUS_ERROR):
                    return {"ready": False, "reason": "OFFLINE"}

            return {"ready": True, "reason": "READY"}
        finally:
            win32print.ClosePrinter(h_printer)
    except Exception as e:
        print(f"[PRINTER STATUS CHECK ERROR] {e}")
        return {"ready": False, "reason": "OFFLINE"}


def get_printer_diagnostics(printer_name=PRINTER_NAME):
    """Queries Windows print spooler for detailed diagnostic data including
    connection status, attributes, queue length, and active print jobs.
    """
    ready_info = check_printer_ready(printer_name)
    diag = {
        "printer_name": printer_name,
        "ready": ready_info.get("ready", False),
        "reason": ready_info.get("reason", "UNKNOWN"),
        "driver_name": "N/A",
        "port_name": "N/A",
        "queued_jobs": 0,
        "status_code": 0,
        "status_flags": [],
        "attributes": 0,
        "attribute_flags": [],
        "jobs": []
    }

    try:
        h_printer = win32print.OpenPrinter(printer_name)
        try:
            p_info = win32print.GetPrinter(h_printer, 2)
            diag["driver_name"] = p_info.get("pDriverName", "N/A")
            diag["port_name"] = p_info.get("pPortName", "N/A")
            diag["queued_jobs"] = p_info.get("cJobs", 0)

            status = p_info.get("Status", 0)
            diag["status_code"] = status
            status_map = {
                win32print.PRINTER_STATUS_PAUSED: "PAUSED",
                win32print.PRINTER_STATUS_ERROR: "ERROR",
                win32print.PRINTER_STATUS_PAPER_JAM: "PAPER_JAM",
                win32print.PRINTER_STATUS_PAPER_OUT: "PAPER_OUT",
                win32print.PRINTER_STATUS_MANUAL_FEED: "MANUAL_FEED",
                win32print.PRINTER_STATUS_PAPER_PROBLEM: "PAPER_PROBLEM",
                win32print.PRINTER_STATUS_OFFLINE: "OFFLINE",
                win32print.PRINTER_STATUS_DOOR_OPEN: "DOOR_OPEN",
                win32print.PRINTER_STATUS_NOT_AVAILABLE: "NOT_AVAILABLE",
            }
            for mask, label in status_map.items():
                if status & mask:
                    diag["status_flags"].append(label)

            attrs = p_info.get("Attributes", 0)
            diag["attributes"] = attrs
            attr_map = {
                win32print.PRINTER_ATTRIBUTE_WORK_OFFLINE: "WORK_OFFLINE",
                win32print.PRINTER_ATTRIBUTE_LOCAL: "LOCAL",
                win32print.PRINTER_ATTRIBUTE_NETWORK: "NETWORK",
                win32print.PRINTER_ATTRIBUTE_SHARED: "SHARED",
                win32print.PRINTER_ATTRIBUTE_DEFAULT: "DEFAULT",
            }
            for mask, label in attr_map.items():
                if attrs & mask:
                    diag["attribute_flags"].append(label)

            # Enumerate active jobs in queue
            jobs = win32print.EnumJobs(h_printer, 0, 10, 2)
            for j in jobs:
                diag["jobs"].append({
                    "job_id": j.get("JobId", 0),
                    "document": j.get("pDocument", "Receipt"),
                    "user": j.get("pUserName", "-"),
                    "status": j.get("Status", 0),
                    "pages": j.get("TotalPages", 1),
                })
        finally:
            win32print.ClosePrinter(h_printer)
    except Exception as e:
        diag["error"] = str(e)

    return diag


if __name__ == "__main__":
    # Test execution
    status_info = check_printer_ready()
    print(f"Printer readiness: {status_info}")
    if status_info["ready"]:
        print_attendance_receipt(
            student_name="JOHN DOE",
            student_id="2022-10492",
            program="BSCpE",
            event_title="KIOSK TEST ATTENDANCE",
            qr_data="TEST_DOC_ID_10492",
        )