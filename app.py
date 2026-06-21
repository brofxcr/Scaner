"""
Crypto Funding Rate Arbitrage Scanner v2.0
Fixes:
  - Exchange filter applies to BOTH sides of trade
  - Sell side is ALWAYS Futures (short) - can't short-sell spot you don't own
  - New filters: min volume, spread range, min funding rate, position type
Run:  python3 app.py
Open: http://localhost:5000
"""

import os, time, logging, threading, requests
from itertools import product as iproduct
from datetime import datetime, timezone
from flask import Flask, jsonify

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)
app = Flask(__name__)

REQUEST_TIMEOUT  = 10
DELAY_BETWEEN    = 0.35
MIN_VOLUME_USD   = 100_000   # lower default, let user filter via UI
REFRESH_INTERVAL = 30

_cache = {"opportunities": [], "last_updated": None, "errors": []}
_lock  = threading.Lock()

# ═════════════════════════════════════════════════════════════════════════════
#  HTTP
# ═════════════════════════════════════════════════════════════════════════════
def _get(url, params=None):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "keep-alive",
    }
    try:
        r = requests.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        log.warning(f"GET {url} → {e}")
        return None

def _d(): time.sleep(DELAY_BETWEEN)

# ═════════════════════════════════════════════════════════════════════════════
#  EXCHANGE FETCHERS  (return {symbol: {spot?: {...}, futures?: {...}}})
# ═════════════════════════════════════════════════════════════════════════════
def fetch_binance():
    out = {}
    spot_raw = _get("https://api.binance.com/api/v3/ticker/24hr"); _d()
    spot_map = {}
    if spot_raw:
        for t in spot_raw:
            s = t.get("symbol","")
            if s.endswith("USDT"):
                try: spot_map[s[:-4]] = {"price": float(t["lastPrice"]), "volume_usd": float(t["quoteVolume"])}
                except: pass

    fund_raw  = _get("https://fapi.binance.com/fapi/v1/premiumIndex"); _d()
    ftick_raw = _get("https://fapi.binance.com/fapi/v1/ticker/24hr");  _d()
    finfo_raw = _get("https://fapi.binance.com/fapi/v1/fundingInfo");   _d()

    fvol = {}
    if ftick_raw:
        for t in ftick_raw:
            s = t.get("symbol","")
            if s.endswith("USDT"):
                try: fvol[s[:-4]] = float(t.get("quoteVolume",0))
                except: pass

    intervals = {}
    if finfo_raw:
        for fi in finfo_raw:
            s = fi.get("symbol","")
            if s.endswith("USDT"):
                intervals[s[:-4]] = int(fi.get("fundingIntervalHours", 8))

    if fund_raw:
        for item in fund_raw:
            s = item.get("symbol","")
            if not s.endswith("USDT"): continue
            b = s[:-4]
            try:
                if b not in out: out[b] = {}
                out[b]["futures"] = {"price": float(item["markPrice"]),
                                     "funding_rate": float(item["lastFundingRate"]),
                                     "funding_interval": intervals.get(b, 8),
                                     "next_funding_ts": int(item["nextFundingTime"])/1000,
                                     "volume_usd": fvol.get(b, 0)}
                if b in spot_map: out[b]["spot"] = spot_map[b]
            except: pass

    for b, sp in spot_map.items():
        if b in out and "spot" not in out[b]: out[b]["spot"] = sp
    return out


def fetch_bybit():
    out = {}
    sp_raw = _get("https://api.bybit.com/v5/market/tickers", {"category":"spot"}); _d()
    spot_map = {}
    if sp_raw and "result" in sp_raw:
        for t in sp_raw["result"].get("list",[]):
            s = t.get("symbol","")
            if s.endswith("USDT"):
                try: spot_map[s[:-4]] = {"price": float(t["lastPrice"]), "volume_usd": float(t.get("turnover24h",0))}
                except: pass

    ft_raw = _get("https://api.bybit.com/v5/market/tickers", {"category":"linear"}); _d()
    if ft_raw and "result" in ft_raw:
        for t in ft_raw["result"].get("list",[]):
            s = t.get("symbol","")
            if not s.endswith("USDT"): continue
            b = s[:-4]
            try:
                nts = t.get("nextFundingTime","0")
                if b not in out: out[b] = {}
                out[b]["futures"] = {"price": float(t["lastPrice"]),
                                     "funding_rate": float(t.get("fundingRate",0)),
                                     "funding_interval": 8,
                                     "next_funding_ts": int(nts)/1000 if nts else 0,
                                     "volume_usd": float(t.get("turnover24h",0))}
                if b in spot_map: out[b]["spot"] = spot_map[b]
            except: pass
    return out


def fetch_bitget():
    out = {}
    sp_raw = _get("https://api.bitget.com/api/v2/spot/market/tickers"); _d()
    spot_map = {}
    if sp_raw and "data" in sp_raw:
        for t in sp_raw["data"]:
            s = t.get("symbol","")
            if s.endswith("USDT"):
                try: spot_map[s[:-4]] = {"price": float(t["lastPr"]), "volume_usd": float(t.get("usdtVolume",0))}
                except: pass

    ft_raw = _get("https://api.bitget.com/api/v2/mix/market/tickers", {"productType":"USDT-FUTURES"}); _d()
    if ft_raw and "data" in ft_raw:
        for t in ft_raw["data"]:
            s = t.get("symbol","")
            if not s.endswith("USDT"): continue
            b = s[:-4]
            try:
                nts = t.get("nextFundingTime","0")
                if b not in out: out[b] = {}
                out[b]["futures"] = {"price": float(t["lastPr"]),
                                     "funding_rate": float(t.get("fundingRate",0)),
                                     "funding_interval": 8,
                                     "next_funding_ts": int(nts)/1000 if nts else 0,
                                     "volume_usd": float(t.get("usdtVolume",0))}
                if b in spot_map: out[b]["spot"] = spot_map[b]
            except: pass
    return out


