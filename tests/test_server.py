"""Hálózat nélküli tesztek: a külső API-k hívásait respx mockolja."""
import httpx
import pytest
import respx

import server


@pytest.fixture(autouse=True)
def friss_kliens():
    # Minden teszt új httpx-klienst kap, hogy a respx mock érvényesüljön.
    server._http_client = None
    yield
    server._http_client = None


# ─── _clamp ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ertek,elvart", [
    (5, 5), (0, 1), (-3, 1), (999, 20), (20, 20), ("7", 7), (None, 1), ("abc", 1),
])
def test_clamp(ertek, elvart):
    assert server._clamp(ertek, 1, 20) == elvart


# ─── _err ────────────────────────────────────────────────────────────────────

def test_err_nem_szivarogtat_belso_reszletet():
    uzenet = server._err(RuntimeError("titok: /srv/app/.env és 10.0.0.5"), "ChEMBL")
    assert "titok" not in uzenet and "10.0.0.5" not in uzenet
    assert "ChEMBL" in uzenet


def test_err_http_kodok():
    def hiba(code):
        req = httpx.Request("GET", "https://example.org")
        return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))

    assert "Nem található" in server._err(hiba(404), "S")
    assert "Túl sok kérés" in server._err(hiba(429), "S")
    assert "(500)" in server._err(hiba(500), "S")
    assert "Időtúllépés" in server._err(httpx.ReadTimeout("t"), "S")


# ─── Limit a kimenő kérésekben ───────────────────────────────────────────────

@respx.mock
@pytest.mark.parametrize("limit,elvart", [(0, "1"), (-5, "1"), (500, "20")])
async def test_search_drug_limit_szorítva(limit, elvart):
    route = respx.get(f"{server.CHEMBL_BASE}/molecule/search.json").mock(
        return_value=httpx.Response(200, json={"molecules": []}))
    await server.biomed_search_drug("ibuprofen", limit=limit)
    assert route.calls.last.request.url.params["limit"] == elvart


@respx.mock
async def test_search_drug_talalat_formazas():
    respx.get(f"{server.CHEMBL_BASE}/molecule/search.json").mock(
        return_value=httpx.Response(200, json={"molecules": [{
            "pref_name": "IBUPROFEN", "molecule_chembl_id": "CHEMBL521",
            "molecule_type": "Small molecule", "max_phase": 4,
            "molecule_properties": {"full_mwt": "206.28"}}]}))
    out = await server.biomed_search_drug("ibuprofen")
    assert "IBUPROFEN" in out and "CHEMBL521" in out


@respx.mock
async def test_ismeretlen_hiba_nem_szivarog_az_eszkozben():
    respx.get(f"{server.CHEMBL_BASE}/molecule/search.json").mock(
        side_effect=RuntimeError("belső részlet"))
    out = await server.biomed_search_drug("x")
    assert "belső részlet" not in out and out.startswith("❌")


# ─── OGYÉI-keresés: negatív/nulla limit nem adhat hibás szeletet ─────────────

OGYEI_OLDAL = '<form><input name="csrft" value="tok123"></form>'


def _ogyei_sor(i):
    return (f'<div class="table__line"><div class="cell"><a href="/x?item={i}">Gyogyszer{i}</a></div>'
            '<div class="cell">hatoanyag</div><div class="cell">M01</div>'
            '<div class="cell">Kft</div><div class="cell">Forgalomban</div></div>')


@respx.mock
@pytest.mark.parametrize("limit,db", [(-1, 1), (0, 1), (2, 2), (100, 5)])
async def test_ogyei_limit(limit, db):
    respx.get(f"{server.OGYEI_BASE}/gyogyszeradatbazis/").mock(
        return_value=httpx.Response(200, text=OGYEI_OLDAL))
    respx.get(f"{server.OGYEI_BASE}/index.php").mock(
        return_value=httpx.Response(200, text="".join(_ogyei_sor(i) for i in range(5))))
    out = await server.biomed_ogyei_search("x", limit=limit)
    assert out.count("### Gyogyszer") == db


