from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.db.session import SessionLocal
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_icp_profiles() -> None:
    with SessionLocal() as db:
        db.execute(text("TRUNCATE TABLE intelligence.icp_profiles RESTART IDENTITY CASCADE;"))
        db.commit()


def test_icp_profile_crud_and_activation_flow() -> None:
    app = create_app()
    with TestClient(app) as client:
        # 1. Active Profile liefert automatisch weber_simon_smb_v1
        active_resp = client.get("/api/v1/scoring/icp-profiles/active")
        assert active_resp.status_code == 200
        active_data = active_resp.json()
        assert active_data["profile_key"] == "weber_simon_smb_v1"
        assert active_data["is_active"] is True
        assert "67" in active_data["config"]["regional_postal_prefixes"]
        assert active_data["config"]["min_daily_parcels"] == 10
        assert active_data["config"]["max_daily_parcels"] == 100

        # 2. Bestehendes Profil ohne Code-Änderung anpassen
        updated_cfg = dict(active_data["config"])
        updated_cfg["min_daily_parcels"] = 15
        updated_cfg["max_daily_parcels"] = 120
        updated_cfg["regional_postal_prefixes"] = ["67", "68", "69"]

        put_resp = client.put(
            "/api/v1/scoring/icp-profiles/weber_simon_smb_v1",
            json={
                "display_name": "Weber-Simon SMB Angepasst",
                "config": updated_cfg,
            },
        )
        assert put_resp.status_code == 200
        put_data = put_resp.json()
        assert put_data["display_name"] == "Weber-Simon SMB Angepasst"
        assert put_data["config"]["min_daily_parcels"] == 15
        assert put_data["config"]["regional_postal_prefixes"] == ["67", "68", "69"]

        # 3. Neues Profil anlegen und aktivieren
        create_resp = client.post(
            "/api/v1/scoring/icp-profiles",
            json={
                "profile_key": "dach_scaleup_v1",
                "display_name": "DACH Scaleup v1",
                "is_active": False,
                "config": updated_cfg,
            },
        )
        assert create_resp.status_code == 201

        act_resp = client.post("/api/v1/scoring/icp-profiles/dach_scaleup_v1/activate")
        assert act_resp.status_code == 200
        assert act_resp.json()["is_active"] is True

        list_resp = client.get("/api/v1/scoring/icp-profiles")
        assert list_resp.status_code == 200
        profiles = list_resp.json()
        assert len(profiles) == 2
        active_keys = [p["profile_key"] for p in profiles if p["is_active"]]
        assert active_keys == ["dach_scaleup_v1"]
