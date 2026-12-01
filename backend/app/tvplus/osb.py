"""The OSB channel catalogue: a fresh atoken, the content list, then its latest schedule zip.

OSB serves a country's whole channel list — no environments, no pages — from one of two
regional hosts (group A countries from the US host, group B from the EU one). Reading it is
three calls, made in this order every time:

1. the token service issues a short-lived `atoken` against this deployment's service key. It
   answers `{"rsp": "ok", "atoken": {"value": "<token>", "expired": "<ISO-8601 time>"}}`; the
   token is `atoken.value`;
2. `GET <host>/ontv/connected/channel/v2/all_content_list?country=<CC>`, with that token and
   the fixed device headers, answers `rsp.schedule_url[]`: zip files with a `starttime`;
3. the zip with the latest `starttime` holds one JSON file, `rsp.providers[].channel[]`.

Of each channel only `service_id`, `name`, and the **first** `content[]` entry's `content_uri`
(the playback URL, `|COMPONENT=HLS` removed) and `drm` are used. A channel's `content` lists
one entry per programme and they share the stream, so the first is the channel's. `drm` is `{}`
for a clear channel and names the licence server and `type` (e.g. `widevine`) for a protected
one; only the fact and the type are kept, never the licence URL. The feed carries no channel
number.

The service key and the token are credentials. The key is read from `backend/.env`; the token
lives in the request header and nowhere else. Neither is put in a URL the page sees, written to
a log or repeated in an error, and an error body that happens to quote the key has it removed.
Requests go through the shared `Fetcher`, so TLS verification and manual redirects behave as
they do for every other call the analyzer makes.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

from app.config import get_settings
from app.net.fetcher import Fetcher, strip_component_suffix
from app.tvplus import catalogue as cat

US, EU = "US", "EU"
# OSB's region for each Dataplus group; group A reads from the US host, group B from the EU one.
REGION_BY_GROUP = {"A": US, "B": EU}

TOKEN_KEYS = ("atoken", "token", "access_token", "accesstoken")
# A bare string this long without whitespace, alone in a reply that names no token field, is
# taken as the token.
MIN_TOKEN_LENGTH = 20
# Inside an `atoken` object, the field that holds the token itself.
VALUE_KEYS = ("value", "token")
# A date is never a token: `atoken.expired` is one, and a long string without spaces too.
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


class OsbError(cat.CatalogueError):
    """OSB did not serve: the token service or the providers endpoint failed or answered oddly."""


def region(code: str) -> str:
    """The OSB region a country is read from."""
    return REGION_BY_GROUP[cat.served_by(code, cat.OSB).group]


def content_list_url(code: str) -> str:
    """The content list for one country, as the page may see it: it carries no token."""
    settings = get_settings()
    country = cat.served_by(code, cat.OSB)
    base = (
        settings.rba_osb_us_content_url if region(code) == US else settings.rba_osb_eu_content_url
    )
    return f"{base}?{urlencode({'country': country.code})}"


def token_url(code: str) -> str:
    """The token service URL. It carries the service key, so it is never shown or logged."""
    settings = get_settings()
    if not settings.rba_osb_service_key.strip():
        raise OsbError(
            "The OSB catalogue needs its service key: set RBA_OSB_SERVICE_KEY in backend/.env "
            "and restart the backend, or choose the Dataplus catalogue in Settings."
        )
    query = urlencode(
        {
            "ServiceId": settings.rba_osb_service_id,
            "ServiceKey": settings.rba_osb_service_key.strip(),
            "CountryCode": region(code),
            "ModelName": "",
            "ModelId": "",
            "DUID": "",
            "ExpiryDuration": settings.rba_osb_token_expiry_minutes,
        }
    )
    return f"{settings.rba_osb_token_url}?{query}"


def _scrubbed(text: str) -> str:
    """A response excerpt with the service key removed, should the service quote it back."""
    key = get_settings().rba_osb_service_key.strip()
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
        raise OsbError(
            f"The OSB token service answered {len(body)} byte(s) that are not JSON."
        ) from exc
    if isinstance(payload, dict):
        status = payload.get("rsp")
        if isinstance(status, str) and status.strip().lower() != "ok":
            raise OsbError(f"The OSB token service answered rsp={status.strip()[:40]!r}.")
        issued = payload.get("atoken")
        if isinstance(issued, dict):
            token = _token_value(issued)
            if not token:
                raise OsbError(
                    "The OSB token service answered an atoken without a value "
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
        raise OsbError(f"The OSB token service answered without a token (keys: {keys}).")
    return token


def _object(payload: Any, what: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise OsbError(f"The OSB {what} is a {type(payload).__name__}, not an object.")
    return payload


def _rsp(body: str | bytes, what: str) -> dict[str, Any]:
    """`rsp` of an OSB reply, refused unless `stat` (when present) is ok."""
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise OsbError(
            f"The OSB {what} returned {len(body)} byte(s) that do not parse as JSON."
        ) from exc
    rsp = payload.get("rsp") if isinstance(payload, dict) else None
    if not isinstance(rsp, dict):
        keys = sorted(payload) if isinstance(payload, dict) else type(payload).__name__
        raise OsbError(f"The OSB {what} carries no rsp object (keys: {keys}).")
    stat = rsp.get("stat")
    if isinstance(stat, str) and stat.strip().lower() != "ok":
        raise OsbError(f"The OSB {what} answered stat={stat.strip()[:40]!r}.")
    return rsp


def _start(entry: dict[str, Any]) -> datetime | None:
    text = str(entry.get("starttime") or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_schedule(body: str | bytes) -> str:
    """The URL of the schedule zip with the latest `starttime` in the content list."""
    rsp = _rsp(body, "content list")
    entries = [
        e
        for e in (rsp.get("schedule_url") or [])
        if isinstance(e, dict) and str(e.get("url") or "").strip()
    ]
    if not entries:
        raise OsbError("The OSB content list names no schedule zip (rsp.schedule_url is empty).")
    dated = [(when, e) for e in entries if (when := _start(e)) is not None]
    latest = max(dated, key=lambda pair: pair[0])[1] if dated else entries[-1]
    return str(latest["url"]).strip()


def read_schedule_zip(data: bytes) -> bytes:
    """The JSON file inside a schedule zip, refused unread when it is larger than allowed."""
    limit = get_settings().rba_osb_schedule_max_bytes
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [m for m in archive.infolist() if not m.is_dir()]
            jsons = [m for m in members if m.filename.lower().endswith(".json")]
            chosen = jsons[0] if jsons else (members[0] if len(members) == 1 else None)
            if chosen is None:
                names = [m.filename for m in members][:5]
                raise OsbError(f"The OSB schedule zip holds no JSON file (members: {names}).")
            if chosen.file_size > limit:
                raise OsbError(
                    f"The OSB schedule {chosen.filename} unpacks to {chosen.file_size} bytes, "
                    f"over the {limit}-byte limit (RBA_OSB_SCHEDULE_MAX_BYTES)."
                )
            return archive.read(chosen)
    except zipfile.BadZipFile as exc:
        raise OsbError(f"The OSB schedule is not a readable zip ({len(data)} bytes).") from exc


def _drm(entry: dict[str, Any]) -> tuple[bool, str]:
    """Whether a content entry is protected, and its system. `{}` is a clear channel."""
    drm = entry.get("drm")
    if not isinstance(drm, dict):
        return False, ""
    system = str(drm.get("type") or "").strip()
    protected = bool(system or str(drm.get("license_url") or "").strip())
    return protected, system


def parse_content(body: str | bytes, code: str) -> tuple[list[cat.Channel], int]:
    """`rsp.providers[].channel[]` as channels, and how many entries carried no service id."""
    rsp = _rsp(body, "schedule")
    providers = rsp.get("providers")
    if not isinstance(providers, list):
        raise OsbError(f"The OSB schedule carries no rsp.providers list (rsp keys: {sorted(rsp)}).")
    channels: list[cat.Channel] = []
    skipped = 0
    for provider in providers:
        listed = provider.get("channel") if isinstance(provider, dict) else None
        for entry in listed if isinstance(listed, list) else []:
            if not isinstance(entry, dict) or not str(entry.get("service_id") or "").strip():
                skipped += 1
                continue
            contents = entry.get("content")
            first = next(
                (
                    c
                    for c in (contents if isinstance(contents, list) else [])
                    if isinstance(c, dict) and str(c.get("content_uri") or "").strip()
                ),
                None,
            )
            url = strip_component_suffix(str(first["content_uri"]).strip()) if first else ""
            protected, system = _drm(first) if first else (False, "")
            channels.append(
                cat.Channel(
                    number="",
                    service_id=str(entry["service_id"]).strip(),
                    country=code.upper(),
                    name=str(entry.get("name") or "").strip(),
                    playback_url=url,
                    extra=[],
                    drm=protected,
                    drm_system=system,
                )
            )
    return channels, skipped


async def fetch_channels(code: str) -> tuple[list[cat.Channel], int, str]:
    """Every channel OSB lists for one country, entries skipped, and the URL shown for it.

    A fresh token is requested for every read.
    """
    settings = get_settings()
    country = cat.served_by(code, cat.OSB)
    shown_url = content_list_url(country.code)
    fetcher = Fetcher(
        timeout_s=settings.rba_osb_timeout_s,
        per_host_connections=settings.rba_per_host_connections,
    )
    try:
        issued = await fetcher.fetch(token_url(country.code), headers={"Cache-Control": "no-cache"})
        if issued.error is not None:
            raise OsbError(f"The OSB token service did not answer: {issued.error}.")
        if not issued.ok:
            body = _scrubbed(issued.text)
            raise OsbError(
                f"The OSB token service answered HTTP {issued.status}."
                + (f" It said: {body}" if body else "")
            )
        token = parse_token(issued.text)

        listed = await fetcher.fetch(
            shown_url,
            headers={
                "atoken": token,
                "duid": settings.rba_osb_duid,
                "smarttvclient": settings.rba_osb_smarttvclient,
                "Cache-Control": settings.rba_osb_cache_control,
                "X-Vd-Caller": settings.rba_osb_caller,
            },
        )
        if listed.error is not None:
            raise OsbError(f"The OSB content list did not answer: {listed.error}.")
        if not listed.ok:
            body = _scrubbed(listed.text)
            raise OsbError(
                f"The OSB content list answered HTTP {listed.status} for {country.code}."
                + (f" It said: {body}" if body else "")
            )
        zip_url = parse_schedule(listed.body)

        schedule = await fetcher.fetch(zip_url)
    finally:
        await fetcher.aclose()

    zip_path = urlsplit(zip_url).path.rsplit("/", 1)[-1] or zip_url
    if schedule.error is not None:
        raise OsbError(f"The OSB schedule {zip_path} did not download: {schedule.error}.")
    if not schedule.ok:
        raise OsbError(f"The OSB schedule {zip_path} answered HTTP {schedule.status}.")
    channels, skipped = parse_content(read_schedule_zip(schedule.body), country.code)
    return channels, skipped, shown_url
