"""Scoped, immutable artifacts and events on a local SQLite journal."""

import base64
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import secrets
import sqlite3
from zlib import crc32

from . import gitops


LIMIT = 2 * 1024 * 1024
IMAGE_PIXELS_LIMIT = 40_000_000
PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    ordinal INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    repo TEXT NOT NULL UNIQUE, git TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS artifacts (
    project TEXT NOT NULL, sha256 TEXT NOT NULL, bytes BLOB NOT NULL,
    PRIMARY KEY (project, sha256)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, spec TEXT NOT NULL,
    kind TEXT NOT NULL, request_id TEXT NOT NULL, version TEXT NOT NULL,
    data TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_scope ON events(project, spec, id);
CREATE TABLE IF NOT EXISTS requests (
    project TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    payload TEXT NOT NULL, recorded_at TEXT NOT NULL, context TEXT,
    launched INTEGER NOT NULL DEFAULT 0, result TEXT, completed_at TEXT,
    PRIMARY KEY (project, request_id)
);
CREATE TABLE IF NOT EXISTS journal_meta (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), legacy_floor INTEGER NOT NULL, cursor_key BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS journal (
    seq INTEGER PRIMARY KEY, commit_cut INTEGER NOT NULL,
    project TEXT NOT NULL, spec TEXT, request_id TEXT NOT NULL,
    phase TEXT NOT NULL, event_id INTEGER UNIQUE, data TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS journal_scope ON journal(project, spec, seq);
CREATE TABLE IF NOT EXISTS request_scopes (
    project TEXT NOT NULL, request_id TEXT NOT NULL, spec TEXT, data TEXT,
    PRIMARY KEY(project, request_id)
);
"""


class Rejected(ValueError):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.data = data


def ensure(condition, message, code="invalid"):
    if not condition:
        raise Rejected(code, message)


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def raster_extension(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and complete_png(raw):
        image_format, extension = "PNG", "png"
    elif raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"):
        image_format, extension = "JPEG", "jpg"
    else:
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(BytesIO(raw), formats=[image_format]) as image:
            if image.width * image.height > IMAGE_PIXELS_LIMIT or getattr(image, "is_animated", False):
                return None
            image.load()
    except (Image.DecompressionBombError, OSError, OverflowError, SyntaxError, ValueError, Warning):
        return None
    return extension


def complete_png(raw):
    if len(raw) < 33 or raw[8:16] != b"\x00\x00\x00\rIHDR":
        return False
    width = int.from_bytes(raw[16:20], "big")
    height = int.from_bytes(raw[20:24], "big")
    depth, color, compression, filtering, interlace = raw[24:29]
    if (not 0 < width * height <= IMAGE_PIXELS_LIMIT or depth not in PNG_DEPTHS.get(color, ())
            or compression != 0 or filtering != 0 or interlace not in (0, 1)):
        return False
    offset = 8
    has_data = False
    while offset + 12 <= len(raw):
        size = int.from_bytes(raw[offset:offset + 4], "big")
        kind = raw[offset + 4:offset + 8]
        end = offset + 8 + size
        if end + 4 > len(raw) or crc32(raw[offset + 4:end]) != int.from_bytes(raw[end:end + 4], "big"):
            return False
        offset = end + 4
        if kind == b"IDAT" and size:
            has_data = True
        if kind == b"IEND":
            return has_data and size == 0 and offset == len(raw)
    return False


def now():
    return datetime.now(timezone.utc).isoformat()


def shape(data, required, optional=()):
    ensure(isinstance(data, dict), "object required")
    required, allowed = set(required), set(required) | set(optional)
    ensure(required <= data.keys() <= allowed,
           f"invalid fields; missing {sorted(required - data.keys())}, extra {sorted(data.keys() - allowed)}")
    return data


def key(value, label="identifier"):
    ensure(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value)
           and value not in (".", ".."), f"invalid {label}")
    return value


def text(value, label="text"):
    ensure(isinstance(value, str) and bool(value.strip()) and len(value) <= 16384,
           f"{label} must be nonempty text")
    return value.strip()


def choices(value, options, label):
    ensure(isinstance(value, str) and value in options, f"invalid {label}")
    return value


def unique(values, label, validator=key, empty=False):
    ensure(isinstance(values, list) and len(values) <= 256 and (empty or values), f"invalid {label} list")
    result = [validator(item, label) for item in values]
    ensure(len(set(result)) == len(result), f"duplicate {label}")
    return result


def relative(value):
    ensure(isinstance(value, str) and value and "\\" not in value and ":" not in value,
           "canonical project-relative path required", "scope")
    path = PurePosixPath(value)
    ensure(not path.is_absolute() and path.parts and path.as_posix() == value
           and all(part.casefold() not in (".", "..", ".git") for part in path.parts),
           "path is outside the project file scope", "scope")
    return value


def sha256(value):
    ensure(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), "SHA-256 required")
    return value


def event_id(value):
    ensure(type(value) is int and 0 < value <= 2**63 - 1, "positive event ID required", "reference")
    return value


class Store:
    def __init__(self, directory, write=False):
        self.directory = Path(directory).resolve()
        path = self.directory / "workbench.sqlite3"
        if write:
            self.directory.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, timeout=15, isolation_level=None)
            self.db.executescript(SCHEMA)
        else:
            self.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.capture_identities = None
        self._leases = None
        self._first_seq = None
        self._last_seq = None
        if write:
            with self.transaction(write=True):
                if self.db.execute("SELECT 1 FROM journal_meta").fetchone() is None:
                    floor = self.db.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
                    self.db.execute("INSERT INTO journal_meta VALUES(1,?,?)", (floor, secrets.token_bytes(32)))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    @contextmanager
    def transaction(self, write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        self.capture_identities = None
        with ExitStack() as leases:
            self._leases = leases
            try:
                yield
                if self.capture_identities is not None:
                    ensure(self.capture_identities == self.git_identities(),
                           "Git repository layout changed during artifact capture", "scope")
                if self._first_seq is not None:
                    self.db.execute("UPDATE journal SET commit_cut=? WHERE seq>=?",
                                    (self._last_seq, self._first_seq))
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
            finally:
                self.capture_identities = None
                self._leases = None
                self._first_seq = None
                self._last_seq = None

    def hold(self, context):
        """Retain a dependency lease through commit or rollback."""
        ensure(self._leases is not None, "a dependency lease requires a transaction")
        return self._leases.enter_context(context)

    def _table_exists(self, name):
        return self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None

    def _journal_meta(self):
        if self._table_exists("journal_meta"):
            return self.db.execute("SELECT legacy_floor,cursor_key FROM journal_meta WHERE singleton=1").fetchone()
        return None

    def cursor_key(self):
        meta = self._journal_meta()
        return meta["cursor_key"] if meta else None

    def journal_cut(self):
        meta = self._journal_meta()
        if meta:
            return self.db.execute("SELECT COALESCE(MAX(seq),?) FROM journal", (meta["legacy_floor"],)).fetchone()[0]
        return self.db.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]

    def legacy_history(self, project, spec, cut=None):
        meta = self._journal_meta()
        if meta is None:
            return True
        # Old request rows survive migration. Their current state is not a historic fact.
        if cut is not None and cut <= meta["legacy_floor"]:
            return True
        return self.db.execute(
            "SELECT 1 FROM requests r WHERE r.project=? AND json_extract(r.payload,'$.spec')=?"
            " AND NOT EXISTS (SELECT 1 FROM journal j WHERE j.project=r.project"
            " AND j.request_id=r.request_id AND j.phase='reserve') LIMIT 1", (project, spec),
        ).fetchone() is not None

    def journal(self, project, spec, rid, phase, data, event=None, recorded_at=None):
        ensure(self._leases is not None, "journal entries require a transaction")
        seq = self.journal_cut() + 1 if self._last_seq is None else self._last_seq + 1
        self.db.execute("INSERT INTO journal VALUES(?,?,?,?,?,?,?,?,?)",
                        (seq, seq, project, spec, rid, phase, event, canonical(data), recorded_at or now()))
        if self._first_seq is None:
            self._first_seq = seq
        self._last_seq = seq
        return seq

    def event_cut(self, project, spec, event):
        row = self.event(project, spec, event)
        if self._journal_meta():
            record = self.db.execute("SELECT commit_cut FROM journal WHERE event_id=?", (row["id"],)).fetchone()
            if record:
                return record["commit_cut"]
        return row["id"]

    def events_at(self, project, spec, cut):
        query = "SELECT e.* FROM events e WHERE e.project=?"
        params = [project]
        if spec is not None:
            query += " AND e.spec=?"
            params.append(spec)
        if self._journal_meta():
            query += (" AND COALESCE((SELECT j.commit_cut FROM journal j WHERE j.event_id=e.id), e.id)<=?")
        else:
            query += " AND e.id<=?"
        return [self.event_value(row) for row in self.db.execute(query + " ORDER BY e.id", (*params, cut))]

    def journal_rows(self, project, spec, cut):
        if not self._journal_meta():
            return []
        query = "SELECT * FROM journal WHERE project=? AND commit_cut<=?"
        params = [project, cut]
        if spec is not None:
            query += " AND spec=?"
            params.append(spec)
        rows = self.db.execute(query + " ORDER BY seq", params)
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def pending_at(self, project, spec, cut):
        pending = {}
        for row in self.journal_rows(project, spec, cut):
            phase, rid = row["phase"], row["request_id"]
            if phase == "reserve":
                intent = row["data"]
                scope = intent.pop("effect_scope", None)
                pending[rid] = {"request_id": rid, "request": intent, "effect_scope": scope, "claimed": False,
                                "launched": False, "recorded_at": row["recorded_at"], "state": "unknown"}
            elif rid in pending:
                if phase == "finish":
                    del pending[rid]
                elif phase in {"claim", "launch"}:
                    pending[rid]["claimed" if phase == "claim" else "launched"] = True
                    if "effect_scope" in row["data"]:
                        pending[rid]["effect_scope"] = row["data"].pop("effect_scope")
                    pending[rid]["request"]["data"].update(row["data"])
        return list(pending.values())

    def put_request_scope(self, project, rid, spec, scope):
        self.db.execute("INSERT INTO request_scopes VALUES(?,?,?,?)"
                        " ON CONFLICT(project,request_id) DO UPDATE SET spec=excluded.spec,data=excluded.data",
                        (project, rid, spec, canonical(scope) if scope is not None else None))

    def request_scope(self, project, rid):
        if self._table_exists("request_scopes"):
            row = self.db.execute("SELECT data FROM request_scopes WHERE project=? AND request_id=?", (project, rid)).fetchone()
            return json.loads(row["data"]) if row and row["data"] is not None else None
        return None

    def projects(self):
        return [self.project_value(row) for row in self.db.execute("SELECT * FROM projects ORDER BY ordinal")]

    @staticmethod
    def project_value(row):
        return {**dict(row), "code": f"P{row['ordinal']:02d}"}

    def project(self, project):
        row = self.db.execute("SELECT * FROM projects WHERE id=?", (project,)).fetchone()
        ensure(row is not None, f"unknown project {project}", "scope")
        return self.project_value(row)

    def git_identities(self):
        identities = {}
        for owner in self.projects():
            repo = Path(owner["repo"])
            try:
                values = gitops.git(repo, "rev-parse", "--path-format=absolute",
                                    "--show-toplevel", "--git-common-dir", "--git-dir").splitlines()
                ensure(len(values) == 3, "incomplete Git identity", "scope")
                root, common, private = (Path(value).resolve(strict=True) for value in values)
                ensure(root == repo, "registered Git worktree root changed", "scope")
            except (OSError, ValueError) as error:
                raise Rejected("scope", f"cannot verify Git directories for {owner['id']}: {error}") from error
            identities[owner["id"]] = (Path(owner["git"]), common, private)
        return identities

    def freeze(self, project, ref):
        shape(ref, ("project", "path", "sha256"))
        ensure(ref["project"] == project["id"], "artifact belongs to a different project", "scope")
        path = relative(ref["path"])
        expected = sha256(ref["sha256"])
        root = Path(project["repo"])
        file = (root / path).resolve(strict=True)
        ensure(file.is_relative_to(root) and file.is_file()
               and ".git" not in [part.casefold() for part in file.relative_to(root).parts],
               f"artifact is outside the project file scope: {path}", "scope")
        if self.capture_identities is None:
            self.capture_identities = self.git_identities()
        identity = self.capture_identities.get(project["id"])
        ensure(identity and identity[0] == identity[1], "registered Git administrative directory changed", "scope")
        ensure(not any(file.is_relative_to(directory) for directories in self.capture_identities.values()
                       for directory in directories),
               f"artifact is inside Git administrative storage: {path}", "scope")
        with file.open("rb") as source:
            raw = source.read(LIMIT + 1)
        ensure(len(raw) <= LIMIT and digest(raw) == expected, f"artifact too large or changed: {path}", "artifact")
        self.put_blob(project["id"], raw)
        return dict(ref)

    def put_blob(self, project, raw):
        ensure(len(raw) <= LIMIT, "artifact exceeds 2 MiB", "artifact")
        sha = digest(raw)
        self.db.execute("INSERT OR IGNORE INTO artifacts VALUES (?, ?, ?)", (project, sha, raw))
        return sha

    def blob(self, project, sha):
        row = self.db.execute("SELECT bytes FROM artifacts WHERE project=? AND sha256=?",
                              (project, sha256(sha))).fetchone()
        ensure(row is not None, "artifact not found for this project", "reference")
        return row["bytes"]

    def artifact(self, project, sha):
        raw = self.blob(project, sha)
        return {"project": project, "sha256": sha, "encoding": "base64",
                "content": base64.b64encode(raw).decode("ascii")}

    @staticmethod
    def event_value(row):
        return {**dict(row), "data": json.loads(row["data"])}

    def events(self, project, spec=None):
        sql = "SELECT * FROM events WHERE project=?"
        params = (project,)
        if spec is not None:
            sql += " AND spec=?"
            params += (spec,)
        return [self.event_value(row) for row in self.db.execute(sql + " ORDER BY id", params)]

    def event(self, project, spec, ref):
        row = self.db.execute("SELECT * FROM events WHERE project=? AND spec=? AND id=?",
                              (project, spec, event_id(ref))).fetchone()
        ensure(row is not None, f"event {ref} does not belong to this project and spec", "reference")
        return self.event_value(row)

    def requests(self, project):
        rows = self.db.execute("SELECT request_id, payload, recorded_at, completed_at, result "
                               "FROM requests WHERE project=? ORDER BY recorded_at, request_id", (project,))
        return [{**dict(row), "payload": json.loads(row["payload"]),
                 "result": json.loads(row["result"]) if row["result"] is not None else None}
                for row in rows]

    def append(self, project, spec, kind, request_id, data):
        if not self.db.in_transaction:
            with self.transaction(write=True):
                return self.append(project, spec, kind, request_id, data)
        version = digest(canonical([project, spec, kind, request_id, data]).encode("utf-8"))
        cursor = self.db.execute("INSERT INTO events(project,spec,kind,request_id,version,data,recorded_at)"
                                 " VALUES (?,?,?,?,?,?,?)",
                                 (project, spec, kind, request_id, version, canonical(data), now()))
        row = self.event(project, spec, cursor.lastrowid)
        self.journal(project, spec, request_id, "event", {}, row["id"], row["recorded_at"])
        return row

    def request(self, project, rid):
        return self.db.execute("SELECT * FROM requests WHERE project=? AND request_id=?", (project, rid)).fetchone()
