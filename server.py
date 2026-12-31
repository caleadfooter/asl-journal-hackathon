"""ASL Journal local server. Standard library only.

    python server.py              live: uses SIGN_SPEAK_API_KEY
    python server.py --stand-in   practice mode: made-up replies, no key, no network
"""
import argparse
import difflib
import filecmp
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import stat
import sys
import threading
import time
import unicodedata
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

import signspeak
from signspeak import ApiError, MODELS, read_json, write_json

ROOT = Path(__file__).resolve().parent
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}
ENTRY_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}")
REV = re.compile(r"[\w-]{8,64}")
BUILD = 14  # raise together with BUILD in static/app.js when the two must match
TRASH_DAYS = (0, 7, 30, 90)  # 0: never removed by itself
MAX_VIDEO = 500 * 1024 * 1024
MAX_JSON = 1024 * 1024
STAND_IN_NOTE = "STAND-IN TEXT. This did not come from Sign-Speak."


def word_diff(old, new):
    """Word-level parts: [["same" | "removed" | "added", words], ...]. Spacing is not compared."""
    a, b, parts = old.split(), new.split(), []
    for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            parts.append(["same", " ".join(a[a1:a2])])
            continue
        if a2 > a1:
            parts.append(["removed", " ".join(a[a1:a2])])
        if b2 > b1:
            parts.append(["added", " ".join(b[b1:b2])])
    return parts


def count_words(parts, kind):
    return sum(len(text.split()) for op, text in parts if op == kind)


def plural(n):
    return f"{n} word{'' if n == 1 else 's'}"


def safe_name(title):
    """A title as part of a file name on any system."""
    return " ".join(re.sub(r"[^\w\- ]", " ", title).split())[:60].strip() or "Entry"


def entry_date(meta):
    """The date shown for an entry: the one the person chose, or when it was created."""
    return meta.get("date") or meta["created"]


def is_link(path):
    """True for a symbolic link or a Windows junction. Permanent removal never goes through one."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in (0xA000000C, 0xA0000003)


def read_dict(path):
    """A small settings file. A damaged one counts as empty, which never removes anything."""
    try:
        value = read_json(path, {})
    except (OSError, ValueError):
        value = {}
    return value if isinstance(value, dict) else {}


def sniff(head):
    """File type from the bytes, not from the name or the browser's claim."""
    if head[:4] == b"\x1aE\xdf\xa3" and b"webm" in head[:128]:
        return ".webm"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return ".mov"
        if brand[:3] not in (b"M4A", b"M4B", b"hei", b"hev", b"mif", b"msf", b"avi"):
            return ".mp4"
    if head[4:8] in (b"moov", b"mdat", b"wide"):
        return ".mov"
    return None


class StandInClient:
    """Made-up replies for building and testing. Has no key and opens no connection."""

    def __init__(self, delay=0.7):
        self.delay = delay

    def translate(self, video, model, state_path, raw_path, progress=lambda step: None, **_):
        if raw_path.exists():
            return read_json(raw_path)
        for step in ("uploading", "checking", "translating"):
            progress(step)
            time.sleep(self.delay)
        parts = [STAND_IN_NOTE, "A real translation of your signing would appear here.",
                 "You can edit this copy and save it."]
        result = {"stand_in": True, "object": "stand_in", "status": "completed",
                  "model": model + " (stand-in)", "completed_at": int(time.time()),
                  "text": " ".join(parts),
                  "segments": [{"start": i, "end": i + 1, "text": t} for i, t in enumerate(parts)]}
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        with signspeak.FILES, raw_path.open("x", encoding="utf-8") as out:
            json.dump(result, out, indent=2)
        return result

    def delete_upload(self, state_path):
        pass


