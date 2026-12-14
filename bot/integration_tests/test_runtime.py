import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import app
import dashboard
import store

ACCOUNT = "+49123456789"
AUTHOR = "+49987654321"

class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = store.DB
        store.DB = Path(self.tmp.name) / "state.db"
        store.init()

    def tearDown(self):
        store.DB = self.old
        self.tmp.cleanup()

    def job(self):
        event = {"envelope":{"sourceNumber":AUTHOR,"dataMessage":{"timestamp":123,
                 "attachments":[{"id":"audio","contentType":"audio/aac"}]}}}
        store.enqueue(event, ACCOUNT, store.settings())
        job = store.claim(ACCOUNT)
        store.update(job["id"], status="ready", body="Hello")
        return store.claim(ACCOUNT)

    @patch("app.requests.get")
    def test_accounts(self, get):
        get.return_value.json.return_value = [{"number":ACCOUNT},{"number":AUTHOR}]
        self.assertEqual(app.accounts(), sorted([ACCOUNT, AUTHOR]))

    @patch("app.requests.post")
    def test_successful_delivery_and_cleanup(self, post):
        job = self.job()
        post.return_value.status_code = 201
        post.return_value.json.return_value = [{"timestamp":"1234"}]
        app.deliver(job, store.settings())
        self.assertEqual(store.overview()[0], {"done":1})
        self.assertEqual(post.call_args.kwargs["json"]["quote_timestamp"],123)
        self.assertIsNone(store.overview()[1][0]["body"])
        with patch("app.requests.delete") as delete:
            delete.return_value.status_code = 204
            app.cleanup()
            self.assertEqual(store.overview()[1][0]["cleaned"],1)

    @patch("app.requests.post", side_effect=requests.Timeout)
    def test_timeout_is_not_retried_automatically(self, post):
        job = self.job()
        app.deliver(job, store.settings())
        self.assertEqual(store.overview()[0], {"uncertain":1})
        self.assertIsNone(store.claim(ACCOUNT))
        self.assertIsNone(store.cleanup_candidate())

    @patch("app.requests.post")
    def test_partial_send_is_uncertain(self, post):
        job = self.job()
        post.return_value.status_code = 201
        post.return_value.json.return_value = [{"timestamp":"1234","errors":{"recipients":[{"reason":"NETWORK_FAILURE","number":AUTHOR}]}}]
        app.deliver(job, store.settings())
        self.assertEqual(store.overview()[0], {"uncertain":1})

    def test_send_confirmation_shapes(self):
        response = Mock(status_code=201)
        for good in ({"timestamp":"1234"}, [{"timestamp":"1234"}], [{"timestamp":1234}]):
            response.json.return_value = good
            self.assertIsNone(app.send_confirmation(response))
        for bad in ([], None, {}, [{"timestamp":"0"}], [{"timestamp":True}],
                    [{"timestamp":"1234"},{"timestamp":"1235"}],
                    [{"timestamp":"1234","errors":{"recipients":[{"reason":"NETWORK_FAILURE","number":AUTHOR}]}}]):
            response.json.return_value = bad
            self.assertIsNotNone(app.send_confirmation(response))
            self.assertNotIn(AUTHOR, app.send_confirmation(response))
        response.json.side_effect = ValueError("private response")
        self.assertEqual(app.send_confirmation(response), "HTTP 201 with invalid JSON")

    @patch("app.requests.post")
    def test_manual_confirm_does_not_resend(self, post):
        job = self.job()
        post.return_value.status_code = 201
        post.return_value.json.return_value = []
        app.deliver(job, store.settings())
        self.assertEqual(store.overview()[0], {"uncertain":1})
        with patch("dashboard.password", return_value="test-password"):
            client = dashboard.app.test_client()
            route = "/jobs/" + job["id"] + "/confirm-delivered"
            auth = ("admin", "test-password")
            self.assertEqual(client.post(route, auth=auth, data={"csrf":dashboard.csrf()}).status_code,400)
            self.assertEqual(client.post(route, auth=auth, data={"csrf":dashboard.csrf(),"confirm":"yes"}).status_code,303)
        self.assertEqual(store.overview()[0], {"done":1})
        self.assertIsNone(store.overview()[1][0]["body"])
        self.assertIsNotNone(store.cleanup_candidate())
        self.assertIsNone(store.claim(ACCOUNT))
        post.assert_called_once()

    def test_decoded_audio_limit(self):
        import wave
        filename = str(Path(self.tmp.name) / "short.wav")
        with wave.open(filename, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 32000)
        self.assertEqual(len(app.bounded_audio(filename, max_seconds=3)), 32000)
        with self.assertRaises(app.AudioLimitExceeded):
            app.bounded_audio(filename, max_seconds=1)

    def test_recovery_status_has_no_private_data_and_busy_guard(self):
        import time
        path = Path(self.tmp.name) / "receive-health"
        store.heartbeat("receiver", "connected", account=ACCOUNT)
        store.heartbeat("worker", "idle")
        store.meta("last_event", int(time.time()))
        with patch("app.RECOVERY_FILE", str(path)), patch("app.DEMO", False):
            app.publish_recovery_status()
            stamp, event, idle = path.read_text().split()
            self.assertEqual(idle, "1")
            self.assertNotIn(ACCOUNT, path.read_text())
            self.job()
            app.publish_recovery_status()
            self.assertEqual(path.read_text().split()[-1], "0")

    def test_stale_receive_is_not_liveness_failure(self):
        import time
        store.heartbeat("receiver", "connected", account=ACCOUNT)
        store.heartbeat("worker", "idle")
        store.meta("last_pong", time.time())
        store.meta("last_rpc", time.time())
        store.meta("last_event", time.time() - 7200)
        data, _ = dashboard.snapshot()
        self.assertTrue(data["ready"])
        self.assertFalse(data["receive_recent"])
        store.meta("last_event", time.time())
        self.assertTrue(dashboard.snapshot()[0]["receive_recent"])

    def test_dashboard_auth_and_csrf(self):
        with patch("dashboard.password", return_value="test-password"):
            client = dashboard.app.test_client()
            self.assertEqual(client.get("/").status_code,401)
            self.assertEqual(client.get("/healthz").status_code,503)
            auth = ("admin","test-password")
            self.assertEqual(client.get("/",auth=auth).status_code,200)
            self.assertEqual(client.post("/settings",auth=auth,data={"prefix":"Test"}).status_code,403)
            result = client.post("/settings",auth=auth,data={"csrf":dashboard.csrf(),"prefix":"Test","translate":"on"})
            self.assertEqual(result.status_code,303)
            self.assertEqual(store.settings()["translation_target"], "en")
            self.assertEqual(store.settings()["prefix"],"Test")

    def test_german_translation_and_original_language(self):
        from types import SimpleNamespace
        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(text="Hello world")], SimpleNamespace(language="en"))
        with patch("translation.english_to_german", return_value="Hallo Welt") as translate:
            result = app.inference(model, "fake.wav", {**store.settings(), "translation_target": "de"})
        self.assertIn("Hello world", result)
        self.assertIn("Hallo Welt", result)
        translate.assert_called_once_with("Hello world")
        model.transcribe.assert_called_once()

    def test_translation_failure_keeps_original(self):
        from types import SimpleNamespace
        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(text="Hello world")], SimpleNamespace(language="en"))
        with patch("translation.english_to_german", side_effect=RuntimeError):
            result = app.inference(model, "fake.wav", {**store.settings(), "translation_target": "de"})
        self.assertIn("Hello world", result)
        self.assertIn("Translation unavailable", result)

    def test_demo_sample_routes_never_send_to_signal(self):
        with patch("dashboard.DEMO", True), patch("dashboard.password", return_value="test-password"):
            client = dashboard.app.test_client()
            auth = ("admin", "test-password")
            self.assertEqual(client.post("/pair", auth=auth, data={"csrf":dashboard.csrf()}).status_code,404)
            self.assertEqual(client.post("/demo/sample", auth=auth, data={"csrf":dashboard.csrf()}).status_code,303)
        from demo import DEMO_ACCOUNT, sample_body
        job = store.claim(DEMO_ACCOUNT)
        self.assertTrue(job["attachment"].startswith("sample-"))
        self.assertIn("Deutsche Übersetzung", sample_body({"prefix":"Test", "translation_target":"de"}))
        store.update(job["id"], status="ready", body="simulated")
        job = store.claim(DEMO_ACCOUNT)
        with patch("app.DEMO", True), patch("app.requests.post") as post:
            app.deliver(job, store.settings())
            post.assert_not_called()
        self.assertEqual(store.overview()[0], {"done":1})

    def test_group_pending_respects_disabled_setting(self):
        event = {"envelope":{"sourceNumber":AUTHOR,"dataMessage":{"timestamp":123,
                 "groupInfo":{"groupId":"YWJj"},
                 "attachments":[{"id":"audio","contentType":"audio/aac"}]}}}
        store.enqueue(event, ACCOUNT, {**store.settings(),"groups":True})
        self.assertIsNone(store.claim(ACCOUNT, allow_groups=False))
        self.assertIsNotNone(store.claim(ACCOUNT, allow_groups=True))

if __name__ == "__main__":
    unittest.main()
