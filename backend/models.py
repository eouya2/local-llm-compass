"""Proposed wire models. No persistence or token issuer is implemented here."""
import hashlib
import json
import re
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
MAX_MODEL_BYTES = 256 * 1024 ** 3
MAX_MODEL_FILES = 512


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Dataset(Contract):
    dataset_id: ID
    revision: Revision
    format: Literal["jsonl-text-v1", "jsonl-chat-v1"]
    checksum: Digest
    license: Text
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    split: Literal["train", "validation", "test"]


class DatasetRecord(Dataset):
    active: bool


class DatasetUpload(Contract):
    """The owner's own chat JSONL. The server validates every row as `jsonl-chat-v1`, holds out the last
    max(2, min(64, rows // 10)) rows for validation and pins the result as a private, immutable revision."""
    name: str = Field(description="Label, 1 to 64 characters after trimming (422 otherwise)")
    content: str = Field(description="UTF-8 JSONL, one {\"messages\":[...]} chat row per line, at least 8 rows")


class DatasetUploadRows(Contract):
    train: Annotated[int, Field(gt=0)]
    valid: Annotated[int, Field(ge=2, le=64)]
    test: Annotated[int, Field(ge=2, le=64)] = Field(description="test.jsonl holds the same rows as valid.jsonl")


class DatasetUploaded(Contract):
    dataset: DatasetRecord
    rows: DatasetUploadRows
    eval_items: Annotated[int, Field(gt=0, le=8)] = Field(
        description="Validation prompts answered before and after training; they carry no expected keywords")


class DatasetFile(Contract):
    path: Literal["train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"]
    checksum: Digest
    size_bytes: Annotated[int, Field(gt=0, le=2**63 - 1)]


class DatasetManifest(Contract):
    manifest_checksum: Digest
    manifest_size_bytes: Annotated[int, Field(gt=0, le=2**63 - 1)]
    files: Annotated[list[DatasetFile], Field(min_length=3, max_length=4)]

    @model_validator(mode="after")
    def complete_files(self):
        names = [item.path for item in self.files]
        if len(set(names)) != len(names) or not {"train.jsonl", "valid.jsonl", "eval_prompts.json"} <= set(names):
            raise ValueError("training manifest requires unique train, valid and evaluation files")
        return self


class TrainingRow(Contract):
    text: Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class ChatTrainingMessage(Contract):
    role: Literal["system", "user", "assistant"]
    content: Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class ChatTrainingRow(Contract):
    messages: Annotated[list[ChatTrainingMessage], Field(min_length=2)]

    @model_validator(mode="after")
    def conversation(self):
        roles = {message.role for message in self.messages}
        if not {"user", "assistant"} <= roles or self.messages[-1].role != "assistant":
            raise ValueError("chat training requires user and assistant messages ending in an assistant answer")
        return self


class ErrorDetail(Contract):
    field: str = Field(pattern=r"^(/.*)?$", description="JSON Pointer, never raw input")
    code: Text


class Error(Contract):
    code: Literal["INVALID_REQUEST", "UNAUTHENTICATED", "FORBIDDEN", "NOT_FOUND", "CONFLICT", "NOT_IMPLEMENTED",
                  "HF_UNAVAILABLE", "UNAVAILABLE"]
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


class RunnerHeartbeat(Runner):
    credential_expires_at: str = Field(json_schema_extra={"format": "date-time"})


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

class InstallExchange(Contract):
    install_code: Text


class InstallCommands(Contract):
    macos: Text
    linux: Text
    wsl: Text


class InstallCommand(InstallExchange):
    expires_at: str = Field(json_schema_extra={"format": "date-time"})
    commands: InstallCommands
    downloads: InstallCommands
    limitations: list[Text]


class InstallEnrollment(Enrollment):
    server_url: Text
    host_id: ID
    runner_id: ID
    heartbeat_interval: Annotated[int, Field(ge=1, le=20)]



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


Source = Annotated[str, StringConstraints(max_length=4096, pattern=r"^https://[^\s]+$")]
HFRepo = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")]


class LeaseModelFile(Contract):
    """One pinned snapshot file (MLX or unquantized safetensors), verified before loading."""
    path: Annotated[str, StringConstraints(
        max_length=1024, pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")] = Field(
        description="Relative POSIX path inside the model directory (no dot segments)")
    source: Source
    checksum: Digest
    size_bytes: Annotated[int, Field(ge=1, le=2**63 - 1)]


class VllmCardRequest(Contract):
    report_id: ID
    repo: HFRepo
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    context_length: Annotated[int, Field(ge=512, le=8192)]


class VllmCardPlan(VllmCardRequest):
    """Read-only preview for a local owner trial, not a runner job or installation grant."""
    host_id: ID
    device_id: ID
    driver_version: Text
    compute_capability: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]?\.[0-9]$")]
    vram_total_bytes: Bytes
    gpu_memory_utilization_percent: Annotated[int, Field(ge=1, le=80)]
    gpu_name: Text
    precision: Literal["float16", "bfloat16"]
    files: Annotated[list[LeaseModelFile], Field(min_length=4, max_length=69)]
    model_bytes: Bytes
    estimated_vram_bytes: Bytes
    available_vram_bytes: Bytes
    vram_budget_bytes: Bytes
    image: Annotated[str, StringConstraints(pattern=r"^vllm/vllm-openai@sha256:[0-9a-f]{64}$")]
    image_bytes: Bytes
    engine_version: Text


