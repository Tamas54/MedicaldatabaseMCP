"""biomed_clinvar: ClinVar variáns-besorolás (mockolt hálózattal)."""
import httpx
import pytest
import respx

import server

SEARCH = f"{server.CLINVAR_BASE}/esearch.fcgi"
SUMMARY = f"{server.CLINVAR_BASE}/esummary.fcgi"


@pytest.fixture(autouse=True)
def friss_kliens():
    server._http_client = None
    yield
    server._http_client = None


def _rec(title, cdna="", dbsnp="", review="criteria provided, single submitter", cls="Pathogenic", traits=("T",)):
    return {"title": title, "accession": "VCV1",
            "variation_set": [{"cdna_change": cdna, "aliases": [],
                               "variation_xrefs": [{"db_source": "dbSNP", "db_id": dbsnp}] if dbsnp else []}],
            "germline_classification": {"description": cls, "review_status": review,
                                        "trait_set": [{"trait_name": t} for t in traits]}}


def _mock(records: dict, count=None):
    s = respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"esearchresult": {
        "count": str(count or len(records)), "idlist": list(records)}}))
    respx.get(SUMMARY).mock(return_value=httpx.Response(200, json={"result": {"uids": list(records), **records}}))
    return s


@respx.mock
async def test_gen_kereses():
    s = _mock({"1": _rec("NM_1(BRCA1):c.1del", traits=("Breast cancer", "not provided", "Breast cancer"))}, count=4400)
    out = await server.biomed_clinvar("BRCA1", significance="pathogenic", limit=3)
    q = s.calls.last.request.url.params
    assert q["term"].startswith("BRCA1[gene] AND (") and q["retmax"] == "3"
    assert "**Összes találat**: 4400" in out and "★☆☆☆" in out
    assert out.count("Breast cancer") == 1 and "not provided" not in out
    assert "/clinvar/variation/1/" in out
    assert "genetikai tanácsadó" in out and "VUS" in out and "FIGYELEM" in out


@respx.mock
async def test_hgvs_csak_a_pontos_egyezes():
    _mock({"1": _rec("NM_007294.4(BRCA1):c.5484dup", "c.5484dup"),
           "2": _rec("NM_007294.4(BRCA1):c.5266dup (p.Gln1756fs)", "c.5266dup"),
           "3": _rec("NM_007294.4(BRCA1):c.52660dup", "c.52660dup")})
    out = await server.biomed_clinvar("BRCA1 c.5266dup")
    assert "c.5266dup (p.Gln1756fs)" in out and "c.5484dup" not in out and "c.52660" not in out
    assert "**Pontosan egyező találat**: 1" in out


@respx.mock
async def test_nincs_pontos_egyezes_nem_mutat_mast():
    _mock({"1": _rec("NM_007294.4(BRCA1):c.5484dup", "c.5484dup")})
    out = await server.biomed_clinvar("NM_007294.4:c.5266dup")
    assert "Nincs pontosan egyező" in out and "5484" not in out


@respx.mock
async def test_rsid_csak_a_dbsnp_egyezes():
    s = _mock({"1": _rec("F5 valtozat", dbsnp="6025"), "2": _rec("LRRK2 valtozat", dbsnp="34637584")})
    out = await server.biomed_clinvar("rs6025", limit=1)
    assert s.calls.last.request.url.params["retmax"] == str(server.CLINVAR_MATCH_FETCH)
    assert "F5 valtozat" in out and "LRRK2" not in out


@pytest.mark.parametrize("bemenet,term", [
    ("BRCA1", "BRCA1[gene]"),
    ("brca1 c.5266dupC", '"c.5266dup" AND BRCA1[gene]'),
    ("NM_007294.4:c.5266dup", '"NM_007294.4:c.5266dup"'),
    ('cystic "fibrosis" [x]', "(cystic fibrosis x)"),
])
def test_keresokifejezes(bemenet, term):
    assert server._clinvar_query(bemenet, "all")[0] == term


