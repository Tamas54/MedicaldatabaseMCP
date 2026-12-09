"""A böngészős felület (webui.py): oldal, megosztási kép, eszközlista, eszközhívás — hálózat nélkül."""
import pytest
from starlette.testclient import TestClient

import server
import webui


@pytest.fixture(scope="module")
def _app_kliens():
    # a FastMCP munkamenet-kezelője példányonként egyszer indítható: modulonként egy kliens
    with TestClient(server.mcp.streamable_http_app(), base_url="https://biomed.example") as c:
        yield c


@pytest.fixture
def kliens(_app_kliens):
    webui._IP_NAPLO.clear()
    webui._OSSZES.clear()
    return _app_kliens


def test_app_oldal_magyarul_kitoltve(kliens):
    r = kliens.get("/app?lang=hu")
    assert r.status_code == 200 and '<html lang="hu">' in r.text
    n = len(webui.ADATBAZISOK)
    assert f"Egy kérdés, {n} orvosi adatbázis." in r.text
    assert 'content="https://biomed.example/og-hu.png"' in r.text
    assert "__" + "LANG__" not in r.text and "__NDB__" not in r.text and "__FORRASOK__" not in r.text


def test_app_nyelve_tartalekbol_angol(kliens):
    assert '<html lang="en">' in kliens.get("/app", headers={"accept-language": "de-DE,de"}).text
    assert '<html lang="hu">' in kliens.get("/app", headers={"accept-language": "hu-HU,hu;q=0.9"}).text


def test_proxy_mogotti_cim(kliens):
    r = kliens.get("/app?lang=en", headers={"x-forwarded-proto": "https", "x-forwarded-host": "medical.example.org"})
    assert 'content="https://medical.example.org/og-en.png"' in r.text


def test_megosztasi_kep_es_favicon(kliens):
    for ut in ("/og-hu.png", "/og-en.png"):
        r = kliens.get(ut)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert kliens.get("/favicon.svg").headers["content-type"].startswith("image/svg")


def test_kezdolap_kap_megosztasi_kepet_es_gombot(kliens):
    r = kliens.get("/?lang=hu")
    assert 'property="og:image" content="https://biomed.example/og-hu.png"' in r.text
    assert 'href="/app?lang=hu"' in r.text and "Próbáld ki a böngészőben" in r.text


def test_eszkozlista_minden_mcp_eszkoz(kliens):
    nevek = {e["nev"] for e in kliens.get("/api/eszkozok").json()["eszkozok"]}
    assert nevek == set(webui.eszkozok(vars(server)))
    assert {"biomed_rxnorm", "biomed_pubchem", "biomed_clinical_trials"} <= nevek


def test_eszkozhivas(kliens):
    # rövid lekérdezés: az eszköz hálózat nélkül, a saját ellenőrzésével válaszol
    r = kliens.post("/api/eszkoz", json={"eszkoz": "biomed_ema_medicines", "args": {"query": "a"}})
    assert r.status_code == 200 and r.json()["markdown"].startswith("❌ EMA")


@pytest.mark.parametrize("test,kod", [
    ({"eszkoz": "os_system", "args": {}}, 404),
    ({"eszkoz": "_http", "args": {}}, 404),
    ({"eszkoz": "biomed_rxnorm", "args": {"drug_name": "x", "rossz": 1}}, 400),
    ({"eszkoz": "biomed_rxnorm", "args": {}}, 400),
    ({"eszkoz": "biomed_rxnorm", "args": {"drug_name": "x" * 301}}, 400),
    ({"eszkoz": "biomed_rxnorm", "args": {"drug_name": "x", "limit": "sok"}}, 400),
])
def test_rossz_keres(kliens, test, kod):
    assert kliens.post("/api/eszkoz", json=test).status_code == kod


def test_ip_keret(kliens, monkeypatch):
    monkeypatch.setattr(webui, "PERCENKENT_IP", 2)
    k = {"eszkoz": "biomed_ema_medicines", "args": {"query": "a"}}
    assert [kliens.post("/api/eszkoz", json=k).status_code for _ in range(3)] == [200, 200, 429]


def test_argumentumok_tipusa():
    args, hiba = webui.argumentumok(server.biomed_search_literature,
                                    {"query": "x", "limit": "3", "only_open_access": "igen"})
    assert hiba is None and args == {"query": "x", "limit": 3, "only_open_access": True}


def test_ip_az_utolso_xff_elem(kliens, monkeypatch):
    # a kliens által hamisított első elem nem kerüli meg a keretet (Zoli, #25)
    monkeypatch.setattr(webui, "PERCENKENT_IP", 2)
    k = {"eszkoz": "biomed_ema_medicines", "args": {"query": "a"}}
    kodok = [kliens.post("/api/eszkoz", json=k, headers={"x-forwarded-for": f"10.0.0.{i}, 203.0.113.7"}).status_code
             for i in range(3)]
    assert kodok == [200, 200, 429]


def test_kezdolap_jelvenyei_a_kozos_listabol(kliens):
    r = kliens.get("/?lang=en")
    for nev in webui.ADATBAZISOK:
        assert f"<span>{nev}</span>" in r.text
