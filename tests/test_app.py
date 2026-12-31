"""Offline tests: python -m unittest discover tests. A fake API on 127.0.0.1; no key, no internet."""
import http.client
import io
import json
import re
import sys
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_demo  # noqa: E402
import server  # noqa: E402
import signspeak  # noqa: E402

KEY = "s8k_pk_FAKE_test_key_0000"
def box(kind, data, wide=False):
    size = len(data) + (16 if wide else 8)
    return (b"\0\0\0\1" + kind + size.to_bytes(8, "big") if wide else size.to_bytes(4, "big") + kind) + data


def ebml(kind, data, unknown=False):
    return kind + (b"\x01" + b"\xff" * 7 if unknown else (1 << 56 | len(data)).to_bytes(8, "big")) + data


def track(handler):
    return box(b"trak", box(b"mdia", box(b"hdlr", b"\0" * 8 + handler + b"\0" * 13)))


def webm(segment, **kw):
    return ebml(b"\x1aE\xdf\xa3", b"\x42\x82\x84webm") + ebml(b"\x18\x53\x80\x67", segment, **kw)


INFO, TRACKS, CLUSTER, TAGS = b"\x15I\xa9f", b"\x16T\xaek", b"\x1f\x43\xb6\x75", b"\x12T\xc3g"
FTYP = box(b"ftyp", b"isom" + b"\0" * 12)
MP4 = FTYP + box(b"mdat", b"A" * 5000)
MOV = box(b"ftyp", b"qt  " + b"\0" * 12) + box(b"mdat", b"C" * 500)
WEBM = webm(ebml(CLUSTER, ebml(b"\xa3", b"B" * 5000)))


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
                  {"request-id": self.server.request_id})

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
                                   "error": {"code": "unsupported_media", "message": "SECRET"}})
        if api.job_down:
            return self.fail(503, "overloaded")
        req = api.jobs[name]
        if api.job_error:
            return self.send(200, {"id": name, "status": "failed",
                                   "error": {"code": api.job_error, "message": "SECRET"}})
        marker = api.marker or "video A" if b"A" * 50 in api.uploads[req["input"]["file_id"]] else "video B"
        self.send(200, {"id": name, "status": "completed", "model": req["model"] + "-2026", "text": marker,
                        "completed_at": 1798700000, "usage": {"input_seconds": 12},
                        "segments": [{"id": "seg_1", "start": 0, "end": 1, "text": marker}]})

    def do_DELETE(self):
        if self.server.delete_error:
            return self.fail(*self.server.delete_error)
        self.server.uploads.pop(self.path.rsplit("/", 1)[1], None)
        self.send(200, {"deleted": True})


