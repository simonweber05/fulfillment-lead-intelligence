from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models.saas_models import GlobalContact, GlobalShop
from app.saas.domain_utils import normalize_shop_domain


class GdprOptOutService:
    """
    Setzt den globalen DSGVO-Widerspruch (is_opted_out = True) auf global_contacts.
    Greift sofort mandantenübergreifend – selbst für bereits freigeschaltete Shops.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def record_opt_out(
        self,
        *,
        email: str | None = None,
        domain: str | None = None,
    ) -> int:
        clean_email = (email or "").strip().lower() or None
        clean_domain_raw = (domain or "").strip() or None
        if not clean_email and not clean_domain_raw:
            raise ValueError(
                "Für einen DSGVO-Widerspruch muss mindestens E-Mail oder Domain angegeben werden."
            )

        now = datetime.now(timezone.utc)
        affected = 0

        if clean_email:
            res = self._db.execute(
                update(GlobalContact)
                .where(
                    GlobalContact.email == clean_email,
                    GlobalContact.is_opted_out.is_(False),
                )
                .values(is_opted_out=True, opted_out_at=now, updated_at=now)
            )
            affected += int(res.rowcount or 0)

        if clean_domain_raw:
            norm = normalize_shop_domain(clean_domain_raw)
            shop = self._db.execute(
                select(GlobalShop).where(GlobalShop.domain == norm.domain)
            ).scalar_one_or_none()
            if shop is not None:
                res = self._db.execute(
                    update(GlobalContact)
                    .where(
                        GlobalContact.shop_id == shop.id,
                        GlobalContact.is_opted_out.is_(False),
                    )
                    .values(is_opted_out=True, opted_out_at=now, updated_at=now)
                )
                affected += int(res.rowcount or 0)

        self._db.commit()
        return affected
