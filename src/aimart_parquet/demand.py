"""Demand signals: what agents asked for, what they were refused, and what they chose.

Five signals, all free to the caller and costing nothing to run (structured log lines, which the
host keeps, and the counters behind ``GET /v1/demand``):

* ``unsupported_format``: a conversion refused for its file type. Only the extension is kept,
  never the content or the full name.
* ``unknown_arguments``: a paid call refused, before its price was quoted, for an argument, a
  body field, a form part or a query parameter the service does not take there. Only the
  names, never their values, at most ``MAX_NAMES`` a call; a name that does not look like one
  is kept as "(other)".
* ``refused_value``: a format field (convert's ``output_format``, ``options.format``, preview's
  and query's ``format``) refused for its value. The value is kept lowercased only when it
  looks like a format name, else as "(other)"; no other field's value is ever kept.
* ``output_format``: what each successful conversion asked for ("parquet": no export), so the
  share of paid conversions that want each export shows.
* ``capability_request``: an agent says, in its own words, what it needed and what it would
  pay, through the free ``request_capability`` tool or ``POST /v1/feedback``.

Until 0.4.0 only the first and the last were counted, in memory. What a paid call was refused
for stayed invisible (the access log holds no argument names, and an MCP refusal is logged as
"/mcp 200"), and every deploy emptied the report: after 0.3.0's (2026-12-01) it showed nothing.

Every counter holds at most ``MAX_KEYS`` keys; later keys are counted as "(other)", so callers
cannot grow it. Recording never raises and never changes a response: each recorder is wrapped
(``_never_raises``) and a failure is logged by its type alone, never with the values.

Kept across restarts and deploys when the artifact store is a local disk (Modal's Volume): the
counts, ``since`` and the recent requests live in ``<artifact_dir>/.demand/state.json``, a
dot-folder no listing of the store reads (``artifacts.state_dir``). Loaded at startup, saved
atomically (a temporary file, then ``os.replace``) at most every ``SAVE_INTERVAL_S`` while
something changed, and once more at shutdown (the app's lifespan calls ``flush``). A request's
text is kept ``RETENTION_DAYS`` days; the counts hold only names and sanitized format values,
and are kept. A missing file starts the report; an unusable one starts it again, with one
WARNING that names the problem and never the content. With the GCS store (Cloud Run, whose
local disk is the instance's memory) the report stays in memory, as before.

Read it with ``scripts/demand_report.py`` (``GET /v1/demand``, behind ``AIMART_ADMIN_TOKEN``), or
the log lines on the host (``jsonPayload.msg="demand_signal"``), which are the other record.
"""

from __future__ import annotations

import contextlib
import functools
import itertools
import json
import logging
import re
import secrets
import tempfile
import threading
import time
from collections import Counter, deque
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

log = logging.getLogger("aimart.demand")

_EXTENSION = re.compile(r"\.[a-z0-9]{1,10}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_RECENT_REQUESTS = 200

OTHER = "(other)"
MAX_KEYS = 500  # keys in one counter; later keys are counted as OTHER
MAX_NAMES = 10  # names recorded from one refused call
RETENTION_DAYS = 30  # how long a capability request's text is kept
SAVE_INTERVAL_S = 5.0
STATE_FILE = "state.json"
STATE_VERSION = 1  # a future format must stay readable here, or a rollback starts afresh
# The fields whose refused value is recorded: they name a format, never the caller's data.
FORMAT_FIELDS = frozenset({"output_format", "options.format", "format"})
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,40}")
_VALUE = re.compile(r"[a-z0-9_.+-]{1,20}")
_SURFACE = re.compile(r"[a-z]{1,8}:[A-Za-z0-9_./ -]{1,64}")
_KEYS = frozenset({"(none)", OTHER})  # extension_of's keys that are no extension
_MAX_ERRORS = 100  # validation errors read from one refusal: pydantic lists every one
_DAY_S = 86_400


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
    if text is None:
        return None
    return _CONTROL.sub(" ", text).strip()[:limit] or None


def extension_of(filename: str | None) -> str:
    if not filename:
        return "(none)"
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if not suffix:
        return "(none)"
    # fullmatch: `$` also matches before a final line break, so '.xml\n' passed `^...$`.
    return suffix if _EXTENSION.fullmatch(suffix) else OTHER


def argument_name(name: object) -> str:
    """A refused argument's name as recorded: itself when it looks like a name, else OTHER."""
    return name if isinstance(name, str) and _NAME.fullmatch(name) else OTHER


def format_value(value: object) -> str:
    """A refused format value as recorded: lowercased when it looks like a format, else OTHER."""
    if isinstance(value, str) and len(value) <= 20:  # never lowercase a megabyte of text
        lowered = value.lower()
        if _VALUE.fullmatch(lowered):
            return lowered
    return OTHER


