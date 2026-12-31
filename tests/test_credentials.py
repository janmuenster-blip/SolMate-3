import os
import stat

import pytest
from aiohttp.test_utils import TestClient, TestServer

from solmate_os import credentials
from solmate_os.config import Config, load_env_file
from solmate_os.controller import Controller
from solmate_os.simulator import SimulatedSolMate
from solmate_os.storage import Storage
from solmate_os.web import create_app


def test_save_replaces_and_keeps_other_lines(tmp_path, monkeypatch):
    env = tmp_path / "env"
    env.write_text("# Kommentar\nECOFLOW_ACCESS_KEY=abc\nECOVACS_PASSWORD=alt\nECOVACS_PASSWORD=noch-älter\n")
    credentials.save("ECOVACS_PASSWORD", "neu wert$1", env)
    text = env.read_text()
    assert text.count("ECOVACS_PASSWORD") == 1 and "ECOVACS_PASSWORD='neu wert$1'" in text
    assert "# Kommentar" in text and "ECOFLOW_ACCESS_KEY=abc" in text
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600
    monkeypatch.delenv("ECOVACS_PASSWORD", raising=False)
    load_env_file(env)
    assert os.environ["ECOVACS_PASSWORD"] == "neu wert$1"
    st = credentials.status(env)
    assert st["ECOVACS_PASSWORD"] and st["ECOFLOW_ACCESS_KEY"] and not st["AQARA_APP_KEY"]
    for bad in ("", "a'b", "a\nb", "x" * 501):
        with pytest.raises(credentials.CredentialError):
            credentials.save("ECOVACS_PASSWORD", bad, env)
    with pytest.raises(credentials.CredentialError):
        credentials.save("PATH", "/tmp", env)  # nur erlaubte Namen
    with pytest.raises(credentials.CredentialError):
        credentials.save(credentials.PIN_NAME, "12ab", env)


async def test_web_pin_setup_then_protected(tmp_path):
    env = tmp_path / "env"
    restarts = []
    cfg = Config()
    ctl = Controller(cfg, SimulatedSolMate(seed=1), Storage(tmp_path / "db"))
    async with TestClient(TestServer(create_app(ctl, env_path=env, restart=lambda: restarts.append(1)))) as c:
        st = await (await c.get("/api/credentials")).json()
        assert st["pin_set"] is False and not any(f["set"] for f in st["fields"])
        # ohne PIN: keine Zugangsdaten, kein Neustart
        assert (await c.post("/api/credentials", json={"name": "ECOVACS_PASSWORD", "value": "x"})).status == 403
        assert (await c.post("/api/restart", json={})).status == 403
        assert (await c.post("/api/credentials/pin", data="pin=1234")).status == 400  # nur JSON
        r = await c.post("/api/credentials/pin", json={"pin": "2468"})
        assert r.status == 200 and restarts == [1]
        assert "SOLMATE_OS_PIN='2468'" in env.read_text()
        assert "Zugangsdaten" in await (await c.get("/zugang")).text()

    cfg.pin = "2468"  # so sieht es nach dem Neustart aus
    async with TestClient(TestServer(create_app(ctl, env_path=env, restart=lambda: restarts.append(2)))) as c:
        assert (await c.get("/api/credentials")).status == 401
        assert (await c.get("/zugang", allow_redirects=False)).headers["Location"] == "/login?next=/zugang"
        h = {"X-PIN": "2468"}
        assert (await c.post("/api/credentials/pin", json={"pin": "1111"}, headers=h)).status == 403
        r = await c.post("/api/credentials", json={"name": "ECOVACS_PASSWORD", "value": "geheim"}, headers=h)
        body = await r.json()
        assert r.status == 200 and "geheim" not in await r.text()
        assert {f["name"]: f["set"] for f in body["fields"]}["ECOVACS_PASSWORD"] is True
        assert (await c.post("/api/restart", json={}, headers=h)).status == 200 and restarts == [1, 2]


async def test_camera_pin_as_query_only_for_camera(tmp_path):
    cfg = Config()
    cfg.pin = "2468"
    ctl = Controller(cfg, SimulatedSolMate(seed=1), Storage(tmp_path / "db"))
    async with TestClient(TestServer(create_app(ctl, env_path=tmp_path / "env"))) as c:
        # Kamera mit ?pin= erreicht die App (404: hier gibt es kein Smart Home) – ohne PIN: 401
        assert (await c.get("/api/smarthome/camera.jpg?id=x&pin=2468")).status == 404
        assert (await c.get("/api/smarthome/camera.jpg?id=x&pin=0000")).status == 401
        assert (await c.get("/api/smarthome/camera.jpg?id=x")).status == 401
        # andere Adressen nehmen die PIN nicht als Parameter
        assert (await c.get("/api/status?pin=2468")).status == 401