def fetch_mexc():
    out = {}
    sp_raw = _get("https://api.mexc.com/api/v3/ticker/24hr"); _d()
    spot_map = {}
    if sp_raw:
        for t in sp_raw:
            s = t.get("symbol","")
            if s.endswith("USDT"):
                try: spot_map[s[:-4]] = {"price": float(t["lastPrice"]), "volume_usd": float(t.get("quoteVolume",0))}
                except: pass

    ft_raw = _get("https://contract.mexc.com/api/v1/contract/ticker"); _d()
    if ft_raw and "data" in ft_raw and isinstance(ft_raw["data"], list):
        for t in ft_raw["data"]:
            s = t.get("symbol","")
            if not s.endswith("_USDT"): continue
            b = s[:-5]
            try:
                nts = t.get("nextSettleTime", 0)
                next_ts = int(nts)/1000 if nts and int(nts)>1e10 else int(nts or 0)
                if b not in out: out[b] = {}
                out[b]["futures"] = {"price": float(t.get("lastPrice",0)),
                                     "funding_rate": float(t.get("fundingRate",0)),
                                     "funding_interval": 8,
                                     "next_funding_ts": next_ts,
                                     "volume_usd": float(t.get("amount24",0))}
                if b in spot_map: out[b]["spot"] = spot_map[b]
            except: pass
    return out


def fetch_gate():
    out = {}
    sp_raw = _get("https://api.gateio.ws/api/v4/spot/tickers"); _d()
    spot_map = {}
    if sp_raw:
        for t in sp_raw:
            pair = t.get("currency_pair","")
            if pair.endswith("_USDT"):
                try: spot_map[pair[:-5]] = {"price": float(t["last"]), "volume_usd": float(t.get("quote_volume",0))}
                except: pass

    ft_raw = _get("https://api.gateio.ws/api/v4/futures/usdt/tickers"); _d()
    if ft_raw:
        for t in ft_raw:
            c = t.get("contract","")
            if not c.endswith("_USDT"): continue
            b = c[:-5]
            try:
                if b not in out: out[b] = {}
                out[b]["futures"] = {"price": float(t.get("last",0) or 0),
                                     "funding_rate": float(t.get("funding_rate",0) or 0),
                                     "funding_interval": 8,
                                     "next_funding_ts": float(t.get("funding_next_apply",0) or 0),
                                     "volume_usd": float(t.get("volume_24h_quote",0) or 0)}
                if b in spot_map: out[b]["spot"] = spot_map[b]
            except: pass
    return out


FETCHERS = {"binance": fetch_binance, "bybit": fetch_bybit,
            "bitget": fetch_bitget, "mexc": fetch_mexc, "gate": fetch_gate}

# ═════════════════════════════════════════════════════════════════════════════
#  ARBITRAGE ENGINE
#
#  VALID TRADE STRUCTURES:
#    1. Spot BUY  (buy_exchange)  +  Futures SHORT (sell_exchange)
#       → cash-and-carry; short collects its funding rate
#    2. Futures LONG (buy_exchange)  +  Futures SHORT (sell_exchange)
#       → pure funding arb; COMBINED funding = short_FR - long_FR
#         e.g. short +0.10%, long -0.10%  →  combined = +0.20% per interval
#              short +0.10%, long +0.03%  →  combined = +0.07% (long pays, short earns)
#
#  COMBINED FUNDING RATE FORMULA:
#    combined_FR = short_FR - long_FR
#    (positive = net income; negative = net cost)
#
#  INVALID: Spot as sell side — cannot short-sell spot you don't hold
# ═════════════════════════════════════════════════════════════════════════════
def _secs_until(ts): return max(0, int(ts - time.time())) if ts else 0
def _fmt_cd(s):
    if s <= 0: return "00:00:00"
    return f"{s//3600:02d}:{(s%3600)//60:02d}:{s%60:02d}"

def find_best_opportunities(all_exch_data):
    by_sym = {}
    for exch, sym_data in all_exch_data.items():
        for sym, mkts in sym_data.items():
            if "spot" in mkts and mkts["spot"]["price"] > 0:
                sp = mkts["spot"]
                by_sym.setdefault(sym, []).append({
                    "exchange": exch, "symbol": sym, "market_type": "Spot",
                    "price": sp["price"], "funding_rate": None,
                    "funding_interval": None, "next_funding_ts": None,
                    "volume_usd": sp["volume_usd"]
                })
            if "futures" in mkts and mkts["futures"]["price"] > 0:
                ft = mkts["futures"]
                by_sym.setdefault(sym, []).append({
                    "exchange": exch, "symbol": sym, "market_type": "Futures",
                    "price": ft["price"], "funding_rate": ft["funding_rate"],
                    "funding_interval": ft["funding_interval"],
                    "next_funding_ts": ft["next_funding_ts"],
                    "volume_usd": ft["volume_usd"]
                })

    opps = []
    for sym, snodes in by_sym.items():
        if len(snodes) < 2: continue

        futures_nodes = [n for n in snodes if n["market_type"] == "Futures"]
        if not futures_nodes: continue

        best, best_score = None, -1e18

        # BUY side: Spot OR Futures (long)
        # SELL side: Futures ONLY (short)
        for buy_n in snodes:
            for sell_n in futures_nodes:
                if buy_n is sell_n: continue
                if buy_n["exchange"] == sell_n["exchange"] and buy_n["market_type"] == sell_n["market_type"]:
                    continue

                bp = buy_n["price"]
                sp = sell_n["price"]
                if bp <= 0: continue

                spread = (sp - bp) / bp * 100

                short_fr = sell_n["funding_rate"]   # short side always Futures
                long_fr  = buy_n["funding_rate"]    # None if buy side is Spot

                # ── COMBINED FUNDING RATE ──────────────────────────────────
                # Short receives short_fr (positive = earns, negative = pays)
                # Long  receives -long_fr (long earns when long_fr < 0)
                # Net income per interval = short_fr - long_fr
                #
                # Examples:
                #   short +0.10%, long -0.10%  → combined = +0.10 - (-0.10) = +0.20% ✓
                #   short +0.10%, long +0.03%  → combined = +0.10 - (+0.03) = +0.07% ✓
                #   short -0.05%, long -0.10%  → combined = -0.05 - (-0.10) = +0.05% ✓
                # ──────────────────────────────────────────────────────────
                if short_fr is not None and long_fr is not None:
                    combined_fr = short_fr - long_fr
                elif short_fr is not None:
                    # Spot buy: no long funding, only short side matters
                    combined_fr = short_fr
                else:
                    combined_fr = 0.0

                # Funding interval from the SELL (short) side
                fi  = sell_n["funding_interval"]
                nft = sell_n["next_funding_ts"]

                # Score: maximise combined_fr, break ties with spread
                score = combined_fr * 1000 + spread / 100

                if score > best_score:
                    spot_vol = max((n["volume_usd"] for n in snodes if n["market_type"] == "Spot"), default=0)
                    fut_vol  = max((n["volume_usd"] for n in snodes if n["market_type"] == "Futures"), default=0)
                    if spot_vol < MIN_VOLUME_USD and fut_vol < MIN_VOLUME_USD:
                        continue

                    best_score = score
                    secs = _secs_until(nft) if nft else 0
                    pos_type = "Spot/Short" if buy_n["market_type"] == "Spot" else "Long/Short"

                    best = {
                        "symbol":             sym,
                        "buy_exchange":       buy_n["exchange"],
                        "buy_market_type":    buy_n["market_type"],
                        "buy_price":          bp,
                        "sell_exchange":      sell_n["exchange"],
                        "sell_market_type":   "Futures",
                        "sell_price":         sp,
                        "spread_pct":         round(spread, 4),
                        # Combined funding rate in % (what trader earns per interval)
                        "funding_rate":       round(combined_fr * 100, 6),
                        # Raw rates for tooltip breakdown
                        "short_fr_raw":       round(short_fr * 100, 6) if short_fr is not None else None,
                        "long_fr_raw":        round(long_fr  * 100, 6) if long_fr  is not None else None,
                        "funding_interval":   fi,
                        "next_funding_in":    _fmt_cd(secs),
                        "next_funding_ts":    nft,
                        "spot_volume_24h":    round(spot_vol, 2),
                        "futures_volume_24h": round(fut_vol, 2),
                        "position_type":      pos_type,
                    }

        if best:
            opps.append(best)

    # Sort by combined funding rate desc, then spread desc
    opps.sort(key=lambda x: (x["funding_rate"] if x["funding_rate"] is not None else -999,
                              x["spread_pct"]), reverse=True)
    return opps