def validate_model_files(model):
    """Bind a sorted complete file set to its pinned tree, aggregate size and manifest digest."""
    files = [item.model_dump() for item in model.files]
    match = re.fullmatch(r"https://huggingface\.co/([A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*)"
                        r"/tree/([a-f0-9]{40}(?:[a-f0-9]{24})?)", model.source)
    if (match is None or match[2] != model.revision
            or [item["path"] for item in files] != sorted({item["path"] for item in files})
            or len({item["path"].casefold() for item in files}) != len(files)
            or sum(item["size_bytes"] for item in files) != model.size_bytes
            or any(item["source"] != f"https://huggingface.co/{match[1]}/resolve/{model.revision}/{item['path']}"
                   for item in files)):
        raise ValueError("model files must bind their pinned tree, sorted paths and aggregate size")
    entry = {"repo": match[1], "revision": model.revision,
             "files": [{key: item[key] for key in ("path", "checksum", "size_bytes")} for item in files]}
    checksum = "sha256:" + hashlib.sha256(
        json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if checksum != model.checksum:
        raise ValueError("model manifest checksum mismatch")
    if model.format == "gguf":
        parts = [re.fullmatch(r"(.+)-([0-9]{5})-of-([0-9]{5})\.gguf", item["path"]) for item in files]
        if (not all(parts) or len(files) < 2
                or any(part[1] != parts[0][1] or int(part[3]) != len(files)
                       or int(part[2]) != index for index, part in enumerate(parts, 1))):
            raise ValueError("GGUF manifest must contain one complete consistent split set")


class Architecture(Contract):
    """Read from the model's own files: GGUF header (general.architecture, <arch>.block_count,
    .attention.head_count_kv, .attention.key_length or embedding_length/head_count, .context_length) or
    MLX config.json. `parameters` counts the unquantized elements of the tensors stored in that file."""
    family: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")] = Field(
        description="GGUF general.architecture / MLX config model_type")
    parameters: Annotated[int, Field(ge=1, le=2**53)]
    layers: Annotated[int, Field(ge=1, le=100000)]
    kv_heads: Annotated[int, Field(ge=1, le=100000)]
    head_dim: Annotated[int, Field(ge=1, le=1048576)]
    context_length: Annotated[int, Field(ge=1, le=2**31 - 1)] = Field(description="Native context of the file")
    bits_per_weight: Annotated[float, Field(gt=0, le=64, allow_inf_nan=False)] = Field(
        description="size_bytes * 8 / parameters, 4 decimals")
    active_parameters: Annotated[int, Field(ge=1, le=2**53)] | None = Field(
        default=None, description="MoE only: parameters one token runs through (non-expert tensors + routed "
                                  "experts x experts_used / experts). Null for a dense model")
    attention_layers: Annotated[int, Field(ge=0, le=100000)] | None = None
    recurrent_state_bytes: Annotated[int, Field(ge=0)] | None = None
    cache_type: Literal["attention", "hybrid", "unknown"] = "attention"
    is_moe: bool = False
    tensor_types: Annotated[list[Annotated[int, Field(ge=0, le=43)]], Field(max_length=44)] = Field(
        default_factory=list, description="GGUF tensor types observed across all shards; empty for MLX")

    @model_validator(mode="after")
    def active_within_total(self):
        if self.active_parameters is not None and self.active_parameters >= self.parameters:
            raise ValueError("active_parameters must be below parameters")
        if self.attention_layers is not None and self.attention_layers > self.layers:
            raise ValueError("attention_layers must not exceed layers")
        if self.tensor_types != sorted(set(self.tensor_types)):
            raise ValueError("tensor_types must be sorted and unique")
        return self


class GenerationDefaults(Contract):
    """The model's own recommended sampling settings, source-linked.

    Qwen3's card prescribes different values for non-thinking mode than its generation_config.json
    (0.7/0.8/20/0 vs 0.6/0.95/20), so the card wins for that family; chat sessions disable thinking.
    """
    temperature: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    top_p: Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)]
    top_k: Annotated[int, Field(ge=0)] | None = None
    min_p: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None = None
    repetition_penalty: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    presence_penalty: Annotated[float, Field(ge=-2, le=2, allow_inf_nan=False)] | None = None
    max_new_tokens_hint: Annotated[int, Field(ge=1, le=32768)] | None = None
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]

    @model_serializer(mode="wrap")
    def omit_absent(self, handler):
        value = handler(self)
        for key in ("top_k", "min_p", "repetition_penalty", "presence_penalty", "max_new_tokens_hint"):
            if getattr(self, key) is None:
                value.pop(key, None)
        return value


class HFSource(Contract):
    repo: HFRepo
    url: Source
    downloads: Annotated[int, Field(ge=0)]
    likes: Annotated[int, Field(ge=0)]
    fetched_at: str = Field(json_schema_extra={"format": "date-time"})


