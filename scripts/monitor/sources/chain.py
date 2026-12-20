"""Avalanche C-Chain public RPC (archive) and Routescan: PHAR, xPHAR and p33 state at UTC day boundaries.

For every UTC day D we store the first block at or after D 00:00 UTC (block(D)) and read token state at
block(D) - 1, i.e. at the end of day D-1. Levels for day D are the values at the end of D, so they come
from the boundary of D+1. All amounts are raw 18-decimal integers until the final conversion.
"""
import json
import os
from concurrent.futures import ThreadPoolExecutor

from ..net import FetchError, http_json, rpc
from ..series import add_days, day_range, day_start_ts, utc_day
from ..units import hex_to_int, token_amount

C_RPC = "https://api.avax.network/ext/bc/C/rpc"
RS = "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api"
PHAR = "0x13a466998ce03db73abc2d4df3bbd845ed1f28e7"
XPHAR = "0xe8164ea89665dab7a553e667f81f30cfda736b9a"
P33 = "0x26e9dbe75aed331e41272bece932ff1b48926ca9"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_TOPIC = "0x" + "0" * 64
# Uniswap V3 style Swap(address,address,int256,int256,uint160,uint128,int24) used by Pharaoh V3 CL pools
CL_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"

SEL = {"totalSupply": "0x18160ddd", "totalAssets": "0x01e1d114", "totalBurned": "0xd89135cd", "balanceOf": "0x70a08231"}


def _call(to, data, block):
    r = rpc(C_RPC, "eth_call", [{"to": to, "data": data}, hex(block)])
    return 0 if r == "0x" else hex_to_int(r)  # "0x": the contract did not exist yet at that block


def state_at(block):
    """Raw token state at a block: PHAR supply, xPHAR supply, PHAR held by xPHAR, xPHAR convert burns,
    p33 supply and p33 total assets (xPHAR)."""
    bal = SEL["balanceOf"] + XPHAR[2:].rjust(64, "0")
    return {
        "phar_supply": str(_call(PHAR, SEL["totalSupply"], block)),
        "xphar_supply": str(_call(XPHAR, SEL["totalSupply"], block)),
        "phar_in_xphar": str(_call(PHAR, bal, block)),
        "xphar_total_burned": str(_call(XPHAR, SEL["totalBurned"], block)),
        "p33_supply": str(_call(P33, SEL["totalSupply"], block)),
        "p33_assets": str(_call(P33, SEL["totalAssets"], block)),
    }


def head():
    return hex_to_int(rpc(C_RPC, "eth_blockNumber", []))


def block_ts(n, _c={}):  # noqa: B006 - process-wide cache of block timestamps
    if n not in _c:
        _c[n] = hex_to_int(rpc(C_RPC, "eth_getBlockByNumber", [hex(n), False])["timestamp"])
    return _c[n]


def first_block_at_or_after(target, lo, hi):
    """Smallest n in (lo, hi] with ts(n) >= target, given ts(lo) < target <= ts(hi)."""
    step = 0
    while hi - lo > 1:
        tl, th = block_ts(lo), block_ts(hi)
        if step % 2 == 0 and th > tl:
            mid = min(max(lo + int((target - tl) * (hi - lo) / (th - tl)), lo + 1), hi - 1)
        else:
            mid = (lo + hi) // 2
        if block_ts(mid) >= target:
            hi = mid
        else:
            lo = mid
        step += 1
    return hi


def _hint(ts):
    try:
        j = http_json(f"{RS}?module=block&action=getblocknobytime&closest=after&timestamp={ts}", tries=2, timeout=20)
        return int(j["result"]) if j.get("status") == "1" else None
    except Exception:  # noqa: BLE001 - a missing hint only means a full search
        return None


def boundary(d, hi):
    """First block at or after d 00:00 UTC. A Routescan hint is accepted only if the RPC confirms it."""
    t = day_start_ts(d)
    h = _hint(t)
    if h and h > 1 and block_ts(h - 1) < t <= block_ts(h):
        return h
    lo = 1
    if h and block_ts(h) < t:
        lo = h
    return first_block_at_or_after(t, lo, hi)


def update_states(cache_path, first_day, last_needed_day, workers=3, log=print):
    """cache[d] = [block(d), state at block(d)-1]. Idempotent; failed days are retried next run."""
    cache = json.load(open(cache_path)) if os.path.exists(cache_path) else {}
    need = [d for d in day_range(first_day, last_needed_day) if d not in cache]
    if not need:
        return cache
    hi = head()
    if block_ts(hi) < day_start_ts(last_needed_day):
        raise RuntimeError(f"C-Chain head is before {last_needed_day} 00:00 UTC")
    log(f"c-chain: resolving {len(need)} day boundaries and token state")

    def work(d):
        try:
            b = boundary(d, hi)
            return d, [b, state_at(b - 1)]
        except Exception as e:  # noqa: BLE001 - one failed day must not lose the others
            log(f"  {d}: {type(e).__name__}: {str(e)[:140]}")
            return d, None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for d, v in ex.map(work, need):
            if v is not None:
                cache[d] = v
    tmp = cache_path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(dict(sorted(cache.items())), f, separators=(",", ":"))
    os.replace(tmp, cache_path)
    return cache


def levels(cache, days):
    """End-of-day levels in whole tokens for each day d whose next-day boundary is cached."""
    out = {}
    for d in days:
        n = add_days(d, 1)
        if n in cache:
            out[d] = {k: token_amount(int(v), 18) for k, v in cache[n][1].items()}
            out[d]["_raw"] = cache[n][1]
    return out