# ═════════════════════════════════════════════════════════════════════════════
#  BACKGROUND
# ═════════════════════════════════════════════════════════════════════════════
_scan_status = {"scanning": False, "progress": [], "started_at": None}

def refresh_data():
    global _scan_status
    all_data, errors = {}, []
    with _lock:
        _scan_status = {"scanning": True, "progress": [], "started_at": time.time()}

    for exch, fn in FETCHERS.items():
        try:
            log.info(f"Fetching {exch}…")
            all_data[exch] = fn()
            log.info(f"  {exch}: {len(all_data[exch])} symbols")
            with _lock:
                _scan_status["progress"].append({"exchange": exch, "symbols": len(all_data[exch]), "ok": True})
        except Exception as e:
            log.error(f"{exch}: {e}")
            errors.append(f"{exch}: {e}")
            with _lock:
                _scan_status["progress"].append({"exchange": exch, "symbols": 0, "ok": False})

    opps = find_best_opportunities(all_data)
    log.info(f"Opportunities: {len(opps)}")
    with _lock:
        _cache["opportunities"] = opps
        _cache["last_updated"]  = datetime.now(timezone.utc).isoformat()
        _cache["errors"]        = errors
        _scan_status["scanning"] = False


def _bg_loop():
    # First refresh already started in __main__, so wait one full interval first
    time.sleep(REFRESH_INTERVAL)
    while True:
        try: refresh_data()
        except Exception as e: log.error(f"BG: {e}")
        time.sleep(REFRESH_INTERVAL)


