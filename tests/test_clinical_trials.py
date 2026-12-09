"""biomed_clinical_trials: ClinicalTrials.gov v2 (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

URL = f"{server.CTGOV_BASE}/studies"


def _vizsgalat(nct="NCT01", **felulir):
    p = {
        "identificationModule": {"nctId": nct, "briefTitle": "Teszt vizsgálat"},
        "statusModule": {"overallStatus": "RECRUITING", "startDateStruct": {"date": "2026-08"},
                         "primaryCompletionDateStruct": {"date": "2028-08"}},
        "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Gyógyszergyár"}},
        "descriptionModule": {"briefSummary": "Rövid   leírás.\nMásodik sor. " + "szó " * 200},
        "conditionsModule": {"conditions": ["Diabetes Mellitus, Type 2"]},
        "designModule": {"studyType": "INTERVENTIONAL", "phases": ["PHASE3"],
                         "enrollmentInfo": {"count": 1060}},
        "armsInterventionsModule": {"interventions": [{"name": "Metformin"}, {"name": "Placebo"}]},
        "eligibilityModule": {"sex": "ALL", "minimumAge": "18 Years"},
        "contactsLocationsModule": {"locations": [
            {"facility": "Budapest Klinika", "city": "Budapest", "country": "Hungary"},
            {"facility": "Debreceni Központ", "city": "Debrecen", "country": "Hungary"},
            {"facility": "Mayo", "city": "Rochester", "country": "United States"}]},
    }
    p.update(felulir)
    return {"protocolSection": p}


def _valasz(*vizsgalatok, total=None):
    return httpx.Response(200, json={"totalCount": total or len(vizsgalatok), "studies": list(vizsgalatok)})


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


@respx.mock
async def test_teljes_kimenet():
    respx.get(URL).mock(return_value=_valasz(_vizsgalat(), total=19))
    out = await server.biomed_clinical_trials(condition="type 2 diabetes", country="Hungary")
    assert "19 találat" in out and "Teszt vizsgálat" in out
    assert "https://clinicaltrials.gov/study/NCT01" in out
    assert "Toborzás folyik" in out and "III. fázis" in out and "1 060 résztvevő" in out
    assert "Metformin, Placebo" in out and "Gyógyszergyár" in out
    assert "2026-08 → 2028-08" in out and "min. 18 év" in out
    assert "Budapest Klinika (Budapest)" in out and "Debreceni Központ" in out
    assert "Mayo" not in out  # csak a kért országbeli helyszínek
    assert "nem ajánlás" in out and "FIGYELEM" in out


@respx.mock
async def test_kerest_parameterei():
    route = respx.get(URL).mock(return_value=_valasz())
    await server.biomed_clinical_trials(condition="asthma", intervention="albuterol", country="Hungary",
                                        status="active", limit=999)
    q = route.calls.last.request.url.params
    assert q["query.cond"] == "asthma" and q["query.intr"] == "albuterol" and q["query.locn"] == "Hungary"
    assert q["pageSize"] == "10"  # a limit szorítva
    assert "ENROLLING_BY_INVITATION" in q["filter.overallStatus"]


@respx.mock
async def test_status_all_nem_kuld_szurot():
    route = respx.get(URL).mock(return_value=_valasz())
    await server.biomed_clinical_trials(condition="asthma", status="ALL")
    assert "filter.overallStatus" not in route.calls.last.request.url.params


@respx.mock
async def test_alapertelmezett_toborzas():
    route = respx.get(URL).mock(return_value=_valasz())
    await server.biomed_clinical_trials(condition="asthma")
    assert route.calls.last.request.url.params["filter.overallStatus"] == "RECRUITING|NOT_YET_RECRUITING"


@respx.mock
@pytest.mark.parametrize("kwargs", [{}, {"condition": "  "}, {"country": "Hungary"}])
async def test_kell_betegseg_vagy_gyogyszer(kwargs):
    route = respx.get(URL).mock(return_value=_valasz())
    out = await server.biomed_clinical_trials(**kwargs)
    assert "Adjon meg betegséget" in out and not route.called


@respx.mock
async def test_ismeretlen_statusz():
    route = respx.get(URL).mock(return_value=_valasz())
    out = await server.biomed_clinical_trials(condition="x", status="bogus")
    assert "ismeretlen státusz" in out and not route.called


@respx.mock
async def test_nincs_talalat():
    respx.get(URL).mock(return_value=_valasz())
    out = await server.biomed_clinical_trials(condition="zzz", country="Hungary")
    assert "Nincs találat" in out and "Hungary" in out


@respx.mock
async def test_helyszinek_levagva_es_szamolva():
    helyek = [{"facility": f"K{i}", "city": f"V{i}", "country": "Hungary"} for i in range(8)]
    respx.get(URL).mock(return_value=_valasz(_vizsgalat(
        contactsLocationsModule={"locations": helyek})))
    out = await server.biomed_clinical_trials(condition="x", country="Hungary")
    assert "K4 (V4)" in out and "K5 (V5)" not in out and "+3 további" in out


@respx.mock
async def test_helyszin_nincs_a_kivonatban():
    respx.get(URL).mock(return_value=_valasz(_vizsgalat(
        contactsLocationsModule={"locations": [{"facility": "Mayo", "city": "R", "country": "United States"}]})))
    out = await server.biomed_clinical_trials(condition="x", country="Hungary")
    assert "nem szerepelnek a kivonatban" in out and "1 helyszín összesen" in out


@respx.mock
async def test_hianyos_mezok_nem_okoznak_hibat():
    respx.get(URL).mock(return_value=_valasz({"protocolSection": {"identificationModule": {"nctId": "NCT9"}}},
                                             {}))
    out = await server.biomed_clinical_trials(condition="x")
    assert "NCT9" in out and "FIGYELEM" in out


@respx.mock
async def test_null_mezok():
    respx.get(URL).mock(return_value=_valasz({"protocolSection": {
        "identificationModule": {"nctId": "NCT8", "briefTitle": None},
        "conditionsModule": None, "designModule": {"phases": None, "enrollmentInfo": None},
        "armsInterventionsModule": {"interventions": None}, "contactsLocationsModule": None,
        "eligibilityModule": None, "descriptionModule": {"briefSummary": None}}}))
    assert "NCT8" in await server.biomed_clinical_trials(condition="x")


@respx.mock
async def test_osszefoglalo_rovidítve():
    respx.get(URL).mock(return_value=_valasz(_vizsgalat()))
    out = await server.biomed_clinical_trials(condition="x")
    kivonat = next(l for l in out.split("\n") if l.startswith("> "))
    assert len(kivonat) < 400 and kivonat.endswith("…") and "\n" not in kivonat


@respx.mock
async def test_hibak_nem_szivarognak():
    respx.get(URL).mock(return_value=httpx.Response(400, text="Invalid value in parameter"))
    assert "API hiba (400)" in await server.biomed_clinical_trials(condition="x")
    respx.get(URL).mock(side_effect=RuntimeError("belső részlet"))
    out = await server.biomed_clinical_trials(condition="x")
    assert out.startswith("❌") and "belső részlet" not in out


def test_ct_sites():
    helyek = [{"country": "Hungary", "city": "Budapest", "facility": "A"},
              {"country": "France", "city": "Paris", "facility": "B"}]
    assert server._ct_sites(helyek, "budapest") == ([helyek[0]], 2)
    assert server._ct_sites(helyek, "") == (helyek, 2)


@pytest.mark.parametrize("ertek,elvart", [("18 Years", "18 év"), ("6 Months", "6 hónap"), ("1 Year", "1 év"),
                                          ("2 Weeks", "2 hét"), ("N/A", "N/A"), (None, "")])
def test_ct_age(ertek, elvart):
    assert server._ct_age(ertek) == elvart


@respx.mock
async def test_max_eletkor():
    p = _vizsgalat(eligibilityModule={"sex": "FEMALE", "minimumAge": "18 Years", "maximumAge": "75 Years"})
    respx.get(URL).mock(return_value=_valasz(p))
    out = await server.biomed_clinical_trials(condition="x")
    assert "min. 18 év, max. 75 év, csak nők" in out
