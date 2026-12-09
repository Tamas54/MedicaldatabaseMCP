"""biomed_health_topics: MedlinePlus egészségügyi témák (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

URL = server.MEDLINEPLUS_SEARCH


def _doc(title="Migraine", url="https://medlineplus.gov/migraine.html", summary=None, alts=("Vascular Headache",),
         groups=("Brain and Nerves",)):
    summary = summary if summary is not None else (
        '&lt;span class="qt0"&gt;What&lt;/span&gt; are migraines?&lt;p&gt;Migraines are a &lt;b&gt;recurring&lt;/b&gt; '
        'headache.&lt;/p&gt;Triggers&lt;ul&gt;&lt;li&gt;Stress&lt;/li&gt;&lt;li&gt;Noise&lt;/li&gt;&lt;/ul&gt;')
    parts = [f'<content name="title">&lt;span class="qt0"&gt;{title}&lt;/span&gt;</content>']
    parts += [f'<content name="altTitle">{a}</content>' for a in alts]
    parts += [f'<content name="groupName">{g}</content>' for g in groups]
    parts.append(f'<content name="FullSummary">{summary}</content>')
    return f'<document rank="0" url="{url}">' + "".join(parts) + "</document>"


def _xml(*docs, count=None):
    n = len(docs) if count is None else count
    return (f'<?xml version="1.0" encoding="UTF-8"?><nlmSearchResult><term>x</term><count>{n}</count>'
            f'<list num="{n}">' + "".join(docs) + "</list></nlmSearchResult>")


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _mock(xml):
    return respx.get(URL).mock(return_value=httpx.Response(200, text=xml))


@respx.mock
async def test_kimenet_formazas():
    _mock(_xml(_doc(), count=15))
    out = await server.biomed_health_topics("migraine")
    assert "15 találat" in out and "[Migraine](https://medlineplus.gov/migraine.html)" in out
    assert "Más néven**: Vascular Headache" in out and "Kategória**: Brain and Nerves" in out
    assert "<span" not in out and "&lt;" not in out and "<b>" not in out
    assert "What are migraines?\n> Migraines are a recurring headache." in out  # a címsor külön sorban
    assert "> - Stress" in out and "> - Noise" in out
    assert "medlineplus.gov" in out and "FIGYELEM" in out


@respx.mock
async def test_kerest_parameterei():
    route = _mock(_xml())
    await server.biomed_health_topics("type 2 diabetes", language="ES", limit=999)
    q = route.calls.last.request.url.params
    assert q["db"] == "healthTopicsSpanish" and q["term"] == "type 2 diabetes" and q["retmax"] == "5"


@respx.mock
async def test_alapertelmezett_angol_harom():
    route = _mock(_xml())
    await server.biomed_health_topics("asthma")
    q = route.calls.last.request.url.params
    assert q["db"] == "healthTopics" and q["retmax"] == "3"


@respx.mock
async def test_hosszu_osszefoglalo_rovidítve_egy_temanal_hosszabb():
    hosszu = "szó " * 600
    _mock(_xml(_doc(summary=hosszu)))
    tobb = await server.biomed_health_topics("xx", limit=3)
    egy = await server.biomed_health_topics("xx", limit=1)
    assert len(tobb) < len(egy) and "…" in tobb and "…" in egy


@respx.mock
async def test_nincs_talalat():
    _mock(_xml(count=0))
    assert "Nincs találat" in await server.biomed_health_topics("zzqqxx")


@respx.mock
@pytest.mark.parametrize("kwargs,uzenet", [({"query": ""}, "Adjon meg"), ({"query": "a"}, "Adjon meg"),
                                           ({"query": "xx", "language": "hu"}, "ismeretlen nyelv")])
async def test_ervenytelen_bemenet_nem_kuld_keresest(kwargs, uzenet):
    route = _mock(_xml())
    assert uzenet in await server.biomed_health_topics(**kwargs)
    assert not route.called


@respx.mock
@pytest.mark.parametrize("veszelyes", [
    '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><nlmSearchResult><count>1</count></nlmSearchResult>',
    '<!DOCTYPE nlmSearchResult><nlmSearchResult/>'])
async def test_dtd_es_entitas_elutasitva(veszelyes):
    _mock(veszelyes)
    out = await server.biomed_health_topics("xx")
    assert out.startswith("❌ MedlinePlus")


@respx.mock
async def test_hibas_xml_nem_szivarog():
    _mock("<nlmSearchResult><list>")
    out = await server.biomed_health_topics("xx")
    assert out.startswith("❌ MedlinePlus") and "nlmSearchResult" not in out


@respx.mock
async def test_http_hiba():
    respx.get(URL).mock(return_value=httpx.Response(503))
    assert "API hiba (503)" in await server.biomed_health_topics("xx")


@respx.mock
async def test_hianyos_mezok():
    _mock(_xml('<document url="https://x"><content name="title">Csak cím</content></document>',
               '<document><content name="altTitle">cím nélkül</content></document>'))
    out = await server.biomed_health_topics("xx", limit=5)
    assert "Csak cím" in out and "cím nélkül" not in out and "1 megjelenítve" in out


def test_segedek():
    assert server._mp_text("a&nbsp;&lt;b&gt;x&lt;/b&gt;&amp;") == "a x&"
    assert server._mp_text("&lt;p&gt;egy&lt;/p&gt;&lt;p&gt;kettő&lt;/p&gt;") == "egy\nkettő"
    assert server._mp_shorten("a b c d", 4) == "a b …" and server._mp_shorten("rövid", 50) == "rövid"
    assert server._mp_parse("<nlmSearchResult><count>x</count></nlmSearchResult>") == (0, [])