@respx.mock
async def test_ogyei_csrf_hiany():
    respx.get(f"{server.OGYEI_BASE}/gyogyszeradatbazis/").mock(
        return_value=httpx.Response(200, text="<html></html>"))
    assert "CSRF" in await server.biomed_ogyei_search("x")


# ─── Kezdőoldal ──────────────────────────────────────────────────────────────

def test_landing_nyelvek():
    assert "BioMedMCP" in server._build_landing("hu")
    assert "BioMedMCP" in server._build_landing("en")


# ─── OGYÉI-részletek: item_id szűrése ────────────────────────────────────────

@respx.mock
@pytest.mark.parametrize("rossz", ["", "abc", "19165&action=x", "../admin", "1 2", "1" * 11, "19165/../x"])
async def test_ogyei_details_ervenytelen_item_id(rossz):
    route = respx.route().mock(return_value=httpx.Response(200, text="<html></html>"))
    out = await server.biomed_ogyei_details(rossz)
    assert "Érvénytelen item_id" in out
    assert not route.called  # kérés ki sem megy


@respx.mock
async def test_ogyei_details_ervenyes_item_id():
    route = respx.get(f"{server.OGYEI_BASE}/gyogyszeradatbazis&action=show_details&item=19165").mock(
        return_value=httpx.Response(200, text='<h3 class="gy-content__title">Algoflex</h3>'))
    out = await server.biomed_ogyei_details(" 19165 ")
    assert route.called and "Algoflex" in out


# ─── Újrapróbálkozás ─────────────────────────────────────────────────────────

CHEMBL_URL = f"{server.CHEMBL_BASE}/molecule/search.json"
JO = {"molecules": [{"pref_name": "IBUPROFEN", "molecule_chembl_id": "CHEMBL521"}]}


@pytest.fixture
def nincs_varakozas(monkeypatch):
    varakozasok = []

    async def alvas(masodperc):
        varakozasok.append(masodperc)

    monkeypatch.setattr(server.asyncio, "sleep", alvas)
    return varakozasok


@respx.mock
async def test_ujraprobalkozas_atmeneti_503_utan(nincs_varakozas):
    route = respx.get(CHEMBL_URL).mock(side_effect=[
        httpx.Response(503), httpx.Response(200, json=JO)])
    out = await server.biomed_search_drug("ibuprofen")
    assert "CHEMBL521" in out
    assert route.call_count == 2 and len(nincs_varakozas) == 1


@respx.mock
async def test_ujraprobalkozas_kapcsolati_hiba_utan(nincs_varakozas):
    route = respx.get(CHEMBL_URL).mock(side_effect=[
        httpx.ConnectError("c"), httpx.RemoteProtocolError("p"), httpx.Response(200, json=JO)])
    assert "CHEMBL521" in await server.biomed_search_drug("ibuprofen")
    assert route.call_count == 3


@respx.mock
async def test_ujraprobalkozas_korlatos(nincs_varakozas):
    route = respx.get(CHEMBL_URL).mock(return_value=httpx.Response(503))
    out = await server.biomed_search_drug("ibuprofen")
    assert route.call_count == server.RETRY_ATTEMPTS
    assert "API hiba (503)" in out


@respx.mock
async def test_idotullepes_nem_probalkozik_ujra(nincs_varakozas):
    route = respx.get(CHEMBL_URL).mock(side_effect=httpx.ReadTimeout("t"))
    out = await server.biomed_search_drug("ibuprofen")
    assert route.call_count == 1 and not nincs_varakozas
    assert "Időtúllépés" in out


@respx.mock
async def test_tartos_kapcsolati_hiba_vegul_hibauzenet(nincs_varakozas):
    route = respx.get(CHEMBL_URL).mock(side_effect=httpx.ConnectError("c"))
    out = await server.biomed_search_drug("ibuprofen")
    assert route.call_count == server.RETRY_ATTEMPTS
    assert out.startswith("❌")


