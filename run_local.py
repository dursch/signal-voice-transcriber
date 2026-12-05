"""Native development launcher. Default is isolated demo, never live Signal."""
import argparse
import os
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def configure(args):
    state = Path(args.data_dir).resolve() if args.data_dir else ROOT / "local-data" / ("live" if args.signal_api else "demo")
    state.mkdir(parents=True, exist_ok=True)
    # Never use the Docker data directory or production environment implicitly.
    os.environ.update(
        LOCAL_MODE="1", DEMO_MODE="0" if args.signal_api else "1",
        SIGNAL_API_URL=args.signal_api or "http://127.0.0.1:1",
        SIGNAL_NUMBER="", STATE_DB=str(state / "state.db"),
        ADMIN_TOKEN_FILE=str(state / "admin-token"),
        DASHBOARD_HOST="127.0.0.1", DASHBOARD_INTERNAL_PORT=str(args.port),
        HF_HOME=str(ROOT / "hf-cache" / "huggingface"),
        ARGOS_PACKAGES_DIR=str(ROOT / "hf-cache" / "argos-packages"),
        WHISPER_MODEL=args.model,
    )
    # Explicitly isolate demo and live data, even with a custom --data-dir.
    marker = state / "mode"
    mode = os.environ["DEMO_MODE"]
    if marker.exists() and marker.read_text().strip() != mode:
        raise SystemExit("This data directory belongs to another mode; choose a different directory.")
    if not marker.exists() and (state / "state.db").exists():
        raise SystemExit("Refusing to use an existing unmanaged database; choose an empty directory.")
    marker.write_text(mode)
    token = state / "admin-token"
    if not token.exists():
        with os.fdopen(os.open(token, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            file.write(secrets.token_urlsafe(32) + "\n")
    print(f"Mode: {'LIVE (real Signal replies)' if args.signal_api else 'DEMO (no Signal connection)'}", flush=True)
    print(f"Dashboard: http://127.0.0.1:{args.port}", flush=True)
    print("Username: admin", flush=True)
    print(f"Password: {os.getenv('DASHBOARD_PASSWORD') or token.read_text().strip()}", flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signal-api", help="Explicitly enable live mode with a trusted JSON-RPC REST API URL")
    parser.add_argument("--data-dir")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--model", default="small", help="Whisper model (default: small for development)")
    parser.add_argument("--role", choices=["supervisor", "receiver", "worker", "dashboard"], default="supervisor")
    parser.add_argument("--no-restart", action="store_true", help="Exit on failure, useful for debugging")
    args = parser.parse_args()
    configure(args)
    sys.path.insert(0, str(ROOT / "bot"))
    import app
    import store
    if args.role != "supervisor":
        store.init()
        if args.role == "dashboard":
            from dashboard import run
            run()
        else:
            getattr(app, args.role)()
        return 0
    try:
        while True:
            result = app.supervise()
            if result == 0 or args.no_restart:
                return result
            time.sleep(2)
    except KeyboardInterrupt:
        return 0

if __name__ == "__main__":
    sys.exit(main())
