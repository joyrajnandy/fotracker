from sqlalchemy import Column, Integer, String, Date, DateTime, Numeric, ForeignKey
from sqlalchemy.sql import func
from app.core.database import Base


class Withdrawal(Base):
    """Capital/profit withdrawal entries, including auto-synced interest entries."""
    __tablename__ = "withdrawals"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    amount = Column(Numeric(15, 2), nullable=False)
    withdrawal_date = Column(Date, nullable=False)
    description = Column(String(500), nullable=True)
    source = Column(String(30), nullable=False, default="manual")  # "manual" or "interest"
    interest_id = Column(Integer, ForeignKey("interests.id", ondelete="CASCADE"), nullable=True, unique=True)
    financial_year = Column(String(10), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
