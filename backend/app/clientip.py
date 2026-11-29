"""Klientens rigtige IP bag betroede reverse proxyer (SIK-3, fund S-04).

Problemet: `X-Forwarded-For` og `X-Real-IP` kan sættes af hvem som helst. Bruges de ukritisk, kan en angriber forfalske sin adresse og
dermed omgå login-låsningen pr. IP, skjule sig i audit-loggen og komme forbi en integrationsnøgles `ip_allow`.

Reglen (`resolve`): kun en forbindelse, der kommer FRA en betroet proxy, må fortælle hvem klienten er.
  1. socket-adressen ("peer") er ikke betroet  →  peer er klienten (alle headers ignoreres);
  2. peer er LOOPBACK (den lokale nginx)  →  `X-Real-IP` (nginx overskriver den ALTID med `$remote_addr`, så en klient kan ikke
     forfalske den). Fra andre betroede proxyer bruges X-Real-IP ALDRIG — kun trin 3;
  3. er adressen en betroet proxy (en ekstra proxy foran, fx demoen)  →  gå `X-Forwarded-For` igennem fra højre mod venstre og
     tag første adresse, der ikke er betroet (de venstre led kan klienten have skrevet selv — de nås aldrig). Den forreste proxy
     skal derfor TILFØJE til X-Forwarded-For (`$proxy_add_x_forwarded_for`), ikke overskrive eller sende en tom;
  4. manglende eller ugyldige værdier  →  den sidst kendte gyldige adresse (aldrig en ukontrolleret tekst fra en header);
  5. et resultat, der kommer fra en header, bliver aldrig loopback — så bruges peer.

Betroede proxyer: liste af IP-adresser og CIDR-net. Loopback (127.0.0.1, ::1) er ALTID betroet — den lokale nginx taler til
tjenesten dér; uden den ville alle brugere dele én adresse og kunne låse hinanden ude. Kun stdlib; ingen import fra resten af appen.
"""

from __future__ import annotations

import ipaddress
import re
from functools import lru_cache
from typing import Union

DEFAULT_TRUSTED = "127.0.0.1,::1"
LOOPBACK = ("127.0.0.1/32", "::1/128")
MAX_ENTRIES = 64
MIN_PREFIX_V4 = 8      # bredere net ville betro en stor del af internettet
MIN_PREFIX_V6 = 32

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]
IPNetwork = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]


def _split(text: str) -> list[str]:
    return [p for p in re.split(r"[,\s;]+", text or "") if p]


def _too_broad(net: IPNetwork) -> bool:
    return net.prefixlen < (MIN_PREFIX_V4 if net.version == 4 else MIN_PREFIX_V6)


def parse_networks(text: str) -> tuple[IPNetwork, ...]:
    """Kommasepareret liste (IP eller CIDR) → net. Kaster ValueError med en specifik besked (dansk). Afviser net med præfiks 0
    (ville betro hele internettet), og højst MAX_ENTRIES poster."""
    parts = _split(text)
    if len(parts) > MAX_ENTRIES:
        raise ValueError(f"For mange adresser (højst {MAX_ENTRIES})")
    nets: list[IPNetwork] = []
    for part in parts:
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise ValueError(f"'{part[:64]}' er ikke en gyldig IP-adresse eller et gyldigt net (fx 10.1.130.1 eller 10.1.130.0/24)") from None
        if _too_broad(net):
            raise ValueError(f"'{part[:64]}' er for bredt et net (IPv4 skal være mindst /{MIN_PREFIX_V4}, IPv6 mindst /{MIN_PREFIX_V6}) — "
                             "angiv de konkrete proxyer")
        nets.append(net)
    return tuple(nets)


def normalize_list(text: str) -> str:
    """Valideret og normaliseret liste som tekst (`10.1.130.1, 10.2.0.0/16`). Kaster ValueError."""
    return ", ".join(str(n.network_address) if n.prefixlen == n.max_prefixlen else str(n) for n in parse_networks(text))


@lru_cache(maxsize=32)
def trusted_networks(text: str) -> tuple[IPNetwork, ...]:
    """De effektive betroede net: den angivne liste + loopback. Ugyldige poster springes over (en ødelagt indstilling må aldrig
    gøre, at logins ikke kan afgøres); `Settings` og admin-indstillingen validerer strengt, før noget gemmes."""
    nets: list[IPNetwork] = [ipaddress.ip_network(x) for x in LOOPBACK]
    for part in _split(text):
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            continue
        if not _too_broad(net):
            nets.append(net)
    return tuple(nets)


def parse_address(text: str | None) -> IPAddress | None:
    """Én adresse fra en header. IPv4-mappede IPv6-adresser (::ffff:1.2.3.4) gøres til IPv4. Ugyldigt → None."""
    if not text:
        return None
    value = text.strip().strip("[]")
    if not value or len(value) > 64:
        return None
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def is_trusted(addr: IPAddress, nets: tuple[IPNetwork, ...]) -> bool:
    return any(addr in net for net in nets)


def resolve(peer: str | None, real_ip: str | None, forwarded_for: str | None, nets: tuple[IPNetwork, ...]) -> str:
    """Klientens adresse efter reglen i modulets overskrift. `peer` kan være en tekst, der ikke er en IP (fx 'testclient' i
    tests): den returneres uændret, og headers ignoreres."""
    cur = parse_address(peer)
    if cur is None:
        return peer or ""
    if not is_trusted(cur, nets):
        return str(cur)
    last = cur
    if cur.is_loopback:
        hop = parse_address(real_ip)          # X-Real-IP gælder kun fra den lokale nginx
        if hop is None or hop.is_loopback:    # ingen (gyldig) klient oplyst, eller kaldet kom lokalt: XFF kan ikke stoles på
            return str(cur)
        last = hop
        if not is_trusted(hop, nets):
            return str(hop)
    # adressen er selv en betroet proxy (ekstra proxy foran): gå kæden igennem fra højre
    for part in reversed((forwarded_for or "").split(",")):
        addr = parse_address(part)
        if addr is None:
            break                       # ugyldigt led: stop her — alt til venstre kan være skrevet af klienten
        last = addr
        if not is_trusted(addr, nets):
            return str(addr)
    return str(cur) if last.is_loopback else str(last)       # et resultat fra en header bliver aldrig loopback


def _last_hop_trusted(forwarded_for: str | None, nets: tuple[IPNetwork, ...]) -> bool | None:
    parts = [x for x in (forwarded_for or "").split(",") if x.strip()]
    a = parse_address(parts[-1]) if parts else None
    return None if a is None else is_trusted(a, nets)


def explain(peer: str | None, real_ip: str | None, forwarded_for: str | None, nets: tuple[IPNetwork, ...]) -> dict[str, object]:
    """Til System › Konfiguration: hvad serveren ser for én forespørgsel, og hvad den gør ud af det."""
    p = parse_address(peer)
    h = parse_address(real_ip)
    return {"peer": peer or "", "x_real_ip": real_ip or "", "x_forwarded_for": forwarded_for or "",
            "peer_trusted": bool(p is not None and is_trusted(p, nets)),
            "peer_is_loopback": bool(p is not None and p.is_loopback),
            "real_ip_trusted": bool(h is not None and is_trusted(h, nets)) if h is not None else None,
            "real_ip_private": bool(h is not None and h.is_private),
            "forwarded_hops": len([x for x in (forwarded_for or "").split(",") if x.strip()]),
            "last_hop_trusted": _last_hop_trusted(forwarded_for, nets),
            "client_ip": resolve(peer, real_ip, forwarded_for, nets)}
