"""How a background run's events reach the people watching it, as they happen (nothing is stored).

``LLM_KIT["RUN_EVENTS"]``:

* ``"local"``: watchers in this process only. Enough with the ``"thread"`` executor and one
  web process.
* ``"channels"``: the Channels layer (``CHANNEL_LAYERS``, e.g. Redis), so a run in a Celery
  worker reaches a watcher in any web process.
* ``"auto"`` (default): ``"channels"`` when ``CHANNEL_LAYERS`` is set, else ``"local"``.

The buses themselves are in ``llm_kit.core.background.bus``.
"""

from __future__ import annotations

from llm_kit.core.background.bus import QUEUE_SIZE, ChannelsBus, LocalBus, RedisBus, _local

__all__ = ["QUEUE_SIZE", "ChannelsBus", "LocalBus", "RedisBus", "get_bus"]


def get_bus() -> LocalBus | ChannelsBus:
    from llm_kit import conf

    mode = conf.get("RUN_EVENTS")
    if mode not in ("auto", "local", "channels"):
        from llm_kit.core.errors import ConfigError

        raise ConfigError(f'RUN_EVENTS must be "auto", "local" or "channels", not {mode!r}.')
    if mode == "local":
        return _local
    layer = _channel_layer()
    if mode == "auto" and type(layer).__name__ == "InMemoryChannelLayer":
        layer = None  # in-process anyway, and bound to one event loop; runs have their own
    if layer is None:
        if mode == "channels":
            from llm_kit.core.errors import ConfigError

            raise ConfigError('RUN_EVENTS="channels" needs django-channels and CHANNEL_LAYERS.')
        return _local
    return ChannelsBus(layer)


def _channel_layer():
    from django.conf import settings

    if not getattr(settings, "CHANNEL_LAYERS", None):
        return None
    try:
        from channels.layers import get_channel_layer
    except ImportError:
        return None
    return get_channel_layer()
