#!/usr/bin/env python3
"""Recompute the headline KPIs by a second, independent code path and compare with data/kpis.json.

Shares no code with scripts/monitor: its own HTTP calls, date math, block search and unit conversion.
Where possible it also uses a different provider or method than the pipeline. Run after build_data.py.
"""
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RPC = "https://api.avax.network/ext/bc/C/rpc"
IX = "https://gateway.kingdom.dev/avalanche/subgraph/v1/graphql"
RS = "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api"
GT = "https://api.geckoterminal.com/api/v2/networks/avax"
PHAR = "0x13a466998ce03db73abc2d4df3bbd845ed1f28e7"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO = "0x" + "0" * 64
HDR = {"User-Agent": "pharaoh-dashboard-verify", "Content-Type": "application/json", "Accept": "application/json"}


def get(url, body=None, tries=6):
    for i in range(tries):
        try:
            data = json.dumps(body).encode() if body is not None else None
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=HDR), timeout=120) as r:
                return json.loads(r.read())
        except Exception:  # noqa: BLE001
            if i == tries - 1:
                raise
            time.sleep(4 * (i + 1))


def call(method, params):
    j = get(RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in j:
        raise RuntimeError(j["error"])
    return j["result"]


def q(query):
    j = get(IX, {"query": query})
    if j.get("errors"):
        raise RuntimeError(j["errors"])
    return j["data"]


def midnight(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def first_block_at(ts):
    """Plain bisection on block timestamps (the pipeline uses a Routescan hint, then verifies on the RPC)."""
    lo, hi = 1, int(call("eth_blockNumber", []), 16)
    while lo < hi:
        mid = (lo + hi) // 2
        if int(call("eth_getBlockByNumber", [hex(mid), False])["timestamp"], 16) >= ts:
            hi = mid
        else:
            lo = mid + 1
    return lo


def total_supply(block):
    return int(call("eth_call", [{"to": PHAR, "data": "0x18160ddd"}, hex(block)]), 16)


def mints_until(block):
    """Sum of PHAR minted (Transfer from the zero address) up to and including `block`, in wei."""
    url = (f"{RS}?module=logs&action=getLogs&address={PHAR}&topic0={TRANSFER}&topic1={ZERO}"
           f"&topic0_1_opr=and&fromBlock=0&toBlock={block}&page=1&offset=1000")
    logs = get(url)["result"]
    assert len(logs) < 1000, "more than one page of mints"
    return sum(int(x["data"], 16) for x in logs)


def ix_days(entity, first, last):
    rows = q('{ %s(where:{chainId:{_eq:43114}}, order_by:{startOfDay:desc}, limit:100){ startOfDay volumeUSD feesUSD tvlUSD } }' % entity)[entity]
    out = {}
    for r in rows:
        d = datetime.fromtimestamp(int(r["startOfDay"]), timezone.utc).date()
        if first <= d <= last:
            out[d] = r
    return out


def llama_tvl(slug, d):
    """End-of-day TVL: DefiLlama's point stamped 00:00 UTC of the next day."""
    d = d if isinstance(d, date) else date.fromisoformat(d)
    pts = {int(r["date"]): r["totalLiquidityUSD"] for r in get(f"https://api.llama.fi/protocol/{slug}")["chainTvls"]["Avalanche"]["tvl"]}
    return pts[midnight(d + timedelta(days=1))]


def distinct_traders(d):
    """Every ClSwap and LegacySwap origin on day d, paged by id, counted in Python."""
    a, b = midnight(d), midnight(d) + 86400
    seen = set()
    for ent in ("ClSwap", "LegacySwap"):
        last_id = ""
        while True:
            rows = q('{ %s(where:{chainId:{_eq:43114}, timestamp:{_gte:"%d", _lt:"%d"}, id:{_gt:"%s"}}, order_by:{id:asc}, limit:1000){ id origin } }'
                     % (ent, a, b, last_id))[ent]
            seen.update(r["origin"].lower() for r in rows)
            if len(rows) < 1000:
                break
            last_id = rows[-1]["id"]
    return len(seen)


def main():
    k = json.load(open(os.path.join(ROOT, "data", "kpis.json")))
    meta = json.load(open(os.path.join(ROOT, "data", "meta.json")))
    trades = json.load(open(os.path.join(ROOT, "data", "trades.json")))
    lcd = date.fromisoformat(meta["last_complete_day"])
    start30 = lcd - timedelta(days=29)
    rows = []

    def row(name, published, recomputed, how, tol):
        diff = None if not published or recomputed is None else abs(published - recomputed) / abs(published) * 100
        ok = diff is not None and diff <= tol
        rows.append((name, published, recomputed, diff, tol, "ok" if ok else "CHECK", how))

    # 1-2. Volume and fees: DefiLlama, all five deployments (the pipeline publishes the indexer for the three current ones).
    days = [start30 + timedelta(days=i) for i in range(30)]
    slugs = ("pharaoh-v3", "pharaoh-dlmm", "pharaoh-v3-legacy", "pharaoh-cl", "pharaoh-legacy")

    def llama_30d(path):
        tot = 0.0
        for s in slugs:
            pts = {datetime.fromtimestamp(int(t), timezone.utc).date(): v for t, v in get(f"https://api.llama.fi/summary/{path.format(s)}")["totalDataChart"]}
            if not all(d in pts for d in days):
                return None
            tot += sum(pts[d] for d in days)
        return tot
    row("Volume, last 30 days", k["volume_30d"]["value"], llama_30d("dexs/{}"), "DefiLlama, five adapters", 5.0)
    row("Swap fees, last 30 days", k["fees_30d"]["value"], llama_30d("fees/{}?dataType=dailyFees"), "DefiLlama, five adapters", 10.0)

    # 3. TVL of the current deployments: DefiLlama's three adapters, priced from on-chain balances (published V3 is the sum of the indexer's pools)
    dex = json.load(open(os.path.join(ROOT, "data", "dex.json")))
    cur = sum(dex[c][-1] for c in ("tvl_v3", "tvl_dlmm", "tvl_v3_legacy"))
    ix = [ix_days(e, lcd, lcd) for e in ("ClProtocolDayData", "LegacyProtocolDayData", "DLMMProtocolDayData")]
    row("TVL, V3 + Legacy + DLMM", cur, sum(llama_tvl(s, lcd) for s in ("pharaoh-v3", "pharaoh-dlmm", "pharaoh-v3-legacy")), "DefiLlama, three adapters", 5.0)

    # 4. Traders on the last day: every swap row fetched and counted (pipeline pages distinct origins)
    row(f"Traders on {lcd}", trades["traders"][-1], distinct_traders(lcd), "all ClSwap+LegacySwap origins counted in Python", 0.0)

    # 5-6. PHAR burned: supply at two boundaries found by bisection, mints summed from raw logs
    b0, b1 = first_block_at(midnight(start30)), first_block_at(midnight(lcd + timedelta(days=1)))
    s0, s1 = total_supply(b0 - 1), total_supply(b1 - 1)
    m0, m1 = mints_until(b0 - 1), mints_until(b1 - 1)
    row("PHAR burned, last 30 days", k["burned_30d"]["value"], ((m1 - m0) - (s1 - s0)) / 10 ** 18,
        "mints minus supply change, bisection boundaries", 0.001)
    row("PHAR burned, all time", k["burned_all_time"]["value"], (m1 - s1) / 10 ** 18, "all mints minus supply at end of day", 0.001)

    # 7. Price: GeckoTerminal daily close of the deepest PHAR pool (pipeline uses the indexer, checked against CoinGecko)
    try:
        pools = get(f"{GT}/tokens/{PHAR}/pools?page=1", tries=3)["data"]
        p = max((x for x in pools if "p33" not in x["attributes"]["name"].lower()), key=lambda x: float(x["attributes"]["reserve_in_usd"] or 0))
        side = "base" if p["relationships"]["base_token"]["data"]["id"].endswith(PHAR) else "quote"
        c = get(f"{GT}/pools/{p['attributes']['address']}/ohlcv/day?aggregate=1&limit=5&currency=usd&token={side}", tries=3)
        closes = {datetime.fromtimestamp(r[0], timezone.utc).date(): r[4] for r in c["data"]["attributes"]["ohlcv_list"]}
        row("PHAR price", k["price"]["value"], closes.get(lcd), f"GeckoTerminal close, {p['attributes']['name']}", 5.0)
    except Exception as e:  # noqa: BLE001
        row("PHAR price", k["price"]["value"], None, f"GeckoTerminal unavailable: {e}", 5.0)

    print(f"Headline verification for {lcd} (UTC)\n")
    print(f"{'metric':30} {'published':>18} {'recomputed':>18} {'diff %':>8} {'tol %':>6}  status  method")
    for n, p, r, d, t, s, how in rows:
        fp = f"{p:,.4f}" if p is not None else "n/a"
        fr = f"{r:,.4f}" if r is not None else "n/a"
        fd = f"{d:.4f}" if d is not None else "n/a"
        print(f"{n:30} {fp:>18} {fr:>18} {fd:>8} {t:>6}  {s:6}  {how}")
    print("\nNot recomputed by a second path: TVL of the 2023 and 2024 deployments (DefiLlama only), share of Avalanche DEX volume (DefiLlama only), trades per day 30-day average"
          " (the pipeline checks one pool's swaps against raw Swap logs every run), all-time traders.")
    return 0 if all(r[5] == "ok" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
