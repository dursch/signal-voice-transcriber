import base64
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store

ACCOUNT = "+49123456789"
AUTHOR = "+49987654321"

def event(**extra):
    return {"envelope": {"sourceNumber": AUTHOR, "timestamp": 123,
                         "dataMessage": {"timestamp": 123, "attachments": [
                             {"id": "audio-1", "contentType": "audio/aac"}], **extra}}}

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = store.DB
        store.DB = Path(self.tmp.name) / "state.db"
        store.init()
        self.config = store.settings()

    def tearDown(self):
        store.DB = self.old
        self.tmp.cleanup()

    def test_queue_dedup_and_delivery(self):
        self.assertEqual(store.enqueue(event(), ACCOUNT, self.config), 1)
        self.assertEqual(store.enqueue(event(), ACCOUNT, self.config), 0)
        job = store.claim(ACCOUNT)
        self.assertEqual(job["recipient"], AUTHOR)
        self.assertEqual(job["attempts"], 1)
        store.update(job["id"], status="ready", body="hello")
        self.assertEqual(store.claim(ACCOUNT)["status"], "sending")
        store.recover()
        self.assertEqual(store.overview()[0], {"uncertain": 1})
        self.assertIsNone(store.claim(ACCOUNT))
        store.retry(job["id"])
        self.assertEqual(store.claim(ACCOUNT)["body"], "hello")

    def test_disk_reserve_blocks_new_work_not_ready_replies(self):
        store.enqueue(event(), ACCOUNT, self.config)
        self.assertIsNone(store.claim(ACCOUNT, allow_processing=False))
        self.assertEqual(store.overview()[0], {"queued": 1})
        job = store.claim(ACCOUNT)
        store.update(job["id"], status="ready", body="hello")
        self.assertEqual(store.claim(ACCOUNT, allow_processing=False)["status"], "sending")

    def test_worker_crash_requeues(self):
        store.enqueue(event(), ACCOUNT, self.config)
        job = store.claim(ACCOUNT)
        store.recover()
        self.assertEqual(store.claim(ACCOUNT)["id"], job["id"])

    def test_retry_exhausted(self):
        store.enqueue(event(), ACCOUNT, self.config)
        job = store.claim(ACCOUNT)
        job["attempts"] = store.MAX_ATTEMPTS
        store.retry_later(job, "error")
        self.assertEqual(store.overview()[0], {"failed": 1})
        self.assertIsNone(store.claim(ACCOUNT))

    def test_privacy_filters_and_group(self):
        self.assertFalse(store.events(event(viewOnce=True), ACCOUNT, self.config))
        self.assertFalse(store.events(event(expiresInSeconds=60), ACCOUNT, self.config))
        self.assertFalse(store.events(event(attachments=[{"id":"x","contentType":"image/jpeg"}]), ACCOUNT, self.config))
        self.assertFalse(store.events(event(groupInfo={"groupId":"YWJj"}), ACCOUNT, self.config))
        group = store.events(event(groupInfo={"groupId":"YWJj"}), ACCOUNT, {**self.config, "groups":True})[0]
        self.assertEqual(group[2], "group." + base64.b64encode(b"YWJj").decode())

    def test_wrapped_events_and_account_isolation(self):
        wrapped = {"params":{"account":ACCOUNT, "result":event()}}
        self.assertEqual(store.enqueue(wrapped, ACCOUNT, self.config), 1)
        self.assertIsNone(store.claim(AUTHOR))
        self.assertFalse(store.events({"params":{"account":AUTHOR, **event()}}, ACCOUNT, self.config))

    def test_legacy_dedup(self):
        with store.db() as c:
            c.execute("CREATE TABLE processed_messages(chat_key TEXT, message_ts INTEGER)")
            c.execute("INSERT INTO processed_messages VALUES(?,?)", (f"{AUTHOR}:123",123))
        self.assertEqual(store.enqueue(event(),ACCOUNT,self.config),0)

    def test_settings_persist(self):
        store.save_settings({**self.config,"paused":True,"translate":True})
        store.init()
        self.assertTrue(store.settings()["paused"])
        self.assertTrue(store.settings()["translate"])

    def test_multiple_attachments(self):
        payload = event(attachments=[{"id":"one","contentType":"audio/aac"},{"id":"two","contentType":"audio/ogg"}])
        self.assertEqual(store.enqueue(payload,ACCOUNT,self.config),2)
        self.assertEqual(store.enqueue(payload,ACCOUNT,self.config),0)

if __name__ == "__main__":
    unittest.main()
