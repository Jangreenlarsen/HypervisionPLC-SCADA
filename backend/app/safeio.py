"""Sikre filoperationer for værktøjer, der kører som ROOT i mapper, tjenesten ('scada') ejer (SIK-2, fund S-03).

Tjenestens brugere kan lægge symlinks, hardlinks og FIFO'er i `<data>/…` og bytte en mappe ud med et symlink, mens root arbejder.
Root må derfor aldrig åbne, skrive, chown'e eller chmod'e en sti dér med almindelige kald (de følger symlinks). Her:

  * mapper åbnes med O_NOFOLLOW|O_DIRECTORY, og alle navne slås op RELATIVT til den åbnede mappe (`dir_fd`), så en mappe, der byttes
    ud efter åbningen, ikke ændrer hvor der skrives;
  * nye filer oprettes med O_CREAT|O_EXCL|O_NOFOLLOW (en eksisterende fil/symlink med navnet fjernes først, aldrig fulgt);
  * ejer og rettigheder sættes på den åbne filbeskrivelse (`fchown`/`fchmod`) — aldrig på en sti;
  * eksisterende filer, der skal chown'es/tømmes, åbnes med O_NOFOLLOW og kontrolleres (almindelig fil, ét link).

Uden `dir_fd`-understøttelse (Windows under udvikling) bruges stier med samme kontroller (lstat) — der er ingen root dér.
Kun stdlib; ingen import fra resten af appen.
"""

from __future__ import annotations

import errno
import os
import stat
import time
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Iterator

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)      # en FIFO med filens navn må ikke få root til at hænge i open()
# OBS: CPython registrerer kun os.rename i supports_dir_fd (os.replace tager samme src_dir_fd/dst_dir_fd, men står ikke på listen) —
# et tjek på os.replace var altid False og slog stille over i den sårbare sti-baserede reserve (reviewer 2026-11-29).
_DIRFD = (os.name == "posix" and os.open in os.supports_dir_fd and os.rename in os.supports_dir_fd
          and os.unlink in os.supports_dir_fd and os.stat in os.supports_dir_fd and os.mkdir in os.supports_dir_fd
          and os.chown in os.supports_dir_fd)


class UnsafePath(OSError):
    """En sti, root ikke vil røre: symlink, hardlink eller andet end en almindelig fil/mappe."""


def _plain_name(name: str) -> str:
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise UnsafePath(errno.EINVAL, f"ugyldigt filnavn: {name!r}")
    return name


def read_nofollow(path: Path | str, limit: int = 1024 * 1024) -> bytes:
    """Læs en almindelig fil uden at følge et symlink (OSError/UnsafePath ellers). Højst `limit` bytes."""
    if not _NOFOLLOW:               # uden O_NOFOLLOW (Windows, udvikling): lstat-kontrol i stedet
        refuse_symlinks(Path(path))
    fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _BINARY | _NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafePath(errno.EINVAL, f"{path} er ikke en almindelig fil")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            return f.read(limit)
    finally:
        if fd >= 0:
            os.close(fd)


_WINDOWS = os.name == "nt"


def replace(src: Path | str, dst: Path | str) -> None:
    """os.replace (fil eller mappe). På Linux (drift) præcis ét os.replace. Kun på Windows (udviklingsmaskinen) prøves igen i op til
    ca. 2 s ved PermissionError (WinError 5/32): virusscanneren eller indekseringen holder kortvarigt en nyskrevet fil åben, hvilket gav
    tilfældige testfejl under parallel kørsel (BUGS: tidsfølsomme tests)."""
    if not _WINDOWS:
        os.replace(src, dst)
        return
    for delay in (0.05, 0.1, 0.2, 0.4, 0.6, 0.8):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(src, dst)


