"""biomed_drug_label: openFDA gyógyszer-címke (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

URL = f"{server.OPENFDA_BASE}/drug/label.json"


def _cimke(**mezok):
    alap = {
        "set_id": "abc-123", "effective_time": "20261028",
        "openfda": {"brand_name": ["Jantoven"], "generic_name": ["WARFARIN SODIUM"],
                    "manufacturer_name": ["Upsher-Smith"]},
        "boxed_warning": ["WARNING: BLEEDING RISK Warfarin can cause major bleeding."],
        "indications_and_usage": ["1 INDICATIONS AND USAGE Warfarin is indicated for thrombosis."],
        "contraindications": ["4 CONTRAINDICATIONS Pregnancy."],
        "drug_interactions": ["7 DRUG INTERACTIONS Concomitant use of drugs that increase bleeding risk. " + "x " * 800],
        "warnings_and_cautions": ["5 WARNINGS AND PRECAUTIONS Tissue necrosis."],
    }
    alap.update(mezok)
    return alap


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


@respx.mock
async def test_kivonat_alapertelmezett():
    respx.get(URL).mock(return_value=httpx.Response(200, json={"results": [_cimke()]}))
    out = await server.biomed_drug_label("warfarin")
    for cim in ("Kiemelt figyelmeztetés", "Javallat", "Ellenjavallat", "kölcsönhatások"):
        assert cim in out
    assert "Concomitant use" in out and "DRUG INTERACTIONS" not in out  # a szakaszcím levágva
    assert "Tissue necrosis" not in out  # a figyelmeztetés nincs a kivonatban
    assert "Jantoven" in out and "2026-10-28" in out and "Upsher-Smith" in out
    assert "dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid=abc-123" in out
    assert "FIGYELEM" in out


@respx.mock
async def test_kivonat_hossza_korlatos():
    respx.get(URL).mock(return_value=httpx.Response(200, json={"results": [_cimke()]}))
    out = await server.biomed_drug_label("warfarin")
    assert out.count("x ") < 400  # a hosszú kölcsönhatás-szöveg rövidítve
    assert "…" in out


@respx.mock
async def test_teljes_szakasz_hosszabb():
    respx.get(URL).mock(return_value=httpx.Response(200, json={"results": [_cimke()]}))
    out = await server.biomed_drug_label("warfarin", section="interactions")
    assert out.count("x ") > 400 and "Javallat" not in out


@respx.mock
@pytest.mark.parametrize("szakasz", ["INTERACTIONS", " warnings "])
async def test_szakasz_kis_nagybetu_es_szokoz(szakasz):
    respx.get(URL).mock(return_value=httpx.Response(200, json={"results": [_cimke()]}))
    assert "###" in await server.biomed_drug_label("warfarin", section=szakasz)


@respx.mock
async def test_warnings_regi_mezonevvel():
    c = _cimke(warnings=["WARNINGS Old format text."])
    del c["warnings_and_cautions"]
    respx.get(URL).mock(return_value=httpx.Response(200, json={"results": [c]}))
    assert "Old format text" in await server.biomed_drug_label("x", section="warnings")


@respx.mock
async def test_ismeretlen_szakasz_nem_kuld_keresest():
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"results": []}))
    out = await server.biomed_drug_label("warfarin", section="bogus")
    assert "ismeretlen szakasz" in out and not route.called


@respx.mock
@pytest.mark.parametrize("ures", ["", "  ", '""'])
async def test_ures_nev(ures):
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"results": []}))
    out = await server.biomed_drug_label(ures)
    assert "Adjon meg" in out and not route.called


@respx.mock
async def test_404_nincs_talalat():
    respx.get(URL).mock(return_value=httpx.Response(404, json={"error": {"code": "NOT_FOUND"}}))
    assert "Nincs FDA-címke" in await server.biomed_drug_label("zzzz")


@respx.mock
async def test_legfrissebb_cimke_amiben_van_a_szakasz():
    ures = _cimke(set_id="ures")
    ures.pop("drug_interactions")
    jo = _cimke(set_id="jo")
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"results": [ures, jo]}))
    out = await server.biomed_drug_label("warfarin", section="interactions")
    assert "setid=jo" in out
    assert route.calls.last.request.url.params["sort"] == "effective_time:desc"


@respx.mock
async def test_nincs_ilyen_szakasz_a_cimkeben():
    c = _cimke()
    c.pop("boxed_warning")
    respx.get(URL).mock(return_value=httpx.Response(200, json={"results": [c]}))
    assert "nincs ilyen szakasz" in await server.biomed_drug_label("x", section="boxed_warning")


@respx.mock
async def test_idezojel_nem_modosithatja_a_keresest():
    route = respx.get(URL).mock(return_value=httpx.Response(404))
    await server.biomed_drug_label('a" OR "b')
    kereses = route.calls.last.request.url.params["search"]
    assert kereses.count('"') == 4  # csak a két saját idézett kifejezés


@respx.mock
async def test_hiba_nem_szivarog():
    respx.get(URL).mock(side_effect=RuntimeError("belső részlet"))
    out = await server.biomed_drug_label("warfarin")
    assert out.startswith("❌") and "belső részlet" not in out


def test_label_text_segedek():
    assert server._label_text({"x": ["7 DRUG INTERACTIONS Body  text\n here"]}, ("x",)) == "Body text here"
    assert server._label_text({"x": ["WARNING: BLEEDING"]}, ("x",)) == "WARNING: BLEEDING"
    assert server._label_text({}, ("x",)) == ""
    assert server._shorten("a b c d", 4) == "a b …"
    assert server._label_date("20261028") == "2026-10-28" and server._label_date(None) == "N/A"