class Base(unittest.TestCase):
    def setUp(self):
        self.api = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        for name, value in dict(log=[], uploads={}, by_idem={}, jobs={}, upload_error=None, create_errors=[],
                                file_status="ready", job_error=None, request_id="req_1",
                                marker=None, job_down=False,
                                delete_error=None).items():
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

    def cleaned(self, clip):
        """What the fake API received for this clip."""
        self.api.log.clear()
        self.video.write_bytes(clip)
        self.client().upload(self.video)
        (_, _, body), = self.posts("/v1/files")
        self.assertEqual(self.video.read_bytes(), clip)  # the original is untouched
        self.assertNotIn(b"GPS", body)
        self.assertNotIn(b"DATE", body)
        return body

    def test_mp4_metadata_is_not_uploaded(self):
        big = b"GPS+33.5" + b"x" * (17 << 20)  # larger than the old 16 MiB limit
        media = box(b"mdat", b"A" * 99)
        for tag in (box(b"udta", b"GPS+33.5"), box(b"udta", big), box(b"meta", b"GPS", wide=True),
                    box(b"free", b"GPS"), box(b"new!", b"GPS")):
            head = box(b"mvhd", b"\0" * 4 + b"DATEDATE" + b"k" * 8)
            body = self.cleaned(FTYP + tag + box(b"moov", head + track(b"vide") + tag) + media + tag)
            self.assertIn(media, body)
            self.assertIn(b"k" * 8, body)

    def test_webm_metadata_is_not_uploaded(self):
        tag = ebml(TAGS, b"LOCATION GPS+33.5")
        video = ebml(TRACKS, ebml(b"\xae", b"\x83\x81\x01" + ebml(b"\x53\x6e", b"GPS name")))
        info = ebml(INFO, ebml(b"\x57\x41", b"GPS app") + ebml(b"\x7b\xa9", b"GPS title") + b"\x44\x61\x84DATE")
        block = ebml(b"\xa3", b"B" * 99)
        for live in (False, True):  # browsers record with unknown sizes
            segment = info + video + ebml(CLUSTER, block, live) + tag + ebml(CLUSTER, block, live) + tag
            self.assertEqual(self.cleaned(webm(segment, unknown=live)).count(block), 2)

    def test_what_cannot_be_cleaned_is_not_sent(self):
        bad = [FTYP + box(b"moov", track(b"meta")) + box(b"mdat", b"GPS"),  # timed GPS track
               FTYP + box(b"moov", box(b"udta", b"GPS"))[:-2],  # cut off
               FTYP + b"\0\0\0\x04moov",
               webm(ebml(TRACKS, ebml(b"\xae", b"\x83\x81\x21"))),  # timed data track
               webm(ebml(TAGS, b"GPS"))[:-2], webm(ebml(TAGS, b"GPS", unknown=True)),
               b"something else entirely"]
        for clip in bad:
            self.video.write_bytes(clip)
            self.assertCode("cannot_clean")
        self.assertEqual(self.api.log, [])

    def test_echoed_key_is_dropped(self):
        self.api.request_id = KEY
        self.api.create_errors = [(402, "insufficient_credits")]
        self.assertCode("insufficient_credits")  # also checks that the key is absent
        self.api.create_errors = [(400, KEY)]
        self.assertCode("unknown_error")
        with mock.patch.object(self.api, "marker", KEY):
            self.assertCode("bad_response")
        self.assertFalse((self.dir / "iris.5.glimpse.json").exists())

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
        if isinstance(body, dict) and path.endswith("/save") and "parents" not in body:  # as a page just opened would
            entry = self.ask("GET", path[:-5])[1]
            body = {**body, "parents": [entry["rev"]], "rev": uuid.uuid4().hex}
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
        return self.ask("POST", f"/api/entries/{entry_id}/translate", {"model": model, "consent": True,
                                                                  "stand_in": self.app.journal.stand_in})[0]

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

    def test_consent_and_matching_mode_required(self):
        entry_id = self.new()
        for body, status in (({"consent": True}, 409), ({"consent": True, "stand_in": True}, 409),
                             ({"consent": True, "stand_in": 0}, 409), ({"stand_in": False}, 400),
                             ({"consent": False, "stand_in": False}, 400), ({"consent": 1, "stand_in": False}, 400)):
            res, _ = self.ask("POST", f"/api/entries/{entry_id}/translate", {"model": "iris.5.glance", **body})
            self.assertEqual((res.status, self.api.log), (status, []))
        self.assertIsNone(self.ask("GET", f"/api/entries/{entry_id}")[1]["job"])

    def test_pressing_the_button_is_the_only_way_to_send(self):
        script = (server.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        page = (server.ROOT / "static" / "index.html").read_text(encoding="utf-8")
        # Consent is true only while the notice is shown, and only the click handler starts a translation.
        self.assertIn('consent: !$("notice").hidden, check: isCheck(), stand_in: config.stand_in', script)
        self.assertEqual(script.count("/translate`"), 1)
        self.assertEqual(re.findall(r".*\btranslate\b[;(].*", script),
                         ["async function translate(event) {", '$("btn-translate").onclick = translate;'])
        self.assertNotIn('type="checkbox"', page)
        self.assertNotIn("<form", page)
        self.assertLess(page.index('id="notice"'), page.index('id="btn-translate"'))
        self.assertNotIn("consent: true", script)

    def test_echoed_key_never_reaches_the_browser(self):
        self.api.request_id = KEY
        self.api.create_errors = [(402, "insufficient_credits")]
        entry_id = self.new()
        self.translate(entry_id)
        self.assertIn("no credits", self.finish(entry_id)["job"]["error"])  # ask() checks every reply for the key

    def test_check_never_sends_and_consent_time_is_kept(self):
        entry_id = self.new()
        url, meta = f"/api/entries/{entry_id}/translate", self.journal.entries / entry_id / "meta.json"
        check = {"model": "iris.5.glance", "consent": True, "check": True, "stand_in": False}
        self.assertEqual(self.ask("POST", url, check)[0].status, 409)  # no job to check
        self.assertEqual(self.api.log, [])
        self.assertNotIn("consent", json.loads(meta.read_text()))
        self.api.job_down = True
        self.translate(entry_id)
        self.finish(entry_id)
        agreed = json.loads(meta.read_text())["consent"]
        self.api.job_down = False
        time.sleep(1.1)
        sent = len(self.api.log)
        self.assertEqual(self.ask("POST", url, check)[0].status, 200)
        self.assertEqual(self.finish(entry_id)["job"]["state"], "done")
        self.assertEqual(len(self.api.log), sent)  # the log holds every POST
        self.assertEqual(json.loads(meta.read_text())["consent"], agreed)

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

    def test_changes_are_recorded_against_the_right_draft(self):
        entry_id = self.new()
        for model in ("iris.5.glimpse", "iris.5.glance"):
            self.translate(entry_id, model)
            self.finish(entry_id)
        folder, url = self.journal.entries / entry_id, f"/api/entries/{entry_id}/save"
        raw = (folder / "machine/iris.5.glimpse.json").read_bytes()
        save = lambda **body: self.ask("POST", url, {"title": "", **body})  # noqa: E731
        entry = save(text="video <B> *now*", base="iris.5.glimpse")[1]
        self.assertEqual(entry["changes"]["parts"], [["same", "video"], ["removed", "A"], ["added", "<B> *now*"]])
        self.assertEqual((entry["changes"]["removed"], entry["changes"]["added"]), (1, 2))
        self.assertIn("Sign-Speak's translation, by `iris.5.glimpse-2026`, compared with my journal entry: "
                      "1 word removed, 2 words added.", entry["markdown"])
        self.assertIn(r"video <del>A</del> <ins>&lt;B> \*now\*</ins>", entry["markdown"])
        diff = (folder / "changes.diff").read_text(encoding="utf-8")
        self.assertIn("--- Sign-Speak's translation by iris.5.glimpse-2026 (machine/iris.5.glimpse.json)\n"
                      "+++ My journal entry (transcript.txt)\n", diff)
        self.assertIn("video [-A-] {+<B> *now*+}", diff)
        self.assertEqual((folder / "machine/iris.5.glimpse.json").read_bytes(), raw)
        entry = save(text="video  A\n", base="iris.5.glance")[1]
        self.assertIn("by `iris.5.glance-2026`, compared with my journal entry: No changes.", entry["markdown"])
        entry = save(text="all my own", base=None)[1]  # not started from a draft
        self.assertIsNone(entry["changes"])
        self.assertNotIn("## Changes", entry["markdown"])
        self.assertFalse((folder / "changes.diff").exists())
        self.assertEqual(save(text="x", base="iris.5.gaze")[0].status, 400)
        self.assertEqual((folder / "transcript.txt").read_text(), "all my own")

    def test_entry_saved_before_changes_were_recorded(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        folder = self.journal.entries / entry_id
        (folder / "transcript.txt").write_text("video A corrected", encoding="utf-8")  # as an older version left it
        entry = self.ask("GET", f"/api/entries/{entry_id}")[1]
        self.assertEqual((entry["base"], entry["changes"]["added"]), ("iris.5.glance", 1))
        self.assertFalse((folder / "changes.diff").exists())  # opening alone writes nothing
        entry = self.ask("POST", f"/api/entries/{entry_id}/save",
                         {"title": "", "text": entry["transcript"], "base": entry["base"]})[1]
        self.assertIn("0 words removed, 1 word added", entry["markdown"])
        self.assertTrue((folder / "changes.diff").exists())

    def test_delete_moves_to_trash_and_can_be_undone(self):
        entry_id, other = self.new(), self.new(WEBM)
        self.translate(entry_id)
        self.finish(entry_id)
        folder = self.journal.entries / entry_id
        before = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        reply = self.ask("POST", f"/api/entries/{entry_id}/delete", {})[1]
        self.assertTrue(reply["still_at_sign_speak"])
        self.assertEqual(len(self.api.uploads), 1)  # not deleted there unless asked
        trash = self.dir / "data" / "trash" / entry_id
        self.assertEqual({p.relative_to(trash): p.read_bytes() for p in trash.rglob("*") if p.is_file()}, before)
        self.assertEqual([e["id"] for e in self.journal.list()], [other])
        self.assertEqual(self.ask("GET", f"/api/entries/{entry_id}")[0].status, 404)
        self.assertEqual(self.ask("POST", f"/api/entries/{entry_id}/restore", {})[0].status, 200)
        self.assertEqual({p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}, before)
        self.assertEqual(self.ask("POST", f"/api/entries/{entry_id}/restore", {})[0].status, 404)

    def test_delete_at_sign_speak_too_only_when_confirmed(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        url = f"/api/entries/{entry_id}/delete"
        self.api.delete_error = (401, "invalid_api_key")
        res, reply = self.ask("POST", url, {"at_sign_speak": True})
        self.assertEqual(res.status, 502)
        self.assertIn("Nothing was deleted", reply["error"])
        self.assertTrue((self.journal.entries / entry_id / "original.mp4").exists())
        self.api.delete_error = None
        with mock.patch.object(server.signspeak, "replace", side_effect=PermissionError):
            with self.assertRaises(server.Problem) as caught:
                self.journal.move(self.journal.entries / entry_id, self.dir / "elsewhere")
        self.assertIn("not moved", str(caught.exception))
        with mock.patch.object(self.journal, "move", side_effect=server.Problem(409, "File open.")):
            reply = self.ask("POST", url, {"at_sign_speak": True})[1]
        self.assertIn("The copy at Sign-Speak is deleted, but the entry is still here", reply["error"])
        self.assertEqual(self.api.uploads, {})
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        url = f"/api/entries/{entry_id}/delete"
        self.assertFalse(self.ask("POST", url, {"at_sign_speak": True})[1]["still_at_sign_speak"])
        self.assertEqual(self.api.uploads, {})

    def test_delete_refused_while_running_or_from_elsewhere(self):
        entry_id = self.new()
        self.journal.jobs[entry_id] = {"state": "running", "model": "iris.5.glance", "step": "translating"}
        for body in ({}, {"at_sign_speak": True}):
            self.assertEqual(self.ask("POST", f"/api/entries/{entry_id}/delete", body)[0].status, 409)
        self.journal.jobs.clear()
        self.assertEqual(self.ask("POST", f"/api/entries/{entry_id}/delete", {}, Origin="http://evil.example")[0].status, 403)
        self.assertEqual(self.ask("POST", "/api/entries/../delete", {})[0].status, 404)
        self.assertEqual(len(self.journal.list()), 1)

    def test_older_words_never_replace_newer_ones(self):
        entry_id = self.new()
        url, folder = f"/api/entries/{entry_id}/save", self.journal.entries / entry_id
        first = self.ask("GET", f"/api/entries/{entry_id}")[1]["rev"]

        def save(text, parents, rev, title=""):
            return self.ask("POST", url, {"title": title, "text": text, "base": None, "parents": parents, "rev": rev})
        self.assertEqual(save("one", [first], "rev-00001")[1]["rev"], "rev-00001")
        # The answer to the first save was lost; the next one names both versions it may replace.
        self.assertEqual(save("one two", [first, "rev-00001"], "rev-00002")[0].status, 200)
        # Late or from another window: refused, and nothing changes.
        before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
        self.assertEqual(save("one", [first], "rev-00001")[0].status, 412)
        self.assertEqual(save("one two", [first], "rev-00003", title="Old title")[0].status, 412)
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}, before)
        self.assertEqual(save("one two", [first], "rev-00004")[0].status, 200)  # the same words again
        self.app.journal = self.journal = server.Journal(self.dir / "data", self.client)  # a restart
        self.assertEqual(save("x", [first], "rev-00005")[0].status, 412)
        self.assertEqual(save("three", ["rev-00002"], "rev-00005")[1]["transcript"], "three")
        (folder / "transcript.txt").write_text("edited in another program", encoding="utf-8")
        self.assertEqual(save("four", ["rev-00005"], "rev-00006")[0].status, 412)
        rev = self.ask("GET", f"/api/entries/{entry_id}")[1]["rev"]
        self.assertEqual(save("four", [rev], "rev-00006")[0].status, 200)
        for body in ({"title": "", "text": "old page", "parents": None}, {"title": "", "text": "x", "parents": [rev], "rev": "../x"}):
            self.assertEqual(self.ask("POST", url, body)[0].status, 409)
        self.assertEqual((folder / "transcript.txt").read_text(), "four")

    def test_failed_save_keeps_the_last_words_and_can_repeat(self):
        entry_id = self.new()
        url, folder = f"/api/entries/{entry_id}/save", self.journal.entries / entry_id
        self.ask("POST", url, {"title": "T", "text": "good"})
        rev = self.ask("GET", f"/api/entries/{entry_id}")[1]["rev"]
        body = {"title": "T", "text": "better", "base": None, "parents": [rev], "rev": "rev-00002"}
        with mock.patch.object(server.signspeak, "replace", side_effect=PermissionError):
            self.assertEqual(self.ask("POST", url, body)[0].status, 500)
        self.assertEqual((folder / "transcript.txt").read_text(), "good")
        with mock.patch.object(self.journal, "write_markdown", side_effect=OSError):  # stopped after the words
            self.assertEqual(self.ask("POST", url, body)[0].status, 500)
        # The page typed on; it still names the save that stopped, because that one may have been written.
        more = {**body, "text": "better still", "parents": [rev, "rev-00002"], "rev": "rev-00003"}
        self.assertIn("better still", self.ask("POST", url, more)[1]["markdown"])

    def test_title_alone_does_not_hide_the_translation(self):
        entry_id = self.new()
        url = f"/api/entries/{entry_id}/save"
        entry = self.ask("POST", url, {"title": "Only a title", "text": "", "base": None})[1]
        self.assertEqual((entry["title"], entry["transcript"]), ("Only a title", None))
        self.assertIn("_Not written yet._", entry["markdown"])
        self.translate(entry_id)
        self.finish(entry_id)
        entry = self.ask("POST", url, {"title": "Only a title", "text": "video A", "base": "iris.5.glance"})[1]
        self.assertIn("## Journal entry (Sign-Speak draft, not edited)", entry["markdown"])

    def test_list_carries_the_words_to_search(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        self.ask("POST", f"/api/entries/{entry_id}/save", {"title": "Beach", "text": "my own words"})
        entry = self.ask("GET", "/api/entries")[1][0]
        self.assertEqual((entry["title"], entry["text"], entry["translation"]), ("Beach", "my own words", "video A"))

    def test_entry_without_a_video(self):
        entry = self.ask("POST", "/api/written-entries", {})[1]
        entry_id = entry["id"]
        url, folder = f"/api/entries/{entry_id}", self.journal.entries / entry_id
        self.assertEqual((entry["video"], entry["transcript"], entry["changes"]), (None, None, None))
        self.assertEqual(self.ask("POST", "/api/written-entries", {})[1]["id"], entry_id)  # still blank: used again
        entry = self.ask("POST", url + "/save", {"title": "Rain", "text": "I wrote this.", "base": None})[1]
        self.assertIn("## My journal entry\n\nI wrote this.", entry["markdown"])
        self.assertIn("This entry has no video", entry["markdown"])
        self.assertNotRegex(entry["markdown"], "original|translation|machine")
        self.assertNotEqual(self.ask("POST", "/api/written-entries", {})[1]["id"], entry_id)
        self.assertEqual(self.translate(entry_id).status, 400)
        self.assertEqual(self.ask("POST", url + "/delete", {"at_sign_speak": True})[0].status, 400)
        self.assertEqual(self.ask("GET", f"/video/{entry_id}")[0].status, 404)
        self.assertNotIn("consent", json.loads((folder / "meta.json").read_text()))
        self.assertEqual(self.ask("POST", url + "/delete", {})[1]["still_at_sign_speak"], False)
        deleted = self.ask("GET", "/api/trash")[1]["entries"]
        self.assertEqual([(e["id"], e["title"], e["video"]) for e in deleted], [(entry_id, "Rain", None)])
        self.assertEqual(self.ask("POST", url + "/restore", {})[1]["transcript"], "I wrote this.")
        self.assertEqual(self.ask("GET", "/api/trash")[1]["entries"], [])
        self.assertEqual(self.api.log, [])

    def written(self, text="I wrote this.", title="Rain"):
        entry_id = self.ask("POST", "/api/written-entries", {})[1]["id"]
        return self.ask("POST", f"/api/entries/{entry_id}/save", {"title": title, "text": text, "base": None})[1]

    def test_add_a_video_to_a_written_entry(self):
        before = self.written()
        url, folder = f"/api/entries/{before['id']}", self.journal.entries / before["id"]
        for bad, status in ((b"not a video at all", 415), (b"", 400)):
            self.assertEqual(self.ask("POST", url + "/video", bad)[0].status, status)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["entry.md", "meta.json", "transcript.txt"])
        res, entry = self.ask("POST", url + "/video", MP4)
        self.assertEqual((res.status, entry["video"], (folder / "original.mp4").read_bytes()), (200, "original.mp4", MP4))
        for same in ("id", "title", "created", "edited", "transcript", "rev"):
            self.assertEqual(entry[same], before[same], same)
        self.assertIn("[Original signed video](original.mp4), added ", entry["markdown"])
        self.assertNotIn("no video", entry["markdown"])
        self.assertEqual(self.api.log, [])  # nothing is sent by adding
        self.assertEqual(self.ask("POST", url + "/video", MP4)[0].status, 200)  # a lost answer, asked again
        for other in (WEBM, FTYP + box(b"mdat", b"Z" * 5000)):  # another size, then the same size
            self.assertEqual(self.ask("POST", url + "/video", other)[0].status, 409)
        self.assertEqual((folder / "original.mp4").read_bytes(), MP4)
        self.assertFalse(list(folder.glob("*.part")))
        self.assertEqual(self.ask("POST", f"/api/entries/{self.new()}/video", WEBM)[0].status, 409)  # began with a video
        self.translate(before["id"])
        entry = self.finish(before["id"])
        self.assertEqual((entry["transcript"], entry["base"], entry["changes"]), ("I wrote this.", None, None))
        self.assertIn("## My journal entry\n\nI wrote this.", entry["markdown"])
        self.ask("POST", url + "/delete", {})
        self.assertEqual(self.ask("GET", "/api/trash")[1]["entries"][0]["video"], "original.mp4")
        self.assertEqual(self.ask("POST", url + "/video", MP4)[0].status, 404)
        self.assertEqual(self.ask("POST", url + "/restore", {})[1]["video"], "original.mp4")

    def test_a_translation_added_to_own_words_is_said_so(self):
        entry_id = self.written()["id"]
        url = f"/api/entries/{entry_id}"
        self.ask("POST", url + "/video", MP4)
        self.translate(entry_id)
        self.finish(entry_id)
        save = lambda text, added: self.ask("POST", url + "/save", {"title": "Rain", "text": text, "base": None, "added": added})  # noqa: E731
        entry = save("I wrote this.\n\nvideo A", ["iris.5.glance"])[1]
        self.assertEqual((entry["added"], entry["changes"]), (["iris.5.glance"], None))
        self.assertIn("## My journal entry\n\nI wrote this.", entry["markdown"])
        self.assertRegex(entry["markdown"], r"Sign-Speak's translation by `iris.5.glance-2026` \(.*\) was added to this text and is not edited")
        self.assertIn("was added to this text, then changed", save("I wrote this.\n\nvideo and more", ["iris.5.glance"])[1]["markdown"])
        self.assertNotIn("was added", save("I wrote this.", [])[1]["markdown"])
        for bad in (["iris.5.gaze"], "iris.5.glance", None):
            self.assertEqual(save("x", bad)[0].status, 400)

    def test_words_written_by_hand_are_not_called_a_draft(self):
        entry_id = self.written("video A")["id"]  # the very words the translation will have
        self.ask("POST", f"/api/entries/{entry_id}/video", MP4)
        self.translate(entry_id)
        entry = self.finish(entry_id)
        self.assertEqual(entry["machine"][0]["text"], "video A")
        self.assertIn("## My journal entry", entry["markdown"])
        self.assertNotIn("not edited", entry["markdown"])

    def test_adding_a_video_stops_cleanly_and_keeps_newer_words(self):
        entry_id = self.written()["id"]
        url, folder = f"/api/entries/{entry_id}", self.journal.entries / entry_id
        journal, words = self.journal, MP4

        class Slow:  # words are saved while the video is arriving
            def read(self, size):
                entry = journal.view(entry_id)
                journal.save(entry_id, "New title", "newer words", [entry["rev"]], uuid.uuid4().hex, base=None)
                return words[:size]
        entry = journal.add_video(entry_id, Slow(), len(MP4))
        self.assertEqual((entry["title"], entry["transcript"], entry["video"]), ("New title", "newer words", "original.mp4"))
        other = self.written()["id"]

        class Cut:
            def read(self, size):
                return b""
        with self.assertRaises(server.Problem):
            journal.add_video(other, Cut(), 100)
        with mock.patch.object(server, "write_json", side_effect=PermissionError):  # stopped before it was recorded
            self.assertEqual(self.ask("POST", f"/api/entries/{other}/video", MP4)[0].status, 500)
        self.assertIsNone(self.ask("GET", f"/api/entries/{other}")[1]["video"])
        self.assertEqual(self.ask("POST", f"/api/entries/{other}/video", MP4)[1]["video"], "original.mp4")
        self.assertEqual(self.ask("POST", url + "/video", MP4, Origin="http://evil.example")[0].status, 403)

    def test_change_the_date(self):
        a, b = self.written("first")["id"], self.new()
        url, folder = f"/api/entries/{a}", self.journal.entries / a
        created = json.loads((folder / "meta.json").read_text())["created"]
        entry = self.ask("POST", url + "/date", {"date": "2019-03-10T02:30"})[1]  # a time some clocks skipped
        self.assertEqual((entry["date"], entry["created"], entry["id"], entry["transcript"]), ("2019-03-10T02:30:00", created, a, "first"))
        self.assertIn(f"date: 2019-03-10T02:30:00\ncreated: {created}\n", entry["markdown"])
        self.assertEqual([e["id"] for e in self.ask("GET", "/api/entries")[1]], [b, a])
        self.ask("POST", url + "/date", {"date": "2099-01-01T00:00"})
        self.assertEqual([e["id"] for e in self.ask("GET", "/api/entries")[1]], [a, b])
        self.assertTrue((self.journal.entries / a).is_dir())
        self.assertEqual(self.ask("POST", url + "/save", {"title": "T", "text": "second", "base": None})[1]["date"], "2099-01-01T00:00:00")
        for bad in ("", "2020-13-01T00:00", "2020-01-01", 5, "1899-12-31T00:00", "9999-01-01T00:00", "2020-01-01T00:00\nx: y"):
            self.assertEqual(self.ask("POST", url + "/date", {"date": bad})[0].status, 400)
        self.ask("POST", url + "/delete", {})
        self.assertEqual(self.ask("GET", "/api/trash")[1]["entries"][0]["date"], "2099-01-01T00:00:00")
        self.ask("POST", url + "/restore", {})
        entry = self.ask("POST", url + "/date", {"date": None})[1]
        self.assertEqual(entry["date"], created)
        self.assertNotIn("\ndate:", entry["markdown"])
        self.assertEqual(self.ask("POST", url + "/date", {"date": created[:16]})[1]["date"], created)

    def exported(self, ids, kind):
        reply = self.ask("POST", "/api/export", {"ids": ids, "kind": kind})[1]
        res, raw = self.ask("GET", "/export/" + reply["token"])
        self.assertEqual((res.status, len(raw)), (200, reply["size"]))
        self.assertIn("attachment", res.getheader("Content-Disposition"))
        self.assertEqual(self.ask("GET", "/export/" + reply["token"])[0].status, 404)  # not kept
        self.assertEqual(list(self.journal.outbox.iterdir()), [])
        return reply, raw

    def test_export_text_only(self):
        a, b = self.written("caf\u00e9 words", title="One/..\\: \u2605")["id"], self.new()
        self.ask("POST", f"/api/entries/{a}/date", {"date": "2001-02-03T04:05"})
        self.translate(b)
        self.finish(b)
        self.ask("POST", f"/api/entries/{b}/save", {"title": "Two", "text": "video A", "base": "iris.5.glance"})
        gone = self.trashed()
        reply, raw = self.exported(None, "text")
        text = raw.decode("utf-8")
        self.assertRegex(text, r"(?s)^One/.*2001-02-03 04:05.*caf\u00e9 words.*Two.*Sign-Speak draft, not edited.*video A")
        self.assertNotIn(gone, text)
        self.assertRegex(reply["name"], r"^ASL Journal \d{4}-\d\d-\d\d\.txt$")
        reply, raw = self.exported([a], "text")
        self.assertEqual(reply["name"], "2001-02-03 One.txt")
        self.assertNotIn("Two", raw.decode("utf-8"))
        self.assertEqual([e["title"] for e in self.ask("POST", "/api/export/text", {"ids": [b]})[1]], ["Two"])

    def test_export_complete_data_and_nothing_else(self):
        located = FTYP + box(b"moov", box(b"udta", b"GPS+33.5") + track(b"vide")) + box(b"mdat", b"A" * 5000)
        a, b, c = self.new(located), self.new(FTYP + box(b"moov", track(b"meta")) + box(b"mdat", b"GPS")), self.written()["id"]
        self.translate(a)
        self.finish(a)
        self.ask("POST", f"/api/entries/{a}/save", {"title": "Clean", "text": "video B", "base": "iris.5.glance"})
        self.ask("POST", f"/api/entries/{b}/save", {"title": "Phone", "text": ""})
        self.trashed()
        self.journal.settings.write_text('{"trash_days": 7}')
        before = {p: p.read_bytes() for p in self.journal.entries.rglob("*") if p.is_file()}
        reply, raw = self.exported(None, "complete")
        self.assertEqual(reply["uncleaned"], ["Phone"])
        self.assertEqual({p: p.read_bytes() for p in self.journal.entries.rglob("*") if p.is_file()}, before)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            files = {n: z.read(n) for n in z.namelist()}
        self.assertEqual({n.split(" (")[0].split(" ", 1)[-1] + "|" + n.split("/", 1)[-1] for n in files if "/" in n}, {
            "Clean|entry.md", "Clean|original.mp4", "Clean|transcript.txt", "Clean|changes.diff", "Clean|machine/iris.5.glance.json",
            "Phone|entry.md", "Phone|original.mp4", "Rain|entry.md", "Rain|transcript.txt"})
        self.assertIn(b"Phone", files["README.txt"])
        clean = next(v for n, v in files.items() if "Clean" in n and n.endswith(".mp4"))
        self.assertNotIn(b"GPS", clean)
        self.assertEqual(len(clean), len(located))
        everything = b"".join(files.values())
        state = json.loads((self.journal.entries / a / "api-state.json").read_text())
        for secret in (KEY, state["file_id"], *state["runs"]["iris.5.glance"].values(), "seg_1", "trash_days", "idempotency", "consent"):
            self.assertNotIn(secret.encode(), everything)

    def test_export_size_builds_nothing(self):
        size = lambda ids: self.ask("POST", "/api/export/size", {"ids": ids})  # noqa: E731
        self.assertEqual(size(None)[0].status, 400)  # nothing to export
        a, b = self.new(MP4 + b"\0" * 300_000), self.written()["id"]
        self.trashed()
        about = size(None)[1]
        self.assertEqual((about["entries"], about["videos"]), (2, 1))
        self.assertEqual((size([b])[1]["entries"], size([b])[1]["videos"]), (1, 0))
        self.assertLess(size([b])[1]["size"], 10_000)
        self.assertEqual([size(bad)[0].status for bad in ([], a, ["../x"])], [400, 400, 404])
        self.assertFalse(self.journal.outbox.exists() and list(self.journal.outbox.iterdir()))
        self.assertEqual(self.journal.exports, {})
        self.assertAlmostEqual(about["size"], self.exported(None, "complete")[0]["size"], delta=5000)

    def test_complete_export_warns_first(self):
        script = (server.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        ask = script.split("const askExport")[1].split("const buildExport")[0]
        self.assertIn("/api/export/size", ask)
        self.assertNotIn('post("/api/export",', ask)
        self.assertIn('$("btn-export").onclick = askExport;', script)

    def test_export_refuses_bad_requests(self):
        self.assertEqual(self.ask("POST", "/api/export", {"ids": None, "kind": "text"})[0].status, 400)  # nothing to export
        a = self.new()
        for body, status in (({"ids": [], "kind": "text"}, 400), ({"ids": [a], "kind": "all"}, 400), ({"ids": ["../x"], "kind": "text"}, 404),
                             ({"ids": a, "kind": "text"}, 400), ({"ids": [5], "kind": "complete"}, 400)):
            self.assertEqual(self.ask("POST", "/api/export", body)[0].status, status)
        for path in ("/export/", "/export/../entries", "/export/" + "0" * 32):
            self.assertEqual(self.ask("GET", path)[0].status, 404)
        with mock.patch.object(server.shutil, "copyfile", side_effect=OSError):
            self.assertEqual(self.ask("POST", "/api/export", {"ids": [a], "kind": "complete"})[0].status, 500)
        self.assertEqual(list(self.journal.outbox.iterdir()), [])
        self.exported([a], "complete")  # still works afterwards

    def test_tags(self):
        a, b = self.written()["id"], self.new()
        tag = lambda i, **change: self.ask("POST", f"/api/entries/{i}/tags", change)  # noqa: E731
        self.assertEqual(tag(a, add="  #Family   trip ")[1]["tags"], ["Family trip"])
        self.assertEqual(tag(b, add="family TRIP")[1]["tags"], ["Family trip"])  # spelled the same everywhere
        self.assertEqual(tag(a, add="Family trip")[1]["tags"], ["Family trip"])
        entry = tag(a, add='caf\u00e9 "x"')[1]
        self.assertIn('tags: ["Family trip", "caf\u00e9 \\"x\\""]\n', entry["markdown"])
        self.assertEqual((entry["transcript"], entry["title"]), ("I wrote this.", "Rain"))
        for bad in ({"add": ""}, {"add": " # "}, {"add": 5}, {"remove": []}, {"add": "x" * 41}, {"add": "a\u0000b"}):
            self.assertEqual(tag(a, **bad)[0].status, 400)
        self.assertEqual({tuple(e["tags"]) for e in self.ask("GET", "/api/entries")[1]}, {("Family trip", 'caf\u00e9 "x"'), ("Family trip",)})
        self.assertIn("Tags: Family trip, caf\u00e9", self.exported([a], "text")[1].decode("utf-8"))
        with zipfile.ZipFile(io.BytesIO(self.exported([b], "complete")[1])) as z:
            self.assertIn('tags: ["Family trip"]', next(z.read(n).decode() for n in z.namelist() if n.endswith("entry.md")))
        self.assertEqual(tag(a, remove="family trip")[1]["tags"], ['caf\u00e9 "x"'])
        self.assertNotIn("tags:", tag(b, remove="Family trip")[1]["markdown"])
        for n in range(20):
            tag(b, add=f"t{n}")
        self.assertEqual(tag(b, add="one more")[0].status, 400)

    def test_password_lock(self):
        self.addCleanup(setattr, server.Lock, "COST", server.Lock.COST)
        server.Lock.COST = {"n": 1 << 10, "r": 8, "p": 1}  # quicker for tests
        written, video = self.written()["id"], self.new()
        gone = self.trashed()
        ready = self.ask("POST", "/api/export", {"ids": None, "kind": "text"})[1]["token"]
        self.assertFalse(self.ask("GET", "/api/config")[1]["password"])  # off by default
        self.assertFalse(self.journal.password.path.exists())
        for bad in ("short", "", None, 12345678, "x" * 201):
            self.assertEqual(self.ask("POST", "/api/password", {"new": bad})[0].status, 400)
        secret = "correct h\u00f6rse"
        res = self.ask("POST", "/api/password", {"new": secret})[0]
        cookie = res.getheader("Set-Cookie")
        self.assertRegex(cookie, r"^asl_journal_\d+=[\w-]{43}; Path=/; HttpOnly; SameSite=Strict$")
        mine = {"Cookie": cookie.split(";")[0]}
        stored = b"".join(p.read_bytes() for p in (self.dir / "data").rglob("*") if p.is_file())
        for spelled in (secret, "correct h\\u00f6rse"):
            self.assertNotIn(spelled.encode("utf-8"), stored)
        self.assertEqual(set(json.loads(self.journal.password.path.read_text())), {"kind", "salt", "hash", "n", "r", "p"})

        def every(headers):
            """The status of every kind of request that touches the journal."""
            e = f"/api/entries/{written}"
            return [self.ask(m, p, b, **headers)[0].status for m, p, b in (
                ("GET", "/api/entries", None), ("GET", e, None), ("GET", f"/video/{video}", None), ("GET", "/api/trash", None),
                ("GET", "/export/" + ready, None), ("GET", "/nothing", None), ("POST", "/api/entries", MP4), ("POST", "/api/written-entries", {}),
                ("POST", "/api/export", {"ids": None, "kind": "complete"}), ("POST", "/api/export/text", {"ids": None}), ("POST", "/api/export/size", {"ids": None}),
                ("POST", "/api/trash/sweep", {}), ("POST", "/api/trash/days", {"days": 7, "confirmed": []}), ("POST", "/api/trash/empty", {"listed": []}),
                ("POST", e + "/save", {"title": "", "text": "x", "parents": [], "rev": "rev-00001"}), ("POST", e + "/translate", {}),
                ("POST", e + "/video", MP4), ("POST", e + "/delete", {}), ("POST", f"/api/entries/{gone}/restore", {}),
                ("POST", e + "/date", {"date": None}), ("POST", e + "/tags", {"add": "x"}),
                ("POST", "/api/lock", {}), ("POST", "/api/password", {"new": "another password"}))]
        for headers in ({}, {"Cookie": "asl_journal_1=x"}, {"Cookie": mine["Cookie"][:-1] + "~"}, {"Cookie": mine["Cookie"].split("=")[0] + "="}):
            self.assertEqual(set(every(headers)), {423})
        self.assertEqual(self.ask("GET", "/api/config")[1], {"stand_in": False, "build": server.BUILD, "locked": True})
        self.assertEqual(self.ask("GET", "/")[0].status, 200)
        self.assertEqual(self.ask("GET", "/api/entries", **mine)[0].status, 200)
        self.assertEqual(self.ask("GET", f"/video/{video}", **mine)[0].status, 200)
        # Change and remove need the current password, also from an unlocked window.
        self.assertEqual(self.ask("POST", "/api/password", {"new": "new password 1"}, **mine)[0].status, 400)
        self.assertEqual(self.ask("POST", "/api/password", {"new": "new password 1", "current": "wrong"}, **mine)[0].status, 403)
        self.assertEqual(self.ask("POST", "/api/password", {"remove": True, "current": "wrong"}, **mine)[0].status, 403)
        res = self.ask("POST", "/api/password", {"new": "new password 1", "current": secret}, **mine)[0]
        self.assertEqual(self.ask("GET", "/api/entries", **mine)[0].status, 423)  # other windows unlock again
        mine = {"Cookie": res.getheader("Set-Cookie").split(";")[0]}
        self.assertEqual(self.ask("POST", "/api/lock", {}, **mine)[0].status, 200)
        self.assertEqual(self.ask("GET", "/api/entries", **mine)[0].status, 423)
        self.assertEqual(self.ask("POST", "/api/unlock", {"password": "new password 1"}, Origin="http://evil.example")[0].status, 403)
        mine = {"Cookie": self.ask("POST", "/api/unlock", {"password": "new password 1"})[0].getheader("Set-Cookie").split(";")[0]}
        self.assertEqual(self.ask("GET", "/api/entries", **mine)[0].status, 200)
        self.app.journal = self.journal = server.Journal(self.dir / "data", self.client)  # a restart locks
        self.assertEqual(self.ask("GET", "/api/entries", **mine)[0].status, 423)
        mine = {"Cookie": self.ask("POST", "/api/unlock", {"password": "new password 1"})[0].getheader("Set-Cookie").split(";")[0]}
        self.assertEqual(self.ask("POST", "/api/password", {"remove": True, "current": "new password 1"}, **mine)[0].status, 200)
        self.assertFalse(self.journal.password.path.exists())
        self.assertEqual(self.ask("GET", "/api/entries")[0].status, 200)

    def test_wrong_passwords_have_to_wait(self):
        self.addCleanup(setattr, server.Lock, "COST", server.Lock.COST)
        server.Lock.COST = {"n": 1 << 10, "r": 8, "p": 1}
        self.ask("POST", "/api/password", {"new": "the password"})
        now = [1000.0]
        with mock.patch.object(server.time, "monotonic", lambda: now[0]):
            lock = self.journal.password

            def guess(p):
                try:
                    lock.unlock(p)
                except server.Problem as error:
                    return error.status
                return 200
            self.assertEqual([guess("no"), guess("no"), guess("no")], [403] * 3)
            self.assertEqual(guess("the password"), 429)  # even the right one waits
            now[0] += 5.1
            self.assertEqual((guess("no"), guess("no")), (403, 429))
            now[0] += 5.1
            self.assertEqual(guess("the password"), 429)  # the wait doubles
            now[0] += 5
            self.assertEqual(guess("the password"), 200)
            self.assertEqual((guess("no"), guess("no"), guess("the password")), (403, 403, 200))  # and starts over
            for _ in range(12):
                guess("no")
                now[0] += 301
            self.assertEqual(guess("the password"), 200)

    def test_a_damaged_password_file_stays_locked(self):
        for damaged in ("", "{}", "null", "[]", '{"salt": "00", "hash": "00", "n": 2, "r": 8, "p": 1}'):
            self.journal.password.path.write_text(damaged)
            self.app.journal = server.Journal(self.dir / "data", self.client)
            self.assertEqual(self.ask("GET", "/api/entries")[0].status, 423, damaged)
            self.assertEqual(self.ask("POST", "/api/unlock", {"password": "x"})[0].status, 409)
        self.journal.password.path.unlink()  # how a forgotten password is reset
        self.app.journal = server.Journal(self.dir / "data", self.client)
        self.assertEqual(self.ask("GET", "/api/entries")[0].status, 200)

    def test_trash_list_is_empty_without_a_folder_and_needs_our_host(self):
        self.assertEqual(self.ask("GET", "/api/trash")[1]["entries"], [])
        self.assertEqual(self.ask("POST", "/api/trash/sweep", {})[1]["entries"], [])
        self.assertEqual(self.ask("POST", "/api/trash/empty", {"listed": []}, Origin="http://evil.example")[0].status, 403)
        self.assertEqual(self.ask("GET", "/api/trash", Host="evil.example")[0].status, 403)
        self.assertEqual(self.ask("POST", "/api/written-entries", {}, Origin="http://evil.example")[0].status, 403)

    def test_opening_an_entry_writes_nothing(self):
        entry_id = self.new()
        folder = self.journal.entries / entry_id
        (folder / "transcript.txt").write_bytes(b"from an older version")
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
        for path in (f"/api/entries/{entry_id}", "/api/entries", "/api/trash"):
            self.ask("GET", path)
        self.assertEqual({p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}, before)

    def trashed(self, uploaded=False, days_ago=0):
        """A deleted entry, as if it had been deleted some days ago."""
        entry_id = self.new()
        if uploaded:
            self.translate(entry_id)
            self.finish(entry_id)
        self.ask("POST", f"/api/entries/{entry_id}/delete", {})
        times = json.loads((self.journal.trash / "deleted.json").read_text())
        times[entry_id] = (datetime.now().astimezone() - timedelta(days=days_ago)).isoformat()
        (self.journal.trash / "deleted.json").write_text(json.dumps(times))
        return entry_id

    def trash_ids(self):
        return {e["id"] for e in self.ask("GET", "/api/trash")[1]["entries"]}

    def empty(self, listed, sign_speak=None):
        return self.ask("POST", "/api/trash/empty", {"listed": listed, "sign_speak": sign_speak})

    def test_empty_removes_only_what_the_page_listed(self):
        kept, a, b = self.new(), self.trashed(), self.trashed()
        listed = self.ask("GET", "/api/trash")[1]["entries"]
        later = self.trashed()
        self.ask("POST", f"/api/entries/{b}/restore", {})  # restored and deleted again since the page was opened
        self.ask("POST", f"/api/entries/{b}/delete", {})
        reply = self.empty(listed)[1]
        self.assertEqual((reply["removed"], reply["kept"]), ([a], []))
        self.assertEqual(self.trash_ids(), {b, later})
        self.assertFalse(list(self.journal.trash.glob(f"*{a}*")))
        self.assertTrue((self.journal.entries / kept / "original.mp4").exists())
        self.assertEqual(self.ask("POST", f"/api/entries/{b}/restore", {})[0].status, 200)

    def test_empty_refuses_anything_but_entry_ids(self):
        keep, a = self.new(), self.trashed()
        when = self.ask("GET", "/api/trash")[1]["entries"][0]["deleted"]
        for bad in (None, "all", [a], [{"id": a}], [{"id": "..", "deleted": when}], [{"id": f"../entries/{keep}", "deleted": when}],
                    [{"id": a, "deleted": when}, {"id": "deleted.json", "deleted": when}]):
            self.assertEqual(self.empty(bad)[0].status, 400)
        self.assertEqual(self.empty([{"id": a, "deleted": when}], "yes")[0].status, 400)
        self.assertEqual(self.empty([{"id": keep, "deleted": when}])[1]["removed"], [])  # not in the trash
        self.assertTrue((self.journal.entries / keep / "original.mp4").exists())
        self.assertEqual(self.trash_ids(), {a})

    def test_empty_and_the_copy_at_sign_speak(self):
        a, b = self.trashed(uploaded=True), self.trashed()
        listed = self.ask("GET", "/api/trash")[1]["entries"]
        reply = self.empty(listed)[1]  # no choice made about Sign-Speak: that entry stays
        self.assertEqual((reply["removed"], [k["id"] for k in reply["kept"]]), ([b], [a]))
        self.api.delete_error = (500, "server_error")
        with mock.patch.object(signspeak.time, "sleep"):
            reply = self.empty(listed, "delete")[1]
        self.assertEqual(reply["removed"], [])
        self.assertIn("did not confirm", reply["kept"][0]["reason"])
        self.assertTrue((self.journal.trash / a / "original.mp4").exists())
        self.api.delete_error = None
        with mock.patch.object(self.journal, "remove_for_good", side_effect=server.Problem(409, "File open.")):
            self.assertIn("Sign-Speak's copy is deleted. File open.", self.empty(listed, "delete")[1]["kept"][0]["reason"])
        self.assertEqual(self.api.uploads, {})
        self.assertEqual(self.empty(listed, "delete")[1]["removed"], [a])
        c = self.trashed(uploaded=True)
        reply = self.empty(self.ask("GET", "/api/trash")[1]["entries"], "leave")[1]
        self.assertEqual((reply["removed"], reply["left_at_sign_speak"], len(self.api.uploads)), ([c], 1, 1))

    def link(self, at, to):
        try:
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(to), str(at))
            else:
                at.symlink_to(to, target_is_directory=True)
        except OSError:
            self.skipTest("links are not available here")

    def test_links_are_never_followed(self):
        outside = self.dir / "outside"
        outside.mkdir()
        (outside / "precious.txt").write_text("keep")
        (outside / "meta.json").write_text(json.dumps({"title": "x", "created": "2026-01-01T00:00:00+00:00", "video": None}))
        inner = self.trashed()
        self.link(self.journal.trash / inner / "elsewhere", outside)
        linked = "20260101-000000-0000000a"
        self.link(self.journal.trash / linked, outside)
        self.link(self.journal.trash / "removing-20260101-000000-0000000b", outside)
        state = self.ask("POST", "/api/trash/sweep", {})[1]
        reply = self.empty(state["entries"], "delete")[1]
        self.assertEqual((reply["removed"], [k["id"] for k in reply["kept"]]), ([inner], [linked]))
        self.assertIn("link", reply["kept"][0]["reason"])
        self.assertEqual(len(list(outside.iterdir())), 2)
        keep = self.new()
        self.journal.trash = self.dir / "data" / "trash2"  # the trash folder itself leads to the entries
        self.link(self.journal.trash, self.journal.entries)
        times = datetime.now().astimezone() - timedelta(days=99)
        (self.journal.entries / "deleted.json").write_text(json.dumps({keep: times.isoformat()}))
        self.journal.settings.write_text('{"trash_days": 7}')
        self.assertEqual(self.ask("POST", "/api/trash/sweep", {})[1]["removed"], [])
        self.assertEqual(self.empty(self.ask("GET", "/api/trash")[1]["entries"])[1]["removed"], [])
        self.assertTrue((self.journal.entries / keep / "original.mp4").exists())

    def test_locked_or_half_removed_folder(self):
        a = self.trashed()
        listed, folder = self.ask("GET", "/api/trash")[1]["entries"], self.journal.trash / a
        with mock.patch.object(server.signspeak, "replace", side_effect=PermissionError):
            reply = self.empty(listed)[1]
        self.assertIn("nothing of it was removed", reply["kept"][0]["reason"])
        self.assertEqual((folder / "original.mp4").read_bytes(), MP4)
        if sys.platform == "win32":
            with (folder / "original.mp4").open("rb"):  # really open
                self.assertEqual(self.empty(listed)[1]["removed"], [])
            self.assertEqual((folder / "original.mp4").read_bytes(), MP4)
        with mock.patch.object(server.shutil, "rmtree"):  # stopped half way
            reply = self.empty(listed)[1]
        self.assertEqual((reply["removed"], reply["leftovers"], self.trash_ids()), ([a], 1, set()))
        self.assertEqual(self.ask("POST", "/api/trash/sweep", {})[1]["leftovers"], 0)
        self.assertEqual([p.name for p in self.journal.trash.iterdir()], ["deleted.json"])

    def test_automatic_removal(self):
        def days(n, confirmed=()):
            return self.ask("POST", "/api/trash/days", {"days": n, "confirmed": list(confirmed)})
        old, new, there = self.trashed(days_ago=8), self.trashed(days_ago=6), self.trashed(uploaded=True, days_ago=99)
        self.assertEqual(self.ask("POST", "/api/trash/sweep", {})[1]["removed"], [])  # Never is the default
        for bad in (1, "7", True, None, -7, 7.0):
            self.assertEqual(days(bad)[0].status, 400)
        reply = days(7)[1]
        self.assertEqual(([e["id"] for e in reply["confirm"]], reply["days"]), ([old], 0))  # asks; sets nothing
        self.assertEqual(self.journal.days(), 0)
        self.assertEqual(self.trash_ids(), {old, new, there})
        reply = days(7, reply["confirm"])[1]
        self.assertEqual((reply["removed"], reply["days"]), ([old], 7))
        self.assertEqual(self.trash_ids(), {new, there})
        self.assertEqual(len(self.api.uploads), 1)  # Sign-Speak was not contacted
        by_id = {e["id"]: e for e in reply["entries"]}
        self.assertTrue(by_id[there]["due"] and by_id[there]["uploaded"])
        self.assertEqual(datetime.fromisoformat(by_id[new]["remove_on"]) - datetime.fromisoformat(by_id[new]["deleted"]), timedelta(days=7))
        self.app.journal = self.journal = server.Journal(self.dir / "data", self.client)  # a restart
        self.assertEqual(self.journal.days(), 7)
        self.assertEqual(days(30)[1]["days"], 30)
        self.assertEqual(days(0)[1]["entries"][0]["remove_on"], None)

    def test_no_recorded_deletion_time_counts_from_now(self):
        a = self.trashed()
        for damaged in (None, "{not json", "[]", json.dumps({a: "2001-01-01"}), json.dumps({a: 5})):
            path = self.journal.trash / "deleted.json"
            path.unlink() if damaged is None else path.write_text(damaged)
            self.journal.settings.write_text('{"trash_days": 7}')
            state = self.ask("POST", "/api/trash/sweep", {})[1]
            self.assertEqual((state["removed"], state["entries"][0]["due"]), ([], False))
            self.assertLess(datetime.now().astimezone() - datetime.fromisoformat(state["entries"][0]["deleted"]), timedelta(minutes=1))
        self.journal.settings.write_text("{broken")
        self.assertEqual(self.journal.days(), 0)

    def test_people_never_see_machine_made(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        entry = self.ask("POST", f"/api/entries/{entry_id}/save", {"title": "", "text": "x", "base": "iris.5.glance"})[1]
        shown = [entry["markdown"], (self.journal.entries / entry_id / "changes.diff").read_text(encoding="utf-8")]
        shown += [(server.ROOT / name).read_text(encoding="utf-8") for name in (
            "static/index.html", "static/app.js", "demo/index.html", "demo/demo.js", "JUDGES.md", "README.md", "SUBMISSION.md", "VIDEO_SCRIPT.md")]
        for text in shown:
            self.assertNotRegex(text, "(?i)machine-made|machine draft, not edited|unedited machine")
        self.assertIn("It may be wrong.", entry["markdown"])

    def test_people_never_see_the_word_transcript(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        entry = self.ask("POST", f"/api/entries/{entry_id}/save", {"title": "", "text": "x", "base": "iris.5.glance"})[1]
        self.assertNotRegex(entry["markdown"].replace("(transcript.txt)", ""), "(?i)transcript")
        for name in ("static/index.html", "demo/index.html", "JUDGES.md", "README.md", "SUBMISSION.md", "VIDEO_SCRIPT.md"):
            self.assertNotRegex((server.ROOT / name).read_text(encoding="utf-8"), "(?i)transcript", name)

    def test_page_and_server_builds_match(self):
        script = (server.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn(f"const BUILD = {server.BUILD};", script)

    def test_unedited_draft_is_not_called_my_journal_entry(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        for text, mine in (("video A\n", False), ("video A, corrected", True)):
            entry = self.ask("POST", f"/api/entries/{entry_id}/save", {"title": "", "text": text})[1]
            self.assertEqual("## My journal entry" in entry["markdown"], mine)
            self.assertEqual("## Journal entry (Sign-Speak draft, not edited)" in entry["markdown"], not mine)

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

    def again(self, entry_id, seen, model="iris.5.glance", **more):
        return self.ask("POST", f"/api/entries/{entry_id}/translate",
                        {"model": model, "consent": True, "stand_in": False, "seen": seen, **more})

    def test_same_model_can_run_again_and_every_result_is_kept(self):
        entry_id = self.new()
        folder, save = self.journal.entries / entry_id, f"/api/entries/{entry_id}/save"
        self.translate(entry_id)
        self.finish(entry_id)
        first = (folder / "machine/iris.5.glance.json").read_bytes()
        self.ask("POST", save, {"title": "", "text": "video A mine", "base": "iris.5.glance"})
        with mock.patch.object(self.api, "marker", "video A mine"):  # the repeat is closer to the saved words
            self.assertEqual(self.again(entry_id, 1)[0].status, 200)
            entry = self.finish(entry_id)
        self.assertEqual([(m["requested"], m["chosen"]) for m in entry["machine"]],
                         [("iris.5.glance", "iris.5.glance"), ("iris.5.glance.2", "iris.5.glance")])
        self.assertEqual((folder / "machine/iris.5.glance.json").read_bytes(), first)
        self.assertEqual((entry["transcript"], entry["base"], entry["changes"]["file"], entry["changes"]["added"]),
                         ("video A mine", "iris.5.glance", "machine/iris.5.glance.json", 1))
        self.assertIsNotNone(entry["changes"]["completed"])
        self.assertIn("(machine/iris.5.glance.2.json)", entry["markdown"])
        entry = self.ask("POST", save, {"title": "", "text": "video A mine", "base": "iris.5.glance.2"})[1]
        self.assertEqual((entry["changes"]["file"], entry["changes"]["added"]), ("machine/iris.5.glance.2.json", 0))
        self.again(entry_id, 2)
        self.assertEqual(self.finish(entry_id)["machine"][2]["requested"], "iris.5.glance.3")
        keys = [h["Idempotency-Key"] for _, h, _ in self.posts("/v1/sign/translations")]
        self.assertEqual((len(keys), len(set(keys)), len(self.posts("/v1/files"))), (3, 3, 1))

    def test_a_stale_page_cannot_start_a_paid_repeat(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        for seen in (0, 2, True, None, "1"):
            self.assertEqual(self.again(entry_id, seen)[0].status, 409)
        self.assertEqual(self.translate(entry_id).status, 409)  # a page from before repeats existed
        self.assertEqual(self.again(entry_id, 1, check=True)[0].status, 409)  # a check never starts one
        self.assertEqual(len(self.posts("/v1/sign/translations")), 1)

    def test_a_repeat_is_resumed_not_charged_twice(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        self.api.job_down = True
        self.again(entry_id, 1)
        self.assertEqual(self.finish(entry_id)["unfinished"], ["iris.5.glance"])
        self.app.journal = self.journal = server.Journal(self.dir / "data", self.client)  # a restart
        self.api.job_down = False
        self.again(entry_id, 1, check=True)
        entry = self.finish(entry_id)
        self.assertEqual((entry["job"]["state"], entry["unfinished"], len(entry["machine"])), ("done", [], 2))
        self.assertEqual(len(self.posts("/v1/sign/translations")), 2)
        # The request for a third was sent but never answered: the retry uses the same key.
        self.api.create_errors = [(503, "overloaded")] * 20
        self.again(entry_id, 2)
        self.assertEqual(self.finish(entry_id)["job"]["state"], "failed")
        self.api.create_errors = []
        self.app.journal = self.journal = server.Journal(self.dir / "data", self.client)
        self.again(entry_id, 2)
        self.assertEqual(self.finish(entry_id)["job"]["state"], "done")
        keys = [h["Idempotency-Key"] for _, h, _ in self.posts("/v1/sign/translations")]
        self.assertEqual(len(set(keys)), 3)

    def test_older_entry_keeps_its_comparison_after_a_repeat(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.finish(entry_id)
        (self.journal.entries / entry_id / "transcript.txt").write_text("video A corrected", encoding="utf-8")
        with mock.patch.object(self.api, "marker", "video A corrected"):
            self.again(entry_id, 1)
            entry = self.finish(entry_id)
        self.assertEqual((entry["base"], entry["changes"]["added"]), ("iris.5.glance", 1))

    def test_models_are_never_disabled(self):
        script = (server.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("(done)", script)
        self.assertIn('config.models.map((m) => el("option", { value: m, textContent: m }))', script)

    def test_unfinished_job_is_resumed_not_repeated(self):
        """A job that stops after it was created is checked again, also after a restart."""
        entry_id = self.new()
        self.api.job_down = True
        self.translate(entry_id)
        entry = self.finish(entry_id)
        self.assertEqual((entry["job"]["state"], entry["unfinished"]), ("failed", ["iris.5.glance"]))
        self.assertGreaterEqual(entry["job"]["ended"], entry["job"]["started"])
        self.app.journal = self.journal = server.Journal(self.dir / "data", self.client)  # a restart
        entry = self.ask("GET", f"/api/entries/{entry_id}")[1]
        self.assertEqual((entry["job"], entry["unfinished"]), (None, ["iris.5.glance"]))
        self.api.job_down = False
        self.translate(entry_id)
        entry = self.finish(entry_id)
        self.assertEqual((entry["job"]["state"], entry["unfinished"]), ("done", []))
        self.assertEqual((len(self.posts("/v1/files")), len(self.posts("/v1/sign/translations"))), (1, 1))

    def test_a_running_job_reports_its_start_and_blocks_a_second(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        class Slow(server.StandInClient):
            def translate(self, *args, **kw):
                gate.wait(5)
                return super().translate(*args, **kw)
        self.app.journal = server.Journal(self.dir / "slow", lambda: Slow(0), stand_in=True)
        entry_id = self.new()
        self.assertEqual(self.translate(entry_id).status, 200)
        job = self.ask("GET", f"/api/entries/{entry_id}")[1]["job"]
        self.assertEqual(job["state"], "running")
        self.assertAlmostEqual(job["started"], time.time(), delta=5)
        self.assertEqual(self.translate(entry_id).status, 409)
        gate.set()
        self.assertEqual(self.finish(entry_id)["job"]["started"], job["started"])

    def test_new_page_waits_for_a_new_server(self):
        start = (server.ROOT / "static" / "app.js").read_text(encoding="utf-8").split("async function start()")[1]
        self.assertLess(start.index("if (old)"), start.index("refreshList()"))  # an old server's entries lack new fields

    def test_every_model_is_described(self):
        script = (server.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        described = script.split("MODEL_ABOUT = {")[1].split("};")[0]
        for model in signspeak.MODELS:
            self.assertIn(f'"{model}": "', described)
            for guide in ("README.md", "JUDGES.md"):
                self.assertIn(f"| `{model}` |", (server.ROOT / guide).read_text(encoding="utf-8"))

    def test_results_show_beside_the_button_pressed(self):
        page = (server.ROOT / "static" / "index.html").read_text(encoding="utf-8")
        for button, result in (("btn-save", "save-result"), ("btn-translate", "progress")):
            self.assertLess(page.index(f'id="{button}"'), page.index(f'id="{result}"'))
            self.assertLess(page.index(f'id="{result}"') - page.index(f'id="{button}"'), 300)

    def test_restored_entry_can_still_delete_the_copy_at_sign_speak(self):
        entry_id = self.new()
        self.translate(entry_id)
        self.assertTrue(self.finish(entry_id)["uploaded"])
        url = f"/api/entries/{entry_id}"
        self.assertTrue(self.ask("POST", url + "/delete", {})[1]["still_at_sign_speak"])
        self.app.journal = self.journal = server.Journal(self.dir / "data", self.client)  # also after a restart
        self.assertTrue(self.ask("POST", url + "/restore", {})[1]["uploaded"])
        self.assertEqual(len(self.api.uploads), 1)
        self.assertFalse(self.ask("POST", url + "/delete", {"at_sign_speak": True})[1]["still_at_sign_speak"])
        self.assertEqual(self.api.uploads, {})
        self.assertFalse(self.ask("POST", url + "/restore", {})[1]["uploaded"])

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
        self.assertIn("## Stand-in translation (made up)", entry["markdown"])
        self.assertNotIn("Sign-Speak's translation", entry["markdown"])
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
