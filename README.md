# Arsenale

> **Status: early development.** Interfaces, data and outputs change often. Not yet for production use.

Arsenale is an industrial-readiness intelligence platform for European defence. Europe is spending more on defence than it has in decades, and EU programmes such as SAFE now require most of each product's component cost to come from European sources. Prime contractors and their SME suppliers need to know two things fast: how European their bill of materials really is, and whether the supplier base can deliver the volumes being ordered.

Arsenale answers both:

- **Content Check** (v0.1, working): audits a bill of materials against the SAFE European-content rule and proposes the fastest, cheapest supplier swaps to get above the threshold.
- **Capacity terminal** (in progress): maps the Italian and European defence supply base from public procurement records and company filings, and models capacity, backlog and exposure to geographic stress.
- **Open tenders** (v0.1, working): live defence calls for competition from TED, each matched to the EU firms that have already sold what it buys.
- **Investor screen** (v0.1, working): ownership, demand momentum and a capital-need verdict for defence SMEs, with one-page tear sheets.

Built in Python (FastAPI, pandas), with an HTML front end and an Excel report output.

## Roadmap

- [x] Content Check: BOM parsing (EN/IT headers), origin resolution, SAFE verdict, swap optimiser, Excel report
- [x] Public supplier registry built from procurement records
- [ ] Capacity model and backlog pipeline calibrated on company filings
- [ ] Interactive capacity terminal
- [x] Open tenders from TED matched to firms that can supply them
- [x] Investor screen and tear sheets
- [ ] Tender alerts per supplier list; Italian calls from ANAC; EDF calls
- [ ] Calibration of requalification times and EU-sourcing premiums with buyers

## Content Check (v0.1)

Upload a bill of materials. You get back:

