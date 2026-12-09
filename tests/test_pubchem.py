"""biomed_pubchem: PubChem kémiai adatok és GHS-besorolás (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

B = server.PUBCHEM_BASE
CIDS = f"{B}/pug/compound/name/ibuprofen/cids/JSON"
PROPS = f"{B}/pug/compound/cid/3672/property/{server.PUBCHEM_PROPS}/JSON"
SYNS = f"{B}/pug/compound/cid/3672/synonyms/JSON"
VIEW = f"{B}/pug_view/data/compound/3672/JSON"


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _props():
    return {"PropertyTable": {"Properties": [{
        "CID": 3672, "Title": "Ibuprofen", "MolecularFormula": "C13H18O2", "MolecularWeight": "206.28",
        "IUPACName": "2-[4-(2-methylpropyl)phenyl]propanoic acid", "InChIKey": "HEFNNWSXXWATRW-UHFFFAOYSA-N",
        "XLogP": 3.5, "TPSA": 37.3, "HBondDonorCount": 1, "HBondAcceptorCount": 2}]}}


def _syns(*names):
    return {"InformationList": {"Information": [{"CID": 3672, "Synonym": list(names)}]}}


def _info(name, *strings):
    return {"Name": name, "Value": {"StringWithMarkup": [{"String": s} for s in strings]}}


def _view(*infos):
    return {"Record": {"Section": [{"TOCHeading": "Safety and Hazards", "Section": [
        {"TOCHeading": "Hazards Identification", "Section": [
            {"TOCHeading": "GHS Classification", "Information": list(infos)}]}]}]}}


GHS = _view(
    _info("Signal", "Warning"),
    _info("GHS Hazard Statements", "H302 (100%): Harmful if swallowed [Warning Acute toxicity, oral]",
          "H319 (72%): Causes serious eye irritation"),
    _info("Signal", "Danger"),
    _info("GHS Hazard Statements", "H360: May damage fertility or the unborn child"),
)


def _mock(view=None, view_status=200, props=None, syns=None):
    respx.get(CIDS).mock(return_value=httpx.Response(200, json={"IdentifierList": {"CID": [3672, 99]}}))
    respx.get(PROPS).mock(return_value=httpx.Response(200, json=props or _props()))
    respx.get(SYNS).mock(return_value=httpx.Response(200, json=syns or _syns("ibuprofen", "Advil", "Brufen")))
    respx.get(VIEW).mock(return_value=httpx.Response(view_status, json=view if view is not None else GHS))


@respx.mock
async def test_teljes_kimenet():
    _mock()
    out = await server.biomed_pubchem("ibuprofen")
    assert "PubChem: Ibuprofen (CID 3672)" in out
    assert "C13H18O2" in out and "206.28 g/mol" in out and "HEFNNWSXXWATRW-UHFFFAOYSA-N" in out
    assert "2-[4-(2-methylpropyl)phenyl]propanoic acid" in out
    assert "XLogP (zsíroldékonyság): 3.5" in out and "H-donor: 1" in out
    assert "Advil" in out and "Brufen" in out
    assert "H302 (100%)" in out and "**Jelzőszó**: Warning" in out
    assert "https://pubchem.ncbi.nlm.nih.gov/compound/3672" in out
    assert "nem a gyógyszer terápiás dózisban vett biztonsága" in out and "FIGYELEM" in out


@respx.mock
async def test_csak_az_elso_osszesitett_ghs_blokk():
    _mock()
    out = await server.biomed_pubchem("ibuprofen")
    assert "Danger" not in out and "H360" not in out


@respx.mock
async def test_nincs_ghs_adat():
    _mock(view_status=404)
    out = await server.biomed_pubchem("ibuprofen")
    assert "Nincs GHS-besorolás" in out and "C13H18O2" in out


@respx.mock
async def test_ghs_hiba_nem_dobja_el_a_tobbit():
    _mock(view_status=400)
    out = await server.biomed_pubchem("ibuprofen")
    assert "GHS-besorolást most nem sikerült lekérni" in out and "C13H18O2" in out


@respx.mock
async def test_nincs_talalat():
    respx.get(f"{B}/pug/compound/name/zzzz/cids/JSON").mock(
        return_value=httpx.Response(404, json={"Fault": {"Code": "PUGREST.NotFound"}}))
    assert "Nem található a(z) 'zzzz' a PubChem-ben." == await server.biomed_pubchem("zzzz")


@respx.mock
async def test_ures_cid_lista():
    respx.get(CIDS).mock(return_value=httpx.Response(200, json={"IdentifierList": {"CID": []}}))
    assert "Nem található" in await server.biomed_pubchem("ibuprofen")


@respx.mock
async def test_null_mezok_nem_dobnak():
    _mock(props={"PropertyTable": None}, syns={"InformationList": None}, view={"Record": None})
    out = await server.biomed_pubchem("ibuprofen")
    assert "CID 3672" in out and "Nincs GHS-besorolás" in out


@respx.mock
async def test_nev_url_kodolva():
    route = respx.get(f"{B}/pug/compound/name/a%2Fb%20c/cids/JSON").mock(return_value=httpx.Response(404))
    await server.biomed_pubchem("a/b c")
    assert route.called


@pytest.mark.parametrize("bemenet", ["", "   ", None])
async def test_ures_bemenet(bemenet):
    assert "Adjon meg" in await server.biomed_pubchem(bemenet)


async def test_tul_hosszu_nev():
    assert "túl hosszú" in await server.biomed_pubchem("x" * 101)


@respx.mock
async def test_szerver_hiba_kozerthetoen():
    respx.get(CIDS).mock(return_value=httpx.Response(400))
    out = await server.biomed_pubchem("ibuprofen")
    assert out.startswith("❌ PubChem")


def test_szinonima_szuro():
    d = _syns("58560-75-1", "RefChem:6648", "ibuprofen", "IBUPROFEN", "CHEMBL521", "Advil", "x" * 41, "Brufen")
    assert server._pubchem_synonyms(d) == ["ibuprofen", "Advil", "Brufen"]


def test_szinonima_max():
    d = _syns(*[f"Nev{chr(97 + i)}" for i in range(20)])
    assert len(server._pubchem_synonyms(d)) == server.PUBCHEM_MAX_SYNONYMS


def test_pubchem_gyorsitotar_elotag():
    assert server.PUBCHEM_BASE in server._CACHEABLE_PREFIXES


# ── cím: a keresett név a racém alak helyett ────────────────────────────────────

def _racem_props():
    p = _props()
    p["PropertyTable"]["Properties"][0]["Title"] = "Ibuprofen, (+-)-"
    return p


@respx.mock
async def test_racem_cim_helyett_a_keresett_nev():
    _mock(props=_racem_props(), syns=_syns("IBUPROFEN, (+-)-", "ibuprofen", "Advil"))
    out = await server.biomed_pubchem("ibuprofen")
    assert "PubChem: Ibuprofen (CID 3672)" in out
    assert "(+-)" not in out


@pytest.mark.parametrize("keresett,cim,elvart", [
    ("advil", "Ibuprofen, (+-)-", "Advil – Ibuprofen"),
    ("paracetamol", "Acetaminophen", "Paracetamol – Acetaminophen"),
    ("ismeretlen", "Ibuprofen, (+-)-", "Ibuprofen"),
    ("ismeretlen", None, "ismeretlen"),
])
def test_pubchem_cim(keresett, cim, elvart):
    d = _syns("Advil", "Paracetamol", "ibuprofen")
    assert server._pubchem_title(keresett, cim, d) == elvart


def test_pubchem_cim_szinonimak_nelkul():
    assert server._pubchem_title("ibuprofen", "Ibuprofen, (+-)-", None) == "Ibuprofen"
