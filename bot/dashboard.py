"""Authenticated local dashboard. No raw Signal API exposed to the browser."""
import base64
import hashlib
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone

import requests
from flask import Flask, Response, abort, jsonify, redirect, render_template, request, url_for
from waitress import serve

import store
from app import API, MODEL, COMPUTE, DEVICE, NUMBER, TOKEN_FILE, healthy

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16384

def password():
    return os.getenv("DASHBOARD_PASSWORD") or TOKEN_FILE.read_text().strip()

def csrf():
    return hmac.new(password().encode(), b"signal-dashboard-actions", hashlib.sha256).hexdigest()

@app.before_request
def auth():
    if request.path in ("/healthz", "/readyz"):
        return
    credentials = request.authorization
    if not credentials or credentials.username != "admin" or not hmac.compare_digest((credentials.password or "").encode(), password().encode()):
        return Response("Dashboard authentication required", 401, {"WWW-Authenticate": 'Basic realm="Signal Transcriber"'})
    if request.method == "POST" and not hmac.compare_digest(request.form.get("csrf", ""), csrf()):
        abort(403)

@app.after_request
def headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response

@app.template_filter("utc")
def utc(value):
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (TypeError, ValueError, OverflowError):
        return "—"

def snapshot():
    roles = store.runtime()
    counts, rows = store.overview()
    pong = float(store.meta("last_pong") or 0)
    rpc = float(store.meta("last_rpc") or 0)
    receiver = roles.get("receiver", {})
    ready = healthy() and receiver.get("state") == "connected" and time.time() - pong < 45 and time.time() - rpc < 90
    return {
        "ready": ready, "live": healthy(), "roles": roles, "counts": counts,
        "last_pong": utc(pong) if pong else "Never",
        "last_rpc": utc(rpc) if rpc else "Never",
        "last_event": utc(store.meta("last_event")), "last_success": utc(store.meta("last_success")),
        "started": utc(store.meta("started")), "accounts": json.loads(store.meta("accounts") or "[]"),
    }, rows

@app.get("/healthz")
def health():
    ok = healthy()
    return jsonify({"status": "ok" if ok else "unhealthy"}), 200 if ok else 503

@app.get("/readyz")
def readiness():
    status, _ = snapshot()
    return jsonify({"status": "ready" if status["ready"] else "not ready"}), 200 if status["ready"] else 503

@app.get("/api/status")
def status():
    data, _ = snapshot()
    return jsonify(data)

def page(qr=None, notice=None):
    data, rows = snapshot()
    return render_template("dashboard.html", data=data, jobs=rows, config=store.settings(),
                           csrf=csrf(), model=MODEL, device=DEVICE, compute=COMPUTE, qr=qr, notice=notice)

@app.get("/")
def home():
    return page()

@app.post("/settings")
def settings():
    config = store.settings()
    account = request.form.get("account", "").strip()
    language = request.form.get("language", "").strip().lower()
    prefix = request.form.get("prefix", "").strip()
    if (account and not NUMBER.fullmatch(account)) or (language and not re.fullmatch(r"[a-z]{2,3}", language)) or not prefix or len(prefix) > 150:
        return page(notice="Invalid account, language or prefix."), 400
    config.update(account=account, language=language, prefix=prefix,
                  **{name: name in request.form for name in ("translate", "groups", "paused", "history")})
    store.save_settings(config)
    if not config["history"]:
        store.prune(False)
    return redirect(url_for("home"), 303)

@app.post("/pair")
def pair():
    try:
        response = requests.get(API + "/v1/qrcodelink", params={"device_name": "Signal Transcriber"}, timeout=(5, 25))
        response.raise_for_status()
        raw = response.content
        if len(raw) > 1024 * 1024:
            raise ValueError("Unexpected QR size")
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif raw.startswith(b"\xff\xd8"):
            mime = "image/jpeg"
        else:
            raise ValueError("Unexpected QR response")
        return page(qr=f"data:{mime};base64," + base64.b64encode(raw).decode(),
                    notice="Scan once using Signal > Settings > Linked devices. Then return to the overview.")
    except (requests.RequestException, ValueError):
        return page(notice="Pairing QR could not be generated. Check Signal API logs and try again."), 502

@app.post("/jobs/<key>/<action>")
def job_action(key, action):
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        abort(404)
    if action == "retry":
        if request.form.get("confirm") != "yes":
            abort(400)
        store.retry(key)
    elif action == "discard":
        store.discard(key)
    else:
        abort(404)
    return redirect(url_for("home"), 303)

@app.post("/restart")
def restart():
    store.meta("restart", time.time_ns())
    return Response("Bot restarting. Reopen the dashboard in a few seconds.", 200, content_type="text/plain")

def run():
    serve(app, host="0.0.0.0", port=8080, threads=6, channel_timeout=60)