class Model(Contract):
    model_id: ID
    revision: Revision
    format: Text
    quantization: Text | None
    size_bytes: Annotated[Bytes, Field(le=MAX_MODEL_BYTES)]
    license: Text
    gated: bool
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    checksum: Digest
    access_conditions: Text | None
    support_evidence: list[SupportEvidence]
    origin: Literal["curated", "discovered"] = Field(
        default="curated", description="discovered = imported from a Hugging Face model discovery")
    architecture: Architecture | None = None
    hf: HFSource | None = None
    files: Annotated[list[LeaseModelFile], Field(min_length=1, max_length=MAX_MODEL_FILES)] | None = Field(
        default=None, description="Pinned discovered snapshot or complete split GGUF manifest")
    generation_defaults: GenerationDefaults | None = Field(
        default=None, description="The model's own sampling recommendation (chat sessions use it)")

    @model_validator(mode="after")
    def discovered_binding(self):
        if self.origin == "discovered" and (self.hf is None or self.architecture is None):
            raise ValueError("a discovered model records its Hugging Face source and architecture")
        if self.files is not None:
            if self.format not in {"mlx", "gguf", "safetensors-snapshot"}:
                raise ValueError("unsupported manifest model format")
            validate_model_files(self)
        return self


class ModelRecord(Model):
    active: bool


class DiscoveryCreate(Contract):
    format: Literal["gguf", "mlx"]
    query: Annotated[str, StringConstraints(max_length=100, pattern=r"^[^\x00-\x1f\x7f]*$")] = ""
    limit: Annotated[int, Field(ge=1, le=30)] = 12
    report_id: ID | None = Field(default=None, description="The owner's capability report used for estimates")
    context_length: Annotated[int, Field(ge=512, le=131072)] = 8192


class DiscoveryEstimate(Contract):
    """C8 estimate for the report's first runtime of this format that has an estimator (not measured)."""
    context_length: Annotated[int, Field(ge=1)]
    memory_bytes: Annotated[int, Field(ge=0)]
    generation_tokens_per_second: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    quality_score: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None
    platform_id: Text
    backend: RuntimeBackend


class DiscoveredModel(Model):
    in_catalog: bool = Field(description="An active catalog revision has this checksum")
    estimate: DiscoveryEstimate | None


class DiscoveryExclusion(Contract):
    repo: HFRepo
    file: Annotated[str, StringConstraints(min_length=1, max_length=1024)] | None
    reason: Literal["license_not_allowed", "gated", "architecture_unsupported", "moe_not_estimated",
                    "split_gguf_unsupported", "no_allowed_quant", "no_chat_template", "too_large",
                    "metadata_unreadable"]


class Discovery(Contract):
    discovery_id: ID
    format: Literal["gguf", "mlx"]
    query: str
    publishers: list[Annotated[str, StringConstraints(min_length=1, max_length=96)]]
    found: list[DiscoveredModel]
    excluded: list[DiscoveryExclusion]
    status: Literal["completed", "partial"]
    errors: list[Annotated[str, StringConstraints(min_length=1, max_length=512)]] = Field(max_length=32)
    fetched_at: str = Field(json_schema_extra={"format": "date-time"})


class DiscoveryImport(Contract):
    model_ids: Annotated[list[ID], Field(min_length=1, max_length=30)]

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.model_ids)) != len(self.model_ids):
            raise ValueError("model ids must be unique")
        return self


class DiscoveryImported(Contract):
    imported: list[ID] = Field(description="Catalog model_id now holding each requested record, in order")


class RecommendationCreate(Contract):
    host_id: ID | None = None
    report_id: ID | None = None
    snapshot_id: ID | None = None
    workload: Workload
    priority: Literal["quality", "speed", "memory"]
    purpose: Literal["chat", "coding", "reasoning", "docs"] = "chat"
    live_search: bool = True
    card_repo: HFRepo | None = Field(default=None, description="Limit live discovery to a named model card instead of sampling popular repositories. This is a search hint, not evidence of artifact lineage.")
    dataset: Dataset | None = None
    min_context_tokens: Annotated[int, Field(gt=0, le=2**31 - 1)] | None = None

    @model_validator(mode="after")
    def input_source(self):
        if self.card_repo is not None and (not self.live_search or self.workload != "inference"):
            raise ValueError("card_repo requires live inference discovery")
        if self.workload == "inference" and self.dataset is not None:
            raise ValueError("inference must not attach training data")
        if self.snapshot_id is not None:
            if self.host_id is not None or self.report_id is not None:
                raise ValueError("snapshot and host report are mutually exclusive")
        elif self.host_id is None or self.report_id is None:
            raise ValueError("host_id and report_id or snapshot_id required")
        return self


class HistoricalRecommendationInput(RecommendationCreate):
    """Read immutable snapshots without treating retired purposes as new creation inputs."""
    purpose: Literal["chat_ko", "chat", "coding", "reasoning", "docs"] = "chat_ko"


class WorkloadSupport(Contract):
    available: bool
    reason: Text | None
    detail: Text
    candidate_count: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def availability_matches_candidates(self):
        if self.available != (self.candidate_count > 0) or self.available != (self.reason is None):
            raise ValueError("available workloads require selected candidates and no exclusion reason")
        return self


class TrainingAvailability(Contract):
    lora: WorkloadSupport
    qlora: WorkloadSupport


class LocalAgentAvailability(Contract):
    connected: bool
    model_chat: bool
    local_tools: Literal[False] = False
    detail: Text


class WorkloadAvailability(Contract):
    host_id: ID
    report_id: ID
    dataset: Dataset | None
    training: TrainingAvailability
    local_agent: LocalAgentAvailability


class GuideChapter(Contract):
    chapter_id: ID
    title: Text
    markdown: str


