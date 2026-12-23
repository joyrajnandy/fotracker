from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.api_config import ApiConfigUpdate, ApiConfigOut, FyersTokenExchange, ApiTestResult
from app.services.fyers_service import (
    get_api_config,
    format_api_config,
    upsert_api_config,
    build_fyers_auth_url,
    exchange_fyers_auth_code,
    fetch_fyers_quotes_sync,
)

router = APIRouter(prefix="/api-config", tags=["API Config"])


@router.get("", response_model=ApiConfigOut)
def read_api_config(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    cfg = get_api_config(db, current_user.id, "fyers")
    return format_api_config(cfg)


@router.put("", response_model=ApiConfigOut)
def save_api_config(
    data: ApiConfigUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    cfg = upsert_api_config(db, current_user.id, data)
    return format_api_config(cfg)


@router.get("/fyers-auth-url")
def get_fyers_login_url(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return {"auth_url": build_fyers_auth_url(db, current_user.id)}


@router.post("/fyers-token", response_model=ApiConfigOut)
def validate_fyers_auth_code(
    body: FyersTokenExchange,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    cfg = exchange_fyers_auth_code(db, current_user.id, body.auth_code)
    return format_api_config(cfg)


@router.post("/test", response_model=ApiTestResult)
def test_api_connection(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    cfg = get_api_config(db, current_user.id, "fyers")
    if not cfg or not cfg.app_id or not cfg.access_token:
        return ApiTestResult(
            ok=False,
            message="Please configure your App ID and Access Token first.",
        )
    quotes = fetch_fyers_quotes_sync(
        db, current_user.id, ["NSE:NIFTY50-INDEX", "BSE:SENSEX-INDEX"]
    )
    if quotes:
        return ApiTestResult(
            ok=True,
            message=f"Connected to {cfg.api_domain} — fetched live quotes.",
            quotes=quotes,
        )
    return ApiTestResult(
        ok=False,
        message=f"Could not fetch live quotes from {cfg.api_domain}. Check App ID, Access Token, or market hours.",
    )
