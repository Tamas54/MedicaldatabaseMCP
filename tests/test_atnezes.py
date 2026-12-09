"""A teljes átnézés során talált hibák regressziós tesztjei (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server
import webui

EVENT = f"{server.OPENFDA_BASE}/drug/event.json"


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


@respx.mock
async def test_chembl_fazis_szovegkent_is_felismerve():
    respx.get(f"{server.CHEMBL_BASE}/molecule/search.json").mock(return_value=httpx.Response(200, json={"molecules": [
        {"molecule_chembl_id": "C1", "pref_name": "X", "max_phase": "4.0"}]}))
    assert "✅ 4.0" in await server.biomed_search_drug("x")


@respx.mock
async def test_irodalom_html_nelkul_folyoirattal():
    respx.get(f"{server.EPMC_BASE}/search").mock(return_value=httpx.Response(200, json={"hitCount": 1, "resultList": {
        "result": [{"title": "A <i>b</i>", "abstractText": "<h4>Intro</h4>p<0.05 and n>3",
                    "journalInfo": {"journal": {"title": "Teszt Journal"}}}]}}))
    out = await server.biomed_search_literature("x")
    assert "<h4>" not in out and "<i>" not in out and "p<0.05 and n>3" in out and "Teszt Journal" in out


@respx.mock
async def test_mellekhatas_arany_az_osszes_jelenteshez():
    respx.get(EVENT, params={"count": "patient.reaction.reactionmeddrapt.exact"}).mock(
        return_value=httpx.Response(200, json={"results": [{"term": "NAUSEA", "count": 50}]}))
    respx.get(EVENT).mock(return_value=httpx.Response(200, json={"meta": {"results": {"total": 1000}}}))
    out = await server.biomed_drug_adverse_events("x")
    assert "1,000 jelentés" in out and "a jelentések 5.0%-ában" in out and "100.0%" not in out


@respx.mock
async def test_mellekhatas_arany_nelkul_ha_az_osszes_nem_kerheto_le():
    respx.get(EVENT, params={"count": "patient.reaction.reactionmeddrapt.exact"}).mock(
        return_value=httpx.Response(200, json={"results": [{"term": "NAUSEA", "count": 50}]}))
    respx.get(EVENT).mock(return_value=httpx.Response(400))
    out = await server.biomed_drug_adverse_events("x")
    assert "NAUSEA**: 50" in out and "%" not in out.split("⚕️")[0]


@respx.mock
async def test_mellekhatas_nulla_talalat():
    respx.get(EVENT).mock(return_value=httpx.Response(404))
    assert (await server.biomed_drug_adverse_events("zzz")).startswith("Nincs mellékhatás-adat")


@pytest.mark.parametrize("keresett,elvart", [("aspirin", "A"), ("paracetamol", "P"), ("ismeretlen", "E")])
def test_chembl_valasztas(keresett, elvart):
    molekulak = [
        {"molecule_chembl_id": "X", "pref_name": None, "max_phase": None},
        {"molecule_chembl_id": "E", "pref_name": "EGYEB", "max_phase": "4.0"},
        {"molecule_chembl_id": "P", "pref_name": "ACETAMINOPHEN", "max_phase": "4.0",
         "molecule_synonyms": [{"molecule_synonym": "Paracetamol"}]},
        {"molecule_chembl_id": "A", "pref_name": "ASPIRIN", "max_phase": "4.0"},
    ]
    assert server._chembl_pick(molekulak, keresett)["molecule_chembl_id"] == elvart


@respx.mock
async def test_drug_info_az_uj_sema_szerint():
    drug = {"id": "C1", "name": "X", "drugType": "Small molecule", "maximumClinicalStage": "APPROVAL",
            "drugWarnings": [{"warningType": "Withdrawn", "year": 2004, "toxicityClass": "cardiotoxicity",
                              "description": "Heart risk"}],
            "indications": {"count": 2, "rows": [
                {"disease": {"name": "kiserleti"}, "maxClinicalStage": "PHASE_2"},
                {"disease": {"name": "jovahagyott"}, "maxClinicalStage": "APPROVAL"}]}}
    route = respx.post(server.OPENTARGETS_GQL).mock(side_effect=[
        httpx.Response(200, json={"data": {"search": {"hits": [{"id": "C1"}]}}}),
        httpx.Response(200, json={"data": {"drug": drug}})])
    out = await server.biomed_drug_info("x")
    kerdes = route.calls.last.request.content.decode()
    assert "maximumClinicalStage" in kerdes and "hasBeenWithdrawn" not in kerdes
    assert "VISSZAVONVA" in out and "2004" in out and "Heart risk" in out
    assert out.index("jovahagyott") < out.index("kiserleti") and "II. fázis" in out


def test_webui_regi_ip_k_takaritasa():
    webui._IP_NAPLO.clear()
    webui._OSSZES.clear()
    for i in range(5001):
        webui._IP_NAPLO[f"ip{i}"].append(0.0)
    assert webui._keret_rendben("uj", most=1000.0)
    assert list(webui._IP_NAPLO) == ["uj"]
    webui._IP_NAPLO.clear()
    webui._OSSZES.clear()


@pytest.mark.parametrize("torzs", ["[1]", '"x"', "5"])
def test_webui_nem_objektum_torzs_400(torzs):
    from starlette.testclient import TestClient
    client = TestClient(server.mcp.streamable_http_app())
    r = client.post("/api/eszkoz", content=torzs, headers={"Content-Type": "application/json"})
    assert r.status_code == 400
