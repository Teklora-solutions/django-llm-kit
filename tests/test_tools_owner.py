"""llm_kit.tools in Django takes an Owner as a caller, and the permission check outside has_perm."""

from llm_kit import tools
from llm_kit.core.threads import Owner as CoreOwner
from llm_kit.runtime.access import Owner


def test_caller_for_takes_either_owner(django_user_model):
    user = django_user_model.objects.create(username="o1")
    caller = tools.caller_for(Owner(user=user, tenant="acme"))
    assert caller.user is user and caller.tenant == "acme"
    caller = tools.caller_for(CoreOwner(user="u7", tenant="t7"))
    assert caller.user == "u7" and caller.tenant_id == "t7"
    assert tools.caller_for(CoreOwner(user="u7", tenant="t7"), tenant="other").tenant_id == "other"


def test_set_permission_check_is_exported_in_django():
    from llm_kit.core.tools import caller as core_caller

    assert tools.set_permission_check is core_caller.set_permission_check
    tools.set_permission_check(lambda user, permission: user == "u7" and permission == "crm.view")
    try:
        assert tools.caller_for(CoreOwner(user="u7")).has_perm("crm.view")
        assert not tools.caller_for(CoreOwner(user="u8")).has_perm("crm.view")
    finally:
        tools.set_permission_check(None)
