# BioMedMCP — Data-Backed Diagnostic Support and Doctor-Visit Preparation in Your AI Chatbot

> Your chatbot is guessing without data. BioMedMCP equips it with 16 medical databases — diagnostic support, preparation for your doctor visit, symptom lookup, clinical trials, drug info, scientific literature, one click setup.

**⚕️ Informational tool. Supports medical consultation, does not replace it.**

## The Problem

When health questions arise, we turn to AI chatbots. But chatbots alone — without data — are just guessing. BioMedMCP equips Claude or ChatGPT with 16 biomedical databases and the latest research: your chatbot can now provide data-backed diagnostic leads, match symptoms against real clinical evidence, rule out unlikely conditions, and help you walk into your appointment prepared with the right questions.

## Data Sources

| Source | What it provides |
|--------|-----------------|
| **ChEMBL** (EMBL-EBI) | Drugs, compounds, mechanisms, targets |
| **RxNorm / RxClass** (US NIH/NLM) | Drug name normalisation, ATC and pharmacologic classes |
| **Europe PMC** (EMBL-EBI) | 30M+ scientific papers (PubMed, PMC, preprints) |
| **UniProt** (EMBL-EBI) | Protein info, functions, disease associations |
| **EMA** (European Medicines Agency) | Centrally authorised EU medicines |
| **AlphaFold DB** (DeepMind) | 241M predicted protein structures |
| **MedlinePlus** (NIH/NLM) | Plain-language health topics (English, Spanish) |
| **Open Targets** (EMBL-EBI/Sanger) | Disease-target associations, drug evidence |
| **OpenFDA** (US FDA) | Adverse event reports (FAERS), drug labels, recalls |
| **ClinicalTrials.gov** (US NIH/NLM) | Clinical trials worldwide |
| **OGYÉI** (Hungary) | Hungarian drug registry |
| **HPO** (Monarch Initiative / JAX) | Symptom → disease annotations (mainly rare diseases) |
| **PubChem** (US NIH/NLM) | Chemical data, GHS hazard classification |
| **ClinPGx / PharmGKB** (CC BY-SA 4.0) | Pharmacogenetic guidelines and label annotations |
| **Orphanet / Orphadata** (INSERM, CC BY 4.0) | Rare diseases: definition, inheritance, prevalence, symptoms |
| **ClinVar** (NCBI) | Clinical significance of genetic variants |

## Tools (22)
### Drugs
- `biomed_search_drug` — Drug/compound search (ChEMBL)
- `biomed_drug_mechanisms` — Mechanism of action details
- `biomed_find_alternatives` — Approved drugs with the same target (not substitutes or generics)
- `biomed_rxnorm` — Drug name normalisation, ingredients, ATC and pharmacologic classes (RxNorm)
- `biomed_drug_info` — Indications, withdrawals (Open Targets)
- `biomed_drug_adverse_events` — Adverse event statistics (FDA FAERS)
- `biomed_drug_label` — Indications, contraindications, drug interactions (FDA label)
- `biomed_drug_recalls` — Drug recalls by name, with affected lots (FDA, US market)
- `biomed_pharmacogenetics` — Which genes affect a drug: CPIC/DPWG guidelines (ClinPGx)
- `biomed_pubchem` — Chemical data, synonyms/brand names, GHS hazard classification (PubChem)

### Hungarian database
- `biomed_ogyei_search` — OGYÉI drug registry search
- `biomed_ogyei_details` — OGYÉI detailed drug page
- `biomed_ema_medicines` — Centrally authorised EU medicines (EMA)

### Protein & structure
- `biomed_protein_info` — Protein search, function (UniProt)
- `biomed_protein_structure` — AlphaFold 3D structure + confidence
- `biomed_clinvar` — Clinical significance of genetic variants by gene, rsID or HGVS (ClinVar)

### Literature & disease
- `biomed_health_topics` — Plain-language health information (MedlinePlus)
- `biomed_search_literature` — 30M+ scientific papers (Europe PMC)
- `biomed_clinical_trials` — Clinical trials by condition, drug and country (ClinicalTrials.gov)
- `biomed_disease_info` — Disease-target associations (Open Targets)
- `biomed_symptom_search` — Diseases by symptoms (Human Phenotype Ontology; mainly rare diseases)
- `biomed_rare_disease` — Rare disease details by name or ORPHA code (Orphanet)

