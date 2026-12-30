"""Demand signals: what agents asked for, what they were refused, and what they chose.

Six signals, all free to the caller and costing nothing to run (structured log lines, which the
host keeps, and the counters behind ``GET /v1/demand``):

* ``unsupported_format``: a conversion refused for its file type. Only the extension is kept,
  never the content or the full name.
* ``unknown_arguments``: a paid call refused, before its price was quoted, for an argument, a
  body field, a form part or a query parameter the service does not take there. Only the
  names, never their values, at most ``MAX_NAMES`` a call; a name that does not look like one
  is kept as "(other)".
* ``refused_value``: a format field (convert's ``output_format``, ``options.format``, preview's
  and query's ``format``) refused for its value. The value is kept lowercased only when it
  looks like a format name, else as "(other)"; no other field's value is ever kept. A value
  the field offers, refused only for its capitals ('CSV'), is kept as 'csv (case)': lowercased
  alone it read as a refusal of a format the service offers.
* ``output_format``: what each conversion that ran asked for ("parquet": no export), so the
  share of conversions that want each export shows. Counted when the conversion finishes,
  before its payment settles: a call whose settlement then fails, or whose client has gone,
  counts too (AGENTS.md, known gaps).
* ``capability_request``: an agent says, in its own words, what it needed and what it would
  pay, through the free ``request_capability`` tool or ``POST /v1/feedback``.
* ``payment``: what became of each request to a paid REST route or MCP tool (``OUTCOMES``):
  quoted, refused and why, not charged and why, settlement failed and why, settled, or paid
  with prepaid credit. A reason is
  kept only as a code ('insufficient_funds'), else "(other)" (``payment_reason``): never the
  payment or the payer, and a reason that holds an unbroken address, key or transaction hash,
  or an amount of 5 or more digits, is "(other)". Without it, a quiet week could
  not tell agents that stopped calling from agents whose payments were refused: a refused
  payment was a 402 like any quote (2026-12-11). A quote is counted but not logged: it is most
  of the traffic, and each REST one is already its access-log line.

Until 0.4.0 only the first and the fifth were counted, in memory. What a paid call was refused
for stayed invisible (the access log holds no argument names, and an MCP refusal is logged as
"/mcp 200"), and every deploy emptied the report: after 0.3.0's (2026-12-01) it showed nothing.

Every counter holds at most ``MAX_KEYS`` keys (a paid route's or tool's outcomes
``MAX_OUTCOMES``); later keys are counted as "(other)", so callers cannot grow it. Recording
never raises and never changes a response: each recorder is wrapped (``_never_raises``) and a
failure is logged by its type alone, never with the values.

Kept across restarts and deploys when the deployment names a folder that outlives the instance,
``AIMART_DEMAND_STATE_DIR`` (on Modal ``/artifacts/.demand``, on the Volume, a dot-folder no
listing of the store reads): the counts, ``since`` and the recent requests live in its
``state.json``. The setting decides, not the store's type: Cloud Run's local disk is the
instance's memory, bucket or not, and until 2026-12-02 any local store kept the file and the
report said "kept across restarts and deploys" there too. Loaded at startup (refused over
``MAX_STATE_BYTES``), saved atomically (a temporary file, then ``os.replace``) at most every
``SAVE_INTERVAL_S`` while something changed, and once more at shutdown (the app's lifespan
calls ``flush``); a temporary file that a killed container left behind is deleted once it is
``ORPHAN_AGE_S`` old. A request's text is deleted ``RETENTION_DAYS`` days after it was sent, by
the running service; the counts hold only names, sanitized format values and payment outcome
codes, and are kept. A
missing file starts the report; an unusable one starts it again, with one WARNING that names
the problem and never the content. Without the setting the report stays in memory.

Read it with ``scripts/demand_report.py`` (``GET /v1/demand``, behind ``AIMART_ADMIN_TOKEN``), or
the log lines on the host (``jsonPayload.msg="demand_signal"``), which are the other record.
"""

from __future__ import annotations

import contextlib
import functools
import itertools
import json
import logging
import os
import re
import secrets
import string
import tempfile
import threading
import time
from collections import Counter, deque
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aimart_parquet.redact import redact

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

log = logging.getLogger("aimart.demand")

