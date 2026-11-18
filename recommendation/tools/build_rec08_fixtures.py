"""Regenerate synthetic REC-08 fixtures after reviewing a selector source change."""
from datetime import date
import json
from pathlib import Path
from rec06_contract import load_catalog
from rec07_contract import Request
from rec08_selector import (ALGORITHM_REVISION, CatalogSnapshot, ModelIdentity, Option,
                            Target, expand_candidates, recommend_with_trace)
from support_matrix import Evidence, EvidenceKind, Support

ROOT = Path(__file__).resolve().parents[1]


def main():
    platforms = load_catalog(ROOT / "contracts/rec06/catalog.json")
    for name, os, arch, context, profile in [
        ("cpu-only", "windows", "x86_64", None, "cpu-windows"),
        ("m5", "macos", "aarch64", None, "cpu-apple"),
        ("spark", "linux", "aarch64", None, "cpu-linux-aarch64"),
        ("wsl2", "linux", "x86_64", "wsl", "cpu-wsl"),
    ]:
        row = next(r for r in platforms.rows if r.platform_id == profile and r.workload == "inference")
        candidates = []
        for index, tokens in enumerate((2048, 8192), 1):
            model = ModelIdentity(model_id=f"synthetic-model-{index}", revision=str(index)*40,
                                  license="MIT", active=True, accessible=True, placeholder=True,
                                  max_context_tokens=8192)
            option = Option.model_validate_json(json.dumps(dict(
                workload="inference", runner="cpu-native", os=os, accelerator="cpu",
                backend="llama.cpp", backend_version="synthetic-v1", precision="Q4_K_M",
                quantization="Q4_K_M", context_tokens=tokens, batch_size=1, training=None,
                platform_id=profile, platform_conditions={c: ["fixture://rec08/condition"] for c in row.conditions},
                memory={"bytes": index*2**30, "confidence":"low", "reference":"fixture://rec08/memory"},
                quality_rank=3-index, speed_rank=index, speed=None, quality=None, install_items=1,
            )))
            candidates.extend(expand_candidates(model, [option]))
        target = Target(report_id="fixture-"+name, runtime_id="cpu-fixture", device_id="cpu",
                        memory_pool_id="ram", os=os, architecture=arch,
                        execution_context=context, runtime_backend="cpu")
        catalog = CatalogSnapshot(revision="a"*40, placeholder=True, evidence_as_of=date(2026,11,13), target=target,
                                  candidates=candidates, evidence=[
            Evidence(c.cell(), EvidenceKind.DOCUMENTATION, Support.SUPPORTED,
                     "fixture://rec08/support/"+c.model.model_id, date(2026,11,1), date(2027,1,1))
            for c in candidates])
        request = Request.model_validate_json(json.dumps(dict(
            contract_version="rec-07-v0.2-draft", catalog_revision=catalog.revision,
            algorithm_revision=ALGORITHM_REVISION, report_id=target.report_id, placeholder=True,
            runtime_id=target.runtime_id, device_id="cpu", addressable_memory_limit_bytes=None,
            workload="inference", priority="memory", candidate_ids=[c.candidate_id for c in candidates],
            memory_pool_id="ram", available_bytes=16*2**30, reserved_bytes=2**30,
            min_context_tokens=2048, dataset_revision=None)))
        result = recommend_with_trace(request, catalog, platforms)
        assert result.response.status == "ready"
        payload = dict(note="Synthetic preview only. No real device/model measurements or execution.",
                       request=request.model_dump(mode="json"), catalog=catalog.model_dump(mode="json"),
                       response=result.response.model_dump(mode="json"), trace=result.trace)
        destination = ROOT / "fixtures/rec08" / (name+".json")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
