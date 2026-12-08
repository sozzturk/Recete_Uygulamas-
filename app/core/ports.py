from typing import Protocol, Sequence

from app.core.models import Prescription, RuleDefinition


class RuleProviderPort(Protocol):
    def get_rules(self) -> Sequence[RuleDefinition]:
        """Return the active rule definitions."""
        ...


class SutRuleProviderPort(Protocol):
    def get_sut_rules(self) -> Sequence[RuleDefinition]:
        """Return SUT (Saglik Uygulama Tebligi) rules; raise SutServiceError on failure."""
        ...


class PrescriptionParserPort(Protocol):
    def parse(self, content: bytes) -> Sequence[Prescription]:
        """Parse raw file content into prescriptions; raise ValueError if malformed."""
        ...
