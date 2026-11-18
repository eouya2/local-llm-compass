"""Read-only synthetic controls for the current release's REC-owned review requests."""
import json
from pathlib import Path
import sys

work = Path(__file__).resolve().parent
project = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(project / "recommendation"), str(project / "recommendation/tests")]
from test_rec04_qlora_memory import payload, parse, bind  # noqa: E402
from rec04_qlora_memory import estimate  # noqa: E402
from test_rec08_calculator_policy import scenario, select, entry, GIB  # noqa: E402

results = {}
for name, changes in (
    ("nf4_without_double_with_nested", {"double_quantization": False}),
    ("int8_with_double", {"double_quantization": True}),
    ("mlx_affine_with_nested", {}),
):
    fixture = {"nf4_without_double_with_nested": "cuda-4bit", "int8_with_double": "cuda-8bit",
               "mlx_affine_with_nested": "mlx-4bit"}[name]
    value = payload(fixture)
    value["model"].update(changes)
    result = estimate(bind(value))
    results[name] = {"status": result.status, "quant_metadata": result.components_bytes["quant_metadata"]}
    assert result.status == "fits"
value = payload()
value["allocation"]["configuration_checksum"] = "sha256:" + "0" * 64
value["allocation"]["assumptions"] = ["REJECTED_POLICY_SENTINEL"]
result = estimate(parse(value))
results["rejected_allocation"] = {"status": result.status, "policy_revision": result.policy_revision,
                                  "retains_assumptions": "REJECTED_POLICY_SENTINEL" in result.assumptions}
assert result.status == "needs_information" and results["rejected_allocation"]["retains_assumptions"]
raw, identifier = scenario("borrowed", status="does_not_fit", required=GIB)
result = select(raw)
trace = entry(result, identifier)
results["does_not_fit_with_target_pool_in_budget"] = {
    "selected_rejected_id": result.response.selected.candidate_id == identifier,
    "calculator": trace["calculator"], "disposition": trace["disposition"]}
assert results["does_not_fit_with_target_pool_in_budget"]["selected_rejected_id"]
value = payload()
value["hardware"]["host_pool"]["available_bytes"] = 1001
calculated = estimate(parse(value))
assert calculated.status == "does_not_fit"
assert calculated.pools[0].required_bytes < calculated.pools[0].budget_bytes
assert calculated.pools[1].required_bytes > calculated.pools[1].budget_bytes
raw, identifier = scenario("borrowed", status=calculated.status, required=calculated.pools[0].required_bytes)
raw["catalog"]["candidates"][0]["calculator"]["calculator"] = "rec04_qlora_memory"
result = select(raw)
results["rec04_host_deficit_projected_to_rec08_policy"] = {
    "calculator_status": calculated.status,
    "target_pool": calculated.pools[0].model_dump(), "host_pool": calculated.pools[1].model_dump(),
    "selected": result.response.selected.candidate_id == identifier,
    "trace": entry(result, identifier)["calculator"],
    "scope": "Synthetic REC-04 result -> REC-08 policy projection; no product training execution"}
assert results["rec04_host_deficit_projected_to_rec08_policy"]["selected"]
path = work / "rec-controls.json"
path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(results, ensure_ascii=False, indent=2))
