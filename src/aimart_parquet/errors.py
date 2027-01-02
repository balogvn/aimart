"""Typed errors that read well to both an LLM and a human.

Every error carries a stable machine-readable ``code``, a one-sentence ``message`` saying what
went wrong, and a ``hint`` saying what the caller should do next. Agents act on the hint, so it
must be concrete ("pass `sheet`", not "check your input").

Every ``http_status`` is >= 400 on purpose: the x402 middleware only settles a payment when the
handler returns < 400, so raising any of these guarantees the caller is not charged for a
failed call.

A message built from a library's exception text goes through ``without_paths`` first: native
libraries name the file they failed on, and remote callers never see server paths.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    import os

    from pydantic import ValidationError

# A quoted absolute path, as DuckDB ("...") and Arrow ('...') put them in error messages.
_QUOTED_PATH = re.compile(r"""(["'])/[^"']*\1""")
# A bare absolute path of two parts or more, as in pyarrow's FileNotFoundError ("/tmp/x/inline").
# The lookbehind keeps ratios and dates ("3/4", "N/A", "12/31/2025"), and what follows a
# directory already replaced ("<tmp>/inputs/t0.parquet"), as they are.
_BARE_PATH = re.compile(r"(?<![\w.~/>-])/[\w.-]+(?:/[\w.-]*)+")


_MAX_TEXT = 10_000  # characters of an error message
_MAX_PROBLEMS = 30  # of a validation error that are written out


def shortened(text: str) -> str:
    """An error's text, cut where nobody reads on: pydantic writes three lines per problem."""
    return text if len(text) <= _MAX_TEXT else f"{text[:_MAX_TEXT]}\n[cut here: it goes on]"


def problems_of(exc: ValidationError) -> str:
    """What a pydantic error says: which fields it refuses and why. Not what they held, which is
    the caller's data."""
    count = exc.error_count()
    lines = [f"{count} validation error{'' if count == 1 else 's'} for {exc.title}"]
    listed = exc.errors(include_url=False, include_context=False, include_input=False)
    for problem in listed[:_MAX_PROBLEMS]:
        lines.append(".".join(str(part) for part in problem["loc"]))
        lines.append(f"  {problem['msg']} [type={problem['type']}]")
    if count > _MAX_PROBLEMS:
        lines.append(f"and {count - _MAX_PROBLEMS:,} more")
    return shortened("\n".join(lines))


def without_paths(exc: BaseException | str, *directories: str | os.PathLike[str]) -> str:
    """The first line of an exception's text, fit for a caller: no server path in it.

    pyarrow's "Could not open Parquet input source '/tmp/aimart-artifacts/.work/tmpX/inline'"
    reached callers of convert with the server's work layout. Each of ``directories`` (as given
    and resolved; DuckDB prints a query's spill directory unquoted) becomes ``<tmp>``, a quoted
    absolute path ``"<file>"``, and a bare one ``<file>``. An exception with no text gives its
    type's name.
    """
    text = exc if isinstance(exc, str) else str(exc)
    lines = text.splitlines()
    message = lines[0] if lines else ("" if isinstance(exc, str) else type(exc).__name__)
    names = {str(d) for d in directories} | {str(Path(d).resolve()) for d in directories}
    for name in sorted(names, key=len, reverse=True):  # "/private/var/x" before "/var/x"
        message = message.replace(name, "<tmp>")
    message = _QUOTED_PATH.sub('"<file>"', message)
    return _BARE_PATH.sub("<file>", message)


class AimartError(Exception):
    """Base class. Subclasses set ``code`` and ``http_status``."""

    code: ClassVar[str] = "internal_error"
    http_status: ClassVar[int] = 500

    def __init__(self, message: str, *, hint: str | None = None, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            body["hint"] = self.hint
        if self.details:
            body["details"] = self.details
        return {"error": body}


class InternalError(AimartError):
    """An unexpected failure, a bug rather than the caller's input: the one 500 every path gives.

    Only the exception's type goes out (its text can quote server paths or the caller's data).
    The hint came in two versions: an isolated job's crash said "Retry; if it persists, report
    it." without the "You were not charged." that the REST and MCP backstops said, for the same
    unsettled call.
    """

    code = "internal_error"
    http_status = 500
    HINT: ClassVar[str] = "Retry; if it persists, report it. You were not charged."

    @classmethod
    def of(cls, type_name: str) -> InternalError:
        """The error for an unexpected exception of type ``type_name``."""
        return cls(f"Internal error ({type_name}).", hint=cls.HINT)


class InvalidRequest(AimartError):
    code = "invalid_request"
    http_status = 400


class MethodNotAllowed(AimartError):
    code = "method_not_allowed"
    http_status = 405


class InputTooLarge(AimartError):
    code = "input_too_large"
    http_status = 413


class UnsupportedFormat(AimartError):
    code = "unsupported_format"
    http_status = 415


class InvalidInput(AimartError):
    """The bytes were received but could not be parsed as the claimed/detected format."""

    code = "invalid_input"
    http_status = 422


class SchemaViolation(AimartError):
    code = "schema_violation"
    http_status = 422


class FetchFailed(AimartError):
    code = "fetch_failed"
    http_status = 422


class UrlNotAllowed(AimartError):
    code = "url_not_allowed"
    http_status = 422


class QueryRejected(AimartError):
    code = "query_rejected"
    http_status = 400


class QueryFailed(AimartError):
    code = "query_failed"
    http_status = 422


class Timeout(AimartError):
    code = "timeout"
    http_status = 504


class ArtifactNotFound(AimartError):
    code = "artifact_not_found"
    http_status = 404


class Busy(AimartError):
    code = "busy"
    http_status = 503


class CreditKeyRefused(AimartError):
    """A credit key that is not one, or was cancelled (``credit/``)."""

    code = "credit_key_refused"
    http_status = 403  # not 401: that promises a way to log in, and there are no accounts


class NotEnoughCredit(AimartError):
    code = "not_enough_credit"
    http_status = 402


class CreditUnavailable(AimartError):
    """Credit could not be sold, read or charged: Moove or the credit books did not answer."""

    code = "credit_unavailable"
    http_status = 503


class TooManyRequests(AimartError):
    """The rate limit's own code (``api/middleware.py``), for a limit on one operation."""

    code = "rate_limited"
    http_status = 429


class StorageUnavailable(AimartError):
    """The artifact store (GCS) could not be reached; the call is refused, so it is unpaid."""

    code = "storage_unavailable"
    http_status = 503
