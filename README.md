# Fulfillment Lead Intelligence

Interne B2B-Lead-Intelligence-Plattform zur systematischen Entdeckung, technischen Analyse, deterministischen ICP-Bewertung und Export-Aufbereitung von E-Commerce-Shops für 3PL-/Fulfillment-Dienstleister.

---

## Architektur & Pipeline-Übersicht

- **Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic (`0001`–`0008`), PostgreSQL 17 (`fli-postgres`), Redis 7 (`fli-redis`), Async-Worker (`fli-worker`).
- **Datenbank-Schemas:**
  - `registry`: `discovery_providers`, `domains`, `web_entities`, `domain_urls`, `domain_discoveries`, `domain_exclusions`, `discovery_queries`, `discovery_runs`
  - `crawler`: `crawl_runs`, `fetched_pages`
  - `intelligence`: `entity_profiles` (inkl. `decision_makers`), `extraction_evidences`, `lead_scores` (inkl. `previous_score`, `score_delta`, `promoted_to_tier_a`), `crm_sync_records`
- **End-to-End-Pipeline:**
  1. **Discovery (`app/discovery/`)**: SERP-Abfragen via `DataForSEOAdapter` (oder `MockDiscoveryProvider`), Normalisierung, Domain-/Tenant-Deduplizierung und Kosten-Tracking (`total_cost`, `CPQL`).
  2. **Crawler (`app/crawler/`)**: SSRF-geschützter `SafeHttpClient`, `robots.txt`-Prüfung und priorisierte Unterseiten-Extraktion (`imprint`, `shipping`, `contact`, `shop_catalog`, `privacy`).
  3. **Signal-Extraktion (`app/extraction/`)**: E-Commerce-Shop-Erkennung, Plattform-Signatur (`shopify`, `woocommerce`, `shopware`, `jtl_shop`, `magento`, `oxid`, `prestashop`, `wix`), Impressum/Rechtsform/USt-IdNr./HRB, Versanddienstleister & Fulfillment-Signale inkl. `extraction_evidences`.
  4. **ICP-Scoring (`app/scoring/`)**: Deterministische `icp_v1`-Engine (0–100 Punkte, 5 Dimensionen + Gatekeeper-Disqualifikation, Tiers `A`/`B`/`C`/`D`/`disqualified`) und CSV-Export.
  5. **Orchestrierung & Worker (`app/pipeline/`, `app/workers/`)**: Zuverlässige Redis-Queue (`BLMOVE`, Idempotenz, verzögerte Retries, Dead-Letter-Queue) für Einzel-, Batch- und `auto_enrich`-Durchläufe.

---

## API-Endpunkte & Oberflächen

| Bereich | Endpunkte | Beschreibung |
| --- | --- | --- |
| **UI & Doku** | `GET /dashboard`, `GET /docs` | Lead-Review- & Pipeline-Dashboard, interaktive OpenAPI-Doku |
| **Health** | `GET /health/live`, `GET /health/ready` | Liveness- und PostgreSQL-Readiness-Probes |
| **Domain Registry** | `POST /api/v1/domains`, `GET /api/v1/domains`, `GET /api/v1/domains/{id}`, `POST /api/v1/domains/{id}/exclusions`, `POST /api/v1/exclusions/{id}/revoke` | URL-Ingest, Suche, Domain-Sperren (`all`, `analysis`, `sales`, `monitoring`) |
| **Discovery** | `GET/POST /api/v1/discovery/queries`, `POST /api/v1/discovery/queries/generate`, `POST /api/v1/discovery/queries/{id}/run`, `POST /api/v1/discovery/queries/{id}/enqueue`, `POST /api/v1/discovery/dispatch-due` | Query-Verwaltung, Batch-Generierung, synchroner/asynchroner Lauf (optional `auto_enrich=true`) |
| **Crawler** | `POST /api/v1/crawler/entities/{id}/crawl`, `POST /api/v1/crawler/entities/{id}/enqueue` | Website-Crawl synchron oder via Queue |
| **Extraktion** | `POST /api/v1/extraction/entities/{id}/extract`, `POST /api/v1/extraction/entities/{id}/enqueue`, `GET /api/v1/extraction/entities/{id}/profile` | Shop-/Impressum-/Fulfillment-Extraktion & Evidenz-Abruf |
| **Scoring & Export** | `POST /api/v1/scoring/entities/{id}/score`, `POST /api/v1/scoring/entities/{id}/enqueue`, `GET /api/v1/scoring/entities/{id}/score`, `GET /api/v1/scoring/leads`, `GET /api/v1/scoring/leads/export` | ICP-Bewertung inkl. Score-Delta & Tier-A-Aufstieg, gefilterte Lead-Liste und CSV-Download (`qualified_leads.csv` inkl. Entscheider) |
| **CRM Sync** | `POST /api/v1/crm/sync-qualified`, `GET /api/v1/crm/sync-records` | Idempotenter HubSpot-Push-Sync für qualifizierte A/B-Leads (Domain-Deduplizierung & Sync-Protokoll) |
| **Pipeline** | `POST /api/v1/pipeline/entities/{id}/enrich`, `POST /api/v1/pipeline/entities/{id}/enqueue`, `POST /api/v1/pipeline/batch/enqueue-unanalyzed`, `POST /api/v1/pipeline/batch/enqueue-stale` | Vollständige Anreicherungskette, Batch-Enrichment & regelmäßiges Re-Crawling veralteter Shops |
| **Analytics & Jobs** | `GET /api/v1/analytics/overview`, `GET /api/v1/jobs/metrics`, `GET /api/v1/jobs/{job_id}` | Echtzeit-Funnel-KPIs, Top-Plattformen, CPQL und Redis-Job-Status |

