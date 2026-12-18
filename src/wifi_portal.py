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
from flask import Flask, send_from_directory, Response, jsonify, redirect, render_template_string, request, session
import attendance_core as core

AP_CON_NAME = "Pi-Fallback-AP"
AP_SSID = "Pi-Setup"
AP_PASS = "raspberry"
DISCONNECT_GRACE_SEC = 20

app = Flask(__name__)

@app.route("/aura-logo.svg")
def serve_aura_logo():
    return send_from_directory(
        "/home/rocket/aura-rpi-attendance/src/static",
        "aura_logo.svg",
        mimetype="image/svg+xml"
    )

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
    :root {
      --bg: #F3E5D7;
      --card: #FAF3EB;
      --text: #5A2B23;
      --muted: #9C7E65;
      --accent-soft: rgba(229, 173, 128, 0.18);
      --border: rgba(90, 43, 35, 0.12);
      --primary: #5A2B23;
      --on-primary: #F3E5D7;
      --err: #A63A2B;
    }
    [data-theme="dark"] {
      --bg: #1f1411;
      --card: #2c1d19;
      --text: #F3E5D7;
      --muted: #C4A68E;
      --accent-soft: #382520;
      --border: rgba(243, 229, 215, 0.12);
      --primary: #E5AD80;
      --on-primary: #1f1411;
      --err: #E07A6B;
    }
    * { box-sizing: border-box; }
    body {
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      display: flex;
      justify-content: center;
      align-items: center;
      min-height: 100vh;
      margin: 0;
      padding: 24px;
      line-height: 1.5;
      font-variant-numeric: tabular-nums;
    }
    @keyframes auraReveal {
      from { opacity: 0; transform: translateY(6px); }
      to { opacity: 1; transform: translateY(0); }
    }

    .card {
      position: relative;
      background: var(--card);
      width: 100%;
      max-width: 340px;
      padding: 32px 28px;
      border: 1px solid var(--border);
      border-top: 2px solid var(--primary);
      border-radius: 0;
      clip-path: polygon(
        14px 0, 100% 0,
        100% calc(100% - 14px), calc(100% - 14px) 100%,
        0 100%, 0 14px
      );
      text-align: left;
      animation: auraReveal 180ms cubic-bezier(0.2, 0.7, 0.2, 1) both;
    }
    .card::before {
      content: "";
      display: block;
      width: 100%;
      height: 2px;
      background: var(--primary);
      margin: -18px 0 16px;
      transform-origin: left center;
      animation: auraPulseBar 2.6s ease-in-out infinite;
    }
    h2 {
      margin: 0 0 10px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border);
      font-size: 16px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }
    p { margin: 0 0 20px; font-size: 13px; color: var(--muted); }
    input {
      width: 100%;
      padding: 12px 10px;
      font-size: 20px;
      text-align: center;
      letter-spacing: 8px;
      margin: 8px 0 20px;
      background: transparent;
      color: var(--text);
      border: none;
      border-bottom: 1.5px solid var(--border);
      border-radius: 0;
      outline: none;
      font-variant-numeric: tabular-nums;
      transition: border-color 140ms ease;
    }
    input:focus { border-bottom-color: var(--primary); }
    button {
      width: 100%;
      padding: 11px 16px;
      background: var(--primary);
      color: var(--on-primary);
      border: 1px solid var(--primary);
      border-radius: 0;
      clip-path: polygon(
        8px 0, 100% 0,
        100% calc(100% - 8px), calc(100% - 8px) 100%,
        0 100%, 0 8px
      );
      font-size: 11.5px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      cursor: pointer;
      transition: transform 80ms ease, background 120ms ease;
    }
    button:active { transform: translateY(1px); }
    .err {
      color: var(--err);
      font-size: 12.5px;
      margin: 0 0 14px;
      padding-left: 8px;
      border-left: 2px solid var(--err);
    }
    a { color: var(--muted); text-decoration: none; font-size: 13px; }
    a:hover { color: var(--text); }
  
    .login-brand {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 8px;
      margin-bottom: 16px;
      padding-bottom: 14px;
      border-bottom: 1px solid var(--border);
    }
    .login-logo-mark {
      width: 48px;
      height: 48px;
      object-fit: contain;
      display: block;
    }
    .login-brand-name {
      font-size: 16px;
      font-weight: 800;
      letter-spacing: 0.16em;
      color: var(--text);
    }

  
    /* === Clean Login Card: No Pulsing Line + Diagonal Top-Left Accent === */
    .card::before {
      content: "" !important;
      display: block !important;
      position: absolute !important;
      top: 0 !important;
      left: 0 !important;
      width: 24px !important;
      height: 2px !important;
      margin: 0 !important;
      background: var(--primary) !important;
      transform: translate(-3px, 6px) rotate(-45deg) !important;
      transform-origin: center !important;
      animation: none !important;
      pointer-events: none !important;
      z-index: 5 !important;
    }
    .login-brand {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 8px;
      margin-bottom: 16px;
      padding-bottom: 14px;
      border-bottom: 1px solid var(--border);
    }
    .login-logo-mark {
      width: 56px;
      height: 56px;
      object-fit: contain;
      display: block;
      border-radius: 6px;
    }
    .login-brand-name {
      font-size: 18px;
      font-weight: 800;
      letter-spacing: 0.16em;
      color: var(--text);
    }

  
    :root { --bg: #FAF6F0 !important; --card: #FFFFFF !important; --text: #2B120E !important; --muted: #5C4332 !important; --border: rgba(43,18,14,0.16) !important; --primary: #4A211A !important; --on-primary: #FFFFFF !important; }
    [data-theme="dark"] { --bg: #221714 !important; --card: #2F201B !important; --text: #FFF8F0 !important; --muted: #E3CEBB !important; --border: rgba(255,248,240,0.20) !important; --primary: #F2C198 !important; --on-primary: #1A110E !important; }

  </style>
</head>
<body>
  <div class="card">
    <div class="login-brand">
      <img src="/aura-logo.svg" class="login-logo-mark" alt="AURA Logo">
      <span class="login-brand-name">AURA</span>
    </div>
    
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
      --bg: #F3E5D7;
      --surface: #FAF3EB;
      --surface-alt: rgba(229, 173, 128, 0.14);
      --text: #5A2B23;
      --muted: #9C7E65;
      --border: rgba(90, 43, 35, 0.12);
      --grid-line: rgba(90, 43, 35, 0.10);
      --primary: #5A2B23;
      --on-primary: #F3E5D7;
      --primary-soft: rgba(229, 173, 128, 0.16);
      --green: #4A6B53;
      --red: #A63A2B;
    }
    [data-theme="dark"] {
      --bg: #1f1411;
      --surface: #2c1d19;
      --surface-alt: #382520;
      --text: #F3E5D7;
      --muted: #C4A68E;
      --border: rgba(243, 229, 215, 0.12);
      --grid-line: rgba(243, 229, 215, 0.10);
      --primary: #E5AD80;
      --on-primary: #1f1411;
      --primary-soft: #382520;
      --green: #6B9476;
      --red: #D66758;
    }
    * { box-sizing: border-box; }
    body {
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      margin: 0;
      font-size: 14px;
      line-height: 1.5;
      font-variant-numeric: tabular-nums;
    }
    header {
      max-width: 960px;
      margin: 0 auto;
      padding: 20px 20px 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
    }
    header b { font-size: 17px; font-weight: 600; letter-spacing: -0.02em; }
    header small { color: var(--muted); }
    .hdr-actions { display: flex; align-items: center; gap: 10px; }
    .theme-btn {
      background: transparent;
      color: var(--muted);
      border: 1px solid var(--border);
      padding: 5px 11px;
      border-radius: 3px;
      font-size: 12.5px;
      font-weight: 500;
      cursor: pointer;
      text-decoration: none;
    }
    .theme-btn:hover { color: var(--text); background: var(--primary-soft); }

    nav {
      max-width: 960px;
      margin: 0 auto;
      padding: 0 20px;
      display: flex;
      gap: 20px;
      border-bottom: 1px solid var(--border);
      overflow-x: auto;
    }
    nav a {
      padding: 10px 2px 12px;
      text-decoration: none;
      color: var(--muted);
      font-weight: 500;
      font-size: 13.5px;
      white-space: nowrap;
      border-bottom: 2px solid transparent;
      transition: color 140ms ease, border-color 140ms ease;
    }
    nav a:hover { color: var(--text); }
    nav a.active {
      color: var(--text);
      font-weight: 600;
      border-bottom-color: var(--primary);
    }

    .container { max-width: 960px; margin: 24px auto; padding: 0 20px 48px; }
    .card {
      background: var(--surface);
      padding: 22px 24px;
      border-radius: 4px;
      border: 1px solid var(--border);
      margin-bottom: 20px;
    }
    h3 {
      margin: 0 0 14px 0;
      font-size: 16px;
      font-weight: 600;
      letter-spacing: -0.02em;
    }
    label {
      display: block;
      font-size: 11.5px;
      font-weight: 600;
      color: var(--muted);
      margin-bottom: 5px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }
    input, select, textarea {
      width: 100%;
      padding: 8px 2px;
      margin: 0 0 14px 0;
      background: transparent;
      color: var(--text);
      border: none;
      border-bottom: 1.5px solid var(--border);
      border-radius: 0;
      font-size: 14px;
      outline: none;
      font-family: inherit;
      font-variant-numeric: tabular-nums;
      transition: border-color 140ms ease;
    }
    input:focus, select:focus, textarea:focus { border-bottom-color: var(--primary); }

    button, .btn {
      display: inline-block;
      padding: 8px 15px;
      background: var(--primary);
      color: var(--on-primary);
      border: 1px solid var(--primary);
      border-radius: 3px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      text-decoration: none;
      transition: transform 120ms ease, opacity 120ms ease;
    }
    button:active, .btn:active { transform: translateY(1px); }
    .btn-green { background: var(--green); border-color: var(--green); color: #F3E5D7; }
    .btn-red { background: var(--red); border-color: var(--red); color: #F3E5D7; }
    .btn-gray {
      background: transparent;
      color: var(--text);
      border: 1px solid var(--border);
    }
    .btn-gray:hover { background: var(--primary-soft); }
    .btn-sm { padding: 5px 10px; font-size: 12px; }

    .msg {
      background: var(--surface);
      color: var(--text);
      border: 1px solid var(--border);
      border-left: 3px solid var(--green);
      padding: 10px 14px;
      border-radius: 3px;
      margin-bottom: 18px;
      font-size: 13.5px;
    }
    .msg-err { border-left-color: var(--red); color: var(--red); }
    .row-flex { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }

    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 3px;
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      background: var(--surface-alt);
    }
    .open { color: var(--green); }
    .closed { color: var(--red); }

    table.std {
      width: 100%;
      border-collapse: collapse;
      margin-top: 6px;
      font-size: 13.5px;
      font-variant-numeric: tabular-nums;
    }
    table.std th, table.std td {
      padding: 11px 10px;
      border-bottom: 1px solid var(--grid-line);
      text-align: left;
    }
    table.std th {
      color: var(--muted);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      border-bottom: 1px solid var(--border);
    }
    table.std tbody tr:hover td { background: var(--primary-soft); }

    .workbook {
      border: 1px solid var(--border);
      border-radius: 4px;
      overflow: hidden;
      background: var(--surface);
      margin-bottom: 20px;
    }
    .wb-toolbar {
      padding: 14px 18px;
      border-bottom: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
    }
    .sheet-scroll { overflow-x: auto; max-height: 62vh; }
    table.excel {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
      font-variant-numeric: tabular-nums;
    }
    table.excel th {
      position: sticky;
      top: 0;
      z-index: 2;
      background: var(--surface);
      color: var(--muted);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      border-bottom: 1px solid var(--border);
      border-right: 1px solid var(--grid-line);
      padding: 9px 12px;
      text-align: left;
      white-space: nowrap;
    }
    table.excel td {
      border-bottom: 1px solid var(--grid-line);
      border-right: 1px solid var(--grid-line);
      padding: 8px 10px;
      vertical-align: middle;
    }
    table.excel tr:hover td { background: var(--primary-soft); }
    table.excel td.idx-col {
      width: 56px;
      text-align: center;
      font-weight: 600;
      color: var(--muted);
      background: var(--surface-alt);
    }
    table.excel input { margin: 0; padding: 4px 2px; font-size: 13px; }

    .sheet-tabs {
      display: flex;
      padding: 6px 12px 0;
      border-top: 1px solid var(--border);
      background: var(--bg);
      overflow-x: auto;
      gap: 16px;
    }
    .sheet-tab {
      padding: 8px 2px 10px;
      font-size: 13px;
      font-weight: 500;
      color: var(--muted);
      text-decoration: none;
      border-bottom: 2px solid transparent;
      white-space: nowrap;
    }
    .sheet-tab:hover { color: var(--text); }
    .sheet-tab.active {
      color: var(--text);
      font-weight: 600;
      border-bottom-color: var(--primary);
    }
    .sheet-count { font-size: 11.5px; opacity: 0.7; margin-left: 4px; }
    code {
      font-family: ui-monospace, "SFMono-Regular", Consolas, monospace;
      font-size: 12px;
      background: var(--surface-alt);
      padding: 1px 5px;
      border-radius: 3px;
    }
    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after { animation: none !important; transition: none !important; }
    }
  
    /* === Glassy Fluid Tabs === */
    nav {
      position: relative;
      max-width: 960px;
      margin: 10px auto 0;
      padding: 6px;
      display: flex;
      gap: 4px;
      background: rgba(250, 243, 235, 0.58);
      border: 1px solid rgba(90, 43, 35, 0.14);
      border-radius: 12px;
      backdrop-filter: blur(14px) saturate(140%);
      -webkit-backdrop-filter: blur(14px) saturate(140%);
      overflow-x: auto;
    }
    [data-theme="dark"] nav {
      background: rgba(44, 29, 25, 0.62);
      border-color: rgba(243, 229, 215, 0.14);
    }
    nav a {
      position: relative;
      z-index: 2;
      flex: 1 0 auto;
      text-align: center;
      padding: 9px 18px;
      text-decoration: none;
      color: var(--muted);
      font-weight: 500;
      font-size: 13.5px;
      border-radius: 8px;
      border-bottom: none !important;
      white-space: nowrap;
      transition: color 220ms cubic-bezier(0.22, 1, 0.36, 1);
    }
    nav a:hover { color: var(--text); }
    nav a.active {
      color: var(--text);
      font-weight: 600;
      background: transparent;
    }
    .nav-glider {
      position: absolute;
      z-index: 1;
      top: 6px;
      bottom: 6px;
      left: 6px;
      width: 0;
      border-radius: 8px;
      background: rgba(255, 252, 248, 0.78);
      border: 1px solid rgba(255, 255, 255, 0.65);
      box-shadow: 0 2px 10px rgba(90, 43, 35, 0.08), inset 0 1px 0 rgba(255, 255, 255, 0.8);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 320ms cubic-bezier(0.22, 1, 0.36, 1);
      pointer-events: none;
    }
    [data-theme="dark"] .nav-glider {
      background: rgba(229, 173, 128, 0.18);
      border-color: rgba(229, 173, 128, 0.28);
      box-shadow: 0 2px 12px rgba(0, 0, 0, 0.25), inset 0 1px 0 rgba(255, 255, 255, 0.10);
    }

    /* === Skeleton Preloader for Non-Loaded Data === */
    #page-skeleton {
      display: none;
      max-width: 960px;
      margin: 24px auto;
      padding: 0 20px;
    }
    body.is-loading #page-skeleton { display: block; animation: skFadeIn 180ms ease both; }
    body.is-loading .container { opacity: 0; pointer-events: none; transition: opacity 140ms ease; }
    .sk-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 20px 22px;
      margin-bottom: 16px;
    }
    .sk-row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-bottom: 16px; }
    .sk-box {
      position: relative;
      overflow: hidden;
      background: rgba(156, 126, 101, 0.16);
      border-radius: 4px;
    }
    [data-theme="dark"] .sk-box { background: rgba(243, 229, 215, 0.10); }
    .sk-box::after {
      content: "";
      position: absolute;
      inset: 0;
      transform: translateX(-100%);
      background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.45), transparent);
      animation: skShimmer 1.25s infinite;
    }
    [data-theme="dark"] .sk-box::after {
      background: linear-gradient(90deg, transparent, rgba(229, 173, 128, 0.18), transparent);
    }
    .sk-h { height: 18px; width: 38%; margin-bottom: 16px; }
    .sk-l { height: 12px; width: 100%; margin-bottom: 10px; }
    .sk-l.short { width: 62%; margin-bottom: 0; }
    .sk-stat { height: 54px; width: 100%; }
    @keyframes skShimmer { 100% { transform: translateX(100%); } }
    @keyframes skFadeIn { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }
    @media (max-width: 640px) { .sk-row { grid-template-columns: 1fr; } }
    @media (prefers-reduced-motion: reduce) {
      .nav-glider, .sk-box::after, #page-skeleton { transition: none !important; animation: none !important; }
    }

  
    /* === Full-Screen App Shell (Left Rail + Fluid Workspace) === */
    @media (min-width: 801px) {
      body {
        display: grid;
        grid-template-columns: 248px 1fr;
        grid-template-rows: auto 1fr;
        min-height: 100vh;
        margin: 0;
        background: var(--bg);
      }
      header {
        grid-column: 1;
        grid-row: 1;
        max-width: none;
        width: 248px;
        margin: 0;
        padding: 26px 20px 18px;
        flex-direction: column;
        align-items: flex-start;
        gap: 14px;
        background: var(--surface);
        border-right: 1px solid var(--border);
        border-bottom: 1px solid var(--border);
        position: sticky;
        top: 0;
        z-index: 20;
      }
      header b { font-size: 16px; line-height: 1.25; display: block; }
      header small { display: block; margin-top: 3px; font-size: 12px; color: var(--muted); }
      .hdr-actions {
        width: 100%;
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
      }
      .hdr-actions .theme-btn {
        flex: 1 1 auto;
        text-align: center;
      }
      nav {
        grid-column: 1;
        grid-row: 2;
        position: sticky;
        top: 0;
        align-self: start;
        height: calc(100vh - 122px);
        max-width: none;
        width: 248px;
        margin: 0;
        padding: 16px 12px;
        display: flex;
        flex-direction: column;
        gap: 6px;
        background: rgba(250, 243, 235, 0.72);
        border: none;
        border-right: 1px solid var(--border);
        border-radius: 0;
        backdrop-filter: blur(14px) saturate(140%);
        -webkit-backdrop-filter: blur(14px) saturate(140%);
        overflow-y: auto;
        overflow-x: hidden;
      }
      [data-theme="dark"] nav {
        background: rgba(44, 29, 25, 0.76);
      }
      nav a {
        flex: 0 0 auto;
        text-align: left;
        padding: 12px 14px;
        border-radius: 9px;
        font-size: 13.5px;
        letter-spacing: -0.01em;
        border: 1px solid transparent;
        border-bottom: none !important;
      }
      nav a.active {
        color: var(--text);
        font-weight: 600;
        background: transparent;
      }
      .nav-glider {
        top: 0;
        left: 12px;
        right: 12px;
        width: auto !important;
        bottom: auto;
        border-radius: 9px;
        transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1),
                    height 320ms cubic-bezier(0.22, 1, 0.36, 1);
      }
      .container {
        grid-column: 2;
        grid-row: 1 / span 2;
        max-width: none;
        width: 100%;
        margin: 0;
        padding: 28px 36px 56px;
      }
      #page-skeleton {
        grid-column: 2;
        grid-row: 1 / span 2;
        max-width: none;
        width: 100%;
        margin: 0;
        padding: 28px 36px;
      }
      .card, .workbook {
        width: 100%;
        max-width: none;
        border-radius: 6px;
      }
    }
    @media (max-width: 800px) {
      header, nav, .container, #page-skeleton {
        max-width: none;
        width: 100%;
      }
      .container { padding: 18px 14px 40px; }
    }

  
    /* === AURA Brand Header Block === */
    .aura-brand {
      display: flex;
      align-items: center;
      gap: 10px;
      text-decoration: none;
      color: var(--text);
    }
    .aura-logo-mark {
      width: 28px;
      height: 28px;
      flex: 0 0 28px;
      display: block;
    }
    .aura-brand-text {
      display: flex;
      flex-direction: column;
      line-height: 1.1;
    }
    .aura-brand-name {
      font-size: 16px;
      font-weight: 800;
      letter-spacing: 0.14em;
      color: var(--text);
    }
    .aura-brand-sub {
      font-size: 9.5px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--muted);
      margin-top: 2px;
    }
    @media (min-width: 801px) {
      .aura-brand {
        width: 100%;
        padding-bottom: 12px;
        border-bottom: 1px solid var(--border);
      }
    }

  
    /* === Top-Centered Floating Glass Pill + Liquid Glass Sub-Pill === */
    body {
      display: block !important;
      min-height: 100vh;
      margin: 0;
      background: var(--bg);
    }
    header {
      position: sticky;
      top: 0;
      z-index: 30;
      width: 100% !important;
      max-width: none !important;
      margin: 0 !important;
      padding: 12px 28px !important;
      display: flex !important;
      flex-direction: row !important;
      align-items: center !important;
      justify-content: space-between !important;
      gap: 16px;
      background: rgba(250, 243, 235, 0.78) !important;
      border-right: none !important;
      border-bottom: 1px solid var(--border) !important;
      backdrop-filter: blur(16px) saturate(140%);
      -webkit-backdrop-filter: blur(16px) saturate(140%);
    }
    [data-theme="dark"] header {
      background: rgba(44, 29, 25, 0.80) !important;
    }
    .aura-brand {
      width: auto !important;
      padding-bottom: 0 !important;
      border-bottom: none !important;
      margin-bottom: 0 !important;
    }
    .hdr-actions {
      width: auto !important;
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: nowrap;
    }
    .hdr-actions .theme-btn {
      flex: 0 0 auto !important;
    }
    nav {
      position: sticky !important;
      top: 66px !important;
      z-index: 25 !important;
      width: fit-content !important;
      max-width: calc(100vw - 32px) !important;
      height: auto !important;
      margin: 18px auto 6px !important;
      padding: 5px !important;
      display: flex !important;
      flex-direction: row !important;
      align-items: center !important;
      justify-content: center !important;
      gap: 4px !important;
      border-radius: 999px !important;
      background: rgba(250, 243, 235, 0.56) !important;
      border: 1px solid rgba(90, 43, 35, 0.14) !important;
      box-shadow: 0 8px 28px rgba(90, 43, 35, 0.08), inset 0 1px 0 rgba(255, 255, 255, 0.72) !important;
      backdrop-filter: blur(20px) saturate(165%) !important;
      -webkit-backdrop-filter: blur(20px) saturate(165%) !important;
      overflow-x: auto !important;
    }
    [data-theme="dark"] nav {
      background: rgba(44, 29, 25, 0.62) !important;
      border-color: rgba(243, 229, 215, 0.16) !important;
      box-shadow: 0 8px 30px rgba(0, 0, 0, 0.32), inset 0 1px 0 rgba(255, 255, 255, 0.12) !important;
    }
    nav a {
      position: relative;
      z-index: 2;
      flex: 0 0 auto !important;
      text-align: center !important;
      padding: 9px 20px !important;
      border-radius: 999px !important;
      font-size: 13px !important;
      font-weight: 500;
      letter-spacing: -0.01em;
      border: none !important;
      color: var(--muted);
      white-space: nowrap;
      transition: color 240ms cubic-bezier(0.22, 1, 0.36, 1);
    }
    nav a:hover { color: var(--text); }
    nav a.active {
      color: var(--text);
      font-weight: 600;
      background: transparent !important;
    }
    .nav-glider {
      position: absolute !important;
      z-index: 1 !important;
      top: 5px !important;
      bottom: 5px !important;
      left: 5px !important;
      right: auto !important;
      height: auto !important;
      width: 0;
      border-radius: 999px !important;
      background: rgba(255, 255, 255, 0.72) !important;
      border: 1px solid rgba(255, 255, 255, 0.85) !important;
      box-shadow: 0 3px 12px rgba(90, 43, 35, 0.11),
                  inset 0 1.5px 0 rgba(255, 255, 255, 0.95),
                  inset 0 -1px 0 rgba(90, 43, 35, 0.06) !important;
      backdrop-filter: blur(18px) saturate(180%) !important;
      -webkit-backdrop-filter: blur(18px) saturate(180%) !important;
      transition: transform 360ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 360ms cubic-bezier(0.22, 1, 0.36, 1) !important;
      pointer-events: none;
    }
    [data-theme="dark"] .nav-glider {
      background: rgba(229, 173, 128, 0.22) !important;
      border: 1px solid rgba(243, 229, 215, 0.26) !important;
      box-shadow: 0 4px 16px rgba(0, 0, 0, 0.30),
                  inset 0 1px 0 rgba(255, 255, 255, 0.22),
                  inset 0 -1px 0 rgba(0, 0, 0, 0.18) !important;
    }
    .container, #page-skeleton {
      width: 100% !important;
      max-width: 1280px !important;
      margin: 18px auto 0 !important;
      padding: 0 28px 56px !important;
    }
    @media (max-width: 640px) {
      header { padding: 10px 14px !important; }
      nav { top: 60px !important; margin: 12px auto 4px !important; }
      nav a { padding: 8px 13px !important; font-size: 12.5px !important; }
      .container, #page-skeleton { padding: 0 14px 40px !important; }
    }

  
    /* === High-Readability Contrast + Larger AURA Logo === */
    :root {
      --text: #3E1A14 !important;
      --muted: #6E5038 !important;
      --border: rgba(62, 26, 20, 0.18) !important;
      --grid-line: rgba(62, 26, 20, 0.14) !important;
      --primary: #4A211A !important;
      --on-primary: #FAF3EB !important;
      --green: #2F5A3E !important;
      --red: #9E2A1E !important;
    }
    [data-theme="dark"] {
      --text: #FAF2E9 !important;
      --muted: #D8BEA8 !important;
      --border: rgba(250, 242, 233, 0.22) !important;
      --grid-line: rgba(250, 242, 233, 0.16) !important;
      --primary: #F0BC91 !important;
      --on-primary: #1f1411 !important;
      --green: #7EC492 !important;
      --red: #F08A7B !important;
    }
    /* Larger, crisper AURA logo in header */
    .aura-logo-mark {
      width: 44px !important;
      height: 44px !important;
      flex: 0 0 44px !important;
      border-radius: 6px;
    }
    .aura-brand-name {
      font-size: 18px !important;
      letter-spacing: 0.16em !important;
    }
    .aura-brand-sub {
      font-size: 10px !important;
      color: var(--muted) !important;
    }
    /* Ensure muted text, tabs, headers, and status badges are crisp */
    header small, nav a, table.std th, table.excel th, label {
      color: var(--muted) !important;
    }
    nav a {
      font-weight: 600 !important;
    }
    nav a.active {
      color: var(--text) !important;
      font-weight: 700 !important;
    }
    .badge.closed {
      color: var(--red) !important;
      background: rgba(158, 42, 30, 0.12) !important;
    }
    .badge.open {
      color: var(--green) !important;
      background: rgba(47, 90, 62, 0.14) !important;
    }
    input, select, textarea {
      color: var(--text) !important;
      border-bottom-color: var(--border) !important;
    }
    .theme-btn {
      color: var(--text) !important;
      border-color: var(--border) !important;
      font-weight: 600 !important;
    }

  
    /* === High-Visibility Liquid Glass Sub-Pill === */
    nav {
      background: rgba(90, 43, 35, 0.09) !important;
      border: 1px solid rgba(90, 43, 35, 0.20) !important;
      box-shadow: inset 0 1px 3px rgba(62, 26, 20, 0.08),
                  0 4px 16px rgba(62, 26, 20, 0.05) !important;
    }
    [data-theme="dark"] nav {
      background: rgba(18, 10, 8, 0.45) !important;
      border: 1px solid rgba(243, 229, 215, 0.16) !important;
      box-shadow: inset 0 1px 4px rgba(0, 0, 0, 0.45),
                  0 6px 20px rgba(0, 0, 0, 0.25) !important;
    }
    .nav-glider {
      background: linear-gradient(180deg, rgba(255, 255, 255, 0.94) 0%, rgba(250, 240, 228, 0.86) 100%) !important;
      border: 1px solid rgba(90, 43, 35, 0.26) !important;
      box-shadow: 0 3px 10px rgba(62, 26, 20, 0.16),
                  0 1px 2px rgba(62, 26, 20, 0.10),
                  inset 0 1.5px 0 rgba(255, 255, 255, 1),
                  inset 0 -1px 0 rgba(90, 43, 35, 0.10) !important;
      backdrop-filter: blur(18px) saturate(180%) !important;
      -webkit-backdrop-filter: blur(18px) saturate(180%) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: linear-gradient(180deg, rgba(229, 173, 128, 0.34) 0%, rgba(229, 173, 128, 0.18) 100%) !important;
      border: 1px solid rgba(243, 229, 215, 0.36) !important;
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.42),
                  inset 0 1px 0 rgba(255, 255, 255, 0.32),
                  inset 0 -1px 0 rgba(0, 0, 0, 0.22) !important;
    }
    nav a {
      color: var(--muted) !important;
      font-weight: 600 !important;
    }
    nav a.active {
      color: var(--text) !important;
      font-weight: 700 !important;
    }

  
    /* === 45-Degree Chamfered Corners + Top-Left Accent Line === */
    .card, .workbook, .sk-card {
      position: relative !important;
      border-radius: 0 !important;
      border: 1px solid var(--border) !important;
      clip-path: polygon(
        14px 0,
        calc(100% - 14px) 0,
        100% 14px,
        100% calc(100% - 14px),
        calc(100% - 14px) 100%,
        14px 100%,
        0 calc(100% - 14px),
        0 14px
      ) !important;
    }
    /* Diagonal 45-degree accent line hugging the top-left chamfer */
    .card::before, .workbook::before, .sk-card::before {
      content: "";
      position: absolute;
      top: 0;
      left: 0;
      width: 24px;
      height: 2px;
      background: var(--primary);
      transform: translate(-3px, 6px) rotate(-45deg);
      transform-origin: center;
      pointer-events: none;
      z-index: 5;
    }
    /* Subtle crisp chamfer on buttons & theme controls */
    button, .btn, .theme-btn {
      border-radius: 0 !important;
      clip-path: polygon(
        7px 0,
        calc(100% - 7px) 0,
        100% 7px,
        100% calc(100% - 7px),
        calc(100% - 7px) 100%,
        7px 100%,
        0 calc(100% - 7px),
        0 7px
      ) !important;
    }
    /* Keep badges & skeleton bars chamfered to match */
    .badge, .sk-box {
      border-radius: 0 !important;
      clip-path: polygon(
        4px 0,
        calc(100% - 4px) 0,
        100% 4px,
        100% calc(100% - 4px),
        calc(100% - 4px) 100%,
        4px 100%,
        0 calc(100% - 4px),
        0 4px
      ) !important;
    }

  
    /* === Centered 50% Transparent Pulsating AURA Preloader Overlay === */
    [data-theme="dark"]
    @media (prefers-reduced-motion: reduce) {
    }

  
    /* === Hexagonal Tab Pill + Hexagonal Liquid Glass Sub-Pill === */
    nav {
      border-radius: 0 !important;
      padding: 6px 18px !important;
      clip-path: polygon(
        18px 0,
        calc(100% - 18px) 0,
        100% 50%,
        calc(100% - 18px) 100%,
        18px 100%,
        0 50%
      ) !important;
    }
    nav a {
      border-radius: 0 !important;
      padding: 9px 22px !important;
      clip-path: polygon(
        14px 0,
        calc(100% - 14px) 0,
        100% 50%,
        calc(100% - 14px) 100%,
        14px 100%,
        0 50%
      ) !important;
    }
    .nav-glider {
      border-radius: 0 !important;
      clip-path: polygon(
        14px 0,
        calc(100% - 14px) 0,
        100% 50%,
        calc(100% - 14px) 100%,
        14px 100%,
        0 50%
      ) !important;
    }
    @media (max-width: 640px) {
      nav {
        padding: 5px 12px !important;
        clip-path: polygon(
          12px 0,
          calc(100% - 12px) 0,
          100% 50%,
          calc(100% - 12px) 100%,
          12px 100%,
          0 50%
        ) !important;
      }
      nav a {
        padding: 8px 14px !important;
      }
    }

  
    /* === Lighter Background Palette === */
    :root {
      --bg: #FAF6F0 !important;
      --surface: #FFFFFF !important;
      --surface-alt: rgba(229, 173, 128, 0.14) !important;
      --text: #2B120E !important;
      --muted: #5C4332 !important;
      --border: rgba(43, 18, 14, 0.14) !important;
      --grid-line: rgba(43, 18, 14, 0.11) !important;
      --primary: #4A211A !important;
      --on-primary: #FFFFFF !important;
      --green: #214D31 !important;
      --red: #8F1D14 !important;
    }
    [data-theme="dark"] {
      --bg: #221714 !important;
      --surface: #2F201B !important;
      --surface-alt: #3E2B24 !important;
      --text: #FFF8F0 !important;
      --muted: #E3CEBB !important;
      --border: rgba(255, 248, 240, 0.18) !important;
      --grid-line: rgba(255, 248, 240, 0.13) !important;
      --primary: #F2C198 !important;
      --on-primary: #1A110E !important;
      --green: #8EE0A6 !important;
      --red: #FF9485 !important;
    }

    /* === Overflowing Draggable Liquid Glass Tab Slider === */
    nav {
      overflow: visible !important;
      clip-path: none !important;
      border-radius: 999px !important;
      padding: 4px 10px !important;
      margin: 24px auto 14px !important;
      background: rgba(90, 43, 35, 0.08) !important;
      border: 1px solid rgba(90, 43, 35, 0.16) !important;
      user-select: none;
      -webkit-user-select: none;
      touch-action: pan-y;
    }
    [data-theme="dark"] nav {
      background: rgba(255, 248, 240, 0.08) !important;
      border: 1px solid rgba(255, 248, 240, 0.16) !important;
    }
    .nav-glider {
      position: absolute !important;
      z-index: 3 !important;
      top: -7px !important;
      bottom: -7px !important;
      height: auto !important;
      border-radius: 999px !important;
      clip-path: none !important;
      background: linear-gradient(180deg, rgba(255, 255, 255, 0.86) 0%, rgba(250, 244, 236, 0.62) 100%) !important;
      border: 1px solid rgba(90, 43, 35, 0.24) !important;
      box-shadow: 0 8px 22px rgba(43, 18, 14, 0.14),
                  0 2px 6px rgba(43, 18, 14, 0.08),
                  inset 0 2px 0 rgba(255, 255, 255, 0.96),
                  inset 0 -1px 0 rgba(90, 43, 35, 0.10) !important;
      backdrop-filter: blur(16px) saturate(180%) !important;
      -webkit-backdrop-filter: blur(16px) saturate(180%) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      mix-blend-mode: normal;
    }
    .nav-glider:active,
    .nav-glider.dragging {
      cursor: grabbing !important;
      box-shadow: 0 12px 28px rgba(43, 18, 14, 0.20),
                  inset 0 2px 0 rgba(255, 255, 255, 1) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: linear-gradient(180deg, rgba(242, 193, 152, 0.34) 0%, rgba(242, 193, 152, 0.16) 100%) !important;
      border: 1px solid rgba(255, 248, 240, 0.38) !important;
      box-shadow: 0 8px 24px rgba(0, 0, 0, 0.42),
                  inset 0 1.5px 0 rgba(255, 255, 255, 0.32) !important;
    }
    nav a {
      position: relative;
      z-index: 4;
      pointer-events: auto;
      padding: 9px 22px !important;
    }

  
    /* === Clear Raised Glass Lens Slider (Reference Style) === */
    nav {
      overflow: visible !important;
      padding: 4px 10px !important;
      background: rgba(90, 43, 35, 0.06) !important;
      border: 1px solid rgba(90, 43, 35, 0.14) !important;
      box-shadow: inset 0 1px 2px rgba(43, 18, 14, 0.06) !important;
    }
    [data-theme="dark"] nav {
      background: rgba(255, 248, 240, 0.06) !important;
      border: 1px solid rgba(255, 248, 240, 0.14) !important;
      box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.35) !important;
    }

    /* Completely transparent raised capsule with thick specular glass rim */
    .nav-glider {
      position: absolute !important;
      z-index: 3 !important;
      top: -8px !important;
      bottom: -8px !important;
      height: auto !important;
      border-radius: 999px !important;
      clip-path: none !important;
      background: rgba(255, 255, 255, 0.03) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.85) !important;
      box-shadow:
        /* floating elevation shadow */
        0 10px 24px rgba(43, 18, 14, 0.14),
        0 3px 8px rgba(43, 18, 14, 0.08),
        /* crisp outer hairline edge for glass thickness */
        0 0 0 1px rgba(90, 43, 35, 0.14),
        /* bright inner top/bottom rim refraction */
        inset 0 2px 3px rgba(255, 255, 255, 0.95),
        inset 0 -2px 4px rgba(90, 43, 35, 0.12),
        inset 2px 0 3px rgba(255, 255, 255, 0.65),
        inset -2px 0 3px rgba(255, 255, 255, 0.65) !important;
      backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 320ms cubic-bezier(0.22, 1, 0.36, 1),
                  box-shadow 180ms ease !important;
    }
    .nav-glider.dragging {
      cursor: grabbing !important;
      box-shadow:
        0 14px 30px rgba(43, 18, 14, 0.20),
        0 4px 10px rgba(43, 18, 14, 0.12),
        0 0 0 1px rgba(90, 43, 35, 0.20),
        inset 0 2.5px 4px rgba(255, 255, 255, 1),
        inset 0 -2.5px 5px rgba(90, 43, 35, 0.15),
        inset 2px 0 4px rgba(255, 255, 255, 0.75),
        inset -2px 0 4px rgba(255, 255, 255, 0.75) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: rgba(255, 255, 255, 0.02) !important;
      border: 1.5px solid rgba(255, 248, 240, 0.42) !important;
      box-shadow:
        0 12px 28px rgba(0, 0, 0, 0.50),
        0 0 0 1px rgba(0, 0, 0, 0.35),
        inset 0 2px 3px rgba(255, 255, 255, 0.38),
        inset 0 -2px 4px rgba(0, 0, 0, 0.35),
        inset 2px 0 3px rgba(255, 255, 255, 0.18),
        inset -2px 0 3px rgba(255, 255, 255, 0.18) !important;
    }

    /* Magnified & highlighted active tab text inside the clear lens */
    nav a {
      position: relative;
      z-index: 2;
      display: inline-flex !important;
      align-items: center;
      justify-content: center;
      padding: 9px 22px !important;
      color: var(--muted) !important;
      font-weight: 500 !important;
      transform: scale(1);
      transform-origin: center;
      transition: transform 240ms cubic-bezier(0.22, 1, 0.36, 1),
                  color 200ms ease,
                  font-weight 180ms ease !important;
    }
    nav a.active {
      color: var(--text) !important;
      font-weight: 700 !important;
      transform: scale(1.07);
      text-shadow: 0 0 0.35px currentColor;
    }

  
    /* === Clear Raised Glass Lens Slider (Reference Style) === */
    nav {
      overflow: visible !important;
      padding: 4px 10px !important;
      background: rgba(90, 43, 35, 0.06) !important;
      border: 1px solid rgba(90, 43, 35, 0.14) !important;
      box-shadow: inset 0 1px 2px rgba(43, 18, 14, 0.06) !important;
    }
    [data-theme="dark"] nav {
      background: rgba(255, 248, 240, 0.06) !important;
      border: 1px solid rgba(255, 248, 240, 0.14) !important;
      box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.35) !important;
    }

    /* Completely transparent raised capsule with thick specular glass rim */
    .nav-glider {
      position: absolute !important;
      z-index: 3 !important;
      top: -8px !important;
      bottom: -8px !important;
      height: auto !important;
      border-radius: 999px !important;
      clip-path: none !important;
      background: rgba(255, 255, 255, 0.03) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.85) !important;
      box-shadow:
        /* floating elevation shadow */
        0 10px 24px rgba(43, 18, 14, 0.14),
        0 3px 8px rgba(43, 18, 14, 0.08),
        /* crisp outer hairline edge for glass thickness */
        0 0 0 1px rgba(90, 43, 35, 0.14),
        /* bright inner top/bottom rim refraction */
        inset 0 2px 3px rgba(255, 255, 255, 0.95),
        inset 0 -2px 4px rgba(90, 43, 35, 0.12),
        inset 2px 0 3px rgba(255, 255, 255, 0.65),
        inset -2px 0 3px rgba(255, 255, 255, 0.65) !important;
      backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 320ms cubic-bezier(0.22, 1, 0.36, 1),
                  box-shadow 180ms ease !important;
    }
    .nav-glider.dragging {
      cursor: grabbing !important;
      box-shadow:
        0 14px 30px rgba(43, 18, 14, 0.20),
        0 4px 10px rgba(43, 18, 14, 0.12),
        0 0 0 1px rgba(90, 43, 35, 0.20),
        inset 0 2.5px 4px rgba(255, 255, 255, 1),
        inset 0 -2.5px 5px rgba(90, 43, 35, 0.15),
        inset 2px 0 4px rgba(255, 255, 255, 0.75),
        inset -2px 0 4px rgba(255, 255, 255, 0.75) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: rgba(255, 255, 255, 0.02) !important;
      border: 1.5px solid rgba(255, 248, 240, 0.42) !important;
      box-shadow:
        0 12px 28px rgba(0, 0, 0, 0.50),
        0 0 0 1px rgba(0, 0, 0, 0.35),
        inset 0 2px 3px rgba(255, 255, 255, 0.38),
        inset 0 -2px 4px rgba(0, 0, 0, 0.35),
        inset 2px 0 3px rgba(255, 255, 255, 0.18),
        inset -2px 0 3px rgba(255, 255, 255, 0.18) !important;
    }

    /* Magnified & highlighted active tab text inside the clear lens */
    nav a {
      position: relative;
      z-index: 2;
      display: inline-flex !important;
      align-items: center;
      justify-content: center;
      padding: 9px 22px !important;
      color: var(--muted) !important;
      font-weight: 500 !important;
      transform: scale(1);
      transform-origin: center;
      transition: transform 240ms cubic-bezier(0.22, 1, 0.36, 1),
                  color 200ms ease,
                  font-weight 180ms ease !important;
    }
    nav a.active {
      color: var(--text) !important;
      font-weight: 700 !important;
      transform: scale(1.07);
      text-shadow: 0 0 0.35px currentColor;
    }

  
    /* === Fix Collapsed Glider Sliver === */
    nav {
      position: relative !important;
      overflow: visible !important;
      display: inline-flex !important;
      align-items: center !important;
      padding: 4px 10px !important;
      margin: 24px auto 14px !important;
      left: 50%;
      transform: translateX(-50%);
    }
    .nav-glider {
      position: absolute !important;
      z-index: 3 !important;
      top: -8px !important;
      bottom: -8px !important;
      left: 0 !important;
      right: auto !important;
      height: auto !important;
      min-width: 96px;
      border-radius: 999px !important;
      background: rgba(255, 255, 255, 0.03) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.88) !important;
      box-shadow:
        0 10px 24px rgba(43, 18, 14, 0.14),
        0 3px 8px rgba(43, 18, 14, 0.08),
        0 0 0 1px rgba(90, 43, 35, 0.16),
        inset 0 2px 3px rgba(255, 255, 255, 0.96),
        inset 0 -2px 4px rgba(90, 43, 35, 0.12),
        inset 2px 0 3px rgba(255, 255, 255, 0.70),
        inset -2px 0 3px rgba(255, 255, 255, 0.70) !important;
      backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 320ms cubic-bezier(0.22, 1, 0.36, 1) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: rgba(255, 255, 255, 0.02) !important;
      border: 1.5px solid rgba(255, 248, 240, 0.45) !important;
      box-shadow:
        0 12px 28px rgba(0, 0, 0, 0.50),
        0 0 0 1px rgba(0, 0, 0, 0.35),
        inset 0 2px 3px rgba(255, 255, 255, 0.38),
        inset 0 -2px 4px rgba(0, 0, 0, 0.35) !important;
    }

  
    /* === Centered Tab Pill + Dynamic Clear Glass Sub-Pill (2-Corner Chamfer) === */
    nav {
      position: relative !important;
      left: auto !important;
      transform: none !important;
      display: flex !important;
      width: fit-content !important;
      max-width: calc(100vw - 32px) !important;
      margin: 20px auto 18px !important;
      padding: 4px !important;
      align-items: center !important;
      justify-content: center !important;
      gap: 2px !important;
      overflow: visible !important;
      border-radius: 0 !important;
      clip-path: polygon(
        12px 0, 100% 0,
        100% calc(100% - 12px), calc(100% - 12px) 100%,
        0 100%, 0 12px
      ) !important;
      background: rgba(90, 43, 35, 0.08) !important;
      border: 1px solid rgba(90, 43, 35, 0.18) !important;
      box-shadow: inset 0 1px 2px rgba(43, 18, 14, 0.06) !important;
    }
    [data-theme="dark"] nav {
      background: rgba(255, 248, 240, 0.07) !important;
      border: 1px solid rgba(255, 248, 240, 0.18) !important;
    }
    nav a {
      position: relative !important;
      z-index: 2 !important;
      display: inline-flex !important;
      align-items: center !important;
      justify-content: center !important;
      padding: 9px 20px !important;
      border-radius: 0 !important;
      clip-path: none !important;
      color: var(--muted) !important;
      font-weight: 600 !important;
      white-space: nowrap !important;
      transform: scale(1);
      transition: transform 200ms cubic-bezier(0.22, 1, 0.36, 1), color 180ms ease !important;
    }
    nav a.active {
      color: var(--text) !important;
      font-weight: 700 !important;
      transform: scale(1.04);
      background: transparent !important;
    }
    .nav-glider {
      position: absolute !important;
      z-index: 3 !important;
      top: 0 !important;
      bottom: 0 !important;
      left: 0 !important;
      right: auto !important;
      height: 100% !important;
      min-width: 0 !important;
      border-radius: 0 !important;
      clip-path: polygon(
        10px 0, 100% 0,
        100% calc(100% - 10px), calc(100% - 10px) 100%,
        0 100%, 0 10px
      ) !important;
      background: rgba(255, 255, 255, 0.10) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.90) !important;
      box-shadow:
        0 6px 18px rgba(43, 18, 14, 0.14),
        0 0 0 1px rgba(90, 43, 35, 0.18),
        inset 0 2px 3px rgba(255, 255, 255, 0.95),
        inset 0 -2px 3px rgba(90, 43, 35, 0.12) !important;
      backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.06) saturate(1.15) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      transition: transform 280ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 280ms cubic-bezier(0.22, 1, 0.36, 1) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: rgba(255, 255, 255, 0.05) !important;
      border: 1.5px solid rgba(255, 248, 240, 0.45) !important;
      box-shadow:
        0 8px 22px rgba(0, 0, 0, 0.48),
        0 0 0 1px rgba(0, 0, 0, 0.32),
        inset 0 2px 3px rgba(255, 255, 255, 0.38),
        inset 0 -2px 4px rgba(0, 0, 0, 0.32) !important;
    }

  
    /* === FINAL CLEAN NAV: Centered Above Cards + Visible 2-Corner Chamfered Glass Sub-Pill === */
    .container {
      margin-top: 8px !important;
    }
    nav {
      position: relative !important;
      top: auto !important;
      left: auto !important;
      transform: none !important;
      display: flex !important;
      flex-direction: row !important;
      align-items: center !important;
      justify-content: center !important;
      width: fit-content !important;
      max-width: calc(100vw - 32px) !important;
      height: auto !important;
      margin: 22px auto 20px !important;
      padding: 5px !important;
      gap: 4px !important;
      overflow: visible !important;
      border-radius: 0 !important;
      clip-path: polygon(
        12px 0, 100% 0,
        100% calc(100% - 12px), calc(100% - 12px) 100%,
        0 100%, 0 12px
      ) !important;
      background: rgba(90, 43, 35, 0.10) !important;
      border: 1px solid rgba(43, 18, 14, 0.22) !important;
      box-shadow: inset 0 1px 3px rgba(43, 18, 14, 0.08) !important;
      z-index: 20 !important;
    }
    [data-theme="dark"] nav {
      background: rgba(255, 248, 240, 0.09) !important;
      border: 1px solid rgba(255, 248, 240, 0.22) !important;
      box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.45) !important;
    }
    nav a {
      position: relative !important;
      z-index: 3 !important;
      flex: 0 0 auto !important;
      display: inline-flex !important;
      align-items: center !important;
      justify-content: center !important;
      padding: 10px 22px !important;
      margin: 0 !important;
      border: none !important;
      border-radius: 0 !important;
      clip-path: none !important;
      background: transparent !important;
      color: var(--muted) !important;
      font-size: 13px !important;
      font-weight: 600 !important;
      white-space: nowrap !important;
      text-decoration: none !important;
      transition: color 180ms ease, transform 180ms ease !important;
    }
    nav a:hover {
      color: var(--text) !important;
    }
    nav a.active {
      color: var(--text) !important;
      font-weight: 800 !important;
      background: transparent !important;
      transform: scale(1.03);
    }
    /* Clear raised glass sub-pill with 2-corner chamfer */
    .nav-glider {
      position: absolute !important;
      z-index: 2 !important;
      top: 4px !important;
      bottom: 4px !important;
      left: 0 !important;
      right: auto !important;
      height: auto !important;
      min-width: 0 !important;
      border-radius: 0 !important;
      clip-path: polygon(
        10px 0, 100% 0,
        100% calc(100% - 10px), calc(100% - 10px) 100%,
        0 100%, 0 10px
      ) !important;
      background: linear-gradient(
        180deg,
        rgba(255, 255, 255, 0.92) 0%,
        rgba(250, 242, 232, 0.72) 100%
      ) !important;
      border: 1.5px solid rgba(43, 18, 14, 0.30) !important;
      box-shadow:
        0 4px 12px rgba(43, 18, 14, 0.14),
        inset 0 2px 0 rgba(255, 255, 255, 1),
        inset 0 -1px 0 rgba(43, 18, 14, 0.12) !important;
      backdrop-filter: blur(8px) saturate(160%) !important;
      -webkit-backdrop-filter: blur(8px) saturate(160%) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      transition: transform 280ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 280ms cubic-bezier(0.22, 1, 0.36, 1) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: linear-gradient(
        180deg,
        rgba(242, 193, 152, 0.36) 0%,
        rgba(242, 193, 152, 0.18) 100%
      ) !important;
      border: 1.5px solid rgba(255, 248, 240, 0.45) !important;
      box-shadow:
        0 6px 16px rgba(0, 0, 0, 0.45),
        inset 0 1.5px 0 rgba(255, 255, 255, 0.38) !important;
    }

  
    /* === Unclipped 2-Corner Chamfer Track + 4px Overflowing Glass Sub-Pill === */
    nav {
      position: relative !important;
      display: flex !important;
      width: fit-content !important;
      margin: 24px auto 22px !important;
      padding: 4px !important;
      background: transparent !important;
      border: none !important;
      box-shadow: none !important;
      clip-path: none !important;
      overflow: visible !important;
      z-index: 20 !important;
    }
    /* Put the 2-corner chamfered track on ::before so it never clips .nav-glider */
    nav::before {
      content: "";
      position: absolute;
      inset: 0;
      z-index: 1;
      background: rgba(90, 43, 35, 0.10);
      border: 1px solid rgba(43, 18, 14, 0.22);
      box-shadow: inset 0 1px 3px rgba(43, 18, 14, 0.08);
      clip-path: polygon(
        12px 0, 100% 0,
        100% calc(100% - 12px), calc(100% - 12px) 100%,
        0 100%, 0 12px
      );
      pointer-events: none;
    }
    [data-theme="dark"] nav::before {
      background: rgba(255, 248, 240, 0.09);
      border: 1px solid rgba(255, 248, 240, 0.22);
      box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.45);
    }
    nav a {
      position: relative !important;
      z-index: 3 !important;
    }
    .nav-glider {
      position: absolute !important;
      z-index: 2 !important;
      top: -4px !important;
      bottom: -4px !important;
      height: auto !important;
      clip-path: polygon(
        10px 0, 100% 0,
        100% calc(100% - 10px), calc(100% - 10px) 100%,
        0 100%, 0 10px
      ) !important;
      background: linear-gradient(
        180deg,
        rgba(255, 255, 255, 0.90) 0%,
        rgba(250, 242, 232, 0.68) 100%
      ) !important;
      border: 1.5px solid rgba(43, 18, 14, 0.30) !important;
      box-shadow:
        0 6px 16px rgba(43, 18, 14, 0.16),
        inset 0 2px 0 rgba(255, 255, 255, 1),
        inset 0 -1px 0 rgba(43, 18, 14, 0.12) !important;
      backdrop-filter: blur(8px) saturate(165%) !important;
      -webkit-backdrop-filter: blur(8px) saturate(165%) !important;
    }
    [data-theme="dark"] .nav-glider {
      background: linear-gradient(
        180deg,
        rgba(242, 193, 152, 0.38) 0%,
        rgba(242, 193, 152, 0.18) 100%
      ) !important;
      border: 1.5px solid rgba(255, 248, 240, 0.45) !important;
      box-shadow:
        0 8px 18px rgba(0, 0, 0, 0.48),
        inset 0 1.5px 0 rgba(255, 255, 255, 0.38) !important;
    }

  
    /* === Remove Dark Mode & Make 4px Overflowing Glass Sub-Pill Clearly Visible === */
    #theme-toggle, .theme-btn[onclick*="Theme"] { display: none !important; }
    nav {
      position: relative !important;
      display: flex !important;
      width: fit-content !important;
      margin: 26px auto 24px !important;
      padding: 4px !important;
      background: transparent !important;
      border: none !important;
      box-shadow: none !important;
      clip-path: none !important;
      overflow: visible !important;
      z-index: 20 !important;
    }
    nav::before {
      content: "";
      position: absolute;
      inset: 0;
      z-index: 1;
      background: rgba(90, 43, 35, 0.11);
      border: 1px solid rgba(43, 18, 14, 0.24);
      box-shadow: inset 0 1px 3px rgba(43, 18, 14, 0.10);
      clip-path: polygon(
        12px 0, 100% 0,
        100% calc(100% - 12px), calc(100% - 12px) 100%,
        0 100%, 0 12px
      );
      pointer-events: none;
    }
    nav a {
      position: relative !important;
      z-index: 3 !important;
    }
    .nav-glider {
      position: absolute !important;
      z-index: 2 !important;
      top: -5px !important;
      bottom: -5px !important;
      height: auto !important;
      clip-path: polygon(
        10px 0, 100% 0,
        100% calc(100% - 10px), calc(100% - 10px) 100%,
        0 100%, 0 10px
      ) !important;
      background: linear-gradient(
        180deg,
        rgba(255, 255, 255, 0.96) 0%,
        rgba(245, 232, 218, 0.92) 100%
      ) !important;
      border: 2px solid #4A211A !important;
      box-shadow:
        0 6px 16px rgba(43, 18, 14, 0.22),
        inset 0 2px 0 rgba(255, 255, 255, 1),
        inset 0 -2px 0 rgba(74, 33, 26, 0.14) !important;
      pointer-events: auto !important;
      cursor: grab !important;
    }

  
    /* === Clear Glass Magnified Overflow Slider (No Preloader) === */
    nav {
      position: relative !important;
      display: flex !important;
      flex-direction: row !important;
      align-items: center !important;
      justify-content: center !important;
      width: fit-content !important;
      max-width: calc(100vw - 32px) !important;
      margin: 26px auto 22px !important;
      padding: 4px 8px !important;
      gap: 2px !important;
      background: rgba(90, 43, 35, 0.08) !important;
      border: 1px solid rgba(43, 18, 14, 0.16) !important;
      border-radius: 999px !important;
      clip-path: none !important;
      overflow: visible !important;
      z-index: 20 !important;
    }
    nav a {
      position: relative !important;
      z-index: 2 !important;
      display: inline-flex !important;
      align-items: center !important;
      justify-content: center !important;
      padding: 9px 22px !important;
      color: #5C4332 !important;
      font-size: 13px !important;
      font-weight: 500 !important;
      white-space: nowrap !important;
      border: none !important;
      background: transparent !important;
      transform: scale(1);
      transition: transform 220ms cubic-bezier(0.22, 1, 0.36, 1), color 180ms ease !important;
    }
    nav a.active {
      color: #2B120E !important;
      font-weight: 700 !important;
      transform: scale(1.07);
    }
    .nav-glider {
      position: absolute !important;
      z-index: 3 !important;
      top: -6px !important;
      bottom: -6px !important;
      left: 0 !important;
      right: auto !important;
      height: auto !important;
      border-radius: 999px !important;
      clip-path: none !important;
      background: rgba(255, 255, 255, 0.06) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.90) !important;
      box-shadow:
        0 8px 20px rgba(43, 18, 14, 0.14),
        0 0 0 1px rgba(90, 43, 35, 0.16),
        inset 0 2px 3px rgba(255, 255, 255, 0.96),
        inset 0 -2px 3px rgba(90, 43, 35, 0.12),
        inset 2px 0 3px rgba(255, 255, 255, 0.65),
        inset -2px 0 3px rgba(255, 255, 255, 0.65) !important;
      backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      transition: transform 280ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 280ms cubic-bezier(0.22, 1, 0.36, 1) !important;
    }

  
    .nav-glider {
      box-sizing: border-box !important;
      min-width: 80px !important;
      display: block !important;
      top: -6px !important;
      bottom: -6px !important;
      left: 0 !important;
      right: auto !important;
      height: auto !important;
    }

  
    /* === Show #page-skeleton in place of .container (not at bottom) === */
    #page-skeleton {
      display: none;
      width: 100% !important;
      max-width: 1280px !important;
      margin: 18px auto 0 !important;
      padding: 0 28px 56px !important;
    }
    body.is-loading .container {
      display: none !important;
    }
    body.is-loading #page-skeleton {
      display: block !important;
    }

  
    /* === Show #page-skeleton in place of .container (not at bottom) === */
    #page-skeleton {
      display: none;
      width: 100% !important;
      max-width: 1280px !important;
      margin: 18px auto 0 !important;
      padding: 0 28px 56px !important;
    }
    body.is-loading .container {
      display: none !important;
    }
    body.is-loading #page-skeleton {
      display: block !important;
    }

  
    /* === Fix Ghost Track + Full-Width Clear Glass Overflow Slider === */
    nav::before, nav::after {
      content: none !important;
      display: none !important;
    }
    nav {
      position: relative !important;
      display: flex !important;
      flex-direction: row !important;
      align-items: center !important;
      justify-content: center !important;
      width: fit-content !important;
      max-width: calc(100vw - 32px) !important;
      margin: 26px auto 22px !important;
      padding: 4px 6px !important;
      gap: 2px !important;
      background: rgba(90, 43, 35, 0.08) !important;
      border: 1px solid rgba(43, 18, 14, 0.16) !important;
      border-radius: 999px !important;
      clip-path: none !important;
      overflow: visible !important;
      z-index: 20 !important;
    }
    nav a {
      position: relative !important;
      z-index: 2 !important;
      display: inline-flex !important;
      align-items: center !important;
      justify-content: center !important;
      padding: 9px 22px !important;
      color: #5C4332 !important;
      font-size: 13px !important;
      font-weight: 500 !important;
      white-space: nowrap !important;
      border: none !important;
      background: transparent !important;
      transform: scale(1);
      transition: transform 220ms cubic-bezier(0.22, 1, 0.36, 1), color 180ms ease !important;
    }
    nav a.active {
      color: #2B120E !important;
      font-weight: 700 !important;
      transform: scale(1.06);
    }
    .nav-glider {
      position: absolute !important;
      z-index: 3 !important;
      top: -6px !important;
      bottom: -6px !important;
      left: 0 !important;
      right: auto !important;
      height: auto !important;
      min-width: 0 !important;
      border-radius: 999px !important;
      clip-path: none !important;
      background: rgba(255, 255, 255, 0.06) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.90) !important;
      box-shadow:
        0 8px 20px rgba(43, 18, 14, 0.14),
        0 0 0 1px rgba(90, 43, 35, 0.16),
        inset 0 2px 3px rgba(255, 255, 255, 0.96),
        inset 0 -2px 3px rgba(90, 43, 35, 0.12),
        inset 2px 0 3px rgba(255, 255, 255, 0.65),
        inset -2px 0 3px rgba(255, 255, 255, 0.65) !important;
      backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
      pointer-events: auto !important;
      cursor: grab !important;
      transition: transform 260ms cubic-bezier(0.22, 1, 0.36, 1),
                  width 260ms cubic-bezier(0.22, 1, 0.36, 1) !important;
    }

  
    /* === Pure CSS Clear Glass Magnified Overflow Capsule (Zero Collapse) === */
    .nav-glider {
      display: none !important;
    }
    nav::before, nav::after {
      content: none !important;
      display: none !important;
    }
    nav {
      position: relative !important;
      display: flex !important;
      flex-direction: row !important;
      align-items: center !important;
      justify-content: center !important;
      width: fit-content !important;
      max-width: calc(100vw - 32px) !important;
      margin: 26px auto 22px !important;
      padding: 4px 6px !important;
      gap: 2px !important;
      background: rgba(90, 43, 35, 0.08) !important;
      border: 1px solid rgba(43, 18, 14, 0.16) !important;
      border-radius: 999px !important;
      clip-path: none !important;
      overflow: visible !important;
      z-index: 20 !important;
    }
    nav a {
      position: relative !important;
      z-index: 2 !important;
      display: inline-flex !important;
      align-items: center !important;
      justify-content: center !important;
      padding: 9px 22px !important;
      margin: 0 !important;
      color: #5C4332 !important;
      font-size: 13px !important;
      font-weight: 500 !important;
      white-space: nowrap !important;
      border: none !important;
      border-radius: 999px !important;
      background: transparent !important;
      clip-path: none !important;
      text-decoration: none !important;
    }
    nav a.active {
      z-index: 4 !important;
      color: #2B120E !important;
      font-weight: 700 !important;
      padding: 15px 24px !important;
      margin: -6px 0 !important;
      transform: scale(1.04);
      background: rgba(255, 255, 255, 0.10) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.92) !important;
      box-shadow:
        0 8px 20px rgba(43, 18, 14, 0.14),
        0 0 0 1px rgba(90, 43, 35, 0.16),
        inset 0 2px 3px rgba(255, 255, 255, 0.96),
        inset 0 -2px 3px rgba(90, 43, 35, 0.12),
        inset 2px 0 3px rgba(255, 255, 255, 0.65),
        inset -2px 0 3px rgba(255, 255, 255, 0.65) !important;
      backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
    }

  
    /* === Pure CSS Clear Glass Magnified Overflow Capsule (Zero Collapse) === */
    .nav-glider {
      display: none !important;
    }
    nav::before, nav::after {
      content: none !important;
      display: none !important;
    }
    nav {
      position: relative !important;
      display: flex !important;
      flex-direction: row !important;
      align-items: center !important;
      justify-content: center !important;
      width: fit-content !important;
      max-width: calc(100vw - 32px) !important;
      margin: 26px auto 22px !important;
      padding: 4px 6px !important;
      gap: 2px !important;
      background: rgba(90, 43, 35, 0.08) !important;
      border: 1px solid rgba(43, 18, 14, 0.16) !important;
      border-radius: 999px !important;
      clip-path: none !important;
      overflow: visible !important;
      z-index: 20 !important;
    }
    nav a {
      position: relative !important;
      z-index: 2 !important;
      display: inline-flex !important;
      align-items: center !important;
      justify-content: center !important;
      padding: 9px 22px !important;
      margin: 0 !important;
      color: #5C4332 !important;
      font-size: 13px !important;
      font-weight: 500 !important;
      white-space: nowrap !important;
      border: none !important;
      border-radius: 999px !important;
      background: transparent !important;
      clip-path: none !important;
      text-decoration: none !important;
    }
    nav a.active {
      z-index: 4 !important;
      color: #2B120E !important;
      font-weight: 700 !important;
      padding: 15px 24px !important;
      margin: -6px 0 !important;
      transform: scale(1.04);
      background: rgba(255, 255, 255, 0.10) !important;
      border: 1.5px solid rgba(255, 255, 255, 0.92) !important;
      box-shadow:
        0 8px 20px rgba(43, 18, 14, 0.14),
        0 0 0 1px rgba(90, 43, 35, 0.16),
        inset 0 2px 3px rgba(255, 255, 255, 0.96),
        inset 0 -2px 3px rgba(90, 43, 35, 0.12),
        inset 2px 0 3px rgba(255, 255, 255, 0.65),
        inset -2px 0 3px rgba(255, 255, 255, 0.65) !important;
      backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
      -webkit-backdrop-filter: blur(0.6px) contrast(1.08) saturate(1.15) !important;
    }

  </style>
