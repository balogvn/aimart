"""The credit key: whoever has it can spend the credit bought with it, so it is a secret.

``aic_`` and 26 characters of lowercase base32 (130 random bits): an agent copies it through a
chat and a person through a new one, so it holds no capitals and no look-alikes to get wrong.
Only its SHA-256 is stored (``ledger.py``), and ``redact.py`` takes it out of every log line.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

PREFIX = "aic_"
_KEY = re.compile(r"aic_[a-z2-7]{26}")


def new_key() -> str:
    return PREFIX + base64.b32encode(secrets.token_bytes(20)).decode()[:26].lower()


def read_key(text: str) -> str | None:
    """The key in ``text``, forgiving capitals and the spaces around a pasted one, else None."""
    key = text.strip().lower()
    return key if _KEY.fullmatch(key) else None


def key_in(text: str) -> str | None:
    """The first key anywhere in ``text``, which may be its page's whole address, else None."""
    found = _KEY.search(text.lower())
    return found[0] if found else None


def key_hash(key: str) -> str:
    # A plain hash is enough: the key is 130 random bits, not a password someone chose.
    return hashlib.sha256(key.encode()).hexdigest()


def bearer_key(headers: Mapping[str, str]) -> str | None:
    """What ``Authorization: Bearer`` carries when it means to be a credit key, as it came.

    Anything else there is another service's token, which an MCP client may send to every
    server: not a payment, so the call is answered as one that carries none.
    """
    scheme, _, token = headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token.lower().startswith(PREFIX):
        return None
    return token
