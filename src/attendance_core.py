#!/usr/bin/env python3
import csv
import datetime
import io
import smtplib
import sqlite3
import subprocess
from email.message import EmailMessage
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

DB_PATH = "/home/rocket/attendance.db"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.executescript("""
    CREATE TABLE IF NOT EXISTS config (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS teachers (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        uid TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        email TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS students (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        serial_no INTEGER NOT NULL DEFAULT 1,
        uid TEXT UNIQUE NOT NULL,
        roll_no TEXT NOT NULL,
        name TEXT NOT NULL,
        section TEXT NOT NULL,
        UNIQUE(section, serial_no)
    );

    CREATE TABLE IF NOT EXISTS timetable (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        day_of_week INTEGER NOT NULL,
        start_time TEXT NOT NULL,
        end_time TEXT NOT NULL,
        section TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date_str TEXT NOT NULL,
        section TEXT NOT NULL,
        teacher_name TEXT NOT NULL,
        opened_at TEXT NOT NULL,
        closed_at TEXT,
        status TEXT NOT NULL DEFAULT 'OPEN',
        emailed INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS attendance_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL,
        student_id INTEGER NOT NULL,
        tapped_at TEXT NOT NULL,
        UNIQUE(session_id, student_id),
        FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE,
        FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
    );
    """)

    # Migrate legacy students table to include serial_no + UNIQUE(section, serial_no)
    cols = [r["name"] for r in cur.execute("PRAGMA table_info(students)").fetchall()]
    if "serial_no" not in cols:
        old_rows = cur.execute("SELECT id, uid, roll_no, name, section FROM students ORDER BY section, roll_no, id").fetchall()
        cur.execute("DROP TABLE students")
        cur.execute("""
            CREATE TABLE students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                serial_no INTEGER NOT NULL DEFAULT 1,
                uid TEXT UNIQUE NOT NULL,
                roll_no TEXT NOT NULL,
                name TEXT NOT NULL,
                section TEXT NOT NULL,
                UNIQUE(section, serial_no)
            )
        """)
        sec_counters = {}
        for r in old_rows:
            sec = r["section"]
            sec_counters[sec] = sec_counters.get(sec, 0) + 1
            cur.execute(
                "INSERT INTO students(id, serial_no, uid, roll_no, name, section) VALUES (?, ?, ?, ?, ?, ?)",
                (r["id"], sec_counters[sec], r["uid"], r["roll_no"], r["name"], sec)
            )

    defaults = {
        "dashboard_pin": "1234",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": "587",
        "smtp_user": "",
        "smtp_pass": "",
        "report_email": "",
        "auto_email_enabled": "1",
        "auto_email_time": "17:00",
        "last_auto_email_date": "",
        "last_scanned_uid": "",
        "last_scanned_at": "",
        "enroll_scan_until": "0",
        "b5_action": "toggle_mode",
        "ui_theme": "light",
    }
    for k, v in defaults.items():
        cur.execute("INSERT OR IGNORE INTO config(key, value) VALUES (?, ?)", (k, v))
    conn.commit()
    conn.close()


def get_config(key, default=""):
    conn = get_db()
    row = conn.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_config(key, value):
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO config(key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()


def get_assigned_teacher():
    conn = get_db()
    row = conn.execute("SELECT * FROM teachers WHERE id=1").fetchone()
    conn.close()
    return dict(row) if row else None


def set_assigned_teacher(uid, name, email):
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO teachers(id, uid, name, email) VALUES (1, ?, ?, ?)",
        (uid.strip().upper(), name.strip(), email.strip())
    )
    conn.commit()
    conn.close()
    if not get_config("report_email"):
        set_config("report_email", email.strip())


def get_all_sections():
    conn = get_db()
    rows = conn.execute("""
        SELECT DISTINCT section FROM students
        UNION
        SELECT DISTINCT section FROM timetable
        ORDER BY section
    """).fetchall()
    conn.close()
    secs = [r["section"] for r in rows if r["section"]]
    return secs if secs else ["Sec-A"]


