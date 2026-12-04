"""Model catalogue for Django: stored in the DB, synced from models.dev, OpenRouter and LiteLLM.

    from llm_kit import catalogue

    catalogue.sync()                                  # or: manage.py llm_kit_sync_catalogue
    m = catalogue.get("anthropic/claude-sonnet-5-5")  # CatalogueModel or None
    catalogue.search(requires={"tool_call": True, "input": ["image"]}, max_price_input=3)
    catalogue.has_credentials("gemini")

Never syncs during a request: run the command or the scheduled task
(``llm_kit.tasks.run_catalogue_sync``).
"""

from llm_kit.core.framework import django_app

if not django_app():
    raise ImportError(
        'llm_kit.catalogue is the catalogue in the Django app\'s database: add "llm_kit" to INSTALLED_APPS. '
        "Elsewhere, look models up with llm_kit.core.setup()'s env.lookup(ref) and env.sync_catalogue().",
        name="llm_kit.catalogue",
    )

from llm_kit.catalogue.queries import active, get, has_credentials, prices, recent_changes, search
from llm_kit.catalogue.refresh import apply_override, configured_sources, is_stale, last_synced, sync
from llm_kit.catalogue.store import DjangoCatalogueStore

__all__ = [
    "DjangoCatalogueStore",
    "active",
    "apply_override",
    "configured_sources",
    "get",
    "has_credentials",
    "is_stale",
    "last_synced",
    "prices",
    "recent_changes",
    "search",
    "sync",
]