---

## Umgebungsvariablen (`.env`)

Vorlage: [`.env.example`](.env.example).

| Variable | Beschreibung | Beispiel / Standard |
| --- | --- | --- |
| `APP_ENV`, `LOG_LEVEL` | Laufzeitumgebung und Log-Level | `local`, `INFO` |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT` | PostgreSQL-Zugangsdaten & Host-Port | `fulfillment_leads`, `fli_app`, `5432` |
| `DATABASE_URL` | SQLAlchemy-/Alembic-Verbindungsstring | `postgresql+psycopg://fli_app:...@postgres:5432/fulfillment_leads` |
| `REDIS_URL`, `REDIS_PORT` | Redis-Verbindung für Worker-Queue | `redis://redis:6379/0`, `6379` |
| `WORKER_POLL_TIMEOUT_SECONDS`, `WORKER_SCHEDULER_INTERVAL_SECONDS`, `WORKER_MAX_JOB_ATTEMPTS` | Worker-Steuerung und Retry-Limit | `2`, `30`, `3` |
| `API_PORT` | Lokaler Port der FastAPI-Anwendung | `8000` |
| `DATAFORSEO_BASE_URL` | Basis-URL der DataForSEO SERP API | `https://api.dataforseo.com` |
| `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` | Zugangsdaten für echte DataForSEO-Discovery-Läufe (für Tests/Mock-Betrieb optional) | *(leer)* |
| `DATAFORSEO_TIMEOUT_SECONDS`, `DATAFORSEO_MAX_RETRIES` | HTTP-Timeout und Retry-Policy für DataForSEO | `15.0`, `2` |
| `HUBSPOT_BASE_URL`, `HUBSPOT_ACCESS_TOKEN`, `HUBSPOT_TIMEOUT_SECONDS` | HubSpot CRM v3 Push-Sync Konfiguration (optional) | `https://api.hubapi.com`, *(leer)*, `15.0` |
| `PGADMIN_DEFAULT_EMAIL`, `PGADMIN_DEFAULT_PASSWORD`, `PGADMIN_PORT` | Lokales pgAdmin-Setup | `admin@example.com`, `5050` |

---

## Lokales Setup (Docker Compose)

1. **Umgebungsvariablen initialisieren:**
   ```bash
   cp .env.example .env
   ```
   *(Für produktive SERP-Läufe `DATAFORSEO_LOGIN` und `DATAFORSEO_PASSWORD` eintragen.)*

2. **Docker-Services bauen und starten (`postgres`, `redis`, `api`, `worker`, optional `pgadmin`):**
   ```bash
   docker compose up -d --build
   ```

3. **Datenbank-Migrationen anwenden:**
   ```bash
   docker compose exec api alembic upgrade head
   docker compose exec api alembic current
   ```

4. **Dashboard & OpenAPI-Dokumentation aufrufen:**
   - **Lead-Review-Dashboard:** <http://127.0.0.1:8000/dashboard>
   - **OpenAPI / Swagger UI:** <http://127.0.0.1:8000/docs>
   - **Readiness-Check:** <http://127.0.0.1:8000/health/ready>

5. **Linting & Tests ausführen (0,00 € Kosten, vollständig gemockt):**
   ```bash
   docker compose exec api ruff check app tests
   docker compose exec api pytest -v
   ```

6. **Stoppen & Reset:**
   - Stoppen (Daten bleiben im Volume erhalten): `docker compose down`
   - Vollständiger Reset (inkl. Volumes): `docker compose down -v`
