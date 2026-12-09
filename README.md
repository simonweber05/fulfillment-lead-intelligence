# Fulfillment Lead Intelligence

Interne B2B-SaaS-Plattform zur Entdeckung, technischen Analyse und deterministischen Bewertung von E-Commerce-Shops für Fulfillment-Dienstleister.

## Aktueller Projektstand (Phase 0 & Phase 1)

Enthalten sind:
- Docker-Compose-Setup für PostgreSQL 17, pgAdmin und `fli-api`
- Alembic-Baseline für die bestehende Domain Registry (`0001_create_domain_registry.sql`)
- FastAPI-Grundgerüst mit SQLAlchemy 2, strukturiertem JSON-Logging und `/health/live` sowie `/health/ready`
- Unit-Tests für die Health-Endpunkte
- Dokumentierte Zielarchitektur unter `docs/architecture.md`

## Lokales Setup (Windows 11 / Docker Desktop / WSL2)

1. Umgebungsvariablen anlegen und Passwörter setzen:
   ```bash
   cp .env.example .env
   ```

2. Container bauen und starten:
   ```bash
   docker compose up -d --build
   ```

3. Datenbank-Migration anwenden:
   - **Auf einer leeren Datenbank:**
     ```bash
     docker compose exec api alembic upgrade head
     ```
   - **Falls `registry` bereits manuell über `0001_create_domain_registry.sql` initialisiert wurde:**
     ```bash
     docker compose exec api alembic stamp 0001_domain_registry
     ```
   - **Aktuellen Migrationsstand prüfen:**
     ```bash
     docker compose exec api alembic current
     ```

4. Tests ausführen:
   ```bash
   docker compose exec api pytest -v
   ```

5. Health-Endpunkte prüfen:
   ```bash
   curl -i http://127.0.0.1:8000/health/live
   curl -i http://127.0.0.1:8000/health/ready
   ```

6. Laufende Image-Digests für späteres Pinning ermitteln:
   ```bash
   docker inspect --format='{{.Name}} -> {{.Config.Image}} | {{.Image}}' fli-postgres fli-pgadmin
   ```

7. Stoppen & Reset:
   - Stoppen (Daten bleiben im Volume erhalten): `docker compose down`
   - Vollständiger Reset (inkl. Volumes): `docker compose down -v`
