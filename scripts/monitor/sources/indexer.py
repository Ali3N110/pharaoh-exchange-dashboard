"""Pharaoh's public indexer (Envio/Hasura GraphQL at gateway.kingdom.dev), the same source DefiLlama's
Pharaoh adapters read. It covers the current deployments only (V3 CL, V3 Legacy, DLMM) from 2025-09.

Used for: daily swap counts, unique traders (tx origin), protocol day data (volume, fees, voter fees,
TVL), xPHAR / p33 day data, conversions and exits. Aggregates over all history time out, so every
query is bounded to one UTC day and past days are cached.
"""
import json
import os
from concurrent.futures import ThreadPoolExecutor

from ..net import http_json
from ..series import add_days, day_range, day_start_ts, utc_day

URL = "https://gateway.kingdom.dev/avalanche/subgraph/v1/graphql"
CHAIN = 43114
PAGE = 1000


def gql(query, variables=None):
    j = http_json(URL, {"query": query, "variables": variables or {}}, timeout=120)
    if j.get("errors"):
        raise RuntimeError(f"indexer: {j['errors'][0].get('message')}")
    return j["data"]


def meta():
    return gql("{ _meta { chainId progressBlock isReady eventsProcessed } }")["_meta"][0]


# ---- protocol day data ---------------------------------------------------------------------------
def protocol_days(entity):
    """{day: {volume, fees, voter_fees, treasury_fees, tvl}} for ClProtocolDayData, LegacyProtocolDayData
    or DLMMProtocolDayData."""
    rows, off = [], 0
    while True:
        r = gql("query($o:Int!){ items: %s(where:{chainId:{_eq:%d}}, order_by:{startOfDay:asc}, limit:%d, offset:$o)"
                "{ startOfDay volumeUSD feesUSD voterFeesUSD treasuryFeesUSD tvlUSD } }" % (entity, CHAIN, PAGE), {"o": off})["items"]
        rows += r
        off += PAGE
        if len(r) < PAGE:
            break
    f = lambda v: float(v) if v not in (None, "") else None  # noqa: E731
    return {utc_day(r["startOfDay"]): {"volume": f(r["volumeUSD"]), "fees": f(r["feesUSD"]), "voter_fees": f(r["voterFeesUSD"]),
                                       "treasury_fees": f(r["treasuryFeesUSD"]), "tvl": f(r["tvlUSD"])} for r in rows}


# ---- swaps and traders ---------------------------------------------------------------------------
def _day_where(d):
    return 'chainId:{_eq:%d}, timestamp:{_gte:"%d", _lt:"%d"}' % (CHAIN, day_start_ts(d), day_start_ts(d) + 86400)


def swap_counts(d):
    w = _day_where(d)
    r = gql("{ cl: ClSwap_aggregate(where:{%s}) { aggregate { count } } lg: LegacySwap_aggregate(where:{%s}) { aggregate { count } }"
            " dl: DLMMSwap_aggregate(where:{%s}) { aggregate { count } } }" % (w, w, w))
    return {k: r[k]["aggregate"]["count"] for k in ("cl", "lg", "dl")}


def origins(d):
    """Distinct transaction senders (tx.origin) that swapped in V3 CL or V3 Legacy pools on day d."""
    out = set()
    for ent in ("ClSwap", "LegacySwap"):
        off = 0
        while True:
            r = gql("query($o:Int!){ items: %s(where:{%s}, distinct_on: origin, order_by:{origin:asc}, limit:%d, offset:$o){ origin } }"
                    % (ent, _day_where(d), PAGE), {"o": off})["items"]
            out.update(x["origin"].lower() for x in r if x["origin"])
            off += PAGE
            if len(r) < PAGE:
                break
    return out


def pool_day_swaps(pool, d):
    w = _day_where(d) + ', pool:{_eq:"%d:%s"}' % (CHAIN, pool.lower())
    return gql("{ a: ClSwap_aggregate(where:{%s}) { aggregate { count } } }" % w)["a"]["aggregate"]["count"]


