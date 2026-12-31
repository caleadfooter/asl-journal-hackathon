"""Small Sign-Speak API client and command line tool. Standard library only.

    python signspeak.py check                 free, read-only: does the key work?
    python signspeak.py run --consent         the clip in sample/ through each IRIS 5 model
    python signspeak.py run --consent --model iris.5.glance
    python signspeak.py delete-upload         delete the clip's uploaded copy

Errors never contain the key, the server's message text, or anything from the video.
"""
import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

HOST = "api.sign-speak.com"  # the only host the key is ever sent to
ROOT = Path(__file__).resolve().parent
# Smallest first, as listed in the Sign-Speak docs.
MODELS = ["iris.5.glimpse", "iris.5.glance", "iris.5.view", "iris.5.gaze"]

FRIENDLY = {
    "no_key": "No Sign-Speak API key is set. Set SIGN_SPEAK_API_KEY and restart.",
    "bad_key_format": "SIGN_SPEAK_API_KEY does not look like a Sign-Speak key (s8k_...).",
    "missing_api_key": "Sign-Speak did not receive a key.",
    "invalid_api_key": "Sign-Speak did not accept this key. It may be mistyped or revoked.",
    "wrong_key_type": "This type of key cannot do this.",
    "insufficient_credits": "The Sign-Speak account has no credits left. Nothing more was sent.",
    "account_suspended": "The Sign-Speak account is suspended.",
    "quota_exceeded": "The Sign-Speak quota for this key is used up.",
    "rate_limited": "Too many requests. Wait a minute, then try again.",
    "unsupported_media": "Sign-Speak could not read this video format.",
    "payload_too_large": "The video is too large for Sign-Speak.",
    "file_rejected": "Sign-Speak rejected this video file.",
    "processing_failed": "The model could not process this video.",
    "overloaded": "Sign-Speak is busy. Try again soon.",
    "network": "Could not reach Sign-Speak. Check the internet connection.",
    "upload_unconfirmed": "The upload was interrupted, so it is not known whether it arrived. "
                          "Trying again will upload the video again.",
    "timeout": "Sign-Speak is still working. Press Translate again with the same model to check the same job.",
    "bad_response": "Sign-Speak sent a reply this app does not understand.",
    "cannot_clean": "Nothing was sent. This video has data the app cannot check for location details, "
                    "or the file is damaged. Record with the webcam instead, or export the video again.",
    "too_long": "The clip is longer than the safety limit, so no translation was started.",
}


class ApiError(Exception):
    def __init__(self, code, status=None):
        # Only short machine tokens are kept. Server message text and headers are dropped.
        self.code = code if re.fullmatch(r"[a-z_]{1,40}", str(code)) else "unknown_error"
        self.status = status
        super().__init__(self.friendly())

    def friendly(self):
        text = FRIENDLY.get(self.code, "Sign-Speak returned an error.")
        ref = [self.code] + ([f"HTTP {self.status}"] if self.status else [])
        return f"{text} ({', '.join(ref)})"


def load_key():
    key = os.environ.get("SIGN_SPEAK_API_KEY", "")
    if not key and sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
                key = str(winreg.QueryValueEx(handle, "SIGN_SPEAK_API_KEY")[0])
        except OSError:
            pass
    key = key.strip()
    if not key:
        raise ApiError("no_key")
    # Checked here because http.client would echo a malformed header value.
    if not re.fullmatch(r"s8k_[A-Za-z0-9_\-]{8,300}", key):
        raise ApiError("bad_key_format")
    return key


# Windows refuses to replace a file that another thread has open.
FILES = threading.RLock()


def replace(tmp, path):
    """os.replace, with a few retries: virus scanners and indexers can hold a new file briefly."""
    for attempt in range(20):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with FILES:
        tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
        replace(tmp, path)


def read_json(path, default=None):
    try:
        with FILES:
            return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def scrub(path):
    """Blank descriptive metadata in an MP4, MOV or WebM, in place. Use only on a copy.

    Webcam and phone files often carry GPS coordinates. Only the parts needed for
    playback are kept; anything else is blanked at the same size, so picture and
    timing do not change. A file that cannot be followed to its end, or that has a
    data track, is refused. The encoded picture and sound are not inspected.
    """
    with path.open("r+b") as f:
        size = f.seek(0, 2)
        f.seek(0)
        try:
            if f.read(4) == b"\x1aE\xdf\xa3":
                _scrub_webm(f, size)
            else:
                _scrub_mp4(f, 0, size, "")
        except (struct.error, IndexError):
            raise ApiError("cannot_clean") from None


def _zero(f, start, end):
    f.seek(start)
    while start < end:
        n = min(end - start, 1 << 20)
        f.write(bytes(n))
        start += n


