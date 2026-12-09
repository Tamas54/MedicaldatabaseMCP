"""
BioMedMCP — Biomedical Intelligence MCP Server
================================================
Az "informált beteg asszisztens": diagnózis-segítő és felkészítés az orvosi beszélgetésre — adatokat és kontextust ad, a diagnózist az orvos állítja fel.

Az adatforrások és az eszközök listája: README.md; a böngészős felület: webui.py.

Author: Claus von Zahnrad & Kommandant Tamás
"""

import os
import re
import json
import time
import asyncio
import html
import logging
from urllib.parse import quote
import xml.etree.ElementTree as ET
from collections import OrderedDict
import httpx
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP
from starlette.responses import HTMLResponse

# ─── Constants ────────────────────────────────────────────────────────────────

CHEMBL_BASE = "https://www.ebi.ac.uk/chembl/api/data"
EPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
UNIPROT_BASE = "https://rest.uniprot.org"
ALPHAFOLD_BASE = "https://alphafold.ebi.ac.uk/api"
OPENTARGETS_GQL = "https://api.platform.opentargets.org/api/v4/graphql"
OPENFDA_BASE = "https://api.fda.gov"
OGYEI_BASE = "https://ogyei.gov.hu"
HPO_BASE = "https://ontology.jax.org/api"
PUBCHEM_BASE = "https://pubchem.ncbi.nlm.nih.gov/rest"
CLINPGX_BASE = "https://api.clinpgx.org/v1/data"
ORPHADATA_BASE = "https://api.orphadata.com"
CLINVAR_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

# UniProt accession (https://www.uniprot.org/help/accession_numbers), nagybetűs alak
UNIPROT_ACC_RE = re.compile(
    r"[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9]([A-Z][A-Z0-9]{2}[0-9]){1,2}"
)

UNIPROT_ENTRY_NAME_RE = re.compile(r"[A-Z0-9]{1,5}_[A-Z0-9]{1,5}")

REQUEST_TIMEOUT = 30.0
USER_AGENT = "BioMedMCP/0.1 (Informed Patient Assistant)"

