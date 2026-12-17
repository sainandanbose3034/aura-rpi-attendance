#!/usr/bin/env python3
import csv
import datetime
import io
import os
import re
import sqlite3
import subprocess
import threading
import time
from urllib.parse import quote_plus
from flask import Flask, Response, jsonify, redirect, render_template_string, request, session
import attendance_core as core

AP_CON_NAME = "Pi-Fallback-AP"
AP_SSID = "Pi-Setup"
AP_PASS = "raspberry"
DISCONNECT_GRACE_SEC = 20

app = Flask(__name__)
_TMPL_CACHE = {}
def _render_cached(tpl_str, **ctx):
    t = _TMPL_CACHE.get(tpl_str)
    if t is None:
        t = app.jinja_env.from_string(tpl_str)
        _TMPL_CACHE[tpl_str] = t
    return t.render(**ctx)

app.secret_key = os.urandom(24)

ap_active = False
is_connecting = False
cached_networks = []
cached_ssid = None
lock = threading.Lock()

LOGIN_HTML = """
<!doctype html>
<html data-theme="{{ theme }}">
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ teacher_title }} - Attendance Portal</title>
  <style>
    :root { --bg: #f1f5f9; --card: #ffffff; --text: #0f172a; --muted: #64748b; --border: #cbd5e1; --primary: #2563eb; }
    [data-theme="dark"] { --bg: #0f172a; --card: #1e293b; --text: #f8fafc; --muted: #94a3b8; --border: #334155; --primary: #3b82f6; }
    body { font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }
    .card { background: var(--card); padding: 28px; border-radius: 14px; border: 1px solid var(--border); box-shadow: 0 8px 24px rgba(0,0,0,0.12); width: 320px; text-align: center; }
    input { width: 100%; padding: 12px; font-size: 20px; text-align: center; letter-spacing: 6px; margin: 12px 0; background: var(--bg); color: var(--text); border: 1px solid var(--border); border-radius: 8px; box-sizing: border-box; }
    button { width: 100%; padding: 12px; background: var(--primary); color: white; border: none; border-radius: 8px; font-size: 16px; font-weight: 600; cursor: pointer; }
    .err { color: #ef4444; font-size: 14px; }
  </style>
</head>
<body>
  <div class="card">
    <h2 style="margin-top:0;">{{ teacher_title }}</h2>
    <p style="color:var(--muted);font-size:14px;">Enter Dashboard PIN</p>
    {% if err %}<p class="err">{{ err }}</p>{% endif %}
    <form method="post">
      <input type="password" name="pin" maxlength="6" pattern="[0-9]*" inputmode="numeric" placeholder="••••" required autofocus>
      <button type="submit">Unlock Dashboard</button>
    </form>
    <p style="margin-top:16px;"><a href="/wifi" style="color:var(--muted);font-size:13px;">Wi-Fi Network Setup</a></p>
  </div>
  <script>
    if(!sessionStorage.getItem("ts")){fetch('/api/sync-time',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({epoch:Math.floor(Date.now()/1000)})}).then(()=>sessionStorage.setItem("ts","1"));}
  </script>
</body>
</html>
"""

