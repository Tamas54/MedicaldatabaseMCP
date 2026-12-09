"""Böngészős felület a BioMedMCP-hez: /app (kipróbálás), /og-*.png (megosztási kép), /api/eszkozok, /api/eszkoz.

A szolgáltatás elsősorban MCP-szerver; ez a felület ugyanazokat az eszközöket hívja, ugyanazzal a kóddal, egy
egyszerű HTTP-végponton át. Csak a regisztrált `biomed_*` eszközök hívhatók, csak az ismert paraméterekkel,
hosszkorláttal, időkorláttal és IP-nkénti kerettel (az MCP-végpont amúgy is nyilvános, ez nem tágítja a kört,
csak a böngészőből teszi kényelmessé).
"""
from __future__ import annotations

import asyncio
import inspect
import time
from collections import defaultdict, deque
from html import escape
from pathlib import Path

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

STATIC = Path(__file__).resolve().parent / "static"
ELOTAG = "biomed_"
ERTEK_MAX = 300                 # egy paraméter szövegének hossza
IDOKORLAT_S = 75.0              # egy eszközhívás felső ideje
PERCENKENT_IP = 40              # hívás / perc / IP (egy keresés 2–5 eszközt hív)
PERCENKENT_OSSZES = 600         # hívás / perc az egész szerverre

_IP_NAPLO: dict[str, deque] = defaultdict(deque)
_OSSZES: deque = deque()


def _ip(request: Request) -> str:
    """A kliens IP-je a keret számára: az X-Forwarded-For UTOLSÓ eleme, amit a Railway proxyja ír hozzá. Az első
    elemeket a kliens maga adhatja meg, azzal az IP-nkénti keret kijátszható volna (Zoli, #25)."""
    xff = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    return xff[-1] if xff else (request.client.host if request.client else "?")


def _keret_rendben(ip: str, most: float | None = None) -> bool:
    most = time.monotonic() if most is None else most
    for sor, plafon in ((_IP_NAPLO[ip], PERCENKENT_IP), (_OSSZES, PERCENKENT_OSSZES)):
        while sor and most - sor[0] > 60:
            sor.popleft()
        if len(sor) >= plafon:
            return False
    _IP_NAPLO[ip].append(most)
    _OSSZES.append(most)
    if len(_IP_NAPLO) > 5000:           # régi IP-k takarítása
        for k in [k for k, v in _IP_NAPLO.items() if not v or most - v[-1] > 60]:
            del _IP_NAPLO[k]
    return True


#: A felület és a megosztási kép EGYETLEN adatbázis-listája (a cím száma és a lábléc ebből jön). Új adatbázisnál ide
#: kell felvenni, és újra kell renderelni a megosztási képet (design/og_render.sh).
ADATBAZISOK = ("ChEMBL", "Europe PMC", "UniProt", "AlphaFold DB", "Open Targets", "OpenFDA", "OGYÉI",
               "ClinicalTrials.gov", "HPO", "EMA", "MedlinePlus", "RxNorm", "PubChem", "ClinVar", "Orphanet", "ClinPGx")

SZOVEG = {
    "hu": {"cim": "BioMedMCP — kérdezz, és {n} orvosi adatbázis válaszol",
           "leiras": "Gyógyszer, tünet, betegség, klinikai vizsgálat: forrással és közérthetően, felkészülten az orvosi "
                     "beszélgetésre. MCP-n és böngészőben.",
           "og_alt": "BioMedMCP: egy kérdés, {n} orvosi adatbázis"},
    "en": {"cim": "BioMedMCP — ask once, {n} medical databases answer",
           "leiras": "Drugs, symptoms, conditions, clinical trials: sourced and in plain language, ready for your "
                     "doctor's visit. Over MCP and in the browser.",
           "og_alt": "BioMedMCP: one question, {n} medical databases"},
}


def nyelv(request: Request) -> str:
    """?lang= > Accept-Language; a tartalék az angol (a ház szabálya: a fallback sosem magyar)."""
    p = request.query_params.get("lang", "")
    if p in ("hu", "en"):
        return p
    return "hu" if "hu" in request.headers.get("accept-language", "").lower() else "en"