def get_next_serial_no(section):
    conn = get_db()
    row = conn.execute("SELECT COALESCE(MAX(serial_no), 0) AS m FROM students WHERE section=?", (section,)).fetchone()
    conn.close()
    return int(row["m"]) + 1


def detect_timetable_section(now=None):
    if now is None:
        now = datetime.datetime.now()
    dow = now.weekday()
    hhmm = now.strftime("%H:%M")
    conn = get_db()
    rows = conn.execute(
        "SELECT section, start_time, end_time FROM timetable WHERE day_of_week=? ORDER BY start_time",
        (dow,)
    ).fetchall()
    conn.close()
    for r in rows:
        if r["start_time"] <= hhmm <= r["end_time"]:
            return r["section"]
    return None


def get_open_session():
    conn = get_db()
    row = conn.execute("SELECT * FROM sessions WHERE status='OPEN' ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return dict(row) if row else None


def open_session(section, teacher_name=None):
    existing = get_open_session()
    if existing:
        return existing
    if not teacher_name:
        t = get_assigned_teacher()
        teacher_name = t["name"] if t else "Teacher"
    now = datetime.datetime.now()
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO sessions(date_str, section, teacher_name, opened_at, status) VALUES (?, ?, ?, ?, 'OPEN')",
        (now.strftime("%Y-%m-%d"), section, teacher_name, now.strftime("%H:%M:%S"))
    )
    sid = cur.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    conn.close()
    return dict(row)


def close_session(session_id):
    now = datetime.datetime.now()
    conn = get_db()
    conn.execute(
        "UPDATE sessions SET status='CLOSED', closed_at=? WHERE id=?",
        (now.strftime("%H:%M:%S"), session_id)
    )
    conn.commit()
    conn.close()


def get_session_counts(session_id, section):
    conn = get_db()
    present = conn.execute(
        "SELECT COUNT(*) AS c FROM attendance_records WHERE session_id=?", (session_id,)
    ).fetchone()["c"]
    total = conn.execute(
        "SELECT COUNT(*) AS c FROM students WHERE section=?", (section,)
    ).fetchone()["c"]
    conn.close()
    return present, total


def undo_last_tap(session_id):
    conn = get_db()
    last = conn.execute(
        "SELECT ar.id, s.serial_no, s.name, s.roll_no FROM attendance_records ar "
        "JOIN students s ON s.id=ar.student_id "
        "WHERE ar.session_id=? ORDER BY ar.id DESC LIMIT 1",
        (session_id,)
    ).fetchone()
    if not last:
        conn.close()
        return None
    conn.execute("DELETE FROM attendance_records WHERE id=?", (last["id"],))
    conn.commit()
    conn.close()
    return f"#{last['serial_no']} {last['name']}"