DASHBOARD_HTML = """
<!doctype html>
<html data-theme="{{ theme }}">
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ teacher.name if teacher else 'Teacher' }} - Attendance Control</title>
  <style>
    :root {
      --bg: #f1f5f9;
      --surface: #ffffff;
      --surface-alt: #f8fafc;
      --text: #0f172a;
      --muted: #64748b;
      --border: #cbd5e1;
      --grid-line: #e2e8f0;
      --primary: #2563eb;
      --primary-soft: #dbeafe;
      --green: #16a34a;
      --red: #dc2626;
      --gray: #475569;
      --sheet-tab: #e2e8f0;
    }
    [data-theme="dark"] {
      --bg: #0b1120;
      --surface: #1e293b;
      --surface-alt: #0f172a;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --border: #334155;
      --grid-line: #334155;
      --primary: #3b82f6;
      --primary-soft: #1e3a8a;
      --green: #22c55e;
      --red: #ef4444;
      --gray: #64748b;
      --sheet-tab: #0f172a;
    }
    * { box-sizing: border-box; }
    body { font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); margin: 0; }
    header { background: #1e3a8a; color: white; padding: 12px 20px; display: flex; justify-content: space-between; align-items: center; gap: 10px; }
    .hdr-actions { display: flex; align-items: center; gap: 10px; }
    .theme-btn { background: rgba(255,255,255,0.16); color: white; border: 1px solid rgba(255,255,255,0.28); padding: 6px 11px; border-radius: 6px; font-size: 13px; cursor: pointer; text-decoration: none; }
    nav { display: flex; background: var(--surface); border-bottom: 1px solid var(--border); overflow-x: auto; padding: 0 12px; }
    nav a { padding: 12px 16px; text-decoration: none; color: var(--muted); font-weight: 600; white-space: nowrap; border-bottom: 3px solid transparent; font-size: 14px; }
    nav a.active { color: var(--primary); border-bottom-color: var(--primary); }
    .container { max-width: 960px; margin: 18px auto; padding: 0 14px; }
    .card { background: var(--surface); padding: 18px; border-radius: 12px; border: 1px solid var(--border); box-shadow: 0 2px 8px rgba(0,0,0,0.05); margin-bottom: 16px; }
    h3 { margin: 0 0 12px 0; font-size: 17px; }
    label { display: block; font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.4px; }
    input, select, textarea { width: 100%; padding: 9px 10px; margin: 0 0 12px 0; background: var(--surface-alt); color: var(--text); border: 1px solid var(--border); border-radius: 6px; font-size: 14px; }
    button, .btn { display: inline-block; padding: 8px 14px; background: var(--primary); color: white; border: none; border-radius: 6px; font-size: 13px; font-weight: 600; cursor: pointer; text-decoration: none; }
    .btn-green { background: var(--green); }
    .btn-red { background: var(--red); }
    .btn-gray { background: var(--gray); }
    .btn-sm { padding: 5px 9px; font-size: 12px; }
    .msg { background: var(--primary-soft); color: var(--text); border-left: 4px solid var(--primary); padding: 10px 14px; border-radius: 6px; margin-bottom: 14px; font-size: 14px; font-weight: 500; }
    .msg-err { background: rgba(220,38,38,0.14); border-left-color: var(--red); }
    .row-flex { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
    .badge { padding: 3px 9px; border-radius: 12px; font-size: 11px; font-weight: 700; text-transform: uppercase; }
    .open { background: rgba(22,163,74,0.18); color: var(--green); }
    .closed { background: rgba(220,38,38,0.18); color: var(--red); }

    table.std { width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 14px; }
    table.std th, table.std td { padding: 9px 10px; border-bottom: 1px solid var(--grid-line); text-align: left; }
    table.std th { background: var(--surface-alt); color: var(--muted); font-size: 12px; text-transform: uppercase; }

    .workbook { border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background: var(--surface); margin-bottom: 16px; }
    .wb-toolbar { background: var(--surface-alt); padding: 10px 14px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
    .sheet-scroll { overflow-x: auto; }
    table.excel { width: 100%; border-collapse: collapse; font-size: 13.5px; font-variant-numeric: tabular-nums; }
    table.excel th { background: var(--surface-alt); color: var(--muted); font-weight: 700; border: 1px solid var(--grid-line); padding: 8px 10px; text-align: left; white-space: nowrap; }
    table.excel td { border: 1px solid var(--grid-line); padding: 6px 8px; vertical-align: middle; }
    table.excel tr:hover td { background: rgba(37,99,235,0.05); }
    table.excel td.idx-col { width: 64px; text-align: center; font-weight: 700; background: var(--surface-alt); color: var(--muted); }
    table.excel input { margin: 0; padding: 6px 8px; font-size: 13px; border-radius: 4px; }
    .sheet-tabs { display: flex; background: var(--sheet-tab); border-top: 1px solid var(--border); padding: 0 8px; overflow-x: auto; gap: 4px; align-items: flex-end; }
    .sheet-tab { padding: 8px 16px; font-size: 13px; font-weight: 600; color: var(--muted); text-decoration: none; border: 1px solid transparent; border-top: none; border-radius: 0 0 8px 8px; margin-bottom: 4px; white-space: nowrap; }
    .sheet-tab.active { background: var(--surface); color: var(--green); border-color: var(--border); box-shadow: 0 2px 4px rgba(0,0,0,0.06); }
    .sheet-count { font-size: 11px; opacity: 0.75; margin-left: 4px; }
  </style>
</head>
<body>
  <header>
    <div>
      <b>{{ teacher.name if teacher else 'Unassigned Device' }}</b>
      <small style="opacity:0.85;">({{ pi_time }})</small>
    </div>
    <div class="hdr-actions">
      <a href="/action/toggle-theme?next={{ request.full_path | urlencode }}" class="theme-btn">
        {{ '☀ Light Mode' if theme == 'dark' else '🌙 Dark Mode' }}
      </a>
      <a href="/logout" class="theme-btn">Lock</a>
    </div>
  </header>
  <nav>
    <a href="/?tab=sessions" class="{{ 'active' if tab=='sessions' else '' }}">Live &amp; Reports</a>
    <a href="/?tab=students" class="{{ 'active' if tab=='students' else '' }}">Students &amp; Classes</a>
    <a href="/?tab=timetable" class="{{ 'active' if tab=='timetable' else '' }}">Timetable</a>
    <a href="/?tab=teachers" class="{{ 'active' if tab=='teachers' else '' }}">Device &amp; Settings</a>
  </nav>

  <div class="container">
    {% if msg %}<div class="msg">{{ msg }}</div>{% endif %}
    {% if err %}<div class="msg msg-err">{{ err }}</div>{% endif %}

    {% if not teacher and tab != 'teachers' %}
      <div class="msg msg-err">
        No teacher card assigned to this device yet! Go to <b>Device &amp; Settings</b> to bind your card.
      </div>
    {% endif %}

    {% if tab == 'sessions' %}
      <div class="card">
        <h3>Live Attendance Window</h3>
        {% if open_sess %}
          <p>
            <span class="badge open">OPEN</span>
            Section <b>{{ open_sess.section }}</b> &bull; Opened at {{ open_sess.opened_at }} by {{ open_sess.teacher_name }} &bull;
            Present: <b id="live-count">{{ open_counts[0] }}/{{ open_counts[1] }}</b>
          </p>
          <form method="post" action="/action/close-session">
            <input type="hidden" name="session_id" value="{{ open_sess.id }}">
            <button type="submit" class="btn-red">Close Window Now</button>
          </form>
        {% else %}
          <p><span class="badge closed">CLOSED</span> Select <b>Open Window Now</b> on the Pi OLED and tap your Teacher Card, or open manually below:</p>
          <form method="post" action="/action/open-session" class="row-flex">
            <select name="section" style="width:auto;min-width:170px;margin:0;">
              {% for s in sections %}<option value="{{ s }}">{{ s }}</option>{% endfor %}
            </select>
            <button type="submit" class="btn-green">Open Attendance Window</button>
          </form>
        {% endif %}
      </div>

      <div class="card">
        <div class="row-flex" style="justify-content:space-between;margin-bottom:8px;">
          <h3 style="margin:0;">Section-Wise Excel Reports ({{ view_date }})</h3>
          <div class="row-flex">
            <form method="get" style="margin:0;" class="row-flex">
              <input type="hidden" name="tab" value="sessions">
              <input type="date" name="date" value="{{ view_date }}" style="width:auto;margin:0;padding:6px 9px;" onchange="this.form.submit()">
            </form>
            <form method="post" action="/action/send-email" style="margin:0;">
              <input type="hidden" name="date_str" value="{{ view_date }}">
              <button type="submit" class="btn">Email All (.xlsx)</button>
            </form>
          </div>
        </div>
        <table class="std">
          <tr><th>Section</th><th>Time</th><th>Present</th><th>Email Status</th><th>Excel Workbook</th></tr>
          {% for s in sessions %}
          <tr>
            <td><b>{{ s.section }}</b></td>
            <td>{{ s.opened_at }} - {{ s.closed_at or 'OPEN' }}</td>
            <td>{{ s.present }} / {{ s.total }}</td>
            <td>{{ 'Sent' if s.emailed else 'Pending' }}</td>
            <td><a class="btn btn-green btn-sm" href="/export/{{ s.id }}">Download .xlsx</a></td>
          </tr>
          {% else %}
          <tr><td colspan="5" style="color:var(--muted);text-align:center;">No sessions recorded for {{ view_date }}.</td></tr>
          {% endfor %}
        </table>
      </div>

    {% elif tab == 'students' %}
      <div class="workbook">
        <div class="wb-toolbar">
          <div>
            <b>Class Sheet: {{ active_sec }}</b>
            <span style="color:var(--muted);font-size:12px;margin-left:8px;">Sorted by Serial No. (Unique within {{ active_sec }})</span>
          </div>
          <form method="get" class="row-flex" style="margin:0;">
            <input type="hidden" name="tab" value="students">
            <input type="text" name="sec" placeholder="New Section (e.g. Sec-B)" style="width:170px;margin:0;padding:6px 8px;" required>
            <button type="submit" class="btn-sm btn-gray">+ Open New Sheet</button>
          </form>
        </div>

        <div class="sheet-scroll">
          <table class="excel">
            <thead>
              <tr>
                <th style="width:74px;text-align:center;">Sr. No.</th>
                <th style="width:120px;">Roll No</th>
                <th>Student Name</th>
                <th style="width:230px;">Card UID</th>
                <th style="width:155px;">Actions</th>
              </tr>
            </thead>
            <tbody>
              {% for st in sheet_students %}
                {% if edit_id == st.id %}
                <tr style="background:var(--primary-soft);">
                  <form method="post" action="/action/update-student">
                    <input type="hidden" name="id" value="{{ st.id }}">
                    <input type="hidden" name="section" value="{{ active_sec }}">
                    <td><input type="number" name="serial_no" value="{{ st.serial_no }}" min="1" required></td>
                    <td><input type="text" name="roll_no" value="{{ st.roll_no }}" required></td>
                    <td><input type="text" name="name" value="{{ st.name }}" required></td>
                    <td>
                      <div class="row-flex" style="gap:4px;flex-wrap:nowrap;">
                        <input type="text" id="edit_uid_{{ st.id }}" name="uid" value="{{ st.uid }}" required>
                        <button type="button" class="btn-gray btn-sm" onclick="fillLastUid('edit_uid_{{ st.id }}')">Tap</button>
                      </div>
                    </td>
                    <td>
                      <button type="submit" class="btn-green btn-sm">Save</button>
                      <a href="/?tab=students&sec={{ active_sec | urlencode }}" class="btn btn-gray btn-sm">Cancel</a>
                    </td>
                  </form>
                </tr>
                {% else %}
                <tr>
                  <td class="idx-col">{{ st.serial_no }}</td>
                  <td>{{ st.roll_no }}</td>
                  <td><b>{{ st.name }}</b></td>
                  <td><code>{{ st.uid }}</code></td>
                  <td>
                    <a href="/?tab=students&sec={{ active_sec | urlencode }}&edit={{ st.id }}" class="btn btn-sm">Edit</a>
                    <a href="/action/del-student/{{ st.id }}?sec={{ active_sec | urlencode }}" class="btn btn-red btn-sm" onclick="return confirm('Remove {{ st.name }}?')">Delete</a>
                  </td>
                </tr>
                {% endif %}
              {% endfor %}

              <tr style="background:var(--surface-alt);">
                <form method="post" action="/action/add-student">
                  <input type="hidden" name="section" value="{{ active_sec }}">
                  <td><input type="number" name="serial_no" value="{{ next_sr }}" min="1" title="Serial No." required></td>
                  <td><input type="text" name="roll_no" placeholder="Roll No" required></td>
                  <td><input type="text" name="name" placeholder="Add new student name..." required></td>
                  <td>
                    <div class="row-flex" style="gap:4px;flex-wrap:nowrap;">
                      <input type="text" id="new_stu_uid" name="uid" placeholder="Card UID" required>
                      <button type="button" class="btn-gray btn-sm" onclick="fillLastUid('new_stu_uid')">12s Tap</button>
                    </div>
                  </td>
                  <td><button type="submit" class="btn-green btn-sm">+ Add Row</button></td>
                </form>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="sheet-tabs">
          {% for sec_info in section_tabs %}
            <a href="/?tab=students&sec={{ sec_info.name | urlencode }}"
               class="sheet-tab {{ 'active' if sec_info.name == active_sec else '' }}">
              {{ sec_info.name }}<span class="sheet-count">({{ sec_info.count }})</span>
            </a>
          {% endfor %}
        </div>
      </div>

      <div class="card">
        <h3>Bulk Import Students into {{ active_sec }} (CSV)</h3>
        <p style="font-size:13px;color:var(--muted);margin-top:0;">
          Format: <code>SrNo,RollNo,Name,CardUID</code> (or <code>RollNo,Name,CardUID</code> to auto-number sequentially in <b>{{ active_sec }}</b>).
        </p>
        <form method="post" action="/action/bulk-students">
          <input type="hidden" name="section" value="{{ active_sec }}">
          <textarea name="csv_text" rows="3" placeholder="1,101,Aarav Sharma,04:A1:B2:C3&#10;2,102,Priya Das,04:D4:E5:F6"></textarea>
          <button type="submit" class="btn-green">Import Rows into {{ active_sec }}</button>
        </form>
      </div>

    {% elif tab == 'timetable' %}
      <div class="card">
        <h3>{{ teacher.name if teacher else 'Teacher' }}'s Weekly Timetable</h3>
        <p style="font-size:13px;color:var(--muted);margin-top:0;">When you confirm opening a window on the OLED during these hours, the matching section is selected automatically.</p>
        <form method="post" action="/action/add-timetable">
          <div class="row-flex">
            <div style="flex:1;min-width:120px;">
              <label>Day</label>
              <select name="day_of_week">
                {% for i in range(7) %}<option value="{{ i }}">{{ days[i] }}</option>{% endfor %}
              </select>
            </div>
            <div style="flex:1;min-width:120px;">
              <label>Start Time</label>
              <input type="time" name="start_time" required>
            </div>
            <div style="flex:1;min-width:120px;">
              <label>End Time</label>
              <input type="time" name="end_time" required>
            </div>
            <div style="flex:1;min-width:130px;">
              <label>Section</label>
              <input type="text" name="section" placeholder="e.g. Sec-A" required>
            </div>
          </div>
          <button type="submit">Add Timetable Slot</button>
        </form>
      </div>
      <div class="card">
        <h3>Configured Weekly Schedule</h3>
        <table class="std">
          <tr><th>Day</th><th>Time Window</th><th>Section</th><th>Action</th></tr>
          {% for t in timetable %}
          <tr>
            <td><b>{{ days[t.day_of_week] }}</b></td>
            <td>{{ t.start_time }} - {{ t.end_time }}</td>
            <td><span class="badge open">{{ t.section }}</span></td>
            <td><a href="/action/del-timetable/{{ t.id }}" class="btn btn-red btn-sm">Delete</a></td>
          </tr>
          {% else %}
          <tr><td colspan="4" style="color:var(--muted);text-align:center;">No timetable slots configured yet.</td></tr>
          {% endfor %}
        </table>
      </div>

    {% elif tab == 'teachers' %}
      <div class="card">
        <h3>Assigned Device Owner (Single Teacher)</h3>
        <p style="font-size:13px;color:var(--muted);margin-top:0;">Only this teacher's NFC card can authorize opening or closing attendance windows on the Pi OLED.</p>
        <form method="post" action="/action/save-teacher">
          <div class="row-flex">
            <input type="text" id="tch_uid" name="uid" value="{{ teacher.uid if teacher else '' }}" placeholder="Teacher Card UID" style="flex:2;margin:0;" required>
            <button type="button" class="btn-gray" onclick="fillLastUid('tch_uid')">Use Last Tapped Card (12s)</button>
          </div>
          <div class="row-flex" style="margin-top:10px;">
            <div style="flex:1;">
              <label>Teacher Name</label>
              <input type="text" name="name" value="{{ teacher.name if teacher else '' }}" placeholder="Prof. R. Sharma" required>
            </div>
            <div style="flex:1;">
              <label>Teacher Email</label>
              <input type="email" name="email" value="{{ teacher.email if teacher else '' }}" placeholder="teacher@school.edu" required>
            </div>
          </div>
          <button type="submit">Assign Teacher to Device</button>
        </form>
      </div>

      <div class="card">
        <h3>Hardware Button (B5), Excel Email &amp; Security</h3>
        <form method="post" action="/action/save-settings">
          <label>B5 Quick-Action Button (When OLED Screen is Awake)</label>
          <select name="b5_action">
            <option value="toggle_mode" {{ 'selected' if cfg.b5_action=='toggle_mode' else '' }}>Toggle Light / Dark OLED Mode</option>
            <option value="open_close" {{ 'selected' if cfg.b5_action=='open_close' else '' }}>Open / Close Attendance Window (Prompts Teacher NFC)</option>
            <option value="send_email" {{ 'selected' if cfg.b5_action=='send_email' else '' }}>Send All Today's Excel Reports (.xlsx)</option>
            <option value="undo_tap" {{ 'selected' if cfg.b5_action=='undo_tap' else '' }}>Undo Last Student Tap</option>
            <option value="start_ap" {{ 'selected' if cfg.b5_action=='start_ap' else '' }}>Start Wi-Fi Setup Hotspot (Pi-Setup)</option>
          </select>

          <label>Report Recipient Email (Defaults to Assigned Teacher's Email)</label>
          <input type="email" name="report_email" value="{{ cfg.report_email or (teacher.email if teacher else '') }}" placeholder="teacher@school.edu">
          <div class="row-flex">
            <div style="flex:1;">
              <label>Sender Gmail / SMTP User</label>
              <input type="email" name="smtp_user" value="{{ cfg.smtp_user }}" placeholder="sender@gmail.com">
            </div>
            <div style="flex:1;">
              <label>Gmail App Password</label>
              <input type="password" name="smtp_pass" value="{{ cfg.smtp_pass }}" placeholder="16-char app password">
            </div>
          </div>
          <div class="row-flex">
            <div style="flex:1;">
              <label>Daily Auto-Send Time (24h)</label>
              <input type="time" name="auto_email_time" value="{{ cfg.auto_email_time }}">
            </div>
            <div style="flex:1;">
              <label>Auto-Email Enabled</label>
              <select name="auto_email_enabled">
                <option value="1" {{ 'selected' if cfg.auto_email_enabled=='1' else '' }}>Enabled</option>
                <option value="0" {{ 'selected' if cfg.auto_email_enabled=='0' else '' }}>Disabled</option>
              </select>
            </div>
            <div style="flex:1;">
              <label>Dashboard PIN</label>
              <input type="text" name="dashboard_pin" value="{{ cfg.dashboard_pin }}" maxlength="6" required>
            </div>
          </div>
          <button type="submit" class="btn-green">Save Configuration</button>
        </form>
      </div>

      <div class="card">
        <div class="row-flex" style="justify-content:space-between;">
          <div>
            <h3 style="margin-bottom:4px;">Wi-Fi Network</h3>
            <p style="margin:0;font-size:13px;color:var(--muted);">Current: <b>{{ wifi_ssid or 'Disconnected / Hotspot' }}</b></p>
          </div>
          <a href="/wifi" class="btn btn-gray">Configure Wi-Fi</a>
        </div>
      </div>
    {% endif %}
  </div>

  <script>
    if(!sessionStorage.getItem("ts")){fetch('/api/sync-time',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({epoch:Math.floor(Date.now()/1000)})}).then(()=>sessionStorage.setItem("ts","1"));}
    async function fillLastUid(inputId) {
      const btn = event.target;
      const origText = btn.innerText;
      btn.innerText = 'Tap (12s)...';
      btn.disabled = true;
      const startRes = await fetch('/api/last-uid?trigger=1');
      const startData = await startRes.json();
      const prevAt = startData.at || '';
      for (let i = 0; i < 24; i++) {
        await new Promise(r => setTimeout(r, 500));
        const res = await fetch('/api/last-uid');
        const data = await res.json();
        if (data.uid && data.at !== prevAt) {
          document.getElementById(inputId).value = data.uid;
          btn.innerText = origText;
          btn.disabled = false;
          return;
        }
      }
      btn.innerText = origText;
      btn.disabled = false;
      alert('Scan timed out. Click again and hold card on the reader.');
    }
  </script>
</body>
</html>
"""

