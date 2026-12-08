class SutServiceError(Exception):
    """The SUT rule service is unreachable, timed out or returned an unusable response.

    Messages must never contain patient/prescription data or raw remote payloads.
    """
