"""Fetch every source, derive the published series, validate, then atomically publish to /data.

Nothing in /data changes unless every hard check passes. data/health.json is always written so the page
can say when the last refresh failed and which data it is still showing.
"""
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone

from . import series as S
from .sources import chain as C, indexer as I, llama as L, market as M
from .validate import Report

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(DATA, "cache")
V3_START = "2025-10-08"   # PHAR, xPHAR and the V3 deployments go live (first PHAR mint 2025-10-08 18:10 UTC)
FILES = ("meta", "kpis", "dex", "trades", "token", "pools", "events")


def log(*a):
    print(*a, flush=True)


def _r(x, n=6):
    return None if x is None else round(x, n)


def _full(series, start, end, name, rep, zero_before=True):
    """Series on every day [start, end]: 0 before its first day (the version did not exist yet),
    and a hard failure for any missing day after it."""
    if not series:
        rep.require(f"{name}_present", f"{name}: source returned data", False, "empty")
        return {d: None for d in S.day_range(start, end)}
    first = min(series)
    gaps = [d for d in S.day_range(first, end) if series.get(d) is None]
    rep.require(f"{name}_gaps", f"{name}: no missing days from its first day ({first}) to {end}", not gaps,
                f"missing={gaps[:5]} ({len(gaps)})")
    return {d: (series.get(d) if d >= first else (0.0 if zero_before else None)) for d in S.day_range(start, end)}


EUROP_EURC = "0xf132898ccbfdd557d5559b46e3ca26a8131edea2"


def v3_tvl(pools, tokens):
    """(series, filled days, unfilled days): sum of pool TVLs per day. The EUROP/EURC pool is taken from DefiLlama's
    EUROP + EURC value on days the indexer prices it at zero."""
    out, filled, unfilled = {}, [], []
    for d, p in pools.items():
        s = sum(p.values())
        if p.get(EUROP_EURC) == 0:
            v = tokens.get(d, {})
            if v.get("EUROP") and v.get("EURC"):
                s += v["EUROP"] + v["EURC"]
                filled.append(d)
            else:
                unfilled.append(d)
        out[d] = s
    return out, filled, unfilled


