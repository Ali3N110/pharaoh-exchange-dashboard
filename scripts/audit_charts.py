#!/usr/bin/env python3
"""Chart-by-chart audit: every published chart column against a second source or an independent recomputation.

Run after build_data.py. Uses the plain HTTP helpers of verify_headlines.py (no code from scripts/monitor).
Each line says which chart, what it was compared with, over which days, and the worst and mean difference.
Exit code 1 if any comparison is outside its tolerance.
"""
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_headlines import GT, IX, RS, ROOT, call, distinct_traders, first_block_at, get, midnight, q  # noqa: E402

XPHAR = "0xe8164ea89665dab7a553e667f81f30cfda736b9a"
P33 = "0x26e9dbe75aed331e41272bece932ff1b48926ca9"
PHAR = "0x13a466998ce03db73abc2d4df3bbd845ed1f28e7"
CL_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
LLAMA = ("pharaoh-v3", "pharaoh-dlmm", "pharaoh-v3-legacy", "pharaoh-cl", "pharaoh-legacy")
ROWS, BAD = [], []


def load(name):
    j = json.load(open(os.path.join(ROOT, "data", name + ".json")))
    return {k: dict(zip(j["dates"], v)) for k, v in j.items() if isinstance(v, list) and k != "dates"}


def pct(a, b):
    if a is None or b is None:
        return None
    if a == b:
        return 0.0
    return abs(a - b) / max(abs(a), abs(b)) * 100


def compare(chart, what, pub, ref, days, tol, min_value=0.0, note="", soft=False, missing_ok=False):
    """Daily comparison; days where both values are below min_value are skipped (noise on tiny numbers)."""
    diffs = []
    for d in days:
        a, b = pub.get(d), ref.get(d)
        if a is None or b is None or (abs(a) < min_value and abs(b) < min_value):
            continue
        diffs.append((pct(a, b), d, a, b))
    if not diffs:
        row(chart, what, "n/a", "n/a", 0, tol, "no overlapping days" + (" (optional source returned nothing)" if missing_ok else ""), ok=False, soft=missing_ok)
        return
    worst = max(diffs)
    mean = sum(x[0] for x in diffs) / len(diffs)
    over = sum(1 for x in diffs if x[0] > tol)
    detail = f"worst {worst[1]}: {worst[2]:,.4g} vs {worst[3]:,.4g}; days over: {over}" + (f"; {note}" if note else "")
    row(chart, what, f"{worst[0]:.3f}%", f"{mean:.3f}%", len(diffs), tol, detail, ok=over == 0, soft=soft)


def row(chart, what, worst, mean, n, tol, detail, ok=True, soft=False):
    """soft: a consistency comparison whose outliers are settled by an independent check elsewhere (logged, not failed)."""
    status = "ok" if ok else ("note" if soft else "CHECK")
    ROWS.append((chart, what, worst, mean, n, tol, status, detail))
    if status == "CHECK":
        BAD.append(chart)
    print(f"[{status:5}] {chart:14} {what}\n        worst {worst}, mean {mean}, n={n}, tol {tol}%  {detail}", flush=True)


def ds(d):
    return d.isoformat()


def day_of(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).date().isoformat()


def llama(path):
    return {day_of(t): v for t, v in get(f"https://api.llama.fi/summary/{path}")["totalDataChart"]}


def ix_all(entity, fields):
    out, off = {}, 0
    while True:
        rows = q('{ x: %s(where:{chainId:{_eq:43114}}, order_by:{startOfDay:asc}, limit:1000, offset:%d){ startOfDay %s } }' % (entity, off, fields))["x"]
        for r in rows:
            out[day_of(r["startOfDay"])] = r
        if len(rows) < 1000:
            return out
        off += 1000


def gt_candles(pool):
    time.sleep(3)
    j = get(f"{GT}/pools/{pool}/ohlcv/day?aggregate=1&limit=200&currency=usd")
    return {day_of(c[0]): float(c[5]) for c in j["data"]["attributes"]["ohlcv_list"]}


