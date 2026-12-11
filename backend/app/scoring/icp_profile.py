from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models.scoring_models import IcpProfile
from app.dtos.icp_profiles import (
    DimensionWeightsConfig,
    FitWeightsConfig,
    IcpProfileConfig,
    IcpProfileCreate,
    IcpProfileRead,
    IcpProfileUpdate,
    MonthlyOrderBracket,
    TierThresholdsConfig,
)

DEFAULT_ICP_PROFILE_KEY = "weber_simon_smb_v1"
DEFAULT_ICP_DISPLAY_NAME = "Weber-Simon Fulfillment SMB v1"
DEFAULT_ICP_DESCRIPTION = (
    "Zielkundenprofil fokussiert auf monatliche Bestellungen (wählbare Korridore) "
    "und 20–500 unterschiedliche SKUs in der Region Speyer / Rhein-Neckar."
)


def build_default_weber_simon_config() -> IcpProfileConfig:
    return IcpProfileConfig()


class IcpProfileNotFoundError(LookupError):
    pass


class IcpProfileConflictError(ValueError):
    pass


class IcpProfileService:
    def __init__(self, db: Session) -> None:
        self._db = db

    @staticmethod
    def _to_read(row: IcpProfile) -> IcpProfileRead:
        return IcpProfileRead(
            public_id=row.public_id,
            profile_key=row.profile_key,
            display_name=row.display_name,
            description=row.description,
            is_active=row.is_active,
            config=IcpProfileConfig.model_validate(row.config or {}),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def ensure_default_profile(self) -> IcpProfile:
        active = self._db.execute(
            select(IcpProfile).where(IcpProfile.is_active.is_(True)).limit(1)
        ).scalar_one_or_none()
        if active is not None:
            return active

        existing_default = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == DEFAULT_ICP_PROFILE_KEY)
        ).scalar_one_or_none()
        if existing_default is not None:
            existing_default.is_active = True
            self._db.flush()
            return existing_default

        now = datetime.now(timezone.utc)
        profile = IcpProfile(
            profile_key=DEFAULT_ICP_PROFILE_KEY,
            display_name=DEFAULT_ICP_DISPLAY_NAME,
            description=DEFAULT_ICP_DESCRIPTION,
            is_active=True,
            config=build_default_weber_simon_config().model_dump(mode="json"),
            created_at=now,
            updated_at=now,
        )
        self._db.add(profile)
        self._db.flush()
        self._db.refresh(profile)
        return profile

    def get_active_profile(self) -> IcpProfileRead:
        profile = self.ensure_default_profile()
        self._db.commit()
        return self._to_read(profile)

    def get_active_config(self) -> tuple[str, IcpProfileConfig]:
        profile = self.ensure_default_profile()
        return profile.profile_key, IcpProfileConfig.model_validate(profile.config or {})

    def list_profiles(self) -> list[IcpProfileRead]:
        self.ensure_default_profile()
        self._db.commit()
        rows = list(
            self._db.execute(
                select(IcpProfile).order_by(IcpProfile.is_active.desc(), IcpProfile.profile_key.asc())
            )
            .scalars()
            .all()
        )
        return [self._to_read(r) for r in rows]

    def get_profile_by_key(self, profile_key: str) -> IcpProfileRead:
        self.ensure_default_profile()
        row = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == profile_key)
        ).scalar_one_or_none()
        if row is None:
            raise IcpProfileNotFoundError(f"ICP-Profil '{profile_key}' nicht gefunden.")
        return self._to_read(row)

    def create_profile(self, payload: IcpProfileCreate) -> IcpProfileRead:
        existing = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == payload.profile_key)
        ).scalar_one_or_none()
        if existing is not None:
            raise IcpProfileConflictError(
                f"ICP-Profil '{payload.profile_key}' existiert bereits."
            )

        now = datetime.now(timezone.utc)
        try:
            if payload.is_active:
                self._db.execute(
                    update(IcpProfile)
                    .where(IcpProfile.is_active.is_(True))
                    .values(is_active=False)
                )
            row = IcpProfile(
                profile_key=payload.profile_key,
                display_name=payload.display_name,
                description=payload.description,
                is_active=payload.is_active,
                config=payload.config.model_dump(mode="json"),
                created_at=now,
                updated_at=now,
            )
            self._db.add(row)
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return self._to_read(row)

    def update_profile(self, profile_key: str, payload: IcpProfileUpdate) -> IcpProfileRead:
        self.ensure_default_profile()
        row = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == profile_key)
        ).scalar_one_or_none()
        if row is None:
            raise IcpProfileNotFoundError(f"ICP-Profil '{profile_key}' nicht gefunden.")

        try:
            if payload.display_name is not None:
                row.display_name = payload.display_name
            if payload.description is not None:
                row.description = payload.description
            if payload.config is not None:
                row.config = payload.config.model_dump(mode="json")
            row.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return self._to_read(row)

    def activate_profile(self, profile_key: str) -> IcpProfileRead:
        self.ensure_default_profile()
        row = self._db.execute(
            select(IcpProfile).where(IcpProfile.profile_key == profile_key)
        ).scalar_one_or_none()
        if row is None:
            raise IcpProfileNotFoundError(f"ICP-Profil '{profile_key}' nicht gefunden.")

        try:
            self._db.execute(
                update(IcpProfile)
                .where(IcpProfile.is_active.is_(True), IcpProfile.id != row.id)
                .values(is_active=False)
            )
            row.is_active = True
            row.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return self._to_read(row)


__all__ = [
    "DEFAULT_ICP_DESCRIPTION",
    "DEFAULT_ICP_DISPLAY_NAME",
    "DEFAULT_ICP_PROFILE_KEY",
    "DimensionWeightsConfig",
    "FitWeightsConfig",
    "IcpProfileConfig",
    "IcpProfileConflictError",
    "IcpProfileCreate",
    "IcpProfileNotFoundError",
    "IcpProfileRead",
    "IcpProfileService",
    "IcpProfileUpdate",
    "MonthlyOrderBracket",
    "TierThresholdsConfig",
    "build_default_weber_simon_config",
]
