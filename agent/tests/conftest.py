import pytest

from pcagent import apps


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / ".home"
    home.mkdir()
    monkeypatch.setattr(apps, "HOME", home)
    monkeypatch.setattr(apps, "STATE_FILE", tmp_path / "state" / "apps.json")
    return home
