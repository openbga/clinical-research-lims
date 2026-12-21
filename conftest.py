"""Fixtures for every test suite run from the repository root (pyproject testpaths)."""

import pytest
from django.utils import translation

pytest_plugins = ["tools.requirement_run"]


@pytest.fixture(autouse=True)
def _restore_language():
    """Keep the language activated by a test client request within the test."""
    language = translation.get_language()
    try:
        yield
    finally:
        if language is None:
            translation.deactivate_all()
        else:
            translation.activate(language)


@pytest.fixture(autouse=True)
def _confirmed_unless_marked(request, monkeypatch):
    """Tests that are not about Confirm it is you (accounts.confirmation) save as if the person had
    just confirmed it is them (accounts.confirmation.check, which current() and every form that asks
    read), so that every such form need not be filled in twice. A test marked `confirmation` gets
    the real check."""
    if request.node.get_closest_marker("confirmation") is None:
        monkeypatch.setattr("accounts.confirmation.check", lambda request: (True, None))
