"""Proposed wire models. No persistence or token issuer is implemented here."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_serializer, model_validator

Text = Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"\S")]
ID = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")]
Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}([a-f0-9]{24})?$")]
Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[a-f0-9]{64}$")]
Bytes = Annotated[int, Field(ge=0)]
JobSequence = Annotated[int, Field(gt=0, le=2**63 - 1)]
JOB_FAILURE_PATTERN = r"^[A-Z][A-Z0-9_]{0,63}$"
Workload = Literal["inference", "lora", "qlora"]
Role = Literal["user", "agent", "worker"]
RuntimeBackend = Literal["cpu", "metal", "cuda", "vulkan", "mlx"]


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


class DatasetRecord(Dataset):
    active: bool


class TrainingRow(Contract):
    text: Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class ErrorDetail(Contract):
    field: str = Field(pattern=r"^(/.*)?$", description="JSON Pointer, never raw input")
    code: Text


class Error(Contract):
    code: Literal["INVALID_REQUEST", "UNAUTHENTICATED", "FORBIDDEN", "NOT_FOUND", "CONFLICT", "NOT_IMPLEMENTED", "UNAVAILABLE"]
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
    error_code: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")] | None = None


class DiagnosticEvent(Contract):
    status: Literal["running", "failed"]
    error_code: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")] | None

    @model_validator(mode="after")
    def failure_reason(self):
        if (self.status == "failed") != (self.error_code is not None):
            raise ValueError("Only a failed diagnostic requires an error code")
        return self


class ReportUpload(Contract):
    diagnostic_id: ID
    report: dict = Field(description="HW-01 report; validated with hardware.validate_hardware")


class ReportReceipt(Contract):
    diagnostic_id: ID
    host_id: ID
    report_id: ID
    received_at: str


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


class SupportEvidence(Contract):
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    checked_at: str = Field(json_schema_extra={"format": "date-time"})
    workload: Workload
    verdict: Literal["supported", "conditional", "unsupported", "unknown"]
    explanation: Text


class Model(Contract):
    model_id: ID
    revision: Revision
    format: Text
    quantization: Text | None
    size_bytes: Annotated[Bytes, Field(le=9223372036854775807)]
    license: Text
    gated: bool
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    checksum: Digest
    access_conditions: Text | None
    support_evidence: list[SupportEvidence]


class ModelRecord(Model):
    active: bool


class RecommendationCreate(Contract):
    host_id: ID | None = None
    report_id: ID | None = None
    snapshot_id: ID | None = None
    workload: Workload
    priority: Literal["quality", "speed", "memory"]
    dataset: Dataset | None = None
    min_context_tokens: Annotated[int, Field(gt=0, le=2**31 - 1)] | None = None

    @model_validator(mode="after")
    def input_source(self):
        if self.workload == "inference" and self.dataset is not None:
            raise ValueError("inference must not attach training data")
        if self.snapshot_id is not None:
            if self.host_id is not None or self.report_id is not None:
                raise ValueError("snapshot and host report are mutually exclusive")
        elif self.host_id is None or self.report_id is None:
            raise ValueError("host_id and report_id or snapshot_id required")
        return self


class Configuration(Contract):
    schema_version: Literal["config-v1"]
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    backend_version: Text
    model_id: ID
    model_revision: Revision
    workload: Workload
    context_length: Annotated[int, Field(gt=0)]
    batch_size: Annotated[int, Field(gt=0)]
    quantization: Text | None


class CandidateRuntime(Contract):
    """The fixed runtime profile and report device this candidate was evaluated for."""
    profile_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,127}$")]
    backend: RuntimeBackend
    device_id: ID = Field(description='"cpu" or the HW-01 gpu_inventory device id the GPU runtime binds')


class CandidateSpeculative(Contract):
    """Speculative decoding the evidence measured faster for this candidate (MLX or llama.cpp)."""
    draft_model_id: ID
    num_draft_tokens: Annotated[int, Field(ge=1, le=8)]



class Candidate(Contract):
    candidate_id: ID
    configuration: Configuration
    estimated_memory_bytes: Bytes | None
    confidence: Literal["high", "medium", "low", "unknown"]
    reasons: list[Text]
    execution_validation: Literal["PASSED", "FAILED", "NOT_TESTED"]
    runtime: CandidateRuntime
    speculative: CandidateSpeculative | None = Field(
        default=None, description="Absent when the candidate runs without a draft model")

    @model_serializer(mode="wrap")
    def omit_absent_speculative(self, handler):
        value = handler(self)
        if self.speculative is None:
            value.pop("speculative", None)
        return value


class Recommendation(Contract):
    recommendation_id: ID
    input: RecommendationCreate
    status: Literal["ready", "needs_information", "no_candidates"]
    missing_fields: list[Text]
    candidates: list[Candidate]
    algorithm_revision: Revision
    catalog_revision: Revision

    @model_validator(mode="after")
    def training_snapshot(self):
        if self.status == "ready" and self.input.workload in {"lora", "qlora"} and self.input.dataset is None:
            raise ValueError("ready training recommendations require immutable dataset metadata")
        return self


class PlanChange(Contract):
    kind: Literal["package", "image", "model", "configuration"]
    name: Text
    version: Text
    download_bytes: Bytes | None = Field(description=(
        "Bytes this change downloads; a package change with a runtime counts the main archive plus every "
        "extra artifact (CUDA runtime, Python wheels)"))
    installed_bytes: Bytes | None = Field(default=None, description=(
        "Server package changes only: installed size of the main archive plus every extra artifact"))
    privilege: Literal["user", "administrator"]
    description: Text
    runtime: "LeaseRuntime | None" = None
    model: "LeaseModel | None" = None
    speculative: "LeaseSpeculative | None" = Field(
        default=None, description="Server plans only: the draft model and token count leased as Lease.speculative")


class ServerPlanCreate(Contract):
    host_id: ID
    recommendation_id: ID
    candidate_id: ID


class PlanCreate(Contract):
    host_id: ID
    recommendation_id: ID
    candidate_id: ID
    configuration: Configuration
    version: Annotated[int, Field(gt=0, le=2147483647)]
    changes: Annotated[list[PlanChange], Field(min_length=1)]


class Plan(PlanCreate):
    plan_id: ID
    digest: Digest
    expires_at: str = Field(json_schema_extra={"format": "date-time"})


class ConsentCreate(Contract):
    plan_version: Annotated[int, Field(gt=0, le=2147483647)]
    plan_digest: Digest


class Consent(ConsentCreate):
    consent_id: ID
    plan_id: ID
    owner_id: ID
    status: Literal["active", "revoked", "expired", "superseded"]
    expires_at: str = Field(json_schema_extra={"format": "date-time"})


class JobInput(Contract):
    prompt: Text = Field(description="Inference prompt for the assigned runner; never written to server logs")
    max_tokens: Annotated[int, Field(ge=1, le=1024)]


class JobCreate(Contract):
    host_id: ID
    recommendation_id: ID
    candidate_id: ID
    plan_id: ID
    consent_id: ID
    configuration: Configuration
    dataset: Dataset | None = None
    input: JobInput | None = Field(None, description="Required for inference, null for training workloads")

    @model_validator(mode="after")
    def training_input(self):
        if self.configuration.workload in {"lora", "qlora"} and self.dataset is None:
            raise ValueError("training requires immutable dataset metadata")
        if self.configuration.workload == "inference" and self.dataset is not None:
            raise ValueError("inference must not attach training data")
        if (self.configuration.workload == "inference") != (self.input is not None):
            raise ValueError("Only an inference job carries an inference input")
        return self


class Job(JobCreate):
    job_id: ID
    owner_id: ID
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
    cancel_requested: bool
    retry_of_job_id: ID | None


class RetryCreate(Contract):
    consent_id: ID = Field(description="Currently valid consent for the original immutable plan")


class LogEntry(Contract):
    log_id: ID
    sequence: Annotated[JobSequence, Field(description="Per-job log counter starting at 1, independent of event sequences")]
    recorded_at: str = Field(json_schema_extra={"format": "date-time"})
    level: Literal["info", "warning", "error"]
    message: Text = Field(description="Server-redacted text; never tokens, training rows or local paths")


class Artifact(Contract):
    artifact_id: ID
    kind: Literal["adapter", "output", "metrics"]
    checksum: Digest
    size_bytes: Annotated[Bytes, Field(le=2**63 - 1)]
    media_type: Annotated[str, StringConstraints(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9.+_-]{0,126}/[A-Za-z0-9][A-Za-z0-9.+_-]{0,126}$")]


class JobResult(Contract):
    job_id: ID
    status: Literal["succeeded", "failed", "cancelled", "timed_out"]
    execution_validation: Literal["PASSED", "FAILED", "NOT_TESTED"]
    failure_code: Text | None
    artifacts: list[Artifact]


class EvidenceBundle(Contract):
    schema_version: Literal["evidence-bundle-v1"]
    checksum: Digest
    manifest: dict


class ResultUpload(JobResult):
    status: Literal["succeeded", "failed", "cancelled"]
    failure_code: Annotated[str, StringConstraints(pattern=JOB_FAILURE_PATTERN)] | None
    lease_id: ID
    sequence: JobSequence


class LogUpload(Contract):
    lease_id: ID
    entries: Annotated[list[LogEntry], Field(min_length=1, max_length=100)]


Source = Annotated[str, StringConstraints(max_length=4096, pattern=r"^https://[^\s]+$")]


class LeaseAccelerator(Contract):
    """GPU binding of a runtime profile: llama.cpp gets `device` with all layers offloaded; MLX uses the
    default Metal device ("gpu")."""
    backend: Literal["metal", "cuda", "vulkan", "mlx"]
    vendors: Annotated[list[Literal["apple", "nvidia", "amd", "intel"]], Field(min_length=1, max_length=4)]
    execution_contexts: Annotated[list[Literal["native_host", "wsl", "vm", "container"]],
                                  Field(min_length=1, max_length=4)]
    min_driver_version: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,6}(\.[0-9]{1,6}){1,3}$")] | None
    device: Annotated[str, StringConstraints(pattern=r"^((MTL|CUDA|Vulkan)[0-9]{1,2}|gpu)$")]

    @model_validator(mode="after")
    def device_binding(self):
        if (self.backend == "mlx") != (self.device == "gpu"):
            raise ValueError("only the MLX accelerator uses the default device")
        return self


class LeaseExtraArtifact(Contract):
    """Extracted into the runtime directory (cuda_runtime archive) or installed offline into the runtime's
    Python (python_wheel)."""
    role: Literal["cuda_runtime", "python_wheel"]
    source: Source
    checksum: Digest
    download_bytes: Annotated[int, Field(ge=1, le=2**63 - 1)]
    installed_bytes: Annotated[int, Field(ge=1, le=2**63 - 1)]
    format: Literal["tar.gz", "wheel"]

    @model_validator(mode="after")
    def role_format(self):
        if (self.role == "python_wheel") != (self.format == "wheel"):
            raise ValueError("python wheels and only python wheels use the wheel format")
        return self


class LeaseRuntime(Contract):
    """Copied verbatim from the fixed runtime profile chosen for the candidate (CPU, GPU or MLX)."""
    profile_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,127}$")]
    name: Literal["llama.cpp", "mlx-lm"]
    version: Annotated[str, StringConstraints(pattern=r"^(b[0-9]{1,8}|[0-9]{1,6}(\.[0-9]{1,6}){1,3})$")] = Field(
        description="llama.cpp release tag (bNNNN) or the mlx-lm package version")
    backend: RuntimeBackend
    source: Source
    checksum: Digest
    download_bytes: Annotated[int, Field(ge=1, le=2**63 - 1)]
    installed_bytes: Annotated[int, Field(ge=1, le=2**63 - 1)]
    format: Literal["tar.gz"]
    entrypoint: Annotated[str, StringConstraints(
        max_length=4096, pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")] = Field(
        description="Relative POSIX path inside the extracted archive")
    source_revision: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
    license: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9.+-]{0,63}$")] = Field(
        description="SPDX license identifier")
    accelerator: LeaseAccelerator | None = Field(description="null for the CPU profile")
    extra_artifacts: Annotated[list[LeaseExtraArtifact], Field(max_length=64)]

    @model_validator(mode="after")
    def backend_binding(self):
        if (self.backend == "cpu") != (self.accelerator is None) or (
                self.accelerator is not None and self.accelerator.backend != self.backend):
            raise ValueError("runtime backend and accelerator disagree")
        mlx = self.name == "mlx-lm"
        if mlx != (self.backend == "mlx") or mlx != (self.version[0] != "b"):
            raise ValueError("mlx-lm runs only the MLX backend with a package version")
        roles = {extra.role for extra in self.extra_artifacts}
        if roles - ({"python_wheel"} if mlx else {"cuda_runtime"}) or (not mlx and len(self.extra_artifacts) > 4):
            raise ValueError("extra artifacts do not belong to this runtime")
        return self


class LeaseModelFile(Contract):
    """One file of an MLX model snapshot, copied from the pinned mlx-model-manifests contract."""
    path: Annotated[str, StringConstraints(
        max_length=1024, pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")] = Field(
        description="Relative POSIX path inside the model directory (no dot segments)")
    source: Source
    checksum: Digest
    size_bytes: Annotated[int, Field(ge=1, le=2**63 - 1)]


class LeaseModel(Contract):
    """The immutable catalog revision referenced by the job configuration.

    gguf: one file at `source`. mlx: `files` lists every snapshot file; `checksum` is the canonical
    manifest digest the agent recomputes. GGUF leases carry no `files` key.
    """
    model_id: ID
    revision: Revision
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    checksum: Digest
    size_bytes: Annotated[Bytes, Field(le=2**63 - 1)]
    format: Literal["gguf", "mlx"]
    license: Text
    gated: Literal[False]
    files: Annotated[list[LeaseModelFile], Field(min_length=1, max_length=64)] | None = Field(
        default=None, description="Required for format mlx; absent for gguf")

    @model_validator(mode="after")
    def files_binding(self):
        if (self.format == "mlx") != (self.files is not None):
            raise ValueError("only MLX models carry a file list")
        if self.files is not None and (
                sum(item.size_bytes for item in self.files) != self.size_bytes
                or len({item.path for item in self.files}) != len(self.files)):
            raise ValueError("MLX file list does not add up to the model")
        return self

    @model_serializer(mode="wrap")
    def omit_absent_files(self, handler):
        value = handler(self)
        if self.files is None:
            value.pop("files", None)
        return value


class LeaseSpeculative(Contract):
    """Speculative decoding grant: an MLX draft sharing the target's pinned tokenizer files, or a GGUF
    draft the pinned speculative-pairs table lists for the target's checksum (no `files`)."""
    draft_model: LeaseModel
    num_draft_tokens: Annotated[int, Field(ge=1, le=8)]


