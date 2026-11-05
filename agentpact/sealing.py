"""Local HMAC receipts. Protects against artifact-only edits, not host compromise."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets

from .core import ROOT, atomic_json, read_json
from .contracts import canonical
from swe_agent.tools import _is_link_or_reparse

KEY_PATH = ROOT / ".agentpact" / "evidence.key"
ARTIFACTS = ("manifest.json", "original.json", "report.json", "trace.jsonl", "patch.diff", "contract.json", "recheck.json")


def key(create=False):
    path = KEY_PATH
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(secrets.token_bytes(32))
    if _is_link_or_reparse(path):
        raise ValueError("Signing key must not be a link")
    value = path.read_bytes()
    if len(value) != 32:
        raise ValueError("Invalid signing key")
    return value


def hashes(folder):
    result = {}
    for name in ARTIFACTS:
        path = folder / name
        if _is_link_or_reparse(path) or path.stat().st_size > 16_000_000:
            raise ValueError("Unsafe evidence file")
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def seal(folder):
    value = key(create=True)
    payload = {"version": 1, "algorithm": "HMAC-SHA256",
               "key_id": hashlib.sha256(value).hexdigest()[:16], "files": hashes(folder)}
    receipt = {**payload, "mac": hmac.new(value, canonical(payload).encode(), hashlib.sha256).hexdigest()}
    atomic_json(folder / "receipt.json", receipt)
    return receipt


def verify(folder):
    try:
        receipt = read_json(folder / "receipt.json")
        if not isinstance(receipt, dict) or set(receipt) != {"version", "algorithm", "key_id", "files", "mac"}:
            raise ValueError("Invalid receipt schema")
        value = key()
        payload = {k: v for k, v in receipt.items() if k != "mac"}
        expected = hmac.new(value, canonical(payload).encode(), hashlib.sha256).hexdigest()
        ok = receipt["version"] == 1 and receipt["algorithm"] == "HMAC-SHA256" and receipt["files"] == hashes(folder)
        ok = ok and receipt["key_id"] == hashlib.sha256(value).hexdigest()[:16] and isinstance(receipt["mac"], str)
        ok = ok and hmac.compare_digest(receipt["mac"], expected)
        return {"ok": bool(ok), "reason": "local_receipt_valid" if ok else "receipt_mismatch"}
    except (OSError, ValueError, TypeError, KeyError):
        return {"ok": False, "reason": "receipt_or_trust_key_missing_or_invalid"}


def sign_document(document):
    value = key(create=True)
    payload = {k: v for k,v in document.items() if k != "signature"}
    return {**payload, "signature": {"key_id": hashlib.sha256(value).hexdigest()[:16],
            "mac": hmac.new(value, canonical(payload).encode(), hashlib.sha256).hexdigest()}}


def verify_document(document):
    try:
        key(create=False)
        expected = sign_document(document)["signature"]
        received = document["signature"]
        return received["key_id"] == expected["key_id"] and hmac.compare_digest(received["mac"], expected["mac"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
