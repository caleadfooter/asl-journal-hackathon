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
    "timeout": "Sign-Speak is still working. Try again to pick up the same job; it is not billed twice.",
    "bad_response": "Sign-Speak sent a reply this app does not understand.",
    "too_long": "The clip is longer than the safety limit, so no translation was started.",
}


class ApiError(Exception):
    def __init__(self, code, status=None, request_id=None):
        # Only short machine tokens are kept; server message text is dropped.
        self.code = code if re.fullmatch(r"[a-z_]{1,40}", str(code)) else "unknown_error"
        self.status = status
        rid = str(request_id or "")
        self.request_id = rid if re.fullmatch(r"[\w-]{1,80}", rid) else None
        super().__init__(self.friendly())

    def friendly(self):
        text = FRIENDLY.get(self.code, "Sign-Speak returned an error.")
        ref = [self.code] + ([f"HTTP {self.status}"] if self.status else [])
        ref += [f"request {self.request_id}"] if self.request_id else []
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
    """Blank location, camera and date details in an MP4 or MOV, in place.

    Box sizes stay the same, so the picture and timing do not change. Use only
    on a copy: webcam and phone files often carry GPS coordinates.
    """
    with path.open("r+b") as f:
        def walk(start, end):
            while start + 8 <= end:
                f.seek(start)
                size, kind = struct.unpack(">I4s", f.read(8))
                head = 8
                if size == 1:
                    size, head = struct.unpack(">Q", f.read(8))[0], 16
                elif size == 0:
                    size = end - start
                if size < head or start + size > end:
                    return
                if kind in (b"udta", b"uuid", b"meta") and size < 1 << 24:
                    f.seek(start + 4)
                    f.write(b"free")
                    f.seek(start + head)
                    f.write(bytes(size - head))
                elif kind in (b"mvhd", b"tkhd", b"mdhd"):
                    version = f.read(4)[:1]
                    f.write(bytes(16 if version == b"\1" else 8))  # created, modified
                elif kind in (b"moov", b"trak", b"mdia"):
                    walk(start + head, start + size)
                start += size
        walk(0, path.stat().st_size)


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
            error = ApiError(code, res.status, res.getheader("request-id"))
            wait = res.getheader("Retry-After") or ""
            error.retry_after = min(int(wait), 60) if wait.isdigit() else 0
            raise error
        if not isinstance(obj, dict):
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
            if copy.suffix != ".webm":
                scrub(copy)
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
                  max_seconds=None):
        """Upload once, translate once per model, save the exact reply bytes.

        IDs and the idempotency key are saved before they are needed, so running
        this again after a crash or timeout resumes the same job.
        """
        if model not in MODELS:
            raise ApiError("invalid_model")
        if raw_path.exists():
            return read_json(raw_path)
        state = read_json(state_path, {})
        runs = state.setdefault("runs", {})
        run = runs.setdefault(model, {})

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
                runs.pop(model)  # the next try is a new job with a new key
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
            print("  transcript:", result["text"])
        print(f"\nRaw replies: {folder.relative_to(ROOT).as_posix()}/")
    except ApiError as error:
        sys.exit("Stopped: " + str(error))


if __name__ == "__main__":
    main()
