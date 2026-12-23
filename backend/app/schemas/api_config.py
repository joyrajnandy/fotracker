from pydantic import BaseModel
from typing import Optional, Dict, Any
from datetime import datetime


class ApiConfigUpdate(BaseModel):
    provider: str = "fyers"
    api_domain: str = "https://api-t1.fyers.in"
    app_id: Optional[str] = None
    secret_key: Optional[str] = None
    redirect_uri: Optional[str] = None
    access_token: Optional[str] = None
    is_active: bool = True


class ApiConfigOut(BaseModel):
    provider: str
    api_domain: str
    app_id: Optional[str] = None
    secret_key_masked: Optional[str] = None
    redirect_uri: Optional[str] = None
    has_access_token: bool = False
    is_active: bool = True
    updated_at: Optional[datetime] = None


class FyersTokenExchange(BaseModel):
    auth_code: str


class ApiTestResult(BaseModel):
    ok: bool
    message: str
    quotes: Optional[Dict[str, Any]] = None
