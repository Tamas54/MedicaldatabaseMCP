"""biomed_drug_recalls: openFDA gyógyszer-visszahívások (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

URL = f"{server.OPENFDA_BASE}/drug/enforcement.json"


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _rec(cls="Class II", date="20260708", **kw):
    r = {"classification": cls, "report_date": date, "status": "Ongoing", "recalling_firm": "Teszt Kft",
         "recall_number": "D-1", "product_description": "Metformin 500 mg", "reason_for_recall": "CGMP Deviations",
         "code_info": "Lot 123; Exp. 12/31/2028"}
    r.update(kw)
    return r


def _ok(*recs, total=None):
    return httpx.Response(200, json={"meta": {"results": {"total": total or len(recs)}}, "results": list(recs)})


@respx.mock
async def test_teljes_kimenet():
    respx.get(URL).mock(return_value=_ok(_rec(), total=91))
    out = await server.biomed_drug_recalls("metformin")
    assert "**Összes találat**: 91; megjelenítve (legfrissebbek): 1" in out
    assert "2026-07-08 — Class II (Ongoing)" in out and "Lot 123" in out and "CGMP Deviations" in out
    assert "Teszt Kft" in out and "D-1" in out
    assert "Class II: átmeneti" in out and "Class I:" not in out
    assert "Ne hagyja abba" in out and "amerikai piacra" in out and "FIGYELEM" in out


@respx.mock
async def test_besorolasok_sulyossag_szerint():
    respx.get(URL).mock(return_value=_ok(_rec("Class III"), _rec("Class I"), _rec("Class III")))
    out = await server.biomed_drug_recalls("metformin")
    sor = next(l for l in out.split("\n") if l.startswith("**Besorolás**"))
    assert sor.index("Class I:") < sor.index("Class III:") and sor.count("Class III:") == 1


@respx.mock
async def test_keresesi_parameterek_es_ongoing():
    route = respx.get(URL).mock(return_value=_ok(_rec()))
    out = await server.biomed_drug_recalls("metformin", status="Ongoing", limit=99)
    q = route.calls.last.request.url.params
    assert q["limit"] == "15" and q["sort"] == "report_date:desc"
    assert q["search"].startswith("(") and q["search"].endswith('AND status:"Ongoing"')
    assert "folyamatban lévő" in out


@respx.mock
async def test_idezojel_nem_tor_ki_a_keresesbol():
    route = respx.get(URL).mock(return_value=_ok(_rec()))
    await server.biomed_drug_recalls('x" OR status:"y')
    assert '"x" OR' not in route.calls.last.request.url.params["search"]


@respx.mock
async def test_nincs_talalat():
    respx.get(URL).mock(return_value=httpx.Response(404, json={"error": {"code": "NOT_FOUND"}}))
    out = await server.biomed_drug_recalls("zzz")
    assert "Nincs FDA-visszahívás" in out and "nem zárja ki" in out


@respx.mock
async def test_null_mezok():
    respx.get(URL).mock(return_value=httpx.Response(200, json={"meta": None, "results": [
        {"classification": None, "report_date": None, "code_info": None}]}))
    out = await server.biomed_drug_recalls("metformin")
    assert "besorolás nélkül" in out and "N/A" in out


@respx.mock
async def test_hiba_kozerthetoen():
    respx.get(URL).mock(return_value=httpx.Response(400))
    assert (await server.biomed_drug_recalls("metformin")).startswith("❌ OpenFDA visszahívás")


@pytest.mark.parametrize("kwargs,resz", [
    ({"drug_name": ""}, "Adjon meg"),
    ({"drug_name": '""'}, "Adjon meg"),
    ({"drug_name": "x", "status": "closed"}, "'all' vagy 'ongoing'"),
])
async def test_hibas_bemenet(kwargs, resz):
    assert resz in await server.biomed_drug_recalls(**kwargs)
