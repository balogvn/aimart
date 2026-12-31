"""scripts/demand_report.py: the owner reads the demand report without ever seeing the token.

The owner is not a developer. Reading ``GET /v1/demand`` meant a curl line with the Keychain
lookup in its header and raw JSON back. The script prints a sorted summary in plain English,
takes the token from ``AIMART_ADMIN_TOKEN``, the Keychain or a hidden prompt, and must never
print it (a command run from the chat's Run button lands in the conversation, its output too)
or put it in an address, or repeat it to another host on a redirect (urllib copies the
Authorization header to wherever a redirect points). Stdlib only: it runs with macOS's own
python3 (3.9) from a checkout.

The real Keychain is never asked here: every test runs with ``subprocess.run`` refused, and the
Keychain test replaces it. The report's contents are synthetic.
"""

from __future__ import annotations

import ast
import http.client
import importlib.util
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "demand_report.py"
TOKEN = "synthetic-admin-token-0123456789abcdef"
BASE = "https://aimart.example.test"

CANNED: dict[str, Any] = {
    "since": 1764547200,  # 2025-12-01 00:00 UTC
    "kept_across_restarts": True,
    "request_retention_days": 30,
    "key_limit": 500,
    "outcome_limit": 100,
    "unsupported_formats": {".html": 1, ".pptx": 3, ".geojson": 3},
    "unknown_arguments": {
        "query:POST /v1/convert": {"output_format": 2},
        "mcp:convert_to_parquet": {"sheet_name": 5, "(other)": 1},
    },
    "refused_values": {
        "options.format": {"sqlite": 1},
        "output_format": {"xml": 3, "pdf": 4, "csv (case)": 2},
    },
    "output_formats": {"csv": 3, "parquet": 9},
    "payments": {
        "mcp:convert_to_parquet": {"quoted": 2, "settled": 1},
        "rest:POST /v1/convert": {
            "quoted": 40,
            "refused: insufficient_funds": 6,
            "refused: invalid_exact_evm_payload_signature": 1,
            "not charged: http_404": 2,
            "settle failed: settlement_pending": 1,
            "settled": 5,
            "unavailable": 1,
            "interrupted": 1,
            "refused: (other)": 1,
            "not charged: http_499": 1,
            "not charged: client_disconnected": 1,
            "not charged: busy": 2,
            "not charged: timeout": 1,
            "not charged: internal_error": 1,
        },
    },
    "capability_requests_total": 3,
    "capability_requests_recent": [
        {
            "id": "a1",
            "at": 1764590400,  # 2025-12-01 12:00 UTC
            "task": "Read scanned receipts\x1b[2J\u009b into a table",
            "input_formats": ["jpg"],
            "desired_output": None,
            "max_price_usd": 0.05,
            "calls_per_month": 1000,
            "agent": "synthetic-agent",
        },
        {"id": "b2", "at": 1764684000, "task": "XML to Parquet", "input_formats": []},
    ],
}


def load() -> Any:
    spec = importlib.util.spec_from_file_location("demand_report", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def refused(*_: object, **__: object) -> Any:
        raise AssertionError("a test reached for the real Keychain")

    monkeypatch.setattr(subprocess, "run", refused)
    yield load()
    sys.modules.pop("demand_report", None)


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


class FakeOpener:
    """What ``build_opener`` returns: records each request, answers with ``answer``."""

    def __init__(self, answer: bytes | Exception) -> None:
        self.answer = answer
        self.requests: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, timeout: float) -> FakeResponse:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return FakeResponse(self.answer)


def serve(script: Any, monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception) -> FakeOpener:
    opener = FakeOpener(answer)
    monkeypatch.setattr(script.urllib.request, "build_opener", lambda *_: opener)
    return opener