def write_text_durable(path: Path | str, text: str, mode: int | None = None) -> None:
    """Atomisk og holdbar tekstfil (DRI-6): midlertidig fil → fsync → omdøbning → fsync af mappen.

    Efter en strømafbrydelse findes enten den gamle eller den nye fil — aldrig en tom eller halv (ext4 uden fsync kan give 0 bytes).
    Den midlertidige fil fjernes ved fejl. `mode` sættes på filbeskrivelsen før omdøbningen (fx 0o600 for hemmeligheder)."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if mode is None:                    # behold den eksisterende fils rettigheder (ellers 0644)
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            mode = 0o644
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _NOFOLLOW | _BINARY, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    if os.name == "posix":
        try:
            dfd = os.open(path.parent, os.O_RDONLY | _DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass                        # omdøbningen er sket; kun holdbarheden af selve mappeposten er usikker


@contextmanager
def drop_privileges(ref: Path | str) -> Iterator[None]:
    """Kør blokken med EFFEKTIVT bruger- og gruppe-id lig ejeren af `ref` (datamappen = tjenestens bruger), når vi er root. SQLite
    åbner selv sine filer (-wal, -shm, -journal) ved siden af databasen og følger symlinks; et tjek før brug er TOCTOU. Som
    tjenestens bruger kan et symlink kun pege på det, tjenesten selv må — ikke på root's filer (SIK-2, reviewer punkt 8).
    Ikke root (fx udvikling/test), eller ejes mappen af root: ingen ændring. Root-id'erne genetableres altid bagefter.
    Afvejning: root's reserverede diskplads (ext4: 5 %) kan ikke bruges i blokken — ved helt fuld disk skal der ryddes først
    (scada-maint logs/backups kører som root uden for SQLite-trinnene)."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        yield
        return
    st = os.stat(ref)
    if st.st_uid == 0:
        yield
        return
    groups = os.getgroups()
    try:                                     # sænkningen ligger INDE i try: et delvist skift (fx setegid ok, seteuid fejler) gendannes
        os.setgroups([st.st_gid])
        os.setegid(st.st_gid)
        os.seteuid(st.st_uid)
        yield
    finally:
        os.seteuid(0)
        os.setegid(0)
        os.setgroups(groups)


def refuse_symlinks(*paths: Path) -> None:
    """Kast UnsafePath, hvis en af stierne findes som symlink (fx databasens -wal/-shm, før root åbner databasen).
    Kun et forsvar i dybden: mellem tjek og brug kan en fil nå at blive byttet — brug SafeDir, hvor det er muligt."""
    for p in paths:
        try:
            if stat.S_ISLNK(os.lstat(p).st_mode):
                raise UnsafePath(errno.ELOOP, f"{p} er et symlink — afvist")
        except FileNotFoundError:
            continue