# ═════════════════════════════════════════════════════════════════════════════
#  HTML
# ═════════════════════════════════════════════════════════════════════════════
HTML = r"""<!DOCTYPE html>
<html lang="uk">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>Funding Rate Arbitrage Scanner</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Mono:ital,wght@0,400;0,700;1,400&family=Syne:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{
  --bg:#080c14;--surface:#0d1420;--surface2:#111827;--surface3:#0f1e30;
  --border:#1e2d42;--border2:#243347;
  --accent:#00e5ff;--accent2:#0097a7;
  --green:#00e676;--green-dim:rgba(0,230,118,.12);
  --red:#ff1744;--red-dim:rgba(255,23,68,.12);
  --gold:#ffd600;--gold-dim:rgba(255,214,0,.1);
  --purple:#b464ff;
  --text:#c8d8ec;--text-dim:#5a7a9a;--text-bright:#e8f4ff;
  --mono:'Space Mono',monospace;--sans:'Syne',sans-serif;
}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:var(--sans);min-height:100vh;overflow-x:hidden}
body::before{content:'';position:fixed;inset:0;background:repeating-linear-gradient(0deg,transparent,transparent 2px,rgba(0,229,255,.012) 2px,rgba(0,229,255,.012) 4px);pointer-events:none;z-index:9999}

/* ── HEADER ── */
header{display:flex;align-items:center;justify-content:space-between;padding:14px 28px;border-bottom:1px solid var(--border);background:linear-gradient(180deg,#0a1525,var(--bg));position:sticky;top:0;z-index:200;backdrop-filter:blur(8px)}
.logo{display:flex;align-items:center;gap:10px}
.logo-icon{width:32px;height:32px;background:linear-gradient(135deg,var(--accent),var(--accent2));clip-path:polygon(50% 0%,100% 25%,100% 75%,50% 100%,0% 75%,0% 25%);animation:pulse-logo 3s ease-in-out infinite;flex-shrink:0}
@keyframes pulse-logo{0%,100%{filter:drop-shadow(0 0 5px var(--accent))}50%{filter:drop-shadow(0 0 15px var(--accent))}}
.logo-text{font-size:17px;font-weight:800;letter-spacing:.05em;color:var(--text-bright)}
.logo-text span{color:var(--accent)}
.header-right{display:flex;align-items:center;gap:16px}
.status-badge{display:flex;align-items:center;gap:7px;font-family:var(--mono);font-size:10px;color:var(--text-dim)}
.sdot{width:7px;height:7px;border-radius:50%;background:var(--text-dim);transition:background .3s;flex-shrink:0}
.sdot.live{background:var(--green);box-shadow:0 0 7px var(--green);animation:blink 2s ease-in-out infinite}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.35}}
.last-upd{font-family:var(--mono);font-size:10px;color:var(--text-dim)}
.btn-refresh{display:flex;align-items:center;gap:5px;padding:7px 14px;background:transparent;border:1px solid var(--accent2);color:var(--accent);font-family:var(--mono);font-size:10px;cursor:pointer;letter-spacing:.08em;transition:all .2s;clip-path:polygon(5px 0%,100% 0%,calc(100% - 5px) 100%,0% 100%)}
.btn-refresh:hover{background:rgba(0,229,255,.08);border-color:var(--accent);box-shadow:0 0 14px rgba(0,229,255,.18)}
.btn-refresh.spinning svg{animation:spin 1s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}

/* ── COUNTDOWN ── */
.countdown-bar{height:2px;background:var(--border);overflow:hidden}
.countdown-fill{height:100%;background:linear-gradient(90deg,var(--accent2),var(--accent));width:100%;transition:width 1s linear}

/* ── FILTER PANEL ── */
.filter-panel{background:var(--surface);border-bottom:1px solid var(--border)}
.filter-row{display:flex;align-items:center;gap:0;padding:0;flex-wrap:wrap}
.filter-section{display:flex;align-items:center;gap:10px;padding:11px 20px;border-right:1px solid var(--border);flex-wrap:wrap}
.filter-section:last-child{border-right:none}
.fl{font-size:10px;font-weight:700;letter-spacing:.14em;color:var(--text-dim);text-transform:uppercase;white-space:nowrap}

/* search */
.search-input{background:var(--surface2);border:1px solid var(--border2);color:var(--text-bright);font-family:var(--mono);font-size:12px;padding:6px 12px;outline:none;width:160px;transition:all .2s;clip-path:polygon(4px 0%,100% 0%,calc(100% - 4px) 100%,0% 100%)}
.search-input:focus{border-color:var(--accent2);box-shadow:0 0 10px rgba(0,229,255,.12)}
.search-input::placeholder{color:var(--text-dim)}

/* toggle buttons */
.toggle-group{display:flex;gap:5px;flex-wrap:wrap}
.tog{padding:5px 10px;font-family:var(--mono);font-size:10px;font-weight:700;letter-spacing:.05em;cursor:pointer;border:1px solid var(--border2);background:transparent;color:var(--text-dim);transition:all .15s;text-transform:uppercase;white-space:nowrap}
.tog:hover{border-color:var(--accent2);color:var(--text-bright)}
.tog.on{color:var(--accent);border-color:var(--accent);background:rgba(0,229,255,.07)}
.tog.on-g{color:var(--green);border-color:var(--green);background:var(--green-dim)}
.tog.on-r{color:var(--red);border-color:var(--red);background:var(--red-dim)}

/* range inputs */
.range-group{display:flex;align-items:center;gap:6px}
.range-input{background:var(--surface2);border:1px solid var(--border2);color:var(--text-bright);font-family:var(--mono);font-size:11px;padding:5px 8px;outline:none;width:78px;transition:all .2s}
.range-input:focus{border-color:var(--accent2)}
.range-input::placeholder{color:var(--text-dim)}
.range-sep{color:var(--text-dim);font-size:11px;font-family:var(--mono)}
.unit-label{font-family:var(--mono);font-size:10px;color:var(--text-dim)}

/* filter apply btn */
.btn-apply{padding:6px 14px;background:rgba(0,229,255,.1);border:1px solid var(--accent2);color:var(--accent);font-family:var(--mono);font-size:10px;cursor:pointer;letter-spacing:.07em;transition:all .15s;white-space:nowrap}
.btn-apply:hover{background:rgba(0,229,255,.18);border-color:var(--accent)}

/* ── STATS ── */
.stats-bar{display:flex;padding:0 20px;border-bottom:1px solid var(--border);background:var(--surface);overflow-x:auto}
.stat-item{padding:10px 20px 10px 0;margin-right:20px;border-right:1px solid var(--border);white-space:nowrap}
.stat-item:last-child{border-right:none}
.stat-label{font-size:9px;font-weight:700;letter-spacing:.14em;color:var(--text-dim);text-transform:uppercase;margin-bottom:3px}
.stat-value{font-family:var(--mono);font-size:18px;font-weight:700;color:var(--text-bright)}
.sv-g{color:var(--green)}.sv-r{color:var(--red)}.sv-gold{color:var(--gold)}

/* ── TABLE ── */
.table-wrap{padding:20px 28px;overflow-x:auto}
.data-table{width:100%;border-collapse:collapse;font-size:12px}
.data-table thead tr{border-bottom:2px solid var(--accent2)}
.data-table th{padding:9px 10px;font-family:var(--mono);font-size:9px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;color:var(--text-dim);text-align:left;white-space:nowrap;cursor:pointer;user-select:none;transition:color .15s}
.data-table th:hover,.data-table th.sorted{color:var(--accent)}
.sort-arr{display:inline-block;margin-left:3px;opacity:.35;font-size:8px}
.data-table th.sorted .sort-arr{opacity:1}
.data-table tbody tr{border-bottom:1px solid var(--border);transition:background .1s;animation:row-in .25s ease both}
@keyframes row-in{from{opacity:0;transform:translateX(-5px)}to{opacity:1;transform:translateX(0)}}
.data-table tbody tr:hover{background:rgba(0,229,255,.03)}
.data-table td{padding:10px 10px;vertical-align:middle;white-space:nowrap}
.cell-sym{font-family:var(--mono);font-size:13px;font-weight:700;color:var(--text-bright);letter-spacing:.03em}
.exch-tag{display:inline-flex;align-items:center;padding:2px 7px;border-radius:2px;font-family:var(--mono);font-size:9px;font-weight:700;letter-spacing:.06em}
.eb {background:rgba(243,186,47,.12);color:#f3ba2f;border:1px solid rgba(243,186,47,.25)}
.eby{background:rgba(255,140,0,.12); color:#ff8c00;border:1px solid rgba(255,140,0,.25)}
.ebg{background:rgba(0,229,255,.10); color:var(--accent);border:1px solid rgba(0,229,255,.2)}
.em {background:rgba(0,210,90,.10);  color:#00d25a;border:1px solid rgba(0,210,90,.2)}
.eg {background:rgba(180,100,255,.10);color:var(--purple);border:1px solid rgba(180,100,255,.2)}
.market-badge{display:inline-block;padding:2px 5px;font-family:var(--mono);font-size:8px;font-weight:700;letter-spacing:.07em;margin-left:3px}
.ms{background:rgba(100,180,255,.1);color:#64b4ff;border:1px solid rgba(100,180,255,.2)}
.mf{background:rgba(255,160,0,.1);  color:#ffa000;border:1px solid rgba(255,160,0,.2)}
.pos-badge{display:inline-block;padding:2px 6px;font-family:var(--mono);font-size:8px;font-weight:700;letter-spacing:.06em;border-radius:1px}
.pos-ss{background:rgba(0,229,255,.08);color:var(--accent);border:1px solid rgba(0,229,255,.18)}
.pos-ls{background:rgba(255,214,0,.08);color:var(--gold);border:1px solid rgba(255,214,0,.2)}
.cell-price{font-family:var(--mono);font-size:12px;color:var(--text)}
.cell-spread{font-family:var(--mono);font-size:12.5px;font-weight:700}
.sp-pos{color:var(--green);text-shadow:0 0 7px rgba(0,230,118,.35)}
.sp-neg{color:var(--red)}
.sp-zero{color:var(--text-dim)}
.cell-fr{font-family:var(--mono);font-size:12px;font-weight:700}
.fr-pos{color:var(--green)}.fr-neg{color:var(--red)}
.cell-timer{font-family:var(--mono);font-size:11px;color:var(--gold)}
.cell-vol{font-family:var(--mono);font-size:10.5px;color:var(--text-dim)}
.dir-cell{font-size:14px;text-align:center;color:var(--text-dim);padding:0 2px}
.row-g{background:rgba(0,230,118,.025)!important}
.row-r{background:rgba(255,23,68,.025)!important}

/* loading / empty */
.prog-row{display:flex;align-items:center;gap:10px;font-family:var(--mono);font-size:10px}
.prog-dot{width:7px;height:7px;border-radius:50%;flex-shrink:0}
.prog-ok{background:var(--green);box-shadow:0 0 5px var(--green)}
.prog-err{background:var(--red)}
.prog-wait{background:var(--border2);animation:blink 1s ease-in-out infinite}
.prog-label{color:var(--text-dim);width:60px}
.prog-count{color:var(--text-bright)}
.spinner{width:38px;height:38px;border:2px solid var(--border2);border-top-color:var(--accent);border-radius:50%;animation:spin .75s linear infinite}
.loading-text{font-family:var(--mono);font-size:11px;color:var(--text-dim);letter-spacing:.1em}
.no-data{text-align:center;padding:60px;font-family:var(--mono);color:var(--text-dim);font-size:12px;line-height:2}
.results-count{font-family:var(--mono);font-size:10px;color:var(--text-dim);padding:7px 28px}
.errors-panel{margin:0 28px 10px;padding:9px 13px;background:rgba(255,23,68,.07);border:1px solid rgba(255,23,68,.2);font-family:var(--mono);font-size:10px;color:var(--red);display:none}

/* ── TOOLTIP ── */
[data-tip]{position:relative;cursor:help}
[data-tip]:hover::after{content:attr(data-tip);position:absolute;bottom:calc(100% + 5px);left:50%;transform:translateX(-50%);background:var(--surface2);border:1px solid var(--border2);color:var(--text);font-family:var(--mono);font-size:9px;padding:4px 8px;white-space:nowrap;pointer-events:none;z-index:999}

::-webkit-scrollbar{width:5px;height:5px}
::-webkit-scrollbar-track{background:var(--bg)}
::-webkit-scrollbar-thumb{background:var(--border2);border-radius:3px}
::-webkit-scrollbar-thumb:hover{background:var(--accent2)}
</style>
</head>
<body>

<!-- HEADER -->
<header>
  <div class="logo">
    <div class="logo-icon"></div>
    <div class="logo-text">ARBI<span>SCAN</span> <span style="font-size:10px;opacity:.4;font-weight:400">v2.0</span></div>
  </div>
  <div class="header-right">
    <div class="status-badge">
      <div class="sdot" id="sdot"></div>
      <span id="stxt">CONNECTING…</span>
    </div>
    <div class="last-upd" id="lu">—</div>
    <button class="btn-refresh" id="btnR" onclick="triggerRefresh()">
      <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
        <polyline points="23 4 23 10 17 10"></polyline>
        <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
      </svg>REFRESH
    </button>
  </div>
</header>
<div class="countdown-bar"><div class="countdown-fill" id="cdf"></div></div>

<!-- FILTER PANEL -->
<div class="filter-panel">

  <!-- Row 1: Search + Exchanges + Position Type -->
  <div class="filter-row">
    <div class="filter-section">
      <span class="fl">Search</span>
      <input type="text" class="search-input" id="si" placeholder="BTC, ETH, SOL…" oninput="applyFilters()">
    </div>

    <div class="filter-section">
      <span class="fl">Exchanges</span>
      <div class="toggle-group" id="exchBtns">
        <button class="tog on" data-exch="binance" onclick="toggleEx(this)">Binance</button>
        <button class="tog on" data-exch="bybit"   onclick="toggleEx(this)">Bybit</button>
        <button class="tog on" data-exch="bitget"  onclick="toggleEx(this)">Bitget</button>
        <button class="tog on" data-exch="mexc"    onclick="toggleEx(this)">MEXC</button>
        <button class="tog on" data-exch="gate"    onclick="toggleEx(this)">Gate.io</button>
      </div>
    </div>

    <div class="filter-section">
      <span class="fl">Position Type</span>
      <div class="toggle-group">
        <button class="tog on" id="ptAll" onclick="setPosType('all')">ALL</button>
        <button class="tog" id="ptSS"    onclick="setPosType('ss')">Spot/Short</button>
        <button class="tog" id="ptLS"    onclick="setPosType('ls')">Long/Short</button>
      </div>
    </div>
  </div>

  <!-- Row 2: Numeric filters -->
  <div class="filter-row" style="border-top:1px solid var(--border)">

    <div class="filter-section">
      <span class="fl">Spread %</span>
      <div class="range-group">
        <input type="number" class="range-input" id="spreadMin" placeholder="Min" step="0.01" oninput="applyFilters()">
        <span class="range-sep">–</span>
        <input type="number" class="range-input" id="spreadMax" placeholder="Max" step="0.01" oninput="applyFilters()">
        <span class="unit-label">%</span>
      </div>
      <div class="toggle-group" style="margin-left:4px">
        <button class="tog" id="spAllBtn" onclick="setSpreadPreset('all',this)">All</button>
        <button class="tog" id="spPosBtn" onclick="setSpreadPreset('pos',this)">▲ Pos</button>
        <button class="tog" id="spNegBtn" onclick="setSpreadPreset('neg',this)">▼ Neg</button>
      </div>
    </div>

    <div class="filter-section">
      <span class="fl">Combined FR %</span>
      <div class="range-group">
        <input type="number" class="range-input" id="frMin" placeholder="Min FR" step="0.001" oninput="applyFilters()">
        <span class="unit-label">%  min net</span>
      </div>
    </div>

    <div class="filter-section">
      <span class="fl">Volume 24h (USD)</span>
      <div class="range-group">
        <input type="number" class="range-input" id="volMin" placeholder="Min" step="1000000" oninput="applyFilters()">
        <span class="range-sep">–</span>
        <input type="number" class="range-input" id="volMax" placeholder="Max" step="1000000" oninput="applyFilters()">
        <span class="unit-label">$</span>
      </div>
      <div class="toggle-group" style="margin-left:4px">
        <button class="tog" onclick="setVol(0,'')">All</button>
        <button class="tog" onclick="setVol(1e6,500e6)">1M–500M</button>
        <button class="tog" onclick="setVol(500e6,'')">500M+</button>
      </div>
    </div>

    <div class="filter-section">
      <button class="btn-apply" onclick="resetFilters()">↺ Reset All</button>
    </div>
  </div>
</div>

<!-- STATS -->
<div class="stats-bar">
  <div class="stat-item"><div class="stat-label">Showing</div><div class="stat-value" id="stShowing">—</div></div>
  <div class="stat-item"><div class="stat-label">Total Found</div><div class="stat-value" id="stTotal">—</div></div>
  <div class="stat-item"><div class="stat-label">Pos Spread</div><div class="stat-value sv-g" id="stPos">—</div></div>
  <div class="stat-item"><div class="stat-label">Neg Spread</div><div class="stat-value sv-r" id="stNeg">—</div></div>
  <div class="stat-item"><div class="stat-label">Max Combined FR</div><div class="stat-value sv-gold" id="stFR">—</div></div>
  <div class="stat-item"><div class="stat-label">Best Spread</div><div class="stat-value sv-gold" id="stBS">—</div></div>
  <div class="stat-item"><div class="stat-label">Spot/Short</div><div class="stat-value" id="stSS">—</div></div>
  <div class="stat-item"><div class="stat-label">Long/Short</div><div class="stat-value" id="stLS">—</div></div>
</div>

<div class="errors-panel" id="ep"></div>

<!-- TABLE -->
<div class="table-wrap">
  <div id="loadDiv" class="loading-overlay">
    <div class="spinner"></div>
    <div class="loading-text" id="loadText">SCANNING EXCHANGES…</div>
    <div id="loadProgress" style="display:flex;flex-direction:column;gap:6px;margin-top:12px;min-width:260px"></div>
  </div>
  <table class="data-table" id="tbl" style="display:none">
    <thead><tr>
      <th onclick="sortBy('symbol')">Symbol <span class="sort-arr">↕</span></th>
      <th onclick="sortBy('position_type')">Position <span class="sort-arr">↕</span></th>
      <th onclick="sortBy('buy_exchange')">Buy Exchange <span class="sort-arr">↕</span></th>
      <th onclick="sortBy('buy_market_type')">Buy Type <span class="sort-arr">↕</span></th>
      <th onclick="sortBy('buy_price')">Buy Price <span class="sort-arr">↕</span></th>
      <th class="dir-cell"></th>
      <th onclick="sortBy('sell_exchange')">Sell Exchange <span class="sort-arr">↕</span></th>
      <th>Sell Type</th>
      <th onclick="sortBy('sell_price')">Sell Price <span class="sort-arr">↕</span></th>
      <th onclick="sortBy('spread_pct')" class="sorted">Spread % <span class="sort-arr">↓</span></th>
      <th onclick="sortBy('funding_rate')">Combined FR <span class="sort-arr">↕</span></th>
      <th onclick="sortBy('funding_interval')">Interval <span class="sort-arr">↕</span></th>
      <th>Next Funding</th>
      <th onclick="sortBy('spot_volume_24h')">Spot Vol 24h <span class="sort-arr">↕</span></th>
      <th onclick="sortBy('futures_volume_24h')">Fut Vol 24h <span class="sort-arr">↕</span></th>
    </tr></thead>
    <tbody id="tb"></tbody>
  </table>
  <div class="no-data" id="nd" style="display:none">
    No opportunities match your current filters.<br>
    <span style="font-size:10px;color:var(--text-dim)">Try relaxing the spread, volume or funding rate filters.</span>
  </div>
</div>

<script>
// ── STATE ──────────────────────────────────────────────────────────────────
// ── STATE ──────────────────────────────────────────────────────────────────
const g = id => document.getElementById(id);
const EXLBL = {binance:'Binance',bybit:'Bybit',bitget:'Bitget',mexc:'MEXC',gate:'Gate.io'};
const EXCLS  = {binance:'eb',bybit:'eby',bitget:'ebg',mexc:'em',gate:'eg'};
const EXCHANGES = ['binance','bybit','bitget','mexc','gate'];
const RI = 30000;

let allData = [], sortKey = 'funding_rate', sortDir = -1;
let activeEx = new Set(EXCHANGES);
let posTypeFilter = 'all';
let cdTimer = null, pollTimer = null, nextAt = Date.now() + RI;
// 'waiting' | 'scanning' | 'done'
let scanState = 'waiting';

// ── FORMAT ─────────────────────────────────────────────────────────────────
function fmtP(p){
  if(p===null||p===undefined||p===0&&String(p)!=='0')return'—';
  if(p>=10000)return p.toLocaleString('en-US',{maximumFractionDigits:0});
  if(p>=1000) return p.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  if(p>=1)    return p.toFixed(4);
  return p.toFixed(6);
}
function fmtV(v){
  if(!v)return'—';
  if(v>=1e9)return(v/1e9).toFixed(2)+'B';
  if(v>=1e6)return(v/1e6).toFixed(2)+'M';
  if(v>=1e3)return(v/1e3).toFixed(1)+'K';
  return v.toFixed(0);
}
function mkBadge(mt){return mt==='Spot'?'<span class="market-badge ms">SPOT</span>':'<span class="market-badge mf">PERP</span>';}
function spc(s){return s>0.01?'sp-pos':s<-0.01?'sp-neg':'sp-zero';}
function posBadge(pt){
  return pt==='Spot/Short'
    ?'<span class="pos-badge pos-ss">SPOT/SHORT</span>'
    :'<span class="pos-badge pos-ls">LONG/SHORT</span>';
}

// ── COUNTDOWN ─────────────────────────────────────────────────────────────
function startCD(){
  if(cdTimer)clearInterval(cdTimer);
  cdTimer=setInterval(()=>{
    const pct=Math.max(0,(nextAt-Date.now())/RI*100);
    g('cdf').style.width=pct+'%';
  },300);
}

// ── LOADING OVERLAY ────────────────────────────────────────────────────────
function showLoading(prog){
  g('loadDiv').style.display='flex';
  g('tbl').style.display='none';
  g('nd').style.display='none';

  const done = (prog||[]).length;
  const total = EXCHANGES.length;
  if(scanState==='scanning'){
    g('loadText').textContent = 'SCANNING EXCHANGES… '+done+'/'+total;
  } else {
    g('loadText').textContent = 'CONNECTING TO EXCHANGES…';
  }

  const progDiv = g('loadProgress');
  progDiv.innerHTML = EXCHANGES.map(exch => {
    const found = (prog||[]).find(p=>p.exchange===exch);
    let dotCls='prog-dot prog-wait', info='…';
    if(found && found.ok){  dotCls='prog-dot prog-ok';  info=found.symbols+' symbols'; }
    if(found && !found.ok){ dotCls='prog-dot prog-err'; info='error'; }
    return `<div class="prog-row"><div class="${dotCls}"></div><div class="prog-label">${EXLBL[exch]}</div><div class="prog-count">${info}</div></div>`;
  }).join('');
}

function hideLoading(){
  g('loadDiv').style.display='none';
}

// ── CORE POLL: called every 2s until done, then every 30s ─────────────────
async function poll(){
  try{
    const res  = await fetch('/api/status');
    const stat = await res.json();

    if(stat.scanning){
      scanState = 'scanning';
      showLoading(stat.progress);
      return; // still scanning, keep polling
    }

    if(!stat.last_updated){
      // Not yet started — server just booted, refresh hasn't fired yet
      scanState = 'waiting';
      showLoading([]);
      return; // keep polling
    }

    // Scan complete — fetch the actual data
    scanState = 'done';
    const res2 = await fetch('/api/opportunities');
    const json = await res2.json();
    allData = json.opportunities || [];

    // Update header
    const d = new Date(json.last_updated);
    g('lu').textContent = 'Updated: '+d.toLocaleTimeString();
    g('sdot').className = 'sdot live';
    g('stxt').textContent = 'LIVE';

    const ep = g('ep');
    if((json.errors||[]).length){
      ep.style.display='block';
      ep.textContent='⚠ Exchange errors: '+json.errors.join(' | ');
    } else { ep.style.display='none'; }

    // Stop fast polling, switch to 30s interval
    clearInterval(pollTimer);
    pollTimer = setInterval(fullRefreshCycle, RI);
    nextAt = Date.now()+RI;
    startCD();

    applyFilters();
    hideLoading();

  }catch(e){
    console.error('poll error:', e);
    g('sdot').className='sdot';
    g('stxt').textContent='ERROR';
  }
}

// ── FULL REFRESH (30s cycle) ───────────────────────────────────────────────
async function fullRefreshCycle(){
  try{
    const res  = await fetch('/api/opportunities');
    const json = await res.json();
    if(!json.last_updated) return; // data not ready yet
    allData = json.opportunities || [];
    const d = new Date(json.last_updated);
    g('lu').textContent = 'Updated: '+d.toLocaleTimeString();
    const ep = g('ep');
    if((json.errors||[]).length){
      ep.style.display='block';
      ep.textContent='⚠ Exchange errors: '+json.errors.join(' | ');
    } else { ep.style.display='none'; }
    applyFilters();
  }catch(e){ console.error('refresh error:', e); }
  nextAt = Date.now()+RI;
  startCD();
}

// ── MANUAL REFRESH ─────────────────────────────────────────────────────────
async function triggerRefresh(){
  g('btnR').classList.add('spinning');
  try{
    await fetch('/api/refresh',{method:'POST'});
    scanState='scanning';
    showLoading([]);
    clearInterval(pollTimer);
    pollTimer = setInterval(poll, 1500);
    await poll();
  }finally{
    g('btnR').classList.remove('spinning');
  }
}

// ── FILTERS ────────────────────────────────────────────────────────────────
function numVal(id){const v=parseFloat(g(id).value);return isNaN(v)?null:v;}

function applyFilters(){
  const search    = g('si').value.trim().toUpperCase();
  const spreadMin = numVal('spreadMin'), spreadMax = numVal('spreadMax');
  const frMin     = numVal('frMin');
  const volMin    = numVal('volMin'),    volMax    = numVal('volMax');

  let rows = allData.filter(r=>{
    if(search && !r.symbol.toUpperCase().includes(search)) return false;
    if(!activeEx.has(r.buy_exchange))  return false;
    if(!activeEx.has(r.sell_exchange)) return false;
    if(posTypeFilter==='ss' && r.position_type!=='Spot/Short') return false;
    if(posTypeFilter==='ls' && r.position_type!=='Long/Short') return false;
    if(spreadMin!==null && r.spread_pct < spreadMin) return false;
    if(spreadMax!==null && r.spread_pct > spreadMax) return false;
    if(frMin!==null && (r.funding_rate||0) < frMin)  return false;
    const vol = Math.max(r.spot_volume_24h||0, r.futures_volume_24h||0);
    if(volMin!==null && vol < volMin) return false;
    if(volMax!==null && vol > volMax) return false;
    return true;
  });

  rows.sort((a,b)=>{
    let va=a[sortKey]??-Infinity, vb=b[sortKey]??-Infinity;
    if(typeof va==='string') va=va.toLowerCase();
    if(typeof vb==='string') vb=vb.toLowerCase();
    return sortDir*(va>vb?1:va<vb?-1:0);
  });

  renderStats(rows);
  renderTable(rows);
  updateSortH();
}

function renderStats(rows){
  const posC=rows.filter(r=>r.spread_pct>0).length;
  const negC=rows.filter(r=>r.spread_pct<=0).length;
  const ssC =rows.filter(r=>r.position_type==='Spot/Short').length;
  const lsC =rows.filter(r=>r.position_type==='Long/Short').length;
  const frs =rows.map(r=>r.funding_rate||0);
  const maxFR=frs.length?Math.max(...frs):0;
  const sps =rows.map(r=>r.spread_pct);
  const bestS=sps.length?Math.max(...sps):-Infinity;
  g('stShowing').textContent=rows.length;
  g('stTotal').textContent=allData.length;
  g('stPos').textContent=posC;
  g('stNeg').textContent=negC;
  g('stFR').textContent=maxFR>0?maxFR.toFixed(4)+'%':'—';
  g('stBS').textContent=isFinite(bestS)?bestS.toFixed(4)+'%':'—';
  g('stSS').textContent=ssC;
  g('stLS').textContent=lsC;
}

function renderTable(rows){
  if(scanState!=='done'){ showLoading([]); return; }
  hideLoading();
  const tbl=g('tbl'), nd=g('nd'), tb=g('tb');
  if(rows.length===0){ tbl.style.display='none'; nd.style.display='block'; return; }
  tbl.style.display=''; nd.style.display='none';

  tb.innerHTML=rows.map((r,i)=>{
    const rowCls=r.spread_pct>0?'row-g':r.spread_pct<0?'row-r':'';
    const exc=EXCLS[r.buy_exchange]||'', exc2=EXCLS[r.sell_exchange]||'';
    const fr=r.funding_rate;
    const frD=fr!=null?(fr>0?'+':'')+fr.toFixed(4)+'%':'—';
    const frCls=fr==null?'':fr>0?'fr-pos':'fr-neg';
    let frTip='';
    if(r.short_fr_raw!=null) frTip+='Short('+EXLBL[r.sell_exchange]+'): '+(r.short_fr_raw>0?'+':'')+r.short_fr_raw.toFixed(4)+'%';
    if(r.long_fr_raw!=null)  frTip+=(frTip?' | ':'')+'Long('+EXLBL[r.buy_exchange]+'): '+(r.long_fr_raw>0?'+':'')+r.long_fr_raw.toFixed(4)+'%';
    if(frTip) frTip+=' → Net: '+frD;
    return `<tr class="${rowCls}" style="animation-delay:${Math.min(i,40)*10}ms">
<td class="cell-sym">${r.symbol}</td>
<td>${posBadge(r.position_type)}</td>
<td><span class="exch-tag ${exc}">${EXLBL[r.buy_exchange]||r.buy_exchange}</span></td>
<td>${mkBadge(r.buy_market_type)}</td>
<td class="cell-price">$${fmtP(r.buy_price)}</td>
<td class="dir-cell">→</td>
<td><span class="exch-tag ${exc2}">${EXLBL[r.sell_exchange]||r.sell_exchange}</span></td>
<td><span class="market-badge mf">PERP</span></td>
<td class="cell-price">$${fmtP(r.sell_price)}</td>
<td class="cell-spread ${spc(r.spread_pct)}">${r.spread_pct>=0?'+':''}${r.spread_pct.toFixed(4)}%</td>
<td class="cell-fr ${frCls}"${frTip?' data-tip="'+frTip+'"':''}>${frD}</td>
<td style="font-family:var(--mono);font-size:10.5px;color:var(--text-dim)">${r.funding_interval?r.funding_interval+'h':'—'}</td>
<td class="cell-timer">${r.next_funding_in||'—'}</td>
<td class="cell-vol">$${fmtV(r.spot_volume_24h)}</td>
<td class="cell-vol">$${fmtV(r.futures_volume_24h)}</td>
</tr>`;
  }).join('');
}

function updateSortH(){
  document.querySelectorAll('.data-table th').forEach(th=>{
    th.classList.remove('sorted');
    const a=th.querySelector('.sort-arr'); if(a)a.textContent='↕';
  });
  document.querySelectorAll('.data-table th[onclick]').forEach(th=>{
    const m=th.getAttribute('onclick').match(/sortBy\('(\w+)'\)/);
    if(m&&m[1]===sortKey){ th.classList.add('sorted'); const a=th.querySelector('.sort-arr'); if(a)a.textContent=sortDir===-1?'↓':'↑'; }
  });
}
function sortBy(k){if(sortKey===k)sortDir*=-1;else{sortKey=k;sortDir=-1;}applyFilters();}

function toggleEx(btn){
  const e=btn.dataset.exch;
  if(activeEx.has(e)){if(activeEx.size===1)return;activeEx.delete(e);btn.classList.remove('on');}
  else{activeEx.add(e);btn.classList.add('on');}
  applyFilters();
}
function setPosType(type){
  posTypeFilter=type;
  ['ptAll','ptSS','ptLS'].forEach(id=>g(id).className='tog');
  g({all:'ptAll',ss:'ptSS',ls:'ptLS'}[type]).className='tog on';
  applyFilters();
}
function setSpreadPreset(type,btn){
  ['spAllBtn','spPosBtn','spNegBtn'].forEach(id=>g(id).className='tog');
  btn.className='tog on';
  g('spreadMin').value=type==='pos'?'0.001':'';
  g('spreadMax').value=type==='neg'?'-0.001':'';
  applyFilters();
}
function setVol(min,max){g('volMin').value=min||'';g('volMax').value=max||'';applyFilters();}
function resetFilters(){
  ['si','spreadMin','spreadMax','frMin','volMin','volMax'].forEach(id=>g(id).value='');
  posTypeFilter='all';
  ['ptAll','ptSS','ptLS'].forEach(id=>g(id).className='tog'); g('ptAll').className='tog on';
  ['spAllBtn','spPosBtn','spNegBtn'].forEach(id=>g(id).className='tog');
  activeEx=new Set(EXCHANGES);
  document.querySelectorAll('[data-exch]').forEach(b=>b.className='tog on');
  applyFilters();
}

// ── INIT ───────────────────────────────────────────────────────────────────
// Poll every 2s until data is ready, then switch to 30s cycle
pollTimer = setInterval(poll, 2000);
poll(); // immediate first call
</script>
</body>
</html>"""

# ═════════════════════════════════════════════════════════════════════════════
#  ROUTES
# ═════════════════════════════════════════════════════════════════════════════
@app.route("/")
def index(): return HTML

@app.route("/api/status")
def api_status():
    with _lock:
        return jsonify({
            "scanning": _scan_status.get("scanning", False),
            "progress": _scan_status.get("progress", []),
            "last_updated": _cache.get("last_updated"),
            "count": len(_cache.get("opportunities", [])),
        })

@app.route("/api/opportunities")
def api_opps():
    with _lock: return jsonify(_cache)

@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    threading.Thread(target=refresh_data, daemon=True).start()
    return jsonify({"status": "started"})

threading.Thread(target=refresh_data, daemon=True).start()
threading.Thread(target=_bg_loop,     daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    log.info(f"→ http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)