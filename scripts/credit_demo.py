#!/usr/bin/env python3
"""See prepaid credit work from start to finish, on this machine: no account, wallet or money.

    uv run python scripts/credit_demo.py

It starts the real service with the tests' stand-in for Moove (``FakeMoove``), then plays an
agent that has no wallet: it asks for a price, opens an order, waits for its person to pay, and
spends the credit. The person is you: open the page it prints and press the button. The page
behind that button stands in for Moove's checkout, and paying there sends the service the same
two signed messages Moove would. ``--auto`` presses it for you.

Nothing here reaches the internet, and nothing is kept once it ends or you press Ctrl+C.
"""

from __future__ import annotations

import argparse
import base64
import logging
import os
import sys
import tempfile
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
import httpx
import uvicorn
from starlette.requests import Request
from starlette.responses import HTMLResponse

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))

import aimart_testkit as kit  # noqa: E402 - found through the line above
from aimart_parquet.api.app import MOOVE_PATH, create_app  # noqa: E402
from aimart_parquet.config import Settings  # noqa: E402
from aimart_parquet.payments import Payments  # noqa: E402

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

CHECKOUT = "/pretend-moove/"
PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Pretend Moove</title>
<style>body {{ font: 1rem/1.5 system-ui, sans-serif; max-width: 30rem; margin: 4rem auto;
padding: 0 1.25rem; }} button {{ font: inherit; font-weight: 600; padding: .75rem 1.25rem; }}
</style><h1>{title}</h1><p>{text}</p>{button}</html>"""


class PretendMoove:
    """The service, with its links to Moove's checkout led to a page on this machine."""

    def __init__(self, app: ASGIApp, moove: kit.FakeMoove, base: str) -> None:
        self._app, self._moove, self._base = app, moove, base

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if path.startswith(CHECKOUT):
            await self._checkout(scope, receive, send)
        elif path.startswith("/credit/"):
            await self._app(scope, receive, self._led_here(send))
        else:
            await self._app(scope, receive, send)

    def _led_here(self, send: Send) -> Send:
        # The service only ever shows a link to moove.xyz (``PaymentLink.is_for``), so the page
        # is changed on its way out and the service itself is left as it is.
        start: list[Message] = []

        async def changed(message: Message) -> None:
            if message["type"] == "http.response.start":
                start.append(message)
                return
            body = message["body"].replace(b"https://moove.xyz/@ada/pay/", CHECKOUT.encode())
            for first in start:
                kept = [(k, v) for k, v in first["headers"] if k.lower() != b"content-length"]
                await send({**first, "headers": kept})
            start.clear()
            await send({**message, "body": body})

        return changed

    async def _checkout(self, scope: Scope, receive: Receive, send: Send) -> None:
        link_id = scope["path"].removeprefix(CHECKOUT)
        link = next((link for link in self._moove.links if link["id"] == link_id), None)
        if link is None:
            page = HTMLResponse("There is no such link.", 404)
        elif Request(scope).method == "POST":
            await self.pay(link_id)
            title = f"Paid ${link['toAmount']}, in pretend money"
            text = "Close this tab and go back to the AImart page: it now shows the credit."
            page = HTMLResponse(PAGE.format(title=title, text=text, button=""))
        else:
            title = f"Pretend Moove: pay ${link['toAmount']}"
            text = "This page stands in for Moove's checkout. No money moves."
            button = '<form method="post"><button>Pretend to pay</button></form>'
            page = HTMLResponse(PAGE.format(title=title, text=text, button=button))
        await page(scope, receive, send)

    async def pay(self, link_id: str) -> None:
        """What Moove does once a person paid: two signed messages to the service."""
        async with httpx.AsyncClient(base_url=self._base) as http:
            for body in self._moove.pay(link_id):
                sent = await http.post(MOOVE_PATH, content=body, headers=self._moove.signed(body))
                sent.raise_for_status()


def _settings(folder: Path, base: str) -> Settings:
    for name in [name for name in os.environ if name.startswith("AIMART_")]:
        del os.environ[name]  # a demo never runs on real settings
    # Nor through a proxy: the agent, the service and the pretend Moove are all on this machine.
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1"
    return Settings(
        _env_file=None,
        artifact_dir=folder / "artifacts",
        public_base_url=base,
        pay_to_evm=kit.PAY_TO_EVM,
        log_level="ERROR",
        **{
            **kit.credit_settings(folder),
            "credit_seller_name": "Ada Example",
            "credit_seller_contact": "ada@seller.example",
        },
    )


