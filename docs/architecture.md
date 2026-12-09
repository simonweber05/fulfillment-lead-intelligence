# Verbindliche Zielarchitektur – Fulfillment Lead Intelligence

Dieses Dokument beschreibt die verbindliche Zielstruktur (Status A) sowie die Abgrenzung zu späteren Ausbaustufen (Status C). Es werden bewusst keine leeren Platzhalter-Module vorab angelegt; neue Verzeichnisse entstehen schrittweise pro Entwicklungsphase.

## 1. Kernprinzipien

1. **Entitätstrennung (`registry.domains` vs. `registry.web_entities`):**
   - `registry.domains` repräsentiert ausschließlich registrierbare DNS-Domains (`UNIQUE(registrable_domain)`).
   - Ab Migration `0002` repräsentiert `registry.web_entities` eigenständige Website-/Shop-Entitäten unterhalb einer Domain (z. B. `shop-a.myshopify.com` und `shop-b.myshopify.com` unter `myshopify.com` sowie `www.beispiel.de` unter `beispiel.de`).
   - Fachliche Shopprofile (`commerce.*`), Scores (`scoring.*`) und Vertriebsleads (`sales.*`) referenzieren `web_entity_id`.
2. **Schema-Grenze `registry` vs. `discovery`:**
   - `registry` verwaltet Domains, URLs, Aliase, technische Vorprüfungen und Sperren.
   - Zukünftige Discovery-Steuerung (`query_templates`, `query_statistics`, `provider_accounts`, `cost_aggregates`) erhält ein eigenes Schema `discovery`.
3. **Globale Intelligence vs. Mandantendaten:**
   - Öffentliche Shopdaten (`registry`, `commerce`, `scoring`) werden global einmal erhoben.
   - Vertriebsdaten (`sales.tenant_leads`, `lead_notes`, `qualifications`, `tenant_score_results`, `crm_sync_records`) sind strikt per `tenant_id` (und später PostgreSQL Row Level Security) isoliert.
4. **Deterministisches Scoring & Evidenz:**
   - Der Fit-Score wird regelbasiert über unveränderliche YAML-Regelwerke (`rules/scoring/fit-vX.Y.yaml`) inkl. `model_version` und `rules_checksum` (SHA-256) berechnet.
   - Jedes erkannte Merkmal besitzt Quelle (`source_url`), Methode, Zeitpunkt und Konfidenz (`commerce.evidence`).
   - `commerce.growth_events` erfasst objektive Veränderungen zwischen Snapshots getrennt von der Punktevergabe.
5. **Gemeinsame Service-Schicht & Transactional Outbox:**
   - REST-API, Worker, Browser-Worker, Frontend und der spätere MCP-Server nutzen dieselben Services.
   - Externe Nebenwirkungen (z. B. HubSpot-Export) werden über `system.outbox_events` transaktional abgesichert.
   - `audit.audit_events` bildet einen append-only Audit Trail auf Anwendungsebene.

## 2. Vollständige Zielstruktur (A = Aktuell + C = Später)

```text
fulfillment-lead-intelligence/
├── .github/workflows/                   # [C] CI/CD (Lint, Pytest, Alembic-Check, Trivy/Bandit)
├── backend/
│   ├── alembic/
│   │   ├── sql/
│   │   │   └── 0001_create_domain_registry.sql
│   │   ├── versions/
│   │   │   ├── 0001_create_domain_registry.py
│   │   │   ├── 0002_create_web_entities.py          # [C]
│   │   │   ├── 0003_create_commerce_scoring.py      # [C]
│   │   │   ├── 0004_create_auth_sales_audit.py      # [C]
│   │   │   └── 0005_create_crm_exports.py           # [C]
│   │   └── env.py
│   ├── app/
│   │   ├── api/
│   │   │   ├── deps.py                  # [C]
│   │   │   ├── health.py
│   │   │   └── v1/                      # [C] authentication, domains, exclusions, discovery, leads, growth, exports, crm
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── logging.py
│   │   │   ├── security.py              # [C]
│   │   │   ├── rate_limit.py            # [C]
│   │   │   └── telemetry.py             # [C]
│   │   ├── db/
│   │   │   ├── base.py
│   │   │   ├── session.py
│   │   │   └── models/                  # [C] registry_models, commerce_models, scoring_models, sales_models, auth_models, system_models
│   │   ├── domain_registry/             # [C] normalizer, suffix_policy, hosted_platforms, repository, service
│   │   ├── discovery/                   # [C] base, registry, query_engine, scheduler, providers/
│   │   ├── analyzer/                    # [C] ssrf_guard, http_client, robots, crawl_policy, throttling, platform_detector, catalog/, company_extractor, logistics_extractor, browser, pipeline
│   │   ├── commerce/                    # [C] profile_service, snapshot_service, evidence_service
│   │   ├── scoring/                     # [C] rules_loader, engine, score_service
│   │   ├── growth/                      # [C] detector, service
│   │   ├── sales/                       # [C] lead_service, export_service
│   │   ├── crm/                         # [C] base, registry, schemas, hubspot, mock
│   │   ├── auth/                        # [C] service, permissions
│   │   ├── audit/                       # [C] service
│   │   ├── outbox/                      # [C] repository, service, processor
│   │   ├── jobs/                        # [C] queue, discovery_tasks, analysis_tasks, browser_tasks
│   │   ├── main.py
│   │   ├── worker.py                    # [C]
│   │   └── mcp_server.py                # [C]
│   ├── tests/
│   │   ├── conftest.py
│   │   ├── unit/
│   │   ├── integration/                 # [C]
│   │   ├── security/                    # [C]
│   │   └── fixtures/                    # [C]
│   ├── alembic.ini
│   ├── Dockerfile                       # Multi-Stage: base -> api (später worker, browser-worker)
│   └── pyproject.toml
├── frontend/                            # [C] Next.js / React + generierter OpenAPI-Client
├── rules/                               # [C] Versionierte YAML-Regeln (fingerprints/, scoring/)
├── deploy/                              # [C] staging/, production/, observability/, backup/
├── scripts/                             # [C] CLI-Helfer
├── docs/
│   └── architecture.md
├── .env.example
├── .gitignore
├── compose.yaml
└── README.md
```
