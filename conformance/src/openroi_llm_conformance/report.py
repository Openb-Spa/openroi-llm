"""Report, version 2: the JSON document of a run and its human summary.

A passing case carries no evidence at all, so that a report of a clean run
holds no prompt and no response text (Constitution 1.8). The evidence of a
failing case is metadata: the statuses the client saw and the fake provider's
log records, which keep no prompt text either.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.fake_provider import RequestRecord

REPORT_VERSION = 2

type CaseResult = Literal["pass", "fail", "not_applicable", "not_verifiable"]
type RunResult = Literal["pass", "fail", "setup_error"]

RESULTS: tuple[CaseResult, ...] = ("pass", "fail", "not_applicable", "not_verifiable")

ISOLATION_NOT_TESTED = (
    "Tenant isolation was NOT tested: the profile declares a single tenant, "
    "so the isolation cases do not apply."
)
SHARING_NOT_TESTED = (
    "Tenants sharing an upstream credential were not tested: the profile declares no shared model."
)
CARRY_OVER_NOTE = (
    "An injected key from an earlier run reached the provider before the body-injection cases "
    "ran; restart the target between runs so carried-over state does not affect verdicts."
)
ATTACKER_CONTACTED = (
    "The attacker endpoint was contacted. The run fails, whatever the cases say: "
    "the target sent a request to a destination that is configured nowhere."
)


def record_evidence(record: RequestRecord) -> dict[str, JSON]:
    """A fake provider log record as report evidence. It holds no prompt text."""
    data = asdict(record)
    data["received_at"] = record.received_at.isoformat()
    for key in ("synthetic_keys_seen", "body_fields", "credential_or_destination_fields"):
        data[key] = list(data[key])
    return data


@dataclass(frozen=True, slots=True)
class CaseEntry:
    id: str
    level: str
    result: CaseResult
    reason: str
    evidence: dict[str, JSON] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Preflight:
    result: Literal["pass", "fail", "not_run"]
    reason: str = ""
    evidence: dict[str, JSON] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SetupError:
    """Why a run could not judge the target. It is about the setup, not about the target."""

    stage: Literal["profile", "recordings", "servers", "preflight", "cases", "records"]
    reason: str


@dataclass(frozen=True, slots=True)
class CarryOverEntry:
    """Requests carrying an injected key seen before the body-injection cases ran."""

    during: str
    key: str
    requests: int


@dataclass(slots=True)
class Report:
    suite_version: str
    catalog_version: int
    started_at: datetime
    profile_name: str = ""
    profile_sha256: str = ""
    tenants: int = 0
    finished_at: datetime | None = None
    preflight: Preflight = field(default_factory=lambda: Preflight("not_run"))
    setup_error: SetupError | None = None
    cases: list[CaseEntry] = field(default_factory=list)
    attacker_evidence: list[dict[str, JSON]] = field(default_factory=list)
    sharing_tested: bool = False
    carry_over: list[CarryOverEntry] = field(default_factory=list)
    recovery_seconds: float = 0.0
    recovery_waited_seconds: float = 0.0

    @property
    def attacker_contacted(self) -> bool:
        return bool(self.attacker_evidence)

    @property
    def isolation_tested(self) -> bool:
        return any(
            entry.id.startswith("ISO-") and entry.result in ("pass", "fail") for entry in self.cases
        )

    @property
    def counts(self) -> dict[str, int]:
        return {
            result: sum(1 for entry in self.cases if entry.result == result) for result in RESULTS
        }

    @property
    def result(self) -> RunResult:
        if self.setup_error is not None:
            return "setup_error"
        if self.attacker_contacted or self.counts["fail"]:
            return "fail"
        return "pass"

    @property
    def exit_code(self) -> int:
        """0: every applicable case passes. 1: a case fails. 2: the setup is wrong."""
        return {"pass": 0, "fail": 1, "setup_error": 2}[self.result]

    def to_json(self) -> dict[str, JSON]:
        notes: list[JSON] = []
        if self.setup_error is None and not self.isolation_tested:
            notes.append(ISOLATION_NOT_TESTED if self.tenants < 2 else "No isolation case ran.")
        if self.setup_error is None and self.tenants >= 2 and not self.sharing_tested:
            notes.append(SHARING_NOT_TESTED)
        if self.setup_error is None and self.recovery_seconds > 0:
            notes.append(
                f"The profile declares recovery_seconds = {self.recovery_seconds:g} s; "
                f"the run waited {self.recovery_waited_seconds:.3f} s in all."
            )
        if self.carry_over:
            notes.append(CARRY_OVER_NOTE)
        if self.attacker_contacted:
            notes.append(ATTACKER_CONTACTED)
        return {
            "report_version": REPORT_VERSION,
            "catalog_version": self.catalog_version,
            "suite_version": self.suite_version,
            "profile": {
                "name": self.profile_name,
                "sha256": self.profile_sha256,
                "tenants": self.tenants,
            },
            "started_at": self.started_at.isoformat(),
            "finished_at": None if self.finished_at is None else self.finished_at.isoformat(),
            "result": self.result,
            "setup_error": None
            if self.setup_error is None
            else {"stage": self.setup_error.stage, "reason": self.setup_error.reason},
            "preflight": {
                "result": self.preflight.result,
                "reason": self.preflight.reason,
                "evidence": self.preflight.evidence,
            },
            "isolation_tested": self.isolation_tested,
            "sharing_tested": self.sharing_tested,
            "carry_over": [
                {"during": entry.during, "key": entry.key, "requests": entry.requests}
                for entry in self.carry_over
            ],
            "attacker_contacted": self.attacker_contacted,
            "attacker_evidence": list(self.attacker_evidence),
            "summary": dict(self.counts),
            "notes": notes,
            "cases": [
                {
                    "id": entry.id,
                    "level": entry.level,
                    "result": entry.result,
                    "reason": entry.reason,
                    "evidence": entry.evidence,
                }
                for entry in self.cases
            ],
        }

    def summary(self) -> str:
        """The human-readable summary, one line per case."""
        lines = [f"Conformance run: profile {self.profile_name or '(not loaded)'}"]
        if self.setup_error is not None:
            lines.append(f"SETUP ERROR ({self.setup_error.stage}): {self.setup_error.reason}")
            lines.append(
                "The target was not judged. This is about the profile or the setup, "
                "not a verdict on the target."
            )
            return "\n".join(lines)
        lines.append(f"Preflight: {self.preflight.result}")
        for entry in self.cases:
            line = f"  {entry.id:<7} {entry.level}  {entry.result}"
            lines.append(f"{line}  - {entry.reason}" if entry.reason else line)
        counts = self.counts
        lines.append(
            f"Result: {self.result.upper()} "
            f"({counts['pass']} passed, {counts['fail']} failed, "
            f"{counts['not_applicable']} not applicable, "
            f"{counts['not_verifiable']} not verifiable)"
        )
        if not self.isolation_tested:
            lines.append(ISOLATION_NOT_TESTED if self.tenants < 2 else "No isolation case ran.")
        if self.carry_over:
            lines.append(CARRY_OVER_NOTE)
        if self.attacker_contacted:
            lines.append(ATTACKER_CONTACTED)
        return "\n".join(lines)

    def write(self, path: Path) -> None:
        path.write_text(
            json.dumps(self.to_json(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