MP4_KEEP = {k: set(v.split()) for k, v in {
    "": "ftyp styp moov mdat moof mfra sidx",
    "moov": "mvhd trak mvex",
    "trak": "tkhd mdia edts tref",
    "mdia": "mdhd hdlr minf",
    "minf": "vmhd smhd dinf stbl hdlr",
    "stbl": "stsd stts ctts cslg stsc stsz stz2 stco co64 stss stps sdtp sbgp sgpd subs saiz saio",
    "mvex": "mehd trex",
    "moof": "mfhd traf",
    "traf": "tfhd tfdt trun sdtp sbgp sgpd subs saiz saio",
}.items()}


def _scrub_mp4(f, start, end, parent):
    while start < end:
        f.seek(start)
        size, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", f.read(8))[0], 16
        elif size == 0 and not parent:
            size = end - start
        if size < head or start + size > end:
            raise ApiError("cannot_clean")
        name, body, stop = kind.decode("latin-1"), start + head, start + size
        if name not in MP4_KEEP[parent]:
            f.seek(start + 4)
            f.write(b"free")
            _zero(f, body, stop)
        elif name in ("mvhd", "tkhd", "mdhd"):
            version = f.read(4)[0]
            _zero(f, body + 4, body + (20 if version == 1 else 12))  # created, modified
        elif name == "hdlr" and parent == "mdia":
            if f.read(12)[8:] not in (b"vide", b"soun"):
                raise ApiError("cannot_clean")  # timed data, which can be a GPS track
        elif name == "stsd":
            if size > 1 << 20 or re.search(rb"udta|uuid|meta|\xa9xyz|loci|location", f.read(size - head)):
                raise ApiError("cannot_clean")
        elif name in MP4_KEEP:
            _scrub_mp4(f, body, stop, name)
        start = stop


SEGMENT, CLUSTER, TRACK = 0x18538067, 0x1F43B675, 0xAE
SEGMENT_LEVEL = {0x114D9B74, 0x1549A966, 0x1654AE6B, CLUSTER, 0x1C53BB6B}
WEBM_KEEP = {
    0: {0x1A45DFA3, SEGMENT},
    0x1A45DFA3: {0x4286, 0x42F7, 0x42F2, 0x42F3, 0x4282, 0x4287, 0x4285},
    SEGMENT: SEGMENT_LEVEL,
    0x1549A966: {0x2AD7B1, 0x4489, 0x4D80, 0x5741},  # scale, duration, two required app names
    0x1654AE6B: {TRACK},
    TRACK: {0xD7, 0x73C5, 0x83, 0xB9, 0x88, 0x55AA, 0x9C, 0x6DE7, 0x6DF8, 0x23E383, 0x234E7A, 0x23314F,
            0x55EE, 0x22B59C, 0x22B59D, 0x86, 0x63A2, 0xAA, 0x56AA, 0x56BB, 0xE0, 0xE1},
    CLUSTER: {0xE7, 0xA3, 0xA0, 0xA7, 0xAB},
    0xA0: {0xA1, 0x9B, 0xFB, 0xFA, 0x75A2},
}


def _scrub_webm(f, size):
    def number(at, end, keep_marker):
        f.seek(at)
        first = f.read(1)[0]
        length = 9 - first.bit_length()
        if length > 8 or at + length > end:
            raise ApiError("cannot_clean")
        value = first if keep_marker else first & (0xFF >> length)
        for byte in f.read(length - 1):
            value = value << 8 | byte
        unknown = not keep_marker and value == (1 << 7 * length) - 1
        return value, at + length, unknown

    def walk(start, end, parent, open_ended=False):
        while start < end:
            kind, at, _ = number(start, end, True)
            if open_ended and parent == CLUSTER and kind not in WEBM_KEEP[CLUSTER] and (
                    kind > 0xFFFFFF):  # the next segment-level part ends this cluster
                return start
            length, body, unknown = number(at, end, False)
            if unknown and kind not in (SEGMENT, CLUSTER):
                raise ApiError("cannot_clean")
            stop = end if unknown else body + length
            if stop > end:
                raise ApiError("cannot_clean")
            if kind not in WEBM_KEEP[parent]:
                total = stop - start
                f.seek(start)
                f.write(b"\xec" + ((1 << 56 | total - 9).to_bytes(8, "big") if total >= 9
                                   else bytes([0x80 | total - 2])))
                _zero(f, start + (9 if total >= 9 else 2), stop)
            elif kind in (0x4D80, 0x5741):
                _zero(f, body, stop)
            elif kind == 0x83:
                f.seek(body)
                if int.from_bytes(f.read(length), "big") not in (1, 2):
                    raise ApiError("cannot_clean")  # subtitles or timed data
            elif kind in WEBM_KEEP:
                stop = walk(body, stop, kind, unknown)
            start = stop
        return start

    walk(0, size, 0)