class Lock:
    """An optional password for the app. It hides the journal in the browser; the files stay as they are.

    Only a salted scrypt hash is stored, in lock.json. Who has unlocked is kept in memory, so a restart locks.
    """
    COST = {"n": 1 << 15, "r": 8, "p": 1}

    def __init__(self, path):
        self.path = path
        self.guard = threading.Lock()  # one guess at a time, so guesses cannot run side by side
        self.sessions, self.wrong, self.wait_until = set(), 0, 0.0
        self.broken, self.record = False, None
        try:
            if os.path.lexists(path):
                self.record = json.loads(path.read_text(encoding="utf-8"))
                self.check_record(self.record)
        except (OSError, ValueError, TypeError, KeyError):
            self.broken = True  # stay locked: a damaged file must not open the journal

    @staticmethod
    def check_record(record):
        if len(bytes.fromhex(record["salt"])) < 16 or len(bytes.fromhex(record["hash"])) != 32 \
                or not all(type(record[k]) is int for k in "nrp"):
            raise ValueError

    @property
    def on(self):
        return self.broken or self.record is not None

    def opened(self, token):
        return not self.on or any(hmac.compare_digest(token.encode(), s.encode()) for s in list(self.sessions))

    @staticmethod
    def digest(password, record):
        words = unicodedata.normalize("NFC", password).encode("utf-8", "surrogatepass")
        return hashlib.scrypt(words, salt=bytes.fromhex(record["salt"]), n=record["n"], r=record["r"], p=record["p"],
                              maxmem=1 << 28, dklen=32)

    def check(self, password):
        """Raises unless the password is right. After three wrong ones, each further try has to wait longer."""
        if self.broken:
            raise Problem(409, "The password file is damaged, so the journal stays locked. See “Forgotten password” in the README.")
        if not isinstance(password, str) or not password or len(password) > 200:
            raise Problem(400, "Enter the password.")
        wait = self.wait_until - time.monotonic()
        if wait > 0:
            raise Problem(429, f"Too many wrong tries. Wait {int(wait) + 1} seconds, then try again.")
        if hmac.compare_digest(self.digest(password, self.record), bytes.fromhex(self.record["hash"])):
            self.wrong = 0
            return
        self.wrong += 1
        if self.wrong >= 3:
            wait = min(300, 5 * 2 ** (self.wrong - 3))
            self.wait_until = time.monotonic() + wait
            raise Problem(403, f"That is not the password. Wait {wait} seconds before you try again.")
        raise Problem(403, "That is not the password.")

    def session(self):
        token = secrets.token_urlsafe(32)
        self.sessions.add(token)
        return token

    def unlock(self, password):
        with self.guard:
            if not self.on:
                raise Problem(409, "No password is set. Reload the page.")
            self.check(password)
            return self.session()

    def set(self, new, current=None):
        """Turns the lock on, or changes the password. Every other window has to unlock again."""
        with self.guard:
            if self.on:
                self.check(current)
            if not isinstance(new, str) or len(new) < 8:
                raise Problem(400, "Use at least 8 characters.")
            if len(new) > 200:
                raise Problem(400, "Use at most 200 characters.")
            if not hasattr(hashlib, "scrypt"):
                raise Problem(501, "This copy of Python cannot store a password safely, so none was set. Use Python from python.org.")
            record = {"kind": "scrypt", "salt": secrets.token_hex(16), **self.COST}
            record["hash"] = self.digest(new, record).hex()
            write_json(self.path, record)
            self.record = record
            self.sessions.clear()
            return self.session()

    def remove(self, current):
        with self.guard:
            if not self.on:
                raise Problem(409, "No password is set. Reload the page.")
            self.check(current)
            self.path.unlink(missing_ok=True)
            self.record = None
            self.sessions.clear()

    def lock_now(self):
        with self.guard:
            if not self.on:
                raise Problem(409, "Set a password first.")
            self.sessions.clear()


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Journal:
    """Each entry is one folder. Every method takes an explicit entry id."""

    def __init__(self, data, client_factory, stand_in=False):
        self.entries = Path(data) / "entries"
        self.entries.mkdir(parents=True, exist_ok=True)
        self.trash = Path(data) / "trash"
        self.settings = Path(data) / "settings.json"
        self.password = Lock(Path(data) / "lock.json")
        self.outbox = Path(data) / "export-temp"
        self.exports, self.exporting = {}, False  # token -> file name
        self.busy = set()  # entries being removed for good
        self.client_factory = client_factory
        self.stand_in = stand_in
        self.jobs = {}
        self.lock = threading.RLock()

    def folder(self, entry_id):
        if not ENTRY_ID.fullmatch(entry_id):
            raise Problem(404, "No such entry.")
        folder = self.entries / entry_id
        if not (folder / "meta.json").is_file():
            raise Problem(404, "No such entry.")
        return folder

    def create(self, stream, length):
        """Saves the original first, before anything can be sent anywhere."""
        now = datetime.now().astimezone()
        entry_id = now.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4)
        folder = self.entries / entry_id
        folder.mkdir()
        try:
            part = folder / "upload.part"
            kind = self.receive(stream, length, part)
            name = "original" + kind
            signspeak.replace(part, folder / name)
            with self.lock:
                write_json(folder / "meta.json", {
                    "id": entry_id, "title": "", "created": now.isoformat(timespec="seconds"),
                    "video": name, "stand_in": self.stand_in})
                self.write_markdown(folder)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return entry_id

    @staticmethod
    def receive(stream, left, part):
        """Writes an uploaded video to a new file and returns its type."""
        kind = None
        with part.open("xb") as out:
            while left:
                chunk = stream.read(min(left, 1 << 18))
                if not chunk:
                    raise Problem(400, "The video did not arrive completely. Try again.")
                if kind is None:
                    kind = sniff(chunk)
                    if not kind:
                        raise Problem(415, "This file is not an MP4, MOV or WebM video.")
                out.write(chunk)
                left -= len(chunk)
        return kind

    def add_video(self, entry_id, stream, length):
        """Gives a written entry its video. Never replaces one, and never touches the title, text or date."""
        folder = self.folder(entry_id)
        taken = Problem(409, "This entry already has a video. Nothing was replaced.")

        def existing():
            name = read_json(folder / "meta.json")["video"]
            return folder / name if name else None
        old = existing()
        if old and old.stat().st_size != length:
            raise taken
        part = folder / f"upload-{secrets.token_hex(4)}.part"
        try:
            kind = self.receive(stream, length, part)
            with self.lock:
                self.folder(entry_id)  # it may have been deleted meanwhile
                old = existing()
                if old:  # the same video again: an earlier answer was lost
                    if not filecmp.cmp(old, part, shallow=False):
                        raise taken
                else:
                    signspeak.replace(part, folder / ("original" + kind))
                    write_json(folder / "meta.json", {
                        **read_json(folder / "meta.json"), "video": "original" + kind,
                        "video_added": datetime.now().astimezone().isoformat(timespec="seconds")})
                self.write_markdown(folder)
                return self.view(entry_id)
        finally:
            part.unlink(missing_ok=True)

    def create_written(self):
        """An entry with no video. One left blank in the last hour is used again, not duplicated."""
        now = datetime.now().astimezone()
        with self.lock:
            for meta in self.list():
                if not meta["video"] and not meta["title"] and not meta["text"] and meta["date"] == meta["created"] \
                        and not meta["tags"] \
                        and abs((now - datetime.fromisoformat(meta["created"])).total_seconds()) < 3600:
                    return meta["id"]
            entry_id = now.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4)
            folder = self.entries / entry_id
            folder.mkdir()
            write_json(folder / "meta.json", {
                "id": entry_id, "title": "", "created": now.isoformat(timespec="seconds"),
                "video": None, "stand_in": self.stand_in})
            self.write_markdown(folder)
        return entry_id

    @staticmethod
    def rev(meta, folder):
        """Names the saved title and text. Also changes if the text file was edited outside the app."""
        text = folder / "transcript.txt"
        digest = hashlib.sha1(text.read_bytes()).hexdigest() if text.exists() else ""
        return meta["rev"] if meta.get("rev") and meta.get("rev_text") == digest else "file-" + digest

    @staticmethod
    def results(folder):
        """(model, number, path) for each saved reply, in model order, then in the order they were run."""
        found = []
        for path in (folder / "machine").glob("*.json"):
            match = re.fullmatch(r"(iris\.5\.[a-z]+)(?:\.([1-9]\d*))?", path.stem)
            if match and match[1] in MODELS:
                found.append((match[1], int(match[2] or 1), path))
        return sorted(found, key=lambda r: (MODELS.index(r[0]), r[1]))

    @staticmethod
    def next_run(folder, model):
        """The name of this model's next result. It stays the same until that result is saved,
        so a retry or a restart continues the same run and its idempotency key."""
        number = max((n for m, n, _ in Journal.results(folder) if m == model), default=0) + 1
        return model if number == 1 else f"{model}.{number}"

    @staticmethod
    def machine(folder):
        """Every kept result. "requested" names it: the model, then .2, .3 for repeats with that model."""
        found = []
        for model, number, path in Journal.results(folder):
            raw = read_json(path)
            if raw:
                stamp = raw.get("completed_at")
                found.append({
                    "requested": path.stem, "chosen": model, "model": raw.get("model") or model, "text": raw.get("text") or "",
                    "stand_in": bool(raw.get("stand_in")), "file": f"machine/{path.name}",
                    "completed": datetime.fromtimestamp(stamp).astimezone().isoformat() if stamp else None,
                    "segments": [{k: s.get(k) for k in ("start", "end", "text")}
                                 for s in raw.get("segments") or []]})
        return found

    def view(self, entry_id):
        with self.lock:
            folder = self.folder(entry_id)
            meta = read_json(folder / "meta.json")
            text = folder / "transcript.txt"
            state = read_json(folder / "api-state.json", {})
            return {**meta, "date": entry_date(meta), "tags": meta.get("tags", []), "rev": self.rev(meta, folder), "machine": self.machine(folder), "job": self.jobs.get(entry_id),
                    "uploaded": bool(state.get("file_id")),
                    # Started at Sign-Speak, result not fetched. Translating again with this model only checks it.
                    "unfinished": [m for m in MODELS if state.get("runs", {}).get(
                        self.next_run(folder, m), {}).get("translation_id")],
                    "base": self.base(meta, folder), "changes": self.changes(meta, folder),
                    "transcript": text.read_text(encoding="utf-8") if text.exists() else None,
                    "markdown": (folder / "entry.md").read_text(encoding="utf-8")}

    def list(self):
        """Every entry, newest first, with its words so the page can search them."""
        with self.lock:
            result = []
            for folder, meta in self.folders(self.entries):
                text, machine = folder / "transcript.txt", self.machine(folder)
                result.append({**meta, "date": entry_date(meta), "tags": meta.get("tags", []), "saved": text.exists(), "translated": bool(machine),
                               "text": text.read_text(encoding="utf-8", errors="replace") if text.exists() else "",
                               "translation": "\n".join(m["text"] for m in machine)})
            # By the time on the clock, so a chosen date (no time zone) and a creation time compare.
            return sorted(result, key=lambda e: (datetime.fromisoformat(e["date"]).replace(tzinfo=None), e["id"]), reverse=True)

    def tag(self, entry_id, add=None, remove=None):
        """Adds or removes one tag, so two windows cannot undo each other's tags."""
        for value in (add, remove):
            if value is not None and not isinstance(value, str):
                raise Problem(400, "Enter a tag.")
        with self.lock:
            folder = self.folder(entry_id)
            meta = read_json(folder / "meta.json")
            tags = meta.get("tags", [])
            if add is not None:
                name = " ".join(add.replace(",", " ").split()).lstrip("#").strip()
                if not name or not name.isprintable():
                    raise Problem(400, "Enter a tag.")
                if len(name) > 40:
                    raise Problem(400, "A tag can have up to 40 characters.")
                # The same tag is spelled the same way in every entry.
                name = next((t for e in self.list() for t in e["tags"] if t.casefold() == name.casefold()), name)
                if name not in tags:
                    if len(tags) >= 20:
                        raise Problem(400, "An entry can have up to 20 tags.")
                    tags = [*tags, name]
            if remove is not None:
                tags = [t for t in tags if t.casefold() != remove.casefold()]
            meta["tags"] = tags
            write_json(folder / "meta.json", meta)
            self.write_markdown(folder)
            return self.view(entry_id)

    def set_date(self, entry_id, value):
        """Changes the date shown. The creation time and the folder name never change. None goes back to it."""
        if value is not None:
            try:
                value = datetime.strptime(value, "%Y-%m-%dT%H:%M")
            except (TypeError, ValueError):
                raise Problem(400, "Enter a full date and time.") from None
            if not 1900 <= value.year <= 2100:
                raise Problem(400, "Choose a year from 1900 to 2100.")
        with self.lock:
            folder = self.folder(entry_id)
            meta = read_json(folder / "meta.json")
            created = datetime.fromisoformat(meta["created"]).replace(tzinfo=None, second=0, microsecond=0)
            meta.pop("date", None)
            if value and value != created:
                meta["date"] = value.isoformat()
            write_json(folder / "meta.json", meta)
            self.write_markdown(folder)
            return self.view(entry_id)

    @staticmethod
    def folders(parent):
        if parent.is_dir():
            for folder in sorted(parent.iterdir(), reverse=True):
                if ENTRY_ID.fullmatch(folder.name) and (folder / "meta.json").is_file():
                    yield folder, read_json(folder / "meta.json")


    def base(self, meta, folder):
        """The model whose draft the saved text started from, or None."""
        if "base" in meta:
            return meta["base"]
        # Entries saved before this was recorded: use the closest draft, if one is close.
        text = folder / "transcript.txt"
        saved = text.read_text(encoding="utf-8").split() if text.exists() else []
        scored = [(difflib.SequenceMatcher(None, m["text"].split(), saved, autojunk=False).ratio(), m["requested"])
                  for m in self.machine(folder)]
        best = max(scored, default=(0, None))
        return best[1] if best[0] >= 0.5 else None

    def changes(self, meta, folder):
        text, base = folder / "transcript.txt", self.base(meta, folder)
        draft = next((m for m in self.machine(folder) if m["requested"] == base), None)
        if draft is None or not text.exists():
            return None
        parts = word_diff(draft["text"], text.read_text(encoding="utf-8"))
        # A time tells apart results from the same model.
        repeated = sum(m["chosen"] == draft["chosen"] for m in self.machine(folder)) > 1
        return {"model": draft["model"], "file": draft["file"], "parts": parts,
                "completed": draft["completed"] if repeated else None,
                "removed": count_words(parts, "removed"), "added": count_words(parts, "added")}

    def save(self, entry_id, title, text, parents, rev, **started_from):
        """Saves only over a version the page has seen, so older words never replace newer ones.

        parents: the version the page started from, then any saves it sent without getting an answer.
        rev: the page's name for this version. Returns the saved entry.
        """
        title, text = " ".join(title.split())[:200], text.replace("\r\n", "\n")
        with self.lock:
            folder = self.folder(entry_id)
            meta, path = read_json(folder / "meta.json"), folder / "transcript.txt"
            stored = path.read_bytes().decode("utf-8", "replace") if path.exists() else ""
            same = title == meta["title"] and text == stored
            if not same and self.rev(meta, folder) not in parents:
                raise Problem(412, "This entry was changed somewhere else after this page opened it.")
            if same and path.exists() and started_from.get("base") == meta.get("base", "none recorded") \
                    and started_from.get("added", meta.get("added", [])) == meta.get("added", []):
                self.write_markdown(folder)  # an earlier save may have stopped before this
                return self.view(entry_id)
            if "base" in started_from:
                base = started_from["base"]
                if base is not None and base not in [m["requested"] for m in self.machine(folder)]:
                    raise Problem(400, "The draft this text started from was not found. Reload the page.")
                meta["base"] = base
            if "added" in started_from:  # translations the person added to the end of their own words
                added = started_from["added"]
                known = [m["requested"] for m in self.machine(folder)]
                if not isinstance(added, list) or not all(a in known for a in added):
                    raise Problem(400, "The translation added to this text was not found. Reload the page.")
                if added or "added" in meta:
                    meta["added"] = added
            meta["title"] = title
            meta["edited"] = datetime.now().astimezone().isoformat(timespec="seconds")
            if text or path.exists():  # a title alone does not make it a written entry
                tmp = folder / "transcript.tmp"
                tmp.write_bytes(text.encode("utf-8"))
                signspeak.replace(tmp, path)
            meta["rev"], meta["rev_text"] = rev, hashlib.sha1(path.read_bytes()).hexdigest() if path.exists() else ""
            write_json(folder / "meta.json", meta)
            self.write_markdown(folder)
            return self.view(entry_id)

    @staticmethod
    def added_note(meta, machine, words):
        """Says which parts did not start as the person's own words."""
        lines, body = [], " ".join(words.split())
        for m in machine:
            if m["requested"] in meta.get("added", []) and m["text"].strip():
                name = "The stand-in translation" if m["stand_in"] else "Sign-Speak's translation"
                whole = " ".join(m["text"].split()) in body
                lines += [f"_{name} by `{m['model']}` ({m['completed']}) was added to this text"
                          + (" and is not edited. It may be wrong._" if whole else ", then changed._"), ""]
        return lines

    @staticmethod
    def compose_changes(meta, changes):
        """The text of changes.diff, and the Changes section for entry.md."""
        if changes is None:
            return None, []
        marks = {"same": "{}", "removed": "[-{}-]", "added": "{{+{}+}}"}
        body = " ".join(marks[op].format(text) for op, text in changes["parts"])
        count = f"{plural(changes['removed'])} removed, {plural(changes['added'])} added" \
            if changes["removed"] or changes["added"] else "No changes"
        name = "Stand-in translation" if meta["stand_in"] else "Sign-Speak's translation"
        exact = f", {changes['completed']}" if changes["completed"] else ""
        diff = (f"--- {name} by {changes['model']}{exact} ({changes['file']})\n"
                "+++ My journal entry (transcript.txt)\n"
                f"# Word diff: [-removed-] {{+added+}}. {count}.\n\n{body}\n")

        def plain(text):  # shown as written, not as Markdown or HTML
            return re.sub(r"([\\`*_~\[\]#|])", r"\\\1", text).replace("&", "&amp;").replace("<", "&lt;")
        marks = {"same": "{}", "removed": "<del>{}</del>", "added": "<ins>{}</ins>"}
        lines = ["## Changes", "", f"{name}, by `{changes['model']}`{exact}, compared with my journal entry: {count}.", ""]
        if count != "No changes":
            lines += [" ".join(marks[op].format(plain(text)) for op, text in changes["parts"]), "",
                      "Struck through: removed. Underlined: added.", ""]
        return diff, lines + ["[Diff file](changes.diff)", ""]

    def unedited(self, meta, folder, machine, words):
        """The translation these words still are, word for word, or None.

        Words written by hand are never called a draft, even if a translation says the same."""
        if meta.get("base", "not recorded") is None:
            return None
        base = self.base(meta, folder)
        return next((m for m in sorted(machine, key=lambda m: m["requested"] != base)
                     if m["text"].strip() and m["text"].split() == words.split()), None)

    def compose(self, folder, exported=False):
        """entry.md and changes.diff as text. Writes nothing."""
        meta = read_json(folder / "meta.json")
        text = folder / "transcript.txt"
        title = meta["title"] or "Untitled entry"
        diff = None
        lines = ["---", f"title: {json.dumps(title, ensure_ascii=False)}", *([f"date: {meta['date']}"] if meta.get("date") else []), f"created: {meta['created']}",
                 *([f"edited: {meta['edited']}"] if meta.get("edited") else []),
                 *([f"tags: {json.dumps(meta['tags'], ensure_ascii=False)}"] if meta.get("tags") else []),
                 *(["stand_in: true"] if meta["stand_in"] else []), "---", "", f"# {title}", ""]
        if meta["stand_in"] and meta["video"]:
            lines += ["> **Stand-in entry.** Any translation here is made up, not from Sign-Speak.", ""]
        lines += [f"[Original signed video]({meta['video']})" + (f", added {meta['video_added']}" if meta.get("video_added") else "") if meta["video"]
                  else "_Written in English. This entry has no video._", ""]
        machine = self.machine(folder)
        if text.exists():
            words = text.read_text(encoding="utf-8")
            draft = self.unedited(meta, folder, machine, words)
            diff, changes = self.compose_changes(meta, self.changes(meta, folder))
            lines += [f"## Journal entry ({'stand-in' if meta['stand_in'] else 'Sign-Speak'} draft, not edited)\n\nSaved exactly as `{draft['model']}` wrote it. "
                      "It may be wrong." if draft else "## My journal entry", "",
                      words, "", "[Journal entry text](transcript.txt)", ""]
            lines += self.added_note(meta, machine, words)
            lines += changes
        else:
            lines += ["## My journal entry", "", "_Not written yet._", ""]
        for item in machine:
            source = "STAND-IN, not from Sign-Speak" if item["stand_in"] else "Sign-Speak API"
            lines += ["## Stand-in translation (made up)" if item["stand_in"]
                      else "## Sign-Speak's translation (unchanged)", "",
                      f"Model: `{item['model']}`, {source}, {item['completed']}. It may be wrong.", "",
                      *["> " + line for line in item["text"].splitlines()], "",
                      f"[{'Text and times as data' if exported else 'Untouched reply'}]({item['file']})", ""]
        return "\n".join(lines), diff

    def write_markdown(self, folder):
        markdown, diff = self.compose(folder)
        if diff is None:
            (folder / "changes.diff").unlink(missing_ok=True)
        for name, text in (("changes", diff), ("entry", markdown)):
            if text is not None:
                tmp = folder / f"{name}.tmp"
                tmp.write_bytes(text.encode("utf-8"))
                signspeak.replace(tmp, folder / ("changes.diff" if name == "changes" else "entry.md"))

    # ---- Export. Only what is listed here is ever copied: no key, API state, settings or IDs from Sign-Speak. ----

    def chosen(self, ids):
        """The folders to export, oldest first. None means every entry; the trash is never included."""
        if ids is not None and (not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids)):
            raise Problem(400, "Choose what to export.")
        return [self.folder(e["id"]) for e in reversed(self.list())] if ids is None else [self.folder(i) for i in ids]

    def text_entries(self, ids):
        """The words of each entry, for the text file and for printing."""
        found = []
        with self.lock:
            for folder in self.chosen(ids):
                meta, path, machine = read_json(folder / "meta.json"), folder / "transcript.txt", self.machine(folder)
                words = path.read_text(encoding="utf-8") if path.exists() else ""
                draft, notes = self.unedited(meta, folder, machine, words), []
                if meta["stand_in"] and machine:
                    notes.append("Stand-in entry. Any translation here is made up, not from Sign-Speak.")
                if draft:
                    notes.append(f"{'Stand-in' if meta['stand_in'] else 'Sign-Speak'} draft, not edited ({draft['model']}). It may be wrong.")
                notes += [line.strip("_").replace("`", "") for line in self.added_note(meta, machine, words) if line]
                if meta["video"]:
                    notes.append("This entry has a signed video, which is not included here.")
                found.append({"id": folder.name, "title": meta["title"] or "Untitled entry", "date": entry_date(meta),
                              "tags": meta.get("tags", []), "text": words.strip() or "(Nothing written yet.)", "notes": notes})
        return found

    def export_size(self, ids):
        """About how large a complete export will be. Reads file sizes only and builds nothing."""
        size = videos = 0
        with self.lock:
            folders = self.chosen(ids)
            if not folders:
                raise Problem(400, "There are no entries to export.")
            for folder in folders:
                video = read_json(folder / "meta.json")["video"]
                videos += bool(video)
                names = [folder / n for n in ("entry.md", "transcript.txt", "changes.diff", *([video] if video else []))]
                size += sum(p.stat().st_size for p in [*names, *(folder / "machine").glob("*.json")] if p.is_file())
        return {"entries": len(folders), "videos": videos, "size": size}

    def export(self, ids, kind):
        """Builds one file to download. Returns its token, and the videos that could not be cleaned."""
        if kind not in ("text", "complete"):
            raise Problem(400, "Choose text only or complete data.")
        with self.lock:
            if self.exporting:
                raise Problem(409, "Another export is being prepared. Wait for it to finish.")
            self.exporting = True
        path = None
        try:
            self.clear_exports()
            texts = self.text_entries(ids)
            if not texts:
                raise Problem(400, "There are no entries to export.")
            self.outbox.mkdir(exist_ok=True)
            token = secrets.token_hex(16)
            path = self.outbox / token
            stem = f"{texts[0]['date'][:10]} {safe_name(texts[0]['title'])}" if ids and len(ids) == 1 \
                else f"ASL Journal {datetime.now():%Y-%m-%d}"
            uncleaned = []
            if kind == "text":
                path.write_bytes(self.text_file(texts).encode("utf-8"))
            else:
                self.zip_file(path, texts, uncleaned)
            self.exports[token] = f"{stem}{'.txt' if kind == 'text' else '.zip'}"
            return {"token": token, "name": self.exports[token], "size": path.stat().st_size, "uncleaned": uncleaned}
        except OSError as error:
            if path:
                path.unlink(missing_ok=True)
            raise Problem(500, f"The export could not be written ({type(error).__name__}). Check the free space on this disk.") from None
        finally:
            self.exporting = False

    @staticmethod
    def text_file(texts):
        parts = []
        for e in texts:
            head = [e["title"], e["date"][:16].replace("T", " "), *(["Tags: " + ", ".join(e["tags"])] if e["tags"] else []), *(f"[{note}]" for note in e["notes"])]
            parts.append("\n".join(head) + "\n\n" + e["text"] + "\n")
        return ("\n" + "-" * 60 + "\n\n").join(parts)

    def zip_file(self, path, texts, uncleaned):
        with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as out:
            videos = 0
            for e in texts:
                with self.lock:
                    folder = self.folder(e["id"])
                    video = read_json(folder / "meta.json")["video"]
                    markdown, diff = self.compose(folder, exported=True)
                    text = folder / "transcript.txt"
                    inside = f"{e['date'][:10]} {safe_name(e['title'])} ({e['id'][-8:]})/"
                    out.writestr(inside + "entry.md", markdown)
                    if text.exists():
                        out.writestr(inside + "transcript.txt", text.read_bytes())
                    if diff is not None:
                        out.writestr(inside + "changes.diff", diff)
                    for m in self.machine(folder):
                        public = {k: m[k] for k in ("stand_in", "model", "completed", "text", "segments")}
                        out.writestr(inside + m["file"], json.dumps(public, indent=2, ensure_ascii=False))
                if video:
                    videos += 1
                    copy = self.outbox / f"{path.name}.video"
                    try:
                        shutil.copyfile(folder / video, copy)
                        try:
                            signspeak.scrub(copy)
                        except ApiError:
                            shutil.copyfile(folder / video, copy)
                            uncleaned.append(e["title"])
                        out.write(copy, inside + video, zipfile.ZIP_STORED)
                    finally:
                        copy.unlink(missing_ok=True)
            note = ["ASL Journal export", "", f"{len(texts)} {'entry' if len(texts) == 1 else 'entries'}, {videos} "
                    f"{'video' if videos == 1 else 'videos'}. Start with entry.md in each folder.",
                    "Location, camera and date tags were blanked in the video copies. The picture and sound were not checked."]
            if uncleaned:
                note += ["", "These videos could not be cleaned, so they are copied as they are and may contain location details:",
                         *(f"- {title}" for title in uncleaned)]
            out.writestr("README.txt", "\n".join(note) + "\n")

    def clear_exports(self):
        """Removes prepared files that were not downloaded. Only files this app named."""
        self.exports.clear()
        if self.outbox.is_dir() and not is_link(self.outbox):
            for path in self.outbox.iterdir():
                if re.fullmatch(r"[0-9a-f]{32}(\.video)?", path.name):
                    try:
                        path.unlink()
                    except OSError:
                        pass  # still being downloaded; removed next time

    def translate(self, entry_id, model, check=False, seen=0):
        """seen: how many results from this model the page showed when the button was pressed."""
        if model not in MODELS:
            raise Problem(400, "Unknown model.")
        with self.lock:
            folder = self.folder(entry_id)
            meta = read_json(folder / "meta.json")
            if not meta["video"]:
                raise Problem(400, "This entry has no video to translate. Nothing was sent.")
            if (self.jobs.get(entry_id) or {}).get("state") == "running":
                raise Problem(409, "A translation is already running for this entry.")
            unfinished = model in self.view(entry_id)["unfinished"]
            if check and not unfinished:  # a check must never turn into a new upload
                raise Problem(409, "There is no job left to check. Nothing was sent. Reload the page.")
            # A page that missed a result must not start another job, which would be charged again.
            if type(seen) is not int or seen != sum(m == model for m, _, _ in self.results(folder)):
                raise Problem(409, "This entry has a newer translation than this page shows. Nothing was sent. Reload the page.")
            run = self.next_run(folder, model)
            if "base" not in meta and (folder / "transcript.txt").exists():
                meta["base"] = self.base(meta, folder)  # settle it now, before another result could look closer
                write_json(folder / "meta.json", meta)
            self.jobs[entry_id] = {"state": "running", "model": model, "step": "starting", "started": time.time()}
            if not self.stand_in and not unfinished:
                meta["consent"] = datetime.now().astimezone().isoformat(timespec="seconds")
                write_json(folder / "meta.json", meta)
        threading.Thread(target=self._work, args=(entry_id, folder, meta["video"], model, run),
                         daemon=True).start()

    def _work(self, entry_id, folder, video, model, run):
        def update(**fields):
            with self.lock:
                self.jobs[entry_id] = {"model": model, "started": self.jobs[entry_id]["started"], **fields}

        def progress(step):
            update(state="running", step=step)
        try:
            self.client_factory().translate(folder / video, model, folder / "api-state.json",
                                            folder / "machine" / f"{run}.json", progress, run_name=run)
            with self.lock:
                self.write_markdown(folder)
                update(state="done", ended=time.time())
        except Exception as error:  # the message is always one of our own
            message = str(error) if isinstance(error, ApiError) else \
                f"The translation could not be finished ({type(error).__name__})."
            update(state="failed", error=message, ended=time.time())

    def delete_upload(self, entry_id):
        folder = self.folder(entry_id)
        if not read_json(folder / "meta.json")["video"]:
            raise Problem(400, "This entry has no video, so Sign-Speak has no copy.")
        with self.lock:
            if (self.jobs.get(entry_id) or {}).get("state") == "running":
                raise Problem(409, "Wait for the translation to finish first.")
            self.jobs[entry_id] = {"state": "running", "model": "", "step": "deleting"}
        try:
            self.client_factory().delete_upload(folder / "api-state.json")
        finally:
            with self.lock:
                self.jobs.pop(entry_id, None)

    def delete(self, entry_id, at_sign_speak=False):
        """Moves the entry to the trash folder. With at_sign_speak, that copy must go first."""
        folder = self.folder(entry_id)
        if at_sign_speak:
            try:
                self.delete_upload(entry_id)  # refuses while a job is running
            except ApiError as error:
                raise Problem(502, f"Nothing was deleted: Sign-Speak did not confirm. {error}") from None
        with self.lock:
            if (self.jobs.get(entry_id) or {}).get("state") == "running":
                raise Problem(409, "A translation is running. Wait for it to finish, then delete the entry.")
            uploaded = bool(read_json(folder / "api-state.json", {}).get("file_id"))
            self.trash.mkdir(exist_ok=True)
            times = self.times()
            write_json(self.trash / "deleted.json", {**times, entry_id: datetime.now().astimezone().isoformat()})
            try:
                self.move(folder, self.trash / entry_id)
            except Problem as error:
                write_json(self.trash / "deleted.json", times)
                if at_sign_speak:
                    raise Problem(error.status, f"The copy at Sign-Speak is deleted, but the entry is still here. {error}") from None
                raise
            self.jobs.pop(entry_id, None)
        return {"id": entry_id, "still_at_sign_speak": uploaded}

    def restore(self, entry_id):
        if not ENTRY_ID.fullmatch(entry_id) or not (self.trash / entry_id / "meta.json").is_file():
            raise Problem(404, "That entry is no longer in the trash folder.")
        with self.lock:
            if entry_id in self.busy:
                raise Problem(409, "This entry is being removed for good.")
            self.move(self.trash / entry_id, self.entries / entry_id)
            self.forget_time(entry_id)

    # ---- Trash: removing for good. Only folders directly inside data/trash whose name is an entry id. ----

    def times(self):
        """When each entry was deleted: {id: ISO time}. Kept beside the entries, so theirs stay unchanged."""
        found = {}
        for entry_id, value in read_dict(self.trash / "deleted.json").items():
            try:
                if ENTRY_ID.fullmatch(entry_id) and datetime.fromisoformat(value).tzinfo:
                    found[entry_id] = value
            except (TypeError, ValueError):
                pass
        return found

    def forget_time(self, entry_id):
        times = self.times()
        if times.pop(entry_id, None):
            try:
                write_json(self.trash / "deleted.json", times)
            except OSError:
                pass  # cleared the next time the trash is opened

    def days(self):
        days = read_dict(self.settings).get("trash_days")
        return days if type(days) is int and days in TRASH_DAYS else 0

    def trash_state(self, days=None):
        """What Deleted entries shows. Reads only."""
        with self.lock:
            days, times, now = self.days() if days is None else days, self.times(), datetime.now().astimezone()
            entries, unreadable, leftovers = [], 0, 0
            for folder in sorted(self.trash.iterdir(), reverse=True) if self.trash.is_dir() else ():
                if not ENTRY_ID.fullmatch(folder.name):
                    leftovers += bool(ENTRY_ID.fullmatch(folder.name.removeprefix("removing-")))
                    continue
                meta = read_dict(folder / "meta.json")
                if not meta.get("created"):
                    unreadable += 1
                    continue
                try:
                    uploaded = bool(read_json(folder / "api-state.json", {}).get("file_id"))
                except (OSError, ValueError, AttributeError):
                    uploaded = True  # cannot tell, so treat it as still there
                deleted = times.get(folder.name)
                remove = datetime.fromisoformat(deleted) + timedelta(days=days) if days and deleted else None
                entries.append({"id": folder.name, "title": meta.get("title") or "", "created": meta["created"], "date": entry_date(meta),
                                "video": meta.get("video"), "deleted": deleted, "uploaded": uploaded,
                                "remove_on": remove.isoformat() if remove else None,
                                "due": bool(remove and remove <= now)})
            return {"entries": entries, "days": days, "unreadable": unreadable, "leftovers": leftovers}

    def check_removable(self, entry_id):
        folder = self.trash / entry_id
        if not ENTRY_ID.fullmatch(entry_id) or not folder.is_dir():
            raise Problem(404, "It is no longer in the trash folder.")
        if is_link(self.trash) or is_link(folder):
            raise Problem(409, "Its folder is a link to somewhere else, so the app will not remove it.")
        return folder

    def remove_for_good(self, entry_id):
        """Renames the folder first: if a file is open that fails, and the entry is still whole."""
        folder, doomed = self.check_removable(entry_id), self.trash / f"removing-{entry_id}"
        self.finish_removing(doomed)
        try:
            if os.path.lexists(doomed):
                raise OSError
            signspeak.replace(folder, doomed)
        except OSError:
            raise Problem(409, "One of its files is open in another program, so nothing of it was removed. "
                               "Close it, then try again.") from None
        self.forget_time(entry_id)
        self.finish_removing(doomed)

    def finish_removing(self, doomed):
        if not is_link(self.trash) and not is_link(doomed):
            shutil.rmtree(doomed, ignore_errors=True)  # unlinks any link inside; never follows one

    def sweep(self):
        """At app start and when Deleted entries opens. Never contacts Sign-Speak."""
        removed, kept = [], []
        with self.lock:
            if not self.trash.is_dir() or is_link(self.trash):
                return {**self.trash_state(), "removed": removed, "kept": kept}
            for folder in list(self.trash.iterdir()):
                if folder.name.startswith("removing-") and ENTRY_ID.fullmatch(folder.name[9:]):
                    self.finish_removing(folder)
            before, now = self.times(), datetime.now().astimezone().isoformat()
            here = [e["id"] for e in self.trash_state()["entries"]]
            times = {i: before.get(i, now) for i in here}  # no recorded time: start counting now
            if times != before:
                write_json(self.trash / "deleted.json", times)
            for entry in self.trash_state()["entries"]:
                if entry["due"] and not entry["uploaded"] and entry["id"] not in self.busy:
                    try:
                        self.remove_for_good(entry["id"])
                        removed.append(entry["id"])
                    except Problem as error:
                        kept.append({"id": entry["id"], "title": entry["title"], "reason": str(error)})
            return {**self.trash_state(), "removed": removed, "kept": kept}

    @staticmethod
    def listed(value):
        """The entries a page showed, each with its deletion time: {id: time}."""
        if not isinstance(value, list) or not all(
                isinstance(e, dict) and ENTRY_ID.fullmatch(str(e.get("id"))) and isinstance(e.get("deleted"), str)
                for e in value):
            raise Problem(400, "The list of entries is missing. Nothing was removed. Reload the page.")
        return {e["id"]: e["deleted"] for e in value}

    def set_days(self, days, confirmed):
        if type(days) is not int or days not in TRASH_DAYS:
            raise Problem(400, "Unknown period.")
        confirmed = self.listed(confirmed)
        with self.lock:
            now = [e for e in self.trash_state(days)["entries"] if e["due"] and not e["uploaded"]]
            if any(confirmed.get(e["id"]) != e["deleted"] for e in now):
                return {**self.trash_state(), "confirm": now}  # nothing is set or removed yet
            write_json(self.settings, {**read_dict(self.settings), "trash_days": days})
            return self.sweep()

    def empty(self, listed, sign_speak):
        """Removes only what the page listed, and only if it was not restored and deleted again since."""
        listed, removed, kept, left = self.listed(listed), [], [], 0
        if sign_speak not in (None, "delete", "leave"):
            raise Problem(400, "Unknown choice. Nothing was removed.")
        with self.lock:
            if self.busy:
                raise Problem(409, "The trash is already being emptied. Wait for it to finish.")
            chosen = [e for e in self.trash_state()["entries"] if listed.get(e["id"]) == e["deleted"]]
            self.busy.update(e["id"] for e in chosen)
        try:
            for entry in chosen:
                asked = False
                try:
                    folder = self.check_removable(entry["id"])
                    if entry["uploaded"] and sign_speak is None:
                        raise Problem(409, "A copy is still recorded at Sign-Speak.")
                    if entry["uploaded"] and sign_speak == "delete":
                        try:
                            self.client_factory().delete_upload(folder / "api-state.json")
                        except Exception as error:  # not confirmed for any reason: keep the entry
                            detail = str(error) if isinstance(error, ApiError) else f"({type(error).__name__})"
                            raise Problem(502, f"Sign-Speak did not confirm. {detail}") from None
                        asked = True
                    with self.lock:
                        self.remove_for_good(entry["id"])
                    removed.append(entry["id"])
                    left += entry["uploaded"] and not asked
                except Problem as error:
                    kept.append({"id": entry["id"], "title": entry["title"],
                                 "reason": ("Sign-Speak's copy is deleted. " if asked else "") + str(error)})
        finally:
            with self.lock:
                self.busy.clear()
        return {**self.trash_state(), "removed": removed, "kept": kept, "left_at_sign_speak": left}

    @staticmethod
    def move(source, target):
        if target.exists():
            raise Problem(409, "A folder with that name is already there. Nothing was moved.")
        try:
            signspeak.replace(source, target)
        except OSError:
            raise Problem(409, "The entry was not moved because one of its files is open. "
                               "Close it, then try again.") from None