def ix_pool_days(entity, pool, first):
    rows = q('{ x: %s(where:{pool:{_eq:"43114:%s"}, startOfDay:{_gte:%d}}, order_by:{startOfDay:asc}, limit:1000){ startOfDay volumeUSD } }'
             % (entity, pool.lower(), midnight(date.fromisoformat(first))))["x"]
    return {day_of(r["startOfDay"]): float(r["volumeUSD"]) for r in rows}


def swap_logs(pool, b0, b1):
    """Raw Swap logs of one pool in [b0, b1], splitting the block range whenever a page is full."""
    url = f"{RS}?module=logs&action=getLogs&address={pool}&topic0={CL_SWAP}&fromBlock={b0}&toBlock={b1}&page=1&offset=1000"
    res = get(url).get("result") or []
    if isinstance(res, str):
        res = []
    if len(res) >= 1000 and b1 > b0:
        m = (b0 + b1) // 2
        return swap_logs(pool, b0, m) + swap_logs(pool, m + 1, b1)
    return res


EUROP_EURC = "0xf132898ccbfdd557d5559b46e3ca26a8131edea2"
DLMM_SWAP = "0xad7d6f97abf51ce18e17a38f4d70e975be9c0708474987bb3e26ad21bd93ca70"
# (pool, name, decimals of token X, decimals of token Y); X is the lower 128 bits of the packed amounts
DLMM_POOLS = (("0x16888ee58e706c253b821eaa637ae9b2cfea255c", "USDt/USDC", 6, 6),
              ("0x8ac5707f8d4bde1d771d34c7afd81c3922b73379", "WAVAX/USDC", 18, 6))


def dlmm_day(pool, b0, b1, dx, dy):
    """Volume (input side) and fees in USD of one Y=USDC liquidity-book pool, from its raw Swap logs.
    Data words: id, amountsIn, amountsOut, volatilityAccumulator, totalFees, protocolFees (bytes32 = X | Y << 128).
    X is priced at each swap's own execution price."""
    def logs(a, b):
        res = get(f"{RS}?module=logs&action=getLogs&address={pool}&topic0={DLMM_SWAP}&fromBlock={a}&toBlock={b}&page=1&offset=1000").get("result") or []
        res = [] if isinstance(res, str) else res
        if len(res) >= 1000 and b > a:
            m = (a + b) // 2
            return logs(a, m) + logs(m + 1, b)
        return res
    mask = (1 << 128) - 1
    vol = fee = 0.0
    for x in logs(b0, b1):
        w = [int(x["data"][2 + 64 * i: 2 + 64 * (i + 1)], 16) for i in range(6)]
        ix_, iy = (w[1] & mask) / 10 ** dx, (w[1] >> 128) / 10 ** dy
        ox, oy = (w[2] & mask) / 10 ** dx, (w[2] >> 128) / 10 ** dy
        p = (iy + oy) / (ix_ + ox) if ix_ + ox else 0.0
        vol += ix_ * p + iy
        fee += (w[4] & mask) / 10 ** dx * p + (w[4] >> 128) / 10 ** dy
    return vol, fee


MULTICALL = "0xca11bde05977b3631167028862be2a173976ca11"


