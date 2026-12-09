"""biomed_rare_disease: Orphadata ritka betegségek (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

B = server.ORPHADATA_BASE
LIST = f"{B}/rd-cross-referencing/orphacodes"


@pytest.fixture(autouse=True)
def friss():
    server._http_client = None
    server._orpha_list = None
    yield
    server._http_client = None
    server._orpha_list = None


def _ok(results):
    return httpx.Response(200, json={"data": {"results": results}})


def _lista():
    return respx.get(LIST).mock(return_value=_ok([
        {"ORPHAcode": 558, "Preferred term": "Marfan syndrome"},
        {"ORPHAcode": 586, "Preferred term": "Cystic fibrosis"},
        {"ORPHAcode": 1, "Preferred term": "Cystic hygroma"}]))


def _reszletek(code=558, **status):
    base = {"Preferred term": "Marfan syndrome", "Synonym": ["MFS"], "Date": "2026-06-23 07:53:50",
            "SummaryInformation": [{"Definition": "A connective tissue disease."}],
            "OrphanetURL": "http://orpha.net/x",
            "ExternalReference": [{"Source": "ICD-10", "Reference": "Q87.4"}, {"Source": "UMLS", "Reference": "C1"}]}
    hist = {"TypeOfInheritance": ["Autosomal dominant"], "AverageAgeOfOnset": ["All ages"]}
    epi = {"Prevalence": [
        {"PrevalenceValidationStatus": "Validated", "PrevalenceClass": "1-5 / 10 000",
         "PrevalenceGeographic": "United States", "PrevalenceType": "Point prevalence"},
        {"PrevalenceValidationStatus": "Validated", "PrevalenceClass": "1-9 / 100 000",
         "PrevalenceGeographic": "Europe", "PrevalenceType": "Point prevalence"},
        {"PrevalenceValidationStatus": "Not yet validated", "PrevalenceClass": ">1 / 1000",
         "PrevalenceGeographic": "Worldwide"}]}
    pheno = {"Disorder": {"HPODisorderAssociation": [
        {"HPO": {"HPOTerm": "Myopia", "HPOId": "HP:1"}, "HPOFrequency": "Frequent (79-30%)"},
        {"HPO": {"HPOTerm": "Tall stature", "HPOId": "HP:2"}, "HPOFrequency": "Very frequent (99-80%)"},
        {"HPO": {"HPOTerm": "Ritka jel", "HPOId": "HP:3"}, "HPOFrequency": "Occasional (29-5%)"},
        {"HPO": {"HPOTerm": "Kizart jel", "HPOId": "HP:4"}, "HPOFrequency": "Excluded (0%)"}]}}
    for name, data in (("rd-cross-referencing", base), ("rd-natural_history", hist),
                       ("rd-epidemiology", epi), ("rd-phenotypes", pheno)):
        code_status = status.get(name.split("-")[1], 200)
        resp = _ok(data) if code_status == 200 else httpx.Response(code_status)
        respx.get(f"{B}/{name}/orphacodes/{code}").mock(return_value=resp)


@respx.mock
async def test_nev_szerint_teljes_adatlap():
    _lista()
    _reszletek()
    out = await server.biomed_rare_disease("marfan SYNDROME")
    assert "Marfan syndrome (ORPHA:558)" in out and "A connective tissue disease." in out
    assert "Autosomal dominant" in out and "All ages" in out and "ICD-10: Q87.4" in out and "C1" not in out
    assert out.index("Europe: 1-9") < out.index("United States") and ">1 / 1000" not in out
    assert out.index("Tall stature") < out.index("Myopia")
    assert "Ritka jel" not in out and "Kizart jel" not in out
    assert "© INSERM 1999 (CC BY 4.0), adatverzió: 2026-06-23" in out and "FIGYELEM" in out


@respx.mock
async def test_tobb_talalat_listaz():
    _lista()
    out = await server.biomed_rare_disease("cystic")
    assert "(2)" in out and "ORPHA:586" in out and "ORPHA:1" in out


@pytest.mark.parametrize("q", ["558", "ORPHA:558", "orpha 558"])
@respx.mock
async def test_kod_szerint_lista_nelkul(q):
    lista = _lista()
    _reszletek()
    assert "ORPHA:558" in await server.biomed_rare_disease(q)
    assert not lista.called


@respx.mock
async def test_lista_gyorsitotarazva():
    lista = _lista()
    await server.biomed_rare_disease("zzzz")
    server._http_client = None
    await server.biomed_rare_disease("qqqq")
    assert lista.call_count == 1


@respx.mock
async def test_reszadat_hiba_jelezve():
    _reszletek(epidemiology=400, phenotypes=404)
    out = await server.biomed_rare_disease("558")
    assert "egy részét most nem sikerült" in out and "Autosomal dominant" in out


@respx.mock
async def test_nincs_ilyen_kod():
    for name in ("rd-cross-referencing", "rd-natural_history", "rd-epidemiology", "rd-phenotypes"):
        respx.get(f"{B}/{name}/orphacodes/9").mock(return_value=httpx.Response(404))
    assert await server.biomed_rare_disease("9") == "Nincs ilyen ORPHA-kód: 9."
    assert await server.biomed_rare_disease("09") == "Nincs ilyen ORPHA-kód: 9."


@respx.mock
async def test_lista_hiba():
    respx.get(LIST).mock(return_value=httpx.Response(400))
    assert (await server.biomed_rare_disease("marfan")).startswith("❌ Orphanet")


@pytest.mark.parametrize("q,resz", [("", "Adjon meg"), ("x" * 121, "túl hosszú")])
async def test_hibas_bemenet(q, resz):
    assert resz in await server.biomed_rare_disease(q)
