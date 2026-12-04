from django.apps import AppConfig


class LLMKitConfig(AppConfig):
    name = "llm_kit"
    label = "llm_kit"
    verbose_name = "LLM Kit"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # conf wires settings.LLM_KIT into llm_kit.core; the signal modules connect receivers on import.
        # Before anything imports litellm: use its bundled price map, not a network fetch at import.
        from llm_kit.core.touchpoints.backends import _quiet_litellm_import

        _quiet_litellm_import()

        # Touchpoints resolve against the catalogue, overrides and stored keys.
        from django.utils.module_loading import autodiscover_modules

        from llm_kit import conf  # noqa: F401
        from llm_kit.background import checks as background_checks  # noqa: F401
        from llm_kit.background import subagents as background_subagents  # noqa: F401  (its receiver)
        from llm_kit.catalogue import signals as catalogue_signals  # noqa: F401
        from llm_kit.core.touchpoints.env import set_default_env
        from llm_kit.persistence import checks as persistence_checks  # noqa: F401
        from llm_kit.persistence import signals as persistence_signals  # noqa: F401
        from llm_kit.touchpoints import signals as touchpoint_signals  # noqa: F401
        from llm_kit.touchpoints.env import DjangoEnv

        set_default_env(DjangoEnv())

        # Tools: llm_kit.core.tools.register() and select() use the catalogue with model tools.
        from llm_kit.core.tools import set_default_catalogue
        from llm_kit.tools.registry import tool_catalogue

        set_default_catalogue(tool_catalogue)

        # Media.save() with no storage given: the STORAGES alias MEDIA_STORAGE names, looked up
        # on every save so settings overrides apply.
        from django.core.files.storage import storages

        from llm_kit.core.media.storage import set_default_storage

        set_default_storage(lambda: storages[conf.get("MEDIA_STORAGE") or "default"])

        # Touchpoint.start(): media made in the background, on Django's task runner.
        from llm_kit.core.touchpoints.touchpoint import set_background_media
        from llm_kit.media import jobs as media_jobs

        set_background_media(media_jobs.start)

        # Background runs: the BackgroundRun model, the bus from CHANNEL_LAYERS, the log in the cache.
        # Looked up on each use, so tests (and settings overrides) can swap them.
        from llm_kit.background import bus as run_bus
        from llm_kit.background import log as run_log
        from llm_kit.background import service as run_service
        from llm_kit.core.background import bus as core_bus
        from llm_kit.core.background import log as core_log
        from llm_kit.core.background.engine import set_default_background

        set_default_background(run_service.engine)
        core_bus.set_bus_factory(lambda: run_bus.get_bus())
        core_log.set_log_factory(lambda: run_log.get_log())
        # Scoped settings, budgets and keys: the ScopedSetting, ScopedBudget and ProviderKey models;
        # a saved model choice's options from the catalogue tables.
        from llm_kit.core.scoped.registry import set_model_options
        from llm_kit.core.scoped.service import set_default_scoped
        from llm_kit.scoped import options as scoped_options
        from llm_kit.scoped import service as scoped_service

        set_default_scoped(scoped_service.engine)
        set_model_options(lambda tp, owner: scoped_options.model_options(tp, owner))
        autodiscover_modules("touchpoints")
        # Recording: sinks from LLM_KIT["RECORD_SINKS"], prices from the catalogue.
        from llm_kit.observability.setup import configure as configure_observability

        configure_observability()

        # Model tools: AgentAccess declarations, plus expose()/register() calls in apps' agent_tools.py.
        # A bad declaration stops start-up here rather than failing at the first tool call.
        from llm_kit.tools import registry as tool_registry

        autodiscover_modules("agent_tools")
        tool_registry.load()

        # Agents: declarations in apps' agents.py, run by the shared harness with Django's tools,
        # overrides and checkpoints.
        from llm_kit.agents.env import DjangoAgentEnv
        from llm_kit.core.agents.env import set_default_env as set_agent_env

        set_agent_env(DjangoAgentEnv())
        # agent(..., wakes=[wakes.Wake(...)]): declared with the agent, every time it is declared.
        from llm_kit.core.agents.spec import all_agents, on_register
        from llm_kit.core.wakes.engine import set_default_wakes
        from llm_kit.wakes import schedules as wake_schedules  # noqa: F401  (TIME_ZONE for schedules)
        from llm_kit.wakes.fire import engine as wake_engine
        from llm_kit.wakes.spec import declare_agent_wakes

        set_default_wakes(wake_engine)  # sources fire into WakeLog / WakeState

        on_register(declare_agent_wakes)
        for declared_early in all_agents():  # agents imported before this point
            declare_agent_wakes(declared_early)
        autodiscover_modules("agents")

        # Touchpoints declared next to graphs register when their module is imported.
        from llm_kit.runtime.graphs import registry

        registry.import_modules()

        # Every touchpoint, tool and agent is known now: check the agents fit together.
        from llm_kit.agents.registry import validate

        validate()

        # Wakes: declared in agents.py or apps' wakes.py; their targets must exist.
        autodiscover_modules("wakes")
        from llm_kit.wakes.spec import check as check_wakes

        if found := check_wakes():
            from django.core.exceptions import ImproperlyConfigured

            raise ImproperlyConfigured("Wake declarations have problems:\n- " + "\n- ".join(found))
        from llm_kit.wakes import checks as wake_checks  # noqa: F401
        from llm_kit.wakes import signals as wake_signals  # noqa: F401  (failures in a row pause a wake)
