"""biomed_rxnorm: RxNorm/RxClass névnormalizálás (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

B = server.RXNAV_BASE


def _con(rxcui, name, tty):
    return {"rxcui": str(rxcui), "name": name, "tty": tty}


def _related(*groups):
    return {"relatedGroup": {"conceptGroup": [{"tty": t, "conceptProperties": c} for t, c in groups]}}


def _cls(*items):
    return {"rxclassDrugInfoList": {"rxclassDrugInfo": [
        {"minConcept": {"rxcui": str(r), "name": "x", "tty": "IN"},
         "rxclassMinConceptItem": {"classId": cid, "className": cname, "classType": ctype}}
        for r, cid, cname, ctype in items]}}


IBU = _con(5640, "ibuprofen", "IN")
PRODUKTUMOK = _related(
    ("SCD", [_con(1, "ibuprofen 200 MG Oral Tablet", "SCD"), _con(2, "ibuprofen 400 MG Oral Tablet", "SCD"),
             _con(3, "famotidine 26.6 MG / ibuprofen 800 MG Oral Tablet", "SCD")]),
    ("SBD", [_con(4, "ibuprofen 200 MG Oral Tablet [Advil]", "SBD"), _con(5, "ibuprofen 100 MG/5ML Oral Suspension [Motrin]", "SBD"),
             _con(6, "famotidine 26.6 MG / ibuprofen 800 MG Oral Tablet [Duexis]", "SBD")]))
ATC = _cls((5640, "M01AE", "Propionic acid derivatives", "ATC1-4"),
           (214627, "N02AJ", "Opioids in combination", "ATC1-4"))  # a kombinációs készítmény osztálya kimarad
DM = _cls((5640, "N0000175722", "Nonsteroidal Anti-inflammatory Drug", "EPC"),
          (5640, "N0000000160", "Cyclooxygenase Inhibitors", "MOA"),
          (5640, "N0000000999", "Valami máshoz", "PE"))


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _mock_alap(rxcui="5640", props=None, produktumok=PRODUKTUMOK):
    props = props if props is not None else {"rxcui": rxcui, "name": "ibuprofen", "tty": "IN"}
    respx.get(f"{B}/rxcui/{rxcui}/properties.json").mock(return_value=httpx.Response(200, json={"properties": props}))
    respx.get(f"{B}/rxcui/{rxcui}/related.json", params={"tty": "SCD SBD"}).mock(
        return_value=httpx.Response(200, json=produktumok))
    respx.get(f"{B}/rxclass/class/byRxcui.json", params={"rxcui": rxcui, "relaSource": "ATC"}).mock(
        return_value=httpx.Response(200, json=ATC))
    respx.get(f"{B}/rxclass/class/byRxcui.json", params={"rxcui": rxcui, "relaSource": "DAILYMED"}).mock(
        return_value=httpx.Response(200, json=DM))


@respx.mock
async def test_pontos_egyezes_hatoanyag():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {"rxnormId": ["5640"]}}))
    _mock_alap()
    out = await server.biomed_rxnorm("ibuprofen")
    assert "Felismert név**: ibuprofen (`IN`, RxCUI `5640`)" in out
    assert "Pontos egyezés nem volt" not in out
    assert "M01AE — Propionic acid derivatives" in out and "N02AJ" not in out  # kombinációs osztály kihagyva
    assert "N0000175722 — Nonsteroidal Anti-inflammatory Drug" in out and "N0000000160 — Cyclooxygenase Inhibitors" in out
    assert "Valami máshoz" not in out  # csak EPC és MOA
    assert "Márkanevek (USA)**: Advil, Motrin" in out and "Duexis" not in out  # a kombinációs márka kimarad
    assert "ibuprofen 200 MG Oral Tablet" in out and "famotidine" not in out
    assert "RxNav" in out and "OGYÉI" in out and "FIGYELEM" in out


@respx.mock
async def test_elírás_kozelito_talalat_jelzessel():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {}}))
    respx.get(f"{B}/approximateTerm.json").mock(return_value=httpx.Response(200, json={
        "approximateGroup": {"candidate": [{"rxcui": "5640", "name": "Ibuprofen"}]}}))
    _mock_alap()
    out = await server.biomed_rxnorm("ibuprofn")
    assert "Pontos egyezés nem volt" in out and "**ibuprofen**" in out


@respx.mock
async def test_marknev_a_hatoanyagra_oldodik():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {"rxnormId": ["153010"]}}))
    respx.get(f"{B}/rxcui/153010/properties.json").mock(return_value=httpx.Response(200, json={
        "properties": {"rxcui": "153010", "name": "Advil", "tty": "BN"}}))
    respx.get(f"{B}/rxcui/153010/related.json", params={"tty": "IN MIN"}).mock(
        return_value=httpx.Response(200, json=_related(("IN", [IBU]), ("MIN", []))))
    respx.get(f"{B}/rxcui/5640/related.json", params={"tty": "SCD SBD"}).mock(
        return_value=httpx.Response(200, json=PRODUKTUMOK))
    respx.get(f"{B}/rxclass/class/byRxcui.json").mock(return_value=httpx.Response(200, json=ATC))
    out = await server.biomed_rxnorm("Advil")
    assert "Advil (`BN`, RxCUI `153010`)" in out and "Hatóanyag**: ibuprofen (RxCUI `5640`)" in out


@respx.mock
async def test_kombinacio_min():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {"rxnormId": ["214627"]}}))
    respx.get(f"{B}/rxcui/214627/properties.json").mock(return_value=httpx.Response(200, json={
        "properties": {"rxcui": "214627", "name": "hydrocodone / ibuprofen", "tty": "MIN"}}))
    respx.get(f"{B}/rxcui/214627/related.json", params={"tty": "IN"}).mock(return_value=httpx.Response(200, json=_related(
        ("IN", [_con(5489, "hydrocodone", "IN"), IBU]))))
    respx.get(f"{B}/rxcui/214627/related.json", params={"tty": "SCD SBD"}).mock(return_value=httpx.Response(200, json=_related(
        ("SCD", [_con(9, "hydrocodone bitartrate 5 MG / ibuprofen 200 MG Oral Tablet", "SCD"),
                 _con(8, "ibuprofen 200 MG Oral Tablet", "SCD")]),
        ("SBD", [_con(7, "hydrocodone bitartrate 5 MG / ibuprofen 200 MG Oral Tablet [Vicoprofen]", "SBD")]))))
    respx.get(f"{B}/rxclass/class/byRxcui.json").mock(return_value=httpx.Response(200, json=_cls(
        (214627, "N02AJ", "Opioids in combination", "ATC1-4"))))
    out = await server.biomed_rxnorm("hydrocodone / ibuprofen")
    assert "hydrocodone + ibuprofen" in out and "Vicoprofen" in out and "N02AJ" in out
    assert "hydrocodone bitartrate 5 MG / ibuprofen 200 MG Oral Tablet" in out
    assert "\n- ibuprofen 200 MG Oral Tablet" not in out  # az egyhatóanyagú nem kombináció


@respx.mock
async def test_nincs_talalat():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {}}))
    respx.get(f"{B}/approximateTerm.json").mock(return_value=httpx.Response(200, json={"approximateGroup": {}}))
    assert "Nincs találat" in await server.biomed_rxnorm("zzqqxx")


@respx.mock
async def test_ures_tulajdonsag_nincs_talalat():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {"rxnormId": ["99"]}}))
    respx.get(f"{B}/rxcui/99/properties.json").mock(return_value=httpx.Response(200, json={}))
    assert "Nincs találat" in await server.biomed_rxnorm("valami")


@respx.mock
async def test_nincs_hatoanyag_a_fogalomhoz():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {"rxnormId": ["7"]}}))
    respx.get(f"{B}/rxcui/7/properties.json").mock(return_value=httpx.Response(200, json={
        "properties": {"rxcui": "7", "name": "Oral Tablet", "tty": "DF"}}))
    respx.get(f"{B}/rxcui/7/related.json").mock(return_value=httpx.Response(200, json=_related(("IN", []))))
    assert "nem találtam hatóanyagot" in await server.biomed_rxnorm("oral tablet")


@respx.mock
@pytest.mark.parametrize("ures", ["", " ", "a"])
async def test_ervenytelen_bemenet(ures):
    route = respx.route().mock(return_value=httpx.Response(200, json={}))
    assert "Adjon meg" in await server.biomed_rxnorm(ures)
    assert not route.called


@respx.mock
async def test_limit_szorites():
    many = _related(("SCD", [_con(i, f"ibuprofen {i} MG Oral Tablet", "SCD") for i in range(1, 40)]))
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(200, json={"idGroup": {"rxnormId": ["5640"]}}))
    _mock_alap(produktumok=many)
    out = await server.biomed_rxnorm("ibuprofen", limit=999)
    assert "20/39" in out
    assert "1/39" in await server.biomed_rxnorm("ibuprofen", limit=-3)


@respx.mock
async def test_hibak_nem_szivarognak():
    respx.get(f"{B}/rxcui.json").mock(return_value=httpx.Response(500))
    assert "❌ RxNorm" in await server.biomed_rxnorm("ibuprofen")
    server._http_client = None
    respx.get(f"{B}/rxcui.json").mock(side_effect=RuntimeError("belső részlet"))
    out = await server.biomed_rxnorm("ibuprofen")
    assert out.startswith("❌") and "belső részlet" not in out


def test_segedek():
    assert server._rx_products([_con(1, "a 1 MG / b 2 MG Oral Tablet [Márka]", "SBD")], 1) == ([], [])
    assert server._rx_products([_con(1, "a 1 MG / b 2 MG Oral Tablet [Márka]", "SBD")], 2) == (["Márka"], [])
    assert server._rx_class_names({}, "1") == []
    assert server._rx_concepts({"relatedGroup": {"conceptGroup": [{"tty": "IN"}]}}, "IN") == []