def process_nfc_tap(uid_str, manual_section=None, require_teacher_confirm=False):
    uid = uid_str.strip().upper()
    now = datetime.datetime.now()
    set_config("last_scanned_uid", uid)
    set_config("last_scanned_at", now.strftime("%Y-%m-%d %H:%M:%S"))

    teacher = get_assigned_teacher()
    is_assigned_teacher = (teacher is not None and teacher["uid"] == uid)
    open_sess = get_open_session()

    if require_teacher_confirm:
        if not teacher:
            return ("NO TEACHER SET", "Register in web UI", "Cancelled")
        if not is_assigned_teacher:
            return ("ACCESS DENIED", "Not assigned teacher", teacher["name"])
        if open_sess:
            close_session(open_sess["id"])
            present, total = get_session_counts(open_sess["id"], open_sess["section"])
            return ("WINDOW CLOSED", f"{open_sess['section']}: {present}/{total}", f"By {teacher['name']}")
        else:
            sec = manual_section or detect_timetable_section(now) or get_all_sections()[0]
            open_session(sec, teacher["name"])
            return ("WINDOW OPENED", f"Section: {sec}", f"By {teacher['name']}")

    if is_assigned_teacher:
        if open_sess:
            close_session(open_sess["id"])
            present, total = get_session_counts(open_sess["id"], open_sess["section"])
            return ("WINDOW CLOSED", f"{open_sess['section']}: {present}/{total}", f"By {teacher['name']}")
        else:
            sec = manual_section or detect_timetable_section(now) or get_all_sections()[0]
            open_session(sec, teacher["name"])
            return ("WINDOW OPENED", f"Section: {sec}", f"By {teacher['name']}")

    conn = get_db()
    student = conn.execute("SELECT * FROM students WHERE uid=?", (uid,)).fetchone()
    if not open_sess:
        conn.close()
        if student:
            return ("WINDOW CLOSED", student["name"], "Teacher tap req")
        return ("CARD SCANNED", uid, "Window closed")

    if not student:
        conn.close()
        return ("UNKNOWN CARD", uid, "Not registered")

    if student["section"] != open_sess["section"]:
        conn.close()
        return ("WRONG SECTION", student["name"], f"Belongs to {student['section']}")

    dup = conn.execute(
        "SELECT id FROM attendance_records WHERE session_id=? AND student_id=?",
        (open_sess["id"], student["id"])
    ).fetchone()
    if dup:
        conn.close()
        return ("ALREADY MARKED", f"#{student['serial_no']} {student['name']}", open_sess["section"])

    conn.execute(
        "INSERT INTO attendance_records(session_id, student_id, tapped_at) VALUES (?, ?, ?)",
        (open_sess["id"], student["id"], now.strftime("%H:%M:%S"))
    )
    conn.commit()
    conn.close()
    return ("PRESENT", f"#{student['serial_no']} {student['name']}", open_sess["section"])


def has_internet():
    res = subprocess.run(["ping", "-c", "1", "-W", "2", "8.8.8.8"], capture_output=True)
    return res.returncode == 0


def get_unsent_session_count(date_str=None):
    if not date_str:
        date_str = datetime.date.today().strftime("%Y-%m-%d")
    conn = get_db()
    c = conn.execute(
        "SELECT COUNT(*) AS c FROM sessions WHERE date_str=? AND status='CLOSED' AND emailed=0",
        (date_str,)
    ).fetchone()["c"]
    conn.close()
    return c


