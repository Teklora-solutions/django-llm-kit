"""Webhooks that wake agents: ``POST llm/wakes/<slug>/`` (in ``llm_kit.transport.sse.urls``).

Declare the wake with ``when=on_webhook("billing-inbox")`` and say in settings how its requests
are checked. Secrets belong in settings, never in the declaration::

    LLM_KIT = {
        "WAKE_WEBHOOKS": {
            "billing-inbox": {"verify": "standard", "secret": "whsec_..."},          # Standard Webhooks
            "shop": {"verify": "hmac", "header": "X-Shop-Signature", "secret": "...", "id": "event.id"},
            "partner": {"verify": "myapp.hooks:verify"},                               # fn(request, config) -> bool
        },
    }

The JSON body is the event's ``data`` (or what ``on_webhook(slug, data=fn(body, request))``
keeps of it). Its key, which drops a redelivery, is at ``"id"`` in the body (a dotted path), or
the ``webhook-id`` header. Answers:

* 404: no ``WAKE_WEBHOOKS`` entry for the slug, or no wake listening;
* 401: the check failed; 413: the body is over ``WAKE_WEBHOOK_MAX_BYTES``, or its data over 16 KB;
* 400: not a JSON object; 202: accepted (``{"events": [...]}``), 200: seen before.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from llm_kit.wakes.spec import Source

logger = logging.getLogger("llm_kit")

_listeners: dict[str, list[tuple[str, on_webhook]]] = {}  # slug -> [(wake name, source)]
_lock = threading.Lock()


class on_webhook(Source):  # noqa: N801 - reads as a declaration: when=on_webhook("billing-inbox")
    """A signed request to ``POST llm/wakes/<slug>/``; checked as ``WAKE_WEBHOOKS[slug]`` says.

    ``data``: ``fn(body, request) -> dict | None``: what of the body the wake gets (``None``:
    ignore this request). Default: the whole JSON body.
    """

    kind = "webhook"

    def __init__(self, slug: str, *, data: Callable[[Any, Any], dict | None] | None = None):
        from llm_kit.core.errors import ConfigError

        if not slug or "/" in slug:
            raise ConfigError(f"on_webhook slug {slug!r} must be a non-empty path segment.")
        self.slug, self.data = slug, data

    def describe(self) -> str:
        return f"webhook {self.slug!r}"

    def connect(self, fire) -> None:
        with _lock:
            _listeners.setdefault(self.slug, []).append((self.wake_name, self))

    def disconnect(self) -> None:
        with _lock:
            kept = [(n, s) for n, s in _listeners.get(self.slug, []) if s is not self]
            if kept:
                _listeners[self.slug] = kept
            else:
                _listeners.pop(self.slug, None)


def listening(slug: str) -> list[tuple[str, on_webhook]]:
    with _lock:
        return list(_listeners.get(slug, ()))


def slugs() -> list[str]:
    with _lock:
        return sorted(_listeners)


def config_for(slug: str) -> dict[str, Any] | None:
    from llm_kit import conf

    found = (conf.get("WAKE_WEBHOOKS") or {}).get(slug)
    return dict(found) if isinstance(found, dict) else None


def _key(request, body: Any, config: dict[str, Any]) -> str:
    from llm_kit.runtime.webhooks import header, value_at

    if config.get("id"):
        return value_at(body, str(config["id"])) or ""
    return header(request, "webhook-id") or header(request, "svix-id")


@csrf_exempt
@require_POST
def receive(request, slug: str):
    from llm_kit import conf
    from llm_kit.runtime.webhooks import verified
    from llm_kit.wakes.fire import fire

    config, listeners = config_for(slug), listening(slug)
    if config is None or not listeners:
        return HttpResponse(status=404)
    if len(request.body) > int(conf.get("WAKE_WEBHOOK_MAX_BYTES")):
        return HttpResponse(status=413)
    try:
        ok = verified(request, config)
    except Exception:  # noqa: BLE001 - a broken checker refuses, it doesn't 500
        logger.exception("Checking a wake webhook %r failed", slug)
        ok = False
    if not ok:
        return HttpResponse(status=401)
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return HttpResponse(status=400)
    if not isinstance(body, dict):
        return HttpResponse(status=400)
    key = _key(request, body, config)
    events, seen = [], 0
    for name, source in listeners:
        try:
            data = source.data(body, request) if source.data else body
            if data is None:
                continue
            log = fire(name, data, key=key, source=source.kind)
        except ValueError as e:  # data too large or not JSON
            return JsonResponse({"error": str(e)}, status=413)
        except Exception:  # noqa: BLE001 - one wake failing doesn't stop the others
            logger.exception("Wake %s: a webhook event was dropped", name)
            continue
        if log is None:
            seen += 1
        else:
            events.append({"wake": name, "event": log.pk, "outcome": log.outcome})
    if seen and not events:
        return JsonResponse({"events": [], "seen": True}, status=200)
    return JsonResponse({"events": events}, status=202)
