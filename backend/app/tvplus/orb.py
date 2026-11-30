"""The ORB channel catalogue: a fresh atoken, then one country's providers list.

ORB serves a country's whole channel list in one response — no environments, no pages — from
one of two regional hosts. Reading it is two calls, made in this order every time:

1. the token service issues a short-lived `atoken` against this deployment's service key. It
   answers `{"rsp": "ok", "atoken": {"value": "<token>", "expired": "<ISO-8601 time>"}}`; the
   token is `atoken.value`;
2. the providers endpoint answers the country's channels for a request carrying that token
   and the fixed device headers a server-side caller sends.

Only three fields of each entry are used: `service_id`, `name` and `default_url` (the playback
URL the analyzer reads). The channel number comes from `tune_info`, which carries the same
major number for every delivery type.

The service key and the token are credentials. The key is read from `backend/.env`; the token
lives in the request header and nowhere else. Neither is put in a URL the page sees, written to
a log or repeated in an error, and an error body that happens to quote the key has it removed.
Requests go through the shared `Fetcher`, so TLS verification and manual redirects behave as
they do for every other call the analyzer makes.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlencode

from app.config import get_settings
from app.net.fetcher import Fetcher, strip_component_suffix
from app.tvplus import catalogue as cat

US, EU = "US", "EU"
# ORB's region for each Dataplus group; group A reads from the US host, group B from the EU one.
REGION_BY_GROUP = {"A": US, "B": EU}

TOKEN_KEYS = ("atoken", "token", "access_token", "accesstoken")
# A bare string this long without whitespace, alone in a reply that names no token field, is
# taken as the token.
MIN_TOKEN_LENGTH = 20
# Inside an `atoken` object, the field that holds the token itself.
VALUE_KEYS = ("value", "token")
# A date is never a token: `atoken.expired` is one, and a long string without spaces too.
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


class OrbError(cat.CatalogueError):
    """ORB did not serve: the token service or the providers endpoint failed or answered oddly."""


def region(code: str) -> str:
    """The ORB region a country is read from."""
    return REGION_BY_GROUP[cat.served_by(code, cat.ORB).group]


def providers_url(code: str) -> str:
    """The providers URL for one country, as the page may see it: it carries no token."""
    settings = get_settings()
    country = cat.served_by(code, cat.ORB)
    base = settings.rba_orb_us_url if region(code) == US else settings.rba_orb_eu_url
    query = urlencode(
        {"country": country.code, "platform": cat.PLATFORM, "model": settings.rba_orb_model}
    )
    return f"{base}?{query}"


def token_url(code: str) -> str:
    """The token service URL. It carries the service key, so it is never shown or logged."""
    settings = get_settings()
    if not settings.rba_orb_service_key.strip():
        raise OrbError(
            "The ORB catalogue needs its service key: set RBA_ORB_SERVICE_KEY in backend/.env "
            "and restart the backend, or choose the Dataplus catalogue in Settings."
        )
    query = urlencode(
        {
            "ServiceId": settings.rba_orb_service_id,
            "ServiceKey": settings.rba_orb_service_key.strip(),
            "CountryCode": region(code),
            "ModelName": "",
            "ModelId": "",
            "DUID": "",
            "ExpiryDuration": settings.rba_orb_token_expiry_minutes,
        }
    )
    return f"{settings.rba_orb_token_url}?{query}"


def _scrubbed(text: str) -> str:
    """A response excerpt with the service key removed, should the service quote it back."""
    key = get_settings().rba_orb_service_key.strip()
    excerpt = text.strip().replace("\n", " ")[:200]
    return excerpt.replace(key, "<service key>") if key else excerpt


def _token_value(value: Any) -> str | None:
    """A token field's token: the string itself, or the `value` of an object such as
    `{"value": "<token>", "expired": "..."}`."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for key, inner in value.items():
            if str(key).lower() in VALUE_KEYS and isinstance(inner, str) and inner.strip():
                return inner.strip()
    return None


