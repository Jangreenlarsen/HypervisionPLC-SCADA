"""Engangsnøgler til testene af signerede pakker (SIK-4). Nøglen laves pr. testproces og findes kun i hukommelsen og i tmp-mapper —
aldrig udgiverens rigtige nøgle."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.services import signing

KEY = Ed25519PrivateKey.generate()
OTHER = Ed25519PrivateKey.generate()          # "forkert nøgle": kendes ikke af serveren
KEY_NAME = "test-udgiver.pem"


def public_pem(key: Ed25519PrivateKey = KEY) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def private_pem(key: Ed25519PrivateKey = KEY) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def install_key(keys_dir: Path, key: Ed25519PrivateKey = KEY, name: str = KEY_NAME) -> Path:
    keys_dir.mkdir(parents=True, exist_ok=True)
    (keys_dir / name).write_bytes(public_pem(key))
    return keys_dir


def sign(message: bytes, key: Ed25519PrivateKey = KEY) -> str:
    return base64.b64encode(key.sign(message)).decode("ascii")


def ota_signature(pkg: bytes | Path, key: Ed25519PrivateKey = KEY, *, kind: str = "ota") -> str:
    """Signaturen (base64, som i <pakke>.sig) for en OTA-pakke — version og build læses fra pakkens version.json."""
    data = pkg.read_bytes() if isinstance(pkg, Path) else pkg
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        member = tar.extractfile("scada/version.json")
        assert member is not None
        meta = json.loads(member.read())
    sha = hashlib.sha256(data).hexdigest()
    msg = signing.ota_message(meta["version"], meta["build"], sha)
    if kind != "ota":
        msg = msg.replace(b"kind=ota", f"kind={kind}".encode())
    return sign(msg, key)


def llm_signature(pkg: bytes, key: Ed25519PrivateKey = KEY) -> str:
    with tarfile.open(fileobj=io.BytesIO(pkg), mode="r:") as tar:
        member = tar.extractfile("scada-llm/manifest.json")
        assert member is not None
        m = json.loads(member.read())
    return sign(signing.llm_message(m["arch"], m["model"]["id"], m["llama_build"], hashlib.sha256(pkg).hexdigest()), key)