class Guidebook(Contract):
    schema_version: Literal["guidebook-v1"]
    title: Text
    chapters: Annotated[list[GuideChapter], Field(min_length=1)]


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
    training: "TrainingSettings | None" = Field(
        default=None, description="Required on lora/qlora workloads: the measured run plan (REC-03/04)")

    @model_validator(mode="after")
    def workload_training_binding(self):
        if (self.workload in ("lora", "qlora")) != (self.training is not None):
            raise ValueError("training settings must match the workload")
        return self

    @model_serializer(mode="wrap")
    def omit_absent_training(self, handler):
        # An inference configuration never grows a "training": null key: stored candidates,
        # plans and the guard_plan_binding trigger compare configurations byte-for-byte.
        value = handler(self)
        if self.training is None:
            value.pop("training", None)
        return value


class TrainingSettings(Contract):
    dataset_revision: Revision
    lora_rank: Annotated[int, Field(gt=0, le=256)]
    iters: Annotated[int, Field(gt=0, le=10000)]
    max_seq_length: Annotated[int, Field(gt=0, le=32768)]
    num_layers: Annotated[int, Field(gt=0, le=256)]


class CandidateRuntime(Contract):
    """The fixed runtime profile and report device this candidate was evaluated for."""
    profile_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,127}$")]
    backend: RuntimeBackend
    device_id: ID = Field(description='"cpu" or the HW-01 gpu_inventory device id the GPU runtime binds')


class CandidateSpeculative(Contract):
    """Speculative decoding the evidence measured faster for this candidate (MLX or llama.cpp)."""
    draft_model_id: ID
    num_draft_tokens: Annotated[int, Field(ge=1, le=8)]


class ObservedPerformance(Contract):
    """Read-time measurement on this host: never stored in the snapshot, digests or ranking."""
    generation_tokens_per_second: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    prompt_tokens_per_second: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    job_id: ID
    measured_at: str = Field(json_schema_extra={"format": "date-time"})


class CandidateEvidence(Contract):
    """Where each ranked value of this candidate comes from (C8): an HW-05 measurement of this model on
    this platform/runtime, or an estimate (memory: context extrapolation, another machine class's value or
    a fitted estimator, a model nobody measured here, e.g. from Hugging Face)."""
    memory: Literal["measured", "estimated"]
    memory_basis: Literal["measured", "extrapolated", "borrowed", "fitted"] | None = Field(
        default=None, description="Memory provenance: measured at this context on this machine class, "
        "extrapolated from a smaller measured context, borrowed from another machine class or, for a "
        "training candidate on an owner-uploaded dataset, from the same recipe's run on the bundled sample "
        "dataset (memory and time were not measured on the uploaded file), or fitted; "
        "null on recommendations stored before it was recorded")
    speed: Literal["measured", "estimated"] | None = Field(
        description="Generation tok/s used for speed ranking; null when the option carries none")
    quality: Literal["measured", "estimated"] | None = Field(
        description="Eval-set accuracy used for quality ranking; null when the option carries none")


class PerformanceMetric(Contract):
    benchmark: Text
    value: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    source: Literal["measured", "leaderboard", "model_card"]
    url: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    comparison_group: Text


class PurposeScore(Contract):
    value: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
    source: Literal["measured", "leaderboard", "model_card"]
    comparison_group: Text
    benchmarks: list[Text]
    coverage: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] = 0.0


class RecommendationExclusion(Contract):
    model_id: ID | None = None
    repo: HFRepo | None = None
    reason: Text
    backend: RuntimeBackend | None = None
    detail: Text | None = None


class LiveSearchStatus(Contract):
    status: Literal["completed", "partial", "disabled", "unavailable"] = "disabled"
    formats: list[Literal["mlx", "gguf"]] = Field(default_factory=list)
    fetched_at: str | None = None
    message: str | None = None
    searched: Annotated[int, Field(ge=0)] = 0
    inspected: Annotated[int, Field(ge=0)] = 0
    accepted: Annotated[int, Field(ge=0)] = 0
    failed: Annotated[int, Field(ge=0)] = 0
    cached: Annotated[int, Field(ge=0)] = 0
    truncated: bool = False


class CandidateModelInfo(Contract):
    name: Text
    repo: HFRepo | None = None
    artifact_source: str | None = Field(default=None, description="Registered source URL of the exact artifact, including curated files and snapshots")
    parameters: Annotated[int, Field(ge=1, le=2**53)] | None = None
    active_parameters: Annotated[int, Field(ge=1, le=2**53)] | None = None
    size_bytes: Annotated[Bytes, Field(le=MAX_MODEL_BYTES)]
    quantization: Text | None = None


class Candidate(Contract):
    candidate_id: ID
    configuration: Configuration
    estimated_memory_bytes: Bytes | None
    confidence: Literal["high", "medium", "low", "unknown"]
    reasons: list[Text]
    execution_validation: Literal["PASSED", "FAILED", "NOT_TESTED"]
    runtime: CandidateRuntime
    source: Literal["curated", "live"] = "curated"
    model_info: CandidateModelInfo | None = None
    metrics: list[PerformanceMetric] = Field(default_factory=list)
    purpose_score: PurposeScore | None = None
    speculative: CandidateSpeculative | None = Field(
        default=None, description="Absent when the candidate runs without a draft model")
    observed_performance: ObservedPerformance | None = Field(
        default=None, description="Latest measured run of this model revision, runtime backend and context on "
                                  "the recommendation's host (from its job logs); null when none")
    generation_defaults: GenerationDefaults | None = Field(
        default=None, description="The model's own sampling recommendation, for chat sessions")
    evidence: CandidateEvidence | None = Field(
        default=None, description="Measured or estimated memory/speed/quality; null only on recommendations "
                                  "stored before estimates existed")

    @model_serializer(mode="wrap")
    def omit_absent_speculative(self, handler):
        value = handler(self)
        if self.speculative is None:
            value.pop("speculative", None)
        if self.generation_defaults is None:
            value.pop("generation_defaults", None)
        return value


