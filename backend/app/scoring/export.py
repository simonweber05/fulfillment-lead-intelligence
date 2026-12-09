import csv
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
import io
from typing import Literal

LEAD_EXPORT_COLUMNS: tuple[str, ...] = (
    "tier",
    "total_score",
    "registrable_domain",
    "canonical_url",
    "legal_name",
    "legal_form",
    "detected_platform",
    "postal_code",
    "city",
    "country_code",
    "contact_email",
    "contact_phone",
    "decision_maker_name",
    "decision_maker_role",
    "shipping_carriers",
    "self_fulfillment_hint",
    "vat_id",
    "top_reasons",
    "scored_at",
)


@dataclass(frozen=True)
class LeadExportRow:
    tier: str
    total_score: Decimal
    registrable_domain: str
    canonical_url: str
    legal_name: str | None = None
    legal_form: str | None = None
    detected_platform: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country_code: str | None = None
    contact_emails: list[str] = field(default_factory=list)
    contact_phones: list[str] = field(default_factory=list)
    decision_makers: list[dict[str, str]] = field(default_factory=list)
    shipping_carriers: list[str] = field(default_factory=list)
    self_fulfillment_hint: bool = False
    vat_id: str | None = None
    score_reasons: list[dict[str, object]] = field(default_factory=list)
    scored_at: datetime | None = None


def extract_top_reasons(
    score_reasons: list[dict[str, object]],
    *,
    limit: int = 3,
) -> list[str]:
    if not score_reasons or limit <= 0:
        return []

    def _sort_key(item: dict[str, object]) -> float:
        raw_points = item.get("points", 0.0)
        try:
            return float(raw_points)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0.0

    ranked = sorted(score_reasons, key=_sort_key, reverse=True)
    result: list[str] = []
    for entry in ranked:
        text = str(entry.get("reason", "")).strip()
        if text:
            result.append(text)
        if len(result) >= limit:
            break
    return result


def serialize_leads_to_csv(
    rows: list[LeadExportRow],
    *,
    delimiter: Literal[",", ";"] = ",",
) -> str:
    buffer = io.StringIO()
    writer = csv.writer(
        buffer,
        delimiter=delimiter,
        quoting=csv.QUOTE_MINIMAL,
        lineterminator="\n",
    )
    writer.writerow(LEAD_EXPORT_COLUMNS)

    for row in rows:
        primary_email = next((e.strip() for e in row.contact_emails if e and e.strip()), "")
        primary_phone = next((p.strip() for p in row.contact_phones if p and p.strip()), "")
        primary_dm = row.decision_makers[0] if row.decision_makers else {}
        dm_name = str(primary_dm.get("name", "")).strip()
        dm_role = str(primary_dm.get("role", "")).strip()
        carriers = "|".join(c.strip() for c in row.shipping_carriers if c and c.strip())
        top_reasons = "|".join(extract_top_reasons(row.score_reasons, limit=3))

        writer.writerow(
            [
                row.tier,
                f"{row.total_score:.2f}",
                row.registrable_domain,
                row.canonical_url,
                row.legal_name or "",
                row.legal_form or "",
                row.detected_platform or "",
                row.postal_code or "",
                row.city or "",
                row.country_code or "",
                primary_email,
                primary_phone,
                dm_name,
                dm_role,
                carriers,
                "true" if row.self_fulfillment_hint else "false",
                row.vat_id or "",
                top_reasons,
                row.scored_at.isoformat() if row.scored_at is not None else "",
            ]
        )

    return buffer.getvalue()
