"""REC-07 draft payload for the recommendation module and frontend mocks."""
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from support_matrix import Task, Verification

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Revision = Annotated[str, Field(pattern="^[a-f0-9]{40}([a-f0-9]{24})?$")]
Positive = Annotated[int, Field(gt=0)]
Bytes = Annotated[int, Field(ge=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Context(Contract):
    contract_version: Literal["rec-07-v0.2-draft"]
    catalog_revision: Revision
    algorithm_revision: Revision
    report_id: Text
    placeholder: bool


def when(field, condition, properties, otherwise=None):
    rule = {"if": {"properties": {field: condition}}, "then": {"properties": properties}}
    if otherwise:
        rule["else"] = {"properties": otherwise}
    return rule


class Request(Context):
    model_config = ConfigDict(json_schema_extra={"allOf": [
        when("available_bytes", {"type": "integer"}, {"memory_pool_id": {"type": "string"}}),
        when("workload", {"const": "inference"}, {"dataset_revision": {"type": "null"}}),
        when("device_id", {"const": "cpu"}, {"addressable_memory_limit_bytes": {"type": "null"}}),
    ]})
    runtime_id: Text
    device_id: Text
    addressable_memory_limit_bytes: Bytes | None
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
        if self.device_id == "cpu" and self.addressable_memory_limit_bytes is not None:
            raise ValueError("CPU uses the pool budget without a GPU allocation limit")
        return self

    def memory_budget_bytes(self) -> int | None:
        """Single-target budget. None means the required measurement is unknown."""
        if self.available_bytes is None:
            return None
        pool_budget = self.available_bytes - self.reserved_bytes
        if self.device_id == "cpu":
            return pool_budget
        if self.addressable_memory_limit_bytes is None:
            return None
        return min(pool_budget, self.addressable_memory_limit_bytes)


class Training(Contract):
    """REC-03/04 training settings; iters and max_seq_length come from the measured evidence
    behind the option (HW-05 training runs), not invented by the selector."""
    dataset_revision: Revision
    lora_rank: Positive
    iters: Positive
    max_seq_length: Positive
    num_layers: Positive


class Choice(Contract):
    model_config = ConfigDict(json_schema_extra={"allOf": [
        when("workload", {"const": "inference"}, {"training": {"type": "null"}},
             {"training": {"type": "object"}}),
    ]})
    candidate_id: Text
    model_id: Text
    model_revision: Revision
    license: Text
    workload: Task
    runner: Literal["cpu-native", "mlx-native", "metal-native", "cuda-worker"]
    os: Text
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    backend_version: Text
    config_version: Literal["config-v1"]
    quantization: Text | None
    context_tokens: Positive
    batch_size: Positive
    training: Training | None
    estimated_memory_bytes: Bytes
    support: Literal["supported"]
    execution_validation: Literal["PASSED", "NOT_TESTED"]
    confidence: Literal["low", "medium", "high"]
    reasons: list[Text] = Field(min_length=1)

    @model_validator(mode="after")
    def check_eligibility(self):
        if (self.workload != Task.INFERENCE) != (self.training is not None):
            raise ValueError("training settings must match workload")
        return self


UNTESTED_CHOICE = {"properties": {"execution_validation": {"const": "NOT_TESTED"}}}


class Ready(Context):
    model_config = ConfigDict(json_schema_extra={"allOf": [
        when("placeholder", {"const": True},
             {"selected": UNTESTED_CHOICE, "alternatives": {"items": UNTESTED_CHOICE}}),
    ]})
    status: Literal["ready"]
    selected: Choice
    alternatives: list[Choice]

    @model_validator(mode="after")
    def check_placeholder(self):
        if self.placeholder and any(
            choice.execution_validation != Verification.NOT_TESTED
            for choice in (self.selected, *self.alternatives)
        ):
            raise ValueError("Placeholder choices must be NOT_TESTED")
        return self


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