class Recommendation(Contract):
    recommendation_id: ID
    input: HistoricalRecommendationInput
    status: Literal["ready", "needs_information", "no_candidates"]
    missing_fields: list[Text]
    candidates: list[Candidate]
    algorithm_revision: Revision
    catalog_revision: Revision
    notices: list[Text] = Field(default_factory=list)
    exclusions: list[RecommendationExclusion] = Field(default_factory=list)
    live_search: LiveSearchStatus = Field(default_factory=LiveSearchStatus)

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
    speculative: Literal["default", "off", "probe"] = Field(
        "default", description=(
            "Inference tuning on this host. default: the draft the recommendation granted, if any. "
            "off: plan without it. probe: also grant the smallest paired draft that fits the memory budget "
            "to a candidate the evidence left without one (409 when none does)"))
    draft_tokens: Annotated[int, Field(ge=1, le=8)] | None = Field(
        None, description=(
            "Draft tokens per verification step for the planned draft instead of the granted or probe default "
            "(409 when the plan has no draft)"))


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
    prompt: Text = Field(description="Inference prompt (chat: the first user message); never written to server logs")
    max_tokens: Annotated[int, Field(ge=1, le=1024)] = Field(1024, description="Generation cap (chat: per-reply default)")
    mode: Literal["single", "chat"] = Field(
        "single", description="chat keeps the model loaded for follow-up messages; absent on the wire means single")
    idle_timeout_seconds: Annotated[int, Field(ge=60, le=3600)] = Field(
        600, description="Chat only: the runner ends the session after this long without a new message")
    adapter_job_id: ID | None = Field(
        None, description="Chat on MLX only: the owner's finished MLX LoRA/QLoRA job on this host and model "
                          "snapshot whose stored adapter the runner loads; absent on the wire without one")

    @model_serializer(mode="wrap")
    def omit_single_mode_fields(self, handler):
        # Single-mode inputs keep their original {prompt, max_tokens} shape for existing runners.
        value = handler(self)
        if self.mode == "single":
            value.pop("mode", None)
            value.pop("idle_timeout_seconds", None)
        if self.adapter_job_id is None:
            value.pop("adapter_job_id", None)
        return value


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
        if self.input is not None and self.input.mode == "chat":
            if self.configuration.context_length < 4:
                raise ValueError("Chat needs at least four context tokens")
            self.input.max_tokens = min(self.input.max_tokens, self.configuration.context_length // 4)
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


ArtifactFileName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]


class ResultArtifact(Artifact):
    """A result artifact as the owner sees it: adapters are stored server-side and downloadable."""
    file_name: ArtifactFileName | None = Field(
        description="Uploaded file name (adapters); null for metadata-only kinds (output, metrics)")
    stored: bool = Field(description="true: GET /jobs/{job_id}/artifacts/{artifact_id} serves the verified bytes")


class StoredArtifact(Contract):
    """Runner upload receipt: the server streamed, hashed and stored exactly these bytes."""
    artifact_id: ID
    job_id: ID
    file_name: ArtifactFileName
    checksum: Digest
    size_bytes: Annotated[Bytes, Field(le=2**63 - 1)]
    media_type: Literal["application/octet-stream"]
    uploaded_at: str = Field(json_schema_extra={"format": "date-time"})


class JobResult(Contract):
    job_id: ID
    status: Literal["succeeded", "failed", "cancelled", "timed_out"]
    execution_validation: Literal["PASSED", "FAILED", "NOT_TESTED"]
    failure_code: Text | None
    artifacts: list[ResultArtifact]
    training_metrics: "TrainingMetrics | None" = None

    @model_serializer(mode="wrap")
    def omit_absent_training_metrics(self, handler):
        value = handler(self)
        if self.training_metrics is None:
            value.pop("training_metrics", None)
        return value


class TrainingEvalResult(Contract):
    prompt: Annotated[str, StringConstraints(min_length=1, max_length=8000)]
    expected_keywords: Annotated[list[Text], Field(max_length=64, description=(
        "Empty for a validation prompt of an owner-uploaded dataset, which has no keyword check"))]
    before: Annotated[str, StringConstraints(max_length=32000)]
    after: Annotated[str, StringConstraints(max_length=32000)]


