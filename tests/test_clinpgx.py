"""biomed_pharmacogenetics: ClinPGx gyógyszergenetikai ajánlások (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

GUIDE = f"{server.CLINPGX_BASE}/guidelineAnnotation"
LABEL = f"{server.CLINPGX_BASE}/label"


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _g(source, gene="CYP2C19", text="Ajanlas", gid="PA1"):
    return {"id": gid, "source": source, "relatedGenes": [{"symbol": gene}],
            "summaryMarkdown": {"html": f"<p>{text} &amp; <b>fontos</b></p>"}}


def _mock(guides, labels=(), label_status=200):
    g = respx.get(GUIDE).mock(return_value=httpx.Response(200, json={"data": list(guides)}))
    respx.get(LABEL).mock(return_value=httpx.Response(label_status, json={"data": list(labels)}))
    return g


@respx.mock
async def test_sorrend_html_tisztitas_es_licenc():
    route = _mock([_g("AHA", text="harmadik"), _g("DPWG", text="masodik"), _g("CPIC", text="elso")],
                  [{"id": "L1", "name": "Annotation of FDA Drug Label for x", "relatedGenes": [{"symbol": "CYP2C19"}]}])
    out = await server.biomed_pharmacogenetics("  Clopidogrel ")
    assert route.calls.last.request.url.params["relatedChemicals.name"] == "clopidogrel"
    assert out.index("elso") < out.index("masodik") < out.index("harmadik")
    assert "elso & fontos" in out and "<b>" not in out
    assert "- FDA Drug Label for x — https://www.clinpgx.org/labelAnnotation/L1" in out
    assert "CC BY-SA 4.0" in out and "ne módosítsa magától" in out and "FIGYELEM" in out


@respx.mock
async def test_genszuro():
    _mock([_g("CPIC", "CYP2D6", "igen"), _g("CPIC", "CYP2C19", "nem-kell")])
    out = await server.biomed_pharmacogenetics("codeine", gene="cyp2d6")
    assert "igen" in out and "nem-kell" not in out and "CYP2C19" not in out


@respx.mock
async def test_nincs_talalat():
    respx.get(GUIDE).mock(return_value=httpx.Response(404, json={"status": "fail"}))
    respx.get(LABEL).mock(return_value=httpx.Response(404, json={"status": "fail"}))
    out = await server.biomed_pharmacogenetics("plavix")
    assert "Nincs ClinPGx-ajánlás" in out and "nem jelenti" in out


@respx.mock
async def test_cimke_hiba_nem_viszi_el_az_iranyelvet():
    _mock([_g("CPIC")], label_status=400)
    out = await server.biomed_pharmacogenetics("clopidogrel")
    assert "Ajanlas" in out and "címke-adatokat most nem sikerült" in out


@respx.mock
async def test_irvanyelv_hiba_es_null_mezok():
    respx.get(GUIDE).mock(return_value=httpx.Response(400))
    assert (await server.biomed_pharmacogenetics("x")).startswith("❌ ClinPGx")
    server._http_client = None
    _mock([{"source": None, "relatedGenes": None, "summaryMarkdown": None}])
    out = await server.biomed_pharmacogenetics("warfarin")
    assert "gén nincs megadva" in out


@pytest.mark.parametrize("kwargs,resz", [
    ({"drug_name": ""}, "hatóanyagnevet"), ({"drug_name": "x" * 101}, "hatóanyagnevet"),
    ({"drug_name": "codeine", "gene": "CYP 2D6!"}, "A gén jele"),
])
async def test_hibas_bemenet(kwargs, resz):
    assert resz in await server.biomed_pharmacogenetics(**kwargs)