def update_trades(cache_dir, first_day, last_day, refresh_days=2, workers=4, log=print):
    """Daily swap counts and unique traders, cached. The last `refresh_days` days are always recomputed
    because the indexer can still be catching up on them.

    traders/first_seen.txt holds one line 'YYYY-MM-DD address' per trader, the first day it swapped.
    new traders on day d = addresses whose first day is d."""
    os.makedirs(cache_dir, exist_ok=True)
    cpath = os.path.join(cache_dir, "trades_daily.json")
    fpath = os.path.join(cache_dir, "traders_first_seen.txt")
    cache = json.load(open(cpath)) if os.path.exists(cpath) else {}
    seen = {}
    if os.path.exists(fpath):
        with open(fpath) as f:
            for line in f:
                d, a = line.split()
                seen[a] = d
    redo_from = add_days(last_day, -(refresh_days - 1))
    days = day_range(first_day, last_day)
    need = [d for d in days if d not in cache or d >= redo_from]
    if need:
        cut = min(need)
        seen = {a: d for a, d in seen.items() if d < cut}
        for d in [x for x in days if x >= cut]:
            cache.pop(d, None)
        need = [d for d in days if d >= cut]
        log(f"indexer: swaps and traders for {len(need)} days from {cut}")

        def work(d):
            return d, swap_counts(d), origins(d)

        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = dict((d, (c, o)) for d, c, o in ex.map(work, need))
        for d in need:  # first-seen must be assigned in date order
            c, o = results[d]
            new = 0
            for a in o:
                if a not in seen:
                    seen[a] = d
                    new += 1
            cache[d] = {"cl": c["cl"], "legacy": c["lg"], "dlmm": c["dl"], "traders": len(o), "new_traders": new}
        tmp = cpath + ".tmp"
        with open(tmp, "w") as f:
            json.dump(dict(sorted(cache.items())), f, separators=(",", ":"))
        os.replace(tmp, cpath)
        with open(fpath + ".tmp", "w") as f:
            for a, d in sorted(seen.items(), key=lambda x: (x[1], x[0])):
                f.write(f"{d} {a}\n")
        os.replace(fpath + ".tmp", fpath)
    return {d: cache[d] for d in days if d in cache}, len(seen)


# ---- xPHAR and p33 -------------------------------------------------------------------------------
def xphar_days():
    rows, off = [], 0
    while True:
        r = gql("query($o:Int!){ items: XProtocolTokenGlobalDayData(where:{chainId:{_eq:%d}}, order_by:{startOfDay:asc}, limit:%d, offset:$o)"
                "{ startOfDay balance stakedBalance protocolToken33Balance protocolToken33Ratio autoVaultBalance } }" % (CHAIN, PAGE), {"o": off})["items"]
        rows += r
        off += PAGE
        if len(r) < PAGE:
            break
    f = lambda v: float(v) if v not in (None, "") else None  # noqa: E731
    return {utc_day(r["startOfDay"]): {"supply": f(r["balance"]), "staked": f(r["stakedBalance"]), "p33_supply": f(r["protocolToken33Balance"]),
                                       "p33_ratio": f(r["protocolToken33Ratio"]), "auto_vault": f(r["autoVaultBalance"])} for r in rows}


def _all(entity, fields):
    rows, off = [], 0
    while True:
        r = gql("query($o:Int!){ items: %s(where:{chainId:{_eq:%d}}, order_by:{id:asc}, limit:%d, offset:$o){ %s } }"
                % (entity, CHAIN, PAGE, fields), {"o": off})["items"]
        rows += r
        off += PAGE
        if len(r) < PAGE:
            break
    return rows


def conversions_by_day():
    """PHAR converted to xPHAR per UTC day (amount of xPHAR minted, in whole tokens) and count."""
    amt, cnt = {}, {}
    for r in _all("XProtocolTokenConversion", "timestamp amount"):
        d = utc_day(r["timestamp"])
        amt[d] = amt.get(d, 0.0) + float(r["amount"])
        cnt[d] = cnt.get(d, 0) + 1
    return amt, cnt


def exits_by_day():
    """xPHAR instantly exited per UTC day: PHAR paid out (the event amount) and count."""
    amt, cnt = {}, {}
    for r in _all("XProtocolTokenInstantExit", "timestamp amount"):
        d = utc_day(r["timestamp"])
        amt[d] = amt.get(d, 0.0) + float(r["amount"])
        cnt[d] = cnt.get(d, 0) + 1
    return amt, cnt


def token_price_days(token):
    rows, off = [], 0
    tid = f"{CHAIN}:{token.lower()}"
    while True:
        r = gql('query($o:Int!){ items: TokenDayData(where:{chainId:{_eq:%d}, token:{_eq:"%s"}}, order_by:{startOfDay:asc}, limit:%d, offset:$o)'
                "{ startOfDay priceUSD } }" % (CHAIN, tid, PAGE), {"o": off})["items"]
        rows += r
        off += PAGE
        if len(r) < PAGE:
            break
    return {utc_day(r["startOfDay"]): float(r["priceUSD"]) for r in rows if r["priceUSD"]}