class TrainingMetricsSummary(Contract):
    """Shareable training measurements; per-example content belongs only in the job result."""
    workload: Literal["lora", "qlora"]
    iters: Annotated[int, Field(gt=0, le=10000)]
    lora_rank: Annotated[int, Field(gt=0, le=256)]
    num_layers: Annotated[int, Field(gt=0, le=256)]
    batch_size: Annotated[int, Field(gt=0, le=512)]
    max_seq_length: Annotated[int, Field(gt=0, le=32768)]
    seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    seconds_per_iter: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    peak_memory_bytes: Annotated[int, Field(ge=0, le=2**63 - 1, description=(
        "Peak MLX allocation or CUDA PyTorch allocator reservation, not full-device VRAM usage"))]
    peak_rss_bytes: Annotated[int, Field(ge=0, le=2**63 - 1)]
    validation_loss_before: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    validation_loss_after: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    keyword_hits_before: Annotated[int, Field(ge=0, description="Counted over prompts that have expected keywords")]
    keyword_hits_after: Annotated[int, Field(ge=0, description="Counted over prompts that have expected keywords")]
    eval_items: Annotated[int, Field(gt=0, le=1000)]
    adapter_bytes: Annotated[int, Field(gt=0, le=2**63 - 1)]
    evaluation_scope: Literal["training_facts_memorization", "validation_prompt_responses"] = Field(description=(
        "validation_prompt_responses: no prompt has expected keywords, so only the before/after answers and "
        "validation loss compare (owner-uploaded dataset)"))


class TrainingMetrics(TrainingMetricsSummary):
    eval_results: Annotated[list[TrainingEvalResult], Field(min_length=1, max_length=1000)]

    @model_validator(mode="after")
    def evaluation_counts(self):
        keyed = sum(bool(item.expected_keywords) for item in self.eval_results)
        if (len(self.eval_results) != self.eval_items or max(self.keyword_hits_before, self.keyword_hits_after) > keyed
                or (self.evaluation_scope == "validation_prompt_responses") != (keyed == 0)):
            raise ValueError("training evaluation counts do not match the prompt results")
        return self


class EvidenceJob(Contract):
    id: ID
    status: Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
    workload: Workload
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    backend_version: Text
    quantization: Text | None
    context_length: Annotated[int, Field(gt=0)]
    batch_size: Annotated[int, Field(gt=0)]


class EvidenceModel(Contract):
    id: ID
    revision: Revision
    checksum: Digest
    format: Literal["gguf", "mlx", "safetensors-snapshot"]
    license: Text | None = Field(description="Known SPDX-style id; null when not on the export allowlist")


class EvidenceRuntime(Contract):
    """The exact runtime profile the lease granted (copied from the stored lease)."""
    profile_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,127}$")]
    name: Literal["llama.cpp", "mlx-lm", "pytorch"]
    version: Text
    backend: RuntimeBackend
    checksum: Digest
    source_revision: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
    license: Text | None


class EvidenceDataset(Contract):
    id: ID
    revision: Revision
    format: Literal["jsonl-text-v1", "jsonl-chat-v1"]
    checksum: Digest
    license: Text | None
    manifest_checksum: Digest | None = Field(description="Pinned dataset manifest bytes; null before admission pinned one")


class EvidencePerformance(Contract):
    """The job's own `Performance:` log line (runtime counters), never an estimate."""
    backend: RuntimeBackend
    generation_tokens_per_second: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    prompt_tokens_per_second: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None


class EvidenceArtifact(Contract):
    kind: Literal["adapter", "output", "metrics"]
    file_name: ArtifactFileName | None
    checksum: Digest
    size_bytes: Annotated[Bytes, Field(le=2**63 - 1)]
    stored: bool


class EvidenceCli(Contract):
    command: Literal["python tools/demo_flow.py"]
    args: Annotated[list[Text], Field(max_length=64)]
    placeholders: dict[str, Text] = Field(description="Values the re-runner supplies, e.g. <HOST_ID>")


class EvidenceApiStep(Contract):
    method: Literal["GET", "POST", "PUT"]
    path: Annotated[str, StringConstraints(pattern=r"^/api/v1/[A-Za-z0-9_{}/.-]+$")]
    purpose: Text


class EvidenceReproduce(Contract):
    """How to re-run the same pinned job; no secrets, prompts, training rows or local paths."""
    cli: EvidenceCli
    api_steps: Annotated[list[EvidenceApiStep], Field(min_length=1, max_length=16)]
    compare: Annotated[list[Text], Field(min_length=1, max_length=16)] = Field(
        description="Manifest fields a re-run must match to count as the same configuration")
    notes: Annotated[list[Text], Field(max_length=16)]


class EvidenceManifest(Contract):
    job: EvidenceJob
    service_version: Text
    verify_command: Literal["python -m evidence_bundle bundle.json"]
    observation: dict
    recommendation: dict
    estimate: dict
    support_evidence: list[dict]
    model: EvidenceModel
    runtime: EvidenceRuntime | None = Field(description="null until a runner claimed the job")
    training: TrainingSettings | None
    dataset: EvidenceDataset | None
    training_metrics: TrainingMetricsSummary | None
    performance: EvidencePerformance | None
    consent: dict
    events: list[dict]
    execution: dict
    artifacts: list[EvidenceArtifact]
    artifacts_absent_reason: Literal["none_recorded", "result_pending"] | None
    reproduce: EvidenceReproduce


class EvidenceBundle(Contract):
    schema_version: Literal["evidence-bundle-v3"]
    checksum: Digest
    manifest: EvidenceManifest


class ResultUpload(JobResult):
    status: Literal["succeeded", "failed", "cancelled"]
    failure_code: Annotated[str, StringConstraints(pattern=JOB_FAILURE_PATTERN)] | None
    artifacts: Annotated[list[Artifact], Field(max_length=64)]
    lease_id: ID
    sequence: JobSequence


class LogUpload(Contract):
    lease_id: ID
    entries: Annotated[list[LogEntry], Field(min_length=1, max_length=100)]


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


