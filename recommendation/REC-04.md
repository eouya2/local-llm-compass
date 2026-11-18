# REC-04 quantized training calculator draft

Refs #20. Base develop: `f5cd1ca15ffbf4aaa691c4e033db0b88a4902514`.
Independent module: no import of the unmerged REC-02 or REC-03 implementation.

## API

```python
from rec04_qlora_memory import Request, configuration_checksum, estimate
request = Request.model_validate_json(payload_json)
result = estimate(request)
```

The public schemas are `schemas/rec04-request.json` and `rec04-result.json`.
Malformed DTOs raise ValidationError; semantic inconsistencies return invalid_request.
Schema validation alone does not replace estimate's semantic validation.
Statuses: fits, does_not_fit, needs_information, unsupported, invalid_request.
Every result is NOT_TESTED. Fits is an estimate, not execution permission or an OOM guarantee.
Placeholder inputs are never recommendable. No new REC-07 enum/response is introduced.
The future REC-08 adapter must retain components, assumptions and support/estimate references.

## Separate execution paths

| Path | Required identifiers | Memory |
| --- | --- | --- |
| apple_quantized_lora | mlx-native, mlx, mlx-lm, mlx quantization, macOS/Apple | one shared_system pool |
| nvidia_bitsandbytes_qlora | cuda-worker, pytorch, peft, bitsandbytes, Linux/NVIDIA | separate dedicated_vram and host RAM |

Library versions, driver and GPU architecture are explicit inputs. No driver minimum or support
is inferred from a name or from free memory. Current supported/unsupported claims are bound to
the exact model/training/environment checksum and evaluated as REC-01 QLORA cells. Inference and
LoRA claims cannot authorize QLoRA. Conditional, absent, expired or conflicting evidence stays
needs_information. Missing information is represented by null, not strings such as "unknown".
Explicit backend unsupported evidence wins over available memory.

This draft's CUDA scope is Linux (including WSL Linux) and NVIDIA; it does not assert that all
other bitsandbytes platforms are universally unsupported. Other routes need distinct contracts.
MLX affine and bitsandbytes NF4/FP4/int8 are never interchangeable. GGUF is not a training input here.
CPU offload, additional trainable bias/modules_to_save and MLX paged optimizers are outside scope.

## Memory accounting

Each quantized tensor carries parameter count, 4/8-bit width, storage block size, last-block
padding flag and explicit scale/zero/codebook/nested metadata bytes. Full blocks occupy
ceil(block_elements * bits / 8) bytes; the last block is padded or separately byte-rounded as
declared. All nonquantized parameters and their dtype are counted separately. Their count plus
quantized counts must equal total model parameters. Tensor names are unique.
The adapter/catalog must resolve the complete tensor layout at an immutable revision/checksum;
this calculator does not inspect safetensors or guess a layout from parameter count.
Shared codebooks/metadata must be assigned once in the input, not repeated for each tensor.

Trainable parameters = sum(rank * (input_features + output_features)) over resolved linear
targets. Adapter, gradient, optimizer and master-copy widths are explicit. Activation bytes =
fixed + micro_batch * (linear * sequence_length + quadratic * sequence_length squared).
This is a profile model, not a universally calibrated transformer formula. Checkpointing,
compute dtype, accumulation, optimizer and module/rank changes require newly bound evidence
and allocation assumptions. Accumulation does not multiply simultaneously resident activations.

Dequantization buffers, extra weight copies/outlier handling, runtime workspace and host memory
are separate profile fields. Unknown fields stay null. Nested quantization does not apply a
magic percentage discount: its actual metadata layout must be supplied. Paging does not erase
optimizer states from the target budget; host residency must also be accounted for explicitly.
Profiles must account for training allocation transients, not just final resident weights.

MLX counts host and device allocations once in the shared pool; CUDA checks target and host
independently. Required bytes are ceil(subtotal * (1,000,000 + safety_margin_ppm) / 1,000,000).
Target budget is min(available minus reserved, addressable limit). Host budget is available
minus reserved. Unknown limit is not unlimited; zero and negative remaining budgets are preserved.
Unknown/physical_host scopes are not promoted to an execution-environment budget.

configuration_checksum binds model metadata/layout, all training settings and environment/library/
driver identity. Allocation policy revision/reference and support references are returned separately.
Hashing data is not validation of its truth: trusted adapters must validate source metadata,
ownership and runtime/device/pool connections against the same hardware report. Hardware
availability is outside the configuration hash so fresh budgets can reuse an unchanged profile.

## Evidence and remaining work

The four fixtures are synthetic CUDA 4/8-bit and MLX 4/8-bit examples. Synthetic versions,
licenses and byte coefficients must never become production policies. No real smoke or peak
error bound is claimed. `fixtures/rec04/verification-status.json` explicitly records NOT_TESTED.
Support references and numerical estimate references are separate response fields.

Before production integration, obtain pinned backend/model/driver training evidence with exact
rank/modules/dtypes/optimizer/sequence/batch/checkpoint settings, dataset revision, successful
exit and checkpoint checksum, scoped host/device peak measurement method and raw evidence.
Freeze error tolerances against those measurements. #68's evidence must be checked for exact
artifact/configuration binding before importing it; RSS alone is not automatically GPU peak.
BE-03/REC-06/HW-02 and REC-08 adapters remain unfinished; do not close #20 based on these tests.

## Sources read 2026-11-15

- https://huggingface.co/docs/transformers/v4.56.0/quantization/bitsandbytes
- https://huggingface.co/docs/transformers/main_classes/quantization
- https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md
- https://arxiv.org/abs/2305.14314

These explain separate storage/compute dtypes, quantization constants and backend training
configuration. They are not automatically treated as exact-version support grants. Freeze
implementation references at the runtime revision used in actual calibration.

## Allocation provenance and nested metadata

A matching configuration checksum binds the allocation coefficients, policy revision,
estimate reference and policy assumptions. A stale allocation appears only under
`rejected_allocation`, with its revision, reference and rejection reason. An absent
policy leaves that field null. Independently sourced model metadata keeps its reference.

NF4/FP4 with double quantization requires positive nested metadata somewhere in the
tensor inventory. Individual tensors may report zero. With the flag disabled, all known
nested byte counts must be zero. Int8 and MLX affine also require the flag to be false.
Explicit contradictions yield `invalid_request`. Unknown flags or byte counts yield
`needs_information` when the remaining inputs are consistent.
