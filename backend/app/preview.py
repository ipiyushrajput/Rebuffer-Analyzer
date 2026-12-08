"""How the Realtime preview player reaches the stream: straight from the CDN, or through us.

Only the preview player ever used `/api/proxy`; the analysis fetches every playlist and
segment from the backend itself. Every byte the preview plays through the proxy crosses the
shared load balancer, so the preview plays straight from the CDN wherever a browser can, and
the proxy carries only what a browser cannot load itself.

A browser can load a CDN response from a page on another origin only when the response says
so (`Access-Control-Allow-Origin`), and an `https://` page cannot load `http://` media at all.
At session start the backend asks the stream exactly that, as the browser will: the master,
its first rendition and that rendition's first segment, each with this deployment's `Origin`,
every redirect hop included. A host that refuses goes through the proxy from the first
request; the player's loader falls back per host for anything this did not reach (an ad
server in the middle of a break, a certificate the browser rejects).

The policy is the `preview_delivery` preference:

* ``direct-first`` (the default): direct, the proxy for the hosts that need it;
* ``direct-only``: never the proxy — a stream the browser cannot load shows why instead;
* ``proxy``: every request through the proxy, for a network whose browsers cannot reach the
  CDNs at all.

The User-Agent: the analysis goes out as the Settings profile whatever this decides. A direct
preview is the browser's own request and carries the browser's User-Agent.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.config import get_settings
from app.hls.playlist import is_master, parse_master, parse_media
from app.net.fetcher import Fetcher, FetchResult

logger = logging.getLogger(__name__)

PREFERENCES_KEY = "preferences"
PREFERENCE = "preview_delivery"
DIRECT_FIRST = "direct-first"
DIRECT_ONLY = "direct-only"
PROXY = "proxy"
MODES = (DIRECT_FIRST, DIRECT_ONLY, PROXY)
LABELS = {
    DIRECT_FIRST: "Direct from the CDN; through StreamLens only where the browser cannot",
    DIRECT_ONLY: "Direct from the CDN only; never through StreamLens",
    PROXY: "Always through StreamLens",
}
# One probe request each for the master, a rendition and a segment, at most.
PROBE_TIMEOUT_S = 6.0


def default_mode() -> str:
    configured = get_settings().rba_preview_delivery.strip().lower()
    return configured if configured in MODES else DIRECT_FIRST


async def active_mode() -> str:
    """The policy in force: the stored preference, else RBA_PREVIEW_DELIVERY."""
    from app.db import session as db_session
    from app.db.models import SettingRow

    try:
        async with db_session.session_scope() as session:
            row = await session.get(SettingRow, PREFERENCES_KEY)
        stored = str((row.value or {}).get(PREFERENCE) or "") if row is not None else ""
        if stored in MODES:
            return stored
    except Exception as exc:
        logger.warning("the preview delivery preference could not be read: %s", type(exc).__name__)
    return default_mode()


@dataclass(slots=True)
class HostCheck:
    """What one host answered a browser-shaped request with."""

    host: str
    role: str  # master | rendition | segment
    direct: bool
    reason: str


@dataclass(slots=True)
class Preview:
    """What the player is told at session start."""

    mode: str
    delivery: str  # direct | proxy | unavailable
    reason: str
    player_url: str
    proxy_template: str
    proxy_hosts: list[str] = field(default_factory=list)
    checked: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _header(headers: dict[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value.strip()
    return ""


def browser_may_read(result: FetchResult, origin: str) -> tuple[bool, str]:
    """Whether a browser on `origin` may read this response, and why not when it may not.

    Every hop counts: a browser follows a redirect only when the redirect itself carries the
    header, and reads the body only when the final response does.
    """
    if not result.status:
        return False, f"did not answer: {result.error}"
    responses = [*(hop.headers for hop in result.hops), result.headers]
    for headers in responses:
        allowed = _header(headers, "access-control-allow-origin")
        if allowed not in ("*", origin):
            shown = allowed or "no Access-Control-Allow-Origin header"
            return False, f"answers {shown} to {origin}"
    return True, "sends Access-Control-Allow-Origin"


def _mixed(url: str, origin: str) -> bool:
    return origin.startswith("https://") and url.startswith("http://")


async def _check(
    fetcher: Fetcher, url: str, role: str, origin: str, *, segment: bool = False
) -> tuple[HostCheck, FetchResult | None]:
    host = urlsplit(url).netloc or url
    if _mixed(url, origin):
        reason = f"an http:// {role} cannot be loaded by an https:// page ({origin})"
        return HostCheck(host=host, role=role, direct=False, reason=reason), None
    headers = {"Origin": origin}
    if segment:
        # The headers are what is measured; one kilobyte of the segment carries them.
        headers["Range"] = "bytes=0-1023"
    result = await fetcher.fetch(url, headers=headers)
    final_host = urlsplit(result.final_url or url).netloc or host
    direct, reason = browser_may_read(result, origin)
    return HostCheck(host=final_host, role=role, direct=direct, reason=reason), result


async def probe(url: str, origin: str) -> list[HostCheck]:
    """Ask the master, its first rendition and that rendition's first segment, as a browser."""
    checks: list[HostCheck] = []
    fetcher = Fetcher(timeout_s=PROBE_TIMEOUT_S)
    try:
        check, result = await _check(fetcher, url, "master", origin)
        checks.append(check)
        if result is None or not result.ok:
            return checks
        text, base = result.text, result.final_url
        if is_master(text):
            master = parse_master(text, base)
            if not master.variants:
                return checks
            check, result = await _check(
                fetcher, master.variants[0].resolved_uri, "rendition", origin
            )
            checks.append(check)
            if result is None or not result.ok:
                return checks
            text, base = result.text, result.final_url
        media = parse_media(text, base)
        if media.segments:
            first = media.segments[0]
            if first.map_uri:
                check, _ = await _check(fetcher, first.map_uri, "segment", origin, segment=True)
                checks.append(check)
            check, _ = await _check(fetcher, first.resolved_uri, "segment", origin, segment=True)
            checks.append(check)
        return checks
    finally:
        await fetcher.aclose()