- **The European content share**, shown three ways: *confirmed* (origin declared or matched in the supplier registry), *likely* (adds origins that rest only on the supplier's country), and *best case* (assumes every unknown origin turns out European).
- **A verdict** against SAFE Art. 16(8). The rule: components from outside the EU, EEA-EFTA and Ukraine may make up at most 35% of component cost, and nothing may come from a third country that contravenes EU security interests.
- **The fastest route above the threshold**: the swaps with the shortest requalification first, then the cheapest. A safety margin is applied on top (3 points by default).
- **Questions for the client**: who actually makes the parts bought through distributors, and which origins conflict with the registry.
- **An Excel report** with a counsel sign-off line.

![Audit page](docs/audit.png)

### Run it

```bash
pip install -e '.[dev]'
arsenale-check serve            # http://127.0.0.1:8000
```

Then click **Run the sample audit**. The sample is a fictional UAV ground control station: 12 lines, €55.7k.
It fails at 60.7% confirmed, and three swaps take it to 69.8% in 3 months for about €540 a unit.

Command line, no browser:

```bash
arsenale-check bom.xlsx --product "GCS block 2" --report out.xlsx --margin 3
arsenale-check bom.xlsx --agreement GB     # count GB only once counsel confirms an agreement covers it
```

Exit codes: `0` pass, `1` at risk, `3` fail, `2` unreadable file.

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ARSENALE_DB_URL` | `sqlite:///~/.arsenale/arsenale.db` | where audits are stored |
| `ARSENALE_PASSWORD` | unset | turns on HTTP Basic auth |
| `ARSENALE_USER` | `arsenale` | Basic auth user name |

### Input format

Excel (`.xlsx`) or CSV. Column headers are read in English or Italian. The file needs a description or part number, plus either a unit cost and quantity or an extended cost.

Optional columns, which make the result sharper:

- supplier
- manufacturer
- country of origin
- supplier country
- supplier VAT number
- category

The header row can sit below title rows, and total rows are skipped. Download `/template.xlsx` from the running app to get the layout.

### How origin is decided

The sources below are checked in order. The first one that answers sets the origin.

1. **Declared origin** in the file (confidence: high).
2. **Manufacturer found in the registry**, matched by VAT number or by name (high or medium).
3. **Supplier found in the registry**, used only when that supplier is itself a manufacturer (medium).
4. **Supplier country** as a proxy (low). It never counts toward the confirmed share.

If the supplier is a distributor and no manufacturer is named, the origin stays **unknown** and the line becomes a question for the client.

### Rules and data

- `rules/safe.toml`: the threshold and the country classes. "Agreement" countries (CA, GB, KR, JP) count as eligible only when switched on. China is set to *review*; RU, BY, IR and KP are *restricted*.
- `data/registry/suppliers_PUBLIC.csv`: the **public registry**, built from procurement records (see below). The app uses it when it exists. Override with `ARSENALE_SUPPLIERS=path.csv`.
- `data/suppliers_SAMPLE.csv`: **24 fictional companies.** The sample audit and the tests always use this file.
- `data/categories.csv`: requalification months and the premium for an EU source, per category. These are **assumptions** and must be calibrated with buyers.

### Tests

```bash
pytest
```

## Terminal (`/terminal`)

Supplier capacity intelligence for supply-chain teams. It answers three questions: *who can build this, do they have room, and who stops delivering if a supplier country stops shipping?*

- **Find suppliers:** 5,689 firms with defence awards since late 2023. Filter by component, segment, country, capacity status and ownership (hide firms controlled from outside the EU/EEA). Each row shows:
  - awards since 2024;
  - Italian public backlog;
  - capacity saturation, now and in 12 months;
  - output under a default shock (China stops shipping for 6 months).

  The filtered list exports to CSV.
- **Firm page:**
  - quarterly award value and the latest awards, linked to TED;
  - open public contracts;
  - the capacity arithmetic, with editable assumptions;
  - critical inputs and their origin shares;
  - a month-by-month output curve under any blocking scenario;
  - who else sold the same things: IDF-weighted overlap of CPV classes, EU/EEA only, firms with room first;
  - ownership: GLEIF parent, or the reason a parent is not disclosed.
- **Stress test:** block one or more countries for 1–12 months. You see how many firms lose output and what binds, plus every affected firm with its monthly output and the demand that slips. It can be filtered by segment, country, or your own supplier list.
- **Open tenders:** open defence calls on TED (defence directive, or military CPV groups), soonest deadline first. Each one lists the EU/EEA firms that have won awards for the same CPV classes, ranked by fit and by how many such awards they won, with their capacity status. Filter by buyer country, deadline, or "firms from IT" to see where Italian suppliers could bid. Every firm page shows the open tenders it fits.
- **Investor screen:** firms ranked by capital need (orders beyond capacity, order book in years of revenue, capex against peers, award momentum, leverage), with the owner type and a one-page tear sheet per firm.
- **My suppliers:** upload your supplier list (name or VAT, optionally country and spend). Each line is matched to the registry, and you see saturated suppliers, foreign-controlled suppliers, and your spend exposed under a shock. Unmatched suppliers are listed so you can see the gaps. Lists stay in the local database.

What the numbers are, and aren't:

| Figure | Built from | Caveat |
|---|---|---|
| Capacity now | revenue ÷ utilisation (default 80%) | Needs filed accounts (AIDA, Italy). Without them the firm shows "needs revenue". |
| Committed demand | reported backlog × burn rate, else public contracts due in 12 months | Public contracts alone are a **floor**: orders from primes and exports are missing. |
| Capacity in 12 months | + growth capex × asset turnover + hiring ramp + announced plants | Parameters in `terminal/model.py`. |
| Critical inputs | the firm's own profile, else **inferred** from what it sells (`SEGMENT_INPUTS`) | Inferred profiles are marked; magnets and rare earths are never inferred, because they would double-count motors. |
| Origin shares | Italy's imports by CN code, Eurostat Comext 2025, direct and look-through | Replacement time, ceiling and stock cover per input are **assumptions** (`data/terminal/input_categories.csv`). |

Data files live in `data/terminal/`. Rebuild the Italian backlog with:

```bash
python pipelines/backlog_pipeline.py --companies data/terminal/companies_IT.csv --mode full \
  --cig-years 2023 2024 2025 --cig-increments --raw data/raw/anac_full --out out/backlog_IT
```

Then copy `out/backlog_IT/company_summary.csv` to `data/terminal/backlog_IT.csv`, and `contracts.csv` to `contracts_IT.csv`.

To load revenue, export AIDA for `data/terminal/aida_tax_codes.txt` and run:

```bash
python pipelines/aida_import.py export.xlsx --signals data/terminal/signals.csv
```

Refresh the open tenders (TED, a minute or two):

```bash
python pipelines/registry/ted_tenders.py          # writes data/terminal/tenders.csv
```

How a firm is matched to a tender: the tender's CPV codes are cut to their meaningful prefix (trailing zeros dropped) and matched both ways against the 5-digit classes of the firm's past awards, so a call for `35300000` fits a firm that sold `35330` ammunition. Each tender code is weighted by how many firms it matches, `log(firms / firms matched)`, so a generic code such as `50000000` repair services weighs little and a specific one such as `35331` cartridges weighs a lot. A firm fits when it covers at least half the tender's weight. Hidden by default, because they fit almost everyone: frameworks listing more than 12 classes, qualification systems open for over a year, and notices with only division-level, non-military codes (repairs, construction, software). A fit says the firm has sold these goods before, not that it holds the clearance or certification the call requires. Italian defence buyers publish little on TED, so Italian calls are under-represented.

## Public supplier registry (`pipelines/registry/`)

Who counts as a supplier: cities, provinces and regions buy pistols, ammunition and uniforms for local police and game wardens under the same CPV codes as an army. An ANAC winner whose top buyers are all local government, and that never won a defence award on TED, is left out (gun shops, tailors, shooting clubs). So are winners that are public bodies or clubs rather than companies (regiments, commands, universities, shooting-range sections). A name with "armeria" is a reseller. `build_registry.py` prints how many it dropped.

```bash
python pipelines/registry/ted_winners.py          # EU: TED defence contract awards (eForms, late 2023 on)
python pipelines/registry/anac_defence.py         # Italy: ANAC awards by defence buyers or military CPV
python pipelines/registry/build_registry.py       # merge into data/registry/suppliers_PUBLIC.csv
python pipelines/registry/enrich.py --limit 500   # VIES VAT check + GLEIF ultimate parent (slow, resumable)
python pipelines/registry/build_registry.py       # rebuild to pick up the enrichment
```

| Source | What it gives | Limits |
|---|---|---|
| [TED](https://ted.europa.eu) | Winners of defence-directive and military-CPV awards, EU-wide: name, country, VAT or national ID, size, sometimes owner nationality | Structured winner fields only exist from the late-2023 eForms switch. Italy publishes little defence procurement here. |
| [TED](https://ted.europa.eu) contract notices | Open calls: subject, buyer, CPV codes, deadline for tenders or requests to participate, estimated value when published | Value missing on over half the notices; restricted procedures publish only the request deadline |
| [ANAC](https://dati.anticorruzione.it) | Italian award winners by tax code, filtered by defence buyer or military CPV, 2024 on | Italy only; noisy (energy, cleaning, resellers), so only firms with industrial CPV codes are kept |
| [VIES](https://ec.europa.eu/taxation_customs/vies/) | Whether a VAT number is valid; registered name | Some member states are down at times; retried later |
| [GLEIF](https://www.gleif.org) | Legal entity identifier (LEI) and **ultimate parent** | Only firms that hold an LEI; matched on name + country, score ≥ 90 |

What this registry is, and isn't:

- **Every firm is `unverified`.** A contract award shows a firm *sold* something to a defence buyer, not that it *makes* it. A BOM line matched to one of these firms counts as *likely*, never *confirmed*, and generates a question for the client.
- **Categories come from CPV codes** through a heuristic mapping in `build_registry.py`. A CPV code says what was *sold*, so resellers show up under component categories. Names that look like resellers are tagged `distributor` and never proposed as substitutes.
- **It sees primes and integrators, not the component tier.** Tier-2 and tier-3 suppliers sell to primes, not to ministries, so they rarely appear in procurement data. Covering them needs trade-show exhibitor lists, association member directories and client BOMs.
- **Foreign control is flagged.** If GLEIF or TED shows a parent outside the eligible countries, the line gets a `foreign_control` note, and the firm is never proposed as a substitute.

## Pipelines (`pipelines/`)

Research tooling behind the capacity terminal (`terminal/terminal.html`):

- **ANAC backlog pipeline**
- **Capacity model**
- **AIDA importer**
- **Geopolitical stress test** on Eurostat Comext trade flows

These need `pip install -e '.[pipelines]'`.

## Ground rules

- Client bills of materials stay private to that client's deployment. Nothing from them feeds a shared dataset.
- The shared supplier graph is built from public sources only.
- No brokering of arms, and no public maps of supply chokepoints.

## Disclaimer

Content Check computes shares from the bill of materials, the declared origins and its registry. Two questions are legal calls: whether a component originates in a given country, and whether an agreement covers a third country. Counsel signs them off before a report is relied on in a bid.
