"""Proposed wire models. No persistence or token issuer is implemented here."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"\S")]
ID = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")]
Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}([a-f0-9]{24})?$")]
Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[a-f0-9]{64}$")]
Bytes = Annotated[int, Field(ge=0)]
Workload = Literal["inference", "lora", "qlora"]
Role = Literal["user", "agent", "worker"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Dataset(Contract):
    dataset_id: ID
    revision: Revision
    format: Literal["jsonl-text-v1"]
    checksum: Digest
    license: Text
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    split: Literal["train", "validation", "test"]


class TrainingRow(Contract):
    text: Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class ErrorDetail(Contract):
    field: str = Field(pattern=r"^(/.*)?$", description="JSON Pointer, never raw input")
    code: Text


class Error(Contract):
    code: Literal["INVALID_REQUEST", "UNAUTHENTICATED", "FORBIDDEN", "NOT_FOUND", "CONFLICT", "NOT_IMPLEMENTED"]
    message: Text
    request_id: str = Field(json_schema_extra={"format": "uuid"})
    details: list[ErrorDetail] = []


class User(Contract):
    user_id: ID


class HostCreate(Contract):
    name: Text


class Host(HostCreate):
    host_id: ID
    owner_id: ID
    connection: Literal["online", "offline", "never_connected"]
    latest_report_id: ID | None


class RunnerCreate(Contract):
    kind: Literal["agent", "worker"]
    name: Text


class Runner(Contract):
    runner_id: ID
    host_id: ID
    kind: Literal["agent", "worker"]
    state: Literal["pending", "active", "revoked", "offline"]


class RunnerRegistration(Contract):
    runner: Runner
    enrollment_secret: Text = Field(description="One-time secret, returned only to host owner; never log")
    expires_at: str = Field(json_schema_extra={"format": "date-time"})


class Enrollment(Contract):
    enrollment_secret: Text


class Credential(Contract):
    access_token: Text
    token_type: Literal["Bearer"]
    expires_at: str = Field(json_schema_extra={"format": "date-time"})


class Heartbeat(Contract):
    version: Text


class Ack(Contract):
    accepted: bool


class Empty(Contract):
    pass


class Diagnostic(Contract):
    diagnostic_id: ID
    host_id: ID
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
    report_id: ID | None


class ReportUpload(Contract):
    diagnostic_id: ID
    report: dict = Field(description="HW-01 report; validated with hardware.validate_hardware")


class Report(ReportUpload):
    host_id: ID
    received_at: str = Field(json_schema_extra={"format": "date-time"})


class ManualHardware(Contract):
    """Null means unknown, never zero or evidence that no GPU exists."""
    os: Literal["windows", "linux", "macos"] | None
    architecture: Literal["x86_64", "aarch64"] | None
    ram_total_bytes: Bytes | None
    gpu_name: Text | None
    provenance: Literal["user_report"]


class SnapshotCreate(Contract):
    manual: ManualHardware


class Snapshot(SnapshotCreate):
    snapshot_id: ID
    owner_id: ID
    executable: Literal[False]


class Model(Contract):
    model_id: ID
    revision: Revision
    format: Text
    quantization: Text | None
    size_bytes: Bytes
    license: Text
    gated: bool
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]


class RecommendationCreate(Contract):
    host_id: ID | None = None
    report_id: ID | None = None
    snapshot_id: ID | None = None
    workload: Workload
    priority: Literal["quality", "speed", "memory"]

    @model_validator(mode="after")
    def input_source(self):
        if self.snapshot_id is not None:
            if self.host_id is not None or self.report_id is not None:
                raise ValueError("snapshot and host report are mutually exclusive")
        elif self.host_id is None or self.report_id is None:
            raise ValueError("host_id and report_id or snapshot_id required")
        return self


class Configuration(Contract):
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    model_id: ID
    model_revision: Revision
    workload: Workload
    context_length: Annotated[int, Field(gt=0)]
    batch_size: Annotated[int, Field(gt=0)]
    quantization: Text | None


class Candidate(Contract):
    candidate_id: ID
    configuration: Configuration
    estimated_memory_bytes: Bytes | None
    confidence: Literal["high", "medium", "low", "unknown"]
    reasons: list[Text]
    execution_validation: Literal["PASSED", "FAILED", "NOT_TESTED"]


class Recommendation(Contract):
    recommendation_id: ID
    input: RecommendationCreate
    status: Literal["ready", "needs_information", "no_candidates"]
    missing_fields: list[Text]
    candidates: list[Candidate]


class PlanChange(Contract):
    kind: Literal["package", "image", "model", "configuration"]
    name: Text
    version: Text
    download_bytes: Bytes | None
    privilege: Literal["user", "administrator"]
    description: Text


class PlanCreate(Contract):
    host_id: ID
    recommendation_id: ID
    candidate_id: ID
    version: Annotated[int, Field(gt=0)]
    changes: Annotated[list[PlanChange], Field(min_length=1)]


class Plan(PlanCreate):
    plan_id: ID
    digest: Digest
    expires_at: str = Field(json_schema_extra={"format": "date-time"})


class ConsentCreate(Contract):
    plan_version: Annotated[int, Field(gt=0)]
    plan_digest: Digest


class Consent(ConsentCreate):
    consent_id: ID
    plan_id: ID
    owner_id: ID


class JobCreate(Contract):
    host_id: ID
    recommendation_id: ID
    candidate_id: ID
    plan_id: ID
    consent_id: ID
    configuration: Configuration
    dataset: Dataset | None = None

    @model_validator(mode="after")
    def training_input(self):
        if self.configuration.workload in {"lora", "qlora"} and self.dataset is None:
            raise ValueError("training requires immutable dataset metadata")
        if self.configuration.workload == "inference" and self.dataset is not None:
            raise ValueError("inference must not attach training data")
        return self


class Job(JobCreate):
    job_id: ID
    owner_id: ID
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
    cancel_requested: bool


class Lease(Contract):
    job: Job | None
    lease_id: ID | None
    expires_at: str | None = Field(json_schema_extra={"format": "date-time"})


class JobEvent(Contract):
    lease_id: ID
    sequence: Annotated[int, Field(gt=0)]
    status: Literal["running", "succeeded", "failed", "cancelled"]
    progress: Annotated[int, Field(ge=0, le=100)]
    message: Text | None


class JobRenewal(Contract):
    lease_id: ID
