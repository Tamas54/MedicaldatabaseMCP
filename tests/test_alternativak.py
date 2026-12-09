"""biomed_find_alternatives: azonos célpontú, engedélyezett gyógyszerek (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

SEARCH = f"{server.CHEMBL_BASE}/molecule/search.json"
MECH = f"{server.CHEMBL_BASE}/mechanism.json"
MOL = f"{server.CHEMBL_BASE}/molecule.json"


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _mech(mid, moa="COX inhibitor", action="INHIBITOR", target="T1"):
    return {"molecule_chembl_id": mid, "target_chembl_id": target, "mechanism_of_action": moa, "action_type": action}


def _mol(mid, name, phase):
    return {"molecule_chembl_id": mid, "pref_name": name, "max_phase": phase}


def _mock_alap(alts, molekulak, molekula_valasz=None):
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"molecules": [
        {"molecule_chembl_id": "C0", "pref_name": "IBUPROFEN", "atc_classifications": ["M01AE01"]}]}))
    respx.get(MECH, params={"molecule_chembl_id": "C0", "limit": 5}).mock(
        return_value=httpx.Response(200, json={"mechanisms": [_mech("C0")]}))
    respx.get(MECH, params={"target_chembl_id": "T1", "limit": server.ALT_MECH_LIMIT}).mock(
        return_value=httpx.Response(200, json={"mechanisms": [_mech("C0")] + alts}))
    respx.get(MOL).mock(return_value=molekula_valasz or httpx.Response(200, json={"molecules": molekulak}))


@respx.mock
async def test_csak_engedelyezett_gyogyszerek_nevvel():
    _mock_alap([_mech("C1"), _mech("C2"), _mech("C3")],
               [_mol("C1", "NAPROXEN", "4.0"), _mol("C2", "KUTATASI-123", "2.0"), _mol("C3", "ASPIRIN", 4)])
    out = await server.biomed_find_alternatives("ibuprofen")
    assert "**NAPROXEN** (`C1`)" in out and "**ASPIRIN** (`C3`)" in out
    assert "KUTATASI-123" not in out and "C2" not in out
    assert "1 további, még nem engedélyezett (kutatási) vegyület kimaradt" in out
    assert "Azonos célpontú engedélyezett gyógyszerek (2)" in out
    assert "C0`)" in out  # az eredeti gyógyszer a fejlécben, de nem a listában
    assert out.count("**IBUPROFEN**") == 0


@respx.mock
async def test_nem_helyettesito_figyelmeztetes_es_hivatkozasok():
    _mock_alap([_mech("C1")], [_mol("C1", "NAPROXEN", "4.0")])
    out = await server.biomed_find_alternatives("ibuprofen")
    assert "nem azonos hatóanyag" in out and "nem helyettesítő- vagy generikus-lista" in out
    for tool in ("biomed_rxnorm", "biomed_ema_medicines", "biomed_ogyei_search"):
        assert tool in out
    assert "gyógyszercsere csak orvosi vagy gyógyszerészi döntés" in out and "FIGYELEM" in out
    assert "Generikus alternatívák" not in out


def test_docstring_nem_igeri_generikust():
    doc = server.biomed_find_alternatives.__doc__
    assert "NEM jelent azonos hatóanyagot" in doc and "nem helyettesítő" in doc
    assert not doc.lstrip().startswith("Generikus")


@respx.mock
async def test_nincs_engedelyezett():
    _mock_alap([_mech("C1")], [_mol("C1", "KUTATASI", "1.0")])
    out = await server.biomed_find_alternatives("ibuprofen")
    assert "Nem találtam azonos célpontú engedélyezett gyógyszert" in out and "KUTATASI" not in out


@respx.mock
async def test_molekula_adat_hiba_szuretlen_lista_jelzessel():
    _mock_alap([_mech("C1"), _mech("C2")], [], molekula_valasz=httpx.Response(400))
    out = await server.biomed_find_alternatives("ibuprofen")
    assert "nem sikerült lekérni, ezért a lista szűretlen" in out and "`C1`" in out and "`C2`" in out


@respx.mock
async def test_listaszam_korlatos():
    alts = [_mech(f"C{i}") for i in range(1, 31)]
    _mock_alap(alts, [_mol(f"C{i}", f"GYOGYSZER{i}", "4.0") for i in range(1, 31)])
    out = await server.biomed_find_alternatives("ibuprofen")
    assert out.count("- **GYOGYSZER") == server.ALT_MAX_SHOWN and "… és még 15" in out


@respx.mock
async def test_duplikalt_molekula_egyszer():
    _mock_alap([_mech("C1"), _mech("C1")], [_mol("C1", "NAPROXEN", "4.0")])
    out = await server.biomed_find_alternatives("ibuprofen")
    assert out.count("**NAPROXEN**") == 1


@respx.mock
async def test_molekula_keres_egy_hivasban_az_osszes_azonositoval():
    _mock_alap([_mech("C1"), _mech("C2")], [_mol("C1", "A", "4.0"), _mol("C2", "B", "4.0")])
    await server.biomed_find_alternatives("ibuprofen")
    hivasok = [c for c in respx.calls if str(c.request.url).startswith(MOL)]
    assert len(hivasok) == 1
    assert hivasok[0].request.url.params["molecule_chembl_id__in"] == "C1,C2"


@pytest.mark.parametrize("ertek,elvart", [("4.0", 4.0), (4, 4.0), (None, -1.0), ("n/a", -1.0), (0.5, 0.5)])
def test_max_phase(ertek, elvart):
    assert server._max_phase({"max_phase": ertek}) == elvart