def origo(request: Request) -> str:
    """A nyilvános cím (a Railway proxyja mögött a x-forwarded-proto mondja meg a sémát)."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip() or "https"
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc)).split(",")[0].strip()
    return f"{proto}://{host}"


def og_meta(request: Request, lang: str) -> str:
    """A megosztási kép metacímkéi a kezdőlapnak (a server.py a meglévő og:type sor után illeszti be)."""
    o = escape(origo(request), quote=True)
    alt = escape(SZOVEG[lang]["og_alt"].replace("{n}", str(len(ADATBAZISOK))), quote=True)
    return (f'<meta property="og:image" content="{o}/og-{lang}.png">\n'
            f'<meta property="og:image:width" content="1200">\n<meta property="og:image:height" content="630">\n'
            f'<meta property="og:image:alt" content="{alt}">\n<meta property="og:url" content="{o}/">\n'
            f'<meta name="twitter:card" content="summary_large_image">\n'
            f'<meta name="twitter:image" content="{o}/og-{lang}.png">\n'
            f'<link rel="icon" href="/favicon.svg" type="image/svg+xml">')


def kezdolap(html: str, request: Request, lang: str) -> str:
    """A kezdőlap kiegészítése (a server.py landing útvonala hívja): megosztási kép és favicon, a jelvénysor a közös
    adatbázislistából, és a böngészős felület gombja."""
    import re
    html = html.replace('<meta property="og:type" content="website">',
                        '<meta property="og:type" content="website">\n' + og_meta(request, lang), 1)
    jelvenyek = "\n".join(f"    <span>{escape(nev)}</span>" for nev in ADATBAZISOK)
    html = re.sub(r'<div class="badges">.*?</div>', lambda m: f'<div class="badges">\n{jelvenyek}\n  </div>', html,
                  count=1, flags=re.S)
    return html.replace('<div class="badges">', probald_gomb(lang) + '\n  <div class="badges">', 1)


def probald_gomb(lang: str) -> str:
    """A kezdőlap hős részébe: gomb a böngészős felülethez (a kezdőlap saját stílusától független, beágyazott)."""
    szoveg = "Próbáld ki a böngészőben" if lang == "hu" else "Try it in your browser"
    return (f'<a href="/app?lang={lang}" style="display:inline-block;margin:4px 0 18px;padding:12px 22px;'
            f'border-radius:10px;background:#0B7A55;color:#fff;font-weight:700;text-decoration:none">{szoveg}</a>')


def eszkozok(ns: dict) -> dict:
    """A modul `biomed_*` aszinkron függvényei (az MCP-eszközök) → {név: függvény}."""
    return {n: f for n, f in ns.items() if n.startswith(ELOTAG) and inspect.iscoroutinefunction(f)}


def leiras(fv) -> dict:
    doc = inspect.getdoc(fv) or ""
    param = []
    for p in inspect.signature(fv).parameters.values():
        tipus = {int: "int", bool: "bool"}.get(p.annotation, "str")
        param.append({"nev": p.name, "tipus": tipus, "kotelezo": p.default is inspect.Parameter.empty,
                      "alap": None if p.default is inspect.Parameter.empty else p.default})
    return {"nev": fv.__name__, "cim": doc.splitlines()[0] if doc else fv.__name__, "leiras": doc, "parameterek": param}


def argumentumok(fv, nyers: dict) -> tuple[dict | None, str | None]:
    """A kért argumentumok ellenőrzése a függvény aláírása szerint → (args, hiba)."""
    if not isinstance(nyers, dict):
        return None, "az args objektum legyen"
    sig = inspect.signature(fv).parameters
    ismeretlen = [k for k in nyers if k not in sig]
    if ismeretlen:
        return None, f"ismeretlen paraméter: {', '.join(ismeretlen)}"
    args = {}
    for nev, p in sig.items():
        if nev not in nyers or nyers[nev] in (None, ""):
            if p.default is inspect.Parameter.empty:
                return None, f"hiányzik: {nev}"
            continue
        v = nyers[nev]
        if p.annotation is int:
            try:
                v = int(v)
            except (TypeError, ValueError):
                return None, f"{nev}: egész számot vár"
        elif p.annotation is bool:
            v = v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "igen", "yes", "on")
        else:
            v = str(v)
            if len(v) > ERTEK_MAX:
                return None, f"{nev}: legfeljebb {ERTEK_MAX} karakter"
        args[nev] = v
    return args, None


def bekot(mcp, ns: dict) -> None:
    """A felület útvonalai a FastMCP-szerveren (server.py hívja, egyszer)."""
    tar = eszkozok(ns)

    @mcp.custom_route("/app", methods=["GET"])
    async def app_oldal(request: Request):
        lang = nyelv(request)
        n = str(len(ADATBAZISOK))
        sz = {k: v.replace("{n}", n) for k, v in SZOVEG[lang].items()}
        html = (STATIC / "app.html").read_text(encoding="utf-8")
        for k, v in (("__LANG__", lang), ("__ORIGIN__", origo(request)), ("__TITLE__", sz["cim"]),
                     ("__DESC__", sz["leiras"]), ("__OGALT__", sz["og_alt"]), ("__NDB__", n),
                     ("__FORRASOK__", ", ".join(ADATBAZISOK))):
            html = html.replace(k, escape(v, quote=True))
        return HTMLResponse(html)

    @mcp.custom_route("/og-hu.png", methods=["GET"])
    async def og_hu(request: Request):
        return FileResponse(STATIC / "og-hu.png", media_type="image/png",
                            headers={"Cache-Control": "public, max-age=86400"})

    @mcp.custom_route("/og-en.png", methods=["GET"])
    async def og_en(request: Request):
        return FileResponse(STATIC / "og-en.png", media_type="image/png",
                            headers={"Cache-Control": "public, max-age=86400"})

    @mcp.custom_route("/favicon.svg", methods=["GET"])
    async def favicon(request: Request):
        return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml",
                            headers={"Cache-Control": "public, max-age=86400"})

    @mcp.custom_route("/api/eszkozok", methods=["GET"])
    async def api_eszkozok(request: Request):
        return JSONResponse({"eszkozok": [leiras(f) for _, f in sorted(tar.items())]})

    @mcp.custom_route("/api/eszkoz", methods=["POST"])
    async def api_eszkoz(request: Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"hiba": "a kérés törzse JSON legyen"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"hiba": "a kérés törzse JSON-objektum legyen"}, status_code=400)
        nev = str(body.get("eszkoz") or "")
        fv = tar.get(nev)
        if fv is None:
            return JSONResponse({"hiba": f"nincs ilyen eszköz: {nev[:60]}"}, status_code=404)
        args, hiba = argumentumok(fv, body.get("args") or {})
        if hiba:
            return JSONResponse({"hiba": hiba}, status_code=400)
        if not _keret_rendben(_ip(request)):
            return JSONResponse({"hiba": "Túl sok kérés egy perc alatt. Várj egy kicsit, és próbáld újra."},
                                status_code=429, headers={"Retry-After": "30"})
        t0 = time.monotonic()
        try:
            szoveg = await asyncio.wait_for(fv(**args), timeout=IDOKORLAT_S)
        except asyncio.TimeoutError:
            return JSONResponse({"hiba": "Az adatforrás nem válaszolt időben. Próbáld újra később."}, status_code=504)
        except Exception:
            return JSONResponse({"hiba": "Váratlan hiba történt az eszközben."}, status_code=500)
        return JSONResponse({"eszkoz": nev, "markdown": str(szoveg), "ms": int((time.monotonic() - t0) * 1000)})

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request):
        """A Railway és a Docker healthcheckje: él a folyamat, és be vannak töltve az eszközök (hálózat nélkül)."""
        return JSONResponse({"ok": True, "eszkozok": len(tar)})

    @mcp.custom_route("/experimentaldiagnost", methods=["GET"])
    async def kiserleti_diagnoszta(request: Request):
        """A diagnoszta terve és kattintható prototípusa (kísérleti; a Kommandant és Zoli megbeszéléséhez)."""
        return HTMLResponse((STATIC / "experimentaldiagnost.html").read_text(encoding="utf-8"),
                            headers={"X-Robots-Tag": "noindex"})

    @mcp.custom_route("/robots.txt", methods=["GET"])
    async def robots(request: Request):
        return Response("User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /experimentaldiagnost\n",
                        media_type="text/plain")