class Client:
    RETRY = {"rate_limited", "internal_error", "overloaded", "network"}

    def __init__(self, key=None, connect=None, sleep=time.sleep):
        self._key = key or load_key()
        self._connect = connect or (lambda: http.client.HTTPSConnection(HOST, timeout=120))
        self._sleep = sleep
        self.limits = {}

    def _once(self, method, path, body=None, headers=None):
        """One request, no redirects. Returns (parsed JSON, exact bytes)."""
        conn = self._connect()
        try:
            conn.request(method, "/v1" + path, body=body, headers={
                "Authorization": "Bearer " + self._key, "Accept": "application/json",
                "User-Agent": "asl-journal", **(headers or {})})
            res = conn.getresponse()
            raw = res.read()
        except (OSError, http.client.HTTPException):
            raise ApiError("network") from None
        finally:
            conn.close()
        for name in ("limit", "remaining"):
            value = res.getheader(f"x-ratelimit-{name}-input-seconds")
            if value and re.fullmatch(r"[\d.]{1,20}", value):
                self.limits[name] = value
        try:
            obj = json.loads(raw) if raw else {}
        except ValueError:
            obj = None
        if not 200 <= res.status < 300:
            err = obj.get("error") if isinstance(obj, dict) else None
            code = err.get("code") if isinstance(err, dict) else None
            code = code or {429: "rate_limited", 500: "internal_error",
                            503: "overloaded"}.get(res.status, "unknown_error")
            error = ApiError(code, res.status)
            wait = res.getheader("Retry-After") or ""
            error.retry_after = min(int(wait), 60) if wait.isdigit() else 0
            raise error
        # Never save, show or reuse a reply that echoes the key.
        if not isinstance(obj, dict) or self._key.encode() in raw:
            raise ApiError("bad_response", res.status)
        return obj, raw

    def call(self, method, path, body=None, headers=None, tries=4):
        """Retries only what the docs call retryable. Use only for safe or idempotent calls."""
        for attempt in range(tries):
            try:
                return self._once(method, path, body, headers)
            except ApiError as error:
                if error.code not in self.RETRY or attempt == tries - 1:
                    raise
                self._sleep(max(2 ** attempt, getattr(error, "retry_after", 0)))

    def models(self):
        data = self.call("GET", "/models")[0].get("data", [])
        return [m.get("id") for m in data if m.get("modality") == "slr"]

    def upload(self, path):
        """Sends a scrubbed temporary copy, streamed from disk. `purpose` must come before `file`. Never retried:
        uploads have no idempotency key. The local file name is not sent."""
        with tempfile.TemporaryDirectory(prefix="asl-journal-") as folder:
            copy = Path(folder) / ("clip" + path.suffix.lower())
            shutil.copyfile(path, copy)
            scrub(copy)  # raises, before anything is sent, if it cannot be cleaned
            return self._send_file(copy)

    def _send_file(self, path):
        boundary = "asljournal" + uuid.uuid4().hex
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"purpose\"\r\n\r\ninput\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                f"filename=\"clip{path.suffix}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        tail = f"\r\n--{boundary}--\r\n".encode()

        def body():
            yield head
            with path.open("rb") as source:
                while chunk := source.read(1 << 18):
                    yield chunk
            yield tail

        try:
            return self._once("POST", "/files", body(), {
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(head) + path.stat().st_size + len(tail))})[0]
        except ApiError as error:
            if error.code == "network":
                raise ApiError("upload_unconfirmed") from None
            raise

    def delete_upload(self, state_path):
        state = read_json(state_path, {})
        if state.get("file_id"):
            try:
                self.call("DELETE", "/files/" + state["file_id"])
            except ApiError as error:
                if error.status != 404:
                    raise
            state.pop("file_id")
            write_json(state_path, state)

    def translate(self, video, model, state_path, raw_path, progress=lambda step: None,
                  max_seconds=None, run_name=None):
        """Upload once, translate once per run, save the exact reply bytes.

        A run is named after its model unless run_name says otherwise; a repeat with the
        same model has its own name, so its own key, job and file.

        IDs and the idempotency key are saved as they become known, so running this
        again with the same run normally checks the same job. If the upload is gone
        and no job ID was saved, a new job is started.
        """
        if model not in MODELS:
            raise ApiError("invalid_model")
        if raw_path.exists():
            return read_json(raw_path)
        state = read_json(state_path, {})
        runs = state.setdefault("runs", {})
        run_name = run_name or model
        run = runs.setdefault(run_name, {})

        if not run.get("translation_id"):
            info = None
            if state.get("file_id"):
                try:
                    info = self.call("GET", "/files/" + state["file_id"])[0]
                except ApiError as error:
                    if error.status != 404:
                        raise
            if info is None:
                progress("uploading")
                info = self.upload(video)
                if not re.fullmatch(r"[\w-]{1,100}", str(info.get("id"))):
                    raise ApiError("bad_response")
                state["file_id"] = info["id"]
                # A new file is a new request, so unused idempotency keys are stale.
                for other in runs.values():
                    if not other.get("translation_id"):
                        other.pop("idempotency_key", None)
                write_json(state_path, state)
            progress("checking")
            for _ in range(150):
                if info.get("status") != "processing":
                    break
                self._sleep(2)
                info = self.call("GET", "/files/" + state["file_id"])[0]
            if info.get("status") == "rejected":
                state.pop("file_id")
                write_json(state_path, state)
                raise ApiError((info.get("error") or {}).get("code") or "file_rejected")
            if info.get("status") != "ready":
                raise ApiError("timeout")
            if max_seconds and (info.get("duration_sec") or 0) > max_seconds:
                raise ApiError("too_long")

            run.setdefault("idempotency_key", str(uuid.uuid4()))
            write_json(state_path, state)
            job = self.call("POST", "/sign/translations", json.dumps(
                {"model": model, "input": {"file_id": state["file_id"]},
                 "response_format": "json"}).encode(),
                {"Content-Type": "application/json",
                 "Idempotency-Key": run["idempotency_key"]})[0]
            if not re.fullmatch(r"[\w-]{1,100}", str(job.get("id"))):
                raise ApiError("bad_response")
            run["translation_id"] = job["id"]
            write_json(state_path, state)

        progress("translating")
        for attempt in range(300):
            job, raw = self.call("GET", "/sign/translations/" + run["translation_id"])
            status = job.get("status")
            if status == "completed":
                if not isinstance(job.get("text"), str):
                    raise ApiError("bad_response")
                raw_path.parent.mkdir(parents=True, exist_ok=True)
                with FILES, raw_path.open("xb") as out:  # never overwrites
                    out.write(raw)
                return job
            if status in ("failed", "canceled"):
                runs.pop(run_name)  # the next try is a new job with a new key
                write_json(state_path, state)
                raise ApiError((job.get("error") or {}).get("code") or "processing_failed")
            self._sleep(1 if attempt < 10 else 3)
        raise ApiError("timeout")


