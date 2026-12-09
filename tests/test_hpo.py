"""biomed_symptom_search: HPO tünet → betegség keresés (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

SEARCH = f"{server.HPO_BASE}/hp/search"
ANNOT = f"{server.HPO_BASE}/network/annotation"

TERMS = {"fever": ("HP:0001945", "Fever"), "joint pain": ("HP:0002829", "Arthralgia"),
         "rash": ("HP:0000988", "Skin rash")}
DISEASES = {
    "HP:0001945": [{"id": "ORPHA:1", "name": "Alfa-kór"}, {"id": "OMIM:246400", "name": "Béta-szindróma"},
                   {"id": "MONDO:5", "name": "Gamma"}],
    "HP:0002829": [{"id": "ORPHA:1", "name": "Alfa-kór"}, {"id": "MONDO:5", "name": "Gamma"}],
    "HP:0000988": [{"id": "ORPHA:1", "name": "Alfa-kór"}],
}


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _mock():
    def kereses(request):
        q = request.url.params["q"]
        if q in TERMS:
            i, n = TERMS[q]
            return httpx.Response(200, json={"terms": [{"id": i, "name": n}], "totalCount": 1})
        return httpx.Response(200, json={"terms": [], "totalCount": 0})

    respx.get(SEARCH).mock(side_effect=kereses)
    for tid, items in DISEASES.items():
        respx.get(f"{ANNOT}/{tid}").mock(return_value=httpx.Response(200, json={"diseases": items}))


@respx.mock
async def test_tobb_tunet_rangsorolas():
    _mock()
    out = await server.biomed_symptom_search("fever, joint pain, rash")
    # Alfa-kór mindhárom tünetre illik, ezért az első; Gamma kettőre; Béta egyre
    assert out.index("Alfa-kór") < out.index("Gamma") < out.index("Béta-szindróma")
    assert "illeszkedik: 3/3" in out and "illeszkedik: 2/3" in out and "illeszkedik: 1/3" in out
    assert "orpha.net/en/disease/detail/1" in out and "omim.org/entry/246400" in out
    assert "nem diagnózis" in out and "FIGYELEM" in out


@respx.mock
async def test_egy_tunet_nincs_rangsor():
    _mock()
    out = await server.biomed_symptom_search("fever")
    assert "Egyetlen tünetnél nincs rangsor" in out and "illeszkedik" not in out


@respx.mock
async def test_nem_felismert_tunet_jelezve_es_a_tobbi_dolgozik():
    _mock()
    out = await server.biomed_symptom_search("fever, xyzzy")
    assert "Nem felismert" in out and "xyzzy" in out and "Alfa-kór" in out


@respx.mock
async def test_semmit_nem_ismer_fel():
    _mock()
    out = await server.biomed_symptom_search("xyzzy")
    assert "Nem találtam HPO-fogalmat" in out


@respx.mock
@pytest.mark.parametrize("ures", ["", "  ", ",;,"])
async def test_ures_bemenet(ures):
    route = respx.route().mock(return_value=httpx.Response(200, json={}))
    out = await server.biomed_symptom_search(ures)
    assert "legalább egy tünetet" in out and not route.called


@respx.mock
async def test_limit_szorites_es_duplikatum():
    _mock()
    out = await server.biomed_symptom_search("fever, FEVER, joint pain", limit=1)
    assert out.count("**Alfa-kór**") + out.count("**Gamma**") + out.count("**Béta-szindróma**") == 1
    assert "2/2" in out  # a duplikált tünetet nem számolja kétszer


@respx.mock
async def test_legfeljebb_ot_tunet():
    route = respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"terms": []}))
    await server.biomed_symptom_search("a, b, c, d, e, f, g")
    # csak az első öt tünetre keres (egyezés híján az egyes/többes számú alakkal is: 'a' és 'as')
    keresett = {c.request.url.params["q"] for c in route.calls}
    assert {q[:-1] if len(q) > 1 and q.endswith("s") else q for q in keresett} == set("abcde")


@respx.mock
async def test_nincs_annotacio():
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"terms": [{"id": "HP:1", "name": "T"}]}))
    respx.get(f"{ANNOT}/HP:1").mock(return_value=httpx.Response(200, json={"diseases": None}))
    assert "sem tartozik betegség-annotáció" in await server.biomed_symptom_search("t")


@respx.mock
async def test_hibas_valasz_nem_szivarog():
    respx.get(SEARCH).mock(return_value=httpx.Response(500))
    out = await server.biomed_symptom_search("fever")
    assert out.startswith("❌ HPO")


@respx.mock
async def test_annotacio_hiba():
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"terms": [{"id": "HP:1", "name": "T"}]}))
    respx.get(f"{ANNOT}/HP:1").mock(side_effect=RuntimeError("belső részlet"))
    out = await server.biomed_symptom_search("t")
    assert out.startswith("❌ HPO") and "belső részlet" not in out


def test_hpo_link():
    assert "orpha.net" in server._hpo_link("ORPHA:764")
    assert "omim.org" in server._hpo_link("OMIM:246400")
    assert server._hpo_link("MONDO:19168") == "" and server._hpo_link("ORPHA:abc") == ""


@respx.mock
async def test_pontos_nev_es_tobbes_szam_nyer_az_elso_talalat_ellen():
    """Élesben: a 'seizure' első találata a lázas görcs, a sima 'Seizure' csak a 'seizures' keresésben van."""
    def kereses(request):
        q = request.url.params["q"]
        if q == "seizure":
            return httpx.Response(200, json={"terms": [{"id": "HP:0032894", "name": "Seizure precipitated by febrile infection"}]})
        if q == "seizures":
            return httpx.Response(200, json={"terms": [{"id": "HP:0002199", "name": "Hypocalcemic seizures"},
                                                       {"id": "HP:0001250", "name": "Seizure", "synonyms": ["Seizures"]}]})
        return httpx.Response(200, json={"terms": []})
    respx.get(SEARCH).mock(side_effect=kereses)
    respx.get(f"{ANNOT}/HP:0001250").mock(return_value=httpx.Response(200, json={"diseases": [{"id": "ORPHA:9", "name": "Epi"}]}))
    out = await server.biomed_symptom_search("seizure")
    assert "`HP:0001250`" in out and "HP:0032894" not in out


@respx.mock
async def test_szinonima_egyezes_nyer():
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"terms": [
        {"id": "HP:0000001", "name": "Arthralgia/arthritis"},
        {"id": "HP:0002829", "name": "Arthralgia", "synonyms": ["Joint pain"]}]}))
    respx.get(f"{ANNOT}/HP:0002829").mock(return_value=httpx.Response(200, json={"diseases": []}))
    out = await server.biomed_symptom_search("joint pain")
    assert "`HP:0002829`" in out