def proxy_template(session_id: str) -> str:
    """The proxy URL for any stream URL: the player substitutes `{url}`, percent-encoded."""
    return f"/api/proxy?u={{url}}&session={session_id}"


async def plan(url: str, session_id: str) -> Preview:
    """How this session's preview reaches the stream, decided from what the stream answered."""
    from app.api.proxy import proxied

    mode = await active_mode()
    template = proxy_template(session_id)
    proxied_url = proxied(url) + f"&session={session_id}"
    if mode == PROXY:
        return Preview(
            mode=mode,
            delivery="proxy",
            reason="Settings: every preview request goes through StreamLens.",
            player_url=proxied_url,
            proxy_template=template,
        )

    origin = get_settings().site_origin
    try:
        checks = await asyncio.wait_for(probe(url, origin), timeout=PROBE_TIMEOUT_S * 2)
    except TimeoutError:
        checks = []
    except Exception as exc:  # the probe only configures the preview; it never stops a run
        logger.warning("preview delivery probe failed: %s", type(exc).__name__)
        checks = []
    refused = [c for c in checks if not c.direct]
    blocked = sorted({c.host for c in refused})
    checked = [asdict(c) for c in checks]

    if not checks:
        reason = "Not measured at start; the player loads directly and falls back per host."
    elif not refused:
        reason = "Every host checked lets a browser load it directly."
    else:
        reason = "; ".join(f"{c.role} host {c.host} {c.reason}" for c in refused) + "."

    if mode == DIRECT_ONLY and refused:
        return Preview(
            mode=mode,
            delivery="unavailable",
            reason=f"The browser cannot load this stream directly: {reason}",
            player_url=url,
            proxy_template=template,
            proxy_hosts=blocked,
            checked=checked,
        )
    master_refused = bool(checks) and not checks[0].direct
    return Preview(
        mode=mode,
        delivery="proxy" if master_refused and mode == DIRECT_FIRST else "direct",
        reason=reason,
        player_url=proxied_url if master_refused else url,
        proxy_template=template,
        proxy_hosts=blocked if mode == DIRECT_FIRST else [],
        checked=checked,
    )
