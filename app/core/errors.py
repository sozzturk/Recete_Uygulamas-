class SutServiceError(Exception):
    """The SUT rule service is unreachable, timed out or returned an unusable response.

    Messages must never contain patient/prescription data or raw remote payloads.
    """


class AuditStorageError(Exception):
    """The audit history store is unavailable or rejected an operation.

    Messages must never contain prescription data or raw driver/SQL details.
    """