def build(now=None):
    now = now or datetime.now(timezone.utc)
    lcd = S.last_complete_day(now)
    today = S.add_days(lcd, 1)
    rep = Report(lcd)
    out = {}
    last30 = S.day_range(S.add_days(lcd, -29), lcd)

    # ================================================================ DEX: volume, TVL, fees
    # Current deployments (V3, V3 Legacy, DLMM): Pharaoh's indexer, from the V3 launch. It matches GeckoTerminal pool
    # candles to within 0.1%, while DefiLlama (which reads the same indexer in hourly windows) has had single days
    # far off (DLMM 2026-11-27: 8.5M vs 13.1M, GeckoTerminal agreed with the indexer).
    # Earlier deployments (CL 2023, Legacy 2024) are not indexed: DefiLlama. TVL: DefiLlama, except V3 (see v3_tvl).
    log("defillama: volume, fees, holder revenue, TVL per version")
    CURRENT = {"v3": "ClProtocolDayData", "v3_legacy": "LegacyProtocolDayData", "dlmm": "DLMMProtocolDayData"}
    lvol, tvl, fees, hrev, first_day = {}, {}, {}, {}, {}
    for key, slug, _ in L.VERSIONS:
        lvol[key] = S.cut(L.volume(slug), lcd)
        tvl[key] = S.cut(L.tvl(slug), lcd)
        first_day[key] = min(lvol[key])
        if key not in CURRENT:
            fees[key] = S.cut(L.fees(slug, "dailyFees"), lcd)
            hrev[key] = S.cut(L.fees(slug, "dailyHoldersRevenue"), lcd)
    log("indexer: protocol day data")
    ix = {k: S.cut(I.protocol_days(e), lcd) for k, e in CURRENT.items()}
    vol = {k: v for k, v in lvol.items() if k not in CURRENT}
    for k in CURRENT:
        src = {d: r for d, r in ix[k].items() if d >= V3_START}
        vol[k] = {d: r["volume"] for d, r in src.items()}
        fees[k] = {d: r["fees"] for d, r in src.items()}
        hrev[k] = {d: r["voter_fees"] for d, r in src.items()}

    # DLMM fees: the indexer's fee for the WAVAX/USDC pool was up to 16% too high on some days (2026-10-15,
    # 2026-10-18, 2026-09-24) while its volume matched the chain exactly. The two big DLMM pools are therefore
    # decoded from raw Swap logs; the indexer's own figure for those pools is swapped out of the daily total.
    # Voter fees for DLMM are scaled by the same factor (the voter share of a pool's fees is fixed).
    states = C.update_states(os.path.join(CACHE, "token_state.json"), V3_START, today, log=log)
    dl = C.update_dlmm(os.path.join(CACHE, "dlmm_days.json"), states, "2026-05-13", lcd, log=log)
    ixp = {p: I.dlmm_pool_days(p) for p, _, _, _ in C.DLMM_POOLS}
    dl_missing = [d for d in fees["dlmm"] if d >= "2026-05-13" and d not in dl]
    rep.require("dlmm_logs_complete", "DLMM: raw Swap logs decoded for every day since the DLMM launch", not dl_missing, f"missing={dl_missing[:5]}")
    for d in list(fees["dlmm"]):
        if d not in dl:
            continue
        ix_f = sum((ixp[p].get(d) or {}).get("fees", 0.0) for p, _, _, _ in C.DLMM_POOLS)
        chain_f = sum(dl[d][p][1] for p, _, _, _ in C.DLMM_POOLS)
        new = fees["dlmm"][d] - ix_f + chain_f
        if fees["dlmm"][d] and hrev["dlmm"].get(d) is not None:
            hrev["dlmm"][d] = hrev["dlmm"][d] * new / fees["dlmm"][d]
        fees["dlmm"][d] = new
    l30 = [d for d in last30 if d in dl]
    for p, name, _, _ in C.DLMM_POOLS:
        rep.compare_series(f"dlmm_vol_{p[:8]}", f"DLMM {name} daily volume: raw Swap logs decoded vs Pharaoh indexer, last 30 days",
                           {d: dl[d][p][0] for d in l30}, {d: (ixp[p].get(d) or {}).get("volume") for d in l30},
                           [d for d in l30 if dl[d][p][0] > 1e5], tol_pct=1.0)
    # V3 TVL: DefiLlama had no UTY / yUTY price on many days and came out up to $8M low (2026-08-16: 13.2M vs 21.3M from
    # on-chain balances); the indexer's own total dropped savUSD/avUSD from 2026-09-18 to 09-29. The sum over the
    # indexer's pools matches on-chain balances, once the one pool it values at zero (EUROP/EURC) is added back.
    llama_v3, tok_v3 = tvl["v3"], S.cut(L.tvl_tokens("pharaoh-v3"), lcd)
    tvl["v3"], zeroed, unfilled = v3_tvl(S.cut(I.cl_pool_tvl(lcd), lcd), tok_v3)
    tvl["v3"] = {d: v for d, v in tvl["v3"].items() if d >= V3_START}
    rep.require("tvl_v3_europ", "TVL v3: EUROP/EURC pool valued from DefiLlama on days the indexer values it at zero",
                not [d for d in unfilled if d in last30], f"{len(zeroed)} days filled, {len(unfilled)} without a value {unfilled[:3]}")
    priced = [d for d in last30 if tok_v3.get(d, {}).get("UTY", 0) > 0 and d in llama_v3]
    if priced:
        rep.compare_series("tvl_v3_llama_30d", f"Daily TVL v3: sum of pools vs DefiLlama (on-chain balances), last 30 days, {len(priced)} days with a UTY price",
                           tvl["v3"], llama_v3, priced, tol_pct=5.0)
    else:
        rep.skipped("tvl_v3_llama_30d", "Daily TVL v3: sum of pools vs DefiLlama", "DefiLlama has no UTY price in the last 30 days")
    start = min(min(v) for v in vol.values())
    days = S.day_range(start, lcd)
    for key, _, _ in L.VERSIONS:
        tag = "indexer" if key in CURRENT else "defillama"
        vol[key] = _full(vol[key], start, lcd, f"volume_{key}_{tag}", rep)
        fees[key] = _full(fees[key], start, lcd, f"fees_{key}_{tag}", rep)
        hrev[key] = _full(hrev[key], start, lcd, f"voter_fees_{key}_{tag}", rep)
        # DefiLlama's own series for the current deployments feeds the share of Avalanche DEX volume and the checks
        lvol[key] = _full(lvol[key], start, lcd, f"volume_{key}_defillama", rep) if key in CURRENT else vol[key]
        # TVL may start a little after volume; before its first point it is unknown, not zero
        t = tvl[key]
        tgap = [d for d in S.day_range(min(t), lcd) if d not in t]
        rep.require(f"tvl_{key}_gaps", f"tvl_{key}: no missing days from {min(t)}", not tgap, f"missing={tgap[:5]}")
        tvl[key] = {d: (t.get(d) if d >= min(t) else (0.0 if d < first_day[key] else None)) for d in days}
        if key in CURRENT:
            # DefiLlama's TVL can start weeks after launch (DLMM: 2026-06-15 vs launch 2026-05-13); the indexer fills those days
            fill = [d for d in days if tvl[key][d] is None and (ix[key].get(d) or {}).get("tvl") is not None]
            for d in fill:
                tvl[key][d] = ix[key][d]["tvl"]
            rep.require(f"tvl_{key}_filled", f"tvl_{key}: days before DefiLlama's first TVL point filled from the indexer",
                        True, f"{len(fill)} days" + (f", {fill[0]} to {fill[-1]}" if fill else ""))

    def total(m):
        return {d: (None if any(m[k][d] is None for k in m) else sum(m[k][d] for k in m)) for d in days}
    volume, tvl_tot, fees_tot, hrev_tot, volume_llama = total(vol), total(tvl), total(fees), total(hrev), total(lvol)
    avax_dex = S.cut(L.avalanche_dex_total(), lcd)
    # Share uses DefiLlama on both sides, so numerator and denominator come from the same method.
    share = {d: volume_llama[d] / avax_dex[d] * 100 for d in days if volume_llama[d] is not None and avax_dex.get(d)}
    rep.require("share_le_100", "Pharaoh volume never exceeds total Avalanche DEX volume (DefiLlama, both sides)",
                all(v <= 100.0001 for v in share.values()), f"max={max(share.values()):.2f}%")
    turnover = {d: volume[d] / tvl_tot[d] for d in days if volume[d] is not None and tvl_tot[d]}
    fee_bps = {d: fees_tot[d] / volume[d] * 1e4 for d in days if volume[d] and fees_tot[d] is not None}
    hshare = {d: hrev_tot[d] / fees_tot[d] * 100 for d in days if fees_tot[d] and hrev_tot[d] is not None}
    for k, s in [("volume", volume), ("tvl", tvl_tot), ("fees", fees_tot), ("holders_revenue", hrev_tot)]:
        rep.sanity_nonneg(k, {d: v for d, v in s.items() if v is not None})
    rep.require("voter_le_fees", "Fees paid to voters never exceed swap fees (current deployments, indexer)",
                all(hrev[k][d] <= fees[k][d] * 1.0001 + 1 for k in CURRENT for d in days if hrev[k][d] is not None and fees[k][d] is not None), "")
    rep.flag_jumps("volume", {d: v for d, v in volume.items() if v is not None and d >= V3_START})
    rep.flag_jumps("tvl", {d: v for d, v in tvl_tot.items() if v is not None and d >= V3_START})

    cols = {"volume": volume, "tvl": tvl_tot, "fees": fees_tot, "holders_revenue": hrev_tot,
            "volume_cum": S.cumulative({d: v or 0 for d, v in volume.items()}),
            "fees_cum": S.cumulative({d: v or 0 for d, v in fees_tot.items()}),
            "volume_defillama": volume_llama, "avax_dex": {d: avax_dex.get(d) for d in days}, "share_pct": share,
            "turnover": turnover, "fee_bps": fee_bps, "holders_share_pct": hshare}
    for key, _, _ in L.VERSIONS:
        cols[f"vol_{key}"], cols[f"tvl_{key}"], cols[f"fees_{key}"] = vol[key], tvl[key], fees[key]
    out["dex"] = S.to_columns(cols, days)
    # Launch markers: the first day DefiLlama reports volume for each deployment (V3 Legacy shares V3's day).
    out["events"] = sorted(({"name": f"{label} launch", "date": first_day[k]} for k, _, label in L.VERSIONS if k != "v3_legacy"),
                           key=lambda e: e["date"])

    # ---------------------------------------------------------------- cross-checks: DefiLlama vs indexer
    for key in CURRENT:
        a = {d: lvol[key][d] for d in last30}
        b = {d: vol[key][d] for d in last30}
        rep.compare_series(f"vol_{key}_llama_daily", f"Daily volume {key}: DefiLlama vs Pharaoh indexer (last 30 days; DefiLlama reads the indexer in hourly windows, logged only)",
                           a, b, [d for d in last30 if (a[d] or 0) > 10000], tol_pct=15.0, hard=False)
    for key in ("v3", "dlmm"):
        rep.reconcile(f"vol_{key}_llama_30d", f"30-day volume {key}: Pharaoh indexer vs DefiLlama",
                      sum(vol[key][d] for d in last30), sum(lvol[key][d] for d in last30), tol_pct=5.0)
    rep.reconcile("tvl_dlmm_indexer", f"TVL dlmm on {lcd}: DefiLlama (on-chain balances) vs Pharaoh indexer",
                  tvl["dlmm"][lcd], (ix["dlmm"].get(lcd) or {}).get("tvl"), tol_pct=10.0)

    log("indexer: pools")
    pools = I.top_pools(None)
    ep = next((p for p in pools if p["pool"] == EUROP_EURC), None)
    unpriced = ep is not None and ep["tvl"] == 0 and tok_v3.get(lcd, {}).get("EUROP")
    if unpriced:
        ep["tvl"] = tok_v3[lcd]["EUROP"] + tok_v3[lcd].get("EURC", 0.0)
    pools = sorted(pools, key=lambda p: -p["tvl"])[:25]
    w30 = I.pool_window(pools, last30[0], lcd)
    for p in pools:
        w = w30.get(p["pool"], {})
        p["volume_30d"], p["fees_30d"] = w.get("volume", 0.0), w.get("fees", 0.0)
    if unpriced and ep in pools:
        ep["volume_30d"] = ep["fees_30d"] = None  # the indexer books this pool's trades at $0: unknown, not zero
    w7 = S.day_range(S.add_days(lcd, -6), lcd)
    cl = [p for p in pools if p["type"] == "V3 CL"]
    v7 = I.pool_window(cl, w7[0], lcd)
    v1 = I.pool_window(cl, lcd, lcd)
    by7 = sorted(cl, key=lambda p: -v7.get(p["pool"], {}).get("volume", 0))[:3]
    dl = [p for p in pools if p["type"] == "DLMM"]
    v7.update(I.pool_window(dl, w7[0], lcd))
    by7 += sorted(dl, key=lambda p: -v7.get(p["pool"], {}).get("volume", 0))[:2]
    busiest = max(cl, key=lambda p: v1.get(p["pool"], {}).get("volume", 0)) if cl else None

    # GeckoTerminal (independent: its own decoding of the pool's Swap events). Its free API is shared by
    # every client on an IP and is often rate limited; when it cannot be reached the check is reported as skipped.
    log("geckoterminal: 7-day pool volume check, 24h ranking")
    checked, gt_top = [], []
    try:
        for p in by7:
            g = M.ohlcv_day(p["pool"], limit=10)
            gsum = sum(g.get(d, (0, 0))[1] for d in w7)
            checked.append(p["name"])
            rep.reconcile(f"pool_vol_{p['pool'][:8]}", f"7-day volume of {p['name']} ({p['type']}): GeckoTerminal candles vs Pharaoh indexer",
                          gsum, v7[p["pool"]]["volume"], tol_pct=5.0)
        gt_top = M.top_pools_24h(15)
    except Exception as e:  # noqa: BLE001
        if not checked:
            rep.skipped("pool_vol_gt", "7-day volume of the 3 busiest V3 CL and 2 busiest DLMM pools: GeckoTerminal candles vs Pharaoh indexer", str(e)[-80:])

    # ================================================================ Trades and traders (indexer)
    tdays = S.day_range(V3_START, lcd)
    trades, n_traders = I.update_trades(CACHE, V3_START, lcd, log=log)
    miss = [d for d in tdays if d not in trades]
    rep.require("trades_complete", "Swap counts and traders present for every day since V3 launch", not miss, f"missing={miss[:5]}")
    T = lambda k: {d: float(trades[d][k]) for d in trades}  # noqa: E731
    sw_cl, sw_lg, sw_dl = T("cl"), T("legacy"), T("dlmm")
    swaps = {d: sw_cl[d] + sw_lg[d] + sw_dl[d] for d in trades}
    traders, new_traders = T("traders"), T("new_traders")
    cum_traders = S.cumulative(new_traders)
    rep.reconcile("traders_cum", "Cumulative traders equals the number of distinct addresses in the first-seen file",
                  cum_traders[lcd], n_traders, tol_pct=0.0)
    ivol = {d: sum((ix[k].get(d) or {}).get("volume") or 0 for k in ix) for d in tdays}
    avg_trade = {d: ivol[d] / swaps[d] for d in tdays if swaps.get(d)}
    for k, s in [("swaps", swaps), ("traders", traders)]:
        rep.sanity_nonneg(k, s)
        rep.flag_jumps(k, s)
    # independent: count raw Swap logs of the busiest V3 pool on the last day (Routescan log API)
    log("routescan: swap log count for the busiest V3 pool")
    states_path = os.path.join(CACHE, "token_state.json")
    states = C.update_states(states_path, V3_START, today, log=log)
    if busiest and lcd in states and today in states:
        n_rpc = C.count_swap_logs(busiest["pool"], states[lcd][0], states[today][0] - 1)
        n_ix = I.pool_day_swaps(busiest["pool"], lcd)
        rep.reconcile("swaps_rpc", f"Swaps in {busiest['name']} on {lcd}: raw Swap logs (Routescan) vs Pharaoh indexer", n_rpc, n_ix, tol_pct=0.0)
    out["trades"] = S.to_columns({"swaps": swaps, "swaps_cl": sw_cl, "swaps_legacy": sw_lg, "swaps_dlmm": sw_dl,
                                  "traders": traders, "new_traders": new_traders, "cum_traders": cum_traders,
                                  "avg_trade_usd": avg_trade, "volume_indexed": ivol}, tdays)

    # ================================================================ PHAR, xPHAR, p33 (RPC state at day boundaries)
    lv = C.levels(states, tdays)
    miss = [d for d in tdays if d not in lv]
    rep.require("token_state_complete", "Token state read at every UTC day boundary since launch", not miss, f"missing={miss[:5]}")
    G = lambda k: {d: lv[d][k] for d in lv}  # noqa: E731
    phar_supply, xphar_supply, backing, p33_supply, p33_assets = (G("phar_supply"), G("xphar_supply"), G("phar_in_xphar"),
                                                                  G("p33_supply"), G("p33_assets"))
    p33_ratio = {d: p33_assets[d] / p33_supply[d] for d in lv if p33_supply[d]}
    p33_share = {d: p33_assets[d] / xphar_supply[d] * 100 for d in lv if xphar_supply[d]}
    xburn_cum = G("xphar_total_burned")

    log("routescan: PHAR mints and recent burns")
    minted = S.cut(C.phar_mints(states[today][0] - 1), lcd)
    minted_full = {d: minted.get(d, 0.0) for d in tdays}
    minted_cum = S.cumulative(minted_full)
    burned_cum = {d: minted_cum[d] - phar_supply[d] for d in lv}
    burned = {}
    for d in tdays:
        p = S.add_days(d, -1)
        if d in burned_cum:
            burned[d] = burned_cum[d] - burned_cum.get(p, 0.0)
    rep.sanity_nonneg("phar_burned", burned)
    rep.require("supply_cap", "PHAR supply never above the 1 billion cap", max(phar_supply.values()) <= 1e9, "")
    b_rs, b_rs_x = C.phar_burns(states[last30[0]][0], states[today][0] - 1)
    rep.compare_series("burn_logs", "Daily PHAR burned: mints minus supply change (RPC) vs burn Transfer logs (Routescan), last 30 days",
                       burned, {d: b_rs.get(d, 0.0) for d in last30}, last30, tol_pct=0.01)
    xb = {d: xburn_cum[d] - xburn_cum[S.add_days(d, -1)] for d in last30 if S.add_days(d, -1) in xburn_cum}
    rep.compare_series("burn_xphar", "Daily PHAR burned by xPHAR: totalBurned() change (RPC) vs Routescan logs from xPHAR, last 30 days",
                       xb, {d: b_rs_x.get(d, 0.0) for d in last30}, last30, tol_pct=0.01)

    log("indexer: conversions, exits, xPHAR day data, PHAR price")
    conv, conv_n = I.conversions_by_day()
    exits, exits_n = I.exits_by_day()
    conv, exits = S.cut(conv, lcd), S.cut(exits, lcd)
    rep.compare_series("convert_penalty", "Convert burn = 50% of PHAR converted: xPHAR burns (RPC) vs half of indexer conversions, last 30 days",
                       xb, {d: conv.get(d, 0.0) * 0.5 for d in last30}, [d for d in last30 if xb.get(d, 0) > 1000], tol_pct=0.1)
    xd = I.xphar_days()
    # The indexer stamps a day row with the state at the end of that day.
    rep.compare_series("xphar_supply_ix", "xPHAR supply at end of day: RPC totalSupply vs Pharaoh indexer, last 30 days",
                       xphar_supply, {d: (xd.get(d) or {}).get("supply") for d in last30}, last30, tol_pct=0.5)
    rep.compare_series("p33_ratio_ix", "p33 ratio (xPHAR per p33) at end of day: RPC totalAssets/totalSupply vs Pharaoh indexer, last 30 days",
                       p33_ratio, {d: (xd.get(d) or {}).get("p33_ratio") for d in last30}, last30, tol_pct=0.5)

    log("prices: indexer, coingecko")
    # The indexer's TokenDayData price is the last PHAR price of the UTC day, derived from Pharaoh's own pools.
    # CoinGecko aggregates other venues and is the independent check (365-day max difference was 3.8% when built).
    px = S.cut(I.token_price_days(M.PHAR), lcd)
    px_cg = S.cut(M.phar_price_cg(), lcd)
    l90 = [d for d in S.day_range(S.add_days(lcd, -89), lcd) if d >= V3_START]
    rep.compare_series("price_cg", "PHAR daily close: Pharaoh indexer vs CoinGecko (last 90 days)", px, px_cg, l90, tol_pct=5.0)
    pdays = [d for d in tdays if d >= min(px)]
    gp = [d for d in pdays if d not in px]
    rep.require("price_gaps", "PHAR price present for every day since the first candle", not gp, f"missing={gp[:5]}")
    fdv = {d: px[d] * phar_supply[d] for d in tdays if d in px and d in phar_supply}
    out["token"] = S.to_columns({
        "phar_supply": phar_supply, "minted": minted_full, "minted_cum": minted_cum, "burned": burned, "burned_cum": burned_cum,
        "xphar_supply": xphar_supply, "phar_backing": backing, "xphar_burned_cum": xburn_cum,
        "converted": {d: conv.get(d, 0.0) for d in tdays}, "exited": {d: exits.get(d, 0.0) for d in tdays},
        "converts": {d: float(conv_n.get(d, 0)) for d in tdays}, "exits": {d: float(exits_n.get(d, 0)) for d in tdays},
        "p33_supply": p33_supply, "p33_assets": p33_assets, "p33_ratio": p33_ratio, "p33_share_pct": p33_share,
        "price": px, "fdv": fdv}, tdays)

    # ================================================================ Pools
    out["pools"] = {"as_of": lcd, "top": pools, "top_24h": gt_top, "volume_check_pools": checked}

    # ================================================================ KPIs (30-day windows ending at lcd)
    def win(s, fn, shift=0, n=30):
        return fn({d: v for d, v in s.items() if v is not None}, S.add_days(lcd, -shift), n)
    v30, v30p = win(volume, S.window_sum), win(volume, S.window_sum, 30)
    a30 = win({d: avax_dex.get(d) for d in days}, S.window_sum)
    a30p = win({d: avax_dex.get(d) for d in days}, S.window_sum, 30)
    k = {
        "volume_30d": (v30, v30p),
        "share_30d": (v30 / a30 * 100 if a30 else None, v30p / a30p * 100 if a30p else None),
        "tvl": (tvl_tot[lcd], tvl_tot.get(S.add_days(lcd, -30))),
        "fees_30d": (win(fees_tot, S.window_sum), win(fees_tot, S.window_sum, 30)),
        "swaps_30d_avg": (win(swaps, S.window_mean), win(swaps, S.window_mean, 30)),
        "traders_30d_avg": (win(traders, S.window_mean), win(traders, S.window_mean, 30)),
        "price": (px.get(lcd), px.get(S.add_days(lcd, -30))),
        "burned_30d": (win(burned, S.window_sum), win(burned, S.window_sum, 30)),
    }
    kpis = {name: {"value": _r(a), "prev": _r(b), "change_pct": _r(S.pct_change(a, b), 2)} for name, (a, b) in k.items()}
    h30 = win(hrev_tot, S.window_sum)
    kpis["fees_30d"]["holders_pct"] = _r(h30 / kpis["fees_30d"]["value"] * 100 if kpis["fees_30d"]["value"] else None, 2)
    kpis["price"]["fdv"] = _r(fdv.get(lcd))
    kpis["burned_all_time"] = {"value": _r(burned_cum[lcd]), "pct_of_minted": _r(burned_cum[lcd] / minted_cum[lcd] * 100, 2)}
    kpis["traders_all_time"] = {"value": n_traders}
    out["kpis"] = kpis
    out["meta"] = {"generated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"), "last_complete_day": lcd,
                   "v3_start": V3_START, "indexer": I.meta(),
                   "as_of": {"dex": lcd, "trades": lcd, "token": lcd, "price": lcd, "pools": lcd}}
    return out, rep


