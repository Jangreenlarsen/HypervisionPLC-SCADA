"""Signerede pakker (SIK-4, lag 3): udgiverens ed25519-signatur på OTA- og LLM-pakker.

Signaturen dækker en lille tekst (ikke selve pakken, der kan fylde flere GB) med domæne, slags, pakkens kanoniske navn og
SHA256 — se `ota_message`/`llm_message` og docs/UDGIVELSESPROCES.md. Den ligger base64-kodet i `<pakke>.sig`.

Den RIGTIGE kontrol sker i root-hjælperne (deploy/apply-update.sh og deploy/apply-llm.sh) med `openssl pkeyutl -verify`, før noget
fra pakken pakkes ud eller køres. Kontrollen her er en forhåndskontrol i tjenesten og i scada-tool, så en usigneret eller forkert
signeret pakke afvises straks med en klar besked — den kan aldrig gøre en pakke godkendt.

Nøglerne: `/etc/hypervisionplc-scada/keys/*.pem` (root-ejet, læsbar for alle; installeres af install.sh fra deploy/keys/).
Nødudgangen `scada-tool update allow-unsigned FIL.tar` skriver en root-ejet markør (0600) med udløb og pakkens SHA256 i
opdateringshjælperens mappe, og en læsbar kopi (`allow-unsigned.info`) til tjenesten.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ServiceError

log = logging.getLogger(__name__)

DOMAIN = "HVSCADA-SIG-1"
DEFAULT_KEYS_DIR = Path("/etc/hypervisionplc-scada/keys")
KEY_NAME = re.compile(r"^[A-Za-z0-9._-]+\.pem\Z")
_SIG_TEXT = re.compile(r"^[A-Za-z0-9+/=]{1,1024}\Z")
MAX_SIG_BYTES = 1024
MAX_KEY_BYTES = 4096
ALLOW_UNSIGNED = "allow-unsigned"         # markøren i opdateringshjælperens root-ejede mappe (root:root 0600, "<udløb> <sha256>")
ALLOW_UNSIGNED_INFO = "allow-unsigned.info"   # offentlig kopi (0640, gruppen scada) — kun til visning og forhåndskontrol
_ALLOW_TEXT = re.compile(r"^([0-9]{1,12}) ([0-9a-f]{64})\Z")
ALLOW_UNSIGNED_S = 3600                   # gælder højst 1 time (og én opdatering — hjælperen sletter den)
NOT_SIGNED = "Pakken er ikke signeret af udgiveren"


def ota_message(version: str, build: str, sha256: str) -> bytes:
    """Den signerede tekst for en OTA-pakke. Navnet afledes af version og build — aldrig et frit felt."""
    return (f"{DOMAIN}\nkind=ota\nname=scada-{version}-b{build}.tar\nsha256={sha256}\n"
            f"version={version}\nbuild={build}\n").encode("ascii")


def llm_message(arch: str, model_id: str, llama_build: str, sha256: str) -> bytes:
    """Den signerede tekst for en LLM-pakke: kanonisk navn (som deploy/make-llm-package.sh), SHA256 af hele pakken, model og llama-build."""
    return (f"{DOMAIN}\nkind=llm\nname=scada-llm-{arch}-{model_id}-{llama_build}.tar\nsha256={sha256}\n"
            f"model={model_id}\nllama_build={llama_build}\n").encode("ascii")


def parse_signature(raw: bytes | str) -> bytes:
    """Indholdet af en `.sig`-fil (base64, højst 1 KB) → de 64 bytes. Kaster ServiceError(400) med en klar besked."""
    if isinstance(raw, bytes):
        if len(raw) > MAX_SIG_BYTES + 16:
            raise ServiceError(400, "Signaturfilen (.sig) er for stor — vælg den .sig-fil, der hører til pakken")
        try:
            raw = raw.decode("ascii")
        except UnicodeDecodeError:
            raise ServiceError(400, "Signaturfilen (.sig) er ugyldig (ikke base64)") from None
    text = raw.strip().replace(" ", "+")      # (et ukodet '+' i en adresse bliver til mellemrum; base64 har aldrig mellemrum)
    if not _SIG_TEXT.match(text):
        raise ServiceError(400, "Signaturfilen (.sig) er ugyldig (ikke base64, eller for stor)")
    try:
        sig = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ServiceError(400, "Signaturfilen (.sig) er ugyldig (ikke base64)") from None
    if len(sig) != 64:
        raise ServiceError(400, "Signaturfilen (.sig) er ikke en ed25519-signatur")
    return sig


def encode_signature(sig: bytes) -> str:
    return base64.b64encode(sig).decode("ascii")


@dataclass(frozen=True)
class Key:
    name: str
    fingerprint: str
    key: Any        # Ed25519PublicKey


def fingerprint_der(der: bytes) -> str:
    """Kort fingeraftryk: de første 16 hex-tegn af SHA256 over nøglens DER (samme som
    `openssl pkey -pubin -in K.pem -outform DER | sha256sum | cut -c1-16`)."""
    return hashlib.sha256(der).hexdigest()[:16]


def read_keys(keys_dir: Path) -> tuple[list[Key], list[str]]:
    """(gyldige nøgler, beskrivelse af filer der springes over). Kun `*.pem` med et sikkert navn, almindelige filer (ingen symlinks)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    keys: list[Key] = []
    skipped: list[str] = []
    try:
        names = sorted(os.listdir(keys_dir))
    except OSError:
        return [], []
    for name in names:
        if not name.endswith(".pem"):
            continue
        if not KEY_NAME.match(name):
            skipped.append(f"{name[:60]}: ugyldigt filnavn")
            continue
        path = keys_dir / name
        try:
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                skipped.append(f"{name}: ikke en almindelig fil (symlink?)")
                continue
            if st.st_size > MAX_KEY_BYTES:
                skipped.append(f"{name}: for stor til at være en offentlig nøgle")
                continue
            data = path.read_bytes()
            pub = serialization.load_pem_public_key(data)
        except (OSError, ValueError, TypeError) as exc:
            skipped.append(f"{name}: kan ikke læses ({type(exc).__name__})")
            continue
        if not isinstance(pub, Ed25519PublicKey):
            skipped.append(f"{name}: ikke en ed25519-nøgle")
            continue
        der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        keys.append(Key(name, fingerprint_der(der), pub))
    return keys, skipped


