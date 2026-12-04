"""Agent tools in one catalogue filtered per caller: hand-written tools behind permissions
(``register``), and in a Django project tools generated from your models.

With Django, declare on a model (or with ``expose(Model, ...)`` for models you can't edit)::

    class Invoice(models.Model):
        class AgentAccess:
            description = "invoices we sent"
            fields = ["number", "customer", "total", "status"]
            search_fields = ["number", "customer__name"]
            filter_fields = ["status", "issued_on"]
            tenant_field = "organisation"           # or owner_field / agent_queryset / unscoped = "why"
            writes = "direct"                       # "none" | "direct" | "approval"
            writable_fields = ["total", "customer"]
            approval_fields = ["status"]

and use them::

    llm.bind_tools(llm_kit.tools.for_user(request.user))    # what this user may use, bound to them
    ToolNode(llm_kit.tools.all_tools())                     # graph built once; caller read per call
    llm.bind_tools(llm_kit.tools.for_config(config))        # inside a node, for the run's caller

The caller (user + tenant) is always set by the server, never by the model.
"""

from llm_kit.core.framework import django_app

if django_app():
    from llm_kit.core.tools import set_permission_check
    from llm_kit.tools.caller import AUTHENTICATED, PUBLIC, Caller, caller_for, caller_from
    from llm_kit.tools.registry import (
        ToolEntry,
        ToolSelection,
        all_tools,
        catalogue,
        entries_for,
        expose,
        for_config,
        for_user,
        guidance,
        register,
        select,
    )

    __all__ = [
        "AUTHENTICATED",
        "PUBLIC",
        "Caller",
        "ToolEntry",
        "ToolSelection",
        "all_tools",
        "approve",
        "caller_for",
        "caller_from",
        "catalogue",
        "entries_for",
        "expose",
        "for_config",
        "for_user",
        "guidance",
        "pending_for",
        "proposal_created",
        "proposal_decided",
        "register",
        "reject",
        "select",
        "set_permission_check",
    ]

    _PROPOSALS = {"approve", "reject", "pending_for", "proposal_created", "proposal_decided", "ProposalError"}

    def __getattr__(name):
        # Proposals import llm_kit.models; keep `import llm_kit.tools` usable before apps are ready.
        if name in _PROPOSALS:
            from llm_kit.tools import proposals

            return getattr(proposals, name)
        raise AttributeError(name)

else:
    from llm_kit.core.framework import needs_django
    from llm_kit.core.tools import (
        AUTHENTICATED,
        PUBLIC,
        Caller,
        ToolCatalogue,
        ToolEntry,
        ToolSelection,
        all_tools,
        caller_for,
        caller_from,
        catalogue,
        entries_for,
        for_config,
        for_user,
        guidance,
        register,
        select,
        set_default_catalogue,
        set_permission_check,
    )

    __all__ = [
        "AUTHENTICATED",
        "PUBLIC",
        "Caller",
        "ToolCatalogue",
        "ToolEntry",
        "ToolSelection",
        "all_tools",
        "caller_for",
        "caller_from",
        "catalogue",
        "entries_for",
        "for_config",
        "for_user",
        "guidance",
        "register",
        "select",
        "set_default_catalogue",
        "set_permission_check",
    ]

    __getattr__ = needs_django(
        __name__,
        {"expose", "approve", "reject", "pending_for", "proposal_created", "proposal_decided", "ProposalError"},
        "Tools from your models and approvals are the Django app's; register() hand-written tools.",
    )