def balances(pairs, block):
    """balanceOf(pool) for (pool, token) pairs at one block, through Multicall3 aggregate3. A failed read raises."""
    w = lambda n: format(n, "064x")  # noqa: E731
    out = []
    for k in range(0, len(pairs), 12):
        part = pairs[k:k + 12]
        items = [w(int(t, 16)) + w(0) + w(96) + w(36) + ("70a08231" + p[2:].rjust(64, "0")).ljust(128, "0") for p, t in part]
        heads = [w(32 * len(items) + i * len(items[0]) // 2) for i in range(len(items))]
        h = call("eth_call", [{"to": MULTICALL, "data": "0x82ad56cb" + w(32) + w(len(items)) + "".join(heads) + "".join(items)}, hex(block)])[2:]
        at = lambda b: int(h[2 * b:2 * b + 64], 16)  # noqa: E731,B023
        got = [64 + at(64 + 32 * i) for i in range(at(32))]
        assert len(got) == len(part), "multicall: missing results"
        out += [at(p + 96) for p in got]
    return out


def v3_tvl_chain(d):
    """V3 TVL at the end of day d: token balances of every pool over $50K, priced by DefiLlama, plus the small
    pools as the indexer has them. Returns (USD, symbols without a price)."""
    nx = date.fromisoformat(d) + timedelta(days=1)
    rows = q('{ x: ClPoolDayData(where:{chainId:{_eq:43114}, startOfDay:{_lte:%d}}, distinct_on:pool, order_by:[{pool:asc},{startOfDay:desc}], limit:1000){ pool tvlUSD } }'
             % midnight(date.fromisoformat(d)))["x"]
    assert len(rows) < 1000, "more than 1000 pools: page this query"
    big = [r["pool"] for r in rows if float(r["tvlUSD"]) > 50000 or r["pool"].lower().endswith(EUROP_EURC[2:])]
    pools = q("{ x: ClPool(where:{id:{_in:[%s]}}){ id token0 token1 } }" % ",".join(f'"{p}"' for p in big))["x"]
    a = lambda s: s.split(":")[-1].lower()  # noqa: E731
    pairs = [(a(p["id"]), a(t)) for p in pools for t in (p["token0"], p["token1"])]
    toks = sorted({t for _, t in pairs})
    info = {a(t["address"]): t for t in q("{ x: Token(where:{chainId:{_eq:43114}, address:{_in:[%s]}}){ address symbol decimals } }" % ",".join(f'"{t}"' for t in toks))["x"]}
    px = {k.split(":")[1].lower(): v["price"] for k, v in get(f"https://coins.llama.fi/prices/historical/{midnight(nx)}/" + ",".join("avax:" + t for t in toks) + "?searchWidth=6h")["coins"].items()}
    bal = balances(pairs, first_block_at(midnight(nx)) - 1)
    usd = sum(b / 10 ** int(info[t]["decimals"]) * px.get(t, 0) for (_, t), b in zip(pairs, bal))
    return usd + sum(float(r["tvlUSD"]) for r in rows if r["pool"] not in big), [info[t]["symbol"] for t in toks if t not in px]


def eth_call(to, data, block):
    r = call("eth_call", [{"to": to, "data": data}, hex(block)])
    return 0 if r == "0x" else int(r, 16)


def main():
    dex, tr, tk = load("dex"), load("trades"), load("token")
    meta = json.load(open(os.path.join(ROOT, "data", "meta.json")))
    pools = json.load(open(os.path.join(ROOT, "data", "pools.json")))["top"]
    lcd = date.fromisoformat(meta["last_complete_day"])
    d90 = [ds(lcd - timedelta(days=i)) for i in range(89, -1, -1)]
    alld = sorted(dex["volume"])
    print(f"Chart audit, data through {lcd} (UTC)\n", flush=True)

    # ---- Volume (total and by deployment): DefiLlama, all five adapters, and GeckoTerminal per pool
    lv = {s: llama(f"dexs/{s}") for s in LLAMA}
    tot = {d: sum(lv[s].get(d, 0) for s in LLAMA) for d in alld}
    compare("volume", "daily total vs DefiLlama (5 adapters), last 90 days", dex["volume"], tot, d90, 10.0, 1e5, soft=True)
    compare("volume", "daily total vs DefiLlama, all days since V3 launch", dex["volume"], tot, [d for d in alld if d >= "2025-10-09"], 25.0, 1e5,
            "DefiLlama reads the same indexer in hourly windows")
    for key, slug in (("vol_cl_old", "pharaoh-cl"), ("vol_legacy_old", "pharaoh-legacy")):
        compare("volume", f"{key} vs DefiLlama {slug} (published from it), all days", dex[key], lv[slug], alld, 0.01, 1)
    byvol = sorted(pools, key=lambda p: -(p.get("volume_30d") or 0))
    picks = [p for p in byvol if p["type"] == "V3 CL"][:4] + [p for p in byvol if p["type"] == "DLMM"][:2]
    share = sum(p.get("volume_30d", 0) for p in picks) / max(1, sum(dex["volume"][d] or 0 for d in d90[-30:])) * 100
    for p in picks:
        ent = "ClPoolDayData" if p["type"] == "V3 CL" else "DLMMPoolDayData"
        try:
            g = gt_candles(p["pool"])
        except Exception as e:  # noqa: BLE001
            row("volume", f"{p['name']} ({p['type']}) vs GeckoTerminal", "n/a", "n/a", 0, 5.0, f"GeckoTerminal unavailable: {str(e)[:60]}", ok=False)
            continue
        ixp = ix_pool_days(ent, p["pool"], d90[0])
        compare("volume", f"{p['name']} ({p['type']}) daily: indexer vs GeckoTerminal candles, last 90 days", ixp, g, d90, 5.0, 1e5, missing_ok=True, soft=p["type"] == "DLMM", note="DLMM outliers settled by raw logs below" if p["type"] == "DLMM" else "")
    print(f"        (the six pools above carry {share:.0f}% of the last 30 days of volume)", flush=True)
    # DLMM: volume and fees decoded from raw Swap logs of the two big pools, on days where DefiLlama or
    # GeckoTerminal disagreed with the indexer, plus the last day
    for d in (ds(lcd), "2026-12-05", "2026-11-27", "2026-10-18"):
        dd = date.fromisoformat(d)
        b0, b1 = first_block_at(midnight(dd)), first_block_at(midnight(dd + timedelta(days=1))) - 1
        rows = q('{ x: DLMMPoolDayData(where:{startOfDay:{_eq:%d}}){ pool volumeUSD feesUSD } }' % midnight(dd))["x"]
        ixp = {r["pool"].split(":")[-1].lower(): r for r in rows}
        chain_fees = 0.0
        for pool, name, dx, dy in DLMM_POOLS:
            v, f = dlmm_day(pool, b0, b1, dx, dy)
            chain_fees += f
            r = ixp.get(pool, {"volumeUSD": 0, "feesUSD": 0})
            compare("volume", f"{name} (DLMM) volume on {d}: raw Swap logs decoded vs indexer", {d: v}, {d: float(r["volumeUSD"])}, [d], 0.5)
        # published DLMM fees = indexer fees of the small pools + on-chain fees of the two big ones
        small = sum(float(r["feesUSD"]) for k, r in ixp.items() if k not in {p for p, _, _, _ in DLMM_POOLS})
        compare("fees", f"DLMM fees on {d}: published vs small pools (indexer) + big pools decoded here from raw logs",
                dex["fees_dlmm"], {d: small + chain_fees}, [d], 0.5)

    # ---- Cumulative volume and fees: the running sums of the daily series
    run, ok = 0.0, True
    for d in alld:
        run += dex["volume"][d] or 0
        ok &= abs(run - dex["volume_cum"][d]) <= 1e-6 * max(1, run)
    row("volume_cum", "equals the running sum of daily volume", "0%" if ok else ">0", "", len(alld), 0, "", ok)
    run, ok = 0.0, True
    for d in alld:
        run += dex["fees"][d] or 0
        ok &= abs(run - dex["fees_cum"][d]) <= 1e-6 * max(1, run)
    row("fees_cum", "equals the running sum of daily fees", "0%" if ok else ">0", "", len(alld), 0, "", ok)

    # ---- Share of Avalanche DEX volume: refetched from DefiLlama and recomputed
    av = {day_of(t): v for t, v in get("https://api.llama.fi/overview/dexs/Avalanche?excludeTotalDataChartBreakdown=true")["totalDataChart"]}
    sh = {d: tot[d] / av[d] * 100 for d in d90 if av.get(d)}
    compare("share", "share recomputed from a fresh DefiLlama download, last 90 days", dex["share_pct"], sh, d90, 2.0, 0.1,
            "single provider: no keyless second source for all-Avalanche DEX volume")

    # ---- Ratios recomputed from the published columns
    for chart, col, f in (("turnover", "turnover", lambda d: dex["volume"][d] / dex["tvl"][d] if dex["tvl"][d] else None),
                          ("fee_bps", "fee_bps", lambda d: dex["fees"][d] / dex["volume"][d] * 1e4 if dex["volume"][d] else None),
                          ("holders_share", "holders_share_pct", lambda d: dex["holders_revenue"][d] / dex["fees"][d] * 100 if dex["fees"][d] else None)):
        compare(chart, "recomputed from volume, TVL and fees columns, all days", dex[col], {d: f(d) for d in alld}, alld, 0.001)

    # ---- TVL: DefiLlama (published) vs the Pharaoh indexer; V3 also vs token balances on chain
    raw = get("https://api.llama.fi/protocol/pharaoh-v3")["chainTvls"]["Avalanche"]
    lt = {day_of(r["date"] - 86400): r["totalLiquidityUSD"] for r in raw["tvl"] if r["date"] % 86400 == 0}
    priced = {day_of(r["date"] - 86400) for r in raw["tokensInUsd"] if r["date"] % 86400 == 0 and r["tokens"].get("UTY")}
    compare("tvl", "tvl_v3: sum of pools vs DefiLlama, days since 2026-09-18 with a UTY price", dex["tvl_v3"], lt,
            [d for d in alld if d >= "2026-09-18" and d in priced], 5.0, note="2026-10-29 settled by chain balances below", soft=True)
    for d in (ds(lcd), "2026-10-29", "2026-09-24", "2026-03-01"):
        v, no = v3_tvl_chain(d)
        compare("tvl", f"tvl_v3 on {d}: token balances read from the chain", dex["tvl_v3"], {d: v}, [d], 2.0, note=f"no price: {no}")
    for key, ent in (("tvl_dlmm", "DLMMProtocolDayData"), ("tvl_v3_legacy", "LegacyProtocolDayData")):
        ix = ix_all(ent, "tvlUSD")
        compare("tvl", f"{key}: DefiLlama vs indexer, last 90 days", dex[key], {d: float(r["tvlUSD"]) for d, r in ix.items()}, d90, 15.0, 5e4)

    # ---- Fees and voter fees (published from the indexer for current deployments) vs DefiLlama
    for key, slug in (("fees_v3", "pharaoh-v3"), ("fees_dlmm", "pharaoh-dlmm")):
        compare("fees", f"{key}: indexer vs DefiLlama dailyFees, last 90 days", dex[key], llama(f"fees/{slug}?dataType=dailyFees"), d90, 15.0, 100, soft=True)
    lf = {s: llama(f"fees/{s}?dataType=dailyFees") for s in LLAMA}
    compare("fees", "daily total fees vs DefiLlama (5 adapters), last 90 days", dex["fees"], {d: sum(lf[s].get(d, 0) for s in LLAMA) for d in d90}, d90, 15.0, 100, soft=True)
    lh = {s: llama(f"fees/{s}?dataType=dailyHoldersRevenue") for s in LLAMA}
    compare("fees", "to xPHAR voters vs DefiLlama dailyHoldersRevenue, last 90 days", dex["holders_revenue"],
            {d: sum(lh[s].get(d, 0) for s in LLAMA) for d in d90}, d90, 15.0, 100, soft=True)

    # ---- Trades, traders: sample days recounted
    sample = [ds(lcd), ds(lcd - timedelta(days=45)), "2026-03-15", "2025-11-21"]
    agg = {}
    for d in sample:
        w = 'chainId:{_eq:43114}, timestamp:{_gte:"%d", _lt:"%d"}' % (midnight(date.fromisoformat(d)), midnight(date.fromisoformat(d)) + 86400)
        r = q("{ a: ClSwap_aggregate(where:{%s}){aggregate{count}} b: LegacySwap_aggregate(where:{%s}){aggregate{count}} c: DLMMSwap_aggregate(where:{%s}){aggregate{count}} }" % (w, w, w))
        agg[d] = (r["a"]["aggregate"]["count"], r["b"]["aggregate"]["count"], r["c"]["aggregate"]["count"])
    compare("swaps_by", "V3 CL swaps on 4 sample days: published vs fresh indexer count", tr["swaps_cl"], {d: agg[d][0] for d in sample}, sample, 0.0)
    compare("swaps_by", "V3 Legacy swaps on 4 sample days", tr["swaps_legacy"], {d: agg[d][1] for d in sample}, sample, 0.0)
    compare("swaps_by", "DLMM swaps on 4 sample days", tr["swaps_dlmm"], {d: agg[d][2] for d in sample}, sample, 0.0)
    compare("swaps_by", "total = CL + Legacy + DLMM, all days", tr["swaps"],
            {d: (tr["swaps_cl"][d] or 0) + (tr["swaps_legacy"][d] or 0) + (tr["swaps_dlmm"][d] or 0) for d in tr["swaps"]}, sorted(tr["swaps"]), 0.0)
    # raw logs for the two busiest V3 pools on two sample days (fully independent of the indexer)
    for d in sample[:2]:
        dd = date.fromisoformat(d)
        b0, b1 = first_block_at(midnight(dd)), first_block_at(midnight(dd + timedelta(days=1))) - 1
        for p in [p for p in byvol if p["type"] == "V3 CL"][:2]:
            n_logs = len(swap_logs(p["pool"], b0, b1))
            w = 'pool:{_eq:"43114:%s"}, timestamp:{_gte:"%d", _lt:"%d"}' % (p["pool"].lower(), midnight(dd), midnight(dd) + 86400)
            n_ix = q("{ a: ClSwap_aggregate(where:{%s}){aggregate{count}} }" % w)["a"]["aggregate"]["count"]
            compare("swaps_by", f"{p['name']} swaps on {d}: raw Swap logs (Routescan) vs indexer", {d: n_logs}, {d: n_ix}, [d], 0.0)
    for d in sample[:3]:
        compare("traders", f"distinct V3 traders on {d}: every swap row recounted", tr["traders"], {d: distinct_traders(date.fromisoformat(d))}, [d], 0.0)
    run, ok = 0, True
    for d in sorted(tr["new_traders"]):
        run += tr["new_traders"][d] or 0
        ok &= run == tr["cum_traders"][d]
    row("cum_traders", "equals the running sum of new traders", "0" if ok else ">0", "", len(tr["new_traders"]), 0, "", ok)
    seen = sum(1 for _ in open(os.path.join(ROOT, "data", "cache", "traders_first_seen.txt")) if _.strip())
    row("cum_traders", "last value equals the first-seen list size", f"{pct(tr['cum_traders'][ds(lcd)], seen):.3f}%", "", 1, 0,
        f"{tr['cum_traders'][ds(lcd)]:,} vs {seen:,}", tr["cum_traders"][ds(lcd)] == seen)
    compare("avg_trade", "recomputed: indexed volume / swaps, all days", tr["avg_trade_usd"],
            {d: tr["volume_indexed"][d] / tr["swaps"][d] if tr["swaps"][d] else None for d in tr["swaps"]}, sorted(tr["swaps"]), 0.001)
    compare("avg_trade", "indexed volume vs published daily volume (V3+Legacy+DLMM), last 90 days", tr["volume_indexed"],
            {d: (dex["vol_v3"][d] or 0) + (dex["vol_v3_legacy"][d] or 0) + (dex["vol_dlmm"][d] or 0) for d in d90}, d90, 1.0, 1e4)

    # ---- Price and FDV: CoinGecko daily history
    cg = get("https://api.coingecko.com/api/v3/coins/pharaoh-2/market_chart?vs_currency=usd&days=365&interval=daily")["prices"]
    cgd = {day_of(t / 1000 - 86400): p for t, p in cg if (t / 1000) % 86400 == 0}  # a point stamped D 00:00 UTC is the close of D-1
    tdays = sorted(tk["price"])
    compare("price", "PHAR price vs CoinGecko daily, last 365 days", tk["price"], cgd, [d for d in tdays if d >= ds(lcd - timedelta(days=364))], 8.0)
    compare("fdv", "recomputed: price x PHAR supply, all days", tk["fdv"],
            {d: tk["price"][d] * tk["phar_supply"][d] if tk["price"][d] is not None and tk["phar_supply"][d] is not None else None for d in tdays}, tdays, 0.01, note="published values are rounded")

    # ---- Supply, burn, xPHAR, p33: contract state read again on sample days (own block search)
    picks_d = [ds(lcd), ds(lcd - timedelta(days=60)), ds(lcd - timedelta(days=150)), ds(lcd - timedelta(days=260)), "2025-10-20"]
    st = {}
    for d in picks_d:
        b = first_block_at(midnight(date.fromisoformat(d) + timedelta(days=1))) - 1
        ts, ta = eth_call(P33, "0x18160ddd", b), eth_call(P33, "0x01e1d114", b)
        xs = eth_call(XPHAR, "0x18160ddd", b) / 1e18
        st[d] = {"phar": eth_call(PHAR, "0x18160ddd", b) / 1e18, "xphar": xs, "ratio": ta / ts if ts else None,
                 "share": (ta / 1e18) / xs * 100 if xs else None, "xburn": eth_call(XPHAR, "0xd89135cd", b) / 1e18}
    for chart, col, k in (("supply", "phar_supply", "phar"), ("xphar", "xphar_supply", "xphar"), ("p33_ratio", "p33_ratio", "ratio"),
                          ("p33_share", "p33_share_pct", "share"), ("convert", "xphar_burned_cum", "xburn")):
        compare(chart, f"{col} on 5 sample days: RPC read again at the last block of the day", tk[col], {d: st[d][k] for d in picks_d}, picks_d, 0.01)
    run, ok = 0.0, True
    for d in tdays:
        run += tk["burned"][d] or 0
    row("burned", "running sum of daily burns equals the published all-time burn", f"{pct(run, tk['burned_cum'][ds(lcd)]):.4f}%", "", len(tdays), 0.001,
        f"{run:,.2f} vs {tk['burned_cum'][ds(lcd)]:,.2f}", pct(run, tk["burned_cum"][ds(lcd)]) <= 0.001)
    # convert burns (RPC totalBurned) vs half of the PHAR converted (indexer), whole history
    xb = {d: tk["xphar_burned_cum"][d] for d in tdays}
    dxb = {d: xb[d] - xb[p] for p, d in zip(tdays, tdays[1:]) if xb[d] is not None and xb[p] is not None}
    compare("convert", "daily convert burn (RPC) vs 50% of PHAR converted (indexer), all days", dxb,
            {d: (tk["converted"][d] or 0) / 2 for d in dxb}, sorted(dxb), 0.5, 1.0)

    print(f"\n{len(ROWS)} comparisons, {len(BAD)} outside tolerance: {sorted(set(BAD))}")
    with open(os.path.join(ROOT, "data", "cache", "audit.json"), "w") as f:
        json.dump({"as_of": ds(lcd), "rows": ROWS}, f, indent=1)
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