</head>
<body>
  <header>
    <a class="aura-brand" href="/">
      <img src="/aura-logo.svg" class="aura-logo-mark" alt="AURA Logo">
      <span class="aura-brand-text">
        <span class="aura-brand-name">AURA</span>
        <span class="aura-brand-sub">Attendance Terminal</span>
      </span>
    </a>
    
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

<div id="page-skeleton" aria-hidden="true">
  <div class="sk-row">
    <div class="sk-card"><div class="sk-box sk-stat"></div></div>
    <div class="sk-card"><div class="sk-box sk-stat"></div></div>
    <div class="sk-card"><div class="sk-box sk-stat"></div></div>
  </div>
  <div class="sk-card">
    <div class="sk-box sk-h"></div>
    <div class="sk-box sk-l"></div>
    <div class="sk-box sk-l"></div>
    <div class="sk-box sk-l short"></div>
  </div>
  <div class="sk-card">
    <div class="sk-box sk-h"></div>
    <div class="sk-box sk-l"></div>
    <div class="sk-box sk-l short"></div>
  </div>
</div>
<script>
(function() {
  var nav = document.querySelector("nav");
  if (!nav) return;

  // Insert floating glassy glider pill
  var glider = document.createElement("div");
  glider.className = "nav-glider";
  nav.insertBefore(glider, nav.firstChild);

  function moveGlider(el, instant) {
    if (!el) return;
    if (instant) glider.style.transition = "none";
    glider.style.height = "";
    glider.style.width = el.offsetWidth + "px";
    glider.style.transform = "translateX(" + (el.offsetLeft - 5) + "px)";
    if (instant) {
      glider.offsetHeight;
      glider.style.transition = "";
    }
  }

  var active = nav.querySelector("a.active");
  moveGlider(active, true);
  window.addEventListener("resize", function() {
    moveGlider(nav.querySelector("a.active"), true);
  });

  // Fluid tab switch + skeleton preloader while next page loads
  nav.querySelectorAll("a").forEach(function(link) {
    link.addEventListener("click", function(e) {
      if (link.classList.contains("active")) return;
      var href = link.getAttribute("href");
      if (!href || href.startsWith("#")) return;
      e.preventDefault();
      nav.querySelectorAll("a").forEach(function(a) { a.classList.remove("active"); });
      link.classList.add("active");
      moveGlider(link, false);
      document.body.classList.add("is-loading");
      setTimeout(function() { window.location.href = href; }, 160);
    });
  });

  // Hide skeleton cleanly if user hits Browser Back/Forward (bfcache)
  window.addEventListener("pageshow", function() {
    document.body.classList.remove("is-loading");
    moveGlider(nav.querySelector("a.active"), true);
  });
})();
</script>

