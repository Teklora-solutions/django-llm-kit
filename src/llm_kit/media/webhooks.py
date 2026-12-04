"""Providers telling you a media job changed: the route ``POST llm/media/webhooks/<provider>/``
(in ``llm_kit.transport.sse.urls``). Settings and checks are ``llm_kit.core.media.webhooks``."""

from __future__ import annotations

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from llm_kit.core.media import webhooks as _core
from llm_kit.core.media.webhooks import (
    DEFAULTS,
    FAL_KEYS_URL,
    KEYS_FOR,
    REFETCH_EVERY,
    VERIFIERS,
    config_for,
    expected,
    job_id_in,
    submit_params,
    verified,
    verify_fal,
)

__all__ = [
    "DEFAULTS",
    "FAL_KEYS_URL",
    "KEYS_FOR",
    "REFETCH_EVERY",
    "VERIFIERS",
    "config_for",
    "expected",
    "job_id_in",
    "receive",
    "submit_params",
    "verified",
    "verify_fal",
]


@csrf_exempt
@require_POST
def receive(request, provider: str):
    from llm_kit.media.jobs import notify

    return HttpResponse(status=_core.receive(provider, request, notify))
