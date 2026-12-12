"""Command line interface.

    python -m app.cli analyse <url> --duration 5m --html out.html
    python -m app.cli diagnose <url>
    python -m app.cli rules --markdown > ../docs/RULES.md

The `analyse` command runs the same engine the Realtime, Aging and Bulk tabs run, so a
headless run and a UI run produce the same findings for the same stream.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from app.analysis.engine import AnalysisResult, AnalysisSession, SessionOptions
from app.analysis.rules import catalogue  # noqa: F401 — importing declares the catalogue.
from app.analysis.rules.base import Severity, registry
from app.config import get_thresholds

DURATION_PATTERN = re.compile(r"^(\d+(?:\.\d+)?)\s*([smh]?)$", re.IGNORECASE)

SEVERITY_MARK = {
    Severity.CRITICAL: "CRITICAL",
    Severity.ERROR: "ERROR   ",
    Severity.WARN: "WARN    ",
    Severity.INFO: "INFO    ",
    Severity.PASS: "PASS    ",
}


def parse_duration(value: str) -> float:
    """Accept `90`, `90s`, `5m` or `2h` and return seconds."""
    match = DURATION_PATTERN.match(value.strip())
    if not match:
        raise argparse.ArgumentTypeError(
            f"Duration {value!r} is not a number optionally followed by s, m or h"
        )
    amount = float(match.group(1))
    unit = match.group(2).lower() or "s"
    return amount * {"s": 1, "m": 60, "h": 3600}[unit]


async def _run_analysis(args: argparse.Namespace) -> AnalysisResult:
    check_sets: list[str] = ["baseline"]
    if args.check_set:
        check_sets += list(args.check_set)

    options = SessionOptions(
        duration_s=args.duration,
        ua_profile=args.ua_profile,
        check_sets=tuple(dict.fromkeys(check_sets)),
        renditions=tuple(args.rendition) if args.rendition else None,
        record_evidence=args.record_evidence,
        vpb_mode=args.vpb_mode,
        snapshot_mode=args.duration <= 300,
    )

    async def on_event(kind: str, payload: dict[str, Any]) -> None:
        if not args.verbose:
            return
        if kind == "finding":
            data = payload["data"]
            print(
                f"  {data['severity']:<8} {data['rule_id']:<9} {data['title']}",
                file=sys.stderr,
            )

    session = AnalysisSession(
        session_id="cli",
        playback_url=args.url,
        origin_url=args.origin_url,
        cdn_url=args.cdn_url,
        ssai_url=args.ssai_url,
        channel_name=args.channel_name,
        options=options,
        on_event=on_event,
    )
    return await session.run()


def _print_summary(result: AnalysisResult) -> None:
    verdict = result.verdict
    print()
    print("=" * 78)
    print(f"  {verdict.status.value}")
    print("=" * 78)
    print(f"  Primary root cause : {verdict.headline}")
    if verdict.owner_label:
        print(f"  Responsible party  : {verdict.owner_label}")
    if verdict.required_fix:
        print(f"  Required fix       : {verdict.required_fix}")
    print(f"  Risk score         : {verdict.risk_score}/100")
    if verdict.measured_rebuffer_ratio is not None:
        print(
            f"  Rebuffer ratio     : {verdict.measured_rebuffer_ratio:.3f} "
            f"(threshold {result.thresholds.rebuffer_ratio_threshold}) "
            f"on {verdict.worst_variant or 'the sampled rung'}"
        )
    print(
        f"  Window             : {verdict.window_seconds:.0f} s, "
        f"{verdict.playlists_checked} playlists, {verdict.segments_checked} segments"
    )
    print(f"  Incidents          : {verdict.incident_count} ({verdict.incident_seconds:.0f} s)")
    counts = ", ".join(f"{k} {v}" for k, v in verdict.counts.items() if v)
    print(f"  Findings           : {counts or 'none'}")
    print()

    for finding in result.findings:
        if finding.severity is Severity.PASS:
            continue
        print(f"  {SEVERITY_MARK[finding.severity]} {finding.rule.id:<9} {finding.rule.title}")
        print(f"           owner: {finding.owner.label}  x{finding.count}")
        print(f"           {finding.detail}")
        print(f"           fix: {finding.rule.fix}")
        print()

    if result.chains:
        print("  Stall correlation")
        for chain in result.chains[:10]:
            print(f"    {chain.describe()}")
        print()


def _cmd_analyse(args: argparse.Namespace) -> int:
    result = asyncio.run(_run_analysis(args))
    _print_summary(result)

    if args.json:
        Path(args.json).write_text(json.dumps(result.as_dict(), indent=2), encoding="utf-8")
        print(f"  JSON written to {args.json}")

    if args.html or args.pdf:
        from app.reports.render_html import render_report

        html = render_report(
            result,
            channel_name=args.channel_name or args.url,
            job_type="cli",
            urls={
                "playback_url": args.url,
                "origin_url": args.origin_url,
                "cdn_url": args.cdn_url,
                "ssai_url": args.ssai_url,
            },
        )
        if args.html:
            Path(args.html).write_text(html, encoding="utf-8")
            print(f"  HTML report written to {args.html}")
        if args.pdf:
            from app.reports.render_pdf import render_pdf_sync

            render_pdf_sync(html, Path(args.pdf))
            print(f"  PDF report written to {args.pdf}")

    return 0 if result.verdict.status.name == "NO_STREAM_SIDE_DEFECT" else 2


async def _run_diagnosis(args: argparse.Namespace) -> int:
    """Run a short session and print, per poll, exactly what segment sampling did.

    This exists for the one question the screen cannot answer on a host the analyzer is not
    running on: a session that polls playlists and samples nothing. It prints the resolved
    ladder, then one line per poll — HTTP status, segments listed, segments eligible,
    segments fetched — and any handler failure with its traceback.
    """
    session = AnalysisSession(
        session_id="diagnose",
        playback_url=args.url,
        options=SessionOptions(duration_s=args.duration, snapshot_mode=True),
    )

    print(f"Analysing {args.url} for {args.duration:.0f} s\n", file=sys.stderr)
    await session.run()

    for layer, context in session.layers.items():
        print(f"layer {layer.value}")
        print(f"  master          {context.master_final_url or '(none)'}")
        print(f"  renditions      {', '.join(context.targets) or '(none)'}")
        print(f"  samplers        {', '.join(context.samplers) or '(none)'}")
        print(f"  encrypted       {context.encrypted}")
        print(f"  playlist polls  {context.playlist_count}")
        print(f"  segments        {context.segment_count}")
        for poller in context.pollers:
            target = poller.target
            last = target.latest
            status = last.result.status if last else 0
            listed = len(last.playlist.segments) if last and last.playlist else 0
            report = session.sampling_reports.get(target.variant)
            print(
                f"    {target.variant:<18} HTTP {status:<4} listed={listed:<3} "
                f"polls={report.polls if report else 0:<4} "
                f"sampled={report.total_fetched if report else 0:<4} "
                f"handler failures={poller.failures}"
            )
            # A rung that is sampling normally explains nothing; the count speaks for it.
            if report and report.reason and report.total_fetched == 0:
                print(f"      reason: {report.reason}")
            if poller.last_failure:
                print("      last handler failure:")
                for line in poller.last_failure.strip().splitlines():
                    print(f"        {line}")
        print()

    state = session.sampling_state()
    print(f"segments sampled: {state['segments_sampled']}")
    if state["reason"]:
        print(f"nothing was sampled because: {state['reason']}")
    return 0 if state["segments_sampled"] else 1


def _cmd_diagnose(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    if not args.verbose:
        # One line per request buries the account this command exists to print.
        logging.getLogger("httpx").setLevel(logging.WARNING)
    return asyncio.run(_run_diagnosis(args))


def _cmd_rules(args: argparse.Namespace) -> int:
    rules = registry.all()
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "id": r.id,
                        "layer": r.layer,
                        "severity": r.severity.value,
                        "owner": r.owner.value,
                        "title": r.title,
                        "root_cause": r.root_cause,
                        "fix": r.fix,
                        "rebuffer_impact": r.rebuffer_impact.value,
                        "reference": r.reference,
                        "thresholds": list(r.thresholds),
                    }
                    for r in rules
                ],
                indent=2,
            )
        )
        return 0

    if not args.markdown:
        for rule in rules:
            print(f"{rule.id:<9} {rule.severity.value:<8} {rule.owner.value:<18} {rule.title}")
        return 0

    print("# Rule catalogue")
    print()
    print(
        f"{len(rules)} rules, generated from `backend/app/analysis/rules/catalogue.py` by "
        "`make rules`. Do not edit this file by hand."
    )
    print()
    print(
        "Every rule states the defect, the responsible owner, a single definite root-cause "
        "sentence and a single fix. The **Reference** column names the equivalent check in the "
        "market tools studied in [REFERENCE_TOOLS.md](REFERENCE_TOOLS.md)."
    )
    print()
    print(
        "**Rebuffer impact**: `direct`: the defect stops or starves playback on its own; "
        "`indirect`: it consumes headroom a player needs; `none`: it is a conformance or "
        "information finding."
    )
    print()

    groups: dict[str, list[Any]] = {}
    for rule in rules:
        groups.setdefault(rule.layer, []).append(rule)

    thresholds = get_thresholds().model_dump(mode="json")

    for layer in sorted(groups):
        print(f"## {layer}")
        print()
        print("| ID | Severity | Owner | Title | Impact | Thresholds | Reference |")
        print("|---|---|---|---|---|---|---|")
        for rule in groups[layer]:
            names = ", ".join(f"`{n}`" for n in rule.thresholds) or "n/a"
            print(
                f"| `{rule.id}` | {rule.severity.value} | {rule.owner.label} | {rule.title} | "
                f"{rule.rebuffer_impact.value} | {names} | {rule.reference or 'n/a'} |"
            )
        print()
        for rule in groups[layer]:
            print(f"#### `{rule.id}`: {rule.title}")
            print()
            print(f"**Root cause.** {rule.root_cause}")
            print()
            print(f"**Fix.** {rule.fix}")
            print()

    print("## Threshold defaults")
    print()
    print("| Threshold | Default |")
    print("|---|---|")
    for name, value in thresholds.items():
        print(f"| `{name}` | `{value}` |")
    print()
    return 0


async def _probe(args: argparse.Namespace) -> dict[str, Any]:
    """Ask CASCADA what the historical source depends on, and report what came back.

    Read-only: one channel-group GET and a few historical POSTs, made with the session this
    host already holds. Nothing is stored, and the session itself is never printed.
    """
    import datetime as dt

    from app.cascada import historical, providers
    from app.cascada.auth import resolve_auth
    from app.cascada.service import country_channels
    from app.config import get_settings
    from app.net.fetcher import Fetcher

    auth = await resolve_auth()
    report: dict[str, Any] = {"session": auth.describe().as_dict()}
    report["session"].pop("masked", None)

    mapping = await providers.provider_map(auth, refresh=True)
    report["provider_map"] = mapping.describe()

    listed = await country_channels(args.country)
    wanted: list[historical.HistoricalChannel] = []
    for channel in listed:
        chosen = mapping.resolve(channel.service_id).chosen
        if chosen is not None:
            wanted.append(
                historical.HistoricalChannel(
                    service_id=channel.service_id,
                    provider_name=chosen.provider_name,
                    cascada_name=chosen.channel_name or channel.name,
                    catalogue_name=channel.name,
                )
            )
        if len(wanted) >= args.sample:
            break
    report["catalogue"] = {"country": args.country, "listed": len(listed), "probed": len(wanted)}

    settings = get_settings()
    fetcher = Fetcher(timeout_s=max(settings.cascada_timeout_s, 120.0))
    try:
        today = dt.datetime.now(dt.UTC)
        windows = {
            "to_yesterday": historical.window_for(today),
            "to_today": historical.window_for(today + dt.timedelta(days=1)),
        }
        report["windows"] = {}
        for name, window in windows.items():
            found = await historical.post_days(wanted[:1], window, auth, fetcher)
            series = next(iter(found.values()), None)
            report["windows"][name] = {
                "requested": window.as_dict(),
                "epochs": window.epochs(),
                "returned_in_window": [d.isoformat() for d in series.returned] if series else [],
                "rows_outside_window": series.outside if series else 0,
                "days_with_data": series.days_with_data if series else 0,
                "other_categories": sorted({o["category"] for o in series.other}) if series else [],
            }
        report["batching"] = {}
        for size in (1, 10, 25, 50, 100):
            if size > len(wanted):
                break
            started = dt.datetime.now(dt.UTC)
            try:
                found = await historical.post_days(
                    wanted[:size], windows["to_yesterday"], auth, fetcher
                )
                outcome: dict[str, Any] = {
                    "channels_sent": size,
                    "channels_returned": len(found),
                    "seconds": round((dt.datetime.now(dt.UTC) - started).total_seconds(), 1),
                }
            except Exception as exc:
                outcome = {"channels_sent": size, "error": str(exc)}
            report["batching"][str(size)] = outcome
    finally:
        await fetcher.aclose()
    return report


def _cmd_secret_key(args: argparse.Namespace) -> int:
    """A new Fernet key for RBA_SECRETS_KEY. Printed once; keep it in backend/.env only."""
    from app.secret_store import generate_key

    print(generate_key())
    return 0


def _cmd_move_reports(args: argparse.Namespace) -> int:
    """Move report bytes out of the database into object storage (RBA_STORAGE_BACKEND)."""
    from app.reports.service import move_reports_to_storage

    async def run() -> tuple[int, int]:
        from app.db import session as db_session

        try:
            return await move_reports_to_storage()
        finally:
            await db_session.dispose()  # close the pool inside the loop that opened it

    moved, size = asyncio.run(run())
    print(f"moved {moved} report(s), {size / 1_048_576:.1f} MB, out of the database")
    return 0


def _cmd_create_database(args: argparse.Namespace) -> int:
    """Create DB_NAME when absent and confirm the migrations can build it; install.sh runs it."""
    from app.db import session as db_session

    check = asyncio.run(db_session.prepare_database())
    print(check.message, file=sys.stdout if check.ok else sys.stderr)
    return 0 if check.ok else 1


def _cmd_retention(args: argparse.Namespace) -> int:
    """Run one retention pass now and print what it removed."""
    from app.jobs import retention

    async def run() -> retention.PassResult:
        from app.db import session as db_session

        try:
            return await retention.run_pass(force=True)
        finally:
            await db_session.dispose()  # close the pool inside the loop that opened it

    result = asyncio.run(run())
    removed = ", ".join(f"{n} {kind}" for kind, n in sorted(result.removed.items())) or "nothing"
    print(f"retention {result.days} days: removed {removed}")
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    print(json.dumps(asyncio.run(_probe(args)), indent=2, ensure_ascii=False, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rba",
        description="StreamLens for Samsung TV Plus: headless analysis and rule catalogue.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    analyse = sub.add_parser("analyse", help="Analyse a channel and print the verdict")
    analyse.add_argument("url", help="Playback URL")
    analyse.add_argument("--origin-url", default=None)
    analyse.add_argument("--cdn-url", default=None)
    analyse.add_argument("--ssai-url", default=None)
    analyse.add_argument("--channel-name", default=None)
    analyse.add_argument("--duration", type=parse_duration, default=300.0, help="e.g. 5m, 2h, 90s")
    analyse.add_argument("--ua-profile", default="tizen5")
    analyse.add_argument("--check-set", action="append", default=None)
    analyse.add_argument("--rendition", action="append", default=None)
    analyse.add_argument("--vpb-mode", default=None, choices=["STRICT", "NORMAL", "OUTAGE_ONLY"])
    analyse.add_argument("--record-evidence", action="store_true")
    analyse.add_argument("--html", default=None, help="Write the HTML report here")
    analyse.add_argument("--pdf", default=None, help="Write the PDF report here")
    analyse.add_argument("--json", default=None, help="Write the raw result JSON here")
    analyse.add_argument("--verbose", "-v", action="store_true")
    analyse.set_defaults(func=_cmd_analyse)

    diagnose = sub.add_parser(
        "diagnose",
        help="Run a short session and print why segment sampling measured what it measured",
    )
    diagnose.add_argument("url", help="Playback URL")
    diagnose.add_argument("--duration", type=parse_duration, default=45.0, help="e.g. 45s, 2m")
    diagnose.add_argument("--verbose", "-v", action="store_true")
    diagnose.set_defaults(func=_cmd_diagnose)

    probe = sub.add_parser(
        "cascada-probe",
        help="Ask CASCADA what the historical source depends on: provider map, day window, "
        "batch size (read-only; never prints the session)",
    )
    probe.add_argument("--country", default="US")
    probe.add_argument("--sample", type=int, default=50, help="channels to probe with")
    probe.set_defaults(func=_cmd_probe)

    secret = sub.add_parser(
        "secret-key", help="Print a new RBA_SECRETS_KEY for encrypting stored secrets"
    )
    secret.set_defaults(func=_cmd_secret_key)

    move = sub.add_parser(
        "move-reports", help="Move report bytes from the database into object storage"
    )
    move.set_defaults(func=_cmd_move_reports)

    database = sub.add_parser(
        "create-database",
        help="Create DB_NAME when absent (and nothing else) and check the migrations can build it",
    )
    database.set_defaults(func=_cmd_create_database)

    keep = sub.add_parser("retention", help="Run one retention pass now")
    keep.set_defaults(func=_cmd_retention)

    rules = sub.add_parser("rules", help="Print the rule catalogue")
    rules.add_argument("--markdown", action="store_true", help="Render docs/RULES.md")
    rules.add_argument("--json", action="store_true")
    rules.set_defaults(func=_cmd_rules)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
