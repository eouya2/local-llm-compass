# REC-03 verification — 2026-11-15 KST

Base: develop `f5cd1ca15ffbf4aaa691c4e033db0b88a4902514`, supplied Git archive.
Prepared on a separate workspace; no commit/push/PR creation has been performed.

Environment: native Windows, Python 3.13.4. `PYTHONUTF8=1`.
Working directory: `recommendation`.

```text
python -m pytest tests/test_rec03_lora_memory.py -q
64 passed in 0.44s

python -m pytest tests -q
142 passed in 3.21s

python -m ruff check rec03_lora_memory.py tests/test_rec03_lora_memory.py
All checks passed!
```

The complete suite used the user-supplied archive of pinned BE-01 revision
`1452c2ccba7905bdc83f47afc082139e37023f81` in the existing `.contracts/backend` test
lookup path. No existing test was skipped or weakened. That archive is NOT included in the patch.
The first test launch from the outer workspace failed module import; rerunning from the documented
`recommendation` directory resolved it. There was no product-code change to bypass imports.

New checks: independently calculated component totals, exact byte budget edges, negative budgets,
unknown versus zero, CUDA host OOM, shared-pool counting, stale configuration/profile/evidence,
rank/batch/accumulation, checkpoint profiles, absent metadata/optimizer/activation data, inference
evidence isolation, conflicts/expiry/conditional support, quantized/unsupported format, extra trainable
weights, duplicate modules, strict numeric wire validation, schema generation and deterministic replay.

## Remaining validation / limits

- No real training, GPU execution, model download, or checkpoint production was performed.
- Both checked-in fixtures are synthetic, placeholder=true. Their numerical coefficients and
  synthetic library versions must not seed production allocation policies.
- Real MLX/CUDA exact-pin training smoke, scoped peak memory error bounds and checkpoint evidence
  remain pending in `fixtures/rec03/smoke-status.json`. #19 is not complete.
- REC-06/HW-02/candidate catalog adapters and REC-08/BE API result mapping remain integration work.
- Existing #68 quantized training summaries do not establish this unquantized LoRA calculator's accuracy.
- Native Linux/CI and the user's checkout have not been tested for this patch; do not claim CI success.
- No source from the unapproved REC-02 branch was imported.

Rollback: revert this feature's commit through a PR. No database changes or migrations are included.
