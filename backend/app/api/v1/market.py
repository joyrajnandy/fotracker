from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
import httpx
import asyncio
import csv
import io
import json
import os
import re
import time
import zipfile
from datetime import date, timedelta
from typing import Optional, List
from pydantic import BaseModel, Field
from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.security import decode_token
from app.models.user import User
from app.models.investment import Investment
from app.utils.financial_year import get_current_financial_year

router = APIRouter(prefix="/market", tags=["Market"])

_cache: dict = {"data": None, "ts": 0.0}
_user_index_cache: dict[int, dict] = {}
_CACHE_TTL = 5  # seconds

# NSE BhavCopy GSec & FO caches
_gsec_cache: dict = {"by_key": {}, "list": [], "trade_date": None, "ts": 0.0}
_GSEC_TTL = 21600  # 6 hours
_fo_cache: dict = {"by_symbol": {}, "by_spec": {}, "trade_date": None, "ts": 0.0}
_FO_TTL = 900  # 15 minutes

# Webhook-pushed live overrides & SSE subscriber queues
_webhook_quotes: dict[str, dict] = {}
_sse_subscribers: set[asyncio.Queue] = set()
_ws_clients: set[WebSocket] = set()

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


# ─────────────────────────── Yahoo Finance (Indices & ETFs) ───────────────────

async def _fetch_yahoo_quote(
    client: httpx.AsyncClient, symbol: str, display_name: str, bypass_webhook: bool = False
) -> dict:
    # Check webhook-pushed quote first if recent (< 5 min)
    if not bypass_webhook:
        wh = _webhook_quotes.get(symbol.upper())
        if wh and (time.time() - wh["ts"]) < 300:
            return wh["data"]

    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{symbol}"
        try:
            resp = await client.get(
                url, params={"interval": "1m", "range": "1d"}, headers=_HEADERS, timeout=6.0
            )
            resp.raise_for_status()
            result = resp.json().get("chart", {}).get("result")
            if not result:
                continue
            meta = result[0]["meta"]
            price = float(meta.get("regularMarketPrice", 0))
            prev_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
            day_high = float(meta.get("regularMarketDayHigh") or price)
            day_low = float(meta.get("regularMarketDayLow") or price)
            change = round(price - prev_close, 2)
            change_pct = round((change / prev_close) * 100, 2) if prev_close else 0.0
            return {
                "symbol": display_name,
                "price": round(price, 2),
                "prev_close": round(prev_close, 2),
                "day_high": round(day_high, 2),
                "day_low": round(day_low, 2),
                "change": change,
                "change_pct": change_pct,
                "market_state": meta.get("marketState", "REGULAR"),
                "live": True,
            }
        except Exception:
            continue

    return {
        "symbol": display_name,
        "price": None,
        "prev_close": None,
        "day_high": None,
        "day_low": None,
        "change": None,
        "change_pct": None,
        "market_state": "UNAVAILABLE",
        "live": False,
    }


# ─────────────────────────── NSE BhavCopy GSec Loader ─────────────────────────

def _parse_gsec_metadata(symbol: str, fin_name: str = "") -> dict:
    """Extract coupon rate, maturity year, and semi-annual interest pay dates from GSec symbol/name."""
    clean = symbol.upper().replace("-GS", "").strip()
    coupon = None
    maturity_year = None

    m = re.match(r"^(\d{3,4})GS(\d{4})$", clean)
    if m:
        raw_c = int(m.group(1))
        coupon = round(raw_c / 100.0, 2)
        maturity_year = int(m.group(2))
    else:
        cm = re.search(r"(\d+\.\d+)\s*%", fin_name)
        ym = re.search(r"(20\d{2})", fin_name)
        if cm:
            coupon = float(cm.group(1))
        if ym:
            maturity_year = int(ym.group(1))

    # Standard GOI semi-annual coupon cycle
    pay_dates = "Jun 15 & Dec 15"
    pay_md = [(6, 15), (12, 15)]
    if maturity_year:
        if maturity_year % 2 == 0:
            pay_dates = "Apr 15 & Oct 15"
            pay_md = [(4, 15), (10, 15)]
        else:
            pay_dates = "Jun 12 & Dec 12"
            pay_md = [(6, 12), (12, 12)]

    today = date.today()
    candidates = []
    for yr in (today.year, today.year + 1):
        for m, d in pay_md:
            dt = date(yr, m, d)
            if dt >= today:
                candidates.append(dt)
    next_pay_date = min(candidates).isoformat() if candidates else None

    return {
        "coupon_rate": coupon,
        "maturity_year": maturity_year,
        "interest_pay_dates": pay_dates,
        "next_payoff_date": next_pay_date,
        "face_value": 100.0,
    }


