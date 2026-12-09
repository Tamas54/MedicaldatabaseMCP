"""UniProt: gén-/fehérjenév keresésre megy; OGYÉI item_id kinyerése; részleges hiba jelzése."""
import httpx
import pytest
import respx

import server


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


ENTRY = {"primaryAccession": "P38398", "proteinDescription": {
    "recommendedName": {"fullName": {"value": "Breast cancer type 1"}}}}


@respx.mock
@pytest.mark.parametrize("nev", ["BRCA1", "insulin", "insulin receptor", "TP53"])
async def test_nev_keresesre_megy_nem_accessionkent(nev):
    kereses = respx.get(f"{server.UNIPROT_BASE}/uniprotkb/search").mock(
        return_value=httpx.Response(200, json={"results": [ENTRY]}))
    kozvetlen = respx.get(url__regex=rf"{server.UNIPROT_BASE}/uniprotkb/[^/]+\.json").mock(
        return_value=httpx.Response(400))
    out = await server.biomed_protein_info(nev)
    assert kereses.called and not kozvetlen.called and "Breast cancer" in out


@respx.mock
@pytest.mark.parametrize("azonosito,elvart", [("P00520", "P00520"), ("p00520", "P00520"),
                                              ("Q5VSL9", "Q5VSL9"), ("INSR_HUMAN", "INSR_HUMAN")])
async def test_accession_kozvetlenul(azonosito, elvart):
    route = respx.get(f"{server.UNIPROT_BASE}/uniprotkb/{elvart}.json").mock(
        return_value=httpx.Response(200, json=ENTRY))
    out = await server.biomed_protein_info(azonosito)
    assert route.called and "Breast cancer" in out


@respx.mock
async def test_ures_lekerdezes_nem_omlik_ossze():
    respx.get(f"{server.UNIPROT_BASE}/uniprotkb/search").mock(
        return_value=httpx.Response(200, json={"results": []}))
    assert "Nincs találat" in await server.biomed_protein_info("  ")


def _sor(href):
    return (f'<div class="table__line"><div class="cell"><a href="{href}">Gy</a></div>'
            '<div class="cell">h</div><div class="cell">M01</div>'
            '<div class="cell">K</div><div class="cell">F</div></div>')


@respx.mock
@pytest.mark.parametrize("href,elvart", [("/x?item=19165", "19165"), ("/x?item=19165&lang=hu", "19165"),
                                         ("/x?a=1&item=7#r", "7")])
async def test_ogyei_item_id_kinyerese(href, elvart):
    respx.get(f"{server.OGYEI_BASE}/gyogyszeradatbazis/").mock(
        return_value=httpx.Response(200, text='<input name="csrft" value="t">'))
    respx.get(f"{server.OGYEI_BASE}/index.php").mock(return_value=httpx.Response(200, text=_sor(href)))
    out = await server.biomed_ogyei_search("x")
    assert f"`item_id: {elvart}`" in out and f"item={elvart})" in out


@respx.mock
async def test_alternativak_reszleges_hiba_jelzese():
    respx.get(f"{server.CHEMBL_BASE}/molecule/search.json").mock(return_value=httpx.Response(
        200, json={"molecules": [{"pref_name": "X", "molecule_chembl_id": "C1"}]}))
    respx.get(f"{server.CHEMBL_BASE}/mechanism.json", params={"molecule_chembl_id": "C1", "limit": 5}).mock(
        return_value=httpx.Response(200, json={"mechanisms": [{"target_chembl_id": "T1"}]}))
    respx.get(f"{server.CHEMBL_BASE}/mechanism.json", params={"target_chembl_id": "T1", "limit": 20}).mock(
        return_value=httpx.Response(400))  # nem újrapróbált hiba
    out = await server.biomed_find_alternatives("x")
    assert "lekérdezése nem sikerült" in out
