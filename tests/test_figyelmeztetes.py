"""A figyelmeztetés kétnyelvű és egységes a kimenetben, a kezdőoldalon és a README-ben."""
import pathlib

import httpx
import respx

import server


def test_figyelmeztetes_ketnyelvu():
    d = server.MEDICAL_DISCLAIMER
    assert "nem minősül orvosi tanácsadásnak, diagnózisnak vagy kezelési javaslatnak" in d
    assert "not medical advice, diagnosis or a treatment recommendation" in d


@respx.mock
async def test_eszkoz_kimenete_tartalmazza_az_angol_figyelmeztetest():
    server._http_client = None
    respx.get(f"{server.CHEMBL_BASE}/molecule/search.json").mock(
        return_value=httpx.Response(200, json={"molecules": [{"pref_name": "X", "molecule_chembl_id": "C1"}]}))
    out = await server.biomed_search_drug("x")
    server._http_client = None
    assert "not medical advice" in out


def test_kezdooldal_es_readme_ugyanazt_a_harmast_emliti():
    readme = (pathlib.Path(__file__).parent.parent / "README.md").read_text()
    assert "medical advice, diagnosis, or treatment recommendation" in server._build_landing("en")
    assert "medical advice, diagnosis, or treatment recommendation" in readme
    assert "orvosi tanácsadásnak, diagnózisnak vagy kezelési javaslatnak" in server._build_landing("hu")
    assert "orvosi tanácsadásnak, diagnózisnak vagy kezelési javaslatnak" in readme