_EXTENSION = re.compile(r"\.[a-z0-9]{1,10}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_RECENT_REQUESTS = 200

OTHER = "(other)"
MAX_KEYS = 500  # keys in one counter; later keys are counted as OTHER
# Outcomes kept for one paid route or tool; later ones are counted as OTHER. A few happen (four
# without a reason, and the reasons met), and the file's size bound counts on so few.
MAX_OUTCOMES = 100
MAX_NAMES = 10  # names recorded from one refused call
MAX_READ = 4_000  # characters read of a text an agent sends, which can be megabytes
RETENTION_DAYS = 30  # how long a capability request's text is kept
SAVE_INTERVAL_S = 5.0
STATE_FILE = "state.json"
STATE_VERSION = 1  # a future format must stay readable here, or a rollback starts afresh
# Over three times the largest file this release writes (5.0 MB: 200 requests of the longest
# texts in astral characters, which JSON writes as 12 bytes each, and every counter full, the
# payments table's included; test_demand_state.py builds it). A larger one is refused unread
# (``_read``).
MAX_STATE_BYTES = 16 * 1024 * 1024
ORPHAN_AGE_S = 300.0  # a save's temporary file this old is no save in progress
ORPHAN_CHECK_S = 60.0  # how often flush looks for one
CASE = " (case)"  # marks a value the field offers, refused only for its capitals
# The fields whose refused value is recorded: they name a format, never the caller's data.
FORMAT_FIELDS = frozenset({"output_format", "options.format", "format"})
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,40}")
_VALUE = re.compile(r"[a-z0-9_.+-]{1,20}")
_SURFACE = re.compile(r"[a-z]{1,8}:[A-Za-z0-9_./ -]{1,64}")
_QUOTED = re.compile(r"'([^']*)'")  # the values in a literal or enum error's ctx['expected']
_KEYS = frozenset({"(none)", OTHER})  # extension_of's keys that are no extension
_MAX_ERRORS = 100  # validation errors read from one refusal: pydantic lists every one
_MAX_LISTED = 10_000  # a refusal with more is not listed again (invalid_fields)
_TMP_PREFIX, _TMP_SUFFIX = ".state-", ".tmp"  # _replace's temporary file
_DAY_S = 86_400

# What became of a request to a paid route or tool (``payment``). Each is the start of a counter
# key; the last three name a reason after ": " ('refused: insufficient_funds').
QUOTED = "quoted"  # sent no payment: answered with the price (REST 402, MCP PaymentRequired)
SETTLED = "settled"  # paid: the facilitator settled it
CREDIT = "paid with credit"  # paid: charged to prepaid credit (credit/)
UNAVAILABLE = "unavailable"  # no facilitator could quote or verify (503): nothing charged
INTERRUPTED = "interrupted"  # cut short by a cancellation (the caller left): result withheld
REFUSED = "refused"  # a payment came and was refused before the work: nothing charged
NOT_CHARGED = "not charged"  # a payment came, but the call failed or was invalid: not settled
SETTLE_FAILED = "settle failed"  # the work ran and its settlement failed: its result withheld
OUTCOMES = (
    QUOTED,
    SETTLED,
    CREDIT,
    UNAVAILABLE,
    INTERRUPTED,
    REFUSED,
    NOT_CHARGED,
    SETTLE_FAILED,
)
_REASONED = (REFUSED, NOT_CHARGED, SETTLE_FAILED)
# A reason's shape: x402's codes, the facilitators' and the service's own fit it (the longest
# is 85 characters, the longest word 13, the most digits in a word 4: 'eip2612', '2612'), and
# none holds a run of 6 hex digits with a digit in it, nor of 8 ('cap_exceeded' holds 'ceeded').
# An address or a hash is such a run, a base58 key one word of 32 or more characters, an amount
# a word of 5 or more digits: each makes the reason "(other)".
_REASON = re.compile(r"[a-z][a-z0-9_]{1,95}")
_REASON_WORD = 16  # characters in one '_'-separated word
_REASON_DIGITS = 4  # digits in one word ('permit2_2612_amount_mismatch')
_REASON_HEX_LETTERS = 8  # hex letters alone in a row: words reach 7 ('defaced', 'succeeded')
_REASON_HEX = re.compile(r"[0-9a-f]{6,}")
_SURFACE_HEX = re.compile(r"[0-9a-f]{12,}")  # an address or a hash: in no surface the service names