def _find_token(payload: Any) -> str | None:
    """The token, from a field named like one at any depth."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).lower() in TOKEN_KEYS:
                found = _token_value(value)
                if found:
                    return found
        for value in payload.values():
            found = _find_token(value)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_token(value)
            if found:
                return found
    return None


def _strings(payload: Any) -> list[str]:
    if isinstance(payload, str):
        return [payload]
    if isinstance(payload, dict):
        return [s for value in payload.values() for s in _strings(value)]
    if isinstance(payload, list):
        return [s for value in payload for s in _strings(value)]
    return []


def parse_token(body: str) -> str:
    """The atoken in the token service's reply. The reply's values are never repeated."""
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise OrbError(
            f"The ORB token service answered {len(body)} byte(s) that are not JSON."
        ) from exc
    if isinstance(payload, dict):
        status = payload.get("rsp")
        if isinstance(status, str) and status.strip().lower() != "ok":
            raise OrbError(f"The ORB token service answered rsp={status.strip()[:40]!r}.")
        issued = payload.get("atoken")
        if isinstance(issued, dict):
            token = _token_value(issued)
            if not token:
                raise OrbError(
                    "The ORB token service answered an atoken without a value "
                    f"(atoken keys: {sorted(str(k) for k in issued)})."
                )
            return token
    token = _find_token(payload)
    if token is None:
        # A token has no whitespace; a long sentence is an error message, never a token.
        long_strings = [
            s.strip()
            for s in _strings(payload)
            if len(s.strip()) >= MIN_TOKEN_LENGTH
            and not any(c.isspace() for c in s.strip())
            and not _TIMESTAMP.match(s.strip())
        ]
        if len(long_strings) == 1:
            token = long_strings[0]
    if not token:
        keys = sorted(payload) if isinstance(payload, dict) else type(payload).__name__
        raise OrbError(f"The ORB token service answered without a token (keys: {keys}).")
    return token


def _number(entry: dict[str, Any]) -> str:
    """The channel number: the first major number any delivery type in `tune_info` states."""
    tune = entry.get("tune_info")
    if isinstance(tune, dict):
        for delivery in tune.values():
            if isinstance(delivery, dict) and str(delivery.get("major") or "").strip():
                return str(delivery["major"]).strip()
    return ""


def parse_channels(body: str, code: str) -> tuple[list[cat.Channel], int]:
    """`rsp.connected[]` as channels, and how many entries carried no service id."""
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise OrbError(
            f"The ORB catalogue returned {len(body)} byte(s) that do not parse as JSON: {exc}."
        ) from exc
    rsp = payload.get("rsp") if isinstance(payload, dict) else None
    connected = rsp.get("connected") if isinstance(rsp, dict) else None
    if not isinstance(connected, list):
        keys = sorted(payload) if isinstance(payload, dict) else type(payload).__name__
        inner = sorted(rsp) if isinstance(rsp, dict) else None
        found = f"top-level keys: {keys}" + (f"; rsp keys: {inner}" if inner is not None else "")
        raise OrbError(f"The ORB catalogue response carries no rsp.connected list ({found}).")

    channels: list[cat.Channel] = []
    skipped = 0
    for entry in connected:
        if not isinstance(entry, dict) or not str(entry.get("service_id") or "").strip():
            skipped += 1
            continue
        channels.append(
            cat.Channel(
                number=_number(entry),
                service_id=str(entry["service_id"]).strip(),
                country=code.upper(),
                name=str(entry.get("name") or "").strip(),
                playback_url=strip_component_suffix(str(entry.get("default_url") or "").strip()),
                extra=[],
            )
        )
    return channels, skipped


async def fetch_channels(code: str) -> tuple[list[cat.Channel], int, str]:
    """Every channel ORB lists for one country, entries skipped, and the URL shown for it.

    A fresh token is requested for every read.
    """
    settings = get_settings()
    country = cat.served_by(code, cat.ORB)
    shown_url = providers_url(country.code)
    fetcher = Fetcher(
        timeout_s=settings.rba_orb_timeout_s,
        per_host_connections=settings.rba_per_host_connections,
    )
    try:
        issued = await fetcher.fetch(token_url(country.code), headers={"Cache-Control": "no-cache"})
        if issued.error is not None:
            raise OrbError(f"The ORB token service did not answer: {issued.error}.")
        if not issued.ok:
            body = _scrubbed(issued.text)
            raise OrbError(
                f"The ORB token service answered HTTP {issued.status}."
                + (f" It said: {body}" if body else "")
            )
        token = parse_token(issued.text)

        result = await fetcher.fetch(
            shown_url,
            headers={
                "X-Vd-Caller": settings.rba_orb_caller,
                "accept-encoding": "true",
                "Cache-Control": "true,no-cache",
                "duid": settings.rba_orb_duid,
                "guid": settings.rba_orb_guid,
                "smarttvclient": settings.rba_orb_smarttvclient,
                "atoken": token,
            },
        )
    finally:
        await fetcher.aclose()

    if result.error is not None:
        raise OrbError(f"The ORB catalogue did not answer: {result.error}.")
    if not result.ok:
        body = _scrubbed(result.text)
        raise OrbError(
            f"The ORB catalogue answered HTTP {result.status} for {country.code}."
            + (f" It said: {body}" if body else "")
        )
    channels, skipped = parse_channels(result.text, country.code)
    return channels, skipped, shown_url
