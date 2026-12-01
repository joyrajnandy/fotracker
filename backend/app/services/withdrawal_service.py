from sqlalchemy.orm import Session
from datetime import date, datetime, timedelta, timezone
import calendar
from fastapi import HTTPException
from app.models.withdrawal import Withdrawal
from app.models.interest import Interest
from app.models.trade import Trade
from app.schemas.withdrawal import WithdrawalCreate
from app.services.pnl_service import calculate_period_pnl, get_or_create_brokerage_setting
from app.utils.financial_year import get_financial_year, get_current_financial_year


def _last_month_range() -> tuple[date, date, str]:
    ist_today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    first_this_month = ist_today.replace(day=1)
    last_day_prev = first_this_month - timedelta(days=1)
    first_day_prev = last_day_prev.replace(day=1)
    label = first_day_prev.strftime("%b %Y")
    return first_day_prev, last_day_prev, label


def get_last_month_fo_profit(db: Session, user_id: int) -> tuple[float, str]:
    prev_start, prev_end, label = _last_month_range()
    prev_fy = get_financial_year(prev_start)
    trades = (
        db.query(Trade)
        .filter(Trade.user_id == user_id, Trade.financial_year == prev_fy)
        .all()
    )
    b_setting = get_or_create_brokerage_setting(db, user_id, prev_fy)
    custom_total = float(b_setting.custom_total_brokerage) if b_setting.custom_total_brokerage is not None else None
    profit = calculate_period_pnl(trades, prev_start, prev_end, 20.0, custom_total, len(trades))
    return profit, label


def sync_interest_to_withdrawals(db: Session, user_id: int, financial_year: str) -> None:
    """Ensure all Interest entries for the FY are automatically synced into Withdrawals."""
    interests = (
        db.query(Interest)
        .filter(Interest.user_id == user_id, Interest.financial_year == financial_year)
        .all()
    )
    interest_by_id = {i.id: i for i in interests}

    existing_auto = (
        db.query(Withdrawal)
        .filter(
            Withdrawal.user_id == user_id,
            Withdrawal.financial_year == financial_year,
            Withdrawal.source == "interest",
        )
        .all()
    )
    existing_by_int_id = {w.interest_id: w for w in existing_auto if w.interest_id is not None}

    changed = False
    for int_id, intr in interest_by_id.items():
        desc = intr.description or "Interest Accumulated"
        if int_id in existing_by_int_id:
            w = existing_by_int_id[int_id]
            if (
                float(w.amount) != float(intr.amount)
                or w.withdrawal_date != intr.interest_date
                or w.description != desc
            ):
                w.amount = intr.amount
                w.withdrawal_date = intr.interest_date
                w.description = desc
                changed = True
        else:
            db.add(Withdrawal(
                user_id=user_id,
                amount=intr.amount,
                withdrawal_date=intr.interest_date,
                description=desc,
                source="interest",
                interest_id=int_id,
                financial_year=financial_year,
            ))
            changed = True

    for int_id, w in existing_by_int_id.items():
        if int_id not in interest_by_id:
            db.delete(w)
            changed = True

    if changed:
        db.commit()


def get_withdrawal_summary(db: Session, user_id: int, financial_year: str) -> dict:
    sync_interest_to_withdrawals(db, user_id, financial_year)

    entries = (
        db.query(Withdrawal)
        .filter(Withdrawal.user_id == user_id, Withdrawal.financial_year == financial_year)
        .order_by(Withdrawal.withdrawal_date.desc(), Withdrawal.id.desc())
        .all()
    )

    total_interest = round(sum(float(e.amount) for e in entries if e.source == "interest"), 2)
    total_manual = round(sum(float(e.amount) for e in entries if e.source != "interest"), 2)
    total_all = round(total_interest + total_manual, 2)
    last_month_profit, last_month_label = get_last_month_fo_profit(db, user_id)

    return {
        "financial_year": financial_year,
        "total_withdrawals": total_all,
        "total_interest_withdrawals": total_interest,
        "total_manual_withdrawals": total_manual,
        "last_month_fo_profit": last_month_profit,
        "last_month_label": last_month_label,
        "entries": entries,
    }


def add_withdrawal(db: Session, user_id: int, data: WithdrawalCreate) -> dict:
    fy = data.financial_year or get_financial_year(data.withdrawal_date) or get_current_financial_year()
    last_month_profit, last_month_label = get_last_month_fo_profit(db, user_id)

    entry = Withdrawal(
        user_id=user_id,
        amount=data.amount,
        withdrawal_date=data.withdrawal_date,
        description=data.description.strip() if data.description else None,
        source="manual",
        interest_id=None,
        financial_year=fy,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)

    exceeds = float(data.amount) > last_month_profit
    warning_msg = None
    if exceeds:
        warning_msg = (
            f"Warning: Withdrawal amount (₹{float(data.amount):,.2f}) exceeds "
            f"last month's ({last_month_label}) F&O profit (₹{last_month_profit:,.2f})."
        )

    return {
        "entry": entry,
        "exceeds_last_month_profit": exceeds,
        "warning_message": warning_msg,
    }


def delete_withdrawal(db: Session, user_id: int, withdrawal_id: int) -> None:
    w = (
        db.query(Withdrawal)
        .filter(Withdrawal.id == withdrawal_id, Withdrawal.user_id == user_id)
        .first()
    )
    if not w:
        raise HTTPException(status_code=404, detail="Withdrawal entry not found")
    if w.source == "interest":
        raise HTTPException(
            status_code=400,
            detail="Auto-synced interest entries cannot be deleted here; manage them from Interest entries.",
        )
    db.delete(w)
    db.commit()
