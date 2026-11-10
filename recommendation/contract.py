"""REC-07 draft payload for the recommendation module and frontend mocks."""
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from support_matrix import Support, Task, Verification

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Revision = Annotated[str, Field(pattern="^[a-f0-9]{40}([a-f0-9]{24})?$")]
Positive = Annotated[int, Field(gt=0)]
Bytes = Annotated[int, Field(ge=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Context(Contract):
    contract_version: Literal["rec-07-v0.1-draft"]
    catalog_revision: Revision
    algorithm_revision: Revision
    report_id: Text
    placeholder: bool


class Request(Context):
    workload: Task
    priority: Literal["speed", "memory", "quality", "context"]
    candidate_ids: list[Text] = Field(min_length=1)
    memory_pool_id: Text | None
    available_bytes: Bytes | None
    reserved_bytes: Bytes
    min_context_tokens: Positive
    dataset_revision: Revision | None = None

    @model_validator(mode="after")
    def check_inputs(self):
        if self.available_bytes is not None and self.memory_pool_id is None:
            raise ValueError("memory measurement requires its pool")
        if self.workload == Task.INFERENCE and self.dataset_revision is not None:
            raise ValueError("inference cannot use a training dataset")
        return self


class Training(Contract):
    dataset_revision: Revision
    lora_rank: Positive


class Choice(Contract):
    candidate_id: Text
    model_id: Text
    model_revision: Revision
    license: Text
    workload: Task
    runner: Literal["cpu-native", "mlx-native", "cuda-worker"]
    os: Text
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    backend_version: Text
    config_version: Literal["config-v1"]
    quantization: Text | None
    context_tokens: Positive
    batch_size: Positive
    training: Training | None
    estimated_memory_bytes: Bytes
    support: Support
    execution_validation: Verification
    confidence: Literal["low", "medium", "high"]
    reasons: list[Text] = Field(min_length=1)

    @model_validator(mode="after")
    def check_eligibility(self):
        if (self.workload != Task.INFERENCE) != (self.training is not None):
            raise ValueError("training settings must match workload")
        if self.support != Support.SUPPORTED or self.execution_validation == Verification.FAILED:
            raise ValueError("selected candidate requires eligible REC-01 evidence")
        return self


class Ready(Context):
    status: Literal["ready"]
    selected: Choice
    alternatives: list[Choice]


class NeedsInformation(Context):
    status: Literal["needs_information"]
    missing_fields: list[Text] = Field(min_length=1)
    question: Text


class NoCandidates(Context):
    status: Literal["no_candidates"]
    reasons: list[Text] = Field(min_length=1)


class InvalidRequest(Context):
    status: Literal["invalid_request"]
    field: Text
    message: Text


Response = TypeAdapter(Annotated[Union[Ready, NeedsInformation, NoCandidates, InvalidRequest],
                                 Field(discriminator="status")])