def build_section_xlsx(session_id, section, date_str="", opened_at="", closed_at="", teacher_name=""):
    conn = get_db()
    students = conn.execute(
        "SELECT id, serial_no, roll_no, name, uid FROM students WHERE section=? ORDER BY serial_no ASC, roll_no ASC",
        (section,)
    ).fetchall()
    present_rows = conn.execute(
        "SELECT student_id, tapped_at FROM attendance_records WHERE session_id=?",
        (session_id,)
    ).fetchall()
    conn.close()

    present_map = {r["student_id"]: r["tapped_at"] for r in present_rows}

    wb = Workbook()
    ws = wb.active
    ws.title = section[:31]

    # Title banner
    ws.merge_cells("A1:G1")
    ws["A1"] = f"Attendance Report — Section {section} ({date_str} {opened_at} - {closed_at or 'OPEN'}) | Teacher: {teacher_name}"
    ws["A1"].font = Font(bold=True, size=11, color="1F4E78")
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 22

    headers = ["Sr. No.", "Roll No", "Student Name", "Section", "Card UID", "Status", "Time"]
    ws.append(headers)
    header_fill = PatternFill(start_color="1A73E8", end_color="1A73E8", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=2, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center" if col_idx in (1, 2, 4, 6, 7) else "left")

    present_fill = PatternFill(start_color="E6F4EA", end_color="E6F4EA", fill_type="solid")
    absent_fill = PatternFill(start_color="FCE8E6", end_color="FCE8E6", fill_type="solid")

    for st in students:
        is_present = st["id"] in present_map
        status = "PRESENT" if is_present else "ABSENT"
        tapped = present_map[st["id"]] if is_present else "-"
        ws.append([st["serial_no"], st["roll_no"], st["name"], section, st["uid"], status, tapped])
        row_num = ws.max_row
        ws.cell(row=row_num, column=1).alignment = Alignment(horizontal="center")
        ws.cell(row=row_num, column=2).alignment = Alignment(horizontal="center")
        ws.cell(row=row_num, column=4).alignment = Alignment(horizontal="center")
        status_cell = ws.cell(row=row_num, column=6)
        status_cell.alignment = Alignment(horizontal="center")
        status_cell.fill = present_fill if is_present else absent_fill
        status_cell.font = Font(bold=True, color="137333" if is_present else "C5221F")
        ws.cell(row=row_num, column=7).alignment = Alignment(horizontal="center")

    col_widths = [10, 14, 28, 12, 18, 12, 12]
    for idx, width in enumerate(col_widths, start=1):
        col_letter = ws.cell(row=2, column=idx).column_letter
        ws.column_dimensions[col_letter].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def send_daily_report(date_str=None, force_all=False):
    if not date_str:
        date_str = datetime.date.today().strftime("%Y-%m-%d")

    teacher = get_assigned_teacher()
    smtp_host = get_config("smtp_host")
    smtp_port = int(get_config("smtp_port", "587"))
    smtp_user = get_config("smtp_user")
    smtp_pass = get_config("smtp_pass")
    recipient = get_config("report_email") or (teacher["email"] if teacher else "") or smtp_user

    if not (smtp_user and smtp_pass and recipient):
        return False, "SMTP not configured"

    conn = get_db()
    if force_all:
        sessions = conn.execute(
            "SELECT * FROM sessions WHERE date_str=? AND status='CLOSED' ORDER BY opened_at",
            (date_str,)
        ).fetchall()
    else:
        sessions = conn.execute(
            "SELECT * FROM sessions WHERE date_str=? AND status='CLOSED' AND emailed=0 ORDER BY opened_at",
            (date_str,)
        ).fetchall()
    conn.close()

    if not sessions:
        return False, "No closed sessions"

    if not has_internet():
        return False, "Offline (Queued)"

    teacher_label = teacher["name"] if teacher else "Teacher"
    msg = EmailMessage()
    msg["Subject"] = f"Attendance Report ({teacher_label}) - {date_str} ({len(sessions)} Sections)"
    msg["From"] = smtp_user
    msg["To"] = recipient

    summary_lines = [f"Teacher: {teacher_label}", f"Section-Wise Excel Attendance Summary for {date_str}:\n"]
    session_ids = []
    attachments = []

    for s in sessions:
        session_ids.append(s["id"])
        present, total = get_session_counts(s["id"], s["section"])
        summary_lines.append(
            f"- Section {s['section']} ({s['opened_at']} - {s['closed_at']}): {present}/{total} Present"
        )
        xlsx_bytes = build_section_xlsx(
            s["id"], s["section"], s["date_str"], s["opened_at"], s["closed_at"], s["teacher_name"]
        )
        filename = f"Attendance_{date_str}_{s['section']}_{s['opened_at'].replace(':', '')}.xlsx"
        attachments.append((xlsx_bytes, filename))

    msg.set_content("\n".join(summary_lines))
    for raw_xlsx, fname in attachments:
        msg.add_attachment(
            raw_xlsx,
            maintype="application",
            subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=fname,
        )

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)

        conn = get_db()
        for sid in session_ids:
            conn.execute("UPDATE sessions SET emailed=1 WHERE id=?", (sid,))
        conn.commit()
        conn.close()
        return True, f"Sent ({len(session_ids)} xlsx)"
    except Exception as e:
        return False, f"SMTP Err: {str(e)[:18]}"


init_db()
