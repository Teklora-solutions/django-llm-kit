"""django_app(): does the Django app's config count as installed, however it was named (#65)?"""

from types import SimpleNamespace

from django.apps import apps
from django.conf import settings

from llm_kit.core.framework import django_app

CUSTOM = ["myproject.llm_kit_wiring.InertLLMKitConfig"]


def _custom_installed_apps(monkeypatch):
    # Directly, not override_settings: that would ask Django to rebuild its app registry
    # from a path that does not exist here.
    monkeypatch.setattr(settings, "INSTALLED_APPS", CUSTOM)
    monkeypatch.setattr(apps, "ready", True)


def test_a_custom_appconfig_path_counts_as_installed(monkeypatch):
    """INSTALLED_APPS names the config class, not "llm_kit": the registry knows better."""
    _custom_installed_apps(monkeypatch)
    monkeypatch.setattr(apps, "is_installed", lambda label: label == "llm_kit" and False)  # custom label
    monkeypatch.setattr(apps, "get_app_configs", lambda: [SimpleNamespace(name="llm_kit", label="wiring")])
    assert django_app() is True


def test_the_registry_says_no_when_the_app_isnt_there(monkeypatch):
    _custom_installed_apps(monkeypatch)
    monkeypatch.setattr(apps, "is_installed", lambda label: False)
    monkeypatch.setattr(apps, "get_app_configs", lambda: [SimpleNamespace(name="other", label="other")])
    assert django_app() is False


def test_this_test_project_is_installed():
    assert django_app() is True
