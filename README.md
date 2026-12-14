# Signal Voice Transcriber

Self-hosted transcription of incoming Signal audio messages, with automatic replies to the original conversation, local faster-whisper inference and an authenticated operations dashboard.

## Quick start on Windows (local testing)

With 64-bit Python 3.11 and Git installed, run:

```powershell
git clone https://github.com/dursch/signal-voice-transcriber.git
cd signal-voice-transcriber
.\run-local.cmd
```

Open http://127.0.0.1:8080 and sign in as `admin` with the password printed in the terminal. No Docker or Signal account is needed in demo mode. See [native development on Windows](#native-development-on-windows-no-docker) for audio uploads, live testing and debugging.

## Production quick start (Docker)

Install Docker Engine and Docker Compose, then:

```sh
git clone https://github.com/dursch/signal-voice-transcriber.git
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

The dashboard shows receiver/worker state, last pong/event/success, pending and failed counts, recent jobs, pairing, persistent settings, retry/discard and bot restart. Optional English and German translations run locally. Whisper translates to English; German uses an additional English-to-German Argos model. For other source languages, English is an intermediate step. Group replies and completed transcript retention are opt-in; direct replies are enabled once linked. Only incoming audio MIME types are processed, not outgoing sync, view-once or disappearing messages. Use the service with the knowledge of conversation participants.

## Upgrade from the original version

Stop the old deployment before starting the new one. In the existing checkout:

```sh
docker compose down
# Back up .env, signal-data/, bot-data/ and hf-cache/ securely while stopped.
git fetch origin
git switch main
git pull --ff-only origin main
docker compose up -d --build
docker compose exec bot cat /data/admin-token
```

Keep the existing bind-mounted directories; don't delete signal-data. A one-shot signal-data-init container prepares the existing Signal directory for UID/GID 1000 (the non-root user in API 0.102), and sets the directory mode to 0700. Back it up before upgrading; access it with the appropriate host privileges. A valid existing link should be reused. The new tables coexist with the old SQLite processed_messages table and honor its dedup records. Settings seed from .env on first startup, then live in SQLite. Model/device/compute, port, password and Signal API tag remain deployment settings. Change those in .env then run docker compose up -d. Stop before rolling back and use your backup if Signal CLI state was migrated by the newer version.

## Reliability design

- Signal API 0.102 with JSON_RPC_RECEIVE_MODE=manual, introduced in [release 0.102](https://github.com/bbernhard/signal-cli-rest-api/releases/tag/0.102). Messages arriving while no subscriber is attached can remain queued on Signal's servers within its retention limits. This does not guarantee exactly-once receipt or cover every failure between upstream receipt and the SQLite commit.
- Independent receiver, worker and web server processes. The receiver durably records each audio job before the worker downloads or transcribes it.
- WebSocket ping/pong, finite timeouts and reconnect backoff, periodic RPC account checks. Routine resubscription is disabled by default to avoid subscription churn; set RECEIVE_REFRESH_SECONDS if needed. Idle chats are normal. A pong validates the API transport, not Signal server connectivity. The dashboard shows **Receive unverified** after one hour without Signal events (not an outage diagnosis).
- SQLite WAL, unique dedup keys, retry backoff (up to six transcription/download attempts), persistent outbox, restart recovery and attachment cleanup only after successful delivery/no speech.
- If a send times out, has a partial result, or the worker dies during sending, it becomes **uncertain**. Verify the chat: use **Mark delivered** if the transcript already exists, or manually retry if it is absent. Blindly resending could duplicate messages. The send response parser supports the single-element JSON array returned by Signal REST API 0.102; a timestamp confirms API acceptance, not a read receipt. Explicit HTTP 4xx rejections appear as failed.
- The supervisor exits when a child dies, a receiver/worker heartbeat expires, or the dashboard repeatedly fails its health probe. Docker's restart policy starts it again. Worker phases have a configurable maximum duration (default 30 minutes); increase for slow CPUs or model downloads. The Signal API container has its own RPC health probe (listAccounts, not just a static HTTP health endpoint). Five consecutive probe failures request a graceful S6 container shutdown, allowing Docker to restart it without a Docker socket or privileged container. A live RPC response still cannot prove that Signal is delivering new messages; verify with an actual voice note.
- Recovery for the upstream manual-mode subscription bug ([#910](https://github.com/bbernhard/signal-cli-rest-api/pull/910)): the 0.102 S6 service wrapper watches for the exact internal JSON-RPC disconnect log, and the healthcheck requests a full API container restart instead of trusting the stale subscription map. This is a containment workaround, not a merged upstream patch. An optional fallback after six hours without events restarts only after minimum API uptime and a fresh idle/empty-queue report. Quiet accounts may still trigger this preventive restart; set SIGNAL_IDLE_RECOVERY_SECONDS=0 to disable it. The shared recovery volume contains timestamps and a busy flag, not messages or credentials. Verify the wrapper against future API tags before upgrading.
- Runtime budgets default to 1.5 CPUs / 2048 MiB for the bot and 0.75 CPUs / 1280 MiB for the API, with no extra container swap; 640 MiB Java heap, bounded Whisper threads, a single worker at lower Linux CPU priority. A cgroup memory limit may cause a worker or container restart rather than host-wide memory growth. These are conservative defaults, not a performance or uptime guarantee.
- Audio is decoded incrementally with a hard decoded-duration limit (30 minutes by default, configurable); oversized input is marked failed rather than retried indefinitely. When free space drops below the configured reserve, new transcription work waits without consuming attempts; ready replies can still send. The reserve is not a storage quota, and does not limit the upstream attachment store, Docker build cache or a hypervisor thin pool.
- No Docker socket access, no raw Signal REST API port exposed. The dashboard is published only on localhost. Do not publish Basic Auth over unencrypted public HTTP; use an SSH tunnel or an authenticated HTTPS reverse proxy. Treat backups, linked-device keys, the database and the password file as sensitive.

## Configuration

| Setting | Default |
| --- | --- |
| SIGNAL_API_VERSION | 0.102 (must support manual receive mode) |
| WHISPER_MODEL | small (existing .env values remain unchanged; increase memory for bigger models) |
| WHISPER_DEVICE | cpu |
| WHISPER_COMPUTE_TYPE | int8 |
| DASHBOARD_PORT | 8080 |
| WORKER_TIMEOUT | 1800 seconds |
| WHISPER_CPU_THREADS | 2 |
| BOT_CPUS / BOT_MEMORY | 1.5 / 2048m |
| SIGNAL_API_CPUS / SIGNAL_API_MEMORY | 0.75 / 1280m |
| SIGNAL_JAVA_HEAP | 640m |
| MAX_AUDIO_SECONDS | 1800 (decoded duration; no truncation) |
| MIN_FREE_MIB | 1024 (0 disables reserve) |
| RECEIVE_REFRESH_SECONDS | 0 (routine refresh disabled) |
| SIGNAL_IDLE_RECOVERY_SECONDS | 21600 (0 disables preventive idle restart) |

Select Off, English or Deutsch in the dashboard. Source language auto-detection also supports German. Use a multilingual non-turbo Whisper model for translation from non-English audio. German translation lazily downloads an Argos English-to-German model; audio and text remain local. Model downloads require internet access the first time. If translation fails, the original transcript is still delivered with an explicit warning. GPU deployments require a compatible CUDA-enabled runtime/image; the supplied image is intended for CPU. Audio downloads are capped at 50 MiB. Keep enough disk for the Signal attachment store and model cache. Transcripts are retained in pending/failed/uncertain jobs until delivered or discarded. Successful text is cleared by default or retained for up to seven days with history enabled. Completed metadata is kept 30 days, dedup IDs at least 90 days; failed/uncertain jobs require review. Unprocessed non-audio, skipped and discarded attachments may remain in signal-data; this implementation does not purge unrelated attachments. SQLite deletion is not forensic erasure.

## Operations

### Updating a small VM after a resource incident

First check the hypervisor for OOM, I/O errors, thin-pool data/metadata usage and available RAM. On Proxmox, consider a VM CPU quota of two cores and leave memory for the host. A VM resource limit and container limits are complementary; neither proves the physical server is healthy. Do not boot into an overloaded thin pool. Preserve existing signal-data, bot-data, hf-cache, .env and any local CPU Dockerfile override. Stop the bot before a potentially resource-intensive image rebuild, after its active job has finished where possible. If the VM is offline or the filesystem is nearly full, resolve that first.

```sh
docker compose stop bot
git pull --ff-only
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker stats --no-stream
```

The API must be recreated to apply its new limits and recovery wrapper; merely rebuilding the bot is insufficient. Verify the wrapper startup marker (`docker compose exec -T signal-api cat /tmp/signal-watchdog/started`) and send a fresh test voice note. Do not remove persistent volumes or relink unless the original link is actually invalid.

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

## Native development on Windows (no Docker)

Install 64-bit Python 3.11 (including the Windows Python launcher). From a checkout of the repository, double-click `run-local.cmd` or run:

```powershell
.\run-local.cmd
```

The script creates a virtual environment, installs dependencies and starts the dashboard and workers in the foreground. Open http://127.0.0.1:8080 and use the admin password printed in the terminal. Ctrl+C stops the bot. No linked account, Signal server, Docker, Java or model download is required for the **Inject sample message** button. Select **Transcribe audio** to run real Whisper on a local audio file; models download on first use. Simulated replies are visible in the dashboard and are never sent to Signal. Demo transcripts are kept for up to seven days in `local-data/demo` (delete that directory when stopped to reset it). Uploaded audio is removed after processing; discarded or failed uploads may need manual cleanup. Use the existing history refresh button to see completed jobs.

After installing dependencies, start directly without reinstalling:

```powershell
.\.venv\Scripts\python.exe run_local.py --model small
```

The launcher uses `small` by default for faster development. Change the port with `--port 8081`. For Linux/macOS, create a venv with `python3 -m venv .venv`, install `bot/requirements.txt`, and run `python run_local.py` inside it.

### Live development (optional)

The Python bot can run natively on Windows against an existing trusted signal-cli-rest-api 0.102+ server in JSON-RPC manual receive mode. The Signal API itself still needs to run somewhere (for example Linux/WSL/Docker). Do not expose that unauthenticated REST API to the public internet. Use a private local endpoint or SSH tunnel. Stop any other bot consuming the same account first.

```powershell
.\.venv\Scripts\python.exe run_local.py --signal-api http://127.0.0.1:8090
```

This explicitly enables real replies, uses separate `local-data/live` state and allows real QR pairing. Keep the API port distinct from the dashboard port. Use a test account if possible. The native launcher restarts the supervisor after failures and dashboard restart requests; Ctrl+C stops it. It does not control or restart the external Signal API.

### Debugging in VS Code

Open the repository, select the `.venv` Python interpreter and choose **Local demo (debug subprocesses)** in Run and Debug. This starts the same processes with `--no-restart` so failures are visible to the debugger. Set breakpoints in `bot/app.py`, `bot/store.py`, or `bot/dashboard.py`. You can also run `run_local.py --role worker` (or receiver/dashboard) separately for targeted debugging; do not start two workers/receivers against the same database. The launcher defaults to loopback binding and never reuses production data.

Run tests locally:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s bot/tests -v
$env:PYTHONPATH = "bot"
.\.venv\Scripts\python.exe -m unittest discover -s bot/integration_tests -v
```
