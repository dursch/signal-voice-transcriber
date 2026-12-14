"""Signal receiver, independent Whisper worker and process supervisor."""
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import requests
from websocket import ABNF, WebSocketTimeoutException, create_connection

import store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger("transcriber")
API = os.getenv("SIGNAL_API_URL", "http://signal-api:8080").rstrip("/")
MODEL = os.getenv("WHISPER_MODEL", "small")
DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
COMPUTE = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
WORKER_TIMEOUT = max(120, int(os.getenv("WORKER_TIMEOUT", "1800")))
MAX_AUDIO = 50 * 1024 * 1024
CPU_THREADS = max(1, int(os.getenv("WHISPER_CPU_THREADS", "2")))
MAX_AUDIO_SECONDS = max(1, int(os.getenv("MAX_AUDIO_SECONDS", "1800")))
MIN_FREE_MIB = max(0, int(os.getenv("MIN_FREE_MIB", "1024")))
RECOVERY_FILE = os.getenv("SIGNAL_RECOVERY_FILE", "")
RECEIVE_REFRESH = max(0, int(os.getenv("RECEIVE_REFRESH_SECONDS", "0")))

class AudioLimitExceeded(ValueError):
    """Permanent input limit; do not retry an oversized recording automatically."""

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(name, str(CPU_THREADS))
TOKEN_FILE = Path(os.getenv("ADMIN_TOKEN_FILE", str(store.DB.parent / "admin-token")))
WEB_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("DASHBOARD_INTERNAL_PORT", "8080"))
DEMO = os.getenv("DEMO_MODE") == "1"
LOCAL = os.getenv("LOCAL_MODE") == "1"
NUMBER = re.compile(r"^\+[1-9]\d{5,14}$")

def api_path(path):
    return API + path

def accounts():
    response = requests.get(api_path("/v1/accounts"), timeout=(5, 10))
    response.raise_for_status()
    value = response.json()
    if isinstance(value, dict):
        value = value.get("accounts", [])
    if not isinstance(value, list):
        raise ValueError("Unexpected accounts response")
    numbers = [x if isinstance(x, str) else x.get("number", "") if isinstance(x, dict) else "" for x in value]
    return sorted(set(x for x in numbers if isinstance(x, str) and NUMBER.fullmatch(x)))

def receiver():
    if DEMO:
        from demo import DEMO_ACCOUNT
        while True:
            store.meta("accounts", json.dumps([DEMO_ACCOUNT]))
            store.meta("last_rpc", time.time())
            store.meta("last_pong", time.time())
            store.heartbeat("receiver", "connected", "Simulated receiver (no Signal connection)", DEMO_ACCOUNT)
            time.sleep(2)
    delay = 2
    while True:
        ws = None
        account = ""
        try:
            config = store.settings()
            available = accounts()
            store.meta("accounts", json.dumps(available))
            requested = config["account"]
            account = requested if requested in available else available[0] if not requested and len(available) == 1 else ""
            if not account:
                store.heartbeat("receiver", "pairing", "Select or link a Signal account")
                time.sleep(5)
                continue
            store.meta("last_rpc", time.time())
            store.heartbeat("receiver", "connecting", account=account)
            url = API.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
            ws = create_connection(url + "/v1/receive/" + quote(account, safe="+"), timeout=10, enable_multithread=True)
            ws.settimeout(2)
            delay = 2
            last_ping = 0
            pending_ping = None
            ping_at = 0
            last_check = 0
            connected = False
            subscribed_at = time.monotonic()
            last_rpc = subscribed_at
            while True:
                now = time.monotonic()
                # Avoid routine subscription churn: in manual mode the API can
                # consume a message before the new websocket channel is registered.
                # A full API recovery is handled independently by the watchdog.
                if RECEIVE_REFRESH and now - subscribed_at >= RECEIVE_REFRESH:
                    LOG.info("Refreshing Signal receive subscription")
                    break
                if pending_ping is None and now - last_rpc >= 60:
                    if account not in accounts():
                        raise ConnectionError("Linked account disappeared")
                    store.meta("last_rpc", time.time())
                    last_rpc = time.monotonic()
                    now = last_rpc
                if pending_ping is not None and now - ping_at > 12:
                    raise TimeoutError("Signal websocket did not answer ping")
                if pending_ping is None and now - last_ping >= 20:
                    pending_ping = secrets.token_bytes(8)
                    ws.ping(pending_ping)
                    ping_at = last_ping = now
                if now - last_check >= 5:
                    current = store.settings()
                    if current["account"] != requested:
                        break
                    config = current
                    store.heartbeat("receiver", "connected" if connected else "connecting", account=account)
                    last_check = now
                try:
                    opcode, raw = ws.recv_data(control_frame=True)
                except WebSocketTimeoutException:
                    continue
                if opcode == ABNF.OPCODE_CLOSE:
                    raise ConnectionError("Signal websocket closed")
                if opcode == ABNF.OPCODE_PONG and raw == pending_ping:
                    pending_ping = None
                    connected = True
                    store.meta("last_pong", time.time())
                    store.heartbeat("receiver", "connected", account=account)
                elif opcode == ABNF.OPCODE_TEXT:
                    try:
                        payload = json.loads(raw)
                    except (ValueError, UnicodeError):
                        LOG.warning("Ignoring malformed Signal event")
                        continue
                    if isinstance(payload, dict) and payload.get("error"):
                        raise ConnectionError("Signal receive subscription returned an error")
                    if not isinstance(payload, dict):
                        continue
                    count = store.enqueue(payload, account, config)
                    # Only actual envelopes count as evidence of Signal reception.
                    params = payload.get("params")
                    params = params if isinstance(params, dict) else {}
                    result = params.get("result")
                    result = result if isinstance(result, dict) else {}
                    envelope = payload.get("envelope") or params.get("envelope") or result.get("envelope")
                    if isinstance(envelope, dict):
                        store.meta("last_event", time.time())
                    if count:
                        LOG.info("Queued %d audio attachment(s)", count)
        except Exception as exc:
            LOG.warning("Receiver reconnect: %s", type(exc).__name__)
            store.heartbeat("receiver", "reconnecting", type(exc).__name__, account)
            # A live but disconnected receiver is degraded, not a crash loop.
            time.sleep(delay)
            delay = min(30, delay * 2)
        finally:
            if ws is not None:
                store.heartbeat("receiver", "reconnecting", account=account)
            if ws is not None:
                try:
                    ws.close(timeout=1)
                except Exception:
                    pass

