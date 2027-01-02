#!/usr/bin/env python3
"""Print the demand report of an AImart Parquet server: what agents asked for and were refused.

    python3 scripts/demand_report.py https://<workspace>--aimart-parquet.us-east.modal.run

The address is the first argument, else ``AIMART_PUBLIC_BASE_URL``. The admin token comes from
``AIMART_ADMIN_TOKEN``, else the macOS Keychain item ``aimart-admin-token`` (deploy/README.md,
"Demand report"), else a hidden prompt. It is sent only in the Authorization header, only over
https (or to this machine), and never to another address: a redirect is refused, since urllib
would repeat the header to wherever it points. Nothing here prints it, and a token holding a
line break, a space or any other character than plain letters, digits and punctuation is
refused before anything is sent (http.client's own refusal quotes the whole header).

The report holds agents' own words, so read it in a terminal of your own: never in a GitHub
Actions log, which is public for this repository.

Stdlib only, and Python 3.9 or later (macOS's own /usr/bin/python3 is 3.9), so it runs from a
checkout with no setup. Exit status: 0 the report was printed; 1 it could not be read (the
server answered 404, another error, or nothing); 2 no usable address or token.
"""

from __future__ import annotations

import datetime
import getpass
import http.client
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

KEYCHAIN_ITEM = "aimart-admin-token"
TIMEOUT_S = 30
OFF = "the report is off on this server, or the token is wrong"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# What each surface prefix means (demand.py's unknown_arguments).
WHERE = {
    "mcp": "MCP tool",
    "rest": "REST body of",
    "form": "upload form of",
    "query": "query string of",
}
FIELDS = {
    "output_format": "output_format (convert's export)",
    "options.format": "options.format (how to read the input)",
    "format": "format (preview and query results)",
}
CASE = " (case)"  # demand.py: a value the field offers, refused only for its capitals
# What became of a call to a paid feature (demand.py's payments), as the owner reads it.
PAID_WHERE = {"rest": "REST", "mcp": "MCP tool"}
OUTCOMES = {
    "quoted": "asked the price, sent no payment",
    "settled": "paid",
    "paid with credit": "paid with prepaid credit",
    "unavailable": "no payment service answered: not charged",
    "interrupted": "cut short mid-call, as when the caller goes away: result withheld",
}
REASONED = {
    "refused": "payment refused",
    "not charged": "the call failed: not charged",
    "settle failed": "the work ran, its payment failed: result withheld",
}
REASONS = {
    "insufficient_funds": "the wallet had too little USDC",
    "verify_error": "no payment service could check it",
    "settle_error": "the payment service did not answer",
    "no_matching_requirement": "not the price, network or payee quoted",
    "unreadable_payment": "the payment could not be read",
    "x402_v1": "an x402 version 1 payment, which is not taken",
    "x402_v1_header": "an x402 version 1 payment, which is not taken",
    "invalid_request": "the request itself was invalid",
    "internal_error": "a crash in the service",
    "http_499": "the caller went away before its answer",
    "client_disconnected": "the caller went away before its turn came",
    "busy": "the service was full",
    "timeout": "it took too long",
    "settlement_pending": "sent but not confirmed: look the transaction up",
    "credit_key_refused": "not a credit key this service knows, or a cancelled one",
    "not_enough_credit": "the credit had run out, or its payment had not arrived",
    "credit_error": "the credit could not be charged",
}


class ReportError(Exception):
    """Why the report could not be read, in words for the owner (never the token)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib then raises the 3xx as an HTTPError


def base_url(argv: list[str]) -> str:
    """The server's address, without a trailing slash or a pasted '/v1/demand'."""
    given = (argv[0] if argv else os.environ.get("AIMART_PUBLIC_BASE_URL", "")).strip()
    given = given.rstrip("/")
    if given.endswith("/v1/demand"):
        given = given[: -len("/v1/demand")]
    if not given:
        raise ReportError(
            "Give the server's address, e.g. "
            "python3 scripts/demand_report.py https://<workspace>--aimart-parquet.us-east.modal.run"
        )
    parts = urllib.parse.urlsplit(given)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ReportError(f"{given} is not a web address (https://...).")
    if parts.scheme != "https" and parts.hostname not in LOCAL_HOSTS:
        raise ReportError(
            f"Use the https:// address: the token must not cross the internet unencrypted ({given})."
        )
    return given


def keychain_token() -> str | None:
    """The token from the macOS Keychain, or None. Its output is never shown."""
    if sys.platform != "darwin" or shutil.which("security") is None:
        return None
    try:
        found = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-w"],
            capture_output=True,
            text=True,
            timeout=120,  # the Keychain may ask the owner to allow it first
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    token = found.stdout.strip() if found.returncode == 0 else ""
    return token or None


