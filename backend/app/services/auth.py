"""Brugere, roller og sessioner.

- Adgangskoder: scrypt (stdlib) med tilfældigt salt pr. bruger.
- Sessioner: tilfældigt token i en HttpOnly-cookie; kun SHA-256 af tokenet gemmes i DB.
  Glidende udløb (fornyes ved brug af REST-API'et; en åben WebSocket fornyer ikke, undtagen for `panel`) med et absolut loft
  fra login pr. rolle (SIK-6: engineer/admin 12 t, viewer/operator 24 t, panel intet; 0 = intet loft).
- Roller (stigende): viewer < operator < engineer < admin. Håndhæves i backend.
- Viewer/operatør kan begrænses til udvalgte tegninger (`scoped`); se services/scope.py.
- Sidste aktive admin kan hverken slettes, nedgraderes eller deaktiveres
  (tjekket atomisk i databasen, CLAUDE.md regel 12).
- Første opstart uden brugere: `admin` oprettes med adgangskoden fra
  SCADA_ADMIN_PASSWORD, ellers en genereret adgangskode skrevet til
  <data>/initial-admin-password.txt (chmod 600) som SKAL skiftes ved første login.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..storage.db import Database
from .errors import ServiceError

log = logging.getLogger(__name__)

ROLES = ("viewer", "operator", "panel", "engineer", "admin")
# Rettighedsniveau: "panel" (driftpanel) har præcis operatørens rettigheder — forskellen er kun at web-UI'et viser
# drifttegningen alene (ingen menu). Rettighederne håndhæves her, aldrig ud fra hvad UI'et viser.
ROLE_LEVEL = {"viewer": 0, "operator": 1, "panel": 1, "engineer": 2, "admin": 3}
SCOPABLE_ROLES = ("viewer", "operator", "panel")  # tekniker og admin ser altid alle tegninger
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}\Z")
MIN_PASSWORD = 10
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}

# Login-låsning: efter MAX_FAILS fejl inden for vinduet låses (bruger, IP) i LOCK_S sekunder.
MAX_FAILS = 5
FAIL_WINDOW_S = 300
LOCK_S = 60
# Pr. IP på tværs af brugernavne (kodeanalyse 2, G1): ellers kunne fejlede logins med skiftende brugernavne holde
# serveren travl med scrypt. Over grænsen afvises der med 429 uden at beregne noget.
IP_MAX_FAILS = 20
IP_FAIL_WINDOW_S = 300
# Pr. brugernavn på tværs af IP-adresser (SIK-3, S-04): en angriber, der skifter adresse, rammer stadig én fælles grænse.
# Låsen er stigende (30 s, 60 s, 120 s ... højst 15 min) og nulstilles efter en time uden ny lås. Afvejning: den, der kender et
# brugernavn, kan holde det midlertidigt låst — men aldrig længere end USER_LOCK_MAX_S ad gangen, og `scada-tool restart` rydder den.
# KENDTE ENHEDER: efter et vellykket login får browseren en signeret enheds-cookie (DEVICE_COOKIE_TTL_S). Et forsøg med en gyldig
# cookie for samme brugernavn rammes ikke af brugernavnslåsen og tæller ikke mod den — så en angriber, der låser brugernavnet, ikke
# kan låse brugeren selv ude. (bruger, IP)- og IP-grænserne gælder stadig for alle.
DEVICE_COOKIE_TTL_S = 90 * 86400
_DEVICE_CONTEXT = b"scada-device-cookie-v1"
USER_MAX_FAILS = 10
USER_LOCK_BASE_S = 30
USER_LOCK_MAX_S = 900
USER_LEVEL_DECAY_S = 3600
# Tællerne ryddes højst så ofte, og ingen af dem vokser ud over MAX_TRACKED poster (ukendte brugernavne og adresser er angriberens valg)
PRUNE_INTERVAL_S = 60
MAX_TRACKED = 5000
# Højst så mange adgangskode-tjek (scrypt) ad gangen; de køres i en tråd, men begrænses, så en byge ikke æder CPU'en
VERIFY_CONCURRENCY = 2
VERIFY_WAIT_S = 15
# Tokens afvist af det absolutte sessionsloft (SIK-6) huskes så længe, så parallelle kald får samme besked
CAPPED_MEMORY_S = 600
MAX_CAPPED = 1000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return "scrypt${n}${r}${p}${salt}${hash}".format(
        **_SCRYPT, salt=base64.b64encode(salt).decode(), hash=base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), dklen=32, n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(calc, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def role_at_least(role: str, required: str) -> bool:
    return role in ROLE_LEVEL and ROLE_LEVEL[role] >= ROLE_LEVEL[required]


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


MAX_PALETTE = 60
_SYMBOL_ID = re.compile(r"[a-z0-9_]{1,40}")


def palette_key(username: str) -> str:
    """Indstillingen med brugerens "Mine symboler" (bibliotekets symbol-id'er i den valgte rækkefølge)."""
    return f"palette:{username}"


@dataclass
class CurrentUser:
    username: str
    role: str
    must_change_password: bool
    token_hash: str
    drawings: frozenset[str] | None = None  # None = alle tegninger

    def public(self) -> dict[str, Any]:
        return {"username": self.username, "role": self.role, "must_change_password": self.must_change_password,
                "drawings": sorted(self.drawings) if self.drawings is not None else None}


def check_password_rules(password: Any, username: str = "") -> str:
    if not isinstance(password, str) or not password.strip():
        raise ServiceError(400, "Adgangskoden må ikke være tom")
    if len(password) < MIN_PASSWORD:
        raise ServiceError(400, f"Adgangskoden skal være mindst {MIN_PASSWORD} tegn")
    if username and password.strip().lower() == username.lower():
        raise ServiceError(400, "Adgangskoden må ikke være lig brugernavnet")
    return password


class AuthService:
    def __init__(self, db: Database, data_dir: Path, *, session_ttl_s: float = 8 * 3600, secrets_store: Any = None,
                 session_max_s_privileged: float = 12 * 3600, session_max_s: float = 24 * 3600):
        self.db = db
        # Absolut levetid fra login (SIK-6; 0 = intet loft): teknikere/admin og betjeningen; panel har aldrig et loft
        self.session_max_s_privileged = session_max_s_privileged if session_max_s_privileged >= 0 else 12 * 3600
        self.session_max_s = session_max_s if session_max_s >= 0 else 24 * 3600
        self._capped: dict[str, float] = {}      # token-hash → tidspunkt for afvisning på grund af loftet (se _remember_capped)
        self.data_dir = data_dir
        self._secrets = secrets_store           # SecretStore (secrets.json, git-ignoreret): nøglen til enheds-cookien
        self._device_key_cache: bytes | None = None
        self._device_key_lock = threading.Lock()
        self._device_key_retry_at = 0.0
        self.session_ttl_s = session_ttl_s
        self._fails: dict[tuple[str, str], list[float]] = {}        # (brugernavn, IP) → tidspunkter (inkl. forsøg under behandling)
        self._locked_until: dict[tuple[str, str], float] = {}
        self._ip_fails: dict[str, list[float]] = {}                 # IP → tidspunkter
        self._user_fails: dict[str, list[float]] = {}               # brugernavn (alle IP) → tidspunkter
        self._user_lock: dict[str, tuple[float, int, float]] = {}   # brugernavn → (låst til, niveau, sidste lås)
        self._last_prune = float("-inf")     # (monotont ur: starter ikke ved 0)
        self._guard = threading.Lock()   # login kører i tråde (G1): tællerne opdateres under lås
        self._verify_slots = threading.BoundedSemaphore(VERIFY_CONCURRENCY)
        self._dummy_hash = hash_password(secrets.token_hex(16))

    def verify(self, password: str, stored: str) -> bool:
        """Tjek en adgangskode/PIN med højst VERIFY_CONCURRENCY samtidige scrypt-beregninger. Kaldes fra en tråd."""
        if not self._verify_slots.acquire(timeout=VERIFY_WAIT_S):
            raise ServiceError(503, "Serveren er optaget — prøv igen om lidt")
        try:
            return verify_password(password, stored)
        finally:
            self._verify_slots.release()

    # --------------------------------------------------------------- opstart

    def bootstrap(self, admin_password: str | None) -> None:
        if self.db.count_users() > 0:
            return
        if admin_password:
            check_password_rules(admin_password, "admin")
            self.db.insert_user("admin", {"password_hash": hash_password(admin_password), "role": "admin"})
            log.warning("Oprettede bruger 'admin' med adgangskode fra SCADA_ADMIN_PASSWORD")
            return
        password = secrets.token_urlsafe(12)
        path = self.data_dir / "initial-admin-password.txt"
        path.write_text(password + "\n", encoding="utf-8")
        if os.name == "posix":
            os.chmod(path, 0o600)
        self.db.insert_user("admin", {"password_hash": hash_password(password), "role": "admin",
                                      "must_change_password": True})
        log.warning("Oprettede bruger 'admin' — engangsadgangskode i %s (skal skiftes ved første login)", path)

    # ----------------------------------------------------------------- login

    # Tællerne: alt under self._guard. Et forsøg RESERVERES (tælles som en fejl), før scrypt kører, og trækkes fra ved succes —
    # ellers kunne et vilkårligt antal parallelle forsøg alle passere kontrollen, før den første fejl blev talt (S-15).
    def _recent(self, table: dict, key: Any, window: float, now: float) -> list[float]:
        """Posten uden forældede tidspunkter (en tom post fjernes, så tabellen ikke vokser)."""
        fresh = [t for t in table.get(key, []) if now - t < window]
        if fresh:
            table[key] = fresh
        else:
            table.pop(key, None)
        return fresh

    def _prune(self, now: float) -> None:
        """Ryd alle tællere for forældede poster og begræns deres størrelse. Kaldes under self._guard."""
        biggest = max(len(self._fails), len(self._ip_fails), len(self._user_fails), len(self._locked_until), len(self._user_lock))
        if now - self._last_prune < PRUNE_INTERVAL_S and biggest <= MAX_TRACKED:
            return
        self._last_prune = now
        for table, window in ((self._fails, FAIL_WINDOW_S), (self._ip_fails, IP_FAIL_WINDOW_S), (self._user_fails, FAIL_WINDOW_S)):
            for key in list(table):
                self._recent(table, key, window, now)
            if len(table) > MAX_TRACKED:          # stadig for mange: de ældste (sidste tidspunkt) fjernes først
                for key in sorted(table, key=lambda k: max(table[k]))[:len(table) - MAX_TRACKED]:
                    table.pop(key, None)
        for key in [k for k, until in self._locked_until.items() if until <= now]:
            del self._locked_until[key]
        for key in [k for k, (until, _lvl, last) in self._user_lock.items() if until <= now and now - last > USER_LEVEL_DECAY_S]:
            del self._user_lock[key]
        if len(self._locked_until) > MAX_TRACKED:
            for key in sorted(self._locked_until, key=lambda k: self._locked_until[k])[:len(self._locked_until) - MAX_TRACKED]:
                del self._locked_until[key]
        if len(self._user_lock) > MAX_TRACKED:
            for key in sorted(self._user_lock, key=lambda k: self._user_lock[k][0])[:len(self._user_lock) - MAX_TRACKED]:
                del self._user_lock[key]

    # ------------------------------------------------------------- kendte enheder
    # Login må ALDRIG afhænge af enheds-cookien: alt herunder fanger sine egne fejl og giver "ingen cookie" / "ukendt enhed".
    def _device_key(self) -> bytes | None:
        """HMAC-nøglen til enheds-cookien. Ligger i secrets.json (genereres første gang; aldrig i git, log eller svar). Kan filen ikke
        læses eller skrives (korrupt, ingen rettigheder, ingen SecretStore), er der ingen nøgle: None (en advarsel logges højst hvert
        femte minut, aldrig med værdien), og så udstedes og accepteres ingen cookies — login virker uændret."""
        key = self._device_key_cache
        if key is not None:
            return key
        with self._device_key_lock:
            if self._device_key_cache is not None:             # læs igen inden for låsen: en anden tråd kan have lavet den
                return self._device_key_cache
            if time.monotonic() < self._device_key_retry_at or self._secrets is None:
                return None
            try:
                value = self._secrets.get_secret("auth", "device_key")
                if not value:
                    value = secrets.token_hex(32)
                    self._secrets.set_secret("auth", "device_key", value)
                self._device_key_cache = value.encode("utf-8")
                return self._device_key_cache
            except Exception as exc:                            # noqa: BLE001 — korrupt/ikke skrivbar secrets.json
                self._device_key_retry_at = time.monotonic() + 300
                log.warning("Enheds-cookien er slået fra: nøglen kan ikke læses/gemmes i secrets.json (%s) — login virker uændret",
                            type(exc).__name__)
                return None

    def _device_sig(self, user: dict[str, Any], expires: int) -> str | None:
        # Bundet til brugeren (navn + oprettelsestidspunkt: en slettet og genoprettet bruger arver ikke) og til adgangskode-hashen og
        # `updated_at`: en nulstilling/ændring af adgangskoden, rolle eller deaktivering/aktivering gør alle eksisterende cookies ugyldige.
        key = self._device_key()
        if key is None:
            return None
        msg = "\x00".join((user["username"].lower(), repr(user["created_at"]), repr(user["updated_at"]), user["password_hash"], str(expires)))
        return hmac.new(key, _DEVICE_CONTEXT + b"\x00" + msg.encode("utf-8"), hashlib.sha256).hexdigest()

    def issue_device_cookie(self, username: str) -> str | None:
        """Cookie-værdi til en bruger, der lige har logget ind (None, hvis brugeren ikke findes eller cookien er slået fra)."""
        try:
            user = self.db.get_user(username)
            if user is None:
                return None
            expires = int(time.time() + DEVICE_COOKIE_TTL_S)
            sig = self._device_sig(user, expires)
            return f"{expires}.{sig}" if sig else None
        except Exception:                                        # noqa: BLE001 — login må aldrig fejle på en cookie
            log.warning("Enheds-cookie kunne ikke udstedes", exc_info=True)
            return None

    def _known_device(self, cookie: str | None, user: dict[str, Any] | None, now: float) -> bool:
        if not cookie or user is None or len(cookie) > 200 or not cookie.isascii():
            return False
        try:
            exp_text, _, sig = cookie.partition(".")
            if not (exp_text.isdigit() and len(exp_text) <= 12) or int(exp_text) < now:
                return False
            expected = self._device_sig(user, int(exp_text))
            return expected is not None and hmac.compare_digest(sig.encode("ascii"), expected.encode("ascii"))
        except (ValueError, TypeError, UnicodeError, OverflowError, KeyError):
            return False

    def _release(self, key: tuple[str, str], ip: str, ukey: str, stamp: float) -> None:
        """Træk et reserveret forsøg fra igen (succes, eller et forsøg der aldrig nåede at blive afgjort)."""
        with self._guard:
            for table, k in ((self._fails, key), (self._ip_fails, ip), (self._user_fails, ukey)):
                items = table.get(k)
                if items and stamp in items:
                    items.remove(stamp)
                    if not items:
                        table.pop(k, None)

    def login(self, username: Any, password: Any, ip: str, device: str | None = None) -> tuple[str, CurrentUser]:
        if not isinstance(username, str) or not isinstance(password, str) or not username.strip() or not password:
            raise ServiceError(400, "Brugernavn og adgangskode skal udfyldes")
        username = username.strip()
        ukey = username.lower()
        key = (ukey, ip)
        now = time.time()                       # vægur: kun til enheds-cookiens udløb og sessionen (gemmes i databasen)
        mono = time.monotonic()                 # låse og tællere: et ur, der hopper (NTP, sommertid, manuel rettelse), må ikke låse op eller fra (TID-3)
        known = self._known_device(device, self.db.get_user(username), now)     # gyldig enheds-cookie for dette brugernavn
        with self._guard:
            self._prune(mono)
            locked = self._locked_until.get(key, 0) - mono
            user_locked = 0.0 if known else self._user_lock.get(ukey, (0.0, 0, 0.0))[0] - mono
            ip_fails = self._recent(self._ip_fails, ip, IP_FAIL_WINDOW_S, mono)
            fails = self._recent(self._fails, key, FAIL_WINDOW_S, mono)
            user_fails = self._recent(self._user_fails, ukey, FAIL_WINDOW_S, mono)
            if locked > 0:
                raise ServiceError(429, f"For mange fejlede login-forsøg — prøv igen om {int(locked) + 1} s")
            if user_locked > 0:
                raise ServiceError(429, f"For mange fejlede login-forsøg på dette brugernavn — prøv igen om {int(user_locked) + 1} s")
            if len(ip_fails) >= IP_MAX_FAILS:
                wait = int(IP_FAIL_WINDOW_S - (mono - ip_fails[0])) + 1
                raise ServiceError(429, f"For mange fejlede login-forsøg fra denne adresse — prøv igen om {wait} s")
            if len(fails) >= MAX_FAILS or (not known and len(user_fails) >= USER_MAX_FAILS):     # (grænsen er nået af forsøg, der stadig behandles)
                raise ServiceError(429, "For mange login-forsøg på én gang — prøv igen om lidt")
            # reservér forsøget som en fejl; det trækkes fra igen ved succes
            self._fails.setdefault(key, []).append(mono)
            self._ip_fails.setdefault(ip, []).append(mono)
            if not known:
                self._user_fails.setdefault(ukey, []).append(mono)
        try:
            user = self.db.get_user(username)
            # Verificér altid (også for ukendt bruger), så svartiden ikke afslører om brugeren findes.
            ok = self.verify(password, user["password_hash"] if user else self._dummy_hash)
        except BaseException:
            self._release(key, ip, ukey, mono)       # uafgjort (fx 503 optaget, databasefejl): ingen fejl at tælle
            raise
        if not user or not ok or user["disabled"]:
            with self._guard:
                if len(self._fails.get(key, [])) >= MAX_FAILS:
                    self._locked_until[key] = mono + LOCK_S
                    self._fails.pop(key, None)
                if not known and len(self._user_fails.get(ukey, [])) >= USER_MAX_FAILS:
                    _until, level, last = self._user_lock.get(ukey, (0.0, 0, 0.0))
                    level = level + 1 if mono - last < USER_LEVEL_DECAY_S else 1
                    wait_s = min(USER_LOCK_BASE_S * 2 ** (level - 1), USER_LOCK_MAX_S)
                    self._user_lock[ukey] = (mono + wait_s, level, mono)
                    self._user_fails.pop(ukey, None)
                    log.warning("Brugernavnet '%s' er låst i %d s efter %d fejlede forsøg fra flere adresser", username[:64], wait_s, USER_MAX_FAILS)
            log.warning("Fejlet login for '%s' fra %s", username[:64], ip)
            if user and ok and user["disabled"]:
                raise ServiceError(403, "Brugeren er deaktiveret")
            raise ServiceError(401, "Forkert brugernavn eller adgangskode")
        self._release(key, ip, ukey, mono)
        with self._guard:
            self._fails.pop(key, None)
            self._user_fails.pop(ukey, None)
        token = secrets.token_urlsafe(32)
        self.db.purge_expired_sessions(now)
        expires = now + self.session_ttl_s
        cap = self.max_session_s(user["role"])
        if cap > 0:
            expires = min(expires, now + cap)
        self.db.insert_session(_token_hash(token), user["username"], expires, ip)
        log.info("Login: '%s' (%s) fra %s", user["username"], user["role"], ip)
        return token, CurrentUser(user["username"], user["role"], user["must_change_password"], _token_hash(token),
                                  self._scope(user))

    def logout(self, token: str | None) -> None:
        if token:
            self.db.delete_session(_token_hash(token))

    def max_session_s(self, role: str) -> float:
        """Absolut sessionslevetid for rollen i sekunder (SIK-6); 0 = intet loft. `panel` (driftpanelet) har aldrig et loft."""
        if role == "panel":
            return 0.0
        if role_at_least(role, "engineer"):
            return self.session_max_s_privileged
        return self.session_max_s

    def session_user(self, token: str | None, *, renew: bool = True) -> CurrentUser | None:
        """Brugeren bag sessionen, eller None. `renew=False` tjekker kun (fornyer ikke det glidende udløb) — bruges af
        WebSocket, så en åben fane ikke holder en session i live for evigt (SIK-6)."""
        return self.session_lookup(token, renew=renew)[0]

    def session_lookup(self, token: str | None, *, renew: bool = True) -> tuple[CurrentUser | None, bool]:
        """(bruger, udløbet_af_absolut_loft). Det andet felt er kun sandt, når sessionen netop er afvist, fordi
        rollens absolutte levetid er nået — så 401-svaret kan sige det."""
        if not token:
            return None, False
        th = _token_hash(token)
        now = time.time()
        if th in self._capped:
            return None, now - self._capped[th] < CAPPED_MEMORY_S
        session = self.db.get_session(th)
        if session is None or session["expires_at"] < now:
            return None, False
        user = self.db.get_user(session["username"])
        if user is None or user["disabled"]:
            return None, False
        cap = self.max_session_s(user["role"])
        created = min(float(session["created_at"]), now)     # et ur, der er gået tilbage, må ikke forlænge loftet
        if cap > 0 and now - created >= cap:
            self.db.delete_session(th)
            self._remember_capped(th, now)
            log.info("Sessionen for '%s' (%s) er udløbet: den absolutte levetid på %g t er nået", user["username"], user["role"], cap / 3600)
            return None, True
        if renew:
            new_expiry = now + self.session_ttl_s
            if cap > 0:
                new_expiry = min(new_expiry, created + cap)       # fornyelsen skubber aldrig udløbet forbi loftet
            if new_expiry - session["expires_at"] > 60:           # forny højst én gang i minuttet
                self.db.touch_session(th, new_expiry)
        return CurrentUser(user["username"], user["role"], user["must_change_password"], th, self._scope(user)), False

    def _remember_capped(self, token_hash: str, now: float) -> None:
        """Husk et token, der er afvist af det absolutte loft, en stund — så parallelle kald og WebSocket får samme besked
        (sessionen er slettet, og ellers ville de næste kald kun se 'ikke logget ind'). Begrænset og selvoprydende."""
        if len(self._capped) >= MAX_CAPPED:
            self._capped = {h: t for h, t in self._capped.items() if now - t < CAPPED_MEMORY_S}
            if len(self._capped) >= MAX_CAPPED:
                self._capped.clear()
        self._capped[token_hash] = now

    def _scope(self, user: dict[str, Any]) -> frozenset[str] | None:
        if user["role"] not in SCOPABLE_ROLES or not user.get("scoped"):
            return None
        existing = {d["id"] for d in self.db.list_drawings()}
        return frozenset(d for d in self.db.get_user_drawings(user["username"]) if d in existing)

    def _validate_drawings(self, value: Any) -> list[str] | None:
        """None = alle tegninger; ellers en liste af eksisterende tegnings-id'er (tom liste = ingen)."""
        if value is None:
            return None
        if not isinstance(value, list) or not all(isinstance(d, str) for d in value):
            raise ServiceError(400, "drawings skal være null (alle) eller en liste af tegnings-id'er")
        existing = {d["id"] for d in self.db.list_drawings()}
        unknown = sorted(set(value) - existing)
        if unknown:
            raise ServiceError(400, f"Ukendte tegninger: {', '.join(unknown)}")
        return sorted(set(value))

    def change_own_password(self, current: CurrentUser, old: Any, new: Any) -> None:
        user = self.db.get_user(current.username)
        if user is None or not isinstance(old, str) or not self.verify(old, user["password_hash"]):
            raise ServiceError(400, "Den nuværende adgangskode er forkert")
        check_password_rules(new, current.username)
        if self.verify(new, user["password_hash"]):
            raise ServiceError(400, "Den nye adgangskode skal være forskellig fra den nuværende")
        self.db.update_user_guarded(current.username, {"password_hash": hash_password(new),
                                                       "must_change_password": False}, keep_admin=False)
        self.db.delete_user_sessions(current.username, except_hash=current.token_hash)
        initial = self.data_dir / "initial-admin-password.txt"
        if initial.exists() and current.username == "admin":
            initial.unlink()
        log.info("Bruger '%s' skiftede adgangskode", current.username)

    # ------------------------------------------------------------- brugere

    def list_users(self) -> list[dict[str, Any]]:
        out = []
        for u in self.db.list_users():
            row = {k: u[k] for k in ("username", "role", "disabled", "must_change_password", "created_at")}
            row["drawings"] = self.db.get_user_drawings(u["username"]) if u.get("scoped") else None
            out.append(row)
        return out

    def create_user(self, data: dict[str, Any]) -> dict[str, Any]:
        username = data.get("username")
        if not isinstance(username, str) or not USERNAME_RE.match(username.strip()):
            raise ServiceError(400, "Brugernavn skal være 2-32 tegn: bogstaver, tal, _ . -")
        username = username.strip()
        existing = self.db.get_user_ci(username)
        if existing is not None:
            raise ServiceError(409, f"Brugeren '{existing['username']}' findes allerede"
                                    + ("" if existing["username"] == username else " (store/små bogstaver er ens)"))
        role = data.get("role")
        if role not in ROLES:
            raise ServiceError(400, f"Ukendt rolle '{role}' (brug {', '.join(ROLES)})")
        password = check_password_rules(data.get("password"), username)
        drawings = self._validate_drawings(data.get("drawings"))
        self.db.insert_user(username, {"password_hash": hash_password(password), "role": role,
                                       "must_change_password": True})
        if drawings is not None:
            self.db.update_user_guarded(username, {"scoped": True}, keep_admin=False)
            self.db.set_user_drawings(username, drawings)
        log.info("Bruger '%s' oprettet med rollen %s", username, role)
        return next(u for u in self.list_users() if u["username"] == username)

    def update_user(self, actor: CurrentUser, username: str, data: dict[str, Any]) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        if data.get("role") is not None:
            if data["role"] not in ROLES:
                raise ServiceError(400, f"Ukendt rolle '{data['role']}'")
            changes["role"] = data["role"]
        if data.get("disabled") is not None:
            changes["disabled"] = bool(data["disabled"])
        if data.get("password") is not None:
            changes["password_hash"] = hash_password(check_password_rules(data["password"], username))
            changes["must_change_password"] = True
        drawings: list[str] | None = None
        scope_given = "drawings" in data
        if scope_given:
            drawings = self._validate_drawings(data["drawings"])
            changes["scoped"] = drawings is not None
        result = self.db.update_user_guarded(username, changes, keep_admin=True)
        if result == "missing":
            raise ServiceError(404, f"Brugeren '{username}' findes ikke")
        if result == "last_admin":
            raise ServiceError(409, "Ændringen ville efterlade systemet uden en aktiv administrator")
        if scope_given:
            self.db.set_user_drawings(username, drawings or [])
            changes.pop("scoped", None)  # tegningsadgang slår igennem ved næste kald — ingen grund til at logge ud
        if changes:
            # Rolle/adgangskode/deaktivering skal slå igennem straks — også for igangværende sessioner.
            keep = actor.token_hash if actor.username == username and "password_hash" not in changes else None
            self.db.delete_user_sessions(username, except_hash=keep)
            log.info("Bruger '%s' ændret af '%s': %s", username, actor.username, sorted(changes))
        return next(u for u in self.list_users() if u["username"] == username)

    def delete_user(self, actor: CurrentUser, username: str) -> None:
        result = self.db.delete_user_guarded(username)
        if result == "missing":
            raise ServiceError(404, f"Brugeren '{username}' findes ikke")
        if result == "last_admin":
            raise ServiceError(409, "Den sidste aktive administrator kan ikke slettes")
        self.db.delete_user_scope(username)
        self.db.set_setting(palette_key(username), None)   # brugerens "Mine symboler" (v0.78.0)
        log.info("Bruger '%s' slettet af '%s'", username, actor.username)

    # ------------------------------------------------------------ "Mine symboler" i Tegn (v0.78.0)

    def palette(self, user: CurrentUser) -> list[str]:
        raw = self.db.get_setting(palette_key(user.username))
        try:
            data = json.loads(raw) if raw else []
        except ValueError:
            return []   # ødelagt værdi: start forfra hellere end at fejle
        return [s for s in data if isinstance(s, str) and _SYMBOL_ID.fullmatch(s)][:MAX_PALETTE] if isinstance(data, list) else []

    def set_palette(self, user: CurrentUser, symbols: list[str]) -> list[str]:
        clean: list[str] = []
        for s in symbols:
            if not isinstance(s, str) or not _SYMBOL_ID.fullmatch(s):
                raise ServiceError(400, f"Ugyldigt symbol-id: {s!r}")
            if s not in clean:
                clean.append(s)
        if len(clean) > MAX_PALETTE:
            raise ServiceError(400, f"Højst {MAX_PALETTE} symboler i Mine symboler")
        self.db.set_setting(palette_key(user.username), json.dumps(clean) if clean else None)
        return clean