async def _load_nse_gsec_bhavcopy(client: httpx.AsyncClient) -> dict:
    """Download & cache all NSE Government Securities (-GS) from nsearchives.nseindia.com."""
    now = time.time()
    if _gsec_cache["by_key"] and (now - _gsec_cache["ts"]) < _GSEC_TTL:
        return _gsec_cache

    for days_back in range(0, 7):
        dt = date.today() - timedelta(days=days_back)
        ds = dt.strftime("%Y%m%d")
        url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ds}_F_0000.csv.zip"
        try:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10.0)
            if resp.status_code != 200:
                continue
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                csv_name = zf.namelist()[0]
                raw_text = zf.read(csv_name).decode("utf-8", errors="ignore")

            by_key: dict = {}
            gsec_list: list = []
            reader = csv.DictReader(io.StringIO(raw_text))
            for row in reader:
                if (row.get("SctySrs") or "").strip().upper() != "GS":
                    continue
                tckr = (row.get("TckrSymb") or "").strip().upper()
                isin = (row.get("ISIN") or "").strip().upper()
                name = (row.get("FinInstrmNm") or tckr).strip()
                cls_p = float(row.get("ClsPric") or row.get("LastPric") or 0)
                last_p = float(row.get("LastPric") or cls_p)
                prev_p = float(row.get("PrvsClsgPric") or cls_p)
                price = round(last_p or cls_p, 4)
                if price <= 0:
                    continue

                meta = _parse_gsec_metadata(tckr, name)
                coupon = meta["coupon_rate"]
                current_yield = round((coupon / price) * 100, 2) if coupon and price > 0 else None

                entry = {
                    "symbol": f"{tckr}-GS",
                    "ticker": tckr,
                    "isin": isin,
                    "name": name,
                    "price": price,
                    "prev_close": round(prev_p, 4),
                    "change": round(price - prev_p, 4),
                    "coupon_rate": coupon,
                    "current_yield": current_yield,
                    "maturity_year": meta["maturity_year"],
                    "interest_pay_dates": meta["interest_pay_dates"],
                    "face_value": meta["face_value"],
                    "trade_date": dt.isoformat(),
                    "source": "NSE BhavCopy",
                }
                by_key[tckr] = entry
                by_key[f"{tckr}-GS"] = entry
                if isin:
                    by_key[isin] = entry
                gsec_list.append(entry)

            if gsec_list:
                _gsec_cache["by_key"] = by_key
                _gsec_cache["list"] = gsec_list
                _gsec_cache["trade_date"] = dt.isoformat()
                _gsec_cache["ts"] = now
                return _gsec_cache
        except Exception:
            continue

    return _gsec_cache


def _parse_option_spec(symbol: str, expiry_date: Optional[date]) -> Optional[tuple]:
    """Extract (underlying, expiry_iso, strike_float, opt_type) from a Zerodha F&O symbol."""
    if not expiry_date:
        return None
    sym = (symbol or "").strip().upper()
    m = re.match(r"^([A-Z]+).*?(\d+(?:\.\d+)?)(CE|PE)$", sym)
    if not m:
        return None
    underlying = m.group(1)
    opt_type = m.group(3)
    # Strip YY + expiry code (e.g. 26D24, 26DEC, 261224) from the middle digits
    tail = sym[len(underlying):-2]
    # Remove leading 2-digit year + month/day code: try matching last 4-6 digits as strike
    # Better: find where year/month prefix ends
    sm = re.match(r"^(?:\d{2}(?:[A-Z]{3}|[1-9OND]\d{2}|\d{4}))(\d+(?:\.\d+)?)$", tail)
    if not sm:
        return None
    strike = round(float(sm.group(1)), 2)
    return (underlying, expiry_date.isoformat(), strike, opt_type)


def get_fo_ltp_map_sync(symbols: List[str], open_positions: Optional[List[dict]] = None) -> dict[str, float]:
    """Synchronously fetch & cache NSE F&O BhavCopy LTPs by FinInstrmNm or (underlying, expiry, strike, opt_type)."""
    if not symbols:
        return {}
    now = time.time()
    if not _fo_cache["by_symbol"] or (now - _fo_cache["ts"]) >= _FO_TTL:
        for days_back in range(0, 7):
            dt = date.today() - timedelta(days=days_back)
            ds = dt.strftime("%Y%m%d")
            url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{ds}_F_0000.csv.zip"
            try:
                resp = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=12.0)
                if resp.status_code != 200 or resp.content[:2] != b"PK":
                    continue
                with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                    csv_name = zf.namelist()[0]
                    raw_text = zf.read(csv_name).decode("utf-8", errors="ignore")
                by_symbol: dict[str, float] = {}
                by_spec: dict[tuple, float] = {}
                for row in csv.DictReader(io.StringIO(raw_text)):
                    fin_nm = (row.get("FinInstrmNm") or "").strip().upper()
                    lp = float(row.get("LastPric") or row.get("ClsPric") or row.get("SttlmPric") or 0)
                    if lp <= 0:
                        continue
                    lp_r = round(lp, 2)
                    if fin_nm:
                        by_symbol[fin_nm] = lp_r
                    tckr = (row.get("TckrSymb") or "").strip().upper()
                    xpry = (row.get("XpryDt") or "").strip()
                    opt = (row.get("OptnTp") or "").strip().upper()
                    strk_s = row.get("StrkPric")
                    if tckr and xpry and opt in ("CE", "PE") and strk_s:
                        try:
                            by_spec[(tckr, xpry, round(float(strk_s), 2), opt)] = lp_r
                        except ValueError:
                            pass
                if by_symbol:
                    _fo_cache["by_symbol"] = by_symbol
                    _fo_cache["by_spec"] = by_spec
                    _fo_cache["trade_date"] = dt.isoformat()
                    _fo_cache["ts"] = now
                    break
            except Exception:
                continue

    lookup = _fo_cache["by_symbol"]
    spec_lookup = _fo_cache.get("by_spec") or {}
    res: dict[str, float] = {}
    pos_by_sym = {p["symbol"]: p for p in (open_positions or [])}
    for s in symbols:
        if not s:
            continue
        su = s.upper()
        if su in lookup:
            res[s] = lookup[su]
        elif s in pos_by_sym:
            spec = _parse_option_spec(s, pos_by_sym[s].get("expiry_date"))
            if spec and spec in spec_lookup:
                res[s] = spec_lookup[spec]
    return res


# ─────────────────────────── AMFI Mutual Fund Lookup ──────────────────────────

async def _fetch_mfapi_by_code(client: httpx.AsyncClient, scheme_code: str) -> Optional[dict]:
    try:
        resp = await client.get(f"https://api.mfapi.in/mf/{scheme_code}/latest", timeout=6.0)
        resp.raise_for_status()
        body = resp.json()
        data = body.get("data") or []
        if data:
            return {
                "ltp": round(float(data[0]["nav"]), 4),
                "name": body.get("meta", {}).get("scheme_name", scheme_code),
                "matched_code": str(scheme_code),
                "source": "AMFI",
            }
    except Exception:
        pass
    return None


async def _search_mfapi(client: httpx.AsyncClient, query: str, prefer_name: Optional[str] = None) -> Optional[dict]:
    try:
        resp = await client.get("https://api.mfapi.in/mf/search", params={"q": query}, timeout=6.0)
        resp.raise_for_status()
        matches = resp.json() or []
        if not matches:
            return None
        target_tokens = set((prefer_name or query).upper().replace("-", " ").split())

        def _score(item: dict) -> tuple:
            sname = item.get("schemeName", "").upper()
            stokens = set(sname.replace("-", " ").split())
            overlap = len(target_tokens & stokens)
            direct_bonus = 2 if ("DIRECT" in sname and ("DIRECT" in target_tokens or "GROWTH" not in target_tokens)) else 0
            growth_bonus = 2 if "GROWTH" in sname else 0
            return (overlap + direct_bonus + growth_bonus, -len(sname))

        best = max(matches, key=_score)
        return await _fetch_mfapi_by_code(client, str(best["schemeCode"]))
    except Exception:
        pass
    return None


async def resolve_live_ltp(
    client: httpx.AsyncClient,
    instrument_code: Optional[str],
    instrument_type: Optional[str] = None,
    name: Optional[str] = None,
    db: Optional[Session] = None,
    user_id: Optional[int] = None,
) -> Optional[dict]:
    """
    Resolve live LTP / NAV:
    0. FYERS Live API (when configured by user)
    1. Webhook override cache (if pushed)
    2. Numeric AMFI Mutual Fund scheme code
    3. NSE BhavCopy Government Securities (-GS or ISIN IN00...)
    4. Yahoo Finance tickers (ETFs / equities)
    5. AMFI scheme name search (scored for Direct/Growth)
    """
    code = (instrument_code or "").strip()
    itype = (instrument_type or "").strip()
    clean_name = (name or "").strip()

    # 0. FYERS Live API (when configured by the user)
    if db is not None and user_id is not None and code:
        try:
            from app.services.fyers_service import fetch_fyers_quotes_sync
            cu = code.upper()
            candidates: list[str] = []
            if itype == "GSec" or "GS" in cu:
                base_gs = cu if cu.endswith("-GS") else f"{cu}-GS"
                candidates = [f"NSE:{base_gs}", f"NSE:{cu}", f"BSE:{cu}"]
            elif not cu.isdigit():
                candidates = [f"NSE:{cu}-EQ", f"NSE:{cu}", f"BSE:{cu}"]
            if candidates:
                fq = fetch_fyers_quotes_sync(db, user_id, candidates)
                for c in candidates:
                    if c in fq and fq[c] > 0:
                        return {
                            "ltp": fq[c],
                            "name": clean_name or code,
                            "matched_code": code,
                            "source": "FYERS Live API",
                        }
        except Exception:
            pass

    # 1. Check webhook-pushed price override
    if code and code.upper() in _webhook_quotes:
        wh = _webhook_quotes[code.upper()]
        if (time.time() - wh["ts"]) < 3600:
            return {
                "ltp": wh["data"]["price"],
                "name": clean_name or code,
                "matched_code": code,
                "source": "Webhook",
            }

    # 2. Numeric AMFI code
    if code.isdigit():
        res = await _fetch_mfapi_by_code(client, code)
        if res:
            return res

    # 3. NSE Official BhavCopy for GSec (-GS or IN00... ISIN)
    if instrument_type == "GSec" or "-GS" in code.upper() or code.upper().startswith("IN00"):
        gsec_db = await _load_nse_gsec_bhavcopy(client)
        lookup_keys = [k.upper() for k in (code, clean_name, code.upper().replace("-GS", "")) if k]
        for k in lookup_keys:
            if k in gsec_db["by_key"]:
                item = gsec_db["by_key"][k]
                return {
                    "ltp": item["price"],
                    "name": item["name"],
                    "matched_code": item["symbol"],
                    "source": f"NSE BhavCopy ({item['trade_date']})",
                }

    # 4. Yahoo Finance ticker candidates
    if code:
        candidates = [code] if ("." in code or code.startswith("^")) else [
            code, f"{code}.NS", f"{code}.BO"
        ]
        for sym in candidates:
            quote = await _fetch_yahoo_quote(client, sym, sym)
            if quote["live"] and quote["price"] is not None:
                return {
                    "ltp": quote["price"],
                    "name": sym,
                    "matched_code": sym,
                    "source": "Yahoo Finance",
                }

    # 5. AMFI search fallback
    search_term = code if (code and not code.upper().startswith("IN")) else clean_name
    if search_term:
        res = await _search_mfapi(client, search_term, prefer_name=clean_name or search_term)
        if res:
            return res

    return None


# ─────────────────────────── Endpoints ────────────────────────────────────────

async def _fetch_gift_nifty_quote(client: httpx.AsyncClient) -> dict:
    """Fetch live GIFT NIFTY futures quote from giftnifty.org."""
    try:
        resp = await client.get(
            "https://www.giftnifty.org/",
            headers={"User-Agent": _HEADERS["User-Agent"]},
            follow_redirects=True,
            timeout=6.0,
        )
        resp.raise_for_status()
        clean = re.sub(r"<[^>]+>", " ", resp.text)
        m = re.search(r"Gift\s+Nifty\s+([\d,]+\.\d{2})\s+([+-]?\d+\.\d+)%", clean, re.IGNORECASE)
        if m:
            price = float(m.group(1).replace(",", ""))
            change_pct = float(m.group(2))
            prev_close = price / (1.0 + change_pct / 100.0) if (1.0 + change_pct / 100.0) != 0 else price
            change = round(price - prev_close, 2)
            return {
                "symbol": "GIFT NIFTY",
                "price": round(price, 2),
                "prev_close": round(prev_close, 2),
                "day_high": round(price, 2),
                "day_low": round(price, 2),
                "change": change,
                "change_pct": round(change_pct, 2),
                "market_state": "REGULAR",
                "live": True,
            }
    except Exception:
        pass
    return {
        "symbol": "GIFT NIFTY",
        "price": None,
        "prev_close": None,
        "day_high": None,
        "day_low": None,
        "change": None,
        "change_pct": None,
        "market_state": "UNAVAILABLE",
        "live": False,
    }


async def _get_cached_indices(
    db: Optional[Session] = None,
    user_id: Optional[int] = None,
) -> dict:
    now = time.time()
    if user_id is not None:
        uc = _user_index_cache.get(user_id)
        if uc and (now - uc["ts"]) < _CACHE_TTL:
            return uc["data"]
    elif _cache["data"] is not None and (now - _cache["ts"]) < _CACHE_TTL:
        return _cache["data"]

    fyers_quotes: dict[str, dict] = {}
    if db is not None and user_id is not None:
        try:
            from app.services.fyers_service import fetch_fyers_full_quotes_sync
            fyers_quotes = fetch_fyers_full_quotes_sync(
                db,
                user_id,
                ["NSE:NIFTY50-INDEX", "BSE:SENSEX-INDEX", "NSE:GIFTNIFTY-INDEX"],
            )
        except Exception:
            fyers_quotes = {}

    nifty_f = fyers_quotes.get("NSE:NIFTY50-INDEX")
    sensex_f = fyers_quotes.get("BSE:SENSEX-INDEX")
    gift_f = fyers_quotes.get("NSE:GIFTNIFTY-INDEX")

    async with httpx.AsyncClient() as client:
        nifty_task = asyncio.sleep(0, result={**nifty_f, "symbol": "NIFTY 50"}) if nifty_f else _fetch_yahoo_quote(client, "^NSEI", "NIFTY 50")
        sensex_task = asyncio.sleep(0, result={**sensex_f, "symbol": "SENSEX"}) if sensex_f else _fetch_yahoo_quote(client, "^BSESN", "SENSEX")
        gift_task = asyncio.sleep(0, result={**gift_f, "symbol": "GIFT NIFTY"}) if gift_f else _fetch_gift_nifty_quote(client)
        nifty, sensex, gift_nifty = await asyncio.gather(nifty_task, sensex_task, gift_task)

    payload = {"indices": [nifty, sensex, gift_nifty], "updated_at": int(now)}
    if nifty["live"] or sensex["live"] or gift_nifty["live"]:
        if user_id is not None:
            _user_index_cache[user_id] = {"data": payload, "ts": now}
        else:
            _cache["data"] = payload
            _cache["ts"] = now
    return payload