def admin_token() -> str:
    """AIMART_ADMIN_TOKEN, else the Keychain, else a hidden prompt; refused, never shown, when
    it cannot go in a header as it is (``usable``)."""
    token = os.environ.get("AIMART_ADMIN_TOKEN", "").strip()
    if token:
        return usable(token, "AIMART_ADMIN_TOKEN")
    token = keychain_token() or ""
    if token:
        return usable(token, f"The Keychain item {KEYCHAIN_ITEM}")
    try:
        token = getpass.getpass("Admin token (what you type is hidden): ").strip()
    except (EOFError, KeyboardInterrupt):
        token = ""
    if not token:
        raise ReportError(
            "No admin token: set AIMART_ADMIN_TOKEN, keep it in the Keychain, or type it."
        )
    return usable(token, "The token you typed")


def usable(token: str, source: str) -> str:
    """``token`` when it is one line of visible ASCII, as every token this service makes is.

    Anything else inside it was pasted with it. A line break used to reach http.client, which
    refuses such a header with a ValueError quoting the whole value, and Python printed that
    traceback: the token, in the terminal or in the chat that ran the script (review
    2026-12-02). Refused here, with what is wrong and never the token.
    """
    if all("!" <= ch <= "~" for ch in token):
        return token
    if any(ch in "\r\n" for ch in token):
        problem = "a line break"
    elif any(ch.isspace() for ch in token):
        problem = "a space"
    elif any(ch < " " or ch == "\x7f" for ch in token):
        problem = "a control character"
    else:
        problem = "a character other than plain letters, digits and punctuation"
    raise ReportError(
        f"{source} holds {problem} inside it, so it was not used (nor shown): set it to the "
        f"token alone, on one line. It has {len(token)} characters."
    )


def fetch(base: str, token: str) -> dict[str, Any]:
    """GET <base>/v1/demand with the token in its header, never in the address."""
    request = urllib.request.Request(  # noqa: S310 - base_url allows only https (or this machine)
        f"{base}/v1/demand",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "aimart-demand-report/1",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT_S) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        exc.close()  # its body is not read: free the connection
        if exc.code == 404:
            raise ReportError(f"{base} answered 404: {OFF}.") from None
        if 300 <= exc.code < 400:
            raise ReportError(
                f"{base} answered with a redirect ({exc.code}); check the address."
            ) from None
        raise ReportError(f"{base} answered HTTP {exc.code}; try again in a minute.") from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ReportError(f"Could not reach {base}: {reason}") from None
    except (ValueError, http.client.HTTPException) as exc:
        # http.client's refusal of a header value quotes the whole value, the token: only the
        # error's type is shown (usable() refuses such a token first).
        raise ReportError(
            f"Could not ask {base} ({type(exc).__name__}); check the address and the token."
        ) from None
    try:
        report = json.loads(body)
    except ValueError:
        report = None
    if not isinstance(report, dict):
        raise ReportError(f"{base} did not answer with a demand report.")
    return report


def _safe(text: object) -> str:
    """Text as one printable line: agents wrote it, and a terminal obeys control characters."""
    return "".join(ch if ch.isprintable() else " " for ch in str(text)).strip()


def _counts(value: object) -> list[tuple[str, int]]:
    """A counter, most counted first, then by name."""
    if not isinstance(value, dict):
        return []
    pairs = [
        (_safe(k), n) for k, n in value.items() if isinstance(n, int) and not isinstance(n, bool)
    ]
    return sorted(pairs, key=lambda pair: (-pair[1], pair[0]))


def _groups(value: object) -> list[tuple[str, list[tuple[str, int]]]]:
    """Counters by group, the most counted group first."""
    if not isinstance(value, dict):
        return []
    groups = [(_safe(name), _counts(counts)) for name, counts in value.items()]
    return sorted(groups, key=lambda group: (-sum(n for _, n in group[1]), group[0]))


def _lines(pairs: list[tuple[str, int]], indent: str = "  ") -> list[str]:
    return [f"{indent}{n:>6}  {name}" for name, n in pairs] or [f"{indent}nothing yet"]


def _when(at: object) -> str:
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return "(no time)"
    moment = datetime.datetime.fromtimestamp(at, tz=datetime.timezone.utc)  # noqa: UP017 - 3.9
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def _value(name: str) -> str:
    """A refused format value as the owner reads it."""
    if name.endswith(CASE):
        offered = name[: -len(CASE)]
        return f"{offered}, sent with capital letters: offered, but taken only as {offered}"
    return name


def _where(surface: str) -> str:
    kind, _, place = surface.partition(":")
    return f"{WHERE[kind]} {place}" if kind in WHERE and place else surface


def _paid_where(surface: str) -> str:
    kind, _, place = surface.partition(":")
    return f"{PAID_WHERE[kind]} {place}" if kind in PAID_WHERE and place else surface


def _outcome(key: str) -> str:
    """What became of a paid call, from its counter key ('refused: insufficient_funds')."""
    if key in OUTCOMES:
        return OUTCOMES[key]
    kind, sep, reason = key.partition(": ")
    if not sep or kind not in REASONED:
        return key
    why = REASONS.get(reason)
    if why is None and reason.startswith("http_"):
        why = f"answered HTTP {reason[len('http_') :]}"
    return f"{REASONED[kind]}: {reason}" + (f" ({why})" if why else "")


