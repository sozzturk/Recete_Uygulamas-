class SutServiceError(Exception):
    """The SUT rule service is unreachable, timed out or returned an unusable response.

    Messages must never contain patient/prescription data or raw remote payloads.
    """


class StorageError(Exception):
    """Base class for persistence failures. Messages never contain prescription data or SQL details."""


class AuditStorageError(StorageError):
    """The audit history store is unavailable or rejected an operation.

    Messages must never contain prescription data or raw driver/SQL details.
    """


class RuleStorageError(StorageError):
    """The rule store is unavailable or rejected an operation.

    Audits fail closed on this error (HTTP 503): running them with a missing or stale rule set
    would let prescriptions pass unchecked.
    """
