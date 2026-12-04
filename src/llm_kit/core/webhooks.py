"""Checking that a webhook came from who it says: shared by media jobs and wakes. ``request``
is anything with ``headers`` (a mapping) and ``body`` (bytes): a Django request, or your own.

``verified(request, config)`` with ``config["verify"]``:

* ``"standard"`` (default): Standard Webhooks (standardwebhooks.com, Svix): ``webhook-id``,
  ``webhook-timestamp`` and ``webhook-signature`` headers, a ``whsec_`` ``secret``;
* ``"hmac"``: an HMAC-SHA256 of the body in ``header``, hex or base64 (``sha256=`` allowed);
* a dotted path to ``fn(request, config) -> bool``, or the function itself.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from collections.abc import Callable
from typing import Any

TOLERANCE = 300  # seconds a signed timestamp may be off


def header(request, name: str) -> str:
    return request.headers.get(name) or ""


def verify_standard(request, config: dict[str, Any]) -> bool:
    """Standard Webhooks (standardwebhooks.com): HMAC-SHA256 of ``id.timestamp.body``."""
    secret = str(config.get("secret") or "")
    msg_id = header(request, "webhook-id") or header(request, "svix-id")
    stamp = header(request, "webhook-timestamp") or header(request, "svix-timestamp")
    signatures = header(request, "webhook-signature") or header(request, "svix-signature")
    if not (secret and msg_id and stamp and signatures):
        return False
    try:
        if abs(time.time() - int(stamp)) > TOLERANCE:
            return False
        key = base64.b64decode(secret.removeprefix("whsec_"))
    except ValueError:
        return False
    signed = f"{msg_id}.{stamp}.".encode() + request.body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    for part in signatures.split():
        version, _, signature = part.partition(",")
        if version == "v1" and hmac.compare_digest(signature, expected):
            return True
    return False


def verify_hmac(request, config: dict[str, Any]) -> bool:
    """An HMAC-SHA256 of the body in one header, hex or base64 (``sha256=`` prefix allowed)."""
    secret, name = str(config.get("secret") or ""), str(config.get("header") or "")
    given = header(request, name).strip().removeprefix("sha256=") if name else ""
    if not secret or not given:
        return False
    digest = hmac.new(secret.encode(), request.body, hashlib.sha256).digest()
    return hmac.compare_digest(given, digest.hex()) or hmac.compare_digest(given, base64.b64encode(digest).decode())


VERIFIERS: dict[str, Callable[..., bool]] = {"standard": verify_standard, "hmac": verify_hmac}


def verified(request, config: dict[str, Any], verifiers: dict[str, Callable[..., bool]] | None = None) -> bool:
    from llm_kit.core.graphs import import_target

    how = config.get("verify") or "standard"
    check = (verifiers or VERIFIERS).get(how) if isinstance(how, str) else how
    if check is None:
        check = import_target(how)
    return bool(check(request, config))


def config_problem(config: Any) -> str | None:
    """Why a webhook config can't verify anything, or None."""
    if not isinstance(config, dict):
        return "must be a dict"
    how = config.get("verify") or "standard"
    if how in ("standard", "hmac") and not config.get("secret"):
        return f'verify "{how}" needs a "secret"'
    if how == "hmac" and not config.get("header"):
        return 'verify "hmac" needs the "header" the signature is in'
    if isinstance(how, str) and how not in ("standard", "hmac", "fal") and ":" not in how and "." not in how:
        return f'verify is "standard", "hmac" or "pkg.module:function", not {how!r}'
    return None


def value_at(body: Any, path: str) -> str | None:
    """The value at a dotted ``path`` in a JSON body, as text; None when missing or empty."""
    value = body
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return str(value) if value not in (None, "") else None
