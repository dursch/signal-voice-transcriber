"""Native subprocess smoke test, no account, audio model or network access."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]

class LocalSmoke(unittest.TestCase):
    def test_demo_processes_and_sample(self):
        with tempfile.TemporaryDirectory() as data:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = {**os.environ, "DASHBOARD_PASSWORD": "test-password"}
            # On Windows create a process group so CTRL_BREAK can cleanly stop descendants.
            flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "run_local.py"), "--data-dir", data,
                 "--port", str(port), "--no-restart"],
                cwd=ROOT, env=env, creationflags=flags,
                start_new_session=(os.name != "nt"))
            url = f"http://127.0.0.1:{port}"
            auth = ("admin", "test-password")
            try:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    try:
                        response = requests.get(url + "/api/status", auth=auth, timeout=2)
                        if response.ok and response.json()["ready"]:
                            break
                    except requests.RequestException:
                        pass
                    if process.poll() is not None:
                        self.fail("Launcher exited early")
                    time.sleep(1)
                else:
                    self.fail("Demo not ready")
                self.assertTrue(response.json()["demo"])
                import hmac, hashlib
                csrf = hmac.new(b"test-password", b"signal-dashboard-actions", hashlib.sha256).hexdigest()
                response = requests.post(url + "/demo/sample", data={"csrf":csrf}, auth=auth, timeout=5)
                self.assertEqual(response.status_code, 200)
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    response = requests.get(url + "/api/status", auth=auth, timeout=2)
                    if response.json()["counts"].get("done") == 1:
                        break
                    time.sleep(1)
                else:
                    self.fail("Sample job did not finish")
            finally:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
                else:
                    import signal
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                process.wait(timeout=20)

if __name__ == "__main__":
    unittest.main()
