# REC-04 verification — 2026-11-15 KST

Base: develop `f5cd1ca15ffbf4aaa691c4e033db0b88a4902514`, supplied Git archive.
Separate Windows workspace, Python 3.13.4, PYTHONUTF8=1, cwd recommendation.

```text
python -m pytest tests -q
158 passed in 4.17s

python -m ruff check rec04_qlora_memory.py tests/test_rec04_qlora_memory.py
All checks passed!
```

80 new cases plus 78 existing cases. Existing wire/import checks use the user-supplied BE-01
`1452c2ccba7905bdc83f47afc082139e37023f81` archive in .contracts/backend, following the existing
test lookup. No existing test skipped or weakened. The archive is not part of this change.

Coverage: independently calculated packed weight/metadata/training components; partial block
padding; 4/8-bit and MLX/CUDA distinction; missing quant metadata/dequant buffers; nested
quantization; exact configuration/driver/library binding; rank/batch/sequence/accumulation;
paged optimizer state preservation; unsupported versus unknown; LoRA/inference claim isolation;
expiry/conflicts; GPU/host OOM; byte boundaries; unknown/zero/negative budgets; pool scope;
revision/license/checksum omissions; strict wire schemas and deterministic replay.

NOT verified: actual GPU training, model download, peak-memory accuracy, checkpoints, product
API/REC-08 integration, native Linux, current remote CI or the user's checkout. All fixtures
are synthetic placeholder inputs. No real measurement is fabricated; execution stays NOT_TESTED.
No REC-02/REC-03 unmerged code is included. No commit/push/PR has been performed by this work.

Rollback is a revert PR; no database migration or system configuration change is included.

## Backend review corrections (2026-11-18)

Verified in a Windows working copy based on PR head `03a7088` using synthetic fixtures.
From `recommendation/`, `python -m pytest tests -q` returned 169 passed,
`python -m pytest tests/test_rec04_qlora_memory.py -q` returned 91 passed, and
`python -m ruff check rec04_qlora_memory.py tests/test_rec04_qlora_memory.py` returned
All checks passed. Coverage includes stale versus absent allocation, applied references
and assumptions, NF4/FP4 nested byte counts, int8 and MLX contradictions, and unknown
metadata. Hardware training and backend integration remain unverified by these tests.
