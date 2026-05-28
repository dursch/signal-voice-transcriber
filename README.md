# Signal Voice Transcriber Bot

Self-hosted Signal voice-note transcription bot with local Whisper inference and automatic attachment cleanup.

![Signal voice transcription demo](demo.jpg)

## What It Does

This project listens for incoming **Signal voice messages**, transcribes them locally with **Whisper**, and replies in the same chat with the transcript.

It is designed to run as a small self-hosted Docker setup and does **not** require any cloud speech API.

## Features

* Local speech-to-text with `faster-whisper`
* Signal integration via `signal-cli-rest-api`
* Automatic reply with transcript
* Automatic cleanup of temporary audio files
* Persistent model cache
* Docker Compose based deployment

## Privacy / Data Handling

* Audio is processed locally on your own host
* Temporary files are deleted after processing
* Signal attachments are deleted after successful processing
* The Signal account state is stored in `signal-data/`

## Repository Structure

```text
.
|-- docker-compose.yml
|-- .env.example
|-- .gitignore
|-- install.sh
|-- README.md
`-- bot/
    |-- Dockerfile
    |-- app.py
    `-- requirements.txt
```

## Requirements

* Debian or Ubuntu based Linux host
* Docker and Docker Compose plugin
* A Signal account that can be linked as a secondary device
* Enough RAM for your selected Whisper model

Recommended default:

* `large-v3`
* CPU
* `int8`

## Quick Start

Clone the repository and run:

```bash
./install.sh
```

The install script will:

* Install Docker if needed
* Create `.env` from `.env.example`
* Ask for your Signal number
* Create runtime directories
* Build and start the containers

## Link Signal

After the stack is running, open the QR endpoint in your browser:

```text
http://127.0.0.1:8080/v1/qrcodelink?device_name=SignalTranscriber
```

If the bot runs on a remote VM, use an SSH tunnel first:

```bash
ssh -L 8080:127.0.0.1:8080 user@your-server
```

Then open the same local URL in your browser.

## Configuration

Copy `.env.example` to `.env` if you are not using `install.sh`:

```bash
cp .env.example .env
```

Example:

```env
SIGNAL_NUMBER=+1234567890
WHISPER_MODEL=large-v3
WHISPER_DEVICE=cpu
WHISPER_COMPUTE_TYPE=int8
TRANSCRIBE_LANGUAGE=
TRANSCRIBE_PREFIX=Automatic transcription:
```

Leave `TRANSCRIBE_LANGUAGE` empty to let Whisper auto-detect the language, or set it to a supported language code such as `en`.

## Start / Stop / Logs

Start or rebuild:

```bash
docker compose up -d --build
```

Stop:

```bash
docker compose down
```

Watch logs:

```bash
docker compose logs -f bot signal-api
```

## Volumes

This project uses these local directories:

* `signal-data/` for Signal state
* `bot-data/` for bot runtime data
* `hf-cache/` for Hugging Face model cache

These directories are ignored by Git and should stay local to your server.

## Known Limitations

* Signal attachment handling can be timing-sensitive
* First startup can take a while because the Whisper model may need to be downloaded
* Large models need substantially more RAM and startup time than smaller ones
* This project is intentionally focused on voice-note transcription only

## Troubleshooting

### The QR Page Does Not Open

Check whether the port is bound to localhost only and use an SSH tunnel:

```bash
ssh -L 8080:127.0.0.1:8080 user@your-server
```

### The Bot Is Running But Does Not Answer

Check logs:

```bash
docker compose logs -f bot signal-api
```

Then send a voice note from a **different Signal account**.

### The Bot Keeps Redownloading The Model

Make sure `hf-cache/` is mounted and persists between restarts.

## Why This Exists

This is a small self-hosted utility project for people who want:

* Local transcription
* No cloud speech API dependency
* A simple Docker-based setup
* A practical example of Signal + Whisper integration

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
