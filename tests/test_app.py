"""Offline tests: python -m unittest discover tests. A fake API on 127.0.0.1; no key, no internet."""
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_demo  # noqa: E402
import server  # noqa: E402
import signspeak  # noqa: E402

KEY = "s8k_pk_FAKE_test_key_0000"
MP4 = b"\0\0\0\x18ftypisom" + b"A" * 5000
MOV = b"\0\0\0\x14ftypqt  " + b"C" * 500
WEBM = b"\x1aE\xdf\xa3\x01\0\0\0\0\0\0\x1fB\x82\x84webm" + b"B" * 5000


class FakeApi(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, status, obj, headers=None):
        raw = json.dumps(obj, indent=3).encode()
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def fail(self, status, code):
        self.send(status, {"error": {"type": "x", "code": code, "message": f"SECRET {KEY}"}},
                  {"request-id": "req_1"})

    def do_POST(self):
        api = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        api.log.append((self.path, dict(self.headers), body))
        if self.path == "/v1/files":
            if api.upload_error:
                return self.fail(*api.upload_error)
            n = sum(p == "/v1/files" for p, _, _ in api.log)
            api.uploads[f"file_{n}"] = body
            return self.send(201, {"id": f"file_{n}", "status": "processing"})
        if api.create_errors:
            return self.fail(*api.create_errors.pop(0))
        req, idem = json.loads(body), self.headers["Idempotency-Key"]
        tid = api.by_idem.setdefault(idem, f"slrtx_{len(api.by_idem) + 1}")
        api.jobs[tid] = req
        self.send(202, {"id": tid, "status": "queued"})

    def do_GET(self):
        api = self.server
        name = self.path.rsplit("/", 1)[1]
        if name.startswith("file_"):
            if name not in api.uploads:
                return self.fail(404, "not_found")
            return self.send(200, {"id": name, "status": api.file_status, "duration_sec": 12,
                                   "error": {"code": "unsupported_media", "message": KEY}})
        req = api.jobs[name]
        if api.job_error:
            return self.send(200, {"id": name, "status": "failed",
                                   "error": {"code": api.job_error, "message": KEY}})
        marker = "video A" if b"A" * 50 in api.uploads[req["input"]["file_id"]] else "video B"
        self.send(200, {"id": name, "status": "completed", "model": req["model"] + "-2026", "text": marker,
                        "completed_at": 1798700000, "usage": {"input_seconds": 12},
                        "segments": [{"id": "seg_1", "start": 0, "end": 1, "text": marker}]})

    def do_DELETE(self):
        self.server.uploads.pop(self.path.rsplit("/", 1)[1], None)
        self.send(200, {"deleted": True})


class Base(unittest.TestCase):
    def setUp(self):
        self.api = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        for name, value in dict(log=[], uploads={}, by_idem={}, jobs={}, upload_error=None, create_errors=[],
                                file_status="ready", job_error=None).items():
            setattr(self.api, name, value)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.servers = [self.api]
        threading.Thread(target=self.api.serve_forever, daemon=True).start()

    def tearDown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()
        self.tmp.cleanup()

    def client(self):
        return signspeak.Client(KEY, lambda: http.client.HTTPConnection(*self.api.server_address, timeout=5),
                                sleep=lambda s: None)

    def posts(self, path):
        return [x for x in self.api.log if x[0] == path]