def _never_raises[**P](record: Callable[P, None]) -> Callable[P, None]:
    """A recorder that can never fail the call it records: a failure is logged by its type.

    The signals are recorded on the refusal paths of paid calls, before the price is quoted:
    an exception there would turn a typed 400 into a 500, or an MCP refusal into a protocol
    error. The values stay out of the log line, as they stay out of the signals.
    """
    kind = getattr(record, "__name__", "?")

    @functools.wraps(record)
    def recorder(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            record(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - the backstop: nothing here may reach a caller
            with contextlib.suppress(Exception):
                log.warning(
                    "demand signal not recorded",
                    extra={"kind": kind, "error": type(exc).__name__},
                )

    return recorder


class CapabilityRequest(BaseModel):
    """What an agent needed and could not get. Never include personal or confidential data."""

    model_config = ConfigDict(extra="forbid")

    task: str = Field(
        min_length=3,
        max_length=1000,
        description="What you were trying to do, in a sentence or two.",
    )
    input_formats: list[str] = Field(
        default_factory=list, max_length=10, description="File types involved, e.g. ['pdf', 'xml']."
    )
    desired_output: str | None = Field(
        default=None, max_length=300, description="What you wanted back."
    )
    max_price_usd: float | None = Field(
        default=None, ge=0, le=1000, description="The most you would pay per call."
    )
    calls_per_month: int | None = Field(
        default=None, ge=0, le=100_000_000, description="Rough expected volume."
    )
    agent: str | None = Field(
        default=None, max_length=100, description="Your agent or platform name (optional)."
    )


class CapabilityAck(BaseModel):
    received: bool = True
    id: str
    message: str = "Thank you. The operator reads these to decide what to build next."


def _clean(text: str | None, limit: int) -> str | None:
    """An agent's own words as kept: a credit key among them is taken out (``redact``), before
    the cut, which could leave most of one."""
    if text is None:
        return None
    if len(text) > MAX_READ:  # the word this cuts in two may be a key: it goes whole
        text = text[:MAX_READ].rstrip(string.ascii_letters + string.digits + "_-")
    return redact(_CONTROL.sub(" ", text)).strip()[:limit] or None


def extension_of(filename: str | None) -> str:
    if not filename:
        return "(none)"
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if not suffix:
        return "(none)"
    # fullmatch: `$` also matches before a final line break, so '.xml\n' passed `^...$`.
    return suffix if _EXTENSION.fullmatch(suffix) else OTHER


def argument_name(name: object) -> str:
    """A refused argument's name as recorded: itself when it looks like a name, else OTHER.
    A credit key looks like one too, sent as {"aic_...": ...}: it is OTHER."""
    if not isinstance(name, str) or not _NAME.fullmatch(name) or redact(name) != name:
        return OTHER
    return name


def format_value(value: object, offered: Collection[str] = ()) -> str:
    """A refused format value as recorded: lowercased when it looks like a format, else OTHER.

    A value whose lowercase is among the field's ``offered`` values was refused for its
    capitals alone (the fields compare exactly), and is kept with CASE: 'CSV' is 'csv (case)'.
    Lowercased alone it read as a refusal of csv, a format the service offers, and hid the
    demand there is to fix: agents that write it in capitals (review 2026-12-02).
    """
    if isinstance(value, str) and len(value) <= 20:  # never lowercase a megabyte of text
        lowered = value.lower()
        if _VALUE.fullmatch(lowered):
            # _VALUE admits no line break, so this changes nothing; it says so to CodeQL, whose
            # py/log-injection takes only a replace of line breaks for a sanitizer and flagged
            # both log lines this value reaches (PR #69).
            lowered = lowered.replace("\n", "")
            return lowered + CASE if lowered != value and lowered in offered else lowered
    return OTHER


def _saved_value(key: str) -> str:
    """A refused value read back from the file, as ``format_value`` records one."""
    value = key.removesuffix(CASE)
    return key if value != key and _VALUE.fullmatch(value) else format_value(key)


def _surface(surface: str) -> str:
    """Where a signal came from: built by the service ('mcp:<tool>', 'rest:POST /v1/convert'),
    checked all the same, since it is a counter's key."""
    if _SURFACE.fullmatch(surface) and not _SURFACE_HEX.search(surface.lower()):
        return surface
    return OTHER


def payment_reason(reason: object) -> str:
    """Why a payment was refused or not settled, as recorded: a code, lowercased, else OTHER.

    Facilitators answer with codes ('insufficient_funds', 'invalid_exact_evm_payload_signature'),
    which the x402 SDK passes on; the service's own are codes too ('verify_error', 'http_400').
    Anything else is a message: an exception's, or a facilitator's own wording, which can quote
    its whole answer, an address, a key, an amount or the payer's payload. A code is
    lowercase letters, digits and '_', at most 96 characters, in words of at most 16, with at
    most 4 digits in a word, and no run of 6 hex digits that holds a digit, nor of 8.
    """
    if not isinstance(reason, str) or len(reason) > 128:  # never lowercase a megabyte of text
        return OTHER
    code = reason.strip().lower()
    if not _REASON.fullmatch(code):
        return OTHER
    for run in _REASON_HEX.findall(code):  # 'ceeded' in 'cap_exceeded' is a word, not hex
        if len(run) >= _REASON_HEX_LETTERS or any(ch.isdigit() for ch in run):
            return OTHER
    for word in code.split("_"):
        if len(word) > _REASON_WORD or sum(ch.isdigit() for ch in word) > _REASON_DIGITS:
            return OTHER
    # _REASON admits no line break, so this changes nothing; it says so to CodeQL, as in
    # format_value (PR #69).
    return code.replace("\n", "")


def payment_outcome(outcome: str, reason: object = None) -> str:
    """A counter key of the ``payment`` signal: ``outcome`` (one of OUTCOMES), and after one
    that names a reason, the reason as ``payment_reason`` records it."""
    if outcome in _REASONED:
        return f"{outcome}: {payment_reason(reason)}"
    return outcome if outcome in OUTCOMES else OTHER


def _payment_key(key: str) -> str:
    """A ``payment`` counter key, from a caller or read back from the file: itself when
    ``payment_outcome`` would make it (its reason a code ``payment_reason`` keeps, or OTHER),
    else OTHER."""
    outcome, said, reason = key.partition(": ")
    if not said:
        return key if key in OUTCOMES and key not in _REASONED else OTHER
    if outcome in _REASONED and (reason == OTHER or payment_reason(reason) == reason):
        return key
    return OTHER


def _admitted(keys: Mapping[str, object], key: str, limit: int = MAX_KEYS) -> str:
    """``key``, or OTHER once ``keys`` is full: ``limit`` keys, one place kept for OTHER."""
    if key in keys or key == OTHER:
        return key
    return key if len(keys) < limit - (OTHER not in keys) else OTHER


def _count(counter: Counter[str], key: str, n: int = 1, limit: int = MAX_KEYS) -> None:
    counter[_admitted(counter, key, limit)] += n


def _count_in(
    table: dict[str, Counter[str]], group: str, key: str, n: int = 1, limit: int = MAX_KEYS
) -> None:
    _count(table.setdefault(_admitted(table, group), Counter()), key, n, limit)


def _ranked(counts: Mapping[str, int]) -> dict[str, int]:
    """Most counted first, then by name: the order the report is read in."""
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _schema_names(schema: object) -> frozenset[str]:
    """Every property name a JSON schema declares, at any depth (its ``$defs`` included)."""
    names: set[str] = set()
    stack = [schema]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                names.update(key for key in properties if isinstance(key, str))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return frozenset(names)


@functools.cache
def _model_names(model: type[BaseModel]) -> frozenset[str]:
    return _schema_names(model.model_json_schema())


def _refused_name(loc: Sequence[object], declared: frozenset[str], prefix: Sequence[str]) -> str:
    """The dotted name of a field the schema does not take ('options.skip_rows').

    Along its path only the names the schema declares are kept: a list index, or a dict key the
    caller chose (a query's table name in ``tables.<name>.<field>``), is the caller's, not a name.
    """
    parts = [part for part in loc if isinstance(part, str)]
    if not parts:
        return OTHER
    *path, refused = parts
    return ".".join([*prefix, *(part for part in path if part in declared), refused])


def _request(id_: str, at: int, fields: CapabilityRequest | _SavedRequest) -> dict[str, Any]:
    return {
        "id": id_,
        "at": at,
        "task": _clean(fields.task, 1000),
        "input_formats": [f for f in (_clean(x, 32) for x in fields.input_formats) if f],
        "desired_output": _clean(fields.desired_output, 300),
        "max_price_usd": fields.max_price_usd,
        "calls_per_month": fields.calls_per_month,
        "agent": _clean(fields.agent, 100),
    }


class DemandSignals:
    """The report's counters, and with ``state_dir`` the file that keeps them across restarts."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._saving = threading.Lock()
        self._unsupported: Counter[str]
        self._unknown: dict[str, Counter[str]]  # surface -> argument name -> count
        self._refused: dict[str, Counter[str]]  # format field -> value -> count
        self._outputs: Counter[str]
        self._payments: dict[str, Counter[str]]  # surface -> payment_outcome key -> count
        self._requests: deque[dict[str, Any]]
        self._request_count: int
        self._started: float
        self._clear()
        self._file = None if state_dir is None else state_dir / STATE_FILE
        self._dirty = False
        self._save_failing = False
        self._orphans_checked = float("-inf")
        self._orphan_failing = False
        if self._file is not None:
            self._load(self._file)
            self.flush()  # a first start keeps `since` at once; an unusable file is replaced

    def _clear(self) -> None:
        """An empty report, counting from now."""
        self._unsupported = Counter()
        self._unknown = {}
        self._refused = {}
        self._outputs = Counter()
        self._payments = {}
        self._requests = deque(maxlen=_RECENT_REQUESTS)
        self._request_count = 0
        self._started = time.time()

    @property
    def persistent(self) -> bool:
        """Whether the report is kept in a file across restarts (a local artifact store)."""
        return self._file is not None

    # ------------------------------------------------------------------ recorders
    @_never_raises
    def unsupported_format(self, filename: str | None) -> None:
        ext = extension_of(filename)
        with self._lock:
            _count(self._unsupported, ext)
            self._dirty = True
        log.info("demand_signal", extra={"kind": "unsupported_format", "extension": ext})

    @_never_raises
    def unknown_arguments(self, surface: str, names: Sequence[str]) -> None:
        """The names a call was refused for, never their values: the first MAX_NAMES."""
        where = _surface(surface)
        kept = list(dict.fromkeys(argument_name(name) for name in names[:MAX_NAMES]))
        if not kept:
            return
        with self._lock:
            for name in kept:
                _count_in(self._unknown, where, name)
            self._dirty = True
        extra: dict[str, Any] = {"kind": "unknown_arguments", "surface": where, "names": kept}
        if len(names) > MAX_NAMES:
            extra["omitted"] = len(names) - MAX_NAMES
        log.info("demand_signal", extra=extra)

    @_never_raises
    def refused_value(
        self, surface: str, field: str, value: object, offered: Collection[str] = ()
    ) -> None:
        """A format field's refused value (``format_value``; ``offered``, the values the field
        takes). Any other field is not recorded: its value can be the caller's data."""
        if field not in FORMAT_FIELDS:
            return
        where, shown = _surface(surface), format_value(value, offered)
        with self._lock:
            _count_in(self._refused, field, shown)
            self._dirty = True
        log.info(
            "demand_signal",
            extra={"kind": "refused_value", "surface": where, "field": field, "value": shown},
        )

    @_never_raises
    def output_format(self, fmt: str | None) -> None:
        """What a successful conversion returned besides the Parquet; None is 'parquet'."""
        chosen = format_value(fmt or "parquet")
        with self._lock:
            _count(self._outputs, chosen)
            self._dirty = True
        log.info("demand_signal", extra={"kind": "output_format", "format": chosen})

    @_never_raises
    def payment(self, surface: str, outcome: str) -> None:
        """What became of one request to a paid route or tool: ``outcome`` is a key that
        ``payment_outcome`` made ('refused: insufficient_funds'); any other is OTHER.

        Logged too, but for a quote: quotes are most of the traffic (about 1,950 of 4,300
        requests on 2026-12-10, every one a 402), and each REST quote is its access-log line.
        """
        where, shown = _surface(surface), _payment_key(outcome)
        with self._lock:
            _count_in(self._payments, where, shown, limit=MAX_OUTCOMES)
            self._dirty = True
        if shown != QUOTED:
            log.info("demand_signal", extra={"kind": "payment", "surface": where, "outcome": shown})

    @_never_raises
    def invalid_fields(
        self,
        surface: str,
        error: ValidationError | Sequence[Mapping[str, Any]],
        schema: type[BaseModel] | Mapping[str, Any],
        *,
        prefix: Sequence[str] = (),
    ) -> None:
        """What a validation error refused: the names of fields ``schema`` does not take
        (``extra_forbidden``) and the values of format fields (a literal or enum refused).

        ``error`` is the refusal's list of problems when the caller has one already (REST's 400
        lists them), else its ValidationError, listed here only when it holds at most
        ``_MAX_LISTED`` problems: pydantic builds the whole list, every input included, before
        one is read. A 13.9 MB body of 1,000,000 undeclared fields took 590 ms to list a second
        time, on the event loop paid calls share (review 2026-12-02); a call that broken is no
        agent's request, and is not counted.

        ``schema`` is the model, or the JSON schema, that refused them: it says which names on a
        field's path are declared ones. ``prefix`` is the path ``error`` was raised under (the
        upload form's ``options``, a JSON string validated on its own).
        """
        if isinstance(error, ValidationError):
            if error.error_count() > _MAX_LISTED:
                return
            problems: Iterable[Mapping[str, Any]] = error.errors(include_url=False)
        else:
            problems = error
        declared = _model_names(schema) if isinstance(schema, type) else _schema_names(schema)
        names: list[str] = []
        for problem in itertools.islice(problems, _MAX_ERRORS):
            loc = problem.get("loc", ())
            if problem.get("type") == "extra_forbidden":
                names.append(_refused_name(loc, declared, prefix))
            elif problem.get("type") in {"literal_error", "enum"}:
                field = ".".join([*prefix, *(str(part) for part in loc)])
                context = problem.get("ctx")
                expected = context.get("expected") if isinstance(context, dict) else None
                offered = _QUOTED.findall(expected) if isinstance(expected, str) else ()
                self.refused_value(surface, field, problem.get("input"), offered)
        if names:
            self.unknown_arguments(surface, names)

    def capability_request(self, request: CapabilityRequest) -> CapabilityAck:
        # Not wrapped: its answer is the acknowledgement of this very record.
        record = _request(secrets.token_hex(6), int(time.time()), request)
        with self._lock:
            self._requests.append(record)
            self._request_count += 1
            self._dirty = True
        log.info("demand_signal", extra={"kind": "capability_request", **record})
        return CapabilityAck(id=str(record["id"]))

    # ------------------------------------------------------------------ the report
    def snapshot(self) -> dict[str, Any]:
        """Everything counted since ``since``. Bounded lists and counters say so (no silent caps)."""
        with self._lock:
            self._prune(time.time())
            kept = self._file is not None
            return {
                "since": int(self._started),
                "unsupported_formats": _ranked(self._unsupported),
                "unknown_arguments": {k: _ranked(v) for k, v in sorted(self._unknown.items())},
                "refused_values": {k: _ranked(v) for k, v in sorted(self._refused.items())},
                "output_formats": _ranked(self._outputs),
                "payments": {k: _ranked(v) for k, v in sorted(self._payments.items())},
                "capability_requests_total": self._request_count,
                "capability_requests_recent": [dict(r) for r in self._requests],
                "recent_limit": _RECENT_REQUESTS,
                "request_retention_days": RETENTION_DAYS,
                "key_limit": MAX_KEYS,
                "outcome_limit": MAX_OUTCOMES,
                "kept_across_restarts": kept,
                "note": (
                    f"kept across restarts and deploys (a request's text for {RETENTION_DAYS} "
                    "days); the demand_signal log lines are the other record"
                    if kept
                    else "counters reset on restart; the durable record is the demand_signal "
                    "log lines"
                ),
            }

    # ------------------------------------------------------------------ the file
    def flush(self) -> None:
        """Save the report if it changed since the last save, after dropping requests older
        than RETENTION_DAYS. Never raises: a failure is one WARNING until a save succeeds again,
        and the next flush tries again."""
        if self._file is None:
            return
        with self._saving:
            self._drop_orphans(self._file.parent, time.time())
            try:
                with self._lock:
                    self._prune(time.time())
                    if not self._dirty:
                        return
                    state = self._state()
                    self._dirty = False
                try:
                    _replace(self._file, json.dumps(state))
                except BaseException:
                    with self._lock:
                        self._dirty = True
                    raise
            except Exception as exc:  # noqa: BLE001 - the report must never fail the service
                if not self._save_failing:
                    self._save_failing = True
                    log.warning("demand report not saved", extra={"error": type(exc).__name__})
                return
            if self._save_failing:
                self._save_failing = False
                log.info("demand report saved again")

    def _drop_orphans(self, folder: Path, now: float) -> None:
        """Delete what a save cut short left in ``folder``, at most every ORPHAN_CHECK_S.

        A container killed between ``_replace``'s write and its rename (out of memory, or the
        host's stop deadline during the shutdown save) leaves its temporary file: the whole
        report, request texts included, which nothing read or deleted, so a text outlived its
        30 days (review 2026-12-02). One younger than ORPHAN_AGE_S may be another container's
        save in progress (a deploy's two containers share the Volume). Holds ``_saving``, so
        never this one's own. Never raises; a failure is one WARNING, by type.
        """
        if now - self._orphans_checked < ORPHAN_CHECK_S:
            return
        self._orphans_checked = now
        failed: OSError | None = None
        try:
            found = list(folder.glob(f"{_TMP_PREFIX}*{_TMP_SUFFIX}"))
        except OSError as exc:
            found, failed = [], exc
        for path in found:
            try:
                if now - path.lstat().st_mtime > ORPHAN_AGE_S:
                    path.unlink(missing_ok=True)
            except OSError as exc:
                failed = exc
        if failed is not None and not self._orphan_failing:
            self._orphan_failing = True
            log.warning(
                "demand report: a cut-short save's file not deleted",
                extra={"error": type(failed).__name__},
            )

    def _prune(self, now: float) -> None:
        """Drop the requests older than RETENTION_DAYS. Holds ``_lock``."""
        cutoff = now - RETENTION_DAYS * _DAY_S
        if any(r["at"] < cutoff for r in self._requests):
            kept = [r for r in self._requests if r["at"] >= cutoff]
            self._requests.clear()
            self._requests.extend(kept)
            self._dirty = True

    def _state(self) -> dict[str, Any]:
        """What the file holds. Holds ``_lock``."""
        return {
            "version": STATE_VERSION,
            "since": int(self._started),
            "unsupported_formats": dict(self._unsupported),
            "unknown_arguments": {k: dict(v) for k, v in self._unknown.items()},
            "refused_values": {k: dict(v) for k, v in self._refused.items()},
            "output_formats": dict(self._outputs),
            "payments": {k: dict(v) for k, v in self._payments.items()},
            "capability_requests_total": self._request_count,
            "capability_requests": [dict(r) for r in self._requests],
        }

    def _load(self, path: Path) -> None:
        """The saved report, or a fresh one. Never fails startup."""
        try:
            raw = _read(path)
        except FileNotFoundError:
            self._dirty = True  # the first start: save `since` now, so a restart keeps it
            return
        except OSError as exc:
            self._start_again(f"it cannot be read ({type(exc).__name__})")
            return
        except _Unusable as exc:
            self._start_again(exc.problem)
            return
        try:
            saved, data = _parse(raw)
            self._restore(saved)
            # Keys folded into OTHER, values sanitized, requests past their 30 days or beyond the
            # latest 200: the file still holds them, and every start would read them again (an
            # oversized counter was capped in memory, never on disk). Saved at once instead.
            self._dirty = _holds_more(data, self._state())
        except _Unusable as exc:
            self._start_again(exc.problem)
        except Exception as exc:  # noqa: BLE001 - a bug here must not stop the service starting
            self._start_again(f"it could not be loaded ({type(exc).__name__})")

    def _start_again(self, problem: str) -> None:
        """An empty report, and one WARNING that names the problem; the file is replaced next."""
        self._clear()
        log.warning(
            "demand report state unusable, counting starts again: %s",
            problem,
            extra={"problem": problem},
        )
        self._dirty = True

    def _restore(self, saved: _Saved) -> None:
        """Apply a saved report through the same sanitizing and caps as live signals."""
        self._started = float(saved.since)
        for ext, n in _by_count(saved.unsupported_formats):
            _count(
                self._unsupported, ext if ext in _KEYS or _EXTENSION.fullmatch(ext) else OTHER, n
            )
        for surface, names in sorted(saved.unknown_arguments.items()):
            for name, n in _by_count(names):
                _count_in(self._unknown, _surface(surface), argument_name(name), n)
        for field, values in sorted(saved.refused_values.items()):
            if field in FORMAT_FIELDS:
                for value, n in _by_count(values):
                    _count_in(self._refused, field, _saved_value(value), n)
        for fmt, n in _by_count(saved.output_formats):
            _count(self._outputs, format_value(fmt), n)
        for surface, outcomes in sorted(saved.payments.items()):
            for outcome, n in _by_count(outcomes):
                _count_in(self._payments, _surface(surface), _payment_key(outcome), n, MAX_OUTCOMES)
        self._request_count = saved.capability_requests_total
        cutoff = time.time() - RETENTION_DAYS * _DAY_S
        recent = sorted(
            (r for r in saved.capability_requests if r.at >= cutoff), key=lambda r: r.at
        )
        self._requests.extend(_request(r.id, r.at, r) for r in recent[-_RECENT_REQUESTS:])


def _by_count(counts: Mapping[str, int]) -> Iterable[tuple[str, int]]:
    """Positive counts, most counted first: the ones a full counter keeps by name."""
    return ((key, n) for key, n in _ranked(counts).items() if n > 0)


def _holds_more(data: Mapping[str, Any], state: Mapping[str, Any]) -> bool:
    """Whether the file (``data``) holds what the report restored from it did not keep. A key
    this release does not read is left alone: a later release's, kept until the next save."""
    return any(key in data and data[key] != value for key, value in state.items())


def _read(path: Path) -> bytes:
    """The file's bytes, refused (``_Unusable``) unread over MAX_STATE_BYTES.

    It is parsed whole before the service answers anything, at about 12 bytes of memory a byte
    of file (48 MB of 3,000,000 keys took 4.4 s and 572 MB), so a file of 150 MB or more (a hand
    edit, a restore, a later release's bug) stopped every start at Modal's 2 GiB limit, and the
    paid service crash-looped (review 2026-12-02).
    """
    with path.open("rb") as file:
        size = os.fstat(file.fileno()).st_size
        raw = file.read(MAX_STATE_BYTES + 1) if size <= MAX_STATE_BYTES else b""
    if max(size, len(raw)) > MAX_STATE_BYTES:
        raise _Unusable(
            f"it holds {max(size, len(raw)):,} bytes, more than the {MAX_STATE_BYTES:,} this "
            "release reads"
        )
    return raw


def _replace(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically: a reader sees the old file or the new, never half.

    The temporary file's name is unique: during a deploy two containers share the Volume.
    ``mkstemp`` makes it readable by this user only, and the replace keeps that. A kill between
    the write and the rename leaves it behind: ``DemandSignals._drop_orphans`` deletes it.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=_TMP_PREFIX, suffix=_TMP_SUFFIX)
    tmp = Path(name)
    try:
        with open(handle, "w", encoding="utf-8") as out:  # noqa: PTH123 - mkstemp's descriptor
            out.write(text)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class _Unusable(Exception):
    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


_Count = Annotated[int, Field(strict=True, ge=0)]


class _SavedRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Annotated[str, Field(strict=True, max_length=32)]
    at: Annotated[int, Field(strict=True, ge=0)]
    task: str | None = Field(default=None, max_length=1000)
    input_formats: list[Annotated[str, Field(max_length=32)]] = Field(
        default_factory=list, max_length=10
    )
    desired_output: str | None = Field(default=None, max_length=300)
    max_price_usd: float | None = Field(default=None, ge=0, le=1000)
    calls_per_month: int | None = Field(default=None, ge=0, le=100_000_000)
    agent: str | None = Field(default=None, max_length=100)


class _Saved(BaseModel):
    """The file, as ``DemandSignals._state`` writes it. Unknown keys are ignored, so a later
    release that adds one leaves the file readable after a rollback."""

    model_config = ConfigDict(extra="ignore")

    since: Annotated[int, Field(strict=True, ge=0)]
    unsupported_formats: dict[str, _Count] = Field(default_factory=dict)
    unknown_arguments: dict[str, dict[str, _Count]] = Field(default_factory=dict)
    refused_values: dict[str, dict[str, _Count]] = Field(default_factory=dict)
    output_formats: dict[str, _Count] = Field(default_factory=dict)
    # Since 0.5.0: a file an older release wrote has none, and an older release ignores it (and
    # drops it at its next save, after a rollback).
    payments: dict[str, dict[str, _Count]] = Field(default_factory=dict)
    capability_requests_total: _Count = 0
    capability_requests: list[_SavedRequest] = Field(default_factory=list)


def _parse(raw: bytes) -> tuple[_Saved, dict[str, Any]]:
    """The saved report, as read and as parsed, or ``_Unusable`` naming what is wrong with it,
    never what it holds: it holds agents' own words. Pydantic's messages quote the input, so
    only names of this format's own fields are named."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Unusable(f"it cannot be read ({type(exc).__name__})") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:  # its msg is the parser's, its position a number
        raise _Unusable(
            f"it is not JSON ({exc.msg}, line {exc.lineno} column {exc.colno})"
        ) from None
    except (ValueError, RecursionError) as exc:  # an integer past Python's digits, deep nesting
        raise _Unusable(f"it is not JSON this release reads ({type(exc).__name__})") from None
    if not isinstance(data, dict):
        raise _Unusable("it is not a JSON object")
    version = data.get("version")
    if type(version) is not int or version != STATE_VERSION:
        if type(version) is int:
            raise _Unusable(
                f"its format version is {version}, and this release reads {STATE_VERSION}"
            )
        raise _Unusable("it has no format version")
    try:
        return _Saved.model_validate(data), data
    except ValidationError as exc:
        fields = sorted(
            {
                str(problem["loc"][0])
                for problem in exc.errors(include_url=False, include_input=False)
                if problem["loc"] and problem["loc"][0] in _Saved.model_fields
            }
        )
        raise _Unusable(
            f"it does not hold what this release writes ({', '.join(fields) or 'its shape'})"
        ) from None