@respx.mock
async def test_404_nem_probalkozik_ujra(nincs_varakozas):
    route = respx.get(CHEMBL_URL).mock(return_value=httpx.Response(404))
    out = await server.biomed_search_drug("ibuprofen")
    assert route.call_count == 1 and "Nem található" in out and not nincs_varakozas


@respx.mock
async def test_retry_after_fejlec_tiszteletben(nincs_varakozas):
    respx.get(CHEMBL_URL).mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "3"}), httpx.Response(200, json=JO)])
    await server.biomed_search_drug("ibuprofen")
    assert nincs_varakozas == [3.0]


@respx.mock
async def test_nem_olvaso_kerest_nem_probal_ujra(nincs_varakozas):
    route = respx.post("https://example.org/iras").mock(return_value=httpx.Response(503))
    resp = await server._http().post("https://example.org/iras", json={})
    assert resp.status_code == 503 and route.call_count == 1


# ─── Gyorsítótár ─────────────────────────────────────────────────────────────

@respx.mock
async def test_gyorsitotar_azonos_kereset_egyszer_kuld():
    route = respx.get(CHEMBL_URL).mock(return_value=httpx.Response(200, json=JO))
    await server.biomed_search_drug("ibuprofen")
    await server.biomed_search_drug("ibuprofen")
    assert route.call_count == 1


@respx.mock
async def test_gyorsitotar_kulonbozo_parameter_kulon_bejegyzes():
    route = respx.get(CHEMBL_URL).mock(return_value=httpx.Response(200, json=JO))
    await server.biomed_search_drug("ibuprofen")
    await server.biomed_search_drug("paracetamol")
    assert route.call_count == 2


@respx.mock
async def test_gyorsitotar_lejar(monkeypatch):
    ido = [1000.0]
    monkeypatch.setattr(server, "_now", lambda: ido[0])
    route = respx.get(CHEMBL_URL).mock(return_value=httpx.Response(200, json=JO))
    await server.biomed_search_drug("ibuprofen")
    ido[0] += server.CACHE_TTL + 1
    await server.biomed_search_drug("ibuprofen")
    assert route.call_count == 2


@respx.mock
async def test_hibas_valaszt_nem_tarol(nincs_varakozas):
    route = respx.get(CHEMBL_URL).mock(side_effect=[
        httpx.Response(404), httpx.Response(200, json=JO)])
    await server.biomed_search_drug("ibuprofen")
    assert "CHEMBL521" in await server.biomed_search_drug("ibuprofen")
    assert route.call_count == 2


@respx.mock
async def test_ogyei_nincs_gyorsitotarban():
    oldal = respx.get(f"{server.OGYEI_BASE}/gyogyszeradatbazis/").mock(
        return_value=httpx.Response(200, text=OGYEI_OLDAL))
    respx.get(f"{server.OGYEI_BASE}/index.php").mock(
        return_value=httpx.Response(200, text=_ogyei_sor(1)))
    await server.biomed_ogyei_search("x")
    await server.biomed_ogyei_search("x")
    assert oldal.call_count == 2  # minden keresés friss CSRF-tokent kér


@respx.mock
async def test_graphql_hibavalaszt_nem_tarol():
    route = respx.post(server.OPENTARGETS_GQL).mock(side_effect=[
        httpx.Response(200, json={"errors": [{"message": "boom"}]}),
        httpx.Response(200, json={"data": {"search": {"hits": []}}})])
    kliens = server._http()
    await kliens.post(server.OPENTARGETS_GQL, json={"query": "q"})
    await kliens.post(server.OPENTARGETS_GQL, json={"query": "q"})
    assert route.call_count == 2  # az első (hibás) nem került tárolásra
    await kliens.post(server.OPENTARGETS_GQL, json={"query": "q"})
    assert route.call_count == 2  # a második (jó) már igen


@respx.mock
async def test_gyorsitotar_merete_korlatos(monkeypatch):
    monkeypatch.setattr(server, "CACHE_MAX", 3)
    respx.get(CHEMBL_URL).mock(return_value=httpx.Response(200, json=JO))
    for i in range(10):
        await server.biomed_search_drug(f"gyogyszer{i}")
    assert len(server._http()._cache) == 3