def top_pools(n=25):
    """Largest current pools by TVL across V3 CL, V3 Legacy and DLMM, with their last-30-day volume and fees."""
    # TVL is stored as text, so the indexer cannot sort it numerically: read every pool and sort here.
    out = []
    for ent, fam in (("ClPool", "V3 CL"), ("LegacyPool", "V3 Legacy"), ("DLMMPool", "DLMM")):
        extra = "feeTier" if ent != "DLMMPool" else "binStep"
        for p in _all(ent, f"address symbol totalValueLockedUSD {extra}"):
            out.append({"pool": p["address"].lower(), "name": p["symbol"], "type": fam, "tvl": float(p["totalValueLockedUSD"] or 0),
                        "fee_tier": p.get("feeTier"), "bin_step": p.get("binStep")})
    return sorted(out, key=lambda x: -x["tvl"])[:n]


def pool_window(pools, first_day, last_day):
    """Sum of volume and fees per pool over [first_day, last_day] from ClPoolDayData / LegacyPoolDayData / DLMMPoolDayData."""
    a, b = day_start_ts(first_day), day_start_ts(last_day)
    out = {}
    for ent, fam in (("ClPoolDayData", "V3 CL"), ("LegacyPoolDayData", "V3 Legacy"), ("DLMMPoolDayData", "DLMM")):
        ids = [f"{CHAIN}:{p['pool'].lower()}" for p in pools if p["type"] == fam]
        if not ids:
            continue
        off = 0
        while True:
            r = gql("query($i:[String!]!,$o:Int!){ items: %s(where:{pool:{_in:$i}, startOfDay:{_gte:%d, _lte:%d}}, limit:%d, offset:$o, order_by:{id:asc})"
                    "{ pool startOfDay volumeUSD feesUSD } }" % (ent, a, b, PAGE), {"i": ids, "o": off})["items"]
            for x in r:
                k = x["pool"].split(":")[-1]
                o = out.setdefault(k, {"volume": 0.0, "fees": 0.0, "days": 0})
                o["volume"] += float(x["volumeUSD"] or 0)
                o["fees"] += float(x["feesUSD"] or 0)
                o["days"] += 1
            off += PAGE
            if len(r) < PAGE:
                break
    return out


def carry_forward(rows, last_day):
    """rows [(day, pool, tvl)] -> {day: {pool: tvl}}. A pool has a row only on days it was used, so its last
    known value holds until the next row."""
    by = {}
    for d, p, v in rows:
        by.setdefault(d, []).append((p, v))
    cur, out = {}, {}
    for d in day_range(min(by), last_day):
        cur.update(by.get(d, []))
        out[d] = dict(cur)
    return out


def cl_pool_tvl(last_day):
    """{day: {pool: TVL in USD}} for every V3 CL pool."""
    rows, off = [], 0
    while True:
        r = gql("query($o:Int!){ items: ClPoolDayData(where:{chainId:{_eq:%d}}, order_by:{id:asc}, limit:%d, offset:$o)"
                "{ pool startOfDay tvlUSD } }" % (CHAIN, PAGE), {"o": off})["items"]
        rows += [(utc_day(int(x["startOfDay"])), x["pool"].split(":")[-1].lower(), float(x["tvlUSD"])) for x in r]
        if len(r) < PAGE:
            return carry_forward(rows, last_day)
        off += PAGE


def dlmm_pool_days(pool):
    """{day: {"volume", "fees"}} for one DLMM pool, whole history."""
    out, off = {}, 0
    while True:
        r = gql('query($o:Int!){ items: DLMMPoolDayData(where:{pool:{_eq:"%d:%s"}}, order_by:{startOfDay:asc}, limit:%d, offset:$o)'
                "{ startOfDay volumeUSD feesUSD } }" % (CHAIN, pool.lower(), PAGE), {"o": off})["items"]
        for x in r:
            out[utc_day(int(x["startOfDay"]))] = {"volume": float(x["volumeUSD"]), "fees": float(x["feesUSD"])}
        if len(r) < PAGE:
            return out
        off += PAGE


def pool_day_volume(pool, family, d):
    ent = {"V3 CL": "ClPoolDayData", "V3 Legacy": "LegacyPoolDayData", "DLMM": "DLMMPoolDayData"}[family]
    r = gql('{ items: %s(where:{pool:{_eq:"%d:%s"}, startOfDay:{_eq:%d}}){ volumeUSD } }' % (ent, CHAIN, pool.lower(), day_start_ts(d)))["items"]
    return float(r[0]["volumeUSD"]) if r else 0.0
