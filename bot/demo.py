"""Local-only test attachments and synthetic events. No Signal calls."""
import re
import shutil
import time
import uuid

import store

DEMO_ACCOUNT = "+15550100000"
DEMO_AUTHOR = "+15550100001"

def audio_path(attachment):
    if not re.fullmatch(r"audio-[0-9a-f]{32}", attachment):
        raise ValueError("Invalid local attachment ID")
    return store.DB.parent / "demo-audio" / attachment

def enqueue(attachment):
    payload = {"account": DEMO_ACCOUNT, "envelope": {
        "sourceNumber": DEMO_AUTHOR,
        "dataMessage": {"timestamp": time.time_ns() // 1000000,
                        "attachments": [{"id": attachment, "contentType": "audio/ogg"}]}}}
    store.enqueue(payload, DEMO_ACCOUNT, store.settings())
    store.meta("last_event", time.time())

def enqueue_sample():
    enqueue("sample-" + uuid.uuid4().hex)

def enqueue_audio(stream, limit):
    attachment = "audio-" + uuid.uuid4().hex
    path = audio_path(attachment)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        count = 0
        with path.open("xb") as out:
            while chunk := stream.read(65536):
                count += len(chunk)
                if count > limit:
                    raise ValueError("Audio too large")
                out.write(chunk)
        if not count:
            raise ValueError("Empty audio")
        enqueue(attachment)
    except BaseException:
        path.unlink(missing_ok=True)
        raise

def copy_audio(attachment, destination):
    shutil.copyfile(audio_path(attachment), destination)

def remove_audio(attachment):
    if not attachment.startswith("sample-"):
        audio_path(attachment).unlink(missing_ok=True)

def sample_body(config):
    target = config.get("translation_target", "")
    body = config["prefix"] + "\n[Simulated] Hallo, das ist eine Test-Sprachnachricht."
    if target == "en":
        body += "\n\nEnglish translation:\n[Simulated] Hello, this is a test voice message."
    elif target == "de":
        body = config["prefix"] + "\n[Simulated] Hello, this is a test voice message."
        body += "\n\nDeutsche Übersetzung:\n[Simulated] Hallo, das ist eine Test-Sprachnachricht."
    return body
