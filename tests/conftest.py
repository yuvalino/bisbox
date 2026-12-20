"""Shared fixtures."""

import pytest

from bisbox import config as bbconfig


@pytest.fixture(autouse=True)
def _own_config(tmp_path_factory, monkeypatch):
    """Every test starts without config files and with the built-in warning states: the
    user config of the machine running the tests must not change what a test sees."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path_factory.mktemp('xdg')))
    bbconfig.set_active_warnings(None)
    yield
    bbconfig.set_active_warnings(None)
