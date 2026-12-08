import pytest

import planner


def pytest_configure(config):
    config.addinivalue_line("markers", "vague: run with the vague-request question switched on")


@pytest.fixture(autouse=True)
def _no_vague_question(request, monkeypatch):
    """Most fixtures are specific enough to plan from a place and a time alone. The vague-request question is tested
    on its own (mark a test `vague` to switch it on)."""
    if "vague" not in request.keywords:
        monkeypatch.setattr(planner, "too_vague", lambda parsed, previous=None: False)