def test_the_summary_is_sorted_plain_english(script: Any) -> None:
    text = script.summary(CANNED, BASE)
    assert text.splitlines()[:3] == [
        f"Demand report for {BASE}",
        "Counting since 2025-12-01 (UTC).",
        "The counts are kept across restarts and deploys.",
    ]
    files = text.split("File types refused")[1].split("\n\n")[0].splitlines()[1:]
    assert [line.split() for line in files] == [["3", ".geojson"], ["3", ".pptx"], ["1", ".html"]]
    unknown = text.split("Unknown argument names")[1].split("\n\n")[0]
    assert unknown.index("MCP tool convert_to_parquet") < unknown.index(
        "query string of POST /v1/convert"
    )  # the most counted place first
    assert unknown.index("sheet_name") < unknown.index("(other)")
    refused = text.split("Format values refused, by field:")[1].split("\n\n")[0]
    assert refused.index("output_format (convert's export)") < refused.index("options.format")
    assert refused.index("pdf") < refused.index("xml")
    # A format the service offers, refused for its capitals (review 2026-12-02): it used to
    # read as 'csv' refused, which the owner could only take for a bug.
    assert "2  csv, sent with capital letters: offered, but taken only as csv" in refused
    # Was "Export formats chosen by successful conversions (12 in all)": they are counted when
    # a conversion finishes, before its payment settles, so a call whose settlement then
    # failed counts too (review 2026-12-02).
    exports = text.split("Export formats asked for by conversions that ran")[1].split("\n\n")[0]
    assert "(12 in all, counted before each payment settled)" in exports
    assert "9  parquet only (no export)  (75%)" in exports
    assert "3  csv  (25%)" in exports
    requests = text.split("What agents asked for in their own words")[1]
    assert "(3 in all; the 2 most recent below, newest first; each kept 30 days)" in requests
    assert requests.index("2025-12-02 14:00 UTC  XML to Parquet") < requests.index(
        "2025-12-01 12:00 UTC  Read scanned receipts"
    )
    assert "would pay up to $0.05 a call; about 1,000 calls a month" in requests
    # An agent's text cannot drive the terminal: ESC and CSI are blanked.
    assert "\x1b" not in text
    assert "\u009b" not in text


def test_the_summary_says_what_became_of_paid_calls(script: Any) -> None:
    text = script.summary(CANNED, BASE)
    paid = text.split("Calls to paid features, by what became of them")[1].split("\n\n")[0]
    assert paid.index("REST POST /v1/convert") < paid.index("MCP tool convert_to_parquet")
    rest = paid.split("REST POST /v1/convert")[1].split("MCP tool")[0].splitlines()
    assert [line.strip() for line in rest if line.strip()] == [  # most first, then by code
        "40  asked the price, sent no payment",
        "6  payment refused: insufficient_funds (the wallet had too little USDC)",
        "5  paid",
        "2  the call failed: not charged: busy (the service was full)",
        "2  the call failed: not charged: http_404 (answered HTTP 404)",
        "1  cut short mid-call, as when the caller goes away: result withheld",
        "1  the call failed: not charged: client_disconnected "
        "(the caller went away before its turn came)",
        "1  the call failed: not charged: http_499 (the caller went away before its answer)",
        "1  the call failed: not charged: internal_error (a crash in the service)",
        "1  the call failed: not charged: timeout (it took too long)",
        "1  payment refused: (other)",
        "1  payment refused: invalid_exact_evm_payload_signature",
        "1  the work ran, its payment failed: result withheld: settlement_pending "
        "(sent but not confirmed: look the transaction up)",
        "1  no payment service answered: not charged",
    ]
    assert "1  paid" in paid.split("MCP tool convert_to_parquet")[1]
    assert (
        '"(other)" counts names, values or payment reasons too long or too unusual to keep, and '
        "any past the first 500 of a list (100 for a paid feature's outcomes)."
    ) in text


def test_a_report_from_an_older_server_says_what_it_lacks(script: Any) -> None:
    old = {"since": 1764547200, "unsupported_formats": {}, "capability_requests_total": 0}
    text = script.summary(old, BASE)
    assert text.count("(this server's version does not report these yet)") == 4
    assert "nothing yet" in text


