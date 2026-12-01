from pydantic import BaseModel, Field
from typing import List, Optional
from datetime import date, datetime


class WithdrawalCreate(BaseModel):
    amount: float = Field(..., gt=0)
    withdrawal_date: date
    description: Optional[str] = None
    financial_year: Optional[str] = None


class WithdrawalOut(BaseModel):
    id: int
    amount: float
    withdrawal_date: date
    description: Optional[str] = None
    source: str
    interest_id: Optional[int] = None
    financial_year: str
    created_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class WithdrawalCreateResponse(BaseModel):
    entry: WithdrawalOut
    exceeds_last_month_profit: bool
    warning_message: Optional[str] = None


class WithdrawalSummary(BaseModel):
    financial_year: str
    total_withdrawals: float
    total_interest_withdrawals: float
    total_manual_withdrawals: float
    last_month_fo_profit: float
    last_month_label: str
    entries: List[WithdrawalOut]
