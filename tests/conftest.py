import pytest


@pytest.fixture(autouse=True)
def _isolated_profiles(tmp_path, monkeypatch):
    """Saved behavior profiles go to a temporary folder, never the real user folder."""
    monkeypatch.setenv("COMPUTER_CONTROL_HOME", str(tmp_path / "cc_home"))