WIFI_HTML = """
<!doctype html>
<html data-theme="{{ theme }}">
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Pi Wi-Fi Setup</title>
  <style>
    :root { --bg: #f1f5f9; --card: #ffffff; --text: #0f172a; --border: #cbd5e1; --primary: #2563eb; }
    [data-theme="dark"] { --bg: #0f172a; --card: #1e293b; --text: #f8fafc; --border: #334155; --primary: #3b82f6; }
    body { font-family: system-ui, sans-serif; max-width: 440px; margin: 24px auto; padding: 0 16px; background: var(--bg); color: var(--text); }
    .card { background: var(--card); padding: 20px; border-radius: 10px; border: 1px solid var(--border); }
    select, input, button { width: 100%; padding: 10px; margin: 8px 0; font-size: 16px; box-sizing: border-box; border-radius: 6px; background: var(--bg); color: var(--text); border: 1px solid var(--border); }
    button { background: var(--primary); color: white; border: none; cursor: pointer; }
    .saved { background: #16a34a; margin: 4px 0; }
  </style>
</head>
<body>
  <div class="card">
    <h2>Wi-Fi Network Setup</h2>
    <p><a href="/" style="color:var(--primary);">&larr; Back to Teacher Dashboard</a></p>
    {% if saved_networks %}
      <h4>Saved Networks (1-Tap Connect):</h4>
      {% for s in saved_networks %}
        <form method="post" style="margin:0;">
          <input type="hidden" name="ssid" value="{{ s }}">
          <input type="hidden" name="use_saved" value="1">
          <button type="submit" class="saved">Connect to {{ s }}</button>
        </form>
      {% endfor %}
      <hr>
    {% endif %}
    <form method="post">
      <label>Available Networks:</label>
      {% if networks %}
        <select name="ssid">
          {% for net in networks %}<option value="{{ net }}">{{ net }}</option>{% endfor %}
        </select>
      {% else %}
        <input type="text" name="ssid" placeholder="Enter Wi-Fi SSID manually" required>
      {% endif %}
      <label>Password (leave blank if saved):</label>
      <input type="password" name="password" placeholder="Enter Wi-Fi password">
      <button type="submit">Save &amp; Connect</button>
    </form>
    <form method="get">
      <input type="hidden" name="rescan" value="1">
      <button type="submit" style="background:#475569;">Rescan Networks</button>
    </form>
  </div>
</body>
</html>
"""


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def get_wifi_iface():
    out = run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device"]).stdout
    for line in out.splitlines():
        if line.endswith(":wifi"):
            return line.split(":")[0]
    return "wlan0"


def get_active_ssid(iface):
    out = run(["nmcli", "-t", "-f", "DEVICE,STATE,CONNECTION", "device"]).stdout
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) >= 3 and parts[0] == iface and parts[1] == "connected":
            return parts[2]
    return None


def get_saved_wifi_profiles():
    out = run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"]).stdout
    saved = []
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[1] == "802-11-wireless" and parts[0] != AP_CON_NAME:
            saved.append(parts[0])
    return sorted(set(saved))


def is_client_connected(iface):
    ssid = get_active_ssid(iface)
    return ssid is not None and ssid != AP_CON_NAME


def scan_while_client(iface):
    global cached_networks
    run(["nmcli", "device", "wifi", "rescan", "ifname", iface])
    time.sleep(2)
    out = run(["nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "ifname", iface]).stdout
    ssids = {line.strip() for line in out.splitlines() if line.strip() and line.strip() != AP_SSID}
    if not ssids:
        iw_out = run(["iw", "dev", iface, "scan"]).stdout
        for m in re.finditer(r"^\s*SSID:\s*(.+)$", iw_out, re.MULTILINE):
            name = m.group(1).strip()
            if name and name != AP_SSID and not name.startswith("\\x00"):
                ssids.add(name)
    if ssids:
        cached_networks = sorted(ssids)
    return cached_networks


def start_hotspot(iface):
    global ap_active
    with lock:
        if ap_active or is_connecting:
            return
        scan_while_client(iface)
        run(["nmcli", "connection", "delete", AP_CON_NAME])
        res = run([
            "nmcli", "connection", "add", "type", "wifi", "ifname", iface,
            "con-name", AP_CON_NAME, "autoconnect", "no", "ssid", AP_SSID,
            "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
            "ipv4.method", "shared", "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", AP_PASS
        ])
        if res.returncode == 0 and run(["nmcli", "connection", "up", AP_CON_NAME]).returncode == 0:
            ap_active = True


def stop_hotspot():
    global ap_active
    with lock:
        run(["nmcli", "connection", "down", AP_CON_NAME])
        run(["nmcli", "connection", "delete", AP_CON_NAME])
        ap_active = False


def connect_to_wifi(iface, ssid, password, use_saved=False):
    global is_connecting
    is_connecting = True
    try:
        stop_hotspot()
        time.sleep(1)
        saved = get_saved_wifi_profiles()
        if (use_saved or not password) and ssid in saved:
            if run(["nmcli", "connection", "up", ssid, "ifname", iface]).returncode == 0:
                return
        run(["nmcli", "device", "wifi", "rescan", "ifname", iface])
        time.sleep(2)
        if ssid in saved and password:
            run(["nmcli", "connection", "modify", ssid, "wifi-sec.psk", password, "connection.autoconnect", "yes"])
            res = run(["nmcli", "connection", "up", ssid, "ifname", iface])
        else:
            cmd = ["nmcli", "device", "wifi", "connect", ssid, "ifname", iface]
            if password:
                cmd += ["password", password]
            res = run(cmd)
        if res.returncode == 0:
            run(["nmcli", "connection", "modify", ssid, "connection.autoconnect", "yes"])
            return
    finally:
        is_connecting = False
    if not is_client_connected(iface):
        start_hotspot(iface)


def background_supervisor():
    offline_seconds = 0
    while True:
        if not is_connecting:
            iface = get_wifi_iface()
            global cached_ssid
            cached_ssid = get_active_ssid(iface)
            if cached_ssid and cached_ssid != AP_CON_NAME:
                offline_seconds = 0
                if ap_active:
                    stop_hotspot()
                elif not cached_networks:
                    scan_while_client(iface)
            elif not ap_active:
                offline_seconds += 3
                if offline_seconds >= DISCONNECT_GRACE_SEC:
                    start_hotspot(iface)
                    offline_seconds = 0

        if core.get_config("auto_email_enabled", "1") == "1":
            now = datetime.datetime.now()
            today = now.strftime("%Y-%m-%d")
            target_time = core.get_config("auto_email_time", "17:00")
            last_sent = core.get_config("last_auto_email_date", "")
            if now.strftime("%H:%M") >= target_time and last_sent != today:
                if core.get_unsent_session_count(today) > 0:
                    ok, _ = core.send_daily_report(today, force_all=False)
                    if ok:
                        core.set_config("last_auto_email_date", today)
        time.sleep(3)


def is_authed():
    return session.get("authed") is True


@app.route("/start-ap", methods=["GET", "POST"])
def trigger_ap_now():
    iface = get_wifi_iface()
    threading.Thread(target=start_hotspot, args=(iface,), daemon=True).start()
    return "Starting AP", 200


@app.route("/api/sync-time", methods=["POST"])
def sync_time():
    data = request.get_json(silent=True) or {}
    epoch = data.get("epoch")
    if isinstance(epoch, (int, float)) and epoch > 1700000000 and abs(time.time() - epoch) > 60:
        subprocess.run(["date", "-s", f"@{int(epoch)}"], capture_output=True)
    return jsonify({"ok": True})


@app.route("/api/last-uid")
def api_last_uid():
    if not is_authed():
        return jsonify({"uid": ""}), 403
    if request.args.get("trigger") == "1":
        core.set_config("enroll_scan_until", str(time.time() + 12.0))
    return jsonify({
        "uid": core.get_config("last_scanned_uid", ""),
        "at": core.get_config("last_scanned_at", ""),
    })


@app.route("/action/toggle-theme")
def act_toggle_theme():
    cur = core.get_config("ui_theme", "light")
    core.set_config("ui_theme", "dark" if cur == "light" else "light")
    nxt = request.args.get("next", "/")
    return redirect(nxt if nxt.startswith("/") else "/")


@app.route("/login", methods=["GET", "POST"])
def login():
    err = None
    teacher = core.get_assigned_teacher()
    teacher_title = f"{teacher['name']}'s Portal" if teacher else "Teacher Login"
    theme = core.get_config("ui_theme", "light")
    if request.method == "POST":
        pin = request.form.get("pin", "").strip()
        if pin == core.get_config("dashboard_pin", "1234"):
            session["authed"] = True
            return redirect("/")
        err = "Invalid PIN"
    return _render_cached(LOGIN_HTML, err=err, teacher_title=teacher_title, theme=theme)


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.route("/wifi", methods=["GET", "POST"])
def wifi_setup():
    iface = get_wifi_iface()
    saved = get_saved_wifi_profiles()
    theme = core.get_config("ui_theme", "light")
    if request.method == "POST":
        ssid = request.form.get("ssid", "").strip()
        password = request.form.get("password", "").strip()
        use_saved = request.form.get("use_saved") == "1"
        if ssid:
            threading.Timer(1.0, connect_to_wifi, args=(iface, ssid, password, use_saved)).start()
            return f"<h3>Connecting to {ssid}...</h3><p>Check your Pi OLED screen.</p>"
    if request.args.get("rescan") == "1" or not cached_networks:
        if not ap_active:
            scan_while_client(iface)
    return _render_cached(WIFI_HTML, networks=cached_networks, saved_networks=saved, theme=theme)


@app.route("/")
def index():
    if not is_authed():
        return redirect("/login")
    tab = request.args.get("tab", "sessions")
    msg = request.args.get("msg", "")
    err = request.args.get("err", "")
    today = datetime.date.today().strftime("%Y-%m-%d")
    view_date = request.args.get("date", today)
    theme = core.get_config("ui_theme", "light")
    teacher = core.get_assigned_teacher()
    conn = core.get_db()

    open_sess = core.get_open_session()
    open_counts = core.get_session_counts(open_sess["id"], open_sess["section"]) if open_sess else (0, 0)

    raw_sessions = conn.execute("SELECT * FROM sessions WHERE date_str=? ORDER BY id DESC", (view_date,)).fetchall()
    sessions = []
    for s in raw_sessions:
        d = dict(s)
        d["present"], d["total"] = core.get_session_counts(s["id"], s["section"])
        sessions.append(d)

    all_secs = core.get_all_sections()
    req_sec = request.args.get("sec", "").strip()
    if req_sec and req_sec not in all_secs:
        all_secs.append(req_sec)
        all_secs.sort()
    active_sec = req_sec if req_sec else all_secs[0]

    section_tabs = []
    for s_name in all_secs:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM students WHERE section=?", (s_name,)).fetchone()["c"]
        section_tabs.append({"name": s_name, "count": cnt})

    sheet_students = conn.execute(
        "SELECT * FROM students WHERE section=? ORDER BY serial_no ASC, roll_no ASC",
        (active_sec,)
    ).fetchall()
    next_sr = core.get_next_serial_no(active_sec)
    edit_id = request.args.get("edit", type=int)

    timetable = conn.execute("SELECT * FROM timetable ORDER BY day_of_week, start_time").fetchall()
    conn.close()

    cfg = {k: core.get_config(k) for k in (
        "report_email", "smtp_user", "smtp_pass", "auto_email_time", "auto_email_enabled", "dashboard_pin", "b5_action"
    )}

    return _render_cached(
        DASHBOARD_HTML,
        tab=tab,
        msg=msg,
        err=err,
        today=today,
        view_date=view_date,
        theme=theme,
        pi_time=datetime.datetime.now().strftime("%a %H:%M"),
        sections=all_secs,
        active_sec=active_sec,
        section_tabs=section_tabs,
        sheet_students=sheet_students,
        next_sr=next_sr,
        edit_id=edit_id,
        open_sess=open_sess,
        open_counts=open_counts,
        sessions=sessions,
        timetable=timetable,
        teacher=teacher,
        days=core.DAYS,
        cfg=cfg,
        wifi_ssid=cached_ssid,
    )


@app.route("/action/open-session", methods=["POST"])
def act_open_session():
    if not is_authed():
        return redirect("/login")
    sec = request.form.get("section", "Sec-A").strip()
    core.open_session(sec)
    return redirect(f"/?tab=sessions&msg={quote_plus('Opened window for ' + sec)}")


@app.route("/action/close-session", methods=["POST"])
def act_close_session():
    if not is_authed():
        return redirect("/login")
    sid = int(request.form.get("session_id"))
    core.close_session(sid)
    return redirect("/?tab=sessions&msg=Session+closed")


@app.route("/action/send-email", methods=["POST"])
def act_send_email():
    if not is_authed():
        return redirect("/login")
    date_str = request.form.get("date_str") or None
    ok, info = core.send_daily_report(date_str=date_str, force_all=True)
    return redirect(f"/?tab=sessions&date={date_str or ''}&msg={quote_plus(info)}")


@app.route("/export/<int:session_id>")
def export_xlsx(session_id):
    if not is_authed():
        return redirect("/login")
    conn = core.get_db()
    s = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    conn.close()
    if not s:
        return "Not found", 404
    xlsx_data = core.build_section_xlsx(
        session_id, s["section"], s["date_str"], s["opened_at"], s["closed_at"], s["teacher_name"]
    )
    fname = f"Attendance_{s['date_str']}_{s['section']}.xlsx"
    return Response(
        xlsx_data,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment;filename={fname}"},
    )


@app.route("/action/add-timetable", methods=["POST"])
def act_add_tt():
    if not is_authed():
        return redirect("/login")
    dow = int(request.form.get("day_of_week"))
    st = request.form.get("start_time")
    et = request.form.get("end_time")
    sec = request.form.get("section").strip()
    conn = core.get_db()
    conn.execute("INSERT INTO timetable(day_of_week, start_time, end_time, section) VALUES (?, ?, ?, ?)",
                 (dow, st, et, sec))
    conn.commit()
    conn.close()
    return redirect("/?tab=timetable&msg=Timetable+slot+added")


@app.route("/action/del-timetable/<int:tid>")
def act_del_tt(tid):
    if not is_authed():
        return redirect("/login")
    conn = core.get_db()
    conn.execute("DELETE FROM timetable WHERE id=?", (tid,))
    conn.commit()
    conn.close()
    return redirect("/?tab=timetable&msg=Slot+removed")


@app.route("/action/add-student", methods=["POST"])
def act_add_student():
    if not is_authed():
        return redirect("/login")
    sec = request.form.get("section", "Sec-A").strip()
    sr = int(request.form.get("serial_no", 1))
    uid = request.form.get("uid").strip().upper()
    roll = request.form.get("roll_no").strip()
    name = request.form.get("name").strip()
    conn = core.get_db()
    try:
        conn.execute(
            "INSERT INTO students(serial_no, uid, roll_no, name, section) VALUES (?, ?, ?, ?, ?)",
            (sr, uid, roll, name, sec)
        )
        conn.commit()
    except sqlite3.IntegrityError as e:
        conn.close()
        err_msg = f"Sr. No. {sr} or Card UID {uid} already exists in {sec}." if "serial_no" in str(e) else f"Card UID {uid} is already assigned to another student."
        return redirect(f"/?tab=students&sec={quote_plus(sec)}&err={quote_plus(err_msg)}")
    conn.close()
    return redirect(f"/?tab=students&sec={quote_plus(sec)}&msg={quote_plus(f'Added #{sr} {name} to {sec}')}")


@app.route("/action/update-student", methods=["POST"])
def act_update_student():
    if not is_authed():
        return redirect("/login")
    sid = int(request.form.get("id"))
    sec = request.form.get("section", "Sec-A").strip()
    sr = int(request.form.get("serial_no", 1))
    uid = request.form.get("uid").strip().upper()
    roll = request.form.get("roll_no").strip()
    name = request.form.get("name").strip()
    conn = core.get_db()
    try:
        conn.execute(
            "UPDATE students SET serial_no=?, uid=?, roll_no=?, name=? WHERE id=?",
            (sr, uid, roll, name, sid)
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return redirect(f"/?tab=students&sec={quote_plus(sec)}&err={quote_plus(f'Duplicate Sr. No. {sr} in {sec} or duplicate Card UID.')}")
    conn.close()
    return redirect(f"/?tab=students&sec={quote_plus(sec)}&msg={quote_plus(f'Updated #{sr} {name}')}")


@app.route("/action/bulk-students", methods=["POST"])
def act_bulk_students():
    if not is_authed():
        return redirect("/login")
    sec = request.form.get("section", "Sec-A").strip()
    raw = request.form.get("csv_text", "")
    reader = csv.reader(io.StringIO(raw))
    conn = core.get_db()
    count = 0
    next_sr = core.get_next_serial_no(sec)
    for row in reader:
        if not row or row[0].strip().lower() in ("srno", "sr.no.", "rollno"):
            continue
        if len(row) >= 4:
            sr = int(row[0].strip())
            roll, name, uid = [c.strip() for c in row[1:4]]
        elif len(row) == 3:
            sr = next_sr
            next_sr += 1
            roll, name, uid = [c.strip() for c in row[:3]]
        else:
            continue
        if uid and name:
            conn.execute("DELETE FROM students WHERE uid=? OR (section=? AND serial_no=?)", (uid.upper(), sec, sr))
            conn.execute(
                "INSERT INTO students(serial_no, uid, roll_no, name, section) VALUES (?, ?, ?, ?, ?)",
                (sr, uid.upper(), roll, name, sec)
            )
            count += 1
    conn.commit()
    conn.close()
    return redirect(f"/?tab=students&sec={quote_plus(sec)}&msg={quote_plus(f'Imported {count} rows into {sec}')}")


@app.route("/action/del-student/<int:sid>")
def act_del_student(sid):
    if not is_authed():
        return redirect("/login")
    sec = request.args.get("sec", "Sec-A")
    conn = core.get_db()
    conn.execute("DELETE FROM students WHERE id=?", (sid,))
    conn.commit()
    conn.close()
    return redirect(f"/?tab=students&sec={quote_plus(sec)}&msg=Student+removed")


@app.route("/action/save-teacher", methods=["POST"])
def act_save_teacher():
    if not is_authed():
        return redirect("/login")
    uid = request.form.get("uid").strip().upper()
    name = request.form.get("name").strip()
    email = request.form.get("email").strip()
    core.set_assigned_teacher(uid, name, email)
    return redirect("/?tab=teachers&msg=Assigned+teacher+updated")


@app.route("/action/save-settings", methods=["POST"])
def act_save_settings():
    if not is_authed():
        return redirect("/login")
    for k in ("report_email", "smtp_user", "smtp_pass", "auto_email_time", "auto_email_enabled", "dashboard_pin", "b5_action"):
        val = request.form.get(k)
        if val is not None:
            core.set_config(k, val.strip())
    return redirect("/?tab=teachers&msg=Configuration+saved")


@app.route("/favicon.ico")
def favicon():
    return "", 204


@app.route("/<path:subpath>", methods=["GET", "POST"])
def captive_portal_catchall(subpath):
    if ap_active:
        return redirect("http://10.42.0.1/wifi", code=302)
    return redirect("/", code=302)


if __name__ == "__main__":
    threading.Thread(target=background_supervisor, daemon=True).start()
    app.run(host="0.0.0.0", port=80, threaded=True, use_reloader=False)
