# Signal Voice Transcriber

Self-hosted transcription of incoming Signal audio messages, with automatic replies to the original conversation, local faster-whisper inference and an authenticated operations dashboard.

## Quick start

Install Docker Engine and Docker Compose, then:

```sh
git clone -b rework https://github.com/dursch/signal-voice-transcriber.git
cd signal-voice-transcriber
cp .env.example .env
docker compose up -d --build
docker compose exec bot cat /data/admin-token
```

Open **http://127.0.0.1:8080**. Log in as `admin` with the generated password (or your explicitly configured DASHBOARD_PASSWORD). On a remote host, forward the port:

```sh
ssh -L 8080:127.0.0.1:8080 user@server
```

Select **Generate pairing QR** and scan it from Signal > Settings > Linked devices > Add device. Return to the overview. If exactly one account is linked and no number is configured, it is selected automatically. Otherwise enter its international phone number in Settings. Send a voice message from another account to test. The first job downloads and initializes the model; this may take several minutes.

The dashboard shows receiver/worker state, last pong/event/success, pending and failed counts, recent jobs, pairing, persistent settings, retry/discard and bot restart. Optional English translations use Whisper's local translate task; no external translation provider. Group replies and completed transcript retention are opt-in; direct replies are enabled once linked. Only incoming audio MIME types are processed, not outgoing sync, view-once or disappearing messages. Use the service with the knowledge of conversation participants.

## Upgrade from main

Stop the old deployment before starting the new one. In the existing checkout:

```sh
docker compose down
# Back up .env, signal-data/, bot-data/ and hf-cache/ securely while stopped.
git fetch origin
git switch rework
docker compose up -d --build
docker compose exec bot cat /data/admin-token
```

Keep the existing bind-mounted directories; don't delete signal-data. A one-shot signal-data-init container prepares the existing Signal directory for UID/GID 1000 (the non-root user in API 0.102), and sets the directory mode to 0700. Back it up before upgrading; access it with the appropriate host privileges. A valid existing link should be reused. The new tables coexist with the old SQLite processed_messages table and honor its dedup records. Settings seed from .env on first startup, then live in SQLite. Model/device/compute, port, password and Signal API tag remain deployment settings. Change those in .env then run docker compose up -d. Stop before rolling back and use your backup if Signal CLI state was migrated by the newer version.

## Reliability design

- Signal API 0.102 with JSON_RPC_RECEIVE_MODE=manual, introduced in [release 0.102](https://github.com/bbernhard/signal-cli-rest-api/releases/tag/0.102). Messages arriving while no subscriber is attached can remain queued on Signal's servers within its retention limits. This does not guarantee exactly-once receipt or cover every failure between upstream receipt and the SQLite commit.
- Independent receiver, worker and web server processes. The receiver durably records each audio job before the worker downloads or transcribes it.
- WebSocket ping/pong, finite timeouts and reconnect backoff, periodic RPC account checks and a fresh receive subscription every ten minutes. Idle chats are normal. A pong validates the API transport, not Signal server connectivity.
- SQLite WAL, unique dedup keys, retry backoff (up to six transcription/download attempts), persistent outbox, restart recovery and attachment cleanup only after successful delivery/no speech.
- If a send times out, has a partial result, or the worker dies during sending, it becomes **uncertain**. Verify the chat and manually retry if needed: blindly resending could duplicate messages. Explicit HTTP 4xx rejections appear as failed.
- The supervisor exits when a child dies, a receiver/worker heartbeat expires, or the dashboard repeatedly fails its health probe. Docker's restart policy starts it again. Worker phases have a configurable maximum duration (default 30 minutes); increase for slow CPUs or model downloads. The Signal API container has its own RPC health probe (listAccounts, not just a static HTTP health endpoint). Five consecutive probe failures request a graceful S6 container shutdown, allowing Docker to restart it without a Docker socket or privileged container. A live RPC response still cannot prove that Signal is delivering new messages; verify with an actual voice note.
- No Docker socket access, no raw Signal REST API port exposed. The dashboard is published only on localhost. Do not publish Basic Auth over unencrypted public HTTP; use an SSH tunnel or an authenticated HTTPS reverse proxy. Treat backups, linked-device keys, the database and the password file as sensitive.

## Configuration

| Setting | Default |
| --- | --- |
| SIGNAL_API_VERSION | 0.102 (must support manual receive mode) |
| WHISPER_MODEL | medium (existing deployments can retain large-v3) |
| WHISPER_DEVICE | cpu |
| WHISPER_COMPUTE_TYPE | int8 |
| DASHBOARD_PORT | 8080 |
| WORKER_TIMEOUT | 1800 seconds |

Whisper translation targets English only; use a multilingual non-turbo model if translation is enabled. GPU deployments require a compatible CUDA-enabled runtime/image; the supplied image is intended for CPU. Audio downloads are capped at 50 MiB. Keep enough disk for the Signal attachment store and model cache. Transcripts are retained in pending/failed/uncertain jobs until delivered or discarded. Successful text is cleared by default or retained for up to seven days with history enabled. Completed metadata is kept 30 days, dedup IDs at least 90 days; failed/uncertain jobs require review. Unprocessed non-audio, skipped and discarded attachments may remain in signal-data; this implementation does not purge unrelated attachments. SQLite deletion is not forensic erasure.

## Operations

```sh
docker compose ps
docker compose logs -f bot signal-api
docker compose restart bot
docker compose restart signal-api
docker compose down
```

For external monitoring through a local trusted monitor:
- /healthz: process/heartbeat liveness, HTTP 200 or 503.
- /readyz: receiver connected with recent pong and healthy worker heartbeat, HTTP 200 or 503.
- /api/status: authenticated JSON status.

If paired but no voice messages arrive, check the last event/pong and send a voice note from another account. If necessary restart signal-api (no relink required for a valid account). Verify Signal's linked-device list and update the pinned Signal API version when upstream protocol changes demand it. Avoid running a second receiver for the same linked account. If the first model download stalls, check disk/network and adjust WORKER_TIMEOUT. If a job fails, inspect the logs and use Retry; if delivery is uncertain, verify the actual chat before retrying.

Tests: from the repository root, `python -m unittest discover -s bot/tests -v` (standard library only). They cover the durable queue, event filtering, deduplication and recovery. The CI additionally builds the bot and runs mocked API and authenticated dashboard tests inside the image. Live pairing/delivery and Docker image deployment must be verified against a real Signal account.

MIT license. Uses [signal-cli-rest-api](https://github.com/bbernhard/signal-cli-rest-api) and [faster-whisper](https://github.com/SYSTRAN/faster-whisper). The pairing UX was inspired by [FriedrichVoelker/signal-transcriber](https://github.com/FriedrichVoelker/signal-transcriber); no code from that project is copied.
