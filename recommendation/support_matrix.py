"""REC-01 draft v0.1: evaluate evidence scoped to one matrix cell."""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class Task(StrEnum):
    INFERENCE = "inference"
    LORA = "lora"
    QLORA = "qlora"


class Support(StrEnum):
    SUPPORTED = "supported"
    CONDITIONAL = "conditional"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class Verification(StrEnum):
    NOT_TESTED = "NOT_TESTED"
    PASSED = "PASSED"
    FAILED = "FAILED"


class EvidenceKind(StrEnum):
    DOCUMENTATION = "documentation"
    CODE = "code"
    MEASUREMENT = "measurement"


@dataclass(frozen=True)
class Cell:
    task: Task
    runner: str
    os: str
    accelerator: str
    backend: str
    backend_version: str
    precision: str
    model: str
    revision: str | None
    license: str | None


@dataclass(frozen=True)
class Evidence:
    cell: Cell
    kind: EvidenceKind
    claim: Support
    reference: str
    collected: date
    expires: date

    def __post_init__(self):
        if not self.reference.strip() or self.expires < self.collected:
            raise ValueError("Evidence requires a reference and a valid date range")


@dataclass(frozen=True)
class Decision:
    support: Support
    verification: Verification
    recommendable: bool
    reason: str


def evaluate(cell: Cell, evidence: list[Evidence], *, as_of: date,
             placeholder: bool, verification: Verification = Verification.NOT_TESTED,
             verification_task: Task | None = None, run_artifact: str | None = None) -> Decision:
    """Expiration is inclusive. Estimates do not count as evidence."""
    verification = Verification(verification)
    if verification != Verification.NOT_TESTED and verification_task != cell.task:
        raise ValueError("Execution evidence must match the matrix cell task")
    if verification != Verification.NOT_TESTED and (placeholder or not (run_artifact or "").strip()):
        raise ValueError("A real execution result requires its run artifact")

    claims = {item.claim for item in evidence
              if item.cell == cell and item.collected <= as_of <= item.expires}
    dimensions = (cell.os, cell.runner, cell.accelerator, cell.backend, cell.backend_version,
                  cell.precision, cell.model, cell.revision, cell.license)
    if not all((value or "").strip() for value in dimensions):
        return Decision(Support.UNKNOWN, verification, False, "missing_metadata")
    if len(claims) != 1:
        reason = "conflicting_evidence" if claims else "no_current_evidence"
        return Decision(Support.UNKNOWN, verification, False, reason)

    support = claims.pop()
    eligible = support == Support.SUPPORTED and not placeholder and verification != Verification.FAILED
    return Decision(support, verification, eligible, "matching_evidence")