# Fixed PyTorch CUDA training profiles and the execution contexts each one admits.
CUDA_TRAINING_PROFILE_CONTEXTS = {
    "pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64": ["native_host", "wsl"],
    "pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64": ["native_host"],
}


class LeaseRuntime(Contract):
    """Copied verbatim from the fixed runtime profile chosen for the candidate (CPU, GPU or MLX)."""
    profile_id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,127}$")]
    name: Literal["llama.cpp", "mlx-lm", "pytorch"]
    version: Annotated[str, StringConstraints(pattern=r"^(b[0-9]{1,8}|[0-9]{1,6}(\.[0-9]{1,6}){1,3}(\+cu[0-9]{3})?)$")] = Field(
        description="llama.cpp release tag or pinned Python framework package version")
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
        python = self.name in {"mlx-lm", "pytorch"}
        if self.name == "pytorch":
            if (self.profile_id not in CUDA_TRAINING_PROFILE_CONTEXTS
                    or self.backend != "cuda" or self.version != "2.9.1+cu130"
                    or self.accelerator.device != "CUDA0"
                    or self.accelerator.vendors != ["nvidia"]
                    or self.accelerator.execution_contexts != CUDA_TRAINING_PROFILE_CONTEXTS[self.profile_id]
                    or self.accelerator.min_driver_version != "580.65.06"
                    or self.entrypoint != "python/bin/python3.13" or not self.extra_artifacts):
                raise ValueError("pytorch requires the fixed CUDA training v1 profile")
        elif (self.name == "mlx-lm") != (self.backend == "mlx") or python != (self.version[0] != "b"):
            raise ValueError("runtime name, backend and version disagree")
        roles = {extra.role for extra in self.extra_artifacts}
        if roles - ({"python_wheel"} if python else {"cuda_runtime"}) or (not python and len(self.extra_artifacts) > 4):
            raise ValueError("extra artifacts do not belong to this runtime")
        return self


class LeaseModel(Contract):
    """The immutable catalog revision referenced by the job configuration.

    Single GGUF: file source/checksum. Split GGUF and snapshots: a pinned tree source and
    complete ``files`` bound to the canonical manifest digest.
    """
    model_id: ID
    revision: Revision
    source: Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]
    checksum: Digest
    size_bytes: Annotated[Bytes, Field(le=MAX_MODEL_BYTES)]
    format: Literal["gguf", "mlx", "safetensors-snapshot"]
    license: Text
    gated: Literal[False]
    files: Annotated[list[LeaseModelFile], Field(min_length=1, max_length=MAX_MODEL_FILES)] | None = Field(
        default=None, description="Required for snapshots and split GGUF; absent for single GGUF")
    generation_defaults: GenerationDefaults | None = Field(
        default=None, description="The model's own sampling recommendation; chat sessions use it when present")

    @model_validator(mode="after")
    def files_binding(self):
        if self.format != "gguf" and self.files is None:
            raise ValueError("snapshot models require a file list")
        if self.files is not None:
            validate_model_files(self)
        return self

    @model_serializer(mode="wrap")
    def omit_absent_files(self, handler):
        value = handler(self)
        if self.files is None:
            value.pop("files", None)
        if self.generation_defaults is None:
            value.pop("generation_defaults", None)
        return value


class LeaseSpeculative(Contract):
    """Speculative decoding grant: an MLX draft sharing the target's pinned tokenizer files, or a GGUF
    draft the pinned speculative-pairs table lists for the target's checksum (no `files`)."""
    draft_model: LeaseModel
    num_draft_tokens: Annotated[int, Field(ge=1, le=8)]


ADAPTER_FILES = ("adapter_config.json", "adapters.safetensors")


class LeaseAdapterFile(Contract):
    name: Literal["adapter_config.json", "adapters.safetensors"]
    checksum: Digest
    size_bytes: Annotated[int, Field(gt=0, le=512 * 2**20)]


class LeaseAdapter(Contract):
    """The stored MLX adapter of the training job a chat input names, pinned byte for byte."""
    job_id: ID = Field(description="The training job; equals the chat job's input.adapter_job_id")
    files: Annotated[list[LeaseAdapterFile], Field(min_length=2, max_length=2)]

    @model_validator(mode="after")
    def both_files(self):
        if tuple(item.name for item in self.files) != ADAPTER_FILES:
            raise ValueError("an adapter grant pins adapter_config.json and adapters.safetensors, in that order")
        return self