## Quick Start

### Connect to Claude (web/mobile)
Settings → Integrations → Add MCP → paste your server URL `/mcp`

### Connect to ChatGPT
Settings → More tools → Add MCP → paste your server URL `/mcp`

### Connect to Claude Desktop
```json
{
  "mcpServers": {
    "biomed": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://YOUR-URL/mcp"]
    }
  }
}
```

### Run locally
```bash
pip install -r requirements.txt
python server.py
# → http://localhost:8001/mcp
```

### Dependencies
`requirements.txt` holds exact, tested versions (generated). To change or update them, edit `requirements.in` / `requirements-dev.in` and recompile:
```bash
uv pip compile requirements.in -o requirements.txt --python-version 3.12 --no-header
uv pip compile requirements-dev.in -o requirements-dev.txt --python-version 3.12 --no-header
```
Tests: `pip install -r requirements-dev.txt && pytest -q`.

## Example Usage

**"My doctor prescribed omeprazole. What is it? Are there alternatives?"**
1. `biomed_search_drug` → compound info from ChEMBL
2. `biomed_drug_mechanisms` → proton pump inhibitor mechanism
3. `biomed_find_alternatives` → approved drugs with the same target
4. `biomed_drug_adverse_events` → side effect profile

**"I have these symptoms — what could it be?"**
1. `biomed_disease_info` → disease-target associations, evidence types
2. `biomed_search_literature` → latest clinical research
3. `biomed_drug_info` → approved treatments

## Disclaimer

This tool is for informational purposes only. It does not constitute medical advice, diagnosis, or treatment recommendation. Data comes from publicly available scientific databases. Always consult a qualified healthcare professional.

---

# BioMedMCP — Adatokon alapuló diagnózis-segítő és felkészítés az orvosi beszélgetésre, a chatbotodban

> A chatbotod adatok nélkül találgat. A BioMedMCP 16 orvosi adatbázissal ruházza fel — diagnózis-segítő, felkészítés az orvosi beszélgetésre, tünetkereső, klinikai vizsgálatok, gyógyszertájékoztató, tudományos irodalom, egy kattintással.

**⚕️ Tájékoztató jellegű eszköz. Az orvosi konzultációt segíti, nem helyettesíti.**

## A probléma

Ha egészségügyi kérdésünk van, egyre gyakrabban fordulunk chatbotokhoz. De a chatbot önmagában — adatok nélkül — találgat. A BioMedMCP 16 orvosi adatbázissal és a legfrissebb kutatásokkal ruházza fel a Claude-ot vagy ChatGPT-t: a chatbot így már képes adatokon alapuló diagnózis-kezdeményt adni, a tüneteket valódi klinikai evidenciával összevetni, kizárni a valószínűtlen eseteket, és segíteni Önt felkészülten, a helyes kérdésekkel menni orvoshoz.

## Adatforrások

| Forrás | Mit ad? |
|--------|---------|
| **ChEMBL** (EMBL-EBI) | Gyógyszerek, hatóanyagok, mechanizmusok, célpontok |
| **RxNorm / RxClass** (US NIH/NLM) | Gyógyszernév-normalizálás, ATC- és farmakológiai osztályok |
| **Europe PMC** (EMBL-EBI) | 30M+ tudományos cikk (PubMed, PMC, preprintek) |
| **UniProt** (EMBL-EBI) | Fehérje információk, funkciók, betegség-asszociációk |
| **EMA** (Európai Gyógyszerügynökség) | Központilag engedélyezett EU-s gyógyszerek |
| **AlphaFold DB** (DeepMind) | 241M prediktált fehérjeszerkezet |
| **MedlinePlus** (NIH/NLM) | Közérthető egészségügyi tájékoztatás (angol, spanyol) |
| **Open Targets** (EMBL-EBI/Sanger) | Betegség-célpont asszociációk, gyógyszer evidencia |
| **OpenFDA** (US FDA) | Mellékhatás-jelentések (FAERS), gyógyszer-címkék, visszahívások |
| **ClinicalTrials.gov** (US NIH/NLM) | Klinikai vizsgálatok világszerte |
| **OGYÉI** (Magyarország) | Magyar gyógyszeradatbázis |
| **HPO** (Monarch Initiative / JAX) | Tünet → betegség annotációk (főként ritka betegségek) |
| **PubChem** (US NIH/NLM) | Kémiai adatok, GHS veszélyességi besorolás |
| **ClinPGx / PharmGKB** (CC BY-SA 4.0) | Gyógyszergenetikai irányelvek és címke-megjegyzések |
| **Orphanet / Orphadata** (INSERM, CC BY 4.0) | Ritka betegségek: leírás, öröklődés, előfordulás, tünetek |
| **ClinVar** (NCBI) | Genetikai variánsok klinikai besorolása |

