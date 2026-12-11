from datetime import datetime
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

crm_sync_status_enum = ENUM(
    "synced",
    "failed",
    name="crm_sync_status",
    schema="intelligence",
    create_type=False,
)


class CrmSyncRecord(Base):
    __tablename__ = "crm_sync_records"
    __table_args__ = {"schema": "intelligence"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    domain_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.domains.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_entity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.web_entities.id", ondelete="CASCADE"),
        nullable=False,
    )
    lead_score_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("intelligence.lead_scores.id", ondelete="CASCADE"),
        nullable=False,
    )
    crm_provider: Mapped[str] = mapped_column(String(50), nullable=False)
    external_object_id: Mapped[str | None] = mapped_column(Text)
    sync_status: Mapped[str] = mapped_column(crm_sync_status_enum, nullable=False)
    last_action: Mapped[str] = mapped_column(String(24), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CrmFieldMapping(Base):
    __tablename__ = "crm_field_mappings"
    __table_args__ = {"schema": "intelligence"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    crm_provider: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    mappings: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    include_summary_description: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
