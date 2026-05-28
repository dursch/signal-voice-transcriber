import json
import logging
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import requests
from faster_whisper import WhisperModel
from websocket import WebSocketConnectionClosedException, create_connection

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)


def env_value(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip() or default


SIGNAL_API_URL = env_value("SIGNAL_API_URL", "http://signal-api:8080").rstrip("/")
WS_URL = SIGNAL_API_URL.replace("http://", "ws://").replace("https://", "wss://")
SIGNAL_NUMBER = env_value("SIGNAL_NUMBER")
if not SIGNAL_NUMBER:
    raise SystemExit("SIGNAL_NUMBER must be set in the environment")

WHISPER_MODEL = env_value("WHISPER_MODEL", "medium")
WHISPER_DEVICE = env_value("WHISPER_DEVICE", "cpu")
WHISPER_COMPUTE_TYPE = env_value("WHISPER_COMPUTE_TYPE", "int8")
TRANSCRIBE_LANGUAGE = env_value("TRANSCRIBE_LANGUAGE") or None
TRANSCRIBE_PREFIX = env_value("TRANSCRIBE_PREFIX", "Automatic transcription:")
ATTACHMENTS_DIR = Path(
    env_value("SIGNAL_ATTACHMENTS_DIR", "/home/.local/share/signal-cli/attachments")
)
SIGNAL_DATA_ROOT = ATTACHMENTS_DIR.parent if ATTACHMENTS_DIR.parent else Path("/home/.local/share/signal-cli")
STATE_DB = Path("/data/state.db")
TEMP_DIR = Path("/tmp")

AUDIO_EXTENSIONS = {
    ".ogg",
    ".oga",
    ".opus",
    ".m4a",
    ".aac",
    ".mp3",
    ".wav",
    ".3gp",
    ".mp4",
}

AUDIO_MIME_PREFIXES = (
    "audio/",
)

session = requests.Session()


class StateStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.execute(
            """
            create table if not exists processed_messages (
                chat_key text not null,
                message_ts integer not null,
                primary key (chat_key, message_ts)
            )
            """
        )
        self.conn.commit()

    def seen(self, chat_key: str, message_ts: int) -> bool:
        cur = self.conn.execute(
            "select 1 from processed_messages where chat_key = ? and message_ts = ?",
            (chat_key, message_ts),
        )
        return cur.fetchone() is not None

    def mark(self, chat_key: str, message_ts: int) -> None:
        self.conn.execute(
            "insert or ignore into processed_messages(chat_key, message_ts) values(?, ?)",
            (chat_key, message_ts),
        )
        self.conn.commit()


store = StateStore(STATE_DB)
model = WhisperModel(
    WHISPER_MODEL,
    device=WHISPER_DEVICE,
    compute_type=WHISPER_COMPUTE_TYPE,
)


def api_send_message(recipient: str, text: str) -> None:
    payload = {
        "message": text,
        "number": SIGNAL_NUMBER,
        "recipients": [recipient],
    }
    response = session.post(f"{SIGNAL_API_URL}/v2/send", json=payload, timeout=60)
    response.raise_for_status()


def extract_envelope(payload: dict):
    if "envelope" in payload and isinstance(payload["envelope"], dict):
        return payload["envelope"]

    params = payload.get("params")
    if isinstance(params, dict):
        if "envelope" in params and isinstance(params["envelope"], dict):
            return params["envelope"]

        result = params.get("result")
        if isinstance(result, dict) and "envelope" in result and isinstance(result["envelope"], dict):
            return result["envelope"]

    return None


def extract_data_message(envelope: dict):
    if "syncMessage" in envelope:
        return None

    dm = envelope.get("dataMessage")
    if isinstance(dm, dict):
        return dm

    return None


def attachment_is_audio(att: dict) -> bool:
    content_type = str(att.get("contentType") or att.get("content_type") or "").lower()
    if any(content_type.startswith(prefix) for prefix in AUDIO_MIME_PREFIXES):
        return True

    filename = str(
        att.get("filename")
        or att.get("storedFilename")
        or att.get("stored_filename")
        or att.get("id")
        or ""
    ).lower()

    return any(filename.endswith(ext) for ext in AUDIO_EXTENSIONS)


def get_attachment_id(att: dict) -> str | None:
    for key in ("id", "attachmentId", "attachment_id"):
        value = att.get(key)
        if value:
            return str(value)
    return None


def wait_for_stable_file(path: Path, expected_size: int | None = None, checks: int = 20, delay: float = 1.0) -> bool:
    last_size = -1
    same_count = 0

    for i in range(checks):
        if not path.exists():
            logging.info("Waiting for attachment %s step %s/%s: file does not exist yet", path, i + 1, checks)
            time.sleep(delay)
            continue

        size = path.stat().st_size
        logging.info("Attachment size %s: %s bytes", path, size)

        if expected_size and size >= expected_size:
            logging.info("Attachment file reached expected size: %s", path)
            return True

        if size > 0 and size == last_size:
            same_count += 1
            if same_count >= 3:
                logging.info("Attachment file is stable: %s", path)
                return True
        else:
            same_count = 0

        last_size = size
        time.sleep(delay)

    logging.warning("Attachment file did not become stable: %s", path)
    return False


def copy_file_to_temp(path: Path) -> Path:
    suffix = path.suffix or ""
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(path.read_bytes())
        temp_path = Path(tmp.name)

    logging.info("Copied attachment to /tmp: %s", temp_path)
    return temp_path


def download_attachment_to_temp(att: dict, retries: int = 15, delay: float = 2.0) -> Path | None:
    attachment_id = get_attachment_id(att)
    if not attachment_id:
        return None

    url = f"{SIGNAL_API_URL}/v1/attachments/{quote(attachment_id, safe='')}"

    for attempt in range(1, retries + 1):
        try:
            response = session.get(url, timeout=120)
            logging.info(
                "Attachment download attempt %s/%s: status=%s content-type=%s bytes=%s url=%s",
                attempt,
                retries,
                response.status_code,
                response.headers.get("Content-Type"),
                len(response.content),
                url,
            )

            if response.status_code == 200 and response.content:
                suffix = ""

                original_name = str(att.get("filename") or "")
                if "." in original_name:
                    suffix = Path(original_name).suffix

                if not suffix and "." in attachment_id:
                    suffix = Path(attachment_id).suffix

                if not suffix:
                    content_type = response.headers.get("Content-Type", "")
                    if content_type.startswith("audio/"):
                        guessed = content_type.split("/", 1)[1].split(";")[0].strip()
                        if guessed:
                            suffix = f".{guessed}"

                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                    tmp.write(response.content)
                    temp_path = Path(tmp.name)

                logging.info("Saved attachment from HTTP to /tmp: %s", temp_path)
                return temp_path

        except Exception as exc:
            logging.warning("Attachment download error on attempt %s/%s: %s", attempt, retries, exc)

        time.sleep(delay)

    logging.warning("Attachment download failed for %s", attachment_id)
    return None


def find_local_attachment_by_id(attachment_id: str) -> Path | None:
    search_roots = [
        Path("/home/.local/share/signal-cli"),
        ATTACHMENTS_DIR,
        SIGNAL_DATA_ROOT,
    ]

    for root in search_roots:
        if not root.exists():
            continue

        exact = root / attachment_id
        if exact.is_file():
            logging.info("Found local attachment by ID: %s", exact)
            return exact

        for match in root.rglob(attachment_id):
            if match.is_file():
                logging.info("Found local attachment recursively: %s", match)
                return match

        for match in root.rglob(f"*{attachment_id}*"):
            if match.is_file():
                logging.info("Found local attachment recursively by pattern: %s", match)
                return match

    return None


def resolve_attachment_path(att: dict) -> Path | None:
    expected_size = att.get("size")
    if not isinstance(expected_size, int):
        expected_size = None

    candidates = [
        att.get("storedFilename"),
        att.get("stored_filename"),
        att.get("path"),
        att.get("file"),
        att.get("filename"),
    ]

    for candidate in candidates:
        if not candidate or not isinstance(candidate, str):
            continue

        p = Path(candidate)
        if p.is_file():
            logging.info("Found attachment directly: %s", p)
            if wait_for_stable_file(p, expected_size=expected_size):
                return copy_file_to_temp(p)
            break

        p2 = ATTACHMENTS_DIR / p.name
        if p2.is_file():
            logging.info("Found attachment in ATTACHMENTS_DIR: %s", p2)
            if wait_for_stable_file(p2, expected_size=expected_size):
                return copy_file_to_temp(p2)
            break

    attachment_id = get_attachment_id(att)
    if attachment_id:
        local_path = find_local_attachment_by_id(attachment_id)
        if local_path:
            if wait_for_stable_file(local_path, expected_size=expected_size):
                return copy_file_to_temp(local_path)

            logging.warning("Local attachment remained unusable, trying HTTP fallback: %s", local_path)

    temp_path = download_attachment_to_temp(att)
    if temp_path:
        return temp_path

    return None


def build_reply_target(envelope: dict, data_message: dict):
    group_info = data_message.get("groupInfo") or data_message.get("group_info") or {}
    if isinstance(group_info, dict):
        group_id = group_info.get("groupId") or group_info.get("group_id") or group_info.get("id")
        if group_id:
            return str(group_id)

    source = envelope.get("sourceNumber") or envelope.get("source")
    if source:
        return str(source)

    return None


def transcribe_file(path: Path) -> str:
    segments, _info = model.transcribe(
        str(path),
        language=TRANSCRIBE_LANGUAGE,
        vad_filter=True,
        beam_size=5,
    )
    text = " ".join(segment.text.strip() for segment in segments).strip()
    return text


def is_temp_file(path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(TEMP_DIR.resolve())
    except AttributeError:
        try:
            return str(path.resolve()).startswith(str(TEMP_DIR.resolve()))
        except Exception:
            return False
    except Exception:
        return False


def cleanup_temp_file(path: Path) -> None:
    try:
        if path.exists() and is_temp_file(path):
            path.unlink()
            logging.info("Deleted temporary file: %s", path)
    except Exception as exc:
        logging.warning("Could not delete temporary file: %s", exc)


def delete_signal_attachment(att: dict) -> None:
    attachment_id = get_attachment_id(att)
    if not attachment_id:
        return

    try:
        response = session.delete(
            f"{SIGNAL_API_URL}/v1/attachments/{quote(attachment_id, safe='')}",
            timeout=60,
        )
        logging.info(
            "Deleted Signal attachment: id=%s status=%s",
            attachment_id,
            response.status_code,
        )
    except Exception as exc:
        logging.warning("Could not delete Signal attachment: %s", exc)


def process_event(raw_message: str) -> None:
    payload = json.loads(raw_message)
    envelope = extract_envelope(payload)
    if not envelope:
        return

    data_message = extract_data_message(envelope)
    if not data_message:
        return

    attachments = data_message.get("attachments") or []
    if not isinstance(attachments, list) or not attachments:
        return

    audio_attachments = [att for att in attachments if isinstance(att, dict) and attachment_is_audio(att)]
    if not audio_attachments:
        return

    logging.info("Attachment payload: %s", audio_attachments)

    reply_target = build_reply_target(envelope, data_message)
    if not reply_target:
        logging.warning("No reply target found")
        return

    message_ts = int(data_message.get("timestamp") or envelope.get("timestamp") or 0)
    if not message_ts:
        logging.warning("No message timestamp found")
        return

    chat_key = f"{reply_target}:{message_ts}"
    if store.seen(chat_key, message_ts):
        logging.info("Message already processed: %s", chat_key)
        return

    transcripts = []

    for att in audio_attachments:
        path = resolve_attachment_path(att)
        if not path:
            logging.warning("Could not resolve audio attachment: %s", att)
            continue

        processed = False

        try:
            logging.info("Transcribing %s", path)
            text = transcribe_file(path)
            processed = True

            if text:
                transcripts.append(text)
        finally:
            cleanup_temp_file(path)

            if processed:
                delete_signal_attachment(att)

    if not transcripts:
        logging.info("No usable transcription generated")
        return

    reply_text = TRANSCRIBE_PREFIX + "\n" + "\n\n".join(transcripts)
    api_send_message(reply_target, reply_text)
    store.mark(chat_key, message_ts)
    logging.info("Sent transcription to %s", reply_target)


def run() -> None:
    while True:
        ws = None
        try:
            ws_url = f"{WS_URL}/v1/receive/{quote(SIGNAL_NUMBER, safe='+')}"
            logging.info("Connecting to %s", ws_url)
            ws = create_connection(ws_url, timeout=60)

            while True:
                msg = ws.recv()
                if not msg:
                    continue
                process_event(msg)

        except WebSocketConnectionClosedException:
            logging.warning("WebSocket closed, reconnecting")
            time.sleep(3)
        except requests.HTTPError as exc:
            logging.exception("HTTP error: %s", exc)
            time.sleep(5)
        except Exception as exc:
            logging.exception("Unexpected error: %s", exc)
            time.sleep(5)
        finally:
            try:
                if ws is not None:
                    ws.close()
            except Exception:
                pass


if __name__ == "__main__":
    run()
