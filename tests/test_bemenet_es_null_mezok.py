"""Bemenet-ellenőrzés (accession, OpenFDA-idézőjel) és null értékű GraphQL-mezők."""
import httpx
import pytest
import respx

import server


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


# ─── AlphaFold: uniprot_id ───────────────────────────────────────────────────

@respx.mock
@pytest.mark.parametrize("rossz", ["", "../../x?a=b#c", "P00520/../x", "abc", "P0052", "1ABCDE", "P00520&x=1"])
async def test_alphafold_ervenytelen_accession(rossz):
    route = respx.route().mock(return_value=httpx.Response(200, json=[]))
    out = await server.biomed_protein_structure(rossz)
    assert "Érvénytelen UniProt accession" in out
    assert not route.called


@respx.mock
@pytest.mark.parametrize("jo", ["P00520", "Q5VSL9", " p00520 ", "A0A024R161"])
async def test_alphafold_ervenyes_accession(jo):
    route = respx.get(url__regex=rf"{server.ALPHAFOLD_BASE}/prediction/[A-Z0-9]+$").mock(
        return_value=httpx.Response(200, json=[{"entryId": "AF-P00520-F1", "globalMetricValue": 91.2}]))
    out = await server.biomed_protein_structure(jo)
    assert route.called and "AF-" in out
    assert route.calls.last.request.url.path.startswith("/api/prediction/")


# ─── OpenFDA: idézőjel a névben ──────────────────────────────────────────────

def test_fda_term():
    assert server._fda_term('a" OR "b') == "a  OR  b"
    assert server._fda_term("ibuprofen") == "ibuprofen"
    assert "\\" not in server._fda_term("x\\y")


@respx.mock
async def test_openfda_keres_nem_modosithato_idezojellel():
    route = respx.get(f"{server.OPENFDA_BASE}/drug/event.json").mock(
        return_value=httpx.Response(404))
    await server.biomed_drug_adverse_events('a" OR "b')
    kereses = route.calls.last.request.url.params["search"]
    assert kereses.count('"') == 2 and kereses.startswith('patient.drug.medicinalproduct:"')


# ─── Open Targets: null mezők ────────────────────────────────────────────────

def _gql(*valaszok):
    return respx.post(server.OPENTARGETS_GQL).mock(
        side_effect=[httpx.Response(200, json=v) for v in valaszok])


@respx.mock
async def test_drug_info_null_mezokkel_nem_omlik_ossze():
    _gql({"data": {"search": {"hits": [{"id": "CHEMBL1"}]}}},
         {"data": {"drug": {"id": "CHEMBL1", "name": None, "mechanismsOfAction": None,
                            "indications": None}}})
    out = await server.biomed_drug_info("x")
    assert "CHEMBL1" in out and "FIGYELEM" in out


@respx.mock
async def test_drug_info_null_beagyazott_mezokkel():
    _gql({"data": {"search": {"hits": [{"id": "CHEMBL1"}]}}},
         {"data": {"drug": {"id": "CHEMBL1", "name": "X",
                            "mechanismsOfAction": {"rows": [{"mechanismOfAction": "M", "targets": None}]},
                            "indications": {"count": 1, "rows": [{"disease": None, "maxPhaseForIndication": 4}]}}}})
    out = await server.biomed_drug_info("x")
    assert "M" in out and "Indikációk" in out


@respx.mock
async def test_disease_info_null_mezokkel_nem_omlik_ossze():
    _gql({"data": {"search": {"hits": [{"id": "EFO_1"}]}}},
         {"data": {"disease": {"id": "EFO_1", "name": None, "associatedTargets": None}}})
    out = await server.biomed_disease_info("x")
    assert "EFO_1" in out


@respx.mock
async def test_disease_info_null_sorok():
    _gql({"data": {"search": {"hits": [{"id": "EFO_1"}]}}},
         {"data": {"disease": {"id": "EFO_1", "name": "D", "associatedTargets": {"count": 1, "rows": [
             {"target": None, "score": None, "datatypeScores": None}]}}}})
    out = await server.biomed_disease_info("x")
    assert "## 🏥 D" in out


# ─── Europe PMC: rendezés ────────────────────────────────────────────────────

@respx.mock
@pytest.mark.parametrize("sort,elvart", [("DATE", "P_PDATE_D desc"), ("date", "P_PDATE_D desc"),
                                         ("RELEVANCE", None), ("bármi", None)])
async def test_europepmc_rendezes(sort, elvart):
    route = respx.get(f"{server.EPMC_BASE}/search").mock(
        return_value=httpx.Response(200, json={"resultList": {"result": []}, "hitCount": 0}))
    await server.biomed_search_literature("metformin", sort=sort)
    assert route.calls.last.request.url.params.get("sort") == elvart