async def _agent(base: str, checkout: PretendMoove, *, auto: bool, browser: bool) -> None:
    """An agent whose app gave it AImart's address and nothing to pay with."""
    import mcp  # noqa: PLC0415 - as an agent's own app would
    from mcp.client.streamable_http import streamable_http_client  # noqa: PLC0415

    file = REPO / "docs/examples/sales.csv"
    sales = {
        "filename": file.name,
        "content_base64": base64.b64encode(file.read_bytes()).decode(),
    }
    async with mcp.Client(streamable_http_client(f"{base}/mcp")) as aimart:
        print(f"1. An agent with no wallet asks AImart to convert {file.name}.")
        quote = (await aimart.call_tool("convert_to_parquet", sales)).structured_content
        price = int(quote["accepts"][0]["amount"]) / 1_000_000
        print(f"   AImart: that costs ${price:.2f}. {quote['error']}\n")

        print("2. It calls buy_credit for $5, and shows its person the page it gets:\n")
        bought = await aimart.call_tool("buy_credit", {"amount_usd": 5})
        offer = bought.structured_content
        page, key = offer["payment_page"], offer["credit_key"]
        print(f"   {page}\n")
        if auto:
            print("   (--auto: paying for you)")
            await checkout.pay(checkout._moove.links[-1]["id"])
        else:
            print("   Read it and press the button. Waiting for you to pay ...")
            if browser:
                webbrowser.open(page)
        while True:
            status = (
                await aimart.call_tool("check_credit", {"credit_key": key})
            ).structured_content
            if status["credit_left"] != "$0":
                break
            await anyio.sleep(1)
        print(f"   The payment arrived: {status['credit_left']} of credit.\n")

        print("3. The agent sends the file again, with its credit key.")
        done = await aimart.call_tool("convert_to_parquet", {**sales, "credit_key": key})
        table = done.structured_content
        print(f"   AImart: {table['report']['rows']} rows are ready. {done.content[-1].text}\n")

        print("4. It sends a file that turns out to be broken.")
        broken = {
            "filename": "broken.xlsx",
            "content_base64": base64.b64encode(b"PK\x03\x04").decode(),
        }
        failed = await aimart.call_tool("convert_to_parquet", {**broken, "credit_key": key})
        status = (await aimart.call_tool("check_credit", {"credit_key": key})).structured_content
        print(f"   AImart: {failed.structured_content['error']['message']}")
        print(f"   Nothing was charged: {status['credit_left']} is still left.\n")


async def _run(port: int, *, auto: bool, browser: bool) -> None:
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as folder:
        settings, moove = _settings(Path(folder), base), kit.FakeMoove()
        payments = Payments(settings, [kit.FakeFacilitator(networks=(kit.BASE_MAINNET,))])
        app = create_app(settings, payments=payments, moove=moove.client())
        logging.getLogger("uvicorn").setLevel(logging.ERROR)
        checkout = PretendMoove(app, moove, base)
        server = uvicorn.Server(
            uvicorn.Config(checkout, host="127.0.0.1", port=port, log_config=None, access_log=False)
        )
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(server.serve)
            while not server.started:  # noqa: ASYNC110 - uvicorn has no event for it
                await anyio.sleep(0.05)
            await _agent(base, checkout, auto=auto, browser=browser)
            if not auto:
                print("That is all of it. The page stays open until you press Ctrl+C here.")
                await anyio.sleep_forever()
            server.should_exit = True


def main() -> int:
    parser = argparse.ArgumentParser(description="See prepaid credit work, with pretend money.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--auto", action="store_true", help="Pay without waiting for a person.")
    parser.add_argument("--no-browser", action="store_true", help="Only print the page's address.")
    args = parser.parse_args()
    try:
        anyio.run(lambda: _run(args.port, auto=args.auto, browser=not args.no_browser))
    except KeyboardInterrupt:
        print("\nStopped. Nothing was kept.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