def download(attachment, filename):
    url = api_path("/v1/attachments/" + quote(attachment, safe=""))
    total = 0
    with requests.get(url, stream=True, timeout=(5, 25)) as response:
        response.raise_for_status()
        with open(filename, "wb") as out:
            for chunk in response.iter_content(65536):
                total += len(chunk)
                if total > MAX_AUDIO:
                    raise AudioLimitExceeded("Audio exceeds 50 MiB limit")
                out.write(chunk)
        expected = response.headers.get("Content-Length")
        if not total or (expected and not response.headers.get("Content-Encoding") and int(expected) != total):
            raise ValueError("Incomplete audio")

def bounded_audio(filename, max_seconds=None):
    """Decode incrementally and enforce a limit on actual PCM, not container metadata."""
    import av
    import numpy as np
    limit = (MAX_AUDIO_SECONDS if max_seconds is None else max_seconds) * 16000
    pcm = bytearray()
    samples = 0
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(filename, mode="r") as source:
        if not source.streams.audio:
            raise ValueError("No audio stream")
        # A single decoder thread keeps CPU and transient memory predictable.
        source.streams.audio[0].codec_context.thread_count = 1
        for frame in source.decode(audio=0):
            for out in resampler.resample(frame):
                samples += out.samples
                if samples > limit:
                    raise AudioLimitExceeded("Audio exceeds configured duration limit")
                pcm.extend(out.to_ndarray().tobytes())
        for out in resampler.resample(None):
            samples += out.samples
            if samples > limit:
                raise AudioLimitExceeded("Audio exceeds configured duration limit")
            pcm.extend(out.to_ndarray().tobytes())
    if not samples:
        raise ValueError("Empty audio")
    waveform = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    waveform /= 32768.0
    return waveform


def storage_available():
    """Leave a reserve for SQLite and model downloads; never delete private files."""
    if not MIN_FREE_MIB:
        return True
    paths = [store.DB.parent]
    for name in ("HF_HOME", "ARGOS_PACKAGES_DIR"):
        if os.getenv(name):
            paths.append(Path(os.environ[name]))
    for path in paths:
        while not path.exists() and path != path.parent:
            path = path.parent
        try:
            if shutil.disk_usage(path).free < MIN_FREE_MIB * 1024 * 1024:
                return False
        except OSError:
            # Treat unavailable storage as blocked instead of a restart loop.
            return False
    return True


def publish_recovery_status():
    """Publish only timestamps and a busy flag, never account IDs or messages."""
    if not RECOVERY_FILE or DEMO:
        return
    path = Path(RECOVERY_FILE)
    tmp = path.with_suffix(".tmp")
    try:
        roles = store.runtime()
        worker = roles.get("worker", {})
        receiver = roles.get("receiver", {})
        now = int(time.time())
        idle = (worker.get("state") in ("idle", "waiting", "paused", "blocked-storage")
                and now - worker.get("heartbeat", 0) < 60
                and receiver.get("state") == "connected"
                and now - receiver.get("heartbeat", 0) < 30
                and not store.has_active_jobs())
        event = int(float(store.meta("last_event") or 0))
        tmp.write_text(f"{now} {event} {int(idle)}\n", encoding="ascii")
        tmp.chmod(0o644)
        os.replace(tmp, path)
    except (OSError, ValueError):
        LOG.warning("Could not publish receive recovery status")