<script>
(function() {
  var nav = document.querySelector("nav");
  if (!nav) return;
  var glider = nav.querySelector(".nav-glider");
  var links = Array.prototype.slice.call(nav.querySelectorAll("a"));
  if (!glider || links.length === 0) return;

  var dragging = false;
  var startX = 0;
  var startLeft = 0;
  var currentLeft = 0;
  var minLeft = 0;
  var maxLeft = 0;

  function getBounds() {
    var first = links[0];
    var last = links[links.length - 1];
    minLeft = first.offsetLeft;
    maxLeft = last.offsetLeft + last.offsetWidth - glider.offsetWidth;
  }

  function findNearestLink(centerX) {
    var best = links[0];
    var bestDist = Infinity;
    links.forEach(function(a) {
      var c = a.offsetLeft + a.offsetWidth / 2;
      var d = Math.abs(centerX - c);
      if (d < bestDist) {
        bestDist = d;
        best = a;
      }
    });
    return best;
  }

  function onDown(e) {
    dragging = true;
    glider.classList.add("dragging");
    glider.style.transition = "none";
    var navRect = nav.getBoundingClientRect();
    var gliderRect = glider.getBoundingClientRect();
    startX = e.clientX;
    startLeft = gliderRect.left - navRect.left;
    currentLeft = startLeft;
    getBounds();
    if (glider.setPointerCapture) glider.setPointerCapture(e.pointerId);
    e.preventDefault();
  }

  function onMove(e) {
    if (!dragging) return;
    var dx = e.clientX - startX;
    currentLeft = Math.max(minLeft, Math.min(maxLeft, startLeft + dx));
    glider.style.transform = "translateX(" + (currentLeft - 5) + "px)";
    var target = findNearestLink(currentLeft + glider.offsetWidth / 2);
    links.forEach(function(a) { a.classList.toggle("active", a === target); });
  }

  function onUp(e) {
    if (!dragging) return;
    dragging = false;
    glider.classList.remove("dragging");
    glider.style.transition = "";
    var target = findNearestLink(currentLeft + glider.offsetWidth / 2);
    glider.style.width = target.offsetWidth + "px";
    glider.style.transform = "translateX(" + (target.offsetLeft - 5) + "px)";
    var href = target.getAttribute("href");
    var isCurrent = window.location.href.indexOf(href) !== -1 && target.classList.contains("active");
    if (href && !href.startsWith("#") && Math.abs(e.clientX - startX) > 6) {
      document.body.classList.add("is-loading");
      var pre = document.getElementById("aura-preloader");
      if (pre) pre.classList.add("show");
      setTimeout(function() { window.location.href = href; }, 160);
    }
  }

  glider.addEventListener("pointerdown", onDown);
  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
  window.addEventListener("pointercancel", onUp);
})();
</script>