MEDICAL_DISCLAIMER = (
    "\n\n⚕️ **FIGYELEM / NOTICE**: Ez az információ kizárólag tájékoztató jellegű; nem minősül "
    "orvosi tanácsadásnak, diagnózisnak vagy kezelési javaslatnak, és nem helyettesíti az orvosi "
    "szakvéleményt. Mindig konzultáljon orvosával a kezelési döntések előtt.\n"
    "*This information is for informational purposes only; it is not medical advice, diagnosis "
    "or a treatment recommendation, and does not replace professional medical judgement. "
    "Always consult a physician before making treatment decisions.*"
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("biomedmcp")


# ─── Server setup ────────────────────────────────────────────────────────────

mcp = FastMCP(
    "BioMedMCP",
    stateless_http=True,
    json_response=True,
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8001")),
)


# ─── Újrapróbálkozás és gyorsítótár ──────────────────────────────────────────

RETRY_ATTEMPTS = 3                       # összes próbálkozás (az első is beleszámít)
RETRY_STATUSES = {429, 502, 503, 504}    # átmeneti hibák, érdemes újrapróbálni
RETRY_BACKOFF = 0.5                      # másodperc; minden újabb próbánál duplázódik
RETRY_AFTER_MAX = 5.0                    # a Retry-After fejlécet ennyire vágjuk
CACHE_TTL = 600.0                        # másodperc
CACHE_MAX = 256                          # bejegyzések száma (LRU)

# A gyorsítótár csak a nyilvános, állapotmentes API-kat érinti. Az OGYÉI
# nincs benne: ott a CSRF-token és a munkamenet-süti miatt a válasz állapotfüggő.
_CACHEABLE_PREFIXES = (
    CHEMBL_BASE, EPMC_BASE, UNIPROT_BASE, ALPHAFOLD_BASE, OPENTARGETS_GQL, OPENFDA_BASE,
    PUBCHEM_BASE, CLINPGX_BASE, ORPHADATA_BASE, CLINVAR_BASE,
)


def _now() -> float:
    return time.monotonic()


class _ResilientClient(httpx.AsyncClient):
    """httpx-kliens átmeneti hibák újrapróbálásával és rövid életű gyorsítótárral.

    Csak olvasó kérésekre érvényes: minden GET, valamint az Open Targets
    GraphQL-végpontra küldött POST (ez is csak lekérdez).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cache: "OrderedDict[str, tuple[float, httpx.Response]]" = OrderedDict()

    @staticmethod
    def _read_only(method: str, url: str) -> bool:
        return method.upper() == "GET" or url.startswith(OPENTARGETS_GQL)

    @staticmethod
    def _cache_key(method: str, url: str, kwargs: dict) -> str | None:
        if not url.startswith(_CACHEABLE_PREFIXES) or kwargs.get("cookies"):
            return None
        return json.dumps(
            [method.upper(), url, kwargs.get("params"), kwargs.get("json")],
            sort_keys=True, default=str,
        )

    def _cache_get(self, key: str | None):
        if key is None:
            return None
        hit = self._cache.get(key)
        if hit is None:
            return None
        stored_at, resp = hit
        if _now() - stored_at > CACHE_TTL:
            del self._cache[key]
            return None
        self._cache.move_to_end(key)
        return resp

    def _cache_put(self, key: str | None, url: str, resp: httpx.Response) -> None:
        if key is None or resp.status_code != 200:
            return
        # A GraphQL a hibát is 200-zal adja vissza: ezt nem tároljuk.
        if url.startswith(OPENTARGETS_GQL) and b'"errors"' in resp.content:
            return
        self._cache[key] = (_now(), resp)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX:
            self._cache.popitem(last=False)

    @staticmethod
    def _delay(attempt: int, resp: httpx.Response | None) -> float:
        delay = RETRY_BACKOFF * (2 ** attempt)
        if resp is not None:
            try:
                delay = max(delay, float(resp.headers.get("Retry-After", 0)))
            except ValueError:
                pass
        return min(delay, RETRY_AFTER_MAX)

    async def request(self, method, url, **kwargs):
        url_str = str(url)
        if not self._read_only(method, url_str):
            return await super().request(method, url, **kwargs)

        key = self._cache_key(method, url_str, kwargs)
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        for attempt in range(RETRY_ATTEMPTS):
            last = attempt == RETRY_ATTEMPTS - 1
            try:
                resp = await super().request(method, url, **kwargs)
            except httpx.TimeoutException:
                # Időtúllépést nem próbálunk újra: egy 30 s-os várakozás háromszorozása
                # (kb. 90 s) sok MCP-kliens saját időkeretét meghaladná.
                raise
            except httpx.TransportError as e:
                if last:
                    raise
                logger.warning("%s: %s, újrapróbálás (%d)", url_str, type(e).__name__, attempt + 1)
                await asyncio.sleep(self._delay(attempt, None))
                continue
            if resp.status_code in RETRY_STATUSES and not last:
                logger.warning("%s: HTTP %d, újrapróbálás (%d)", url_str, resp.status_code, attempt + 1)
                await asyncio.sleep(self._delay(attempt, resp))
                continue
            self._cache_put(key, url_str, resp)
            return resp


# Shared HTTP client (module-level, reused across requests)
_http_client = None


def _http() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = _ResilientClient(
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
    return _http_client


def _strip_tags(text) -> str:
    """HTML-címkék eltávolítása; a "p<0.05" típusú relációjelek megmaradnak."""
    plain = re.sub(r"</?[A-Za-z][A-Za-z0-9]*(?:\s[^<>]*)?/?>", " ", html.unescape(str(text or "")))
    return " ".join(plain.split())


def _clamp(value, low: int, high: int) -> int:
    """A limit paramétert a [low, high] tartományba szorítja (hibás típusnál low)."""
    try:
        return max(low, min(int(value), high))
    except (TypeError, ValueError):
        return low


def _fda_term(name: str) -> str:
    """Az OpenFDA idézett kifejezésébe szánt névből eltávolítja az idézőjelet és a backslasht."""
    return re.sub(r'["\\]', " ", str(name)).strip()


def _err(e: Exception, service: str) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code == 404:
            return f"❌ {service}: Nem található. Ellenőrizze az azonosítót."
        if code == 429:
            return f"❌ {service}: Túl sok kérés. Próbálja újra pár másodperc múlva."
        return f"❌ {service}: API hiba ({code})"
    if isinstance(e, httpx.TimeoutException):
        return f"❌ {service}: Időtúllépés. Próbálja újra."
    # A részletes hibát csak naplózzuk: a kivétel szövege belső adatot
    # (URL, útvonal, kapcsolati részlet) tartalmazhat, ezt nem adjuk a felhasználónak.
    logger.exception("%s: váratlan hiba", service, exc_info=e)
    return f"❌ {service}: Váratlan hiba történt. Próbálja újra később."


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 1: biomed_search_drug — ChEMBL
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_search_drug(query: str, limit: int = 5) -> str:
    """Gyógyszer vagy hatóanyag keresése a ChEMBL adatbázisban.

    Args:
        query: Gyógyszer vagy hatóanyag neve, vagy CHEMBL ID (pl. 'ibuprofen', 'metformin', 'CHEMBL25')
        limit: Max eredmények száma (1-20, default: 5)
    """
    http = _http()
    try:
        resp = await http.get(f"{CHEMBL_BASE}/molecule/search.json", params={"q": query, "limit": _clamp(limit, 1, 20)})
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return _err(e, "ChEMBL")

    molecules = data.get("molecules", [])
    if not molecules:
        return f"Nincs találat a(z) '{query}' keresésre a ChEMBL-ben."

    lines = [f"## 💊 ChEMBL találatok: '{query}'\n"]
    for mol in molecules:
        name = mol.get("pref_name") or mol.get("molecule_chembl_id", "N/A")
        cid = mol.get("molecule_chembl_id", "")
        mol_type = mol.get("molecule_type", "N/A")
        max_phase = mol.get("max_phase", "N/A")
        props = mol.get("molecule_properties") or {}
        mw = props.get("full_mwt", "N/A")
        phase_emoji = {0: "🔬", 0.5: "🔬", 1: "⚗️", 2: "🧪", 3: "📋", 4: "✅"}.get(_max_phase(mol), "❓")

        lines.append(f"### {name} (`{cid}`)")
        lines.append(f"- **Típus**: {mol_type} | **Molekulatömeg**: {mw}")
        lines.append(f"- **Max klinikai fázis**: {phase_emoji} {max_phase}")
        lines.append(f"- 🔗 [ChEMBL](https://www.ebi.ac.uk/chembl/compound_report_card/{cid}/)")
        lines.append("")

    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 2: biomed_drug_mechanisms — ChEMBL
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_drug_mechanisms(chembl_id: str) -> str:
    """Gyógyszer hatásmechanizmusának lekérdezése a ChEMBL-ből.

    Args:
        chembl_id: ChEMBL azonosító (pl. 'CHEMBL521' = ibuprofen, 'CHEMBL25' = aspirin)
    """
    http = _http()
    try:
        resp = await http.get(f"{CHEMBL_BASE}/mechanism.json", params={"molecule_chembl_id": chembl_id, "limit": 20})
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return _err(e, "ChEMBL Mechanism")

    mechs = data.get("mechanisms", [])
    if not mechs:
        return f"Nincs hatásmechanizmus adat a(z) `{chembl_id}` molekulához."

    lines = [f"## ⚙️ Hatásmechanizmusok: `{chembl_id}`\n"]
    for m in mechs:
        lines.append(f"### {m.get('mechanism_of_action', 'N/A')}")
        lines.append(f"- **Hatástípus**: {m.get('action_type', 'N/A')}")
        lines.append(f"- **Célpont**: `{m.get('target_chembl_id', 'N/A')}`")
        if m.get("mechanism_comment"):
            lines.append(f"- **Megjegyzés**: {m['mechanism_comment']}")
        lines.append("")

    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 15: biomed_ema_medicines — EMA (Európai Gyógyszerügynökség) gyógyszerlista
# ═══════════════════════════════════════════════════════════════════════════════

EMA_URL = "https://www.ema.europa.eu/en/documents/report/medicines-output-medicines_json-report_en.json"
EMA_TTL = 24 * 3600.0     # az EMA napi frissítésű listáját legfeljebb naponta töltjük le
EMA_TIMEOUT = 90.0        # a lista ~7 MB
EMA_STATUS_FILTERS = {
    "authorised": {"Authorised"},
    "withdrawn": {"Withdrawn", "Lapsed", "Application withdrawn"},
    "refused": {"Refused"},
    "all": None,
}
EMA_KINDS = ("any", "generic", "biosimilar", "orphan")
EMA_STATUS_HU = {
    "Authorised": "🟢 Engedélyezett", "Withdrawn": "🔴 Kivonva", "Lapsed": "🔴 Lejárt",
    "Application withdrawn": "⚪ Kérelem visszavonva", "Refused": "🔴 Elutasítva", "Opinion": "🟡 Vélemény kiadva",
}

_ema_cache: dict = {"at": 0.0, "rows": None}
_ema_lock = asyncio.Lock()


def _ema_clean(text) -> str:
    """HTML-maradékok (&nbsp;, címkék) eltávolítása, szóközök tömörítése."""
    text = re.sub(r"<[^>]+>", " ", html.unescape(str(text or "")))
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _ema_date(value) -> str:
    """'22/08/2024' → '2024-08-22' (ismeretlen formátumnál az eredeti)."""
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", str(value or "").strip())
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else str(value or "").strip()


def _ema_prepare(rec: dict) -> dict:
    """A rekordból csak a használt mezők, előre kisbetűsített keresőmezőkkel."""
    g = lambda k: str(rec.get(k) or "").strip()
    substance = "; ".join(dict.fromkeys(x for x in (g("international_non_proprietary_name_common_name"),
                                                    g("active_substance")) if x))
    return {
        "name": g("name_of_medicine"), "status": g("medicine_status"), "substance": substance,
        "atc": g("atc_code_human"), "area": g("therapeutic_area_mesh").replace(";", ", "),
        "group": g("pharmacotherapeutic_group_human"), "holder": g("marketing_authorisation_developer_applicant_holder"),
        "date": _ema_date(rec.get("marketing_authorisation_date")), "url": g("medicine_url"),
        "number": g("ema_product_number"), "indication": _ema_clean(rec.get("therapeutic_indication")),
        "flags": {k: g(k) == "Yes" for k in ("generic", "biosimilar", "orphan_medicine", "conditional_approval",
                                              "additional_monitoring", "accelerated_assessment")},
        "_name": g("name_of_medicine").lower(), "_substance": substance.lower(), "_atc": g("atc_code_human").lower(),
        "_area": (g("therapeutic_area_mesh") + " " + g("pharmacotherapeutic_group_human")).lower(),
        "_indication": _ema_clean(rec.get("therapeutic_indication")).lower(),
    }


async def _ema_rows(http: httpx.AsyncClient) -> list:
    """Az EMA humán gyógyszerlistája; 24 óráig gyorsítótárazva, hiba esetén a régi példányt adja."""
    async with _ema_lock:
        if _ema_cache["rows"] is not None and _now() - _ema_cache["at"] < EMA_TTL:
            return _ema_cache["rows"]
        try:
            resp = await http.get(EMA_URL, timeout=EMA_TIMEOUT)
            resp.raise_for_status()
            data = resp.json().get("data") or []
            rows = [_ema_prepare(r) for r in data if str(r.get("category") or "").lower() == "human"]
            if not rows:
                raise ValueError("üres EMA-lista")
        except Exception:
            if _ema_cache["rows"] is not None:
                logger.warning("EMA-lista frissítése nem sikerült, a régi példányt használjuk")
                return _ema_cache["rows"]
            raise
        _ema_cache.update(at=_now(), rows=rows)
        return rows


def _ema_score(row: dict, query: str, tokens: list):
    """Találati szint (kisebb a jobb), vagy None, ha a sor nem illik a kereséshez."""
    if all(t in row["_name"] for t in tokens):
        return 0 if row["_name"] == query else 1
    if all(t in row["_substance"] for t in tokens):
        return 0 if query in [s.strip() for s in row["_substance"].split(";")] else 1
    if len(tokens) == 1 and row["_atc"].startswith(query):
        return 2
    if all(t in row["_area"] for t in tokens):
        return 3
    if all(t in row["_indication"] for t in tokens):
        return 4
    return None


@mcp.tool()
async def biomed_ema_medicines(query: str, status: str = "authorised", kind: str = "any", limit: int = 5) -> str:
    """Az Európai Gyógyszerügynökség (EMA) által központilag engedélyezett humán gyógyszerek keresése.

    Keresés márkanévre, hatóanyagra, ATC-kódra, terápiás területre vagy javallatra. Csak az EU-ban
    központi eljárással engedélyezett készítményeket tartalmazza; a nemzeti eljárással engedélyezett
    (pl. sok magyar generikum) gyógyszerekhez az OGYÉI-tooljait használja.

    Args:
        query: Név, hatóanyag, ATC-kód vagy betegség angolul (pl. 'ustekinumab', 'L04AC', 'psoriasis')
        status: 'authorised' (default), 'withdrawn' (kivont, lejárt), 'refused' vagy 'all'
        kind: 'any' (default), 'generic', 'biosimilar' vagy 'orphan' (ritka betegségek gyógyszere)
        limit: Max találatok (1-10, default: 5)
    """
    query = str(query or "").strip().lower()[:100]
    tokens = query.split()
    status, kind = str(status).strip().lower(), str(kind).strip().lower()
    if len(query) < 2:
        return "❌ EMA: Adjon meg legalább 2 karaktert (név, hatóanyag, ATC-kód vagy betegség angolul)."
    if status not in EMA_STATUS_FILTERS:
        return "❌ EMA: ismeretlen státusz. Lehetséges értékek: " + ", ".join(EMA_STATUS_FILTERS) + "."
    if kind not in EMA_KINDS:
        return "❌ EMA: ismeretlen típus. Lehetséges értékek: " + ", ".join(EMA_KINDS) + "."

    try:
        rows = await _ema_rows(_http())
    except Exception as e:
        return _err(e, "EMA")

    allowed = EMA_STATUS_FILTERS[status]
    flag = {"generic": "generic", "biosimilar": "biosimilar", "orphan": "orphan_medicine"}.get(kind)
    hits = []
    for row in rows:
        if allowed is not None and row["status"] not in allowed:
            continue
        if flag and not row["flags"][flag]:
            continue
        score = _ema_score(row, query, tokens)
        if score is not None:
            hits.append((score, row["status"] != "Authorised", row["name"].lower(), row))
    hits.sort(key=lambda h: h[:3])

    if not hits:
        return f"Nincs találat a(z) '{query}' keresésre az EMA központilag engedélyezett gyógyszerei között ({status})."

    shown = hits[:_clamp(limit, 1, 10)]
    lines = [f"## 🇪🇺 EMA gyógyszerek: '{query}'",
             f"*{len(hits)} találat ({status}), {len(shown)} megjelenítve*\n"]
    badges = (("generic", "generikum"), ("biosimilar", "biosimilar"), ("orphan_medicine", "ritka betegség"),
              ("conditional_approval", "feltételes engedély"), ("additional_monitoring", "▼ fokozott megfigyelés"),
              ("accelerated_assessment", "gyorsított értékelés"))
    for _, _, _, r in shown:
        title = f"[{r['name']}]({r['url']})" if r["url"] else r["name"]
        lines.append(f"### {title}")
        lines.append(f"- {EMA_STATUS_HU.get(r['status'], r['status'] or 'N/A')}"
                     + (f" · engedély: {r['date']}" if r["date"] else "")
                     + (f" · `{r['number']}`" if r["number"] else ""))
        if r["substance"]:
            lines.append(f"- **Hatóanyag**: {r['substance']}")
        if r["atc"]:
            lines.append(f"- **ATC**: {r['atc']}" + (f" ({r['group']})" if r["group"] else ""))
        if r["area"]:
            lines.append(f"- **Terápiás terület**: {r['area']}")
        if r["holder"]:
            lines.append(f"- **Forgalombahozatali engedély jogosultja**: {r['holder']}")
        tags = [label for key, label in badges if r["flags"][key]]
        if tags:
            lines.append(f"- {' · '.join(tags)}")
        ind = r["indication"]
        if len(ind) > 400:
            ind = ind[:400].rsplit(" ", 1)[0].rstrip(".,;: ") + " …"
        if ind:
            lines.append(f"\n> {ind}")
        lines.append("")

    lines.append("*Csak az EMA által központilag engedélyezett humán gyógyszerek; a nemzeti eljárással engedélyezettek "
                 "(pl. sok magyar generikum) az OGYÉI-ban keresendők. Forrás: Európai Gyógyszerügynökség (EMA), "
                 "az adatok forrásmegjelöléssel szabadon felhasználhatók.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 3: biomed_search_literature — Europe PMC
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_search_literature(query: str, limit: int = 10, only_open_access: bool = False, sort: str = "RELEVANCE") -> str:
    """Tudományos irodalom keresés az Europe PMC-ben (30M+ cikk, PubMed, PMC, preprintek).

    Args:
        query: Keresési kifejezés (pl. 'metformin diabetes efficacy', 'mast cell tumor mRNA vaccine')
        limit: Max eredmények (1-25, default: 10)
        only_open_access: Csak nyílt hozzáférésű cikkek (default: false)
        sort: Rendezés: 'RELEVANCE' vagy 'DATE'
    """
    http = _http()
    q = query
    if only_open_access:
        q += " AND OPEN_ACCESS:y"

    try:
        params = {"query": q, "resultType": "core", "pageSize": _clamp(limit, 1, 25), "format": "json"}
        if str(sort).upper() == "DATE":
            params["sort"] = "P_PDATE_D desc"
        resp = await http.get(f"{EPMC_BASE}/search", params=params)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return _err(e, "Europe PMC")

    results = data.get("resultList", {}).get("result", [])
    hit_count = data.get("hitCount", 0)
    if not results:
        return f"Nincs találat a(z) '{query}' keresésre."

    lines = [f"## 📚 Irodalmi találatok: '{query}'"]
    lines.append(f"*{hit_count} találat, {len(results)} megjelenítve*\n")

    for i, r in enumerate(results, 1):
        is_oa = "🔓" if r.get("isOpenAccess") == "Y" else "🔒"
        cited = r.get("citedByCount", 0)
        abstract = _strip_tags(r.get("abstractText"))
        journal = r.get("journalTitle") or ((r.get("journalInfo") or {}).get("journal") or {}).get("title")
        if not journal:
            # előközlés (bioRxiv, medRxiv…): nincs folyóirata, mert nem lektorált — betegnek ezt ki kell mondani
            kiado = (r.get("bookOrReportDetails") or {}).get("publisher") or ""
            journal = (f"előközlés, nem lektorált ({kiado})" if kiado else "előközlés, nem lektorált") \
                if r.get("source") == "PPR" else (kiado or "folyóirat nélkül")

        lines.append(f"### {i}. {_strip_tags(r.get('title')) or 'N/A'} {is_oa}")
        lines.append(f"**{r.get('authorString', 'N/A')}** — *{journal}* ({r.get('pubYear', 'N/A')})")
        if cited:
            lines.append(f"📊 Idézve: {cited}x")
        if abstract:
            lines.append(f"\n> {abstract[:400]}{'...' if len(abstract) > 400 else ''}\n")
        if r.get("pmid"):
            lines.append(f"🔗 [PubMed](https://pubmed.ncbi.nlm.nih.gov/{r['pmid']}/)")
        if r.get("doi"):
            lines.append(f"🔗 [DOI](https://doi.org/{r['doi']})")
        lines.append("")

    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 4: biomed_disease_info — Open Targets
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_disease_info(disease_name: str, limit: int = 10) -> str:
    """Betegség-célpont asszociációk az Open Targets platformból.

    Args:
        disease_name: Betegség neve angolul (pl. 'diabetes mellitus', 'breast cancer')
        limit: Max célpont-asszociációk (1-25, default: 10)
    """
    http = _http()

    try:
        resp = await http.post(OPENTARGETS_GQL, json={
            "query": """query($q:String!){search(queryString:$q,entityNames:["disease"],page:{index:0,size:3}){hits{id name description}}}""",
            "variables": {"q": disease_name},
        })
        resp.raise_for_status()
        hits = resp.json().get("data", {}).get("search", {}).get("hits", [])
    except Exception as e:
        return _err(e, "Open Targets")

    if not hits:
        return f"Nincs találat a(z) '{disease_name}' betegségre."

    disease = hits[0]
    disease_id = disease["id"]

    try:
        resp = await http.post(OPENTARGETS_GQL, json={
            "query": """query($id:String!,$n:Int!){disease(efoId:$id){id name description associatedTargets(page:{index:0,size:$n}){count rows{target{id approvedSymbol approvedName}score datatypeScores{id score}}}}}""",
            "variables": {"id": disease_id, "n": _clamp(limit, 1, 25)},
        })
        resp.raise_for_status()
        dd = resp.json().get("data", {}).get("disease", {})
    except Exception as e:
        return _err(e, "Open Targets")

    if not dd:
        return "Nem sikerült adatokat lekérni."

    assoc = dd.get("associatedTargets") or {}
    rows = assoc.get("rows") or []

    lines = [f"## 🏥 {dd.get('name') or disease_name}", f"**EFO ID**: `{disease_id}`\n"]
    desc = dd.get("description") or ""
    if desc:
        lines.append(f"> {desc[:500]}{'...' if len(desc) > 500 else ''}\n")
    lines.append(f"### Célpontok ({assoc.get('count', 0)} összesen, {len(rows)} megjelenítve)\n")

    dtype_labels = {"genetic_association": "🧬", "clinical": "💊", "known_drug": "💊", "literature": "📚", "rna_expression": "🧪", "animal_model": "🐭"}
    for row in rows:
        tgt = row.get("target") or {}
        score = row.get("score") or 0
        bar = "█" * int(score * 20) + "░" * (20 - int(score * 20))
        ev = " ".join(f"{dtype_labels.get(d.get('id'), '·')}{d['score']:.1f}" for d in row.get("datatypeScores") or [] if (d.get("score") or 0) > 0)
        lines.append(f"**{tgt.get('approvedSymbol', '?')}** — {tgt.get('approvedName', '?')}")
        lines.append(f"  `{bar}` {score:.3f} {ev}")
        lines.append("")

    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 16: biomed_health_topics — MedlinePlus (NIH/NLM) közérthető betegtájékoztatás
# ═══════════════════════════════════════════════════════════════════════════════

MEDLINEPLUS_SEARCH = "https://wsearch.nlm.nih.gov/ws/query"
MEDLINEPLUS_DBS = {"en": "healthTopics", "es": "healthTopicsSpanish"}
MEDLINEPLUS_SUMMARY_CHARS = 600           # több találatnál
MEDLINEPLUS_SUMMARY_CHARS_SINGLE = 2000   # ha egyetlen témát kértek


def _mp_text(value) -> str:
    """A MedlinePlus HTML-részletét sima szöveggé alakítja (listák felsorolásjellel, bekezdések sortöréssel)."""
    text = html.unescape(str(value or ""))
    text = re.sub(r"(?i)<(?:p|ul|ol|h\d)\b[^>]*>", "\n", text)  # a bekezdés előtti címsor külön sorba kerül
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"(?i)</(p|ul|ol|h\d)>|<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text).replace("\xa0", " ")
    lines = (re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n"))
    return "\n".join(ln for ln in lines if ln)


def _mp_shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(".,;:- \n") + " …"


def _mp_parse(xml_text: str) -> tuple:
    """(találatok száma, [{title, url, alt, groups, summary}]) a wsearch XML-válaszból."""
    if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:  # külső entitás/DTD nem kell, nem is engedjük
        raise ValueError("váratlan XML-szerkezet")
    root = ET.fromstring(xml_text)
    try:
        count = int(root.findtext("count") or 0)
    except ValueError:
        count = 0
    topics = []
    for doc in root.iter("document"):
        def field(name):
            return [_mp_text(c.text) for c in doc.findall("content") if c.get("name") == name and c.text]
        title = (field("title") or [""])[0]
        if not title:
            continue
        alt = list(dict.fromkeys(a for a in field("altTitle") if a and a.lower() != title.lower()))
        topics.append({"title": title, "url": doc.get("url") or "", "alt": alt,
                       "groups": field("groupName"), "summary": (field("FullSummary") or field("snippet") or [""])[0]})
    return count, topics


@mcp.tool()
async def biomed_health_topics(query: str, language: str = "en", limit: int = 3) -> str:
    """Közérthető, ellenőrzött betegtájékoztató szövegek a MedlinePlus-ból (NIH, Nemzeti Orvosi Könyvtár).

    Betegségről, állapotról vagy tünetről ad közérthető összefoglalót (mi ez, okok, tünetek, kezelés).
    Tájékoztató jellegű, általános ismeret; nem helyettesíti az orvosi tanácsot. Angol és spanyol nyelvű.

    Args:
        query: Betegség, állapot vagy tünet angolul (pl. 'type 2 diabetes', 'migraine'); spanyolul a 'es' nyelvvel
        language: 'en' (default) vagy 'es'
        limit: Max témák száma (1-5, default: 3); egyetlen témánál hosszabb összefoglaló jár
    """
    query = str(query or "").strip()[:200]
    language = str(language).strip().lower()
    if len(query) < 2:
        return "❌ MedlinePlus: Adjon meg egy betegséget, állapotot vagy tünetet angolul (pl. 'migraine')."
    if language not in MEDLINEPLUS_DBS:
        return "❌ MedlinePlus: ismeretlen nyelv. Lehetséges értékek: " + ", ".join(MEDLINEPLUS_DBS) + "."

    n = _clamp(limit, 1, 5)
    http = _http()
    try:
        resp = await http.get(MEDLINEPLUS_SEARCH, params={"db": MEDLINEPLUS_DBS[language], "term": query, "retmax": n})
        resp.raise_for_status()
        total, topics = _mp_parse(resp.text)
    except Exception as e:
        return _err(e, "MedlinePlus")

    if not topics:
        return f"Nincs találat a(z) '{query}' keresésre a MedlinePlus-ban."

    cap = MEDLINEPLUS_SUMMARY_CHARS_SINGLE if n == 1 else MEDLINEPLUS_SUMMARY_CHARS
    lines = [f"## 📖 MedlinePlus: '{query}'", f"*{total} találat, {len(topics)} megjelenítve*\n"]
    for t in topics[:n]:
        lines.append(f"### [{t['title']}]({t['url']})" if t["url"] else f"### {t['title']}")
        if t["alt"]:
            lines.append(f"- **Más néven**: {', '.join(t['alt'][:4])}")
        if t["groups"]:
            lines.append(f"- **Kategória**: {', '.join(list(dict.fromkeys(t['groups']))[:4])}")
        if t["summary"]:
            lines.append("\n> " + _mp_shorten(t["summary"], cap).replace("\n", "\n> ") + "\n")
    lines.append("*Általános, közérthető tájékoztatás a MedlinePlus-ból (NIH/NLM); az adatok közkincsek, a forrás: "
                 "medlineplus.gov. Egyéni helyzetben az orvos véleménye az irányadó.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 5: biomed_protein_info — UniProt
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_protein_info(query: str, organism: str = "human") -> str:
    """Fehérje információ a UniProt-ból.

    Args:
        query: UniProt accession (pl. 'P00520') vagy fehérje/gén név (pl. 'BRCA1', 'insulin receptor')
        organism: Organizmus (pl. 'human', 'mouse', 'dog')
    """
    http = _http()
    q = query.strip()
    # Csak a valódi accession (P00520) vagy bejegyzésnév (INSR_HUMAN) megy közvetlen
    # lekérésre; a gén- és fehérjenevek (BRCA1, insulin) keresésre.
    is_acc = bool(UNIPROT_ACC_RE.fullmatch(q.upper()) or UNIPROT_ENTRY_NAME_RE.fullmatch(q.upper()))
    if is_acc:
        q = q.upper()

    try:
        if is_acc:
            resp = await http.get(f"{UNIPROT_BASE}/uniprotkb/{q}.json")
            resp.raise_for_status()
            entries = [resp.json()]
        else:
            org_map = {"human": "9606", "mouse": "10090", "rat": "10116", "dog": "9615", "cat": "9685"}
            tax = org_map.get(organism.lower(), "")
            org = re.sub(r'["()]', " ", str(organism or "")).strip()
            sq = f"({q})" + (f" AND (organism_id:{tax})" if tax else f' AND (organism_name:"{org}")' if org else "")
            resp = await http.get(f"{UNIPROT_BASE}/uniprotkb/search", params={
                "query": sq, "format": "json", "size": 3,
                "fields": "accession,protein_name,gene_names,organism_name,length,cc_function,cc_subcellular_location,cc_disease,xref_alphafolddb",
            })
            resp.raise_for_status()
            entries = resp.json().get("results", [])
    except Exception as e:
        return _err(e, "UniProt")

    if not entries:
        return f"Nincs találat a(z) '{query}' keresésre a UniProt-ban."

    lines = [f"## 🧬 UniProt: '{query}'\n"]
    for entry in entries[:3]:
        acc = entry.get("primaryAccession", "N/A")
        pn = entry.get("proteinDescription", {})
        name = "N/A"
        if pn.get("recommendedName"):
            name = pn["recommendedName"].get("fullName", {}).get("value", "N/A")
        elif pn.get("submissionNames"):
            name = pn["submissionNames"][0].get("fullName", {}).get("value", "N/A")

        genes = entry.get("genes", [])
        gene = genes[0].get("geneName", {}).get("value", "N/A") if genes else "N/A"

        lines.append(f"### {name}")
        lines.append(f"- **Accession**: `{acc}` | **Gén**: {gene}")
        lines.append(f"- **Organizmus**: {entry.get('organism', {}).get('scientificName', 'N/A')}")
        lines.append(f"- **Hossz**: {entry.get('sequence', {}).get('length', 'N/A')} aa")

        for c in entry.get("comments", []):
            if c.get("commentType") == "FUNCTION":
                texts = c.get("texts", [])
                if texts:
                    ft = texts[0].get("value", "")
                    lines.append(f"- **Funkció**: {ft[:400]}{'...' if len(ft) > 400 else ''}")
            elif c.get("commentType") == "DISEASE":
                d = c.get("disease", {})
                if d.get("diseaseId"):
                    lines.append(f"- **Betegség**: {d['diseaseId']}")

        lines.append(f"- 🔗 [UniProt](https://www.uniprot.org/uniprot/{acc})")
        lines.append("")

    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 16: biomed_rxnorm — RxNorm / RxClass (NIH/NLM): gyógyszernév-normalizálás és osztályok
# ═══════════════════════════════════════════════════════════════════════════════

RXNAV_BASE = "https://rxnav.nlm.nih.gov/REST"
RX_MAX_CLASSES = 6
RX_MAX_BRANDS = 12


async def _rx_get(http: httpx.AsyncClient, path: str, **params) -> dict:
    resp = await http.get(f"{RXNAV_BASE}/{path}", params=params)
    resp.raise_for_status()
    return resp.json() or {}


async def _rx_properties(http: httpx.AsyncClient, rxcui: str) -> dict:
    return (await _rx_get(http, f"rxcui/{rxcui}/properties.json")).get("properties") or {}


async def _rx_resolve(http: httpx.AsyncClient, term: str) -> tuple:
    """(rxcui, pontos_egyezés) a beírt névhez; (None, False), ha nincs találat. Elírást és márkanevet is kezel."""
    ids = ((await _rx_get(http, "rxcui.json", name=term, search=2)).get("idGroup") or {}).get("rxnormId") or []
    if ids:
        return str(ids[0]), True
    cands = ((await _rx_get(http, "approximateTerm.json", term=term, maxEntries=3)).get("approximateGroup")
             or {}).get("candidate") or []
    return (str(cands[0]["rxcui"]), False) if cands and cands[0].get("rxcui") else (None, False)


def _rx_concepts(data: dict, *ttys) -> list:
    """A related.json válaszból a megadott TTY-jú fogalmak ([{rxcui, name, tty}, ...])."""
    out = []
    for g in (data.get("relatedGroup") or {}).get("conceptGroup") or []:
        if not ttys or g.get("tty") in ttys:
            out += g.get("conceptProperties") or []
    return out


def _rx_class_names(data: dict, rxcui: str, class_types=None) -> list:
    """RxClass-válaszból a pontosan ehhez a fogalomhoz tartozó osztályok ('azonosító — név'); a kombinációs
    készítményekhez tartozó osztályokat (más rxcui) kihagyja."""
    seen = {}
    for item in (data.get("rxclassDrugInfoList") or {}).get("rxclassDrugInfo") or []:
        if str((item.get("minConcept") or {}).get("rxcui")) != rxcui:
            continue
        c = item.get("rxclassMinConceptItem") or {}
        if class_types and c.get("classType") not in class_types:
            continue
        if c.get("classId"):
            seen[c["classId"]] = c.get("className") or ""
    return [f"{cid} — {name}" if name else cid for cid, name in seen.items()]


def _rx_products(concepts: list, n_ingredients: int) -> tuple:
    """(márkanevek, készítmények) az SBD/SCD fogalmakból; csak a megfelelő hatóanyagszámúak."""
    brands, generics = {}, {}
    for c in concepts:
        name = c.get("name") or ""
        core = name.split(" [")[0]
        if core.count(" / ") != n_ingredients - 1:
            continue
        if c.get("tty") == "SBD" and " [" in name:
            brands[name.rsplit("[", 1)[1].rstrip("]").strip()] = None
        elif c.get("tty") == "SCD":
            generics[core] = None
    return sorted(brands, key=str.lower), sorted(generics, key=lambda s: (len(s), s.lower()))


@mcp.tool()
async def biomed_rxnorm(drug_name: str, limit: int = 8) -> str:
    """Gyógyszernév normalizálása az RxNorm-mal (NIH/NLM): hatóanyag, márkanevek, készítmények, ATC- és farmakológiai osztályok.

    Elírást és márkanevet is felismer (pl. 'ibuprofn', 'Advil'), és megadja a hozzá tartozó hatóanyagot.
    Az RxNorm az amerikai gyógyszernevezéktan: a márkanevek az USA-beliek, az uniós és magyar
    készítményekhez a biomed_ema_medicines és az OGYÉI-tooljai valók.

    Args:
        drug_name: Gyógyszer vagy hatóanyag neve angolul (pl. 'ibuprofen', 'Advil', 'ibuprofn')
        limit: Max készítmény az erősség/forma listában (1-20, default: 8)
    """
    term = re.sub(r"\s+", " ", str(drug_name or "")).strip()[:100]
    if len(term) < 2:
        return "❌ RxNorm: Adjon meg egy gyógyszer- vagy hatóanyagnevet angolul (pl. 'ibuprofen')."
    n = _clamp(limit, 1, 20)
    http = _http()

    try:
        rxcui, exact = await _rx_resolve(http, term)
        if rxcui is None:
            return f"Nincs találat a(z) '{term}' névre az RxNorm-ban."
        props = await _rx_properties(http, rxcui)
        if not props:
            return f"Nincs találat a(z) '{term}' névre az RxNorm-ban."

        tty = props.get("tty", "")
        if tty in ("IN", "MIN", "PIN"):
            subject, subject_name, subject_tty = rxcui, props.get("name", term), tty
        else:  # márkanév vagy konkrét készítmény → a hatóanyag (kombinációnál a kombináció)
            rel = _rx_concepts(await _rx_get(http, f"rxcui/{rxcui}/related.json", tty="IN MIN"), "MIN", "IN")
            pick = next((c for c in rel if c.get("tty") == "MIN"), None) or next(
                (c for c in rel if c.get("tty") == "IN"), None)
            if not pick:
                return f"A(z) '{term}' (RxCUI {rxcui}, {tty}) fogalomhoz nem találtam hatóanyagot az RxNorm-ban."
            subject, subject_name, subject_tty = str(pick["rxcui"]), pick.get("name", ""), pick["tty"]

        async def ingredient_names() -> list:
            if subject_tty != "MIN":
                return [subject_name]
            data = await _rx_get(http, f"rxcui/{subject}/related.json", tty="IN")
            return [c.get("name", "") for c in _rx_concepts(data, "IN")]

        ings, prods, atc, dm = await asyncio.gather(
            ingredient_names(),
            _rx_get(http, f"rxcui/{subject}/related.json", tty="SCD SBD"),
            _rx_get(http, "rxclass/class/byRxcui.json", rxcui=subject, relaSource="ATC"),
            _rx_get(http, "rxclass/class/byRxcui.json", rxcui=subject, relaSource="DAILYMED"),
        )
    except Exception as e:
        return _err(e, "RxNorm")

    brands, generics = _rx_products(_rx_concepts(prods, "SBD", "SCD"), max(len(ings), 1))
    atc_classes = _rx_class_names(atc, subject)[:RX_MAX_CLASSES]
    epc = _rx_class_names(dm, subject, {"EPC"})
    moa = _rx_class_names(dm, subject, {"MOA"})

    lines = [f"## 💊 RxNorm: '{term}'"]
    if not exact:
        lines.append(f"*Pontos egyezés nem volt, a legközelebbi találat: **{props.get('name', '?')}** — "
                     "ellenőrizze, hogy erre gondolt-e.*")
    lines.append(f"- **Felismert név**: {props.get('name', term)} (`{tty}`, RxCUI `{rxcui}`)")
    lines.append(f"- **Hatóanyag**: {' + '.join(i for i in ings if i) or subject_name} (RxCUI `{subject}`)")
    if atc_classes:
        lines.append("- **ATC-osztályok**: " + "; ".join(atc_classes))
    if epc:
        lines.append("- **Farmakológiai osztály (FDA EPC)**: " + "; ".join(epc[:RX_MAX_CLASSES]))
    if moa:
        lines.append("- **Hatásmechanizmus (MOA)**: " + "; ".join(moa[:RX_MAX_CLASSES]))
    if brands:
        more = f" (+{len(brands) - RX_MAX_BRANDS} további)" if len(brands) > RX_MAX_BRANDS else ""
        lines.append("- **Márkanevek (USA)**: " + ", ".join(brands[:RX_MAX_BRANDS]) + more)
    if generics:
        lines.append(f"\n### Készítmények (erősség, forma) — {min(n, len(generics))}/{len(generics)}\n")
        lines += [f"- {g}" for g in generics[:n]]
    lines.append(f"\n🔗 [RxNav](https://mor.nlm.nih.gov/RxNav/search?searchBy=RXCUI&searchTerm={subject})")
    lines.append("*Az RxNorm az amerikai gyógyszernevezéktan (NIH/NLM, közkincs): a márkanevek és készítmények az USA-ra "
                 "vonatkoznak; az uniós és magyar készítményekhez a biomed_ema_medicines és az OGYÉI-tool való.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 6: biomed_protein_structure — AlphaFold DB
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_protein_structure(uniprot_id: str) -> str:
    """AlphaFold prediktált fehérjeszerkezet lekérdezése.

    Args:
        uniprot_id: UniProt accession kód (pl. 'P00520', 'Q5VSL9')
    """
    uniprot_id = str(uniprot_id).strip().upper()
    if not UNIPROT_ACC_RE.fullmatch(uniprot_id):
        return "❌ AlphaFold DB: Érvénytelen UniProt accession (pl. 'P00520', 'Q5VSL9')."

    http = _http()
    try:
        resp = await http.get(f"{ALPHAFOLD_BASE}/prediction/{uniprot_id}")
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return _err(e, "AlphaFold DB")

    entries = data if isinstance(data, list) else [data]
    if not entries:
        return f"Nincs AlphaFold predikció a(z) `{uniprot_id}` fehérjéhez."

    lines = [f"## 🔮 AlphaFold: `{uniprot_id}`\n"]
    for entry in entries:
        plddt = entry.get("globalMetricValue") or entry.get("confidenceAvgLocalScore", "N/A")
        if isinstance(plddt, (int, float)):
            conf = "🟢 Nagyon magas" if plddt >= 90 else "🟡 Magas" if plddt >= 70 else "🟠 Közepes" if plddt >= 50 else "🔴 Alacsony"
        else:
            conf = "N/A"

        lines.append(f"### {entry.get('entryId', 'N/A')}")
        lines.append(f"- **Gén**: {entry.get('gene', 'N/A')} | **Organizmus**: {entry.get('organismScientificName', 'N/A')}")
        lines.append(f"- **pLDDT**: {plddt} — {conf}")
        if entry.get("pdbUrl"):
            lines.append(f"- 📥 [PDB]({entry['pdbUrl']})")
        if entry.get("cifUrl"):
            lines.append(f"- 📥 [mmCIF]({entry['cifUrl']})")
        lines.append(f"- 🔗 [AlphaFold](https://alphafold.ebi.ac.uk/entry/{uniprot_id})")
        lines.append("")

    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 14: biomed_clinical_trials — ClinicalTrials.gov (v2 API)
# ═══════════════════════════════════════════════════════════════════════════════

CTGOV_BASE = "https://clinicaltrials.gov/api/v2"

CT_STATUS_FILTERS = {
    "recruiting": "RECRUITING|NOT_YET_RECRUITING",
    "active": "RECRUITING|NOT_YET_RECRUITING|ENROLLING_BY_INVITATION|ACTIVE_NOT_RECRUITING",
    "completed": "COMPLETED",
    "all": None,
}
CT_STATUS_HU = {
    "RECRUITING": "🟢 Toborzás folyik", "NOT_YET_RECRUITING": "🟡 Toborzás még nem kezdődött",
    "ENROLLING_BY_INVITATION": "🟡 Csak meghívással", "ACTIVE_NOT_RECRUITING": "🔵 Aktív, toborzás lezárva",
    "COMPLETED": "⚪ Befejezett", "TERMINATED": "🔴 Idő előtt leállítva", "WITHDRAWN": "🔴 Visszavonva",
    "SUSPENDED": "🟠 Felfüggesztve", "UNKNOWN": "❔ Ismeretlen állapot",
}
CT_PHASE_HU = {"EARLY_PHASE1": "korai I.", "PHASE1": "I.", "PHASE2": "II.", "PHASE3": "III.",
               "PHASE4": "IV.", "NA": "n/a"}
CT_TYPE_HU = {"INTERVENTIONAL": "beavatkozásos", "OBSERVATIONAL": "megfigyeléses",
              "EXPANDED_ACCESS": "kiterjesztett hozzáférés"}
CT_FIELDS = ",".join([
    "NCTId", "BriefTitle", "OverallStatus", "Phase", "StudyType", "Condition", "InterventionName",
    "LeadSponsorName", "EnrollmentCount", "StartDate", "PrimaryCompletionDate", "LocationFacility",
    "LocationCity", "LocationCountry", "LocationStatus", "BriefSummary", "MinimumAge", "MaximumAge", "Sex",
])
CT_MAX_SITES = 5
CT_AGE_UNITS = {"year": "év", "month": "hónap", "week": "hét", "day": "nap", "hour": "óra"}


def _ct_age(value) -> str:
    """'18 Years' → '18 év' (ismeretlen formátumnál az eredeti szöveg)."""
    m = re.fullmatch(r"\s*(\d+)\s*([A-Za-z]+?)s?\s*", str(value or ""))
    return f"{m.group(1)} {CT_AGE_UNITS.get(m.group(2).lower(), m.group(2))}" if m else str(value or "")


def _ct_sites(locations: list, place: str) -> tuple:
    """A megadott helyre illő vizsgálati helyek (ország, város vagy intézmény szerint) és az összes száma."""
    place = place.strip().lower()
    if place:
        matching = [l for l in locations
                    if place in " ".join(str(l.get(k) or "") for k in ("country", "city", "facility")).lower()]
    else:
        matching = locations
    return matching, len(locations)


@mcp.tool()
async def biomed_clinical_trials(condition: str = "", intervention: str = "", country: str = "",
                                 status: str = "recruiting", limit: int = 5) -> str:
    """Klinikai vizsgálatok keresése a ClinicalTrials.gov-on (betegség és/vagy gyógyszer, ország szerint).

    Legalább a betegséget vagy a beavatkozást (gyógyszert) meg kell adni. Az eredmény tájékoztató
    lista, nem ajánlás: a részvételről a kezelőorvos és a vizsgálat kapcsolattartója dönt.

    Args:
        condition: Betegség vagy állapot angolul (pl. 'type 2 diabetes', 'breast cancer')
        intervention: Gyógyszer vagy beavatkozás angolul (pl. 'metformin')
        country: Ország, város vagy intézmény szűréshez (pl. 'Hungary', 'Budapest'); üres = bárhol
        status: 'recruiting' (default: toborzás folyik vagy hamarosan indul), 'active', 'completed' vagy 'all'
        limit: Max vizsgálatok száma (1-10, default: 5)
    """
    condition, intervention, country = (str(x or "").strip()[:200] for x in (condition, intervention, country))
    status = str(status).strip().lower()
    if not condition and not intervention:
        return ("❌ ClinicalTrials.gov: Adjon meg betegséget (condition) vagy gyógyszert (intervention), "
                "angolul (pl. condition='type 2 diabetes').")
    if status not in CT_STATUS_FILTERS:
        return "❌ ClinicalTrials.gov: ismeretlen státusz. Lehetséges értékek: " + ", ".join(CT_STATUS_FILTERS) + "."

    params = {"pageSize": _clamp(limit, 1, 10), "countTotal": "true", "fields": CT_FIELDS}
    if condition:
        params["query.cond"] = condition
    if intervention:
        params["query.intr"] = intervention
    if country:
        params["query.locn"] = country
    if CT_STATUS_FILTERS[status]:
        params["filter.overallStatus"] = CT_STATUS_FILTERS[status]

    http = _http()
    try:
        resp = await http.get(f"{CTGOV_BASE}/studies", params=params)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return _err(e, "ClinicalTrials.gov")

    studies = data.get("studies") or []
    what = " / ".join(x for x in (condition, intervention) if x)
    if not studies:
        return f"Nincs találat a(z) '{what}' keresésre a ClinicalTrials.gov-on" + (
            f" ({country})." if country else ".")

    total = data.get("totalCount", len(studies))
    lines = [f"## 🧪 Klinikai vizsgálatok: '{what}'" + (f" — {country}" if country else ""),
             f"*{total} találat ({status}), {len(studies)} megjelenítve*\n"]

    for st in studies:
        p = st.get("protocolSection") or {}
        ident, stat = p.get("identificationModule") or {}, p.get("statusModule") or {}
        design = p.get("designModule") or {}
        nct = ident.get("nctId", "")
        lines.append(f"### {ident.get('briefTitle') or nct or 'N/A'}")
        if nct:
            lines.append(f"🔗 [{nct}](https://clinicaltrials.gov/study/{nct})")

        phases = ", ".join(CT_PHASE_HU.get(x, x) for x in design.get("phases") or [])
        info = [CT_STATUS_HU.get(stat.get("overallStatus"), stat.get("overallStatus") or "N/A"),
                CT_TYPE_HU.get(design.get("studyType"), design.get("studyType") or "")]
        if phases:
            info.append(f"{phases} fázis")
        enroll = (design.get("enrollmentInfo") or {}).get("count")
        if enroll:
            info.append(f"{enroll:,} résztvevő".replace(",", " "))
        lines.append("- " + " · ".join(x for x in info if x))

        conds = (p.get("conditionsModule") or {}).get("conditions") or []
        if conds:
            lines.append(f"- **Betegség**: {', '.join(conds[:4])}")
        intrs = [i.get("name") for i in (p.get("armsInterventionsModule") or {}).get("interventions") or []
                 if i.get("name")]
        if intrs:
            lines.append(f"- **Beavatkozás**: {', '.join(intrs[:5])}")
        sponsor = ((p.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name")
        if sponsor:
            lines.append(f"- **Szponzor**: {sponsor}")
        start = (stat.get("startDateStruct") or {}).get("date")
        end = (stat.get("primaryCompletionDateStruct") or {}).get("date")
        if start or end:
            lines.append(f"- **Időszak**: {start or '?'} → {end or '?'} (elsődleges befejezés)")

        elig = p.get("eligibilityModule") or {}
        who = [x for x in (
            f"min. {_ct_age(elig['minimumAge'])}" if elig.get("minimumAge") else "",
            f"max. {_ct_age(elig['maximumAge'])}" if elig.get("maximumAge") else "",
            {"ALL": "nemtől függetlenül", "FEMALE": "csak nők", "MALE": "csak férfiak"}.get(elig.get("sex"), ""),
        ) if x]
        if who:
            lines.append(f"- **Résztvevők**: {', '.join(who)}")

        sites, n_all = _ct_sites((p.get("contactsLocationsModule") or {}).get("locations") or [], country)
        if sites:
            shown = "; ".join(
                (f"{s['facility']} ({s['city']})" if s.get("facility") and s.get("city")
                 else s.get("facility") or s.get("city") or "?")
                for s in sites[:CT_MAX_SITES])
            more = f" (+{len(sites) - CT_MAX_SITES} további)" if len(sites) > CT_MAX_SITES else ""
            label = f"Helyszínek ({country})" if country else "Helyszínek"
            lines.append(f"- **{label}**: {shown}{more}")
        elif n_all and country:
            lines.append(f"- **Helyszínek**: a(z) '{country}' helyszínek nem szerepelnek a kivonatban ({n_all} helyszín összesen)")

        summary = re.sub(r"\s+", " ", (p.get("descriptionModule") or {}).get("briefSummary") or "").strip()
        if len(summary) > 350:
            summary = summary[:350].rsplit(" ", 1)[0].rstrip(".,;: ") + " …"
        if summary:
            lines.append(f"\n> {summary}")
        lines.append("")

    lines.append("*A lista tájékoztató, nem ajánlás. A részvétel feltételeit (bevonási és kizárási kritériumok) "
                 "a vizsgálat oldalán és a kezelőorvossal kell egyeztetni. Forrás: ClinicalTrials.gov (NIH/NLM).*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 7: biomed_drug_adverse_events — OpenFDA
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_drug_adverse_events(drug_name: str, limit: int = 10) -> str:
    """Gyógyszer mellékhatások az OpenFDA FAERS adatbázisából.

    Args:
        drug_name: Gyógyszer neve angolul (pl. 'ibuprofen', 'metformin')
        limit: Max mellékhatások száma (1-25, default: 10)
    """
    http = _http()
    search = f'patient.drug.medicinalproduct:"{_fda_term(drug_name)}"'
    url = f"{OPENFDA_BASE}/drug/event.json"
    none_found = f"Nincs mellékhatás-adat a(z) '{drug_name}' gyógyszerhez."
    try:
        resp = await http.get(url, params={"search": search, "count": "patient.reaction.reactionmeddrapt.exact",
                                           "limit": _clamp(limit, 1, 25)})
        if resp.status_code == 404:          # az openFDA így jelzi a nulla találatot
            return none_found
        resp.raise_for_status()
        results = resp.json().get("results") or []
    except Exception as e:
        return _err(e, "OpenFDA")
    if not results:
        return none_found

    try:                                     # az arány alapja: a gyógyszert említő összes jelentés
        resp = await http.get(url, params={"search": search, "limit": 1})
        resp.raise_for_status()
        total = int(resp.json()["meta"]["results"]["total"])
    except Exception as e:
        logger.warning("OpenFDA jelentésszám: %s", type(e).__name__)
        total = 0

    lines = [f"## ⚠️ Mellékhatások: '{drug_name}'",
             f"*FDA FAERS — {total:,} jelentés említi a gyógyszert*\n" if total else "*FDA FAERS*\n"]
    for r in results:
        count = r.get("count", 0)
        line = f"- **{r.get('term', 'N/A')}**: {count:,}"
        if total:
            pct = min(count / total * 100, 100.0)
            filled = int(pct / 5)
            line += f" (`{'█' * filled}{'░' * (20 - filled)}` a jelentések {pct:.1f}%-ában)"
        lines.append(line)

    lines.append("\n*Jelentett események, nem bizonyított ok-okozat, és nem az előfordulás gyakorisága a szedők "
                 "között. Egy jelentés több eseményt is tartalmazhat.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 13: biomed_drug_label — OpenFDA gyógyszer-címke (javallat, ellenjavallat, kölcsönhatás)
# ═══════════════════════════════════════════════════════════════════════════════

# szakasz-kulcs → (openFDA-mezők preferencia szerint, magyar cím)
LABEL_SECTIONS = {
    "boxed_warning": (("boxed_warning",), "⛔ Kiemelt figyelmeztetés"),
    "indications": (("indications_and_usage",), "✅ Javallat"),
    "contraindications": (("contraindications",), "🚫 Ellenjavallat"),
    "interactions": (("drug_interactions",), "🔀 Gyógyszer-kölcsönhatások"),
    "warnings": (("warnings_and_cautions", "warnings"), "⚠️ Figyelmeztetések, óvintézkedések"),
}
LABEL_SUMMARY = ("boxed_warning", "indications", "contraindications", "interactions")
LABEL_SUMMARY_CHARS = 600
LABEL_SECTION_CHARS = 4000


def _label_text(label: dict, fields: tuple) -> str:
    """A címke megadott mezőinek első nem üres szövege, a szakaszcím nélkül, tömörített szóközökkel."""
    for field in fields:
        value = label.get(field)
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        if value and str(value).strip():
            text = re.sub(r"\s+", " ", str(value)).strip()
            # "7 DRUG INTERACTIONS Concomitant ..." → "Concomitant ..."
            return re.sub(r"^\d+(?:\.\d+)*\s+(?:[A-Z&,/-]+\s+)+(?=\S)", "", text)
    return ""


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(".,;: ") + " …"


def _label_date(value) -> str:
    v = str(value or "")
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}" if re.fullmatch(r"\d{8}", v) else "N/A"


@mcp.tool()
async def biomed_drug_label(drug_name: str, section: str = "summary") -> str:
    """Amerikai (FDA) gyógyszer-címke: javallat, ellenjavallat, gyógyszer-kölcsönhatások, figyelmeztetések.

    Az FDA-címke angol nyelvű és az USA-ban engedélyezett készítményre vonatkozik; az uniós vagy
    magyar alkalmazási előirat eltérhet (magyar adatlap: biomed_ogyei_search, biomed_ogyei_details).

    Args:
        drug_name: Hatóanyag vagy márkanév angolul (pl. 'warfarin', 'ibuprofen', 'Jantoven')
        section: 'summary' (default: rövid kivonat), vagy egy teljes szakasz:
                 'interactions', 'contraindications', 'indications', 'warnings', 'boxed_warning'
    """
    section = str(section).strip().lower()
    if section != "summary" and section not in LABEL_SECTIONS:
        return ("❌ OpenFDA címke: ismeretlen szakasz. Lehetséges értékek: summary, "
                + ", ".join(LABEL_SECTIONS) + ".")
    term = _fda_term(drug_name)
    if not term:
        return "❌ OpenFDA címke: Adjon meg egy hatóanyagot vagy márkanevet (pl. 'warfarin')."

    wanted = LABEL_SUMMARY if section == "summary" else (section,)
    http = _http()
    try:
        resp = await http.get(f"{OPENFDA_BASE}/drug/label.json", params={
            "search": f'openfda.generic_name:"{term}" OR openfda.brand_name:"{term}"',
            "sort": "effective_time:desc",
            "limit": 10,
        })
        if resp.status_code == 404:  # az openFDA így jelzi a nulla találatot
            return f"Nincs FDA-címke a(z) '{drug_name}' készítményhez."
        resp.raise_for_status()
        results = resp.json().get("results") or []
    except Exception as e:
        return _err(e, "OpenFDA címke")

    # A legfrissebb címke, amelyben van legalább egy kért szakasz.
    chosen = next((r for r in results
                   if any(_label_text(r, LABEL_SECTIONS[k][0]) for k in wanted)), None)
    if chosen is None:
        return f"A(z) '{drug_name}' FDA-címkéjében nincs ilyen szakasz ({section})."

    of = chosen.get("openfda") or {}
    brand = ", ".join(of.get("brand_name") or []) or drug_name
    generic = ", ".join(of.get("generic_name") or [])
    lines = [f"## 📄 FDA-címke: {brand}" + (f" ({generic})" if generic else "")]
    meta = [f"**Címke dátuma**: {_label_date(chosen.get('effective_time'))}"]
    if of.get("manufacturer_name"):
        meta.append(f"**Forgalmazó**: {of['manufacturer_name'][0]}")
    lines.append(" | ".join(meta) + "\n")

    limit = LABEL_SUMMARY_CHARS if section == "summary" else LABEL_SECTION_CHARS
    for key in wanted:
        fields, title = LABEL_SECTIONS[key]
        text = _label_text(chosen, fields)
        if not text:
            continue
        lines.append(f"### {title}\n")
        lines.append(_shorten(text, limit) + "\n")
    if section == "summary":
        lines.append("*Kivonat. Teljes szakasz: `section` = interactions, contraindications, "
                     "indications, warnings vagy boxed_warning.*")

    if chosen.get("set_id"):
        lines.append(f"🔗 [Teljes címke a DailyMed-en](https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={chosen['set_id']})")
    lines.append("*Forrás: FDA (openFDA), amerikai címke; az uniós vagy magyar előirat eltérhet.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 8: biomed_find_alternatives — ChEMBL
# ═══════════════════════════════════════════════════════════════════════════════

ALT_MAX_SHOWN = 15
ALT_MECH_LIMIT = 100       # célpontonként ennyi mechanizmus-rekordot kérünk (a nagy része kutatási vegyület)


def _max_phase(molecule: dict) -> float:
    try:
        return float(molecule.get("max_phase"))
    except (TypeError, ValueError):
        return -1.0


def _parent_id(molecule: dict) -> str:
    """A molekula szülő hatóanyagának ChEMBL-azonosítója (a sók a szülőre mutatnak)."""
    return str(((molecule or {}).get("molecule_hierarchy") or {}).get("parent_chembl_id") or "")


def _chembl_pick(molecules: list, query: str) -> dict:
    """A névvel pontosan egyező molekula (név, majd szinonima), ennek híján az első engedélyezett, végül az első."""
    q = str(query).strip().casefold()
    by_name = (m for m in molecules if str(m.get("pref_name") or "").casefold() == q)
    by_synonym = (m for m in molecules
                  if any(str(x.get("molecule_synonym") or "").casefold() == q for x in m.get("molecule_synonyms") or []))
    return (next(by_name, None)
            or max(by_synonym, key=_max_phase, default=None)
            or next((m for m in molecules if _max_phase(m) >= 4), molecules[0]))


async def _chembl_molecules(http, ids: list) -> dict:
    """Molekula-adatok kötegelve, azonosító szerint; hibánál üres dict (a hívó szűretlenre vált)."""
    ids = [i for i in dict.fromkeys(ids) if i]
    if not ids:
        return {}
    try:
        resp = await http.get(f"{CHEMBL_BASE}/molecule.json",
                              params={"molecule_chembl_id__in": ",".join(ids), "limit": len(ids)})
        resp.raise_for_status()
        return {m["molecule_chembl_id"]: m for m in resp.json().get("molecules", [])
                if m.get("molecule_chembl_id")}
    except Exception as e:
        logger.warning("ChEMBL molekula-adatok: %s", type(e).__name__)
        return {}


@mcp.tool()
async def biomed_find_alternatives(drug_name: str) -> str:
    """Azonos célpontú, engedélyezett gyógyszerek keresése a ChEMBL hatásmechanizmus-adatai alapján.

    FONTOS: az azonos célpont NEM jelent azonos hatóanyagot, és a lista nem helyettesítő vagy generikus
    gyógyszerek jegyzéke: a találatok eltérő hatással, mellékhatással, kölcsönhatással és adagolással
    bírhatnak. Valódi generikum ugyanaz a hatóanyag más gyártótól (ehhez: biomed_rxnorm,
    biomed_ema_medicines, biomed_ogyei_search). Gyógyszercsere csak orvosi vagy gyógyszerészi döntés lehet.

    Args:
        drug_name: Gyógyszer vagy hatóanyag neve (pl. 'ibuprofen', 'omeprazole')
    """
    http = _http()

    try:
        resp = await http.get(f"{CHEMBL_BASE}/molecule/search.json", params={"q": drug_name, "limit": 10})
        resp.raise_for_status()
        molecules = resp.json().get("molecules", [])
    except Exception as e:
        return _err(e, "ChEMBL")

    if not molecules:
        return f"Nem található a(z) '{drug_name}' a ChEMBL-ben."

    original = _chembl_pick(molecules, drug_name)
    orig_id = original.get("molecule_chembl_id", "")
    orig_name = original.get("pref_name") or drug_name

    try:
        resp = await http.get(f"{CHEMBL_BASE}/mechanism.json", params={"molecule_chembl_id": orig_id, "limit": 5})
        resp.raise_for_status()
        mechs = resp.json().get("mechanisms", [])
    except Exception as e:
        return _err(e, "ChEMBL")

    target_ids = list(dict.fromkeys(m["target_chembl_id"] for m in mechs if m.get("target_chembl_id")))

    lines = [f"## 💊 Azonos célpontú gyógyszerek: '{orig_name}' (`{orig_id}`)"]
    if original.get("atc_classifications"):
        lines.append(f"**ATC**: {', '.join(original['atc_classifications'])}")

    if not target_ids:
        lines.append("\n⚠️ Nem találtam célpont-információt.")
        lines.append(MEDICAL_DISCLAIMER)
        return "\n".join(lines)

    lines.append(f"**Célpont(ok)**: {', '.join(target_ids)}\n")

    seen = set()
    alts = []
    failed_targets = 0
    for tid in target_ids[:3]:
        try:
            resp = await http.get(f"{CHEMBL_BASE}/mechanism.json",
                                  params={"target_chembl_id": tid, "limit": ALT_MECH_LIMIT})
            resp.raise_for_status()
            for m in resp.json().get("mechanisms", []):
                mid = m.get("molecule_chembl_id", "")
                if mid and mid != orig_id and mid not in seen:
                    seen.add(mid)
                    alts.append(m)
        except Exception as e:
            logger.warning("ChEMBL alternatívák (%s): %s", tid, type(e).__name__)
            failed_targets += 1
            continue

    if failed_targets:
        lines.append(f"⚠️ {failed_targets} célpont lekérdezése nem sikerült, a lista hiányos lehet.\n")

    # A mechanizmus-rekordok többsége kutatási vegyület vagy ugyanazon hatóanyag sója: a molekula
    # adataiból (fejlesztési fázis, szülő hatóanyag) csak az engedélyezett, különböző hatóanyagokat
    # tartjuk meg, soronként egyet.
    details: dict = {}
    if alts:
        details = await _chembl_molecules(http, [a["molecule_chembl_id"] for a in alts])

    if alts and details:
        orig_parent = _parent_id(original) or orig_id
        parent_of = {a["molecule_chembl_id"]: _parent_id(details.get(a["molecule_chembl_id"], {}))
                     or a["molecule_chembl_id"] for a in alts}
        missing = [p for p in dict.fromkeys(parent_of.values()) if p not in details]
        parents = dict(details)
        parents.update(await _chembl_molecules(http, missing))

        groups: dict = {}          # szülő azonosító -> az első mechanizmus-rekord
        not_approved = same_substance = 0
        for a in alts:
            mol = a["molecule_chembl_id"]
            pid = parent_of[mol]
            if pid in (orig_id, orig_parent):
                same_substance += 1          # az eredeti gyógyszer más sója
                continue
            info = parents.get(pid) or details.get(mol) or {}
            if _max_phase(info) < 4:
                not_approved += 1
                continue
            groups.setdefault(pid, (a, info))

        if groups:
            lines.append(f"### Azonos célpontú engedélyezett gyógyszerek ({len(groups)})\n")
            for pid, (a, info) in list(groups.items())[:ALT_MAX_SHOWN]:
                name = info.get("pref_name") or pid
                lines.append(f"- **{name}** (`{pid}`) — "
                             f"{a.get('mechanism_of_action', 'N/A')} ({a.get('action_type', '')})")
            if len(groups) > ALT_MAX_SHOWN:
                lines.append(f"- … és még {len(groups) - ALT_MAX_SHOWN}")
        else:
            lines.append("Nem találtam azonos célpontú engedélyezett gyógyszert.")
        notes = []
        if not_approved:
            notes.append(f"{not_approved} még nem engedélyezett (kutatási) vegyület")
        if same_substance:
            notes.append(f"{same_substance} az eredeti hatóanyag más sója")
        merged = len(alts) - len(groups) - not_approved - same_substance
        if merged:
            notes.append(f"{merged} további só összevonva a szülő hatóanyaggal")
        if notes:
            lines.append("\n*Kimaradt vagy összevonva: " + "; ".join(notes) + ".*")
    elif alts:
        lines.append(f"⚠️ A molekulák nevét és fejlesztési fázisát nem sikerült lekérni, ezért a lista "
                     f"szűretlen ({len(alts)} molekula, köztük kutatási vegyületek is):\n")
        for a in alts[:ALT_MAX_SHOWN]:
            lines.append(f"- `{a['molecule_chembl_id']}` — {a.get('mechanism_of_action', 'N/A')} ({a.get('action_type', '')})")
    else:
        lines.append("Nem találtam azonos célpontú molekulákat.")

    lines.append("\n*Az azonos célpont nem azonos hatóanyag: ez nem helyettesítő- vagy generikus-lista. Valódi "
                 "generikumhoz a biomed_rxnorm, biomed_ema_medicines vagy biomed_ogyei_search használható; "
                 "gyógyszercsere csak orvosi vagy gyógyszerészi döntés.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 9: biomed_drug_info — Open Targets
# ═══════════════════════════════════════════════════════════════════════════════

OT_STAGES = {  # Open Targets klinikai szakasz → (rang, jel, magyar név)
    "APPROVAL": (7, "✅", "engedélyezett"), "PREAPPROVAL": (6, "📋", "engedélyezés alatt"),
    "PHASE_3": (5, "📋", "III. fázis"), "PHASE_2_3": (4, "📋", "II/III. fázis"), "PHASE_2": (3, "🧪", "II. fázis"),
    "PHASE_1_2": (2, "⚗️", "I/II. fázis"), "PHASE_1": (1, "⚗️", "I. fázis"),
    "EARLY_PHASE_1": (0, "⚗️", "korai I. fázis"),
}


def _ot_stage(value) -> tuple:
    return OT_STAGES.get(value, (-1, "❓", str(value or "ismeretlen").replace("_", " ").lower()))


@mcp.tool()
async def biomed_drug_info(drug_name: str) -> str:
    """Gyógyszer részletes információi az Open Targets-ből (indikációk, mechanizmus, visszavonás).

    Args:
        drug_name: Gyógyszer neve angolul (pl. 'warfarin', 'metformin')
    """
    http = _http()

    async def graphql(query: str, variables: dict) -> dict:
        resp = await http.post(OPENTARGETS_GQL, json={"query": query, "variables": variables})
        resp.raise_for_status()
        return resp.json().get("data") or {}

    try:
        hits = ((await graphql(
            """query($q:String!){search(queryString:$q,entityNames:["drug"],page:{index:0,size:3}){hits{id name}}}""",
            {"q": drug_name})).get("search") or {}).get("hits") or []
        if not hits:
            return f"Nincs találat a(z) '{drug_name}' gyógyszerre."
        d = (await graphql(
            """query($id:String!){drug(chemblId:$id){id name description drugType maximumClinicalStage drugWarnings{warningType year description toxicityClass}mechanismsOfAction{rows{mechanismOfAction actionType targets{approvedSymbol}}}indications{count rows{disease{name}maxClinicalStage}}}}""",
            {"id": hits[0]["id"]})).get("drug")
    except Exception as e:
        return _err(e, "Open Targets")

    if not d:
        return "Nem sikerült részletes adatokat lekérni."

    lines = [f"## 💊 {d.get('name') or drug_name}"]
    lines.append(f"**ChEMBL**: `{d.get('id', '?')}` | **Típus**: {d.get('drugType', '?')} | "
                 f"**Legmagasabb szakasz**: {_ot_stage(d.get('maximumClinicalStage'))[2]}")

    warnings = d.get("drugWarnings") or []
    for kind, title in (("Withdrawn", "⚠️ **VISSZAVONVA** (egy vagy több országban)"),
                        ("Black Box Warning", "⛔ **Kiemelt (black box) figyelmeztetés**")):
        found = [w for w in warnings if w.get("warningType") == kind]
        if not found:
            continue
        years = [w["year"] for w in found if w.get("year")]
        classes = ", ".join(dict.fromkeys(w["toxicityClass"] for w in found if w.get("toxicityClass")))
        reason = next((w["description"] for w in found if w.get("description")), "")
        lines.append(title + (f", {min(years)}" if years else "") + (f" — {classes}" if classes else "")
                     + (f": {reason}" if reason else ""))

    desc = d.get("description") or ""
    if desc:
        lines.append(f"\n> {desc[:500]}{'...' if len(desc) > 500 else ''}\n")

    moa = (d.get("mechanismsOfAction") or {}).get("rows") or []
    if moa:
        lines.append("### Hatásmechanizmusok\n")
        for m in moa:
            targets = ", ".join(t.get("approvedSymbol", "?") for t in m.get("targets") or [])
            lines.append(f"- **{m.get('mechanismOfAction', '?')}** [{m.get('actionType', '')}] → {targets or 'N/A'}")
        lines.append("")

    ind_data = d.get("indications") or {}
    indications = sorted(ind_data.get("rows") or [], key=lambda r: -_ot_stage(r.get("maxClinicalStage"))[0])
    if indications:
        lines.append(f"### Indikációk ({ind_data.get('count', len(indications))}, az engedélyezettek elöl)\n")
        for ind in indications[:15]:
            _, icon, label = _ot_stage(ind.get("maxClinicalStage"))
            lines.append(f"- {icon} **{(ind.get('disease') or {}).get('name', '?')}** ({label})")
        lines.append("")

    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 10: biomed_ogyei_search — OGYÉI magyar gyógyszeradatbázis
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_ogyei_search(query: str, limit: int = 20) -> str:
    """Gyógyszer keresés az OGYÉI magyar gyógyszeradatbázisban.

    Args:
        query: Gyógyszernév, hatóanyag, vagy ATC kód (pl. 'Algoflex', 'ibuprofen', 'M01AE01')
        limit: Max találatok (1-40, default: 20)
    """
    http = _http()

    # Step 1: Get CSRF token and session cookie
    try:
        page_resp = await http.get(f"{OGYEI_BASE}/gyogyszeradatbazis/")
        page_resp.raise_for_status()
        page_html = page_resp.text
    except Exception as e:
        return _err(e, "OGYÉI")

    csrf_match = re.search(r'name="csrft"\s+value="([^"]+)"', page_html)
    if not csrf_match:
        return "❌ OGYÉI: Nem sikerült CSRF tokent kinyerni."
    csrf = csrf_match.group(1)

    # Step 2: Search with freetext
    try:
        cookies = {c.name: c.value for c in page_resp.cookies.jar}
        search_resp = await http.get(f"{OGYEI_BASE}/index.php", params={
            "csrft": csrf,
            "url": "gyogyszeradatbazis",
            "action": "process",
            "ordering": "name_str",
            "freetext": query,
        }, cookies=cookies)
        search_resp.raise_for_status()
    except Exception as e:
        return _err(e, "OGYÉI keresés")

    # Step 3: Parse results HTML
    soup = BeautifulSoup(search_resp.text, "html.parser")

    count_span = soup.find("span", class_="filter__result-count")
    total_text = count_span.get_text(strip=True) if count_span else ""

    result_rows = soup.find_all("div", class_="table__line")
    if not result_rows:
        return f"Nincs találat a(z) '{query}' keresésre az OGYÉI-ben."

    lines = [f"## 🇭🇺 OGYÉI találatok: '{query}'"]
    if total_text:
        lines.append(f"*{total_text}*\n")

    for row in result_rows[:_clamp(limit, 1, 40)]:
        cells = row.find_all("div", class_="cell")
        if len(cells) < 5:
            continue

        link_tag = cells[0].find("a")
        name = link_tag.get_text(strip=True) if link_tag else cells[0].get_text(strip=True)
        item_id = ""
        if link_tag and "item=" in link_tag.get("href", ""):
            m = re.search(r"item=(\d{1,10})", link_tag["href"])
            item_id = m.group(1) if m else ""

        agent = cells[1].get_text(strip=True)
        atc = cells[2].get_text(strip=True)
        holder = cells[3].get_text(strip=True)
        status = cells[4].get_text(strip=True).replace("\n", " ").strip()
        # Clean up: remove the "..." button text
        status = re.sub(r'\s*\.\.\.\s*$', '', status).strip()

        lines.append(f"### {name}")
        lines.append(f"- **Hatóanyag**: {agent}")
        lines.append(f"- **ATC**: {atc} | **Forgalmazó**: {holder} | **Státusz**: {status}")
        if item_id:
            lines.append(f"- 🔗 [Részletek](https://ogyei.gov.hu/gyogyszeradatbazis&action=show_details&item={item_id}) | `item_id: {item_id}`")
        lines.append("")

    lines.append("*Használja a `biomed_ogyei_details` toolt az item_id-vel a részletes adatokért.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 11: biomed_ogyei_details — OGYÉI részletek
# ═══════════════════════════════════════════════════════════════════════════════

@mcp.tool()
async def biomed_ogyei_details(item_id: str) -> str:
    """OGYÉI gyógyszer részletes adatlapja (hatóanyag, forgalmazó, kiszerelések, betegtájékoztató).

    Args:
        item_id: OGYÉI item azonosító (pl. '19165') — a biomed_ogyei_search eredményéből
    """
    item_id = str(item_id).strip()
    if not re.fullmatch(r"\d{1,10}", item_id):
        return "❌ OGYÉI: Érvénytelen item_id (csak számjegyeket tartalmazhat, pl. '19165')."

    http = _http()

    try:
        resp = await http.get(f"{OGYEI_BASE}/gyogyszeradatbazis&action=show_details&item={item_id}")
        resp.raise_for_status()
    except Exception as e:
        return _err(e, "OGYÉI részletek")

    soup = BeautifulSoup(resp.text, "html.parser")

    # Title
    title_tag = soup.find("h3", class_="gy-content__title")
    title = title_tag.get_text(strip=True) if title_tag else f"OGYÉI #{item_id}"

    lines = [f"## 🇭🇺 {title}\n"]

    # Key-value fields from top table
    top_table = soup.find("div", class_="gy-content__top-table")
    if top_table:
        for row in top_table.find_all("div", class_="top-table__line"):
            label_tag = row.find("span", class_="line__title")
            value_tag = row.find("span", class_="line__desc")
            if label_tag and value_tag:
                label = label_tag.get_text(strip=True)
                value = value_tag.get_text(strip=True)
                if value:
                    lines.append(f"- **{label}**: {value}")

    lines.append("")

    # Documents (PIL, SmPC)
    doc_links = soup.find_all("a", href=re.compile(r"/kiseroirat/"))
    if doc_links:
        lines.append("### Dokumentumok\n")
        for link in doc_links:
            href = link.get("href", "")
            text = link.get_text(strip=True)
            if not href.startswith("http"):
                href = f"https://ogyei.gov.hu{href}"
            lines.append(f"- 📄 [{text}]({href})")
        lines.append("")

    # Allergen content tables (lactose, gluten, benzoate)
    allergen_tables = soup.find_all("table")
    for table in allergen_tables:
        caption = table.find("caption")
        if caption:
            cap_text = caption.get_text(strip=True)
            if any(kw in cap_text.lower() for kw in ("laktóz", "búza", "benzoát", "allergén")):
                lines.append(f"### {cap_text}\n")
                for tr in table.find_all("tr")[1:]:  # skip header
                    tds = tr.find_all("td")
                    if tds:
                        lines.append(f"- {' | '.join(td.get_text(strip=True) for td in tds)}")
                lines.append("")

    # Substitutability section
    subst_section = soup.find("div", class_=re.compile(r"helyettesit"))
    if not subst_section:
        # Try finding by text
        for h in soup.find_all(["h3", "h4"]):
            if "helyettesít" in h.get_text().lower():
                subst_section = h.find_next("div")
                break
    if subst_section:
        lines.append("### Helyettesíthetőség\n")
        lines.append(subst_section.get_text(strip=True)[:500])
        lines.append("")

    # Pack sizes table
    pack_tables = soup.find_all("div", class_=re.compile(r"kiszerel"))
    if not pack_tables:
        for h in soup.find_all(["h3", "h4"]):
            if "kiszerelés" in h.get_text().lower():
                pack_tables = [h.find_next("div")]
                break
    for pt in pack_tables:
        if pt:
            pack_rows = pt.find_all("div", class_="table__line")
            if pack_rows:
                lines.append("### Kiszerelések\n")
                for pr in pack_rows[:10]:
                    cells = pr.find_all("div", class_="cell")
                    if cells:
                        lines.append(f"- {' | '.join(c.get_text(strip=True) for c in cells[:4])}")
                lines.append("")

    lines.append(f"🔗 [Teljes adatlap az OGYÉI-n](https://ogyei.gov.hu/gyogyszeradatbazis&action=show_details&item={item_id})")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 12: biomed_symptom_search — Human Phenotype Ontology (HPO)
# ═══════════════════════════════════════════════════════════════════════════════

MAX_SYMPTOMS = 5


def _hpo_link(disease_id: str) -> str:
    """Orphanet- vagy OMIM-hivatkozás a betegségazonosítóhoz (más adatbázisnál üres)."""
    prefix, _, number = disease_id.partition(":")
    if not number.isdigit():
        return ""
    if prefix == "ORPHA":
        return f" — [Orphanet](https://www.orpha.net/en/disease/detail/{number})"
    if prefix == "OMIM":
        return f" — [OMIM](https://omim.org/entry/{number})"
    return ""


HPO_SEARCH_LIMIT = 100


def _hpo_exact(terms: list, forms: set):
    """A pontos névvel, ennek híján a pontos szinonimával egyező fogalom (kisbetűsen), vagy None."""
    for t in terms:
        if str(t.get("name") or "").lower() in forms:
            return t
    for t in terms:
        if forms & {str(x).lower() for x in t.get("synonyms") or []}:
            return t
    return None


async def _hpo_find_term(http: httpx.AsyncClient, text: str):
    """A tünet szövegéhez a legjobb HPO-fogalmat adja vissza ((id, név) vagy None).

    A HPO-keresés rangsora rövid szavaknál a szűkebb fogalmat teszi előre (a 'seizure' első találata a
    'Seizure precipitated by febrile infection', a sima 'Seizure' az első 100-ban sincs). Ezért a pontos
    név- vagy szinonima-egyezés nyer; ha nincs, az egyes/többes számú alakkal is keres ('seizures'), és
    csak végül marad az első találat."""
    t = text.strip()
    variant = t[:-1] if t.lower().endswith("s") else t + "s"
    forms = {t.lower(), variant.lower()}
    first = None
    for q in (t, variant):
        resp = await http.get(f"{HPO_BASE}/hp/search", params={"q": q, "limit": HPO_SEARCH_LIMIT})
        resp.raise_for_status()
        terms = resp.json().get("terms") or []
        if first is None and terms:
            first = terms[0]
        hit = _hpo_exact(terms, forms)
        if hit:
            return (hit["id"], hit["name"])
    return (first["id"], first["name"]) if first else None


async def _hpo_diseases(http: httpx.AsyncClient, term_id: str) -> list:
    resp = await http.get(f"{HPO_BASE}/network/annotation/{term_id}")
    resp.raise_for_status()
    return resp.json().get("diseases") or []


@mcp.tool()
async def biomed_symptom_search(symptoms: str, limit: int = 10) -> str:
    """Tünetek alapján betegségek keresése a Human Phenotype Ontology-ból (HPO).

    FONTOS: a HPO elsősorban ritka és öröklődő betegségekre (Orphanet, OMIM) tartalmaz
    tünet-annotációt; gyakori betegségeknél (pl. influenza, megfázás) nem ad találatot.
    Több tünetnél a betegségeket azon tünetek száma szerint rangsorolja, amelyek rájuk illenek.

    Args:
        symptoms: Tünetek angolul, vesszővel elválasztva (pl. 'fever, joint pain, rash'); legfeljebb 5
        limit: Max betegségek száma (1-25, default: 10)
    """
    parts = []
    for p in re.split(r"[,;\n]", str(symptoms)):
        p = p.strip()
        if p and p.lower() not in [x.lower() for x in parts]:
            parts.append(p)
    parts = parts[:MAX_SYMPTOMS]
    if not parts:
        return "❌ HPO: Adjon meg legalább egy tünetet angolul, vesszővel elválasztva (pl. 'fever, joint pain')."

    http = _http()
    try:
        found = await asyncio.gather(*[_hpo_find_term(http, p) for p in parts])
    except Exception as e:
        return _err(e, "HPO")

    terms, unmatched = {}, []
    for text, hit in zip(parts, found):
        if hit:
            terms[hit[0]] = hit[1]
        else:
            unmatched.append(text)
    if not terms:
        return f"Nem találtam HPO-fogalmat a(z) '{', '.join(parts)}' tünetekre. Próbálja angolul, egyszerűbb szavakkal."

    try:
        annotations = await asyncio.gather(*[_hpo_diseases(http, tid) for tid in terms])
    except Exception as e:
        return _err(e, "HPO")

    diseases: dict = {}
    for (tid, tname), items in zip(terms.items(), annotations):
        for d in items:
            entry = diseases.setdefault(d["id"], {"name": d.get("name") or d["id"], "matched": []})
            entry["matched"].append(tname)

    lines = ["## 🩺 Tünet alapú keresés (HPO)\n", "**Felismert tünetek**: " + ", ".join(
        f"{n} (`{i}`)" for i, n in terms.items())]
    if unmatched:
        lines.append("**Nem felismert**: " + ", ".join(unmatched))
    lines.append("")

    if not diseases:
        lines.append("Egyik felismert tünethez sem tartozik betegség-annotáció a HPO-ban.")
    else:
        ranked = sorted(diseases.items(), key=lambda kv: (-len(kv[1]["matched"]), kv[1]["name"]))
        top = ranked[:_clamp(limit, 1, 25)]
        lines.append(f"### Betegségek ({len(diseases)} összesen, {len(top)} megjelenítve)\n")
        for did, d in top:
            lines.append(f"- **{d['name']}** (`{did}`){_hpo_link(did)}")
            if len(terms) > 1:
                lines.append(f"  - illeszkedik: {len(d['matched'])}/{len(terms)} — {', '.join(d['matched'])}")
        if len(terms) == 1:
            lines.append("\n*Egyetlen tünetnél nincs rangsor; több tünet megadása szűkíti a listát.*")

    lines.append("\n*A HPO főként ritka és öröklődő betegségeket ír le; a találat nem diagnózis, "
                 "csak kiindulópont az orvosi beszélgetéshez. Forrás: Human Phenotype Ontology (hpo.jax.org).*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# Landing page
# ═══════════════════════════════════════════════════════════════════════════════

def _build_landing(lang: str) -> str:
    hu = lang == "hu"
    return f"""<!DOCTYPE html>
<html lang="{'hu' if hu else 'en'}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{'BioMedMCP — Adatokon alapuló diagnózis-segítő és felkészítés az orvosi beszélgetésre' if hu else 'BioMedMCP — Data-Backed Diagnostic Support and Doctor-Visit Preparation'}</title>
<meta name="description" content="{'A chatbotod adatok nélkül találgat. A BioMedMCP 16 orvosi adatbázissal ruházza fel — diagnózis-segítő, felkészítés az orvosi beszélgetésre, tünetkereső, klinikai vizsgálatok, gyógyszertájékoztató, tudományos irodalom, egy kattintással.' if hu else 'Your chatbot is guessing without data. BioMedMCP equips it with 16 medical databases — diagnostic support, preparation for your doctor visit, symptom lookup, clinical trials, drug info, scientific literature, one click setup.'}">
<meta name="keywords" content="{'gyógyszer kereső, mellékhatások, hatóanyag, orvosi adatbázis, MCP szerver, ChatGPT orvosi, Claude orvosi, informált beteg, OGYÉI, ChEMBL, PubMed' if hu else 'drug search, side effects, active ingredients, medical database, MCP server, ChatGPT medical, Claude medical, informed patient, ChEMBL, PubMed, OpenFDA'}">
<meta property="og:title" content="BioMedMCP — {'Felkészült páciens asszisztens' if hu else 'Informed Patient Assistant'}">
<meta property="og:description" content="{'16 orvosi adatbázis a chatbotodban. Diagnózis-segítő és felkészítés az orvosi beszélgetésre, nem találgatás.' if hu else '16 medical databases in your chatbot. Diagnostic support and doctor-visit preparation, not guesswork.'}">
<meta property="og:type" content="website">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
<style>
  :root {{
    --primary: #10b981;
    --primary-dim: rgba(16, 185, 129, 0.15);
    --accent-blue: #3b82f6;
    --accent-purple: #8b5cf6;
    --bg: #050505;
    --bg-card: rgba(10, 10, 10, 0.7);
    --text: #f0f0f0;
    --text-dim: #a0a0a0;
    --border: rgba(255, 255, 255, 0.06);
  }}
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: 'Inter', -apple-system, sans-serif; background: var(--bg); color: var(--text); min-height: 100vh; overflow-x: hidden; }}
  .ambient {{ position: fixed; top: 0; left: 0; width: 100%; height: 100%; z-index: 0; pointer-events: none; overflow: hidden; }}
  .orb {{ position: absolute; border-radius: 50%; filter: blur(120px); opacity: 0.2; animation: f 14s ease-in-out infinite alternate; }}
  .orb-1 {{ background: var(--primary); width: 600px; height: 600px; top: -200px; left: -200px; }}
  .orb-2 {{ background: var(--accent-blue); width: 500px; height: 500px; bottom: -150px; right: -150px; animation-delay: 4s; }}
  .orb-3 {{ background: var(--accent-purple); width: 350px; height: 350px; top: 40%; left: 50%; opacity: 0.12; animation-delay: 7s; }}
  @keyframes f {{ 0%{{transform:translate(0,0) scale(1)}} 50%{{transform:translate(30px,-40px) scale(1.05)}} 100%{{transform:translate(-20px,20px) scale(.97)}} }}
  .content {{ position: relative; z-index: 1; display: flex; flex-direction: column; align-items: center; padding: 3rem 1.5rem 2rem; min-height: 100vh; }}
  .lang-switch {{ position: absolute; top: 1.2rem; right: 1.5rem; }}
  .lang-switch a {{ color: var(--text-dim); text-decoration: none; font-size: .8rem; padding: .3rem .6rem; border: 1px solid var(--border); border-radius: 6px; transition: all .2s; }}
  .lang-switch a:hover {{ color: var(--primary); border-color: rgba(16,185,129,.3); }}
  .hero {{ text-align: center; max-width: 720px; margin-bottom: 2.5rem; }}
  .hero h1 {{ font-size: 2.6rem; font-weight: 800; letter-spacing: -0.03em; background: linear-gradient(135deg, #059669, var(--primary), var(--accent-blue)); -webkit-background-clip: text; -webkit-text-fill-color: transparent; margin-bottom: 0.8rem; line-height: 1.15; }}
  .hero .tagline {{ font-size: 1.2rem; color: var(--text); font-weight: 500; margin-bottom: 1rem; line-height: 1.5; }}
  .hero .sub {{ font-size: 0.95rem; color: var(--text-dim); line-height: 1.8; font-weight: 300; max-width: 600px; margin: 0 auto; }}
  .hero .disclaimer {{ display: inline-block; font-size: 0.75rem; color: #ef4444; margin-top: 1.2rem; font-weight: 500; padding: .3rem .8rem; border: 1px solid rgba(239,68,68,.2); border-radius: 999px; background: rgba(239,68,68,.06); }}
  .badges {{ display: flex; gap: 0.4rem; flex-wrap: wrap; justify-content: center; margin-top: 1.2rem; }}
  .badges span {{ background: var(--primary-dim); padding: 0.25rem 0.7rem; border-radius: 999px; font-size: 0.75rem; color: var(--primary); border: 1px solid rgba(16,185,129,0.15); font-weight: 500; }}
  .problem {{ max-width: 720px; width: 100%; margin-bottom: 2.5rem; text-align: center; }}
  .problem h2 {{ font-size: 1.3rem; font-weight: 700; margin-bottom: 1rem; }}
  .problem .steps {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 1rem; text-align: left; }}
  .step {{ background: var(--bg-card); border: 1px solid var(--border); border-radius: 14px; padding: 1.2rem; }}
  .step .num {{ font-size: 1.8rem; font-weight: 800; color: var(--primary); opacity: .4; margin-bottom: .3rem; }}
  .step h3 {{ font-size: .9rem; font-weight: 600; margin-bottom: .3rem; }}
  .step p {{ font-size: .8rem; color: var(--text-dim); line-height: 1.5; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 1.2rem; max-width: 960px; width: 100%; margin-bottom: 2.5rem; }}
  .card {{ background: var(--bg-card); backdrop-filter: blur(16px); border: 1px solid var(--border); border-radius: 16px; padding: 1.4rem; position: relative; overflow: hidden; transition: border-color .3s; }}
  .card::before {{ content: ''; position: absolute; top: 0; left: 0; right: 0; height: 1px; background: linear-gradient(90deg, transparent, rgba(255,255,255,.06), transparent); }}
  .card:hover {{ border-color: rgba(16,185,129,.25); }}
  .card h3 {{ font-size: 1rem; font-weight: 600; margin-bottom: .4rem; }}
  .card p {{ font-size: .82rem; color: var(--text-dim); margin-bottom: .8rem; line-height: 1.5; }}
  .card code {{ display: block; background: rgba(0,0,0,.5); padding: .65rem; border-radius: 8px; font-size: .7rem; color: var(--primary); word-break: break-all; margin-bottom: .7rem; max-height: 110px; overflow-y: auto; white-space: pre-wrap; border: 1px solid var(--border); }}
  .btn {{ display: block; width: 100%; padding: .5rem; border-radius: 8px; font-size: .82rem; font-weight: 500; border: none; cursor: pointer; background: linear-gradient(135deg, var(--primary), #059669); color: #050505; transition: opacity .2s; text-align: center; }}
  .btn:hover {{ opacity: .85; }}
  .btn.copied {{ background: var(--accent-blue); color: white; }}
  .tools {{ max-width: 720px; width: 100%; margin-bottom: 2rem; background: var(--bg-card); backdrop-filter: blur(16px); border: 1px solid var(--border); border-radius: 16px; padding: 1.5rem; }}
  .tools h2 {{ font-size: 1.1rem; font-weight: 600; margin-bottom: .6rem; }}
  .tools .tools-intro {{ font-size: .85rem; color: var(--text-dim); line-height: 1.6; margin-bottom: 1rem; }}
  .tools table {{ width: 100%; border-collapse: collapse; font-size: .82rem; }}
  .tools td, .tools th {{ padding: .45rem .6rem; border-bottom: 1px solid var(--border); text-align: left; }}
  .tools th {{ color: var(--text-dim); font-weight: 400; font-size: .75rem; text-transform: uppercase; letter-spacing: .05em; }}
  .tools td:first-child {{ color: var(--primary); font-family: 'SF Mono','Fira Code',monospace; font-size: .75rem; overflow-wrap: anywhere; }}
  .cat {{ color: var(--text-dim); font-size: .7rem; font-weight: 600; text-transform: uppercase; letter-spacing: .06em; padding-top: .8rem; }}
  footer {{ color: rgba(255,255,255,.25); font-size: .72rem; margin-top: auto; padding: 2rem 0 1rem; text-align: center; line-height: 1.6; }}
  @media (max-width: 600px) {{ .hero h1 {{ font-size: 1.7rem; }} .cards,.problem .steps {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<div class="ambient"><div class="orb orb-1"></div><div class="orb orb-2"></div><div class="orb orb-3"></div></div>
<div class="content">
<div class="lang-switch">
  <a href="?lang={'en' if hu else 'hu'}">{'English' if hu else 'Magyar'}</a>
</div>

<div class="hero">
  <h1>BioMedMCP</h1>
  <p class="tagline">{'Adatokon alapuló válaszok a tüneteire. Segít megérteni, mi történhet — kizárni, ami valószínűtlen — és felkészülten menni orvoshoz.' if hu else 'Data-driven answers to your symptoms. Understand what may be happening — rule out what is unlikely — and see your doctor prepared.'}</p>
  <p class="sub">{'Ha egészségügyi kérdésünk van, egyre gyakrabban fordulunk chatbotokhoz. De a chatbot önmagában — adatok nélkül — találgat. A BioMedMCP 16 orvosi adatbázissal és a legfrissebb kutatásokkal ruházza fel a Claude-ot vagy ChatGPT-t: a chatbot így már képes adatokon alapuló diagnózis-kezdeményt adni, a tüneteket valódi klinikai evidenciával összevetni, kizárni a valószínűtlen eseteket, és segíteni Önt felkészülten, a helyes kérdésekkel menni orvoshoz.' if hu else 'When health questions arise, we increasingly turn to AI chatbots. But chatbots alone — without data — are just guessing. BioMedMCP equips Claude or ChatGPT with 16 biomedical databases and the latest research: your chatbot can now provide data-backed diagnostic leads, match symptoms against real clinical evidence, rule out unlikely conditions, and help you walk into your appointment prepared with the right questions.'}</p>
  <div class="badges">
    <span>ChEMBL</span>
    <span>Europe PMC</span>
    <span>UniProt</span>
    <span>AlphaFold</span>
    <span>Open Targets</span>
    <span>OpenFDA</span>
    <span>{'OGYÉI' if hu else 'OGYÉI (HU)'}</span>
  </div>
  <p class="disclaimer">{'⚕️ Tájékoztató jellegű · Az orvosi konzultációt segíti, nem helyettesíti' if hu else '⚕️ Informational · Supports medical consultation, does not replace it'}</p>
</div>

<div class="problem">
  <h2>{'Hogyan működik?' if hu else 'How does it work?'}</h2>
  <div class="steps">
    <div class="step">
      <div class="num">1</div>
      <h3>{'Csatlakoztatás' if hu else 'Connect'}</h3>
      <p>{'Adja hozzá a BioMedMCP-t a Claude-jához vagy ChatGPT-jéhez — egyetlen kattintással.' if hu else 'Add BioMedMCP to your Claude or ChatGPT — one click setup.'}</p>
    </div>
    <div class="step">
      <div class="num">2</div>
      <h3>{'Kérdezés' if hu else 'Ask'}</h3>
      <p>{'Kérdezzen természetesen: „Milyen mellékhatásai vannak az ibuprofennek?", „Mi az a metformin?", „Van generikus alternatíva?"' if hu else '"What are the side effects of ibuprofen?", "What is metformin?", "Are there generic alternatives?" — just ask naturally.'}</p>
    </div>
    <div class="step">
      <div class="num">3</div>
      <h3>{'Felkészülés' if hu else 'Prepare'}</h3>
      <p>{'Az AI valódi adatokkal, tudományos forrásokkal válaszol — Ön felkészülten, jó kérdésekkel mehet az orvoshoz.' if hu else 'Your AI responds with real data and scientific sources — you go to your doctor prepared, with the right questions.'}</p>
    </div>
  </div>
</div>

<div class="cards">
  <div class="card">
    <h3>Claude Desktop</h3>
    <p>Settings &rarr; Developer &rarr; Edit Config</p>
    <code id="claude-config">{{
  "mcpServers": {{
    "biomed": {{
      "command": "npx",
      "args": ["-y", "mcp-remote", "MCP_URL"]
    }}
  }}
}}</code>
    <button class="btn" onclick="copyConfig('claude-config', this)">{'Konfiguráció másolása' if hu else 'Copy configuration'}</button>
  </div>
  <div class="card">
    <h3>Claude Web / {'Mobil' if hu else 'Mobile'}</h3>
    <p>claude.ai &rarr; Settings &rarr; Integrations</p>
    <code id="claude-web-url">MCP_URL</code>
    <button class="btn" onclick="copyConfig('claude-web-url', this)">{'URL másolása' if hu else 'Copy URL'}</button>
  </div>
  <div class="card">
    <h3>ChatGPT</h3>
    <p>Settings &rarr; More tools &rarr; Add MCP</p>
    <code id="chatgpt-url">MCP_URL</code>
    <button class="btn" onclick="copyConfig('chatgpt-url', this)">{'URL másolása' if hu else 'Copy URL'}</button>
  </div>
</div>

<div class="tools">
  <h2>{'Elérhető eszközök' if hu else 'Available tools'} ({len([n for n in globals() if n.startswith('biomed_')])})</h2>
  <p class="tools-intro">{'Gyógyszerek, hatóanyagok, mellékhatások, fehérjék, betegségek, tudományos cikkek — minden elérhető egyetlen AI-felületen.' if hu else 'Drugs, compounds, side effects, proteins, diseases, scientific papers — all accessible through a single AI interface.'}</p>
  <table>
    <tr><th>{'Eszköz' if hu else 'Tool'}</th><th>{'Leírás' if hu else 'Description'}</th></tr>
    <tr><td colspan="2" class="cat">{'💊 Gyógyszerek' if hu else '💊 Drugs'}</td></tr>
    <tr><td>biomed_search_drug</td><td>{'Gyógyszer/hatóanyag keresés (ChEMBL)' if hu else 'Drug/compound search (ChEMBL)'}</td></tr>
    <tr><td>biomed_drug_mechanisms</td><td>{'Hatásmechanizmus részletek' if hu else 'Mechanism of action details'}</td></tr>
    <tr><td>biomed_rxnorm</td><td>{'Gyógyszernév-normalizálás, osztályok (RxNorm)' if hu else 'Drug name normalisation and classes (RxNorm)'}</td></tr>
    <tr><td>biomed_find_alternatives</td><td>{'Azonos célpontú engedélyezett gyógyszerek (nem helyettesítő)' if hu else 'Approved drugs with the same target (not substitutes)'}</td></tr>
    <tr><td>biomed_drug_info</td><td>{'Indikációk, visszavonás (Open Targets)' if hu else 'Indications, withdrawals (Open Targets)'}</td></tr>
    <tr><td>biomed_drug_adverse_events</td><td>{'Mellékhatás-statisztikák (FDA)' if hu else 'Adverse event statistics (FDA FAERS)'}</td></tr>
    <tr><td>biomed_drug_label</td><td>{'Javallat, ellenjavallat, kölcsönhatások (FDA-címke)' if hu else 'Indications, contraindications, interactions (FDA label)'}</td></tr>
    <tr><td>biomed_drug_recalls</td><td>{'Gyógyszer-visszahívások (FDA)' if hu else 'Drug recalls (FDA)'}</td></tr>
    <tr><td>biomed_pharmacogenetics</td><td>{'Gyógyszergenetikai ajánlások (ClinPGx)' if hu else 'Pharmacogenetic guidelines (ClinPGx)'}</td></tr>
    <tr><td>biomed_pubchem</td><td>{'Kémiai adatok, GHS-besorolás (PubChem)' if hu else 'Chemical data, GHS classification (PubChem)'}</td></tr>
    <tr><td colspan="2" class="cat">{'🇭🇺 Magyar adatbázis' if hu else '🇭🇺 Hungarian database'}</td></tr>
    <tr><td>biomed_ogyei_search</td><td>{'OGYÉI gyógyszeradatbázis keresés' if hu else 'OGYÉI drug registry search (Hungary)'}</td></tr>
    <tr><td>biomed_ogyei_details</td><td>{'OGYÉI részletes adatlap' if hu else 'OGYÉI detailed drug page'}</td></tr>
    <tr><td>biomed_ema_medicines</td><td>{'EU-ban központilag engedélyezett gyógyszerek (EMA)' if hu else 'Centrally authorised EU medicines (EMA)'}</td></tr>
    <tr><td colspan="2" class="cat">{'🧬 Fehérje & struktúra' if hu else '🧬 Protein & structure'}</td></tr>
    <tr><td>biomed_protein_info</td><td>{'Fehérje keresés, funkció (UniProt)' if hu else 'Protein search, function (UniProt)'}</td></tr>
    <tr><td>biomed_protein_structure</td><td>{'AlphaFold 3D struktúra' if hu else 'AlphaFold 3D structure'}</td></tr>
    <tr><td>biomed_clinvar</td><td>{'Genetikai variánsok besorolása (ClinVar)' if hu else 'Genetic variant classification (ClinVar)'}</td></tr>
    <tr><td colspan="2" class="cat">{'📚 Irodalom & betegség' if hu else '📚 Literature & disease'}</td></tr>
    <tr><td>biomed_symptom_search</td><td>{'Tünetek alapján betegségek (HPO, főként ritka betegségek)' if hu else 'Diseases by symptoms (HPO, mainly rare diseases)'}</td></tr>
    <tr><td>biomed_rare_disease</td><td>{'Ritka betegségek adatlapja (Orphanet)' if hu else 'Rare disease details (Orphanet)'}</td></tr>
    <tr><td>biomed_search_literature</td><td>{'30M+ tudományos cikk (Europe PMC)' if hu else '30M+ scientific papers (Europe PMC)'}</td></tr>
    <tr><td>biomed_clinical_trials</td><td>{'Klinikai vizsgálatok (ClinicalTrials.gov)' if hu else 'Clinical trials (ClinicalTrials.gov)'}</td></tr>
    <tr><td>biomed_disease_info</td><td>{'Betegség-célpont asszociációk' if hu else 'Disease-target associations'}</td></tr>
    <tr><td>biomed_health_topics</td><td>{'Közérthető betegtájékoztatás (MedlinePlus)' if hu else 'Plain-language health information (MedlinePlus)'}</td></tr>
  </table>
</div>

<footer>
  {'⚕️ Ez az eszköz kizárólag tájékoztató célú. Nem minősül orvosi tanácsadásnak, diagnózisnak vagy kezelési javaslatnak. Az adatok nyilvánosan elérhető tudományos adatbázisokból származnak.' if hu else '⚕️ This tool is for informational purposes only. It does not constitute medical advice, diagnosis, or treatment recommendation. Data comes from publicly available scientific databases.'}<br>
  BioMedMCP — 2026
</footer>
</div>
<script>
const MCP_URL = window.location.origin + '/mcp';
document.querySelectorAll('.card code').forEach(el => {{ el.textContent = el.textContent.replace(/MCP_URL/g, MCP_URL); }});
function copyConfig(id, btn) {{
  navigator.clipboard.writeText(document.getElementById(id).textContent).then(() => {{
    btn.textContent = '{'Másolva!' if hu else 'Copied!'}'; btn.classList.add('copied');
    setTimeout(() => {{ btn.textContent = btn.dataset.orig || '{'Másolás' if hu else 'Copy'}'; btn.classList.remove('copied'); }}, 2000);
  }}); btn.dataset.orig = btn.dataset.orig || btn.textContent;
}}
</script>
</body>
</html>"""


@mcp.custom_route("/", methods=["GET"])
async def landing_page(request):
    # Language detection: query param > Accept-Language header
    lang_param = request.query_params.get("lang", "")
    if lang_param in ("hu", "en"):
        lang = lang_param
    else:
        accept = request.headers.get("accept-language", "")
        lang = "hu" if "hu" in accept.lower() else "en"
    # megosztási kép, favicon, a jelvénysor a közös adatbázislistából és a böngészős felület gombja (webui.py)
    return HTMLResponse(webui.kezdolap(_build_landing(lang), request, lang))


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 16: biomed_pubchem — PubChem (kémiai adatok, GHS-besorolás)
# ═══════════════════════════════════════════════════════════════════════════════

PUBCHEM_PROPS = ("Title,MolecularFormula,MolecularWeight,IUPACName,XLogP,TPSA,"
                 "HBondDonorCount,HBondAcceptorCount,InChIKey")
PUBCHEM_MAX_SYNONYMS = 8
PUBCHEM_MAX_HAZARDS = 8
PUBCHEM_NAME_MAX = 100
_CAS_RE = re.compile(r"\d{2,7}-\d{2}-\d")


# A racém alak jelölése a PubChem-nevek végén: "Ibuprofen, (+-)-"
_RACEMIC_RE = re.compile(r",?\s*\((?:\+-|\+/-|±)\)-?\s*$")


def _pubchem_title(query: str, title: str, data) -> str:
    """Cím: ha a keresett név a vegyület szinonimái között van, az; mellette a PubChem neve, ha más."""
    clean = _RACEMIC_RE.sub("", str(title or "")).strip()
    info = (((data or {}).get("InformationList") or {}).get("Information") or [{}])[0] or {}
    wanted = query.casefold()
    if not any(str(n).strip().casefold() == wanted for n in info.get("Synonym") or []):
        return clean or query
    shown = query[:1].upper() + query[1:]
    return shown if not clean or clean.casefold() == wanted else f"{shown} – {clean}"


def _pubchem_synonyms(data: dict) -> list[str]:
    """Olvasható szinonimák: a CAS-számok, azonosítók és a túl hosszú nevek kimaradnak."""
    info = ((data.get("InformationList") or {}).get("Information") or [{}])[0] or {}
    out: list[str] = []
    for name in info.get("Synonym") or []:
        n = str(name).strip()
        if (not n or len(n) > 40 or _CAS_RE.fullmatch(n) or ":" in n or _RACEMIC_RE.search(n)
                or n.upper() == n and any(c.isdigit() for c in n)):
            continue
        if n.lower() not in (o.lower() for o in out):
            out.append(n)
        if len(out) >= PUBCHEM_MAX_SYNONYMS:
            break
    return out


def _pubchem_ghs(view: dict) -> tuple[str, list[str]]:
    """A PUG View rekordból az első (összesített) GHS-jelzőszó és veszélymondatok."""
    def find(sections, heading):
        for sec in sections or []:
            if sec.get("TOCHeading") == heading:
                return sec
            found = find(sec.get("Section"), heading)
            if found:
                return found
        return None

    sec = find((view.get("Record") or {}).get("Section"), "GHS Classification")
    signal, hazards = "", []
    for info in (sec or {}).get("Information") or []:
        strings = [x.get("String", "") for x in (info.get("Value") or {}).get("StringWithMarkup") or []]
        if info.get("Name") == "Signal" and not signal and strings:
            signal = strings[0]
        elif info.get("Name") == "GHS Hazard Statements" and not hazards:
            hazards = [_shorten(x, 150) for x in strings if x][:PUBCHEM_MAX_HAZARDS]
    return signal, hazards


@mcp.tool()
async def biomed_pubchem(compound: str) -> str:
    """Vegyület kémiai adatai és veszélyességi (GHS) besorolása a PubChem-ből.

    Képlet, moláris tömeg, IUPAC-név, szinonimák és márkanevek, néhány fizikai-kémiai tulajdonság,
    valamint az ECHA-bejelentések alapján összesített GHS-besorolás. A GHS a vegyi anyagok
    munkahelyi és szállítási veszélyességét írja le, NEM a gyógyszer terápiás dózisban vett
    biztonságát (ahhoz: biomed_drug_label, biomed_drug_adverse_events).

    Args:
        compound: Vegyület vagy hatóanyag neve angolul (pl. 'ibuprofen', 'paracetamol', 'caffeine')
    """
    name = str(compound or "").strip()
    if not name:
        return "❌ PubChem: Adjon meg egy vegyület- vagy hatóanyagnevet (pl. 'ibuprofen')."
    if len(name) > PUBCHEM_NAME_MAX:
        return f"❌ PubChem: A név túl hosszú (legfeljebb {PUBCHEM_NAME_MAX} karakter)."

    http = _http()
    try:
        resp = await http.get(f"{PUBCHEM_BASE}/pug/compound/name/{quote(name, safe='')}/cids/JSON")
        if resp.status_code == 404:
            return f"Nem található a(z) '{name}' a PubChem-ben."
        resp.raise_for_status()
        cids = (resp.json().get("IdentifierList") or {}).get("CID") or []
    except Exception as e:
        return _err(e, "PubChem")
    if not cids:
        return f"Nem található a(z) '{name}' a PubChem-ben."
    cid = int(cids[0])

    async def fetch(url: str):
        r = await http.get(url)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    results = await asyncio.gather(
        fetch(f"{PUBCHEM_BASE}/pug/compound/cid/{cid}/property/{PUBCHEM_PROPS}/JSON"),
        fetch(f"{PUBCHEM_BASE}/pug/compound/cid/{cid}/synonyms/JSON"),
        fetch(f"{PUBCHEM_BASE}/pug_view/data/compound/{cid}/JSON?heading=GHS+Classification"),
        return_exceptions=True,
    )
    props_data, syn_data, ghs_data = results
    if isinstance(props_data, Exception) or props_data is None:
        return _err(props_data, "PubChem") if isinstance(props_data, Exception) \
            else f"Nem találhatók a(z) '{name}' adatai a PubChem-ben."
    props = ((props_data.get("PropertyTable") or {}).get("Properties") or [{}])[0] or {}

    title = _pubchem_title(name, props.get("Title"), syn_data if isinstance(syn_data, dict) else None)
    lines = [f"## 🧪 PubChem: {title} (CID {cid})"]
    ident = []
    if props.get("MolecularFormula"):
        ident.append(f"**Képlet**: {props['MolecularFormula']}")
    if props.get("MolecularWeight"):
        ident.append(f"**Moláris tömeg**: {props['MolecularWeight']} g/mol")
    if ident:
        lines.append(" | ".join(ident))
    if props.get("IUPACName"):
        lines.append(f"**IUPAC-név**: {props['IUPACName']}")
    if props.get("InChIKey"):
        lines.append(f"**InChIKey**: `{props['InChIKey']}`")

    phys = []
    for key, label in (("XLogP", "XLogP (zsíroldékonyság)"), ("TPSA", "TPSA (Å²)"),
                       ("HBondDonorCount", "H-donor"), ("HBondAcceptorCount", "H-akceptor")):
        if props.get(key) is not None:
            phys.append(f"{label}: {props[key]}")
    if phys:
        lines.append("**Tulajdonságok**: " + ", ".join(phys))

    if isinstance(syn_data, dict):
        syns = _pubchem_synonyms(syn_data)
        if syns:
            lines.append("**Szinonimák, márkanevek**: " + ", ".join(syns))

    lines.append("\n### GHS veszélyességi besorolás\n")
    if isinstance(ghs_data, Exception):
        lines.append("⚠️ A GHS-besorolást most nem sikerült lekérni.")
    else:
        signal, hazards = _pubchem_ghs(ghs_data or {})
        if hazards:
            if signal:
                lines.append(f"**Jelzőszó**: {signal}")
            lines.extend(f"- {h}" for h in hazards)
            lines.append("\n*Az ECHA-bejelentések összesítése; a zárójeles százalék azt mutatja, a bejelentők "
                         "hány százaléka sorolta így. Vegyipari veszélyességi besorolás, nem a gyógyszer "
                         "terápiás dózisban vett biztonsága.*")
        else:
            lines.append("Nincs GHS-besorolás ehhez a vegyülethez a PubChem-ben.")

    lines.append(f"\n🔗 [PubChem-oldal](https://pubchem.ncbi.nlm.nih.gov/compound/{cid})")
    lines.append("*Forrás: PubChem (NIH/NLM, közkincs adat).*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 19: biomed_drug_recalls — OpenFDA gyógyszer-visszahívások (enforcement)
# ═══════════════════════════════════════════════════════════════════════════════

RECALL_CLASSES = {
    "Class I": "súlyos egészségkárosodás vagy halál is lehet a következmény",
    "Class II": "átmeneti vagy visszafordítható ártalom lehetséges, súlyos következmény kevéssé valószínű",
    "Class III": "egészségkárosodás nem valószínű",
}


@mcp.tool()
async def biomed_drug_recalls(drug_name: str, status: str = "all", limit: int = 5) -> str:
    """Amerikai (FDA) gyógyszer-visszahívások egy hatóanyagra vagy márkanévre, a legfrissebbek elöl.

    A visszahívás mindig meghatározott gyártási tételekre és az amerikai piacra vonatkozik: nem jelenti,
    hogy a hatóanyag veszélyes, vagy hogy a Magyarországon kapható készítmény érintett.

    Args:
        drug_name: Hatóanyag vagy márkanév angolul (pl. 'metformin', 'valsartan')
        status: 'all' (default) vagy 'ongoing' (csak a még folyamatban lévők)
        limit: Találatok száma (1–15, default 5)
    """
    status = str(status).strip().lower()
    if status not in ("all", "ongoing"):
        return "❌ OpenFDA visszahívás: a status értéke 'all' vagy 'ongoing' lehet."
    term = _fda_term(drug_name)
    if not term:
        return "❌ OpenFDA visszahívás: Adjon meg egy hatóanyagot vagy márkanevet (pl. 'metformin')."
    limit = _clamp(limit, 1, 15)

    search = (f'(openfda.generic_name:"{term}" OR openfda.brand_name:"{term}" '
              f'OR product_description:"{term}")')
    if status == "ongoing":
        search += ' AND status:"Ongoing"'
    which = "folyamatban lévő " if status == "ongoing" else ""
    http = _http()
    try:
        resp = await http.get(f"{OPENFDA_BASE}/drug/enforcement.json",
                              params={"search": search, "sort": "report_date:desc", "limit": limit})
        if resp.status_code == 404:  # az openFDA így jelzi a nulla találatot
            return (f"Nincs {which}FDA-visszahívás a(z) '{drug_name}' névre. Ez nem zárja ki, hogy más "
                    "országban volt visszahívás (magyar adatok: OGYÉI/NNGYK közlemények).")
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return _err(e, "OpenFDA visszahívás")

    results = data.get("results") or []
    if not results:
        return f"Nincs {which}FDA-visszahívás a(z) '{drug_name}' névre."
    total = ((data.get("meta") or {}).get("results") or {}).get("total") or len(results)

    lines = [f"## ⚠️ FDA-visszahívások: '{drug_name}'",
             f"**Összes {which}találat**: {total}; megjelenítve (legfrissebbek): {len(results)}\n"]
    seen_classes = []
    for r in results:
        cls = r.get("classification") or "besorolás nélkül"
        if cls in RECALL_CLASSES and cls not in seen_classes:
            seen_classes.append(cls)
        lines.append(f"### {_label_date(r.get('report_date'))} — {cls} ({r.get('status') or 'N/A'})")
        lines.append(f"**Termék**: {_shorten(str(r.get('product_description') or 'N/A'), 200)}")
        lines.append(f"**Ok**: {_shorten(str(r.get('reason_for_recall') or 'N/A'), 300)}")
        lines.append(f"**Érintett tétel(ek)**: {_shorten(str(r.get('code_info') or 'N/A'), 160)}")
        lines.append(f"**Cég**: {r.get('recalling_firm') or 'N/A'} | **Szám**: {r.get('recall_number') or 'N/A'}\n")

    if seen_classes:
        lines.append("**Besorolás**: " + "; ".join(
            f"{c}: {RECALL_CLASSES[c]}" for c in sorted(seen_classes, key=list(RECALL_CLASSES).index)) + ".")
    lines.append("\n*A visszahívás csak a felsorolt tételekre és az amerikai piacra vonatkozik. Ne hagyja abba a "
                 "gyógyszerét magától: a dobozon lévő tételszámmal kérdezze meg gyógyszerészét vagy orvosát.*")
    lines.append("*Forrás: FDA (openFDA enforcement reports).*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 20: biomed_clinvar — NCBI ClinVar (genetikai variánsok klinikai besorolása)
# ═══════════════════════════════════════════════════════════════════════════════

CLINVAR_STARS = {
    "practice guideline": 4,
    "reviewed by expert panel": 3,
    "criteria provided, multiple submitters, no conflicts": 2,
    "criteria provided, conflicting classifications": 1,
    "criteria provided, single submitter": 1,
}
CLINVAR_QUERY_MAX = 120
_GENE_RE = re.compile(r"[A-Z][A-Z0-9-]{1,14}")


CLINVAR_MATCH_FETCH = 100    # pontos egyeztetésnél ennyi jelöltből szűrünk
_RSID_RE = re.compile(r"rs(\d+)", re.I)
_HGVS_RE = re.compile(r"(?<![A-Za-z])[cgmnpr]\.[^\s]+")


def _clinvar_query(query: str, significance: str):
    """(keresőkifejezés, pontos-egyezés szűrő vagy None).

    A ClinVar keresője a HGVS-t és az rsID-t szabad szövegként is illeszti, ezért más variánsokat is
    visszaad; ezeknél a találatokat utólag pontosan egyeztetjük.
    """
    q = " ".join(re.sub(r'["\\\[\]]', " ", str(query or "")).split())
    if not q:
        return "", None
    match = None
    rsid = _RSID_RE.fullmatch(q)
    hgvs = _HGVS_RE.search(q)
    if rsid:
        term, match = f"({q})", ("rsid", rsid.group(1))
    elif hgvs:
        change = re.sub(r"(dup|del)[ACGT]+$", r"\1", hgvs.group(0).strip("()"))
        rest = q[:hgvs.start()].strip(" :(")
        if _GENE_RE.fullmatch(rest.upper()):          # "BRCA1 c.5266dup"
            term, match = f'"{change}" AND {rest.upper()}[gene]', ("hgvs", change)
        else:                                         # "NM_007294.4:c.5266dup"
            term, match = f'"{q}"', ("hgvs", change)
    elif _GENE_RE.fullmatch(q):
        term = f"{q}[gene]"
    else:
        term = f"({q})"
    if significance == "pathogenic":
        term += ' AND ("clinsig pathogenic"[Properties] OR "clinsig likely path"[Properties])'
    return term, match


def _clinvar_is_reference(record: dict) -> bool:
    """Referencia-alak ("c.1601=" vagy "c.[430C=;1075A=]"): a leírás egyik részében sincs eltérés.

    A vegyes haplotípus ("c.[430C>T;1075A=]") és a néma csere ("c.4813T>C (p.Leu1605=)") nem referencia.
    """
    m = re.search(r":[cgmnr]\.(\[[^\]]*\]|[^\s(]+)", str(record.get("title") or ""))
    return bool(m) and all(part.strip().endswith("=") for part in m.group(1).strip("[]").split(";"))


def _clinvar_matches(record: dict, match) -> bool:
    kind, value = match
    variations = record.get("variation_set") or []
    if kind == "rsid":
        return any(x.get("db_source") == "dbSNP" and str(x.get("db_id")) == value
                   for v in variations for x in v.get("variation_xrefs") or [])
    texts = [record.get("title") or "", record.get("protein_change") or ""]
    for v in variations:
        texts += [v.get("cdna_change") or "", v.get("variation_name") or ""] + list(v.get("aliases") or [])
    exact = re.compile(re.escape(value) + r"(?![A-Za-z0-9_>=*+\-])", re.I)
    return any(exact.search(str(t)) for t in texts)


@mcp.tool()
async def biomed_clinvar(query: str, significance: str = "all", limit: int = 5) -> str:
    """Genetikai variánsok klinikai besorolása az NCBI ClinVar-ból.

    A ClinVar beküldött laboratóriumi értékeléseket gyűjt. Egy találat NEM diagnózis: a saját genetikai
    leletet mindig klinikai genetikus vagy genetikai tanácsadó értékelje.

    Args:
        query: Génjel nagybetűvel (pl. 'BRCA1'), rsID (pl. 'rs6025') vagy HGVS-leírás
               (pl. 'NM_007294.4:c.5266dup')
        significance: 'all' (default) vagy 'pathogenic' (csak patogén és valószínűleg patogén)
        limit: Találatok száma (1–15, default 5)
    """
    significance = str(significance).strip().lower()
    if significance not in ("all", "pathogenic"):
        return "❌ ClinVar: a significance értéke 'all' vagy 'pathogenic' lehet."
    if len(str(query or "")) > CLINVAR_QUERY_MAX:
        return f"❌ ClinVar: A keresés túl hosszú (legfeljebb {CLINVAR_QUERY_MAX} karakter)."
    term, match = _clinvar_query(query, significance)
    if not term:
        return "❌ ClinVar: Adjon meg génjelet, rsID-t vagy HGVS-leírást (pl. 'BRCA1', 'rs6025')."
    limit = _clamp(limit, 1, 15)

    http = _http()
    try:
        resp = await http.get(f"{CLINVAR_BASE}/esearch.fcgi",
                              params={"db": "clinvar", "term": term, "retmode": "json",
                                      "retmax": CLINVAR_MATCH_FETCH if match else limit})
        resp.raise_for_status()
        found = resp.json().get("esearchresult") or {}
        ids = found.get("idlist") or []
        if not ids:
            return f"Nincs ClinVar-találat erre: '{query}'" + (
                " (patogén besorolással)." if significance == "pathogenic" else ".")
        resp = await http.get(f"{CLINVAR_BASE}/esummary.fcgi",
                              params={"db": "clinvar", "id": ",".join(ids), "retmode": "json"})
        resp.raise_for_status()
        records = resp.json().get("result") or {}
    except Exception as e:
        return _err(e, "ClinVar")

    total = found.get("count", len(ids))
    hidden_reference = 0
    if match:
        exact = [uid for uid in ids if _clinvar_matches(records.get(uid) or {}, match)]
        if not exact:
            return (f"Nincs pontosan egyező ClinVar-bejegyzés erre: '{query}'. A hasonló, de más variánsokat "
                    "szándékosan nem mutatom. Próbálja génjellel együtt (pl. 'BRCA1 c.5266dup') vagy rsID-vel.")
        # Ha van valódi eltérés, a referencia-alak bejegyzése félrevezető ("rs6025": a Leiden-variáns
        # előtt jönne). Ha kifejezetten referencia-alakot kérdeztek ("c.1601="), marad.
        if not (match[0] == "hgvs" and match[1].endswith("=")):
            variants = [uid for uid in exact if not _clinvar_is_reference(records.get(uid) or {})]
            if variants:
                hidden_reference, exact = len(exact) - len(variants), variants
        # A több eltérést összefogó (haplotípus) bejegyzések az egyszerű variánsok után jönnek.
        exact.sort(key=lambda uid: "[" in str((records.get(uid) or {}).get("title") or ""))
        total, ids = len(exact), exact[:limit]

    lines = [f"## 🧬 ClinVar: '{query}'" + (" — patogén / valószínűleg patogén" if significance == "pathogenic" else ""),
             f"**{'Pontosan egyező' if match else 'Összes'} találat**: {total}; megjelenítve: {len(ids)}\n"]
    for uid in ids:
        r = records.get(uid) or {}
        cls = r.get("germline_classification") or {}
        review = cls.get("review_status") or ""
        stars = CLINVAR_STARS.get(review, 0)
        lines.append(f"### {r.get('title') or uid}")
        lines.append(f"**Besorolás (örökletes)**: {cls.get('description') or 'nincs'} | "
                     f"**Megbízhatóság**: {'★' * stars}{'☆' * (4 - stars)} ({review or 'nincs értékelés'})")
        traits = [t.get("trait_name") for t in cls.get("trait_set") or [] if t.get("trait_name")]
        traits = [t for t in dict.fromkeys(traits) if t.lower() not in ("not provided", "not specified")]
        if traits:
            lines.append("**Kapcsolódó állapot**: " + _shorten("; ".join(traits[:4]), 200))
        somatic = [(label, (r.get(key) or {}).get("description")) for key, label in
                   (("oncogenicity_classification", "Onkogenitás"),
                    ("clinical_impact_classification", "Szomatikus klinikai jelentőség"))]
        lines.extend(f"**{label}**: {value}" for label, value in somatic if value)
        lines.append(f"🔗 [ClinVar {r.get('accession') or uid}](https://www.ncbi.nlm.nih.gov/clinvar/variation/{uid}/)\n")

    if hidden_reference:
        lines.append(f"*{hidden_reference} referencia-alak bejegyzés (nincs benne eltérés a referencia-szekvenciától) "
                     "kimaradt.*\n")
    lines.append("*A csillagok az értékelés megalapozottságát jelzik (nem a veszélyességet). A 'bizonytalan "
                 "jelentőségű' (VUS) eredmény nem jelent betegséget. A saját genetikai leletet klinikai "
                 "genetikus vagy genetikai tanácsadó értékelje.*")
    lines.append("*Forrás: NCBI ClinVar (NIH/NLM, közkincs adat).*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 21: biomed_rare_disease — Orphadata (Orphanet, ritka betegségek)
# ═══════════════════════════════════════════════════════════════════════════════

ORPHA_LIST_TTL = 86400.0
ORPHA_MAX_CANDIDATES = 15
ORPHA_MAX_SYMPTOMS = 20
ORPHA_QUERY_MAX = 120
_orpha_list: tuple[float, list] | None = None
_orpha_lock = asyncio.Lock()


async def _orpha_names(http) -> list:
    """Az összes (kód, név) pár, 24 órás gyorsítótárral; frissítési hibánál a régi lista marad."""
    global _orpha_list
    async with _orpha_lock:
        if _orpha_list and _now() - _orpha_list[0] < ORPHA_LIST_TTL:
            return _orpha_list[1]
        try:
            resp = await http.get(f"{ORPHADATA_BASE}/rd-cross-referencing/orphacodes", params={"lang": "en"})
            resp.raise_for_status()
            results = (resp.json().get("data") or {}).get("results") or []
            names = [(int(r["ORPHAcode"]), str(r["Preferred term"])) for r in results
                     if r.get("ORPHAcode") and r.get("Preferred term")]
            if not names:
                raise ValueError("üres Orphanet-névlista")
        except Exception:
            if _orpha_list:
                return _orpha_list[1]
            raise
        _orpha_list = (_now(), names)
        return names


def _orpha_find(names: list, query: str) -> list:
    """Pontos névegyezés, ha van; különben a minden keresett szót tartalmazó nevek (rövidebb elöl)."""
    q = query.casefold()
    exact = [n for n in names if n[1].casefold() == q]
    if exact:
        return exact
    words = q.split()
    return sorted((n for n in names if all(w in n[1].casefold() for w in words)), key=lambda n: (len(n[1]), n[1]))


def _orpha_prevalence(rows: list) -> list[str]:
    """Ellenőrzött előfordulási adatok, Európa és világ elöl."""
    order = {"Europe": 0, "Worldwide": 1}
    good = [r for r in rows if r.get("PrevalenceValidationStatus") == "Validated"
            and r.get("PrevalenceClass") and r.get("PrevalenceClass") != "Unknown"]
    good.sort(key=lambda r: order.get(r.get("PrevalenceGeographic"), 2))
    return list(dict.fromkeys(
        f"{r.get('PrevalenceGeographic') or '?'}: {r['PrevalenceClass']} ({r.get('PrevalenceType') or '?'})"
        for r in good))[:4]


@mcp.tool()
async def biomed_rare_disease(query: str) -> str:
    """Ritka betegség adatai az Orphanet (Orphadata) alapján.

    Meghatározás, öröklődés, kezdeti életkor, előfordulás, jellemző tünetek (HPO) és kódok
    (ORPHA, BNO-10/ICD-10, ICD-11, OMIM). A keresés a betegség angol nevével vagy ORPHA-kóddal
    működik. Nem diagnosztikai eszköz.

    Args:
        query: A betegség angol neve (pl. 'Marfan syndrome') vagy ORPHA-kód (pl. 'ORPHA:558', '558')
    """
    q = " ".join(str(query or "").split())
    if len(q) < 2 and not q.isdigit():
        return "❌ Orphanet: Adjon meg egy angol betegségnevet vagy ORPHA-kódot (pl. 'Marfan syndrome', '558')."
    if len(q) > ORPHA_QUERY_MAX:
        return f"❌ Orphanet: A keresés túl hosszú (legfeljebb {ORPHA_QUERY_MAX} karakter)."

    http = _http()
    m = re.fullmatch(r"(?:ORPHA\s*:?\s*)?(\d{1,7})", q, re.I)
    if m:
        code = int(m.group(1))
    else:
        try:
            found = _orpha_find(await _orpha_names(http), q)
        except Exception as e:
            return _err(e, "Orphanet")
        if not found:
            return (f"Nincs Orphanet-találat erre: '{q}'. A keresés az angol hivatalos névvel működik "
                    "(tünetek alapján: biomed_symptom_search).")
        if len(found) > 1:
            lines = [f"## 🧩 Orphanet: több betegség illik erre: '{q}' ({len(found)})",
                     "Adja meg az ORPHA-kódot a részletekhez:\n"]
            lines.extend(f"- **{name}** — ORPHA:{c}" for c, name in found[:ORPHA_MAX_CANDIDATES])
            if len(found) > ORPHA_MAX_CANDIDATES:
                lines.append(f"- … és még {len(found) - ORPHA_MAX_CANDIDATES}")
            return "\n".join(lines)
        code = found[0][0]

    async def fetch(dataset: str):
        r = await http.get(f"{ORPHADATA_BASE}/{dataset}/orphacodes/{code}", params={"lang": "en"})
        if r.status_code == 404:
            return {}
        r.raise_for_status()
        return (r.json().get("data") or {}).get("results") or {}

    results = await asyncio.gather(
        fetch("rd-cross-referencing"), fetch("rd-natural_history"), fetch("rd-epidemiology"),
        fetch("rd-phenotypes"), return_exceptions=True)
    base, history, epi, pheno = results
    if isinstance(base, Exception):
        return _err(base, "Orphanet")
    if not base:
        return f"Nincs ilyen ORPHA-kód: {code}."
    failed = any(isinstance(x, Exception) for x in (history, epi, pheno))
    history, epi, pheno = ({} if isinstance(x, Exception) else x for x in (history, epi, pheno))

    lines = [f"## 🧩 {base.get('Preferred term') or code} (ORPHA:{code})"]
    synonyms = base.get("Synonym") or []
    if synonyms:
        lines.append("**Más nevek**: " + ", ".join(str(x) for x in synonyms[:6]))
    definition = next((i.get("Definition") for i in base.get("SummaryInformation") or [] if i.get("Definition")), "")
    if definition:
        lines.append(f"\n{definition}\n")
    if history.get("TypeOfInheritance"):
        lines.append("**Öröklődés**: " + ", ".join(history["TypeOfInheritance"]))
    if history.get("AverageAgeOfOnset"):
        lines.append("**Kezdet**: " + ", ".join(history["AverageAgeOfOnset"]))
    prevalence = _orpha_prevalence(epi.get("Prevalence") or [])
    if prevalence:
        lines.append("**Előfordulás (ellenőrzött adatok)**: " + "; ".join(prevalence))
    codes: dict = {}
    for ref in base.get("ExternalReference") or []:
        if ref.get("Source") in ("ICD-10", "ICD-11", "OMIM") and ref.get("Reference"):
            codes.setdefault(ref["Source"], []).append(str(ref["Reference"]))
    if codes:
        lines.append("**Kódok**: " + " | ".join(f"{k}: {', '.join(v[:4])}" for k, v in codes.items()))

    assoc = (pheno.get("Disorder") or {}).get("HPODisorderAssociation") or []
    symptoms = []
    for freq, label in (("Obligate", "mindig"), ("Very frequent", "nagyon gyakori"), ("Frequent", "gyakori")):
        symptoms += [f"- {(a.get('HPO') or {}).get('HPOTerm')} ({label}; {(a.get('HPO') or {}).get('HPOId')})"
                     for a in assoc if str(a.get("HPOFrequency") or "").startswith(freq)
                     and (a.get("HPO") or {}).get("HPOTerm")]
    if symptoms:
        lines.append(f"\n### Jellemző tünetek (gyakori: {len(symptoms)}, megjelenítve: {min(len(symptoms), ORPHA_MAX_SYMPTOMS)})\n")
        lines.extend(symptoms[:ORPHA_MAX_SYMPTOMS])
    if failed:
        lines.append("\n⚠️ Az adatok egy részét most nem sikerült lekérni.")

    if base.get("OrphanetURL"):
        lines.append(f"\n🔗 [Orphanet-oldal]({base['OrphanetURL']})")
    version = str(base.get("Date") or "")[:10]
    lines.append(f"*Forrás: Orphadata Science: Free access data from Orphanet. © INSERM 1999 (CC BY 4.0), "
                 f"adatverzió: {version or 'N/A'}. Az eszköz Orphanet-adatot használ; az MI-asszisztens "
                 "válasza ettől eltérhet.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# TOOL 22: biomed_pharmacogenetics — ClinPGx (gyógyszergenetikai ajánlások)
# ═══════════════════════════════════════════════════════════════════════════════

PGX_SOURCES = ("CPIC", "DPWG")            # ezek elöl; a többi forrás utánuk
PGX_MAX_GUIDELINES = 6
PGX_SUMMARY_CHARS = 600
PGX_MAX_LABELS = 8


def _pgx_text(markdown: dict | None) -> str:
    raw = str((markdown or {}).get("html") or "")
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


@mcp.tool()
async def biomed_pharmacogenetics(drug_name: str, gene: str = "") -> str:
    """Gyógyszergenetikai ajánlások: mely gének befolyásolják egy gyógyszer hatását (ClinPGx).

    A CPIC, a holland DPWG és más szakmai testületek irányelveinek összefoglalói, valamint a
    gyógyszercímkék genetikai megjegyzései. Az ajánlások orvosoknak szólnak; a gyógyszert vagy az adagot
    genetikai lelet alapján csak orvos módosíthatja.

    Args:
        drug_name: Hatóanyag angol neve (pl. 'clopidogrel', 'warfarin', 'codeine'); márkanév helyett
                   a hatóanyag kell (biomed_rxnorm segít)
        gene: Opcionális génszűrő (pl. 'CYP2D6')
    """
    drug = " ".join(str(drug_name or "").split()).lower()
    gene = str(gene or "").strip().upper()
    if not drug or len(drug) > 100:
        return "❌ ClinPGx: Adjon meg egy hatóanyagnevet (pl. 'clopidogrel')."
    if gene and not re.fullmatch(r"[A-Z0-9-]{2,15}", gene):
        return "❌ ClinPGx: A gén jele betűkből és számokból áll (pl. 'CYP2C19')."

    http = _http()

    async def fetch(path: str) -> list:
        r = await http.get(f"{CLINPGX_BASE}/{path}",
                           params={"relatedChemicals.name": drug, "view": "max"})
        if r.status_code == 404:          # a ClinPGx így jelzi a nulla találatot
            return []
        r.raise_for_status()
        return r.json().get("data") or []

    try:
        guidelines = await fetch("guidelineAnnotation")
    except Exception as e:
        return _err(e, "ClinPGx")
    try:                                   # egymás után: a ClinPGx másodpercenként 2 kérést enged
        labels, labels_failed = await fetch("label"), False
    except Exception as e:
        logger.warning("ClinPGx címkék: %s", type(e).__name__)
        labels, labels_failed = [], True

    def genes(item: dict) -> list[str]:
        return [g.get("symbol") for g in item.get("relatedGenes") or [] if g.get("symbol")]

    if gene:
        guidelines = [g for g in guidelines if gene in genes(g)]
        labels = [x for x in labels if gene in genes(x)]
    what = f"'{drug}'" + (f" és {gene}" if gene else "")
    if not guidelines and not labels:
        extra = " A címke-adatok most nem érhetők el." if labels_failed else ""
        return (f"Nincs ClinPGx-ajánlás erre: {what}. Márkanév helyett a hatóanyag angol nevét adja meg "
                f"(biomed_rxnorm). A találat hiánya nem jelenti, hogy a génjeinek nincs szerepe.{extra}")

    order = {s: i for i, s in enumerate(PGX_SOURCES)}
    guidelines.sort(key=lambda g: order.get(g.get("source"), len(order)))
    lines = [f"## 🧬💊 Gyógyszergenetika: {what}"]
    all_genes = list(dict.fromkeys(g for item in guidelines + labels for g in genes(item)))
    if all_genes:
        lines.append("**Érintett gének**: " + ", ".join(all_genes[:12]))
    if guidelines:
        lines.append(f"\n### Irányelvek ({len(guidelines)})\n")
        for g in guidelines[:PGX_MAX_GUIDELINES]:
            lines.append(f"**{g.get('source') or '?'}** — {', '.join(genes(g)) or 'gén nincs megadva'}")
            summary = _pgx_text(g.get("summaryMarkdown"))
            if summary:
                lines.append(_shorten(summary, PGX_SUMMARY_CHARS))
            if g.get("id"):
                lines.append(f"🔗 https://www.clinpgx.org/guidelineAnnotation/{g['id']}\n")
        if len(guidelines) > PGX_MAX_GUIDELINES:
            lines.append(f"… és még {len(guidelines) - PGX_MAX_GUIDELINES} irányelv.")
    if labels:
        lines.append(f"\n### Genetikai megjegyzés a gyógyszercímkékben ({len(labels)})\n")
        for x in labels[:PGX_MAX_LABELS]:
            name = str(x.get("name") or "").replace("Annotation of ", "")
            lines.append(f"- {name}" + (f" — https://www.clinpgx.org/labelAnnotation/{x['id']}" if x.get("id") else ""))
    if labels_failed:
        lines.append("\n⚠️ A gyógyszercímke-adatokat most nem sikerült lekérni.")

    lines.append("\n*Az irányelvek szakembereknek szólnak. A gyógyszert vagy az adagot genetikai lelet alapján "
                 "ne módosítsa magától; kérdezze orvosát vagy gyógyszerészét.*")
    lines.append("*Forrás: ClinPGx / PharmGKB, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); "
                 "a szövegek rövidítve. Az adat kutatási célú, pontossága nem garantált.*")
    lines.append(MEDICAL_DISCLAIMER)
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# Entry point
# ═══════════════════════════════════════════════════════════════════════════════

# ─── Böngészős felület: /app, /og-*.png, /api/eszkozok, /api/eszkoz (webui.py) ───
import webui  # noqa: E402
webui.bekot(mcp, globals())


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