def inference(model, filename, config):
    kwargs = dict(language=config["language"] or None, vad_filter=True, beam_size=5)
    segments, info = model.transcribe(filename, **kwargs)
    original = " ".join(s.text.strip() for s in segments).strip()
    if not original:
        return ""
    body = config["prefix"] + "\n" + original
    target = config.get("translation_target", "en" if config.get("translate") else "")
    if target and info.language != target:
        try:
            english = original
            if info.language != "en":
                segments, _ = model.transcribe(filename, task="translate", **kwargs)
                english = " ".join(s.text.strip() for s in segments).strip()
            if not english:
                raise ValueError("Empty English translation")
            if target == "de":
                from translation import english_to_german
                translated = english_to_german(english)
                label = "Deutsche Übersetzung:"
            else:
                translated = english
                label = "English translation:"
            if not translated.strip():
                raise ValueError("Empty translation")
            body += "\n\n" + label + "\n" + translated
        except Exception as exc:
            # An optional translation must never prevent delivery of the transcript.
            LOG.warning("Optional translation failed: %s", type(exc).__name__)
            body += "\n\n[Translation unavailable / Übersetzung nicht verfügbar]"
    return body

def send_confirmation(response):
    """Validate the single-recipient /v2/send result without logging private data."""
    if response.status_code != 201:
        return f"unexpected HTTP {response.status_code}"
    try:
        result = response.json()
    except ValueError:
        return "HTTP 201 with invalid JSON"
    # REST API 0.102 returns []SendMessageResponse, one element for our single
    # recipient. Older integrations returned an object; accept that as well.
    if isinstance(result, dict):
        result = [result]
    if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict):
        return "HTTP 201 with unexpected result shape"
    entry = result[0]
    if entry.get("errors"):
        errors = entry["errors"]
        recipients = errors.get("recipients", []) if isinstance(errors, dict) else []
        reasons = sorted({r["reason"] for r in recipients
                          if isinstance(r, dict) and isinstance(r.get("reason"), str)
                          and re.fullmatch(r"[A-Z_]{1,64}", r["reason"])}) if isinstance(recipients, list) else []
        return "Signal reported recipient errors" + (": " + ", ".join(reasons) if reasons else "")
    stamp = entry.get("timestamp")
    if type(stamp) is int and stamp > 0:
        return None
    if isinstance(stamp, str) and re.fullmatch(r"[0-9]{1,20}", stamp) and int(stamp) > 0:
        return None
    return "HTTP 201 without a valid send timestamp"


def deliver(job, config):
    if DEMO:
        store.update(job["id"], status="done", error=None, body=job["body"])
        store.meta("last_success", time.time())
        LOG.info("Simulated delivery; no Signal message sent")
        return
    # Sending is a non-idempotent external side effect. A timeout or partial
    # group failure is ambiguous and must never trigger an automatic resend.
    payload = {"number": job["account"], "recipients": [job["recipient"]], "message": job["body"],
               "quote_timestamp": job["message_ts"], "quote_author": job["author"]}
    try:
        response = requests.post(api_path("/v2/send"), json=payload, timeout=(5, 45))
        if 400 <= response.status_code < 500:
            store.update(job["id"], status="failed", error=f"Signal rejected send (HTTP {response.status_code}); inspect Signal API logs")
            return
        response.raise_for_status()
        problem = send_confirmation(response)
    except requests.RequestException as exc:
        problem = "transport error: " + type(exc).__name__
    if problem:
        LOG.warning("Delivery not confirmed: %s", problem)
        store.update(job["id"], status="uncertain", error="Delivery not confirmed: " + problem + "; check chat before retrying")
        return
    store.update(job["id"], status="done", error=None, body=job["body"] if config["history"] else None)
    store.meta("last_success", time.time())
    LOG.info("Transcription delivered")

def cleanup():
    job = store.cleanup_candidate()
    if not job:
        return
    if DEMO:
        from demo import remove_audio
        try:
            remove_audio(job["attachment"])
            store.update(job["id"], cleaned=1)
        except OSError:
            store.update(job["id"], cleanup_due=time.time() + 60)
        return
    try:
        response = requests.delete(api_path("/v1/attachments/" + quote(job["attachment"], safe="")), timeout=(5, 15))
        if response.status_code != 404:
            response.raise_for_status()
        store.update(job["id"], cleaned=1)
    except requests.RequestException:
        store.update(job["id"], cleanup_due=time.time() + 300)

