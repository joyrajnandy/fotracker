from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.sql import func
from app.core.database import Base


class BrokerApiConfig(Base):
    """Per-user broker / market-data API configuration (e.g. FYERS API v3 or custom domain)."""
    __tablename__ = "broker_api_configs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = Column(String(40), nullable=False, default="fyers")
    api_domain = Column(String(255), nullable=False, default="https://api-t1.fyers.in")
    app_id = Column(String(120), nullable=True)
    secret_key = Column(String(255), nullable=True)
    redirect_uri = Column(String(500), nullable=True)
    access_token = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "provider", name="uq_user_api_provider"),
    )