class SafeDir:
    """En åbnet mappe; alle navne er relative til den. `trusted=True` = stien kommer fra root/admin (må være et symlink, fx en
    flyttet datamappe); ellers (en undermappe, tjenesten ejer) afvises et symlink som sidste led."""

    def __init__(self, path: Path | str, *, trusted: bool = False):
        self.path = Path(path)
        self.fd: int | None = None
        if _DIRFD:
            flags = os.O_RDONLY | _DIRECTORY | (0 if trusted else _NOFOLLOW)
            try:
                self.fd = os.open(self.path, flags)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise UnsafePath(exc.errno, f"{self.path} er ikke en rigtig mappe (symlink?) — afvist") from exc
                raise
        else:
            st = os.lstat(self.path)
            if (stat.S_ISLNK(st.st_mode) and not trusted) or not self.path.is_dir():
                raise UnsafePath(errno.ENOTDIR, f"{self.path} er ikke en rigtig mappe (symlink?) — afvist")

    # ------------------------------------------------------------- livscyklus
    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self) -> "SafeDir":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _t(self, name: str) -> tuple[str, dict[str, int]]:
        _plain_name(name)
        return (name, {"dir_fd": self.fd}) if self.fd is not None else (str(self.path / name), {})

    # ------------------------------------------------------------- opslag
    def owner(self) -> tuple[int, int]:
        st = os.fstat(self.fd) if self.fd is not None else os.stat(self.path)
        return st.st_uid, st.st_gid

    def lstat(self, name: str) -> os.stat_result:
        t, kw = self._t(name)
        return os.lstat(t, **kw)

    def exists(self, name: str) -> bool:
        try:
            self.lstat(name)
            return True
        except FileNotFoundError:
            return False

    def listdir(self) -> list[str]:
        return os.listdir(self.fd) if self.fd is not None else os.listdir(self.path)

    def unlink(self, name: str, *, missing_ok: bool = True) -> None:
        """Fjern navnet (aldrig det, et symlink peger på)."""
        t, kw = self._t(name)
        try:
            os.unlink(t, **kw)
        except FileNotFoundError:
            if not missing_ok:
                raise

    def replace(self, src: str, dst: str) -> None:
        s, _ = self._t(src)
        d, _ = self._t(dst)
        if self.fd is not None:
            os.replace(s, d, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        else:
            replace(s, d)

    def subdir(self, name: str, *, create: bool = False, mode: int = 0o750, owner: tuple[int, int] | None = None) -> "SafeDir":
        """En undermappe (aldrig et symlink). `create`: oprettes, hvis den mangler, og gives `owner`."""
        t, kw = self._t(name)
        if create and not self.exists(name):
            os.mkdir(t, mode, **kw)
            if owner is not None and hasattr(os, "chown"):
                try:
                    os.chown(t, owner[0], owner[1], follow_symlinks=False, **kw)
                except PermissionError:
                    pass
        return SafeDir(self.path / name, trusted=False) if self.fd is None else _child(self, name)

    # ------------------------------------------------------------- skrivning
    def create(self, name: str, mode: int = 0o600) -> int:
        """Opret en NY fil (O_EXCL|O_NOFOLLOW) og returnér filbeskrivelsen. En eksisterende fil eller et symlink med navnet fjernes først."""
        t, kw = self._t(name)
        self.unlink(name)
        return os.open(t, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY, mode, **kw)

    def write_new(self, name: str, data: bytes | IO[bytes], mode: int = 0o644, owner: tuple[int, int] | None = None) -> None:
        """Skriv en ny fil (bytes eller en åben fil), sæt rettigheder og ejer på filbeskrivelsen. Delvis fil fjernes ved fejl."""
        fd = self.create(name, mode)
        try:
            with os.fdopen(fd, "wb") as f:
                if isinstance(data, (bytes, bytearray)):
                    f.write(data)
                else:
                    while True:
                        block = data.read(1024 * 1024)
                        if not block:
                            break
                        f.write(block)
                f.flush()
                if hasattr(os, "fchmod"):
                    os.fchmod(f.fileno(), mode)
                if owner is not None and hasattr(os, "fchown"):
                    try:
                        os.fchown(f.fileno(), owner[0], owner[1])
                    except PermissionError:       # ikke root (fx under test): filen beholder den nuværende ejer
                        pass
        except BaseException:
            self.unlink(name)
            raise

    def write_atomic(self, name: str, data: bytes | IO[bytes], mode: int = 0o644, owner: tuple[int, int] | None = None) -> None:
        """Som write_new, men via en midlertidig fil og omdøbning (web-siden læser filen, mens vi skriver)."""
        tmp = f".{_plain_name(name)}.{os.getpid()}.tmp"
        self.write_new(tmp, data, mode, owner)
        try:
            self.replace(tmp, name)
        except BaseException:
            self.unlink(tmp)
            raise

    # ------------------------------------------------------------- eksisterende filer
    def _open_regular(self, name: str, flags: int) -> int:
        t, kw = self._t(name)
        if not _NOFOLLOW:               # uden O_NOFOLLOW (Windows, udvikling): lstat-kontrol i stedet
            refuse_symlinks(self.path / name)
        try:
            fd = os.open(t, flags | _NOFOLLOW | _BINARY | _NONBLOCK, **kw)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise UnsafePath(errno.ELOOP, f"{self.path / name} er et symlink — afvist") from exc
            raise
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise UnsafePath(errno.EINVAL, f"{self.path / name} er ikke en almindelig fil — afvist")
            if st.st_nlink > 1:
                raise UnsafePath(errno.EMLINK, f"{self.path / name} har flere hårde links — afvist")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def chown_existing(self, name: str, owner: tuple[int, int]) -> None:
        """chown på en eksisterende almindelig fil uden at følge symlinks. Mangler filen, sker der intet."""
        try:
            fd = self._open_regular(name, os.O_RDONLY)
        except FileNotFoundError:
            return
        try:
            if hasattr(os, "fchown"):
                try:
                    os.fchown(fd, owner[0], owner[1])
                except PermissionError:
                    pass
        finally:
            os.close(fd)

    def fsync(self, name: str | None = None) -> None:
        """fsync af en eksisterende almindelig fil (uden at følge symlinks) eller — uden navn — af selve mappen (holdbar omdøbning).
        Mappen kan ikke fsync'es uden dir_fd (Windows/udvikling): så springes det over."""
        if name is None:
            if self.fd is not None:
                try:
                    os.fsync(self.fd)
                except OSError:
                    pass                    # omdøbningen er sket; kun holdbarheden af selve mappeposten er usikker
            return
        fd = self._open_regular(name, os.O_RDWR)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def truncate(self, name: str) -> int:
        """Tøm en eksisterende almindelig fil (bevarer filen). Returnerer den gamle størrelse."""
        fd = self._open_regular(name, os.O_WRONLY)
        try:
            size = os.fstat(fd).st_size
            os.ftruncate(fd, 0)
            return size
        finally:
            os.close(fd)


def _child(parent: SafeDir, name: str) -> SafeDir:
    """Åbn en undermappe via forældrenes dir_fd (O_NOFOLLOW) — bygger SafeDir uden at slå stien op igen."""
    child = SafeDir.__new__(SafeDir)
    child.path = parent.path / name
    try:
        child.fd = os.open(name, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=parent.fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise UnsafePath(exc.errno, f"{child.path} er ikke en rigtig mappe (symlink?) — afvist") from exc
        raise
    return child
