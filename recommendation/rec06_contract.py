"""REC-06 source/platform contracts, not model support or execution authority."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Revision = Annotated[str, Field(min_length=40, max_length=40, pattern=r"^[a-f0-9]{40}$")]
Digest = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$")]
ModelRevision = Annotated[str, Field(pattern=r"^[a-f0-9]{40}([a-f0-9]{24})?$", max_length=64)]
ArtifactChecksum = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$", min_length=71, max_length=71)]
Task = Literal["inference", "lora", "qlora"]
Support = Literal["supported", "conditional", "unsupported", "unknown"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Snapshot(Strict):
    path: Text
    sha256: Digest


class Dependency(Strict):
    name: Text
    role: Text
    license_review: Literal["unknown"]
    reason: Text


class Source(Strict):
    id: Text
    repository: Text
    revision: Revision
    selection_basis: Text
    license_spdx: Literal["MIT", "Apache-2.0"]
    license_url: Text
    license_snapshot: Snapshot
    documents: list[Text] = Field(min_length=1)
    dependencies: list[Dependency] = Field(min_length=1)
    dependency_audit: Literal["incomplete"]
    collected_on: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]

    @model_validator(mode="after")
    def pinned_urls(self):
        from urllib.parse import urlsplit
        from datetime import date

        date.fromisoformat(self.collected_on)
        repo = urlsplit(self.repository)
        if (repo.scheme != "https" or repo.netloc != "github.com"
                or repo.query or repo.fragment or len(repo.path.split("/")) != 3
                or any(p in {"", ".", ".."} for p in repo.path.split("/")[1:])
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in self.repository)
                or any(c in self.repository for c in "%\\?#")):
            raise ValueError("repository must be a canonical GitHub owner/repository URL")
        prefix = self.repository + "/blob/" + self.revision + "/"
        for url in [self.license_url, *self.documents]:
            parsed = urlsplit(url)
            suffix = url[len(prefix):]
            if (parsed.scheme != "https" or parsed.netloc != "github.com"
                    or parsed.path.split("/")[1:5] != [*repo.path.split("/")[1:], "blob", self.revision]
                    or not url.startswith(prefix) or parsed.query or parsed.fragment
                    or any(c in url for c in "%\\?#")
                    or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
                    or any(p in {"", ".", ".."} for p in suffix.split("/"))):
                raise ValueError("source URLs must refer to the exact source revision")
        path = self.license_snapshot.path
        if (not path.startswith("licenses/") or "\\" in path
                or ":" in path or any(p in {"", ".", ".."} for p in path.split("/"))):
            raise ValueError("license snapshot must be confined to licenses/")
        return self


class Platform(Strict):
    id: Text
    os: Literal["linux", "macos", "windows"]
    architecture: Literal["x86_64", "aarch64"]
    execution_context: Literal["native_host", "wsl"]
    device: Literal["cpu", "apple-silicon", "nvidia-dgpu", "nvidia-spark", "amd-igpu", "amd-dgpu"]
    gpu_vendor: Literal["nvidia", "amd", "apple"] | None
    device_kind: Literal["discrete", "integrated", "soc"] | None
    runtime_backend: Literal["cpu", "metal", "cuda", "rocm", "vulkan"]
    driver_requirement: Text

    @model_validator(mode="after")
    def device_fields(self):
        expected = {"cpu": (None, None), "apple-silicon": ("apple", "soc"),
                    "nvidia-dgpu": ("nvidia", "discrete"), "nvidia-spark": ("nvidia", None),
                    "amd-igpu": ("amd", "integrated"), "amd-dgpu": ("amd", "discrete")}
        if (self.gpu_vendor, self.device_kind) != expected[self.device]:
            raise ValueError("display label must agree with explicit vendor/device kind")
        if (self.runtime_backend == "cpu") != (self.device == "cpu"):
            raise ValueError("CPU profile must not depend on GPU identity")
        if self.device == "nvidia-dgpu" and self.architecture != "x86_64":
            raise ValueError("general NVIDIA dGPU profiles are x86_64 only")
        if self.device == "nvidia-spark" and (self.os, self.architecture) != ("linux", "aarch64"):
            raise ValueError("Spark candidate requires Linux aarch64")
        return self

    def matches(self, *, os, architecture, execution_context, runtime_backend,
                gpu_vendor=None, device_kind=None, verified_platform=None):
        """Compare normalized known values, never infer GPU kind from model names.

        Caller must resolve HW fact status/scope, ownership and runtime/device/pool
        links first. This is a profile-key comparison, not a raw report adapter.
        """
        if (os, architecture, execution_context, runtime_backend) != (
                self.os, self.architecture, self.execution_context, self.runtime_backend):
            return False
        if self.runtime_backend == "cpu":
            return True
        if self.device == "nvidia-spark":
            # Architecture/vendor alone also match Jetson. No device-name inference.
            return gpu_vendor == "nvidia" and verified_platform == "dgx-spark"
        return (gpu_vendor, device_kind) == (self.gpu_vendor, self.device_kind)


class Row(Strict):
    id: Text
    platform_id: Text
    workload: Task
    source_ids: list[Text] = Field(min_length=1)
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    rec07_runner: Literal["cpu-native", "mlx-native", "metal-native", "cuda-worker"] | None
    requirement: Literal["required", "optional", "candidate"]
    formats: list[Text] = Field(min_length=1)
    support: Support
    support_scope: Literal["project_path_contract"]
    evidence: list[Text]
    conditions: list[Text] = Field(min_length=1)
    implementation: Literal["development_only", "not_implemented", "blocked"]
    execution_validation: Literal["NOT_TESTED"]
    required_inputs: list[Text] = Field(min_length=1)
    outputs: list[Text] = Field(min_length=1)
    limitations: list[Text] = Field(min_length=1)


class CourseReview(Strict):
    status: Literal["unknown", "not_used", "used"]
    references: list[Text]
    note: Text

    @model_validator(mode="after")
    def evidence_required(self):
        if self.status != "unknown" and not self.references:
            raise ValueError("course usage claims require syllabus/assignment evidence")
        return self


class Catalog(Strict):
    schema_version: Literal["rec-06-v0.1-draft"]
    rec07_revision: Revision
    adapter_owner: Literal["hardware/HW-04"]
    frozen: Literal[False]
    sources: list[Source] = Field(min_length=1)
    platforms: list[Platform] = Field(min_length=1)
    rows: list[Row] = Field(min_length=1)
    course_review: CourseReview

    @model_validator(mode="after")
    def relations(self):
        for items in (self.sources, self.platforms, self.rows):
            if len({item.id for item in items}) != len(items):
                raise ValueError("duplicate identifier")
        sources = {source.id: source for source in self.sources}
        platforms = {platform.id: platform for platform in self.platforms}
        keys = set()
        for row in self.rows:
            key = row.platform_id, row.workload, row.backend
            if key in keys:
                raise ValueError("duplicate platform/workload/backend row")
            keys.add(key)
            if row.platform_id not in platforms or not set(row.source_ids) <= sources.keys():
                raise ValueError("dangling platform/source reference")
            if len(set(row.source_ids)) != len(row.source_ids):
                raise ValueError("duplicate source reference")
            allowed = {url for name in row.source_ids for url in sources[name].documents}
            if not set(row.evidence) <= allowed or (row.support != "unknown" and not row.evidence):
                raise ValueError("support claims require pinned evidence for the row sources")
            platform = platforms[row.platform_id]
            # Metal has two runners: MLX-LM (mlx-native) and the llama.cpp Metal build (metal-native).
            expected = {"cpu": "cpu-native", "cuda": "cuda-worker",
                        "metal": "metal-native" if row.backend == "llama.cpp" else "mlx-native",
                        }.get(platform.runtime_backend)
            if row.rec07_runner != expected:
                raise ValueError("runner must match the platform backend; do not map ROCm/Vulkan to a "
                                 "REC-07 CUDA runner")
            if platform.device.startswith("amd") and platform.runtime_backend not in {"rocm", "vulkan"}:
                raise ValueError("AMD source capability is not NVIDIA CUDA capability")
            if row.requirement == "required" and not (platform.device == "cpu" and row.workload == "inference"):
                raise ValueError("only CPU inference is a required project path")
        return self


def load_catalog(path: str | Path) -> Catalog:
    """Offline schema AND relational validation, including local license bytes."""
    path = Path(path)
    catalog = Catalog.model_validate_json(path.read_text(encoding="utf-8"))
    root = path.parent.resolve()
    for source in catalog.sources:
        snapshot = (root / source.license_snapshot.path).resolve()
        if not snapshot.is_relative_to(root):
            raise ValueError("license snapshot escaped contract directory")
        if hashlib.sha256(snapshot.read_bytes()).hexdigest() != source.license_snapshot.sha256:
            raise ValueError("license snapshot checksum mismatch")
    return catalog


class ModelMetadata(Strict):
    model_id: Text
    revision: ModelRevision | None
    license: Text | None
    license_reference: Text | None
    format: Text
    checksum: ArtifactChecksum | None
    placeholder: bool

    @model_validator(mode="after")
    def reference(self):
        from urllib.parse import urlsplit

        if self.license_reference is not None:
            url = urlsplit(self.license_reference)
            if (url.scheme != "https" or not url.hostname or url.username or url.password
                    or url.query or any(c.isspace() for c in self.license_reference)):
                raise ValueError("model license reference must be a public HTTPS reference")
        return self


class Handoff(Strict):
    row_id: Text
    support: Support
    execution_validation: Literal["NOT_TESTED"] = "NOT_TESTED"
    execution_authorized: Literal[False] = False
    model_support_evaluated: Literal[False] = False
    missing: list[str]
    blocked: list[str]


def inspect_handoff(catalog: Catalog, row_id: str, model: ModelMetadata) -> Handoff:
    """Metadata readiness only: REC-01 evaluates an exact model Cell separately.

    No aggregate GPU gate: optional MLX unavailability cannot block a CPU row.
    A known source license is never substituted for a model license.
    """
    row = next((row for row in catalog.rows if row.id == row_id), None)
    if row is None:
        raise ValueError("unknown contract row")
    missing = [field for field in ("revision", "license", "license_reference", "checksum")
               if getattr(model, field) is None]
    blocked = []
    if model.placeholder:
        blocked.append("placeholder_model")
    if model.license is not None and model.license.strip().casefold() in {
        "unknown", "unspecified", "unspecified_upstream_ci_only", "noassertion"}:
        blocked.append("unverified_model_license")
    if model.format not in row.formats:
        blocked.append("model_format_mismatch")
    if row.support == "unsupported":
        blocked.append("unsupported_contract")
    elif row.support in {"unknown", "conditional"}:
        missing.append("exact_model_support_evidence")
    missing.append("dependency_license_audit")
    if row.rec07_runner is None:
        missing.append("rec07_runner_mapping")
    return Handoff(row_id=row.id, support=row.support, missing=missing, blocked=blocked)