# ---- PHAR mints and burns (Transfer from / to the zero address) ---------------------------------
def _logs(address, topic_filter, from_block, to_block, topic0=TRANSFER):
    """All matching logs from Routescan, paging by block range so no page limit is hit."""
    out, start = [], from_block
    while start <= to_block:
        extra = "&" + topic_filter if topic_filter else ""
        j = http_json(f"{RS}?module=logs&action=getLogs&address={address}&topic0={topic0}{extra}"
                      f"&fromBlock={start}&toBlock={to_block}&page=1&offset=1000", timeout=60)
        rows = j["result"] if isinstance(j.get("result"), list) else []
        if j.get("status") != "1" and rows == [] and "No records" not in str(j.get("message", "")) + str(j.get("result", "")):
            raise FetchError(f"routescan logs: {j.get('message')} {str(j.get('result'))[:120]}")
        out += rows
        if len(rows) < 1000:
            break
        last = hex_to_int(rows[-1]["blockNumber"])
        out = [r for r in out if hex_to_int(r["blockNumber"]) < last]  # re-read the last block whole
        start = last
    seen, uniq = set(), []
    for r in out:
        k = (r["transactionHash"], r["logIndex"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def phar_mints(to_block):
    """PHAR minted per UTC day (whole tokens): Transfer events from the zero address."""
    out = {}
    for r in _logs(PHAR, f"topic0_1_opr=and&topic1={ZERO_TOPIC}", 0, to_block):
        d = utc_day(hex_to_int(r["timeStamp"]))
        out[d] = out.get(d, 0) + int(r["data"], 16)
    return {d: token_amount(v, 18) for d, v in out.items()}


def phar_burns(from_block, to_block):
    """PHAR burned per UTC day (whole tokens): Transfer events to the zero address, and the share
    burned by the xPHAR contract (the 50% convert penalty)."""
    tot, by_x = {}, {}
    for r in _logs(PHAR, f"topic0_2_opr=and&topic2={ZERO_TOPIC}", from_block, to_block):
        d = utc_day(hex_to_int(r["timeStamp"]))
        v = int(r["data"], 16)
        tot[d] = tot.get(d, 0) + v
        if r["topics"][1][-40:].lower() == XPHAR[2:]:
            by_x[d] = by_x.get(d, 0) + v
    return {d: token_amount(v, 18) for d, v in tot.items()}, {d: token_amount(v, 18) for d, v in by_x.items()}


# ---- DLMM (liquidity book) pools: volume and fees decoded from raw Swap logs ---------------------
# Swap(address indexed sender, address indexed to, uint24 id, bytes32 amountsIn, bytes32 amountsOut,
#      uint24 volatilityAccumulator, bytes32 totalFees, bytes32 protocolFees); bytes32 = X | Y << 128
DLMM_SWAP = "0xad7d6f97abf51ce18e17a38f4d70e975be9c0708474987bb3e26ad21bd93ca70"
# The two pools that carry about 99% of DLMM volume. Y is a dollar stablecoin in both (USDC);
# (pool, name, decimals of X, decimals of Y). Checked: X = USDt and WAVAX, Y = USDC.
DLMM_POOLS = (("0x16888ee58e706c253b821eaa637ae9b2cfea255c", "USDt/USDC", 6, 6),
              ("0x8ac5707f8d4bde1d771d34c7afd81c3922b73379", "WAVAX/USDC", 18, 6))
_M128 = (1 << 128) - 1


def dlmm_day(pool, dx, dy, from_block, to_block):
    """[volume, fees] in USD for one DLMM pool over a block range. Volume counts the input side; X is priced
    at each swap's own execution price (USDC per X), so no outside price feed is involved."""
    vol = fees = 0.0
    for r in _logs(pool, "", from_block, to_block, topic0=DLMM_SWAP):
        w = [int(r["data"][2 + 64 * i: 2 + 64 * (i + 1)], 16) for i in range(6)]
        ix, iy = (w[1] & _M128) / 10 ** dx, (w[1] >> 128) / 10 ** dy
        ox, oy = (w[2] & _M128) / 10 ** dx, (w[2] >> 128) / 10 ** dy
        p = (iy + oy) / (ix + ox) if ix + ox else 0.0
        vol += ix * p + iy
        fees += (w[4] & _M128) / 10 ** dx * p + (w[4] >> 128) / 10 ** dy
    return [vol, fees]


def update_dlmm(cache_path, states, first_day, last_day, workers=2, log=print):
    """cache[d][pool] = [volume, fees] from raw logs, for each day whose block range is known. Idempotent."""
    cache = json.load(open(cache_path)) if os.path.exists(cache_path) else {}
    need = [d for d in day_range(first_day, last_day)
            if (d not in cache or len(cache[d]) < len(DLMM_POOLS)) and d in states and add_days(d, 1) in states]
    if need:
        log(f"routescan: DLMM swap logs for {len(need)} days")

        def work(d):
            b0, b1 = states[d][0], states[add_days(d, 1)][0] - 1
            try:
                return d, {p: dlmm_day(p, dx, dy, b0, b1) for p, _, dx, dy in DLMM_POOLS}
            except Exception as e:  # noqa: BLE001 - retried next run
                log(f"  {d}: {type(e).__name__}: {str(e)[:140]}")
                return d, None

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for d, v in ex.map(work, need):
                if v is not None:
                    cache[d] = v
        tmp = cache_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(dict(sorted(cache.items())), f, separators=(",", ":"))
        os.replace(tmp, cache_path)
    return cache


def count_swap_logs(pool, from_block, to_block):
    """Swap events emitted by one V3 CL pool in [from_block, to_block], read as raw logs from Routescan.
    (The public RPC caps eth_getLogs at 100 blocks, which would take hundreds of calls for one day.)"""
    return len(_logs(pool, "", from_block, to_block, topic0=CL_SWAP))