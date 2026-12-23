import hashlib
from urllib.parse import urlencode
from typing import Optional, Dict, List
import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session
from app.models.api_config import BrokerApiConfig
from app.schemas.api_config import ApiConfigUpdate


def _mask_secret(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    if len(val) <= 4:
        return "****"
    return f"{'*' * (len(val) - 4)}{val[-4:]}"


def get_api_config(db: Session, user_id: int, provider: str = "fyers") -> Optional[BrokerApiConfig]:
    return (
        db.query(BrokerApiConfig)
        .filter(BrokerApiConfig.user_id == user_id, BrokerApiConfig.provider == provider)
        .first()
    )


def format_api_config(cfg: Optional[BrokerApiConfig]) -> dict:
    if not cfg:
        return {
            "provider": "fyers",
            "api_domain": "https://api-t1.fyers.in",
            "app_id": None,
            "secret_key_masked": None,
            "redirect_uri": None,
            "has_access_token": False,
            "is_active": True,
            "updated_at": None,
        }
    return {
        "provider": cfg.provider,
        "api_domain": cfg.api_domain,
        "app_id": cfg.app_id,
        "secret_key_masked": _mask_secret(cfg.secret_key),
        "redirect_uri": cfg.redirect_uri,
        "has_access_token": bool(cfg.access_token),
        "is_active": cfg.is_active,
        "updated_at": cfg.updated_at,
    }


def upsert_api_config(db: Session, user_id: int, data: ApiConfigUpdate) -> BrokerApiConfig:
    domain = (data.api_domain or "https://api-t1.fyers.in").strip().rstrip("/")
    if not domain.startswith(("http://", "https://")):
        domain = f"https://{domain}"

    cfg = get_api_config(db, user_id, data.provider)
    if not cfg:
        cfg = BrokerApiConfig(
            user_id=user_id,
            provider=data.provider,
            api_domain=domain,
            app_id=data.app_id.strip() if data.app_id else None,
            secret_key=data.secret_key.strip() if data.secret_key else None,
            redirect_uri=data.redirect_uri.strip() if data.redirect_uri else None,
            access_token=data.access_token.strip() if data.access_token else None,
            is_active=data.is_active,
        )
        db.add(cfg)
    else:
        cfg.api_domain = domain
        if data.app_id is not None:
            cfg.app_id = data.app_id.strip() or None
        if data.secret_key:
            cfg.secret_key = data.secret_key.strip()
        if data.redirect_uri is not None:
            cfg.redirect_uri = data.redirect_uri.strip() or None
        if data.access_token:
            cfg.access_token = data.access_token.strip()
        cfg.is_active = data.is_active

    db.commit()
    db.refresh(cfg)
    return cfg


def build_fyers_auth_url(db: Session, user_id: int) -> str:
    cfg = get_api_config(db, user_id, "fyers")
    if not cfg or not cfg.app_id or not cfg.redirect_uri:
        raise HTTPException(
            status_code=400,
            detail="Please save your FYERS App ID and Redirect URI first.",
        )
    domain = (cfg.api_domain or "https://api-t1.fyers.in").rstrip("/")
    params = urlencode({
        "client_id": cfg.app_id,
        "redirect_uri": cfg.redirect_uri,
        "response_type": "code",
        "state": "fotracker",
    })
    return f"{domain}/api/v3/generate-authcode?{params}"


def exchange_fyers_auth_code(db: Session, user_id: int, auth_code: str) -> BrokerApiConfig:
    cfg = get_api_config(db, user_id, "fyers")
    if not cfg or not cfg.app_id or not cfg.secret_key:
        raise HTTPException(
            status_code=400,
            detail="Please save your FYERS App ID and Secret Key before exchanging auth code.",
        )
    domain = (cfg.api_domain or "https://api-t1.fyers.in").rstrip("/")
    app_hash = hashlib.sha256(f"{cfg.app_id}:{cfg.secret_key}".encode("utf-8")).hexdigest()
    try:
        resp = httpx.post(
            f"{domain}/api/v3/validate-authcode",
            json={
                "grant_type": "authorization_code",
                "appIdHash": app_hash,
                "code": auth_code.strip(),
            },
            timeout=10.0,
        )
        body = resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"FYERS auth request failed: {exc}")

    token = body.get("access_token")
    if not token:
        raise HTTPException(
            status_code=400,
            detail=body.get("message") or "FYERS did not return an access_token.",
        )
    cfg.access_token = token
    cfg.is_active = True
    db.commit()
    db.refresh(cfg)
    return cfg


def to_fyers_symbol(symbol: str, exchange: Optional[str] = None) -> str:
    """Convert Zerodha/NSE/BSE F&O symbol into FYERS symbol format (EXCH:SYMBOL)."""
    sym = symbol.strip().upper()
    if ":" in sym:
        return sym
    ex = (exchange or "").upper()
    if "BSE" in ex or "BFO" in ex or sym.startswith(("SENSEX", "BANKEX")):
        return f"BSE:{sym}"
    return f"NSE:{sym}"


def fetch_fyers_full_quotes_sync(
    db: Session,
    user_id: int,
    fyers_symbols: List[str],
) -> Dict[str, dict]:
    """Fetch full quote dicts from the user's configured FYERS API domain & token."""
    if not fyers_symbols:
        return {}
    cfg = get_api_config(db, user_id, "fyers")
    if not cfg or not cfg.is_active or not cfg.app_id or not cfg.access_token:
        return {}

    domain = (cfg.api_domain or "https://api-t1.fyers.in").rstrip("/")
    auth_header = f"{cfg.app_id}:{cfg.access_token}"
    try:
        resp = httpx.get(
            f"{domain}/data/quotes",
            params={"symbols": ",".join(fyers_symbols)},
            headers={"Authorization": auth_header},
            timeout=6.0,
        )
        if resp.status_code != 200:
            return {}
        body = resp.json()
        out: Dict[str, dict] = {}
        for item in body.get("d") or []:
            v = item.get("v") or {}
            n = (item.get("n") or v.get("symbol") or "").upper()
            lp = v.get("lp") or v.get("ltp") or v.get("prev_close_price")
            if not n or lp is None:
                continue
            price = round(float(lp), 4)
            prev_c = float(v.get("prev_close_price") or price)
            high_p = float(v.get("high_price") or price)
            low_p = float(v.get("low_price") or price)
            ch = float(v.get("ch") if v.get("ch") is not None else (price - prev_c))
            chp = float(v.get("chp") if v.get("chp") is not None else ((ch / prev_c) * 100 if prev_c else 0.0))
            q_dict = {
                "price": round(price, 2),
                "prev_close": round(prev_c, 2),
                "day_high": round(high_p, 2),
                "day_low": round(low_p, 2),
                "change": round(ch, 2),
                "change_pct": round(chp, 2),
                "market_state": "REGULAR",
                "live": True,
            }
            out[n] = q_dict
            if ":" in n:
                out[n.split(":", 1)[1]] = q_dict
        return out
    except Exception:
        return {}


def fetch_fyers_quotes_sync(
    db: Session,
    user_id: int,
    fyers_symbols: List[str],
) -> Dict[str, float]:
    """Fetch live LTPs from the user's configured FYERS API domain & token."""
    full = fetch_fyers_full_quotes_sync(db, user_id, fyers_symbols)
    return {k: round(float(v["price"]), 2) for k, v in full.items() if v.get("price") is not None}
