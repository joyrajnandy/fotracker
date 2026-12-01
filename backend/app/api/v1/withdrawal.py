from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.withdrawal import WithdrawalCreate, WithdrawalCreateResponse, WithdrawalSummary
from app.services.withdrawal_service import get_withdrawal_summary, add_withdrawal, delete_withdrawal
from app.utils.financial_year import get_current_financial_year

router = APIRouter(prefix="/withdrawals", tags=["Withdrawals"])


@router.get("", response_model=WithdrawalSummary)
def list_withdrawals(
    financial_year: str = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    fy = financial_year or get_current_financial_year()
    return get_withdrawal_summary(db, current_user.id, fy)


@router.post("", response_model=WithdrawalCreateResponse, status_code=201)
def create_withdrawal(
    data: WithdrawalCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return add_withdrawal(db, current_user.id, data)


@router.delete("/{withdrawal_id}", status_code=204)
def remove_withdrawal(
    withdrawal_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    delete_withdrawal(db, current_user.id, withdrawal_id)
