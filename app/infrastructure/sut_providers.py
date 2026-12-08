import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from app.core.errors import SutServiceError
from app.core.models import SOURCE_SUT_SERVICE, RuleDefinition
from app.core.ports import SutRuleProviderPort
from app.core.rule_engine import RuleEngine

logger = logging.getLogger(__name__)

from pathlib import Path

SAMPLE_SUT_RULES_FILE = Path(__file__).resolve().parents[2] / "data" / "sample_sut_rules.json"
_MAX_RESPONSE_BYTES = 1024 * 1024
_RULE_FIELDS = (
    "rule_id", "description", "target", "field", "operator", "expected", "severity", "message",
)


def rule_from_sut_payload(payload: Any) -> RuleDefinition:
    """Convert one external SUT rule object into a core RuleDefinition.

    The source is always forced to ``sut_service``; a ``source`` sent by the remote service
    is ignored so it cannot masquerade as a local rule. Optional ``item_codes`` scopes the rule.
    """
    if not isinstance(payload, dict) or any(key not in payload for key in _RULE_FIELDS):
        raise SutServiceError("SUT service returned an invalid rule definition")
    item_codes = payload.get("item_codes")
    if item_codes is not None and (
        not isinstance(item_codes, list)
        or not item_codes
        or not all(isinstance(code, str) and code for code in item_codes)
    ):
        raise SutServiceError("SUT service returned an invalid rule scope")
    rule = RuleDefinition(
        **{key: payload[key] for key in _RULE_FIELDS},
        source=SOURCE_SUT_SERVICE,
        item_codes=tuple(item_codes) if item_codes is not None else None,
    )
    try:
        RuleEngine.validate_rule(rule)
    except ValueError:
        raise SutServiceError("SUT service returned an unsupported rule definition") from None
    return rule


def rules_from_sut_response(payload: Any) -> list[RuleDefinition]:
    """Accept either a JSON array of rules or ``{"rules": [...]}``."""
    items = payload.get("rules") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise SutServiceError("SUT service returned an unexpected response shape")
    return [rule_from_sut_payload(item) for item in items]


class HttpSutRuleProvider:
    """Fetches SUT rules from an HTTP(S) service (GET, JSON). Sends no prescription data."""

    def __init__(self, url: str, timeout: float = 5.0):
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("SUT_SERVICE_URL must be an http(s) URL")
        if timeout <= 0:
            raise ValueError("SUT_SERVICE_TIMEOUT must be positive")
        self._url = url
        self._timeout = timeout

    def get_sut_rules(self) -> list[RuleDefinition]:
        request = urllib.request.Request(self._url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                body = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(body) > _MAX_RESPONSE_BYTES:
                raise SutServiceError("SUT service response is too large")
            return rules_from_sut_response(json.loads(body.decode("utf-8")))
        except SutServiceError:
            raise
        except TimeoutError:
            logger.warning("SUT service request timed out")
            raise SutServiceError("SUT service request timed out") from None
        except (urllib.error.URLError, OSError) as exc:
            # Log only the error class: URLs/payloads may carry sensitive details.
            logger.warning("SUT service request failed: %s", type(exc).__name__)
            raise SutServiceError("SUT service is unreachable") from None
        except ValueError:  # JSON / UTF-8 decoding
            raise SutServiceError("SUT service returned malformed data") from None


class CachingSutRuleProvider:
    """Caches successful rule fetches for ``ttl_seconds`` (thread-safe).

    Failures are never cached and stale rules are never served after expiry, so an outage
    surfaces immediately and recovery is picked up on the next request.
    """

    def __init__(
        self,
        inner: SutRuleProviderPort,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ):
        if ttl_seconds <= 0:
            raise ValueError("SUT cache TTL must be positive")
        self._inner = inner
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._rules: list[RuleDefinition] | None = None
        self._expires_at = 0.0

    def get_sut_rules(self) -> list[RuleDefinition]:
        with self._lock:
            if self._rules is None or self._clock() >= self._expires_at:
                self._rules = list(self._inner.get_sut_rules())  # raises -> nothing cached
                self._expires_at = self._clock() + self._ttl
            return list(self._rules)


class MockSutRuleProvider:
    """SUT rules for development and tests, read from a service-format JSON file."""

    def __init__(self, path: str | Path = SAMPLE_SUT_RULES_FILE):
        self._path = Path(path)

    def get_sut_rules(self) -> list[RuleDefinition]:
        with self._path.open(encoding="utf-8") as file:
            return rules_from_sut_response(json.load(file))
