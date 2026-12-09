"""biomed_ema_medicines: EMA gyógyszerlista (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server


def _rec(name, substance="", status="Authorised", category="Human", **extra):
    r = {"category": category, "name_of_medicine": name, "ema_product_number": "EMEA/H/C/1",
         "medicine_status": status, "active_substance": substance,
         "international_non_proprietary_name_common_name": substance, "atc_code_human": "L04AC05",
         "therapeutic_area_mesh": "Psoriasis;Crohn Disease", "pharmacotherapeutic_group_human": "Immunosuppressants",
         "marketing_authorisation_developer_applicant_holder": "Cég Kft.", "marketing_authorisation_date": "22/08/2024",
         "medicine_url": f"https://www.ema.europa.eu/en/medicines/human/EPAR/{name.lower()}",
         "therapeutic_indication": f"{name} is indicated&nbsp;for <b>plaque</b> psoriasis.",
         "generic": "No", "biosimilar": "No", "orphan_medicine": "No", "conditional_approval": "No",
         "additional_monitoring": "No", "accelerated_assessment": "No"}
    r.update(extra)
    return r


DATA = [
    _rec("Stelara", "ustekinumab"),
    _rec("Fymskina", "ustekinumab", biosimilar="Yes", additional_monitoring="Yes"),
    _rec("Régi", "ustekinumab", status="Withdrawn"),
    _rec("Ritka", "orphanicin", orphan_medicine="Yes", atc_code_human="A16AX99",
         therapeutic_area_mesh="Rare Disease", therapeutic_indication="Treats a rare syndrome."),
    _rec("Vet", "ustekinumab", category="Veterinary"),
    _rec("Generikus", "metformin", generic="Yes", atc_code_human="A10BA02",
         therapeutic_area_mesh="Diabetes Mellitus, Type 2", therapeutic_indication="Lowers blood sugar."),
]


@pytest.fixture(autouse=True)
def friss_allapot():
    server._http_client = None
    server._ema_cache.update(at=0.0, rows=None)
    yield
    server._http_client = None
    server._ema_cache.update(at=0.0, rows=None)


def _mock(data=DATA):
    return respx.get(server.EMA_URL).mock(return_value=httpx.Response(200, json={"meta": {}, "data": data}))


@respx.mock
async def test_talalat_es_formazas():
    _mock()
    out = await server.biomed_ema_medicines("ustekinumab")
    assert "2 találat" in out  # a kivont és az állatgyógyászati nincs benne
    assert "[Stelara](https://www.ema.europa.eu/en/medicines/human/EPAR/stelara)" in out
    assert "Engedélyezett" in out and "2024-08-22" in out and "L04AC05 (Immunosuppressants)" in out
    assert "Psoriasis, Crohn Disease" in out and "Cég Kft." in out
    assert "biosimilar · ▼ fokozott megfigyelés" in out
    assert "&nbsp;" not in out and "<b>" not in out and "for plaque psoriasis" in out
    assert out.count("ustekinumab; ustekinumab") == 0
    assert "OGYÉI" in out and "FIGYELEM" in out
    assert "Vet" not in out


@respx.mock
async def test_listat_egyszer_tolti_le():
    route = _mock()
    await server.biomed_ema_medicines("ustekinumab")
    await server.biomed_ema_medicines("metformin")
    assert route.call_count == 1


@respx.mock
async def test_lista_lejar(monkeypatch):
    ido = [1000.0]
    monkeypatch.setattr(server, "_now", lambda: ido[0])
    route = _mock()
    await server.biomed_ema_medicines("ustekinumab")
    ido[0] += server.EMA_TTL + 1
    await server.biomed_ema_medicines("ustekinumab")
    assert route.call_count == 2


@respx.mock
async def test_frissites_hibaja_eseten_regi_peldany(monkeypatch):
    ido = [1000.0]
    monkeypatch.setattr(server, "_now", lambda: ido[0])
    respx.get(server.EMA_URL).mock(side_effect=[
        httpx.Response(200, json={"data": DATA}), httpx.Response(404)])
    await server.biomed_ema_medicines("ustekinumab")
    ido[0] += server.EMA_TTL + 1
    assert "Stelara" in await server.biomed_ema_medicines("ustekinumab")


@respx.mock
async def test_elso_letoltes_hibaja_hibauzenet():
    respx.get(server.EMA_URL).mock(return_value=httpx.Response(404))
    assert "❌ EMA" in await server.biomed_ema_medicines("ustekinumab")


@respx.mock
async def test_ures_lista_hiba():
    _mock(data=[])
    assert "❌ EMA" in await server.biomed_ema_medicines("ustekinumab")


@respx.mock
async def test_hiba_nem_szivarog():
    respx.get(server.EMA_URL).mock(side_effect=RuntimeError("belső részlet"))
    out = await server.biomed_ema_medicines("ustekinumab")
    assert out.startswith("❌") and "belső részlet" not in out


@respx.mock
@pytest.mark.parametrize("statusz,elvart,nincs", [
    ("withdrawn", "Régi", "Stelara"), ("authorised", "Stelara", "Régi"), ("ALL", "Régi", "Vet")])
async def test_statusz_szuro(statusz, elvart, nincs):
    _mock()
    out = await server.biomed_ema_medicines("ustekinumab", status=statusz)
    assert elvart in out and nincs not in out


@respx.mock
async def test_authorised_elobb_all_eseten():
    _mock()
    out = await server.biomed_ema_medicines("ustekinumab", status="all")
    assert out.index("Stelara") < out.index("Régi")


@respx.mock
@pytest.mark.parametrize("fajta,elvart", [("biosimilar", "Fymskina"), ("orphan", "Ritka"), ("generic", "Generikus")])
async def test_fajta_szuro(fajta, elvart):
    _mock()
    kereses = {"biosimilar": "ustekinumab", "orphan": "orphanicin", "generic": "metformin"}[fajta]
    out = await server.biomed_ema_medicines(kereses, kind=fajta)
    assert elvart in out and out.count("### ") == 1


@respx.mock
async def test_pontos_nev_elore():
    _mock([_rec("Stelara Plus", "ustekinumab"), _rec("Stelara", "ustekinumab")])
    out = await server.biomed_ema_medicines("stelara")
    assert out.index("[Stelara]") < out.index("[Stelara Plus]")


@respx.mock
async def test_atc_terulet_es_javallat_szerinti_kereses():
    _mock()
    assert "Ritka" in await server.biomed_ema_medicines("A16AX")          # ATC-előtag
    assert "Generikus" in await server.biomed_ema_medicines("type 2")     # terápiás terület
    assert "Ritka" in await server.biomed_ema_medicines("rare syndrome")  # javallat


@respx.mock
async def test_limit_szorites():
    _mock([_rec(f"Gyogyszer{i}", "xyz") for i in range(30)])
    out = await server.biomed_ema_medicines("xyz", limit=999)
    assert out.count("### ") == 10 and "30 találat" in out


@respx.mock
@pytest.mark.parametrize("kwargs,uzenet", [
    ({"query": "a"}, "legalább 2 karaktert"), ({"query": ""}, "legalább 2 karaktert"),
    ({"query": "xx", "status": "bogus"}, "ismeretlen státusz"), ({"query": "xx", "kind": "bogus"}, "ismeretlen típus")])
async def test_ervenytelen_bemenet_nem_tolt_le(kwargs, uzenet):
    route = _mock()
    assert uzenet in await server.biomed_ema_medicines(**kwargs)
    assert not route.called


@respx.mock
async def test_nincs_talalat():
    _mock()
    assert "Nincs találat" in await server.biomed_ema_medicines("zzqqxx")


@respx.mock
async def test_hianyos_mezok():
    _mock([{"category": "Human", "name_of_medicine": "Csak név", "medicine_status": None}])
    out = await server.biomed_ema_medicines("csak", status="all")
    assert "Csak név" in out


def test_segedek():
    assert server._ema_date("22/08/2024") == "2024-08-22" and server._ema_date("") == ""
    assert server._ema_date("2024") == "2024"
    assert server._ema_clean("a&nbsp;&nbsp;<i>b</i>\n c&amp;d") == "a b c&d"
