# E-Recete Audit Service

## Architecture

- Keep a layered architecture with dependencies flowing inward: `api -> application -> core`.
- `infrastructure` implements interfaces defined by `core`; `core` must not depend on outer layers.
- The `core` layer contains `Prescription`, `PrescriptionItem`, `AuditFinding`, `AuditReport`, `RuleDefinition`, `RuleEngine`, and the `RuleProviderPort` (`Protocol`). Do not import FastAPI, file readers, or external web services in `core`.
- The `application` layer contains `AuditPrescriptionUseCase` and `BatchAuditUseCase`. Use cases receive a rule provider through its port and execute `RuleEngine`.
- The `infrastructure` layer contains `JsonPrescriptionReader`, `CsvPrescriptionReader`, `JsonFileRuleProvider`, and `MockRuleProvider`. Keep adapters replaceable so external/Medula web-service adapters can be added later.
- The `api` layer contains FastAPI routers, Pydantic request/response schemas, and `/health`, `/v1/prescriptions/check`, and `/v1/prescriptions/batch-check` endpoints.

## Security and privacy

- Never write patient or prescription data to logs.
- Manage configuration using environment variables and a local `.env` file. Do not commit secrets; use `.env.example` for documentation.

## Tests

- Use `pytest` for unit tests covering `RuleEngine`, prescription readers, and API endpoints.