def worker():
    if hasattr(os, "nice"):
        try:
            os.nice(10)
        except OSError:
            LOG.warning("Could not lower worker CPU priority")
    store.recover()
    model = None
    last_prune = 0
    while True:
        store.heartbeat("worker", "idle", "Model loaded" if model is not None else "Model loads on first job")
        config = store.settings()
        if time.monotonic() - last_prune > 60:
            store.prune(config["history"] or DEMO)
            last_prune = time.monotonic()
        cleanup()
        status = store.runtime().get("receiver", {})
        account = status.get("account")
        if (config["paused"] or status.get("state") != "connected" or not account
                or (config["account"] and config["account"] != account)):
            store.heartbeat("worker", "paused" if config["paused"] else "waiting")
            time.sleep(2)
            continue
        space_ok = storage_available()
        job = store.claim(account, allow_groups=config["groups"], allow_processing=space_ok)
        if not job:
            if not space_ok:
                # Release the model while blocked; retain every pending job.
                model = None
                store.heartbeat("worker", "blocked-storage", "Free disk space below configured reserve")
            time.sleep(2)
            continue
        if job["status"] == "sending":
            store.heartbeat("worker", "sending")
            deliver(job, config)
            continue
        try:
            store.heartbeat("worker", "downloading")
            with tempfile.TemporaryDirectory(prefix="signal-audio-") as directory:
                filename = str(Path(directory) / "audio")
                if DEMO:
                    from demo import copy_audio, sample_body
                    if job["attachment"].startswith("sample-"):
                        store.heartbeat("worker", "transcribing", "Simulated transcript")
                        body = sample_body(config)
                        store.update(job["id"], status="ready", body=body, error=None, due=time.time())
                        continue
                    copy_audio(job["attachment"], filename)
                else:
                    download(job["attachment"], filename)
                store.heartbeat("worker", "decoding")
                waveform = bounded_audio(filename)
                if model is None:
                    store.heartbeat("worker", "loading-model", MODEL)
                    from faster_whisper import WhisperModel
                    model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE,
                                         cpu_threads=CPU_THREADS, num_workers=1)
                store.heartbeat("worker", "transcribing")
                try:
                    body = inference(model, waveform, config)
                finally:
                    del waveform
            if body:
                store.update(job["id"], status="ready", body=body, error=None, due=time.time())
            else:
                store.update(job["id"], status="done", body=None, error="No speech detected")
        except AudioLimitExceeded as exc:
            LOG.warning("Audio exceeds configured resource limit")
            store.update(job["id"], status="failed", error=str(exc))
        except Exception as exc:
            LOG.warning("Transcription failed: %s", type(exc).__name__)
            store.retry_later(job, "Transcription/download failed: " + type(exc).__name__)

def healthy():
    roles = store.runtime()
    now = time.time()
    return all(role in roles and now - roles[role]["heartbeat"] < limit
               for role, limit in (("receiver", 90), ("worker", WORKER_TIMEOUT)))

def supervise():
    store.init()
    if not TOKEN_FILE.exists():
        fd = os.open(TOKEN_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
    TOKEN_FILE.chmod(0o600)
    with store.db() as c:
        c.execute("DELETE FROM runtime")
    for key in ("last_pong", "last_rpc", "accounts"):
        store.meta(key, "[]" if key == "accounts" else "0")
    restart_marker = store.meta("restart")
    store.meta("started", time.time())
    children = []
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    start = time.monotonic()
    failed_probes = 0
    last_recovery_status = 0
    try:
        for role in ("receiver", "worker", "dashboard"):
            children.append(subprocess.Popen([sys.executable, __file__, role]))
        while not stopping:
            if time.monotonic() - last_recovery_status >= 15:
                publish_recovery_status()
                last_recovery_status = time.monotonic()
            if any(p.poll() is not None for p in children):
                LOG.error("Child exited; restarting bot")
                return 1
            if store.meta("restart") != restart_marker:
                LOG.info("Dashboard requested bot restart")
                return 75 if LOCAL else 0
            if time.monotonic() - start > 60:
                if not healthy():
                    LOG.error("Worker/receiver heartbeat expired; restarting bot")
                    return 1
                try:
                    requests.get(f"http://127.0.0.1:{WEB_PORT}/healthz", timeout=3).raise_for_status()
                    failed_probes = 0
                except requests.RequestException:
                    failed_probes += 1
                    if failed_probes >= 3:
                        LOG.error("Dashboard not responding; restarting bot")
                        return 1
            time.sleep(5)
        return 0
    finally:
        for p in children:
            if p.poll() is None:
                p.terminate()
        for p in children:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

if __name__ == "__main__":
    role = sys.argv[1] if len(sys.argv) > 1 else "supervisor"
    if role == "receiver":
        receiver()
    elif role == "worker":
        worker()
    elif role == "dashboard":
        from dashboard import run
        run()
    elif role == "supervisor":
        sys.exit(supervise())
    else:
        sys.exit("Unknown process role")