def test_valtozas_egyeztetes_nem_prefix():
    r = _rec("X:c.1601G>A", "c.1601G>A")
    assert server._clinvar_matches(r, ("hgvs", "c.1601G>A"))
    assert not server._clinvar_matches(r, ("hgvs", "c.1601G>"))
    assert not server._clinvar_matches(r, ("hgvs", "c.160"))


@respx.mock
async def test_nincs_talalat_es_null_mezok():
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"esearchresult": None}))
    assert "Nincs ClinVar-találat" in await server.biomed_clinvar("BRCA1")
    server._http_client = None
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"esearchresult": {"idlist": ["9"]}}))
    respx.get(SUMMARY).mock(return_value=httpx.Response(200, json={"result": {"9": {"germline_classification": None}}}))
    out = await server.biomed_clinvar("TP53")
    assert "☆☆☆☆" in out and "nincs" in out


@respx.mock
async def test_hiba():
    respx.get(SEARCH).mock(return_value=httpx.Response(400))
    assert (await server.biomed_clinvar("BRCA1")).startswith("❌ ClinVar")


@pytest.mark.parametrize("kwargs,resz", [
    ({"query": ""}, "Adjon meg"), ({"query": "x" * 121}, "túl hosszú"),
    ({"query": "BRCA1", "significance": "benign"}, "'all' vagy 'pathogenic'"),
])
async def test_hibas_bemenet(kwargs, resz):
    assert resz in await server.biomed_clinvar(**kwargs)


# ── referencia-alak (c.1601=) ───────────────────────────────────────────────────

REF = _rec("NM_000130.5(F5):c.1601= (p.Arg534=)", "c.1601=", dbsnp="6025", cls="Conflicting")
LEIDEN = _rec("NM_000130.4(F5):c.1601G>A (p.Arg534Gln)", "c.1601G>A", dbsnp="6025", cls="drug response")


@respx.mock
async def test_referencia_alak_kimarad_ha_van_valodi_varians():
    _mock({"1": REF, "2": LEIDEN})
    out = await server.biomed_clinvar("rs6025")
    assert "c.1601G>A" in out and "c.1601=" not in out
    assert "**Pontosan egyező találat**: 1" in out and "1 referencia-alak bejegyzés" in out


@respx.mock
async def test_csak_referencia_eseten_megmarad():
    _mock({"1": REF})
    out = await server.biomed_clinvar("rs6025")
    assert "c.1601=" in out and "referencia-alak bejegyzés" not in out


@respx.mock
async def test_kifejezetten_kert_referencia_alak_megmarad():
    _mock({"1": REF, "2": LEIDEN})
    out = await server.biomed_clinvar("F5 c.1601=")
    assert "c.1601=" in out and "c.1601G>A" not in out


@pytest.mark.parametrize("cim,ref", [
    ("X:c.1601= (p.Arg534=)", True), ("X:c.1601G>A (p.Arg534Gln)", False),
    ("X:c.4813T>C (p.Leu1605=)", False),      # néma csere: van DNS-eltérés
    ("X:g.100_102=", True), ("X:c.5266dup", False),
    ("X:c.[430C=;1075A=]", True), ("X:c.[430C>T;1075A=]", False), ("CYP2C9*2", False),
])
def test_referencia_felismeres(cim, ref):
    assert server._clinvar_is_reference({"title": cim}) is ref


@respx.mock
async def test_haplotipus_megmarad_de_az_egyszeru_varians_utan():
    _mock({"1": _rec("X:c.[430C>T;1075A=]", dbsnp="1799853"), "2": _rec("CYP2C9*2", dbsnp="1799853"),
           "3": _rec("X:c.430= (p.Arg144=)", dbsnp="1799853")})
    out = await server.biomed_clinvar("rs1799853")
    assert out.index("### CYP2C9*2") < out.index("### X:c.[430C>T;1075A=]")
    assert "### X:c.430=" not in out and "1 referencia-alak bejegyzés" in out