class Lease(Contract):
    job: Job | None
    lease_id: ID | None
    expires_at: str | None = Field(json_schema_extra={"format": "date-time"})
    runtime: LeaseRuntime | None
    model: LeaseModel | None
    speculative: LeaseSpeculative | None = Field(
        default=None, description="Absent without speculative decoding; renewals return the same value")
    dataset_manifest: DatasetManifest | None = Field(
        default=None, description="Required only for training; exact integrity metadata pinned at job creation")
    adapter: LeaseAdapter | None = Field(
        default=None, description="Only for an MLX chat job whose input names adapter_job_id; fetched through "
                                  "GET /jobs/{job_id}/adapter/files/{name}; renewals return the same value")

    @model_validator(mode="after")
    def complete_lease(self):
        present = [self.job is not None, self.lease_id is not None, self.expires_at is not None,
                   self.runtime is not None, self.model is not None]
        if any(present) and not all(present):
            raise ValueError("A lease must be entirely present or entirely absent")
        training = self.job is not None and self.job.configuration.workload != "inference"
        if training != (self.dataset_manifest is not None):
            raise ValueError("only training leases require a pinned dataset manifest")
        if training and (self.runtime.name not in {"mlx-lm", "pytorch"} or self.speculative is not None):
            raise ValueError("training requires a fixed Python training runtime without speculative decoding")
        if self.job is not None and self.runtime.name == "pytorch":
            config = self.job.configuration
            if (not training or config.backend != "pytorch" or config.backend_version != self.runtime.version
                    or self.model.format != "safetensors-snapshot"
                    or (config.model_id, config.model_revision) != (self.model.model_id, self.model.revision)
                    or config.quantization != ("bf16" if config.workload == "lora" else "nf4")
                    or config.model_id != "qwen3-0-6b-cuda-training" or config.batch_size != 2
                    or config.context_length != 512 or config.training.max_seq_length != 512
                    or config.training.lora_rank != 8 or config.training.num_layers != 8
                    or config.training.iters != 120):
                raise ValueError("CUDA training lease must use the immutable profile v1 recipe and native snapshot")
        if training:
            train = next(item for item in self.dataset_manifest.files if item.path == "train.jsonl")
            if train.checksum != self.job.dataset.checksum:
                raise ValueError("training file checksum must bind the job dataset")
        if self.speculative is not None and (
                self.model is None or self.runtime is None
                or self.speculative.draft_model.format != self.model.format
                or (self.model.format == "mlx") != (self.runtime.backend == "mlx")):
            raise ValueError("speculative decoding needs a draft in the target's format and runtime")
        named = self.job.input.adapter_job_id if self.job is not None and self.job.input is not None else None
        if (self.adapter.job_id if self.adapter is not None else None) != named:
            raise ValueError("a lease grants exactly the adapter its job input names")
        if self.adapter is not None and (self.runtime.backend != "mlx" or self.job.input.mode != "chat"):
            raise ValueError("only an MLX chat lease grants an adapter")
        return self

    @model_serializer(mode="wrap")
    def omit_absent_speculative(self, handler):
        value = handler(self)
        if self.speculative is None:
            value.pop("speculative", None)
        if self.dataset_manifest is None:
            value.pop("dataset_manifest", None)
        if self.adapter is None:
            value.pop("adapter", None)
        return value


class JobEvent(Contract):
    lease_id: ID
    sequence: JobSequence
    status: Literal["running"] = Field(description="Terminal status is submitted atomically via ResultUpload")
    progress: Annotated[int, Field(ge=0, le=100)]
    message: Text | None


class JobRenewal(Contract):
    lease_id: ID


class StopConfirmationCreate(Contract):
    lease_id: ID = Field(description="The released or expired lease this runner held when it stopped the run")


class StopConfirmation(Contract):
    job_id: ID
    status: Literal["succeeded", "failed", "cancelled", "timed_out"]
    stopped_at: str = Field(json_schema_extra={"format": "date-time"},
                            description="Server time the stop was recorded; retry requires it")


# Chat content is owner data: never written to logs, events or audit text.
ChatText = Annotated[str, StringConstraints(min_length=1, max_length=8000, pattern=r"^\s*[^\s\x00][^\x00]*$")]
ReplyText = Annotated[str, StringConstraints(max_length=32000, pattern=r"^[^\x00]*$")]
Rate = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class ChatMessageCreate(Contract):
    content: ChatText
    max_tokens: Annotated[int, Field(ge=1, le=1024)] | None = Field(
        None, description="Reply cap; defaults to the job input max_tokens")


class ChatPerformance(Contract):
    generation_tokens_per_second: Rate
    prompt_tokens_per_second: Rate | None
    generated_tokens: Annotated[int, Field(ge=0, le=2**31 - 1)]
    first_content_ms: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = Field(
        default=None, description="Agent-observed milliseconds from the local generation request to the first nonempty streamed text chunk; absent for non-streaming engines.")

    @model_serializer(mode="wrap")
    def omit_unmeasured_latency(self, handler):
        value = handler(self)
        if self.first_content_ms is None:
            value.pop("first_content_ms", None)
        return value


class ChatMessage(Contract):
    message_id: ID
    job_id: ID
    role: Literal["user", "assistant"]
    content: str = Field(description="Owner data; user messages 1..8000 chars, assistant replies up to 32000")
    status: Literal["pending", "answered", "failed"]
    reply_to: ID | None = Field(description="Assistant only: the user message it answers")
    max_tokens: Annotated[int, Field(ge=1, le=1024)] | None = Field(description="User only: resolved reply cap")
    performance: ChatPerformance | None
    created_at: str = Field(json_schema_extra={"format": "date-time"})


class ChatMessageList(Contract):
    messages: list[ChatMessage] = Field(description="Oldest first, after the `after` message; at most 200")


class ChatPoll(Contract):
    lease_id: ID


class ChatPending(Contract):
    message_id: ID
    content: str
    max_tokens: Annotated[int, Field(ge=1, le=1024)]


class ChatTurn(Contract):
    role: Literal["user", "assistant"]
    content: str


class ChatNext(Contract):
    message: ChatPending = Field(description="The oldest pending user message")
    history: list[ChatTurn] = Field(description="Answered turns before it, oldest first")


class ChatReply(Contract):
    lease_id: ID
    content: ReplyText
    status: Literal["answered", "failed"]
    performance: ChatPerformance | None = None