def test_main_prints_the_report_and_never_the_token(
    script: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AIMART_ADMIN_TOKEN", TOKEN)
    opener = serve(script, monkeypatch, json.dumps(CANNED).encode())
    assert script.main([BASE + "/"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith(f"Demand report for {BASE}\n")
    assert TOKEN not in out + err
    [request] = opener.requests
    assert request.full_url == f"{BASE}/v1/demand"  # the token is never in the address
    assert TOKEN not in request.full_url
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (
            urllib.error.HTTPError(f"{BASE}/v1/demand", 404, "Not Found", None, None),  # type: ignore[arg-type]
            "the report is off on this server, or the token is wrong",
        ),
        (
            urllib.error.HTTPError(f"{BASE}/v1/demand", 503, "Busy", None, None),  # type: ignore[arg-type]
            "answered HTTP 503",
        ),
        (urllib.error.URLError("no route to host"), "Could not reach"),
        (b"<html>not json</html>", "did not answer with a demand report"),
    ],
    ids=["404", "503", "unreachable", "not-json"],
)
def test_a_report_that_cannot_be_read_says_why_without_the_token(
    script: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: bytes | Exception,
    says: str,
) -> None:
    monkeypatch.setenv("AIMART_ADMIN_TOKEN", TOKEN)
    serve(script, monkeypatch, answer)
    assert script.main([BASE]) == 1
    out, err = capsys.readouterr()
    assert says in err
    assert out == ""
    assert TOKEN not in out + err


@pytest.mark.parametrize(
    "raised",
    [
        ValueError(f"Invalid header value b'Bearer {TOKEN}'"),  # http.client's own wording
        UnicodeEncodeError("latin-1", TOKEN, 3, 4, "ordinal not in range(256)"),
        http.client.IncompleteRead(TOKEN.encode()),
    ],
    ids=["header-refused", "not-latin-1", "cut-short"],
)
def test_a_request_that_cannot_be_sent_says_so_without_the_token(
    script: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raised: Exception,
) -> None:
    # Review 2026-12-02: fetch caught only HTTPError, URLError and OSError, so http.client's
    # ValueError reached Python's traceback, whose last line quoted the whole header.
    monkeypatch.setenv("AIMART_ADMIN_TOKEN", TOKEN)
    serve(script, monkeypatch, raised)
    assert script.main([BASE]) == 1
    out, err = capsys.readouterr()
    assert f"Could not ask {BASE} ({type(raised).__name__})" in err
    assert TOKEN not in out + err


FIRST_HALF = "synthetic0token0first0half"
SECOND_HALF = "synthetic0token0second0half"


@pytest.mark.parametrize(
    ("cut", "says"),
    [
        ("\n", "a line break"),
        ("\r", "a line break"),
        ("\r\n", "a line break"),
        (" ", "a space"),
        ("\t", "a space"),
        ("’", "a character other than plain letters, digits and punctuation"),
    ],
    ids=["lf", "cr", "crlf", "space", "tab", "quote-mark"],
)
def test_a_token_pasted_with_a_line_break_is_refused_and_never_shown(
    local_server: Any, cut: str, says: str
) -> None:
    """Review 2026-12-02: a token pasted across two lines was stripped at its ends only, and
    http.client refused its header with a ValueError quoting it; the traceback printed both
    halves (in the chat, when the script ran from the Run button). Now refused before anything
    is sent, saying what is wrong and never what the token is."""
    base, seen = local_server()
    token = FIRST_HALF + cut + SECOND_HALF
    env = {"PATH": os.environ.get("PATH", ""), "AIMART_ADMIN_TOKEN": token}
    done = subprocess.run(  # the real script, as the owner runs it
        [sys.executable, "-I", "-S", str(SCRIPT), base],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    printed = done.stdout + done.stderr
    assert done.returncode == 2, printed
    assert f"AIMART_ADMIN_TOKEN holds {says} inside it, so it was not used" in done.stderr
    assert FIRST_HALF not in printed
    assert SECOND_HALF not in printed
    assert "Traceback" not in printed
    assert seen == []  # nothing was sent


def test_a_keychain_or_typed_token_with_a_break_inside_is_refused_too(
    script: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AIMART_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(script.sys, "platform", "darwin")
    monkeypatch.setattr(script.shutil, "which", lambda _: "/usr/bin/security")

    def keychain(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, stdout=f"{FIRST_HALF}\n{SECOND_HALF}\n")

    monkeypatch.setattr(subprocess, "run", keychain)
    with pytest.raises(script.ReportError) as refused:
        script.admin_token()
    message = str(refused.value)
    assert message.startswith("The Keychain item aimart-admin-token holds a line break inside")
    assert FIRST_HALF not in message
    assert SECOND_HALF not in message

    def missing(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 44, stdout="", stderr="not found")

    monkeypatch.setattr(subprocess, "run", missing)
    monkeypatch.setattr(script.getpass, "getpass", lambda _: f" {FIRST_HALF}\x00{SECOND_HALF} ")
    with pytest.raises(script.ReportError, match="The token you typed holds a control character"):
        script.admin_token()
    with pytest.raises(script.ReportError, match="holds a control character"):
        script.usable(f"{FIRST_HALF}\x7f{SECOND_HALF}", "AIMART_ADMIN_TOKEN")


def test_the_token_comes_from_the_environment_then_the_keychain_then_a_prompt(
    script: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIMART_ADMIN_TOKEN", f" {TOKEN}\n")
    assert script.admin_token() == TOKEN  # the Keychain is not asked (it would raise here)
    monkeypatch.delenv("AIMART_ADMIN_TOKEN")
    asked: list[list[str]] = []

    def keychain(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        asked.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="from-the-keychain\n", stderr="")

    monkeypatch.setattr(script.sys, "platform", "darwin")
    monkeypatch.setattr(script.shutil, "which", lambda _: "/usr/bin/security")
    monkeypatch.setattr(subprocess, "run", keychain)
    assert script.admin_token() == "from-the-keychain"
    assert asked == [["security", "find-generic-password", "-s", "aimart-admin-token", "-w"]]

    def missing(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 44, stdout="", stderr="not found")

    prompts: list[str] = []
    monkeypatch.setattr(subprocess, "run", missing)
    monkeypatch.setattr(script.getpass, "getpass", lambda p: prompts.append(p) or "typed-token")
    assert script.admin_token() == "typed-token"
    assert prompts == ["Admin token (what you type is hidden): "]
    monkeypatch.setattr(script.getpass, "getpass", lambda _: "")
    with pytest.raises(script.ReportError, match="No admin token"):
        script.admin_token()


@pytest.mark.parametrize(
    ("given", "base"),
    [
        ("https://aimart.example.test/", "https://aimart.example.test"),
        ("https://aimart.example.test/v1/demand", "https://aimart.example.test"),
        (" http://127.0.0.1:8000 ", "http://127.0.0.1:8000"),
        ("http://localhost:8000", "http://localhost:8000"),
    ],
)
def test_the_address_is_tidied(script: Any, given: str, base: str) -> None:
    assert script.base_url([given]) == base


@pytest.mark.parametrize("given", ["http://aimart.example.test", "ftp://x.test", "aimart", ""])
def test_the_token_never_crosses_the_internet_unencrypted(
    script: Any, given: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AIMART_PUBLIC_BASE_URL", raising=False)
    with pytest.raises(script.ReportError):
        script.base_url([given] if given else [])


def test_the_address_can_come_from_the_environment(
    script: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIMART_PUBLIC_BASE_URL", BASE)
    assert script.base_url([]) == BASE


# ------------------------------------------------------------------ over a real socket
class _Recorder(BaseHTTPRequestHandler):
    """Answers /v1/demand with CANNED, or redirects there when the server says so."""

    seen: list[dict[str, str]]
    redirect_to: str | None

    def do_GET(self) -> None:
        self.seen.append(dict(self.headers))
        if self.redirect_to is not None:
            self.send_response(302)
            self.send_header("Location", self.redirect_to)
            self.end_headers()
            return
        payload = json.dumps(CANNED).encode()
        self.send_response(200 if self.path == "/v1/demand" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_: object) -> None:
        return None


@pytest.fixture
def local_server() -> Iterator[Any]:
    servers: list[HTTPServer] = []

    def start(redirect_to: str | None = None) -> tuple[str, list[dict[str, str]]]:
        seen: list[dict[str, str]] = []
        handler = type("Handler", (_Recorder,), {"seen": seen, "redirect_to": redirect_to})
        server = HTTPServer(("127.0.0.1", 0), handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{server.server_address[1]}", seen

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_a_redirect_is_never_followed_with_the_token(script: Any, local_server: Any) -> None:
    elsewhere, seen_elsewhere = local_server()
    base, _ = local_server(redirect_to=f"{elsewhere}/v1/demand")
    with pytest.raises(script.ReportError, match="redirect"):
        script.fetch(base, TOKEN)
    assert seen_elsewhere == []  # urllib would have sent the Authorization header there


def test_the_script_runs_on_the_standard_library_alone(local_server: Any) -> None:
    base, seen = local_server()
    env = {"PATH": os.environ.get("PATH", ""), "AIMART_ADMIN_TOKEN": TOKEN}
    done = subprocess.run(  # -S: no site-packages, so a third-party import would fail
        [sys.executable, "-I", "-S", str(SCRIPT), base],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(f"Demand report for {base}\n")
    assert TOKEN not in done.stdout + done.stderr
    assert [h.get("Authorization") for h in seen] == [f"Bearer {TOKEN}"]


def test_the_script_parses_as_python_3_9_and_imports_only_the_standard_library() -> None:
    # macOS's /usr/bin/python3 is 3.9; the venv's 3.13 would hide a newer construct.
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"), feature_version=(3, 9))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert imported - {"__future__"} <= sys.stdlib_module_names
    assert "datetime.UTC" not in SCRIPT.read_text(encoding="utf-8")  # 3.11+
