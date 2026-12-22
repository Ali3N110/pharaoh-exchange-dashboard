"""DefiLlama: per-version volume, fees, holder revenue and TVL for Pharaoh, plus Avalanche DEX totals.

Pharaoh is listed as five protocols under parent#pharaoh-exchange. The two current deployments
(V3 concentrated liquidity and V3 Legacy) launched 2025-10-08, DLMM 2026-05-13. "Pharaoh CL" and
"Pharaoh Legacy" are the 2023/2024 deployments that still hold some liquidity.
"""
from ..net import http_json
from ..series import utc_day

LLAMA = "https://api.llama.fi"
VERSIONS = [  # (key, DefiLlama slug, label)
    ("v3", "pharaoh-v3", "V3 (CL)"),
    ("dlmm", "pharaoh-dlmm", "DLMM"),
    ("v3_legacy", "pharaoh-v3-legacy", "V3 Legacy"),
    ("cl_old", "pharaoh-cl", "CL (2023)"),
    ("legacy_old", "pharaoh-legacy", "Legacy (2024)"),
]


def _chart(j):
    return {utc_day(t): float(v) for t, v in j.get("totalDataChart", [])}


def volume(slug):
    return _chart(http_json(f"{LLAMA}/summary/dexs/{slug}?excludeTotalDataChartBreakdown=true", timeout=120))


def fees(slug, data_type="dailyFees"):
    return _chart(http_json(f"{LLAMA}/summary/fees/{slug}?dataType={data_type}&excludeTotalDataChartBreakdown=true",
                            timeout=120))


def tvl(slug):
    """Daily TVL on Avalanche. DefiLlama stamps each point at 00:00 UTC of the day after the snapshot
    for past days; a point at D 00:00 is the value at the end of D-1, so it is shifted back one day.
    The live point (not at a day boundary) is dropped."""
    j = http_json(f"{LLAMA}/protocol/{slug}", timeout=120)
    rows = (j.get("chainTvls", {}).get("Avalanche") or {}).get("tvl") or j.get("tvl") or []
    out = {}
    for r in rows:
        ts = int(r["date"])
        if ts % 86400:
            continue
        out[utc_day(ts - 86400)] = float(r["totalLiquidityUSD"])
    return out


def tvl_tokens(slug):
    """{day: {TOKEN: USD}} behind the TVL series, with the same one-day shift as tvl()."""
    rows = http_json(f"{LLAMA}/protocol/{slug}", timeout=120)["chainTvls"]["Avalanche"]["tokensInUsd"]
    return {utc_day(int(r["date"]) - 86400): {k.upper(): float(v) for k, v in r["tokens"].items()}
            for r in rows if int(r["date"]) % 86400 == 0}


def tvl_now(slug):
    j = http_json(f"{LLAMA}/tvl/{slug}", timeout=60)
    return float(j)


def avalanche_dex_total():
    j = http_json(f"{LLAMA}/overview/dexs/Avalanche?excludeTotalDataChartBreakdown=true", timeout=120)
    return _chart(j)