def _section(title: str, report: dict[str, Any], key: str, body: list[str]) -> list[str]:
    if key not in report:
        body = ["  (this server's version does not report these yet)"]
    return ["", title, *body]


def _requests(report: dict[str, Any]) -> list[str]:
    recent = [r for r in report.get("capability_requests_recent") or [] if isinstance(r, dict)]
    recent.sort(
        key=lambda r: r.get("at") if isinstance(r.get("at"), (int, float)) else 0, reverse=True
    )
    total = report.get("capability_requests_total", len(recent))
    days = report.get("request_retention_days")
    kept = f"; each kept {days} days" if days else ""
    lines = [
        "",
        f"What agents asked for in their own words ({total} in all; the {len(recent)} most recent "
        f"below, newest first{kept}):",
    ]
    for request in recent:
        lines.append(f"  {_when(request.get('at'))}  {_safe(request.get('task') or '(no task)')}")
        details = []
        formats = request.get("input_formats")
        if isinstance(formats, list) and formats:
            details.append("formats: " + ", ".join(_safe(f) for f in formats))
        if request.get("desired_output"):
            details.append(f"wants: {_safe(request['desired_output'])}")
        price = request.get("max_price_usd")
        if isinstance(price, (int, float)) and not isinstance(price, bool):
            details.append(f"would pay up to ${price:g} a call")
        volume = request.get("calls_per_month")
        if isinstance(volume, int) and not isinstance(volume, bool):
            details.append(f"about {volume:,} calls a month")
        if request.get("agent"):
            details.append(f"agent: {_safe(request['agent'])}")
        if details:
            lines.append("      " + "; ".join(details))
    if not recent:
        lines.append("  nothing yet")
    return lines


def summary(report: dict[str, Any], base: str) -> str:
    """The report in plain English, sorted, for the owner's terminal."""
    since = report.get("since")
    lines = [f"Demand report for {base}"]
    if isinstance(since, (int, float)) and not isinstance(since, bool):
        lines.append(f"Counting since {_when(since)[:10]} (UTC).")
    kept = report.get("kept_across_restarts")
    if kept is True:
        lines.append("The counts are kept across restarts and deploys.")
    elif kept is False:
        lines.append("The counts start again whenever the server restarts.")

    paid = []
    for surface, counts in _groups(report.get("payments")):
        shown = [(_outcome(key), n) for key, n in counts]
        paid += [f"  {_paid_where(surface)}", *_lines(shown, "    ")]
    lines += _section(
        "Calls to paid features, by what became of them (an agent that pays asks the price "
        "first, so each payment also counts once as asking it):",
        report,
        "payments",
        paid or ["  nothing yet"],
    )
    lines += _section(
        "File types refused (conversions turned down for the file's type):",
        report,
        "unsupported_formats",
        _lines(_counts(report.get("unsupported_formats"))),
    )
    unknown = []
    for surface, counts in _groups(report.get("unknown_arguments")):
        unknown += [f"  {_where(surface)}", *_lines(counts, "    ")]
    lines += _section(
        "Unknown argument names: what agents sent that the service does not take there "
        "(the names only, never what they held), by where they sent them:",
        report,
        "unknown_arguments",
        unknown or ["  nothing yet"],
    )
    refused = []
    for field, counts in _groups(report.get("refused_values")):
        shown = [(_value(name), n) for name, n in counts]
        refused += [f"  {FIELDS.get(field, field)}", *_lines(shown, "    ")]
    lines += _section(
        "Format values refused, by field:",
        report,
        "refused_values",
        refused or ["  nothing yet"],
    )
    chosen = _counts(report.get("output_formats"))
    total = sum(n for _, n in chosen)
    exports = [
        f"  {n:>6}  {'parquet only (no export)' if name == 'parquet' else name}"
        f"  ({100 * n / total:.0f}%)"
        for name, n in chosen
    ]
    lines += _section(
        # Counted when a conversion finishes, before its payment settles (demand.py): a call
        # whose settlement then failed counts too, so not "successful" or "paid".
        f"Export formats asked for by conversions that ran ({total} in all, counted before "
        "each payment settled):",
        report,
        "output_formats",
        exports or ["  nothing yet"],
    )
    lines += _requests(report)
    limit = report.get("key_limit")
    outcomes = report.get("outcome_limit")
    past = f", and any past the first {limit} of a list" if limit else ""
    if past and outcomes:
        past += f" ({outcomes} for a paid feature's outcomes)"
    lines += [
        "",
        '"(other)" counts names, values or payment reasons too long or too unusual to keep'
        + past
        + ".",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        base = base_url(args)
        token = admin_token()
    except ReportError as exc:
        print(exc, file=sys.stderr)
        return 2
    try:
        report = fetch(base, token)
    except ReportError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(summary(report, base))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