<script>
(function() {
  function syncGlider() {
    var nav = document.querySelector("nav");
    if (!nav) return;
    var glider = nav.querySelector(".nav-glider");
    var active = nav.querySelector("a.active");
    if (!glider || !active) return;
    var navRect = nav.getBoundingClientRect();
    var actRect = active.getBoundingClientRect();
    if (actRect.width < 10) return;
    glider.style.width = Math.round(actRect.width + 12) + "px";
    glider.style.transform = "translateX(" + Math.round(actRect.left - navRect.left - 6) + "px)";
  }
  window.addEventListener("load", syncGlider);
  window.addEventListener("resize", syncGlider);
  window.addEventListener("pageshow", function() { setTimeout(syncGlider, 30); });
  setTimeout(syncGlider, 50);
  setTimeout(syncGlider, 250);
})();
</script>

<script>
(function() {
  function syncGliderExact(instant) {
    var nav = document.querySelector("nav");
    if (!nav) return;
    var glider = nav.querySelector(".nav-glider");
    var active = nav.querySelector("a.active");
    if (!glider || !active) return;
    if (instant) glider.style.transition = "none";
    glider.style.width = active.offsetWidth + "px";
    glider.style.transform = "translateX(" + active.offsetLeft + "px)";
    if (instant) {
      glider.offsetHeight;
      glider.style.transition = "";
    }
  }
  window.addEventListener("DOMContentLoaded", function() { syncGliderExact(true); });
  window.addEventListener("load", function() { syncGliderExact(true); });
  window.addEventListener("resize", function() { syncGliderExact(true); });
  window.addEventListener("pageshow", function() { setTimeout(function() { syncGliderExact(true); }, 20); });
  setTimeout(function() { syncGliderExact(true); }, 60);
})();
</script>

