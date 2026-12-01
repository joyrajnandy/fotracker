from sqlalchemy import Column, Integer, String, Date, DateTime, Numeric, ForeignKey, UniqueConstraint
from sqlalchemy.sql import func
from app.core.database import Base


class OpenPositionPrice(Base):
    """Stores user-entered or live current price (LTP) for open F&O positions."""
    __tablename__ = "open_position_prices"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    symbol = Column(String(100), nullable=False)
    expiry_date = Column(Date, nullable=True)
    current_price = Column(Numeric(15, 4), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "symbol", "expiry_date", name="uq_user_open_pos_price"),
    )