def _surface(surface: str) -> str:
    """Where a signal came from: built by the service ('mcp:<tool>', 'rest:POST /v1/convert'),
    checked all the same, since it is a counter's key."""
    return surface if _SURFACE.fullmatch(surface) else OTHER


def _admitted(keys: Mapping[str, object], key: str) -> str:
    """``key``, or OTHER once ``keys`` is full: MAX_KEYS keys, one place kept for OTHER."""
    if key in keys or key == OTHER:
        return key
    return key if len(keys) < MAX_KEYS - (OTHER not in keys) else OTHER


def _count(counter: Counter[str], key: str, n: int = 1) -> None:
    counter[_admitted(counter, key)] += n


def _count_in(table: dict[str, Counter[str]], group: str, key: str, n: int = 1) -> None:
    _count(table.setdefault(_admitted(table, group), Counter()), key, n)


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
        self._requests: deque[dict[str, Any]]
        self._request_count: int
        self._started: float
        self._clear()
        self._file = None if state_dir is None else state_dir / STATE_FILE
        self._dirty = False
        self._save_failing = False
        if self._file is not None:
            self._load(self._file)
            self.flush()  # a first start keeps `since` at once; an unusable file is replaced

    def _clear(self) -> None:
        """An empty report, counting from now."""
        self._unsupported = Counter()
        self._unknown = {}
        self._refused = {}
        self._outputs = Counter()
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
    def refused_value(self, surface: str, field: str, value: object) -> None:
        """A format field's refused value (``format_value``). Any other field is not recorded:
        its value can be the caller's data."""
        if field not in FORMAT_FIELDS:
            return
        where, shown = _surface(surface), format_value(value)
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
    def invalid_fields(
        self,
        surface: str,
        error: ValidationError,
        schema: type[BaseModel] | Mapping[str, Any],
        *,
        prefix: Sequence[str] = (),
    ) -> None:
        """What a validation error refused: the names of fields ``schema`` does not take
        (``extra_forbidden``) and the values of format fields (a literal or enum refused).

        ``schema`` is the model, or the JSON schema, that refused them: it says which names on a
        field's path are declared ones. ``prefix`` is the path ``error`` was raised under (the
        upload form's ``options``, a JSON string validated on its own).
        """
        declared = _model_names(schema) if isinstance(schema, type) else _schema_names(schema)
        names: list[str] = []
        for problem in itertools.islice(error.errors(include_url=False), _MAX_ERRORS):
            loc = problem.get("loc", ())
            if problem.get("type") == "extra_forbidden":
                names.append(_refused_name(loc, declared, prefix))
            elif problem.get("type") in {"literal_error", "enum"}:
                field = ".".join([*prefix, *(str(part) for part in loc)])
                self.refused_value(surface, field, problem.get("input"))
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
                "capability_requests_total": self._request_count,
                "capability_requests_recent": [dict(r) for r in self._requests],
                "recent_limit": _RECENT_REQUESTS,
                "request_retention_days": RETENTION_DAYS,
                "key_limit": MAX_KEYS,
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
            "capability_requests_total": self._request_count,
            "capability_requests": [dict(r) for r in self._requests],
        }

    def _load(self, path: Path) -> None:
        """The saved report, or a fresh one. Never fails startup."""
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._dirty = True  # the first start: save `since` now, so a restart keeps it
            return
        except (OSError, UnicodeError) as exc:
            self._start_again(f"it cannot be read ({type(exc).__name__})")
            return
        try:
            self._restore(_parse(text))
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
                    _count_in(self._refused, field, format_value(value), n)
        for fmt, n in _by_count(saved.output_formats):
            _count(self._outputs, format_value(fmt), n)
        self._request_count = saved.capability_requests_total
        cutoff = time.time() - RETENTION_DAYS * _DAY_S
        recent = sorted(
            (r for r in saved.capability_requests if r.at >= cutoff), key=lambda r: r.at
        )
        if len(recent) != len(saved.capability_requests) or len(recent) > _RECENT_REQUESTS:
            self._dirty = True  # the file still holds what was just dropped
        self._requests.extend(_request(r.id, r.at, r) for r in recent[-_RECENT_REQUESTS:])


def _by_count(counts: Mapping[str, int]) -> Iterable[tuple[str, int]]:
    """Positive counts, most counted first: the ones a full counter keeps by name."""
    return ((key, n) for key, n in _ranked(counts).items() if n > 0)


def _replace(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically: a reader sees the old file or the new, never half.

    The temporary file's name is unique: during a deploy two containers share the Volume.
    ``mkstemp`` makes it readable by this user only, and the replace keeps that.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".state-", suffix=".tmp")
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
    capability_requests_total: _Count = 0
    capability_requests: list[_SavedRequest] = Field(default_factory=list)


def _parse(text: str) -> _Saved:
    """The saved report, or ``_Unusable`` naming what is wrong with it, never what it holds:
    it holds agents' own words. Pydantic's messages quote the input, so only names of this
    format's own fields are named."""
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
        return _Saved.model_validate(data)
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
