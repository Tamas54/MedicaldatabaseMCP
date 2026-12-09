"""Rendbetétel (12-09): előközlés jelölése, /health, /experimentaldiagnost — hálózat nélkül."""
import httpx
import pytest
import respx

import server
import webui


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


@respx.mock
async def test_elokozles_nem_lektoralt_jelolve():
    respx.get(f"{server.EPMC_BASE}/search").mock(return_value=httpx.Response(200, json={"hitCount": 2, "resultList": {"result": [
        {"title": "A preprint", "source": "PPR", "bookOrReportDetails": {"publisher": "bioRxiv"}, "pubYear": "2026",
         "authorString": "X Y."},
        {"title": "A paper", "source": "MED", "journalInfo": {"journal": {"title": "Lancet"}}, "pubYear": "2025",
         "authorString": "Z W."}]}}))
    out = await server.biomed_search_literature("metformin", limit=2)
    assert "*előközlés, nem lektorált (bioRxiv)*" in out and "*Lancet*" in out and "N/A" not in out


@pytest.fixture
def kliens(app_kliens):
    return app_kliens


def test_health(kliens):
    r = kliens.get("/health")
    assert r.status_code == 200 and r.json() == {"ok": True, "eszkozok": len(webui.eszkozok(vars(server)))}


def test_kiserleti_diagnoszta_oldal(kliens):
    r = kliens.get("/experimentaldiagnost")
    assert r.status_code == 200 and r.headers.get("x-robots-tag") == "noindex"
    assert "Diagnoszta: felkészítő beszélgetés" in r.text and 'id="kepfajl"' in r.text and "paste" in r.text
    assert "Disallow: /experimentaldiagnost" in kliens.get("/robots.txt").text