def publish(out, rep):
    """Write to a staging folder, then move each file into /data. Called only when validation passed."""
    stage = os.path.join(DATA, ".staging")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    for name in FILES:
        with open(os.path.join(stage, f"{name}.json"), "w") as f:
            json.dump(out[name], f, separators=(",", ":"), allow_nan=False)
    with open(os.path.join(stage, "validation.json"), "w") as f:
        json.dump(rep.as_dict(), f, indent=1, allow_nan=False)
    for name in os.listdir(stage):
        os.replace(os.path.join(stage, name), os.path.join(DATA, name))
    os.rmdir(stage)


def write_health(status, rep, err=None):
    prev = {}
    p = os.path.join(DATA, "health.json")
    if os.path.exists(p):
        with open(p) as f:
            prev = json.load(f)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    h = {"status": status, "checked_at": now,
         "last_success": now if status == "ok" else prev.get("last_success"),
         "failed_checks": [c for c in (rep.checks if rep else []) if c["status"] == "fail"],
         "warnings": sum(1 for c in (rep.checks if rep else []) if c["status"] == "warn"),
         "error": err}
    with open(p, "w") as f:
        json.dump(h, f, indent=1)


def main():
    t = time.time()
    os.makedirs(CACHE, exist_ok=True)
    rep = None
    try:
        out, rep = build()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        write_health("error", rep, f"{type(e).__name__}: {e}")
        return 1
    rep.print()
    if rep.failed():
        log("validation failed: keeping the last good data")
        with open(os.path.join(DATA, "validation_failed.json"), "w") as f:
            json.dump(rep.as_dict(), f, indent=1)
        write_health("failed", rep)
        return 2
    publish(out, rep)
    fp = os.path.join(DATA, "validation_failed.json")
    if os.path.exists(fp):
        os.remove(fp)
    write_health("ok", rep)
    log(f"ok in {time.time() - t:.0f}s, data through {out['meta']['last_complete_day']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