@router.get("/indices")
async def get_market_indices(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Fetch real-time SENSEX, NIFTY 50, and GIFT NIFTY quotes (FYERS API if configured, else fallback)."""
    return await _get_cached_indices(db=db, user_id=current_user.id)


@router.get("/stream")
async def stream_market_indices(
    token: str = Query(...),
    db: Session = Depends(get_db),
):
    """
    Scalable Server-Sent Events (SSE) stream for live SENSEX, NIFTY 50 & GIFT NIFTY updates.
    """
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        raise HTTPException(status_code=401, detail="Invalid token")
    uid = int(payload["sub"]) if payload.get("sub") else None

    queue: asyncio.Queue = asyncio.Queue(maxsize=10)
    _sse_subscribers.add(queue)

    async def event_generator():
        try:
            initial = await _get_cached_indices(db=db, user_id=uid)
            yield f"data: {json.dumps(initial)}\n\n"
            # Under WSGI (e.g. PythonAnywhere), do not hold the worker thread open indefinitely
            if os.getenv("DISABLE_BACKGROUND_FEEDER", "").lower() == "true" or os.getenv("PYTHONANYWHERE_DOMAIN"):
                return
            while True:
                try:
                    pushed = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(pushed)}\n\n"
                except asyncio.TimeoutError:
                    latest = await _get_cached_indices(db=db, user_id=uid)
                    yield f"data: {json.dumps(latest)}\n\n"
        finally:
            _sse_subscribers.discard(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.websocket("/ws")
async def websocket_market_indices(
    websocket: WebSocket,
    token: str = Query(...),
    db: Session = Depends(get_db),
):
    """WebSocket stream for live NIFTY 50, SENSEX, and GIFT NIFTY running market values."""
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        await websocket.close(code=1008)
        return
    uid = int(payload["sub"]) if payload.get("sub") else None

    await websocket.accept()
    _ws_clients.add(websocket)
    try:
        initial = await _get_cached_indices(db=db, user_id=uid)
        await websocket.send_json(initial)
        while True:
            await asyncio.sleep(5)
            latest = await _get_cached_indices(db=db, user_id=uid)
            await websocket.send_json(latest)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        _ws_clients.discard(websocket)


class WebhookPricePayload(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=60)
    price: float = Field(..., gt=0)
    change: Optional[float] = 0.0
    change_pct: Optional[float] = 0.0
    day_high: Optional[float] = None
    day_low: Optional[float] = None
    prev_close: Optional[float] = None
    source: Optional[str] = "Webhook"


async def ingest_webhook_quotes(items: List[WebhookPricePayload], db: Optional[Session] = None):
    """Ingest one or more webhook price payloads, update DB holdings, and broadcast via SSE."""
    now = time.time()
    index_updated = False
    for body in items:
        sym = body.symbol.strip().upper()
        prev_c = body.prev_close if body.prev_close is not None else round(body.price - (body.change or 0), 2)
        _webhook_quotes[sym] = {
            "ts": now,
            "source": body.source or "Webhook",
            "data": {
                "symbol": "NIFTY 50" if sym == "^NSEI" else ("SENSEX" if sym == "^BSESN" else sym),
                "price": round(body.price, 4),
                "prev_close": round(prev_c, 4),
                "day_high": round(body.day_high if body.day_high is not None else body.price, 2),
                "day_low": round(body.day_low if body.day_low is not None else body.price, 2),
                "change": round(body.change or 0, 2),
                "change_pct": round(body.change_pct or 0, 2),
                "market_state": "REGULAR",
                "live": True,
            },
        }
        if sym in ("^NSEI", "^BSESN", "NIFTY 50", "SENSEX"):
            index_updated = True

        # Auto-sync matching holdings LTP & current_value in DB when pushed via webhook
        if db is not None:
            from decimal import Decimal
            matched = (
                db.query(Investment)
                .filter(Investment.instrument_code.ilike(sym))
                .all()
            )
            for h in matched:
                qty = Decimal(str(h.quantity or 1))
                ltp_dec = Decimal(str(round(body.price, 4)))
                h.ltp = ltp_dec
                h.current_value = round(qty * ltp_dec, 2)
            if matched:
                db.commit()

    if index_updated:
        _cache["ts"] = 0.0
        latest = await _get_cached_indices()
        for q in list(_sse_subscribers):
            try:
                q.put_nowait(latest)
            except asyncio.QueueFull:
                pass


@router.post("/webhook")
async def market_webhook(
    body: WebhookPricePayload,
    x_webhook_secret: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Webhook receiver for single-symbol real-time price pushes."""
    if x_webhook_secret != settings.SECRET_KEY:
        raise HTTPException(status_code=403, detail="Invalid webhook secret")
    await ingest_webhook_quotes([body], db=db)
    return {"status": "accepted", "symbol": body.symbol.strip().upper(), "price": body.price}


@router.post("/webhook/batch")
async def market_webhook_batch(
    items: List[WebhookPricePayload],
    x_webhook_secret: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Batch webhook receiver for pushing multiple index, GSec, and MF prices at once."""
    if x_webhook_secret != settings.SECRET_KEY:
        raise HTTPException(status_code=403, detail="Invalid webhook secret")
    await ingest_webhook_quotes(items, db=db)
    return {"status": "accepted", "count": len(items)}


async def run_background_webhook_feeder():
    """
    Background task that periodically fetches NIFTY 50, SENSEX, GSec BhavCopy,
    and active Mutual Fund NAVs and ingests them through the webhook pipeline.
    """
    from app.core.database import SessionLocal
    tick = 0
    while True:
        try:
            async with httpx.AsyncClient() as client:
                nifty, sensex = await asyncio.gather(
                    _fetch_yahoo_quote(client, "^NSEI", "NIFTY 50", bypass_webhook=True),
                    _fetch_yahoo_quote(client, "^BSESN", "SENSEX", bypass_webhook=True),
                )
                batch: List[WebhookPricePayload] = []
                for sym_code, q in (("^NSEI", nifty), ("^BSESN", sensex)):
                    if q.get("live") and q.get("price") is not None:
                        batch.append(WebhookPricePayload(
                            symbol=sym_code,
                            price=q["price"],
                            change=q["change"] or 0.0,
                            change_pct=q["change_pct"] or 0.0,
                            day_high=q.get("day_high"),
                            day_low=q.get("day_low"),
                            prev_close=q.get("prev_close"),
                            source="Yahoo Webhook Feeder",
                        ))

                # Every 30 minutes (120 ticks * 15s), refresh GSec BhavCopy & Mutual Fund holdings via webhook
                if tick % 120 == 0:
                    await _load_nse_gsec_bhavcopy(client)
                    with SessionLocal() as db:
                        holdings = db.query(Investment).filter(
                            Investment.instrument_type.in_(["GSec", "Mutual Fund"])
                        ).all()
                        for h in holdings:
                            res = await resolve_live_ltp(client, h.instrument_code, h.instrument_type, h.name)
                            if res and res.get("ltp") is not None:
                                code_key = (h.instrument_code or res.get("matched_code") or h.name).strip()
                                batch.append(WebhookPricePayload(
                                    symbol=code_key,
                                    price=float(res["ltp"]),
                                    source=f"Webhook ({res['source']})",
                                ))
                        if batch:
                            await ingest_webhook_quotes(batch, db=db)
                elif batch:
                    await ingest_webhook_quotes(batch)
        except Exception:
            pass
        tick += 1
        await asyncio.sleep(15)


@router.get("/ltp")
async def get_instrument_ltp(
    instrument_code: str = Query(..., min_length=1, max_length=120),
    instrument_type: Optional[str] = Query(default=None),
    name: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Fetch live LTP / NAV via FYERS API (if configured), NSE GSec BhavCopy, Yahoo, or AMFI."""
    async with httpx.AsyncClient() as client:
        res = await resolve_live_ltp(
            client, instrument_code, instrument_type, name, db=db, user_id=current_user.id
        )
        if res:
            return {
                "instrument_code": instrument_code,
                "ltp": res["ltp"],
                "name": res["name"],
                "matched_code": res["matched_code"],
                "source": res["source"],
            }

    raise HTTPException(
        status_code=404,
        detail=f"Could not fetch live LTP for '{instrument_code}'.",
    )


@router.get("/gsec")
async def get_gsec_bonds(
    financial_year: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Return user's GSec holdings enriched with live price, yield, and interest pay dates,
    plus all active NSE Government Securities from BhavCopy.
    """
    fy = financial_year or get_current_financial_year()
    async with httpx.AsyncClient() as client:
        gsec_db = await _load_nse_gsec_bhavcopy(client)

    holdings = (
        db.query(Investment)
        .filter(
            Investment.user_id == current_user.id,
            Investment.financial_year == fy,
            Investment.instrument_type == "GSec",
        )
        .order_by(Investment.id.desc())
        .all()
    )

    # Try FYERS live quotes for user's GSec holdings
    fyers_gsec: dict[str, float] = {}
    if holdings:
        try:
            from app.services.fyers_service import fetch_fyers_quotes_sync
            f_syms = []
            for h in holdings:
                ck = (h.instrument_code or h.name or "").strip().upper()
                if ck:
                    f_syms.append(f"NSE:{ck if ck.endswith('-GS') else ck + '-GS'}")
            if f_syms:
                fyers_gsec = fetch_fyers_quotes_sync(db, current_user.id, list(set(f_syms)))
        except Exception:
            fyers_gsec = {}

    # Club GSec holdings with the same code and calculate weighted average buy price
    clubbed: dict[str, dict] = {}
    for h in holdings:
        raw_code = (h.instrument_code or h.name or "").strip().upper()
        norm_code = raw_code if raw_code.endswith("-GS") else f"{raw_code}-GS" if "GS" in raw_code else raw_code
        market_item = gsec_db["by_key"].get(raw_code) or gsec_db["by_key"].get(raw_code.replace("-GS", ""))
        fyers_lp = fyers_gsec.get(f"NSE:{norm_code}") or fyers_gsec.get(norm_code) or fyers_gsec.get(raw_code)
        live_price = fyers_lp if fyers_lp is not None else (
            market_item["price"] if market_item else (float(h.ltp) if h.ltp is not None else None)
        )
        qty = float(h.quantity or 1)
        invested = float(h.invested_value)

        if norm_code not in clubbed:
            clubbed[norm_code] = {
                "id": h.id,
                "symbol": h.instrument_code or h.name,
                "market_item": market_item,
                "name": market_item["name"] if market_item else h.name,
                "live_price": live_price,
                "qty": qty,
                "invested_value": invested,
                "lots_count": 1,
                "fallback_curr_val": float(h.current_value) if h.current_value is not None else 0.0,
                "has_fallback_cv": h.current_value is not None,
            }
        else:
            grp = clubbed[norm_code]
            grp["qty"] += qty
            grp["invested_value"] += invested
            grp["lots_count"] += 1
            if live_price is not None:
                grp["live_price"] = live_price
            if h.current_value is not None:
                grp["fallback_curr_val"] += float(h.current_value)
                grp["has_fallback_cv"] = True

    my_bonds = []
    for norm_code, grp in clubbed.items():
        market_item = grp["market_item"]
        live_price = grp["live_price"]
        meta = _parse_gsec_metadata(grp["symbol"], grp["name"])
        coupon = meta["coupon_rate"]
        qty = grp["qty"]
        invested = round(grp["invested_value"], 2)
        buy_p = round(invested / qty, 4) if qty > 0 else 0.0
        curr_val = round(qty * live_price, 2) if live_price is not None else (
            round(grp["fallback_curr_val"], 2) if grp["has_fallback_cv"] else None
        )
        pnl = round(curr_val - invested, 2) if curr_val is not None else None
        cur_yield = round((coupon / live_price) * 100, 2) if (coupon and live_price and live_price > 0) else None

        my_bonds.append({
            "id": grp["id"],
            "symbol": grp["symbol"],
            "isin": market_item["isin"] if market_item else "—",
            "name": grp["name"],
            "coupon_rate": coupon,
            "maturity_year": meta["maturity_year"],
            "interest_pay_dates": meta["interest_pay_dates"],
            "next_payoff_date": meta["next_payoff_date"],
            "next_payoff_amount": round((qty * 100.0 * (coupon / 100.0)) / 2, 2) if coupon else 0.0,
            "face_value": 100.0,
            "qty": qty,
            "buy_price": buy_p,
            "lots_count": grp["lots_count"],
            "live_price": live_price,
            "current_yield": cur_yield,
            "invested_value": invested,
            "current_value": curr_val,
            "pnl": pnl,
            "trade_date": market_item["trade_date"] if market_item else None,
        })

    return {
        "financial_year": fy,
        "bhavcopy_date": gsec_db["trade_date"],
        "my_bonds": my_bonds,
        "all_nse_gsec": gsec_db["list"],
    }