<script>
(function() {
  function updateNavGlider(instant) {
    var nav = document.querySelector("nav");
    if (!nav) return;
    var glider = nav.querySelector(".nav-glider");
    if (!glider) {
      glider = document.createElement("div");
      glider.className = "nav-glider";
      nav.insertBefore(glider, nav.firstChild);
    }
    var active = nav.querySelector("a.active");
    if (!active) return;
    if (instant) glider.style.transition = "none";
    glider.style.width = active.offsetWidth + "px";
    glider.style.transform = "translateX(" + active.offsetLeft + "px)";
    if (instant) {
      glider.offsetHeight;
      glider.style.transition = "";
    }
  }
  window.addEventListener("DOMContentLoaded", function() { updateNavGlider(true); });
  window.addEventListener("load", function() { updateNavGlider(true); });
  window.addEventListener("resize", function() { updateNavGlider(true); });
  setTimeout(function() { updateNavGlider(true); }, 80);
})();
</script>

<script>
(function() {
  function fitGliderToActive() {
    var nav = document.querySelector("nav");
    if (!nav) return;
    var glider = nav.querySelector(".nav-glider");
    var active = nav.querySelector("a.active");
    if (!glider) {
      glider = document.createElement("div");
      glider.className = "nav-glider";
      nav.insertBefore(glider, nav.firstChild);
    }
    if (!active) return;
    var navRect = nav.getBoundingClientRect();
    var actRect = active.getBoundingClientRect();
    if (actRect.width < 20) return;
    glider.style.width = Math.round(actRect.width) + "px";
    glider.style.transform = "translateX(" + Math.round(actRect.left - navRect.left) + "px)";
  }

  window.addEventListener("DOMContentLoaded", fitGliderToActive);
  window.addEventListener("load", fitGliderToActive);
  window.addEventListener("resize", fitGliderToActive);
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(fitGliderToActive);
  }
  setTimeout(fitGliderToActive, 50);
  setTimeout(fitGliderToActive, 200);
  setTimeout(fitGliderToActive, 500);
})();
</script>

