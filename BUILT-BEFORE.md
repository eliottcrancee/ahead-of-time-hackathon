# BUILT-BEFORE — team Amont

**In short.** Before the event, we chose the subject (anomaly monitoring for a hydro dam, the Génissiat dam on the Rhône) and did background research. No product code was written before the event. The team chose the architecture and the stack on site, on 5 December 2026. Apart from the items below, everything we wrote in this repository was written during the event.

## Prepared on 4 December 2026, the evening before

| What | Where | Used in the product? |
|---|---|---|
| Offline install package: third-party installers and model weights (Python, torch, Timestral 5M–209M), plus our build and check scripts | Package not in the repository; our scripts in `prep/paquet/` | Install fallback for the venue Wi-Fi only |
| Public river data from Hub'Eau, the French public water-data API: flow and water level, 4 November to 4 December 2026 | Fetch scripts and light series of the demo stations in `prep/hubeau/`; raw files (211 MB) not in the repository | Yes, as one of our two data sources |
| One feasibility test: Timestral 28M and 123M against persistence on French dam stations, pass rules frozen before the first run | `prep/killtest/test_k_france.py`, results in `prep/killtest/RESULTATS-K-FRANCE.md` | Its figures are quoted in `docs/STACK-ET-PROJET.md`, section 6 |
| Background research notes produced with AI models, including architecture ideas | Not in the repository | Read by one of us as input; not code |

The files in `prep/` are unchanged since they were written. `prep/killtest/test_shieldstral.py` was written on 5 December at 11:30, during the event: a memory and latency measurement, not product code.

The HAI 23.05 industrial dataset is public (github.com/icsdataset/hai); its ingestion into ClickHouse was written on site.

## Development tooling, not judged

We code with Mistral Vibe and other coding assistants, some with personal settings prepared before the event. They are not part of the product.
