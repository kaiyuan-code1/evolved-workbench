"""Fixed local installation identity and purpose-bound Ed25519 evidence."""

import base64
import binascii
from pathlib import Path
import re
import sqlite3
import time

from .store import Rejected, canonical, digest, ensure, shape, sha256
from .wire import decode_json


HOST_OBSERVATION = "workbench.host-observation.v1"
HOST_OPERATION = "workbench.host-operation.v1"
BRIDGE = "workbench.bridge-attestation.v1"
RELEASE = "workbench.release-grant.v1"
ANCHOR_NAME = "workbench-installation.json"


def identity(path):
    item = Path(path).stat()
    ensure(item.st_ino != 0, "file identity is unavailable", "scope")
    return [item.st_dev, item.st_ino]


def _fixed_file(value):
    path = Path(value)
    ensure(path.is_absolute() and path.resolve(strict=True) == path and path.is_file()
           and not path.is_symlink() and not getattr(path.lstat(), "st_file_attributes", 0) & 1024,
           "installation file is not a canonical regular file", "scope")
    return path


def _read(path, limit):
    before = identity(path)
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    ensure(before == identity(path) and len(raw) <= limit, "installation file changed or exceeded its bound", "scope")
    return raw


def _installation(store):
    anchor_path = _fixed_file(Path(__file__).resolve().parent.parent / ANCHOR_NAME)
    anchor_raw = _read(anchor_path, 64 * 1024)
    anchor = decode_json(anchor_raw)
    shape(anchor, ("schema", "installation", "store", "store_identity", "profile", "profile_sha256"))
    database = _fixed_file(anchor["store"])
    profile_file = _fixed_file(anchor["profile"])
    ensure(anchor["schema"] == 1 and isinstance(anchor["installation"], str) and anchor["installation"]
           and profile_file.parent == anchor_path.parent and database == store.directory / "workbench.sqlite3"
           and identity(database) == anchor["store_identity"], "installation anchor differs from the Store", "scope")
    profile_raw = _read(profile_file, 512 * 1024)
    profile_sha256 = sha256(anchor["profile_sha256"])
    ensure(digest(profile_raw) == profile_sha256, "installation profile digest differs", "scope")
    profile = decode_json(profile_raw)
    shape(profile, ("schema", "installation", "keys"), ("root_bindings", "enrollments", "sample_source", "scopes", "shared_publishers"))
    ensure(profile["schema"] == 1 and profile["installation"] == anchor["installation"]
           and isinstance(profile["keys"], dict), "installation profile has the wrong identity", "scope")
    pin = {"schema": 1, "installation": anchor["installation"], "anchor_file": str(anchor_path),
           "anchor_sha256": digest(anchor_raw), "profile_sha256": profile_sha256, "store_file": str(database),
           "store_identity": anchor["store_identity"]}
    return pin, {**profile, "profile_sha256": profile_sha256}


def pin_installation(store):
    """One-time owner maintenance operation, outside CLI/MCP dispatch."""
    pin, _ = _installation(store)
    with store.transaction(write=True):
        store.db.execute("CREATE TABLE IF NOT EXISTS trusted_installation "
                         "(slot INTEGER PRIMARY KEY CHECK(slot=1), pin TEXT NOT NULL)")
        row = store.db.execute("SELECT pin FROM trusted_installation WHERE slot=1").fetchone()
        if row is None:
            store.db.execute("INSERT INTO trusted_installation(slot,pin) VALUES(1,?)", (canonical(pin),))
        else:
            ensure(row["pin"] == canonical(pin), "this Store already has a different installation pin", "scope")
    return pin


def load(store, *, optional=False):
    try:
        pin, profile = _installation(store)
        rows = store.db.execute("SELECT pin FROM trusted_installation WHERE slot=1").fetchall()
        ensure(len(rows) == 1 and rows[0]["pin"] == canonical(pin), "Store installation pin differs", "scope")
        return profile
    except (OSError, ValueError, TypeError, sqlite3.Error) as error:
        if optional:
            return None
        raise Rejected("no_trusted_profile", "the current Store has no matching trusted installation") from error


def _unpad(value, limit, size=None):
    ensure(isinstance(value, str) and 0 < len(value) <= (limit * 4 + 2) // 3
           and re.fullmatch(r"[A-Za-z0-9_-]+", value), "invalid signed byte encoding", "untrusted")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except binascii.Error as error:
        raise Rejected("untrusted", "invalid signed byte encoding") from error
    ensure(len(raw) <= limit and (size is None or size == len(raw))
           and base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") == value,
           "invalid signed byte length or noncanonical encoding", "untrusted")
    return raw


def verify(profile, envelope, domain, project, spec, run, *, body=None, host_id=None):
    shape(envelope, ("key_id", "packet", "signature"))
    key_id = envelope["key_id"]
    policy = profile["keys"].get(key_id) if isinstance(key_id, str) else None
    ensure(isinstance(policy, dict) and not policy.get("revoked") and domain in policy.get("purposes", ())
           and any(scope.get("project") == project and scope.get("spec") == spec
                   and ("runs" not in scope or run in scope["runs"])
                   and (host_id is None or host_id in scope.get("hosts", ()))
                   for scope in policy.get("scopes", ())), "signer is outside the authorized purpose or scope", "untrusted")
    moment = time.time()
    ensure(policy.get("valid_from", 0) <= moment < policy.get("valid_until", 2**63),
           "signing authority is outside its valid time", "untrusted")
    raw = _unpad(envelope["packet"], 1024 * 1024)
    packet = decode_json(raw)
    shape(packet, ("schema", "domain", "profile_sha256", "installation", "project", "spec", "run", "body"))
    ensure(type(packet["schema"]) is int and packet["schema"] == 1 and packet["domain"] == domain
           and packet["profile_sha256"] == profile["profile_sha256"]
           and packet["installation"] == profile["installation"] and packet["project"] == project
           and packet["spec"] == spec and packet["run"] == run,
           "signed message has the wrong purpose, installation or scope", "untrusted")
    if body is not None:
        ensure(canonical(packet["body"]) == canonical(body), "signed value differs from the request", "untrusted")
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as error:
        raise Rejected("no_trusted_profile", "Ed25519 support is unavailable in the installed runtime") from error
    try:
        public = Ed25519PublicKey.from_public_bytes(_unpad(policy["public_key"], 32, 32))
        public.verify(_unpad(envelope["signature"], 64, 64), domain.encode("ascii") + b"\0" + raw)
    except InvalidSignature as error:
        raise Rejected("untrusted", "signature does not match the original signed bytes") from error
    return packet["body"], {"key_id": key_id, "packet_sha256": digest(raw), "actor": policy.get("actor"),
                            "profile_sha256": profile["profile_sha256"]}
