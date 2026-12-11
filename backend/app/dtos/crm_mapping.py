from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

# CRM-eigene Vertriebsfelder, die Lead Intelligence NIEMALS überschreiben darf
PROTECTED_CRM_FIELDS: frozenset[str] = frozenset(
    {
        "hubspot_owner_id",
        "lifecyclestage",
        "hs_lead_status",
        "notes_last_contacted",
        "num_associated_deals",
        "dealstage",
        "hs_pipeline",
        "owner_id",
        "deal_stage",
        "sales_notes",
    }
)


class FieldMappingRule(BaseModel):
    source_path: str = Field(min_length=3, max_length=120)
    target_field: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    group: Literal["company", "intelligence"] = "company"

    @field_validator("target_field")
    @classmethod
    def reject_protected_fields(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned.lower() in PROTECTED_CRM_FIELDS:
            raise ValueError(
                f"Das CRM-eigene Feld '{cleaned}' ist geschützt und darf nicht überschrieben werden."
            )
        return cleaned


class CrmFieldMappingRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    public_id: uuid.UUID
    crm_provider: str
    include_summary_description: bool = True
    mappings: list[FieldMappingRule] = Field(default_factory=list)
    protected_fields: list[str] = Field(default_factory=lambda: sorted(PROTECTED_CRM_FIELDS))
    updated_at: datetime


class CrmFieldMappingUpdate(BaseModel):
    include_summary_description: bool | None = None
    mappings: list[FieldMappingRule] | None = None