class Handler(BaseHTTPRequestHandler):
    server_version = "ASLJournal"
    sys_version = ""

    def log_message(self, *args):
        pass  # nothing about entries is logged

    def end_headers(self):
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                         "media-src 'self' blob:; img-src 'self' data:; frame-ancestors 'self'; "
                         "base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def reply(self, value, status=200):
        self.send_bytes(json.dumps(value).encode(), "application/json", status)

    def send_bytes(self, body, kind, status=200):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def guard(self, needs_origin):
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host, origin = self.headers.get("Host"), self.headers.get("Origin")
        if host not in hosts:
            raise Problem(403, "Refused: wrong host.")
        if (origin is None and needs_origin) or (origin is not None and origin != f"http://{host}"):
            raise Problem(403, "Refused: wrong origin.")

    def handle_safely(self, action, needs_origin):
        try:
            self.guard(needs_origin)
            path = urlsplit(self.path).path
            # While locked, everything is refused except the empty page, its settings and the unlock request.
            if not self.server.journal.password.opened(self.session()) and path not in STATIC \
                    and (self.command, path) not in (("GET", "/api/config"), ("POST", "/api/unlock")):
                raise Problem(423, "The journal is locked.")
            action(path)
        except Problem as problem:
            self.reply({"error": str(problem)}, problem.status)
            if self.command == "POST":
                self.finish_refusal()
        except ApiError as error:
            self.reply({"error": str(error)}, 502)
        except (ConnectionError, TimeoutError):
            pass
        except Exception as error:
            self.reply({"error": f"Something went wrong ({type(error).__name__})."}, 500)

    def cookie(self):
        return f"asl_journal_{self.server.server_address[1]}"

    def session(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.cookie():
                return value
        return ""

    def reply_session(self, token):
        """Page scripts cannot read this cookie, and other sites cannot use it."""
        body = b"{}"
        self.send_response(200)
        self.send_header("Set-Cookie", f"{self.cookie()}={token}; Path=/; HttpOnly; SameSite=Strict" + ("" if token else "; Max-Age=0"))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def finish_refusal(self):
        """Closing with unread upload data makes Windows drop the reply, so read it out briefly."""
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(2)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and self.connection.recv(1 << 18):
                pass
        except OSError:
            pass

    def do_GET(self):
        self.handle_safely(self.get, False)

    def do_POST(self):
        self.handle_safely(self.post, True)

    def get(self, path):
        journal = self.server.journal
        if path in STATIC:
            name, kind = STATIC[path]
            self.send_bytes((ROOT / "static" / name).read_bytes(), kind)
        elif path == "/api/config" and not journal.password.opened(self.session()):
            self.reply({"stand_in": journal.stand_in, "build": BUILD, "locked": True})
        elif path == "/api/config":
            key = False
            if not journal.stand_in:
                try:
                    key = bool(signspeak.load_key())
                except ApiError:
                    pass
            self.reply({"stand_in": journal.stand_in, "key": key, "models": MODELS, "max_video": MAX_VIDEO,
                        "build": BUILD, "trash_days": journal.days(),
                        "password": journal.password.on})
        elif path == "/api/entries":
            self.reply(journal.list())
        elif path == "/api/trash":
            self.reply(journal.trash_state())
        elif match := re.fullmatch(r"/api/entries/([^/]+)", path):
            self.reply(journal.view(match[1]))
        elif match := re.fullmatch(r"/export/([0-9a-f]{32})", path):
            self.send_export(match[1])
        elif match := re.fullmatch(r"/video/([^/]+)", path):
            folder = journal.folder(match[1])
            video = read_json(folder / "meta.json")["video"]
            if not video:
                raise Problem(404, "This entry has no video.")
            self.send_video(folder / video)
        else:
            raise Problem(404, "Not found.")

    def send_export(self, token):
        journal = self.server.journal
        name, path = journal.exports.get(token), journal.outbox / token
        if not name or not path.is_file():
            raise Problem(404, "This export is no longer here. Prepare it again.")
        self.send_response(200)
        self.send_header("Content-Type", "application/zip" if name.endswith(".zip") else "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
        self.end_headers()
        with path.open("rb") as source:
            shutil.copyfileobj(source, self.wfile, 1 << 18)
        journal.exports.pop(token, None)  # it was sent completely, so the copy is not kept
        path.unlink(missing_ok=True)

    def send_video(self, path):
        """Supports byte ranges; without them the browser cannot seek."""
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if match and (match[1] or match[2]):
            if match[1]:
                start = int(match[1])
                end = min(int(match[2] or end), end)
            else:
                start = max(size - int(match[2]), 0)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        # Phone .mov files are usually H.264; browsers refuse them as video/quicktime.
        self.send_header("Content-Type", "video/webm" if path.suffix == ".webm" else "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as source:
            source.seek(start)
            left = end - start + 1
            while left > 0 and (chunk := source.read(min(left, 1 << 18))):
                self.wfile.write(chunk)
                left -= len(chunk)

    def length(self, limit):
        value = self.headers.get("Content-Length", "")
        if not value.isdigit() or int(value) == 0:
            raise Problem(400, "Nothing was sent.")
        if int(value) > limit:
            raise Problem(413, "That is too large.")
        return int(value)

    def body(self):
        try:
            value = json.loads(self.rfile.read(self.length(MAX_JSON)))
        except ValueError:
            value = None
        if not isinstance(value, dict):
            raise Problem(400, "The request was not understood.")
        return value

    def post(self, path):
        journal = self.server.journal
        if path == "/api/entries":
            self.reply(journal.view(journal.create(self.rfile, self.length(MAX_VIDEO))), 201)
            return
        if path == "/api/unlock":
            self.reply_session(journal.password.unlock(self.body().get("password")))
            return
        if path == "/api/lock":
            self.body()
            journal.password.lock_now()
            journal.clear_exports()
            self.reply_session("")
            return
        if path == "/api/password":
            body = self.body()
            if body.get("remove") is True:
                journal.password.remove(body.get("current"))
                self.reply_session("")
            else:
                self.reply_session(journal.password.set(body.get("new"), body.get("current")))
            return
        if path == "/api/export/text":
            self.reply(journal.text_entries(self.body().get("ids")))
            return
        if path == "/api/export/size":
            self.reply(journal.export_size(self.body().get("ids")))
            return
        if path == "/api/export":
            body = self.body()
            self.reply(journal.export(body.get("ids"), body.get("kind")))
            return
        if path == "/api/trash/sweep":
            self.body()
            self.reply(journal.sweep())
            return
        if path == "/api/trash/days":
            body = self.body()
            self.reply(journal.set_days(body.get("days"), body.get("confirmed")))
            return
        if path == "/api/trash/empty":
            body = self.body()
            self.reply(journal.empty(body.get("listed"), body.get("sign_speak")))
            return
        if path == "/api/written-entries":
            self.body()
            self.reply(journal.view(journal.create_written()), 201)
            return
        if match := re.fullmatch(r"/api/entries/([^/]+)/video", path):
            self.reply(journal.add_video(match[1], self.rfile, self.length(MAX_VIDEO)))
            return
        match = re.fullmatch(r"/api/entries/([^/]+)/(save|translate|delete|restore|date|tags)", path)
        if not match:
            raise Problem(404, "Not found.")
        entry_id, action = match.groups()
        body = self.body()
        if action == "save":
            if not isinstance(body.get("title"), str) or not isinstance(body.get("text"), str):
                raise Problem(400, "The title or journal entry is missing.")
            # A tab left open from before autosave cannot say which version it started from.
            if not isinstance(body.get("parents"), list) or not REV.fullmatch(str(body.get("rev"))):
                raise Problem(409, "This page is out of date. Nothing was saved. Copy your text, then reload the page.")
            self.reply(journal.save(entry_id, body["title"], body["text"], body["parents"], body["rev"],
                                    **{k: body[k] for k in ("base", "added") if k in body}))
            return
        elif action == "translate":
            # A tab left open from the other mode must never start a translation.
            if body.get("stand_in") is not journal.stand_in:
                raise Problem(409, "This page is out of date. Nothing was sent. Save your text, then reload the page.")
            if not journal.stand_in and body.get("consent") is not True:
                raise Problem(400, "Nothing was sent: the page did not confirm that you agree. Reload the page.")
            journal.translate(entry_id, body.get("model"), body.get("check") is True, body.get("seen", 0))
        elif action == "tags":
            self.reply(journal.tag(entry_id, body.get("add"), body.get("remove")))
            return
        elif action == "date":
            self.reply(journal.set_date(entry_id, body.get("date")))
            return
        elif action == "delete":
            self.reply(journal.delete(entry_id, body.get("at_sign_speak") is True))
            return
        else:
            journal.restore(entry_id)
        self.reply(journal.view(entry_id))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let two servers share a port

    def __init__(self, port, journal):
        super().__init__(("127.0.0.1", port), Handler)
        self.journal = journal


def main():
    parser = argparse.ArgumentParser(description="ASL Journal")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--stand-in", action="store_true",
                        help="practice mode with made-up replies; no key and no network")
    args = parser.parse_args()
    if args.stand_in:
        journal = Journal(ROOT / "data" / "stand-in", StandInClient, stand_in=True)
    else:
        journal = Journal(ROOT / "data", signspeak.Client)
    try:
        server = Server(args.port, journal)
    except OSError:
        sys.exit(f"Port {args.port} is in use. Try --port {args.port + 1}.")
    try:
        journal.clear_exports()
        gone = len(journal.sweep()["removed"])
        if gone:
            print(f"Removed {gone} old {'entry' if gone == 1 else 'entries'} from the trash, as set in Deleted entries.")
    except Exception as error:  # the journal must still open
        print(f"The trash could not be checked ({type(error).__name__}).")
    print(f"ASL Journal ({'STAND-IN' if args.stand_in else 'live'}): http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