class Lease(Contract):
    job: Job | None
    lease_id: ID | None
    expires_at: str | None = Field(json_schema_extra={"format": "date-time"})
    runtime: LeaseRuntime | None
    model: LeaseModel | None
    speculative: LeaseSpeculative | None = Field(
        default=None, description="Absent without speculative decoding; renewals return the same value")

    @model_validator(mode="after")
    def complete_lease(self):
        present = [self.job is not None, self.lease_id is not None, self.expires_at is not None,
                   self.runtime is not None, self.model is not None]
        if any(present) and not all(present):
            raise ValueError("A lease must be entirely present or entirely absent")
        if self.speculative is not None and (
                self.model is None or self.runtime is None
                or self.speculative.draft_model.format != self.model.format
                or (self.model.format == "mlx") != (self.runtime.backend == "mlx")):
            raise ValueError("speculative decoding needs a draft in the target's format and runtime")
        return self

    @model_serializer(mode="wrap")
    def omit_absent_speculative(self, handler):
        value = handler(self)
        if self.speculative is None:
            value.pop("speculative", None)
        return value


class JobEvent(Contract):
    lease_id: ID
    sequence: JobSequence
    status: Literal["running"] = Field(description="Terminal status is submitted atomically via ResultUpload")
    progress: Annotated[int, Field(ge=0, le=100)]
    message: Text | None


class JobRenewal(Contract):
    lease_id: ID