## Eszközök (22)
### Gyógyszerek
- `biomed_search_drug` — Gyógyszer/hatóanyag keresés (ChEMBL)
- `biomed_drug_mechanisms` — Hatásmechanizmus részletek
- `biomed_find_alternatives` — Azonos célpontú engedélyezett gyógyszerek (nem helyettesítő vagy generikum)
- `biomed_rxnorm` — Gyógyszernév-normalizálás, hatóanyag, ATC- és farmakológiai osztályok (RxNorm)
- `biomed_drug_info` — Indikációk, visszavonás (Open Targets)
- `biomed_drug_adverse_events` — Mellékhatás-statisztikák (FDA FAERS)
- `biomed_drug_label` — Javallat, ellenjavallat, gyógyszer-kölcsönhatások (FDA-címke)
- `biomed_drug_recalls` — Gyógyszer-visszahívások név szerint, érintett tételekkel (FDA, amerikai piac)
- `biomed_pharmacogenetics` — Mely gének befolyásolják a gyógyszert: CPIC/DPWG ajánlások (ClinPGx)
- `biomed_pubchem` — Kémiai adatok, szinonimák és márkanevek, GHS veszélyességi besorolás (PubChem)

### Magyar adatbázis
- `biomed_ogyei_search` — OGYÉI gyógyszeradatbázis keresés
- `biomed_ogyei_details` — OGYÉI részletes adatlap
- `biomed_ema_medicines` — EU-ban központilag engedélyezett gyógyszerek (EMA)

### Fehérje & struktúra
- `biomed_protein_info` — Fehérje keresés, funkció (UniProt)
- `biomed_protein_structure` — AlphaFold 3D struktúra
- `biomed_clinvar` — Genetikai variánsok besorolása gén, rsID vagy HGVS szerint (ClinVar)

### Irodalom & betegség
- `biomed_health_topics` — Közérthető betegtájékoztatás (MedlinePlus)
- `biomed_search_literature` — 30M+ tudományos cikk (Europe PMC)
- `biomed_clinical_trials` — Klinikai vizsgálatok betegség, gyógyszer és ország szerint (ClinicalTrials.gov)
- `biomed_disease_info` — Betegség-célpont asszociációk
- `biomed_symptom_search` — Betegségek tünetek alapján (Human Phenotype Ontology; főként ritka betegségek)
- `biomed_rare_disease` — Ritka betegség adatai név vagy ORPHA-kód szerint (Orphanet)

## Használati példák

**"Anyának felírták az omeprazole-t. Mi ez? Van alternatíva?"**
1. `biomed_search_drug` → hatóanyag info
2. `biomed_drug_mechanisms` → protonpumpa-gátló mechanizmus
3. `biomed_find_alternatives` → azonos célpontú engedélyezett gyógyszerek
4. `biomed_drug_adverse_events` → mellékhatás-profil

**"Ezek a tüneteim vannak — mi lehet ez?"**
1. `biomed_disease_info` → betegség-célpont asszociációk
2. `biomed_search_literature` → legfrissebb klinikai kutatások
3. `biomed_drug_info` → engedélyezett kezelések

## Jogi nyilatkozat

Ez az eszköz kizárólag tájékoztató célú. Nem minősül orvosi tanácsadásnak, diagnózisnak vagy kezelési javaslatnak. Az adatok nyilvánosan elérhető tudományos adatbázisokból származnak. Mindig konzultáljon képzett egészségügyi szakemberrel.
