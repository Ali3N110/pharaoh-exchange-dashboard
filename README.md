# Pharaoh Exchange Dashboard

Daily data for Pharaoh Exchange, the Avalanche DEX: volume, TVL, fees, trades, traders, PHAR burn, xPHAR and p33.

Live: https://ali3n110.github.io/pharaoh-exchange-dashboard/

A static page on GitHub Pages and a daily GitHub Action that fetches the data, checks it against a second source and publishes JSON. No backend, no API keys.

## What it shows

| Section | Metrics | Source |
|---|---|---|
| Volume | Daily volume by deployment (V3, DLMM, V3 Legacy, CL 2023, Legacy 2024), cumulative volume, share of Avalanche DEX volume | DefiLlama |
| Liquidity | TVL by deployment, volume to TVL | V3: sum of the indexer's pools; others: DefiLlama |
| Fees | Swap fees, the part paid to xPHAR voters, fee rate in bps, voter share | DefiLlama |
| Trades and traders | Swaps per day by pool type, unique and new traders, all-time traders, average swap size (since the V3 launch, 2025-10-08) | Pharaoh indexer |
| PHAR, xPHAR, p33 | Price, FDV, minted / supply / burned, daily burn, conversions and exits, xPHAR supply, p33 rate and share | Avalanche RPC (contract state), Routescan (mint and burn logs), Pharaoh indexer (conversions, exits, price) |
| Pools | Largest 25 pools by TVL with 30-day volume and fees | Pharaoh indexer |

Contracts: PHAR `0x13a466998ce03db73abc2d4df3bbd845ed1f28e7`, xPHAR `0xe8164ea89665dab7a553e667f81f30cfda736b9a`, p33 `0x26e9dbe75aed331e41272bece932ff1b48926ca9`.

## How the numbers are checked

Every run writes `data/validation.json`. A failed hard check stops the publish and the page keeps the last good data (`data/health.json` says so). Main checks:

- V3 TVL (sum of pools) vs DefiLlama on days DefiLlama prices every large token (5%); DLMM TVL vs the indexer (10%); DefiLlama volume vs the indexer (logged, DefiLlama reads the indexer).
- 7-day volume of the three busiest V3 pools: indexer vs GeckoTerminal candles (5%; logged as skipped when GeckoTerminal rate-limits).
- Swaps of the busiest V3 pool on the last day: indexer vs raw Swap logs from Routescan (exact).
- PHAR burned per day: mints minus supply change vs burn Transfer logs (0.01%); xPHAR `totalBurned()` change vs burn logs from xPHAR (0.01%); convert penalty equals half of PHAR converted (0.1%).
- xPHAR supply and p33 rate: RPC vs indexer (0.5%). PHAR price: indexer vs CoinGecko (5%).
- No gaps, no negative values, no 10x day-over-day jumps in the last 30 days, supply never above the 1B cap.

`scripts/verify_headlines.py` recomputes the KPIs by a separate code path (own HTTP, bisection block search, indexer day data, GeckoTerminal price).

## Run it

```
python -m unittest discover -s tests
python scripts/build_data.py          # exit 0 ok, 1 error, 2 validation failed
python scripts/verify_headlines.py
python scripts/check_render.py        # every chart draws in headless Chrome/Edge
python -m http.server                 # then open http://localhost:8000
```

Python 3.10+ standard library only. Charts use [uPlot](https://github.com/leeoniya/uPlot) (MIT, vendored).

Built by [Ali3N](https://x.com/0x_Ali3N). Not affiliated with Pharaoh. Not financial advice. MIT license.
