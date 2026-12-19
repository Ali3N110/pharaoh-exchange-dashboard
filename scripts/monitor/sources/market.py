"""PHAR price (GeckoTerminal pool candles, CoinGecko) and pool-level volume from GeckoTerminal."""
import time

from ..net import http_json
from ..series import utc_day

GT = "https://api.geckoterminal.com/api/v2/networks/avax"
CG = "https://api.coingecko.com/api/v3"
PHAR = "0x13a466998ce03db73abc2d4df3bbd845ed1f28e7"
GT_DEXES = ["pharaoh-exchange-v3", "pharaoh-exchange-legacy", "pharaoh-dlmm", "pharaoh-exchange", "pharaoh-exchange-v1"]


_last = [0.0]


def _gt(path):
    # GeckoTerminal free tier allows about 30 calls a minute, shared by everyone on the same IP.
    wait = 3.0 - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    try:
        return http_json(f"{GT}{path}", timeout=60, tries=6, base_delay=10.0)
    finally:
        _last[0] = time.time()


def ohlcv_day(pool, token=None, limit=1000):
    """Daily candles for a pool, UTC days. Returns {day: (close_usd, volume_usd)}. With token='base'
    prices are for the pool's base token."""
    q = f"?aggregate=1&limit={limit}&currency=usd" + (f"&token={token}" if token else "")
    j = _gt(f"/pools/{pool}/ohlcv/day{q}")
    return {utc_day(r[0]): (float(r[4]), float(r[5])) for r in j["data"]["attributes"]["ohlcv_list"]}


def phar_price_cg():
    """CoinGecko free API (365 days). A point stamped D 00:00 UTC is the close of D-1."""
    j = http_json(f"{CG}/coins/pharaoh-2/market_chart?vs_currency=usd&days=365&interval=daily", timeout=60, base_delay=10.0)
    out = {}
    for ts, p in j["prices"]:
        ts = ts / 1000
        if ts % 86400 == 0:
            out[utc_day(ts - 86400)] = float(p)
    return out


def top_pools_24h(n=15):
    """Rolling 24-hour volume and liquidity of the busiest Pharaoh pools, across its GeckoTerminal dex ids."""
    out = []
    for dex in GT_DEXES:
        try:
            j = _gt(f"/dexes/{dex}/pools?page=1&sort=h24_volume_usd_desc")
        except Exception:  # noqa: BLE001 - an empty or retired dex id is not fatal
            continue
        for p in j.get("data", []):
            a = p["attributes"]
            out.append({"pool": a["address"], "name": a["name"], "dex": dex,
                        "volume_24h": float(a["volume_usd"]["h24"] or 0), "liquidity": float(a.get("reserve_in_usd") or 0)})
    return sorted(out, key=lambda x: -x["volume_24h"])[:n]