class ClientTests(Base):
    def setUp(self):
        super().setUp()
        self.video = self.dir / "Private Name.mp4"
        self.video.write_bytes(MP4)

    def run_model(self, model="iris.5.glimpse", **kw):
        return self.client().translate(self.video, model, self.dir / "s.json", self.dir / f"{model}.json", **kw)

    def assertCode(self, code, **kw):
        with self.assertRaises(signspeak.ApiError) as caught:
            self.run_model(**kw)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(KEY, str(caught.exception))
        self.assertNotIn("SECRET", str(caught.exception))

    def test_upload_format_and_file_reuse(self):
        self.run_model()
        self.run_model("iris.5.glance")
        self.run_model()  # already saved: no new job
        (_, headers, body), = self.posts("/v1/files")
        self.assertLess(body.index(b'name="purpose"'), body.index(b'name="file"'))
        self.assertIn(MP4, body)
        self.assertNotIn(b"Private Name", body)
        self.assertEqual(headers["Authorization"], "Bearer " + KEY)
        jobs = self.posts("/v1/sign/translations")
        self.assertEqual(len(jobs), 2)
        self.assertNotEqual(jobs[0][1]["Idempotency-Key"], jobs[1][1]["Idempotency-Key"])
        self.assertIn(b'   "id"', (self.dir / "iris.5.glimpse.json").read_bytes())  # exact bytes

    def test_retry_reuses_idempotency_key(self):
        self.api.create_errors = [(503, "overloaded"), (500, "internal_error")]
        self.run_model()
        keys = {h["Idempotency-Key"] for _, h, _ in self.posts("/v1/sign/translations")}
        self.assertEqual((len(self.posts("/v1/sign/translations")), len(keys)), (3, 1))

    def test_payment_and_quota_stop_at_once(self):
        for status, code in ((402, "insufficient_credits"), (429, "quota_exceeded"), (401, "invalid_api_key")):
            self.api.log.clear()
            self.api.create_errors = [(status, code)]
            self.assertCode(code)
            self.assertEqual(len(self.posts("/v1/sign/translations")), 1)

    def test_upload_never_retried(self):
        self.api.upload_error = (503, "overloaded")
        self.assertCode("overloaded")
        self.assertEqual(len(self.posts("/v1/files")), 1)

    def test_rejected_failed_too_long_and_stuck(self):
        self.api.file_status = "rejected"
        self.assertCode("unsupported_media")
        self.api.file_status = "processing"
        self.assertCode("timeout")
        self.api.file_status = "ready"
        self.assertCode("too_long", max_seconds=5)
        self.assertEqual(self.posts("/v1/sign/translations"), [])
        self.api.job_error = "processing_failed"
        self.assertCode("processing_failed")
        self.api.job_error = None
        self.assertEqual(self.run_model()["text"], "video A")
        self.assertEqual(len(self.api.by_idem), 2)  # a failed job is followed by a new one

    def test_expired_upload_is_sent_again(self):
        self.run_model()
        self.api.uploads.clear()
        self.run_model("iris.5.glance")
        self.assertEqual(len(self.posts("/v1/files")), 2)

    def test_location_is_not_uploaded(self):
        box = lambda kind, data: (8 + len(data)).to_bytes(4, "big") + kind + data  # noqa: E731
        clip = MP4[:24].ljust(24, b"\0") + box(b"moov", box(b"mvhd", b"\0" * 4 + b"DATEDATE" + b"k" * 8)
                                              + box(b"udta", b"GPS+33.5")) + box(b"mdat", b"A" * 99)
        self.video.write_bytes(clip)
        self.run_model()
        (_, _, body), = self.posts("/v1/files")
        self.assertNotIn(b"GPS", body)
        self.assertNotIn(b"DATE", body)
        self.assertIn(b"k" * 8, body)
        self.assertIn(box(b"mdat", b"A" * 99), body)
        self.assertEqual(self.video.read_bytes(), clip)  # the original is untouched

    def test_malformed_key_is_not_echoed(self):
        with mock.patch.dict("os.environ", {"SIGN_SPEAK_API_KEY": "s8k_pk_bad\nvalue"}):
            with self.assertRaises(signspeak.ApiError) as caught:
                signspeak.load_key()
        self.assertNotIn("value", str(caught.exception))


class ServerTests(Base):
    def setUp(self):
        super().setUp()
        self.journal = server.Journal(self.dir / "data", self.client)
        self.app = server.Server(0, self.journal)
        self.servers.append(self.app)
        threading.Thread(target=self.app.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{self.app.server_address[1]}"

    def ask(self, method, path, body=None, **headers):
        conn = http.client.HTTPConnection(self.host, timeout=5)
        send = {"Origin": "http://" + self.host} if method == "POST" else {}
        send.update({k.replace("_", "-"): v for k, v in headers.items()})
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        conn.request(method, path, body, {k: v for k, v in send.items() if v is not None})
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        self.assertNotIn(KEY.encode(), raw)
        return res, (json.loads(raw) if "json" in (res.getheader("Content-Type") or "") else raw)

    def new(self, video=MP4):
        res, entry = self.ask("POST", "/api/entries", video)
        self.assertEqual(res.status, 201)
        return entry["id"]

    def finish(self, entry_id):
        for _ in range(200):
            entry = self.ask("GET", f"/api/entries/{entry_id}")[1]
            if entry["job"]["state"] != "running":
                return entry
            time.sleep(0.02)
        self.fail("job did not finish")

    def translate(self, entry_id, model="iris.5.glance"):
        return self.ask("POST", f"/api/entries/{entry_id}/translate", {"model": model, "consent": True})[0]

    def test_foreign_host_and_origin(self):
        self.assertEqual(self.ask("GET", "/api/entries", Host="evil.example")[0].status, 403)
        self.assertEqual(self.ask("GET", "/api/entries", Origin="http://evil.example")[0].status, 403)
        for origin in ("http://evil.example", "null", None):
            self.assertEqual(self.ask("POST", "/api/entries", MP4, Origin=origin)[0].status, 403)
        self.assertEqual(self.journal.list(), [])

    def test_import_types_and_original_kept(self):
        for video, name in ((MP4, "original.mp4"), (WEBM, "original.webm"), (MOV, "original.mov")):
            self.assertEqual((self.journal.entries / self.new(video) / name).read_bytes(), video)
        self.assertEqual(self.ask("POST", "/api/entries", b"not a video at all")[0].status, 415)
        self.assertEqual(len(list(self.journal.entries.iterdir())), 3)

    def test_paths_cannot_escape(self):
        for path in ("/../signspeak.py", "/static/../server.py", "/api/entries/..", "/video/..%2f..",
                     "/video/20260101-000000-00000000"):
            self.assertEqual(self.ask("GET", path)[0].status, 404)

    def test_video_ranges(self):
        url = "/video/" + self.new()
        res, raw = self.ask("GET", url, Range="bytes=4-11")
        self.assertEqual((res.status, raw), (206, b"ftypisom"))
        self.assertEqual(res.getheader("Content-Range"), f"bytes 4-11/{len(MP4)}")
        self.assertEqual(self.ask("GET", url, Range="bytes=-3")[1], b"AAA")
        self.assertEqual(self.ask("GET", url, Range="bytes=999999-")[0].status, 416)
        self.assertEqual(self.ask("GET", url)[1], MP4)

    def test_consent_required(self):
        entry_id = self.new()
        res, _ = self.ask("POST", f"/api/entries/{entry_id}/translate", {"model": "iris.5.glance"})
        self.assertEqual((res.status, self.api.log), (400, []))

    def test_edit_leaves_machine_text_untouched(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        folder = self.journal.entries / entry_id
        raw = (folder / "machine/iris.5.glance.json").read_bytes()
        self.ask("POST", f"/api/entries/{entry_id}/save", {"title": "My\nday", "text": "Edited \u2014 line\r\ntwo"})
        entry = self.ask("GET", f"/api/entries/{entry_id}")[1]
        self.assertEqual((entry["title"], entry["transcript"]), ("My day", "Edited \u2014 line\ntwo"))
        self.assertEqual((folder / "machine/iris.5.glance.json").read_bytes(), raw)
        self.assertEqual((folder / "original.mp4").read_bytes(), MP4)
        for part in ("(original.mp4)", "(transcript.txt)", "(machine/iris.5.glance.json)", "> video A",
                     "iris.5.glance-2026"):
            self.assertIn(part, entry["markdown"])

    def test_two_entries_do_not_cross(self):
        a, b = self.new(MP4), self.new(WEBM)
        self.translate(a), self.translate(b)
        self.assertEqual(self.finish(a)["machine"][0]["text"], "video A")
        self.assertEqual(self.finish(b)["machine"][0]["text"], "video B")

    def test_api_failure_keeps_recording_and_can_retry(self):
        entry_id = self.new()
        self.api.create_errors = [(402, "insufficient_credits")]
        self.translate(entry_id)
        job = self.finish(entry_id)["job"]
        self.assertEqual(job["state"], "failed")
        self.assertIn("no credits", job["error"])
        self.assertTrue((self.journal.entries / entry_id / "original.mp4").exists())
        self.translate(entry_id)
        self.assertEqual(self.finish(entry_id)["job"]["state"], "done")
        self.assertEqual(len(self.posts("/v1/files")), 1)

    def test_delete_upload(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.assertTrue(self.finish(entry_id)["uploaded"])
        entry = self.ask("POST", f"/api/entries/{entry_id}/delete-upload", {})[1]
        self.assertEqual((entry["uploaded"], self.api.uploads), (False, {}))

    def test_stand_in_is_labelled_and_offline(self):
        journal = server.Journal(self.dir / "si", lambda: server.StandInClient(0), stand_in=True)
        self.app.journal = journal
        entry_id = self.new()
        with mock.patch.object(signspeak, "load_key", side_effect=AssertionError):
            self.assertTrue(self.ask("GET", "/api/config")[1]["stand_in"])
            self.translate(entry_id)
            entry = self.finish(entry_id)
        self.assertEqual(self.api.log, [])
        self.assertTrue(entry["machine"][0]["stand_in"])
        self.assertIn("STAND-IN", entry["machine"][0]["text"])
        self.assertIn("Stand-in entry", entry["markdown"])
        raw = journal.entries / entry_id / "machine/iris.5.glance.json"
        with self.assertRaises(SystemExit):
            build_demo.public_result(json.loads(raw.read_text()))


class DemoTests(unittest.TestCase):
    def test_only_public_fields_are_copied(self):
        out = build_demo.public_result({
            "id": "slrtx_9", "object": "sign.translation", "status": "completed", "model": "iris.5.glance-1",
            "text": "Hi", "completed_at": 1798700000, "metadata": {"x": 1},
            "segments": [{"id": "seg_9", "start": 0, "end": 1, "text": "Hi"}]})
        self.assertNotIn("_9", json.dumps(out))
        self.assertEqual(set(out), {"model", "completed", "text", "segments"})


if __name__ == "__main__":
    unittest.main()