def sample_clip():
    folder = ROOT / "sample"
    clips = sorted(p for p in folder.glob("*") if p.suffix.lower() in (".mp4", ".webm", ".mov"))
    if len(clips) != 1:
        sys.exit(f"Expected exactly one .mp4, .webm or .mov in sample/, found {len(clips)}.")
    return clips[0]


def run_folder(clip):
    return ROOT / "data" / "api-runs" / hashlib.sha256(clip.read_bytes()).hexdigest()[:16]


def main():
    parser = argparse.ArgumentParser(description="Translate the sample ASL clip with Sign-Speak.")
    parser.add_argument("command", choices=["check", "run", "delete-upload"])
    parser.add_argument("--model", choices=MODELS, help="run one model (default: all four, smallest first)")
    parser.add_argument("--consent", action="store_true",
                        help="the signer agrees to the upload; Sign-Speak may keep and train on it permanently")
    parser.add_argument("--max-seconds", type=float, default=90)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.command == "check":
            found = Client().models()
            print("Key accepted. IRIS 5 models:", ", ".join(m for m in MODELS if m in found) or "none")
            return
        clip = sample_clip()
        folder = run_folder(clip)
        if args.command == "delete-upload":
            Client().delete_upload(folder / "state.json")
            print("The uploaded copy is deleted (Sign-Speak says it purges the bytes within 14 days).")
            return
        if not args.consent:
            sys.exit("Nothing sent. Add --consent once the signer agrees that Sign-Speak may "
                     "keep the clip and train on it permanently.")
        client = Client()
        for model in [args.model] if args.model else MODELS:
            print(f"\n{model}")
            result = client.translate(clip, model, folder / "state.json", folder / f"{model}.json",
                                      lambda step: print("  " + step), args.max_seconds)
            print("  ran:", result.get("model"))
            print("  billed seconds:", (result.get("usage") or {}).get("input_seconds"))
            if client.limits:
                print("  key quota (seconds):", client.limits)
            print("  translation:", result["text"])
        print(f"\nRaw replies: {folder.relative_to(ROOT).as_posix()}/")
    except ApiError as error:
        sys.exit("Stopped: " + str(error))


if __name__ == "__main__":
    main()
