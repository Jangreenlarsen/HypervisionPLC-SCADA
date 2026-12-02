"""Same-origin-regel til browser-kald (CSRF-forsvar) — fælles for HTTP-middlewaren og WebSocket /ws/live (SIK-7)."""

from __future__ import annotations

from urllib.parse import urlsplit


def origin_matches_host(origin: str, host: str) -> bool:
    """Samme side? Værtsnavnet skal passe; porten sammenlignes kun, når `Host` har en (nginx sendte før `$host`
    uden port, så en side på en ikke-standardport blev afvist). Skemaet og porten i en forskellig Origin uden
    port i Host er dækket af SameSite=Strict på sessionen."""
    try:
        parts = urlsplit(origin)
        h = urlsplit("//" + host)
        o_port, h_port = parts.port, h.port
    except ValueError:
        return False
    o_host, h_host = (parts.hostname or "").lower(), (h.hostname or "").lower()
    if not o_host or o_host != h_host:
        return False
    if h_port is None:
        return True
    return (o_port or (443 if parts.scheme == "https" else 80)) == h_port
