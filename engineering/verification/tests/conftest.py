import pytest

from navi import campus_session


@pytest.fixture(autouse=True)
def isolated_campus_key_store(tmp_path, monkeypatch):
    # Synthetic sessions must never use the person's actual encryption key.
    monkeypatch.setattr(campus_session, "user_key_directory", lambda: tmp_path / "user-key-store")
