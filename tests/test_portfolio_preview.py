"""Use ephemeral encrypted fixtures, never portfolio data from the checkout."""
import base64
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken

from vmi.account_setup import protect
from vmi.accounts import password_hash
from vmi.github_sync import pack
from vmi.portfolio_preview import Viewer


def test_backup_sign_in_and_isolation(tmp_path):
    key = Fernet.generate_key().decode()
    viewer = Viewer(key, tmp_path)
    for folder in ("accounts", "identities", "setup"):
        (tmp_path / folder).mkdir()
    password = password_hash("fixture password")
    (tmp_path / "setup/admin.fernet").write_bytes(protect(viewer.cipher, {
        "version": 1, "first": password, "second": password_hash("second password")
    }))
    for name in ("alice", "brian", "disabled", "unbacked"):
        (tmp_path / f"identities/{name}.fernet").write_bytes(protect(viewer.cipher, {
            "hash": password, "enabled": name != "disabled"
        }))
    for name in ("admin", "alice", "brian"):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript('''
                CREATE TABLE portfolios(id, name, cash);
                CREATE TABLE daily_marks(portfolio_id, key, day, value, data);
                INSERT INTO daily_marks VALUES (1,'__portfolio__','2026-10-10',900,'{"free_cash":600}');
            ''')
            db.execute("INSERT INTO portfolios VALUES (1,?,850)", (name,))
            db.commit()
            saved = db.serialize()
        saved = saved[:18] + b"\x02\x02" + saved[20:]
        (tmp_path / f"accounts/{name}.fernet").write_bytes(viewer.cipher.encrypt(pack({
            "name": name, "db": base64.b64encode(saved).decode()
        })))
    assert viewer.sign_in("alice", "wrong") is None
    assert viewer.sign_in("disabled", "fixture password") is None
    assert viewer.sign_in("admin", "fixture password") is None
    admin = viewer.sign_in("admin", "fixture password", "second password")
    alice = viewer.sign_in("Alice", "fixture password")
    brian = viewer.sign_in("brian", "fixture password")
    assert viewer.load(admin)[0][0]["name"] == "admin"
    assert viewer.load(alice)[0][0]["name"] == "alice"
    assert viewer.load(alice)[0][0]["history"][0]["Free cash"] == 600
    assert viewer.load(brian)[0][0]["name"] == "brian"
    assert viewer.load(viewer.sign_in("unbacked", "fixture password")) is None
    with pytest.raises(PermissionError):
        viewer.load(replace(alice, expires=0))
    with pytest.raises(InvalidToken, match=""):
        Viewer(Fernet.generate_key().decode(), tmp_path).load(alice)
    (tmp_path / "accounts/alice.fernet").write_bytes((tmp_path / "accounts/brian.fernet").read_bytes())
    with pytest.raises(ValueError, match="different account"):
        viewer.load(alice)

    testing = pytest.importorskip("streamlit.testing.v1")
    from unittest.mock import patch
    path = Path(__file__).resolve().parents[1] / "preview/streamlit.py"
    with patch("vmi.portfolio_preview.Viewer", return_value=viewer):
        app = testing.AppTest.from_file(path)
        app.secrets["vmi_preview"] = {"recovery_key": key}
        app.run()
        assert not app.exception and not app.dataframe
        app.text_input[0].input("brian")
        app.text_input[1].input("fixture password")
        app.button[0].click().run()
        assert not app.exception and not app.error
        assert app.selectbox[0].options == ["brian"]
        app.sidebar.button[0].click().run()
        assert not app.exception and not app.dataframe
        assert app.button[0].label == "Sign in"