def verify(message: bytes, signature: bytes, keys: list[Key]) -> Key | None:
    """Den nøgle, signaturen passer med (én er nok), ellers None."""
    from cryptography.exceptions import InvalidSignature

    for k in keys:
        try:
            k.key.verify(signature, message)
            return k
        except InvalidSignature:
            continue
    return None


def allow_unsigned(state_dir: Path, now: float | None = None) -> tuple[int, str] | None:
    """(udløb, sha256), hvis root har tilladt én bestemt usigneret pakke (`scada-tool update allow-unsigned FIL.tar`), og tilladelsen
    ikke er udløbet. Læses af den offentlige kopi `allow-unsigned.info` (tjenesten kan ikke læse den root-ejede 0600-markør) — kun til
    visning og forhåndskontrol; root-hjælperen godkender selv ud fra markøren."""
    path = state_dir / ALLOW_UNSIGNED_INFO
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 128:
            return None
        m = _ALLOW_TEXT.match(path.read_text(encoding="ascii").strip())
    except (OSError, UnicodeDecodeError):
        return None
    if not m:
        return None
    until = int(m.group(1))
    now = time.time() if now is None else now
    # (aldrig mere end 1 time frem — en markør med et fjernt udløb er ikke skrevet af scada-tool)
    return (until, m.group(2)) if now < until <= now + ALLOW_UNSIGNED_S + 60 else None


def allow_unsigned_until(state_dir: Path, sha256: str | None = None, now: float | None = None) -> int | None:
    """Udløbet af root's tilladelse — for netop pakken med `sha256`, eller for en hvilken som helst pakke (`sha256=None`, til visning)."""
    a = allow_unsigned(state_dir, now)
    if a is None or (sha256 is not None and a[1] != sha256.lower()):
        return None
    return a[0]


def marker_text(until: int, sha256: str) -> str:
    """Markørens indhold (samme format i allow-unsigned og allow-unsigned.info): "<udløb> <sha256>"."""
    return f"{until} {sha256.lower()}\n"


def check(message: bytes, signature: bytes | str | None, keys_dir: Path, state_dir: Path | None, sig_name: str,
          sha256: str | None = None) -> dict[str, Any]:
    """Forhåndskontrol af en pakkes signatur → {"signed": bool, "key": navn|None, "fingerprint": …, "unsigned_allowed": bool}.

    Afvises (ServiceError 400/409) med en klar besked, medmindre root har tilladt netop denne pakke (`sha256`) usigneret. `sig_name` er
    navnet på den `.sig`-fil, der mangler (til beskeden). `state_dir=None`: ingen nødudgang (LLM-pakker)."""
    allowed = state_dir is not None and sha256 is not None and allow_unsigned_until(state_dir, sha256) is not None
    if signature is None or (isinstance(signature, (bytes, str)) and not signature.strip()):
        if allowed:
            log.warning("Usigneret pakke modtaget — root har tilladt netop denne pakke (allow-unsigned, sha256 %s)", sha256)
            return {"signed": False, "key": None, "fingerprint": None, "unsigned_allowed": True}
        raise ServiceError(400, f"{NOT_SIGNED} — vælg også signaturfilen ({sig_name}), der hører til pakken")
    sig = parse_signature(signature)
    keys, _ = read_keys(keys_dir)
    if not keys and not allowed:
        raise ServiceError(409, f"Serveren har ingen udgivernøgle i {keys_dir} — en pakke kan ikke kontrolleres "
                                "(se manualen: Signerede pakker og udgiverens nøgle)")
    key = verify(message, sig, keys)
    if key is not None:
        return {"signed": True, "key": key.name, "fingerprint": key.fingerprint, "unsigned_allowed": allowed}
    if allowed:
        log.warning("Pakkens signatur passer ikke med serverens nøgler — root har tilladt netop denne pakke (allow-unsigned)")
        return {"signed": False, "key": None, "fingerprint": None, "unsigned_allowed": True}
    raise ServiceError(400, f"{NOT_SIGNED} (signaturen passer ikke med pakken eller med nogen af serverens nøgler) — intet er ændret")