<script>
(function() {
  function snapGlider() {
    var nav = document.querySelector("nav");
    if (!nav) return;
    var g = nav.querySelector(".nav-glider");
    var a = nav.querySelector("a.active");
    if (!g || !a) return;
    g.style.setProperty("width", a.offsetWidth + "px", "important");
    g.style.setProperty("transform", "translateX(" + a.offsetLeft + "px)", "important");
  }
  window.addEventListener("DOMContentLoaded", snapGlider);
  window.addEventListener("load", snapGlider);
  window.addEventListener("resize", snapGlider);
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(snapGlider);
  }
  setTimeout(snapGlider, 60);
  setTimeout(snapGlider, 250);
})();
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
    :root {
      --bg: #F3E5D7;
      --card: #FAF3EB;
      --text: #5A2B23;
      --muted: #9C7E65;
      --border: rgba(90, 43, 35, 0.12);
      --primary: #5A2B23;
      --on-primary: #F3E5D7;
      --green: #4A6B53;
    }
    [data-theme="dark"] {
      --bg: #1f1411;
      --card: #2c1d19;
      --text: #F3E5D7;
      --muted: #C4A68E;
      --border: rgba(243, 229, 215, 0.12);
      --primary: #E5AD80;
      --on-primary: #1f1411;
      --green: #6B9476;
    }
    * { box-sizing: border-box; }
    body {
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      max-width: 420px;
      margin: 40px auto;
      padding: 0 20px;
      background: var(--bg);
      color: var(--text);
      font-size: 14px;
      line-height: 1.5;
    }
    .card {
      background: var(--card);
      padding: 28px 26px;
      border-radius: 4px;
      border: 1px solid var(--border);
    }
    h2 { margin: 0 0 8px; font-size: 19px; font-weight: 600; letter-spacing: -0.02em; }
    h4 { margin: 18px 0 8px; font-size: 11px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--muted); }
    label { display: block; font-size: 11px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--muted); margin-top: 14px; }
    a { color: var(--muted); text-decoration: none; font-size: 13px; }
    a:hover { color: var(--text); }
    select, input, button {
      width: 100%;
      padding: 10px 4px;
      margin: 6px 0 12px;
      font-size: 14px;
      background: transparent;
      color: var(--text);
      border: none;
      border-bottom: 1.5px solid var(--border);
      outline: none;
    }
    select:focus, input:focus { border-bottom-color: var(--primary); }
    button {
      background: var(--primary);
      color: var(--on-primary);
      border: 1px solid var(--primary);
      border-radius: 3px;
      padding: 10px 14px;
      font-size: 13.5px;
      font-weight: 600;
      cursor: pointer;
    }
    button[style*="background:#475569"] {
      background: transparent !important;
      color: var(--text) !important;
      border: 1px solid var(--border) !important;
    }
    .saved { background: var(--green); color: #F3E5D7; border-color: var(--green); margin: 6px 0; }
    hr { border: none; border-top: 1px solid var(--border); margin: 20px 0; }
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
