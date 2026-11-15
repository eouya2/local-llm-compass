# REC-03 LoRA memory draft

Refs #19. Base: develop `f5cd1ca`. This module is independent of the unmerged REC-02 PR #71.
This is a deterministic calculator and support gate, not a runner, installer, or execution authorization.
Actual training smoke validation and BE/REC-06/HW-02 integration remain OPEN; do not close #19.

## Calling contract

```python
from rec03_lora_memory import Request, configuration_checksum, estimate

request = Request.model_validate_json(payload_json)
result = estimate(request)
print(result.model_dump_json())
```

Malformed fields raise Pydantic `ValidationError`. Semantic errors (duplicate modules, duplicate
CUDA pools) return `invalid_request`. Request/result JSON schemas are in `schemas/rec03-*.json`.
The schemas validate field structure; semantic checks in `estimate` are also required.
This is not a new REC-07 Response union. A later REC-08 adapter must preserve these component,
pool and assumption results in its decision trace, and map uncertainty to `needs_information`.

`configuration_checksum(request)` binds model ID/revision/checksum/license/metadata reference,
resolved module dimensions/ranks, dtype, dataset revision, sequence, micro-batch, accumulation,
checkpointing, optimizer and exact backend/training library versions. The caller supplies an
allocation profile AND support evidence with this checksum. Changed settings invalidate old
profiles/evidence; computing a checksum alone does not establish that an estimate is calibrated.
Hardware availability is deliberately outside that checksum so the same estimate can be compared
with a fresh budget. The trusted adapter must resolve runtime/device/pool from one owned HW report;
this calculator does not authenticate a report or infer missing pool connections.

## Equations and units

All memory values are integer bytes. Parameter counts are not bytes.

| Component | Formula / assumption |
| --- | --- |
| frozen base | model parameters × declared float16/bfloat16/float32 width |
| trainable adapter count | sum over resolved linear modules of rank × (input + output dimension) |
| adapter | trainable count × adapter dtype width |
| gradients | trainable count × explicit profile gradient width |
| optimizer | trainable count × explicit optimizer state bytes per parameter |
| master weights | trainable count × explicit profile master-copy width (0 only if explicitly known) |
| activations | fixed + micro_batch × (linear coefficient × sequence + quadratic coefficient × sequence²) |
| extra weights | explicit frozen-base copies, unpack/repack and other weight overhead |
| runtime | explicit allocator/workspace/runtime bytes |
| host | explicit host copies/staging; same pool once on MLX, separate RAM on CUDA |
| required | integer ceiling of subtotal × (1,000,000 + safety_margin_ppm) / 1,000,000 |
| budget | min(pool available − pool reserved, GPU addressable limit) |
| headroom | budget − required (negative is preserved) |

The activation expression is an explicit profile model, not a universal transformer formula.
Its coefficients, checkpoint behavior, optimizer/master-copy choices and runtime overhead require
configuration-specific evidence/assumptions. No default optimizer width, activation factor,
checkpoint discount, memory reserve or policy revision is silently inserted.
Gradient accumulation changes effective batch, not the number of simultaneously resident
micro-batches in this model; retained gradient/optimizer allocations are already separate components.
Profiles must include allocation transients and buffers for their actual training implementation.

The returned `recommended_micro_batch` is the requested value only when it fits these assumptions.
The calculator does not claim that a smaller batch will fit without a new matching profile and
support record. `fits` is not a guarantee against OOM. Every result remains `NOT_TESTED`.

## Backend, format and support boundaries

- Apple: `mlx-native`, `backend.name=mlx`, `training_library=mlx-lm`, macOS, one
  `shared_system` pool scoped to `execution_environment`. Add host allocations once.
- NVIDIA: `cuda-worker`, `backend.name=pytorch`, `training_library=peft`, Linux (including
  the Linux environment inside WSL), distinct `dedicated_vram/device` and host RAM pools.
  Both budgets must pass; VRAM cannot compensate for insufficient host RAM or vice versa.
- Exact backend/library versions and support records are required; these identifiers do NOT
  by themselves assert support. Unknown optimizer/library/backend or memory stays unknown.
- Current numerical scope: safetensors, unquantized float16/bfloat16/float32 frozen base,
  linear LoRA adapters, no trainable bias, no modules_to_save, no DoRA/full fine-tuning/offload.
  Quantized base weights, including MLX 8bit/4bit, require the separate REC-04 allocation contract.
- REC-01 `evaluate()` checks the LoRA cell, backend/version/model/revision/license/precision and
  inclusive evidence dates. Configuration checksum additionally binds optimizer, module selection,
  format and library. Inference evidence does not authorize LoRA. Conflicting/conditional/no
  evidence means `needs_information`; explicit unsupported evidence means `unsupported`.
- Missing revision, checksum, license or metadata reference blocks recommendation. Placeholder
  fixtures can exercise arithmetic but never become recommendable. Real metadata and claims must
  be validated by the catalog/adapter, not inferred from a model name or this calculator's output.
- `physical_host`/`unknown` scopes, unknown GPU limit, or missing reservations remain
  `needs_information`. Observed zero remains zero. Negative remaining budget is not clamped.

## Fixtures and real smoke handoff

`fixtures/rec03/mlx.json` and `cuda.json` are synthetic integer arithmetic fixtures, with synthetic
versions, metadata and support claims. Their profile constants are NOT deployable MLX/PEFT policies.
No production catalog entry or seed is added. `smoke-status.json` records the missing real evidence.

Before closing #19, HW must supply at least one successful training smoke with:

1. immutable model revision and all relevant artifact checksums, license, exact runtime/library pins;
2. exact resolved module names/dimensions/ranks, optimizer/dtypes, layers, sequence, micro-batch,
   accumulation, checkpointing, fixed dataset ID/revision/checksum and actual training command;
3. exit status, measurement scope/method (RSS is not automatically VRAM/Metal allocator peak),
   target and host peaks as appropriate, checkpoint artifact checksum/size and run timestamp;
4. measured versus estimated byte error and an explicitly reviewed tolerance, preserving source bytes.

The current #68 training summary is not imported as a calibrated profile: its model/runtime pin
binding was under review, and its quantized base models are outside this unquantized calculator.
Never relabel its measured RSS as CUDA VRAM, a full unified peak, or a nonquantized LoRA run.
Synthetic unit-test success must not be presented as real MLX/CUDA training or checkpoint evidence.

## Formula references (read 2026-11-15; not version-specific support grants)

- [PEFT LoRA concepts](https://huggingface.co/docs/peft/main/conceptual_guides/lora): rank and target modules.
- [PEFT LoRA reference](https://huggingface.co/docs/peft/package_reference/lora): bias,
  modules_to_save and rank patterns must not silently disappear from memory accounting.
- [MLX-LM LoRA guide](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md):
  batch, accumulation, gradient checkpointing and backend-specific training configuration.

These moving documentation links explain the formula. They are not automatically loaded into
REC-01 evidence and do not certify any model/backend version. Freeze real profile references at
the source revision used for smoke validation.
