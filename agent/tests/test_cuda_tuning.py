from compass_agent.owner_api import hardware_fingerprint, load_tuning, save_tuning


def report(total_gib, available_gib, driver):
    def fact(value):
        return {"status": "observed", "value": value}
    return {"gpu_inventory": {"devices": [
        {"vendor": fact("nvidia"), "model": fact("RTX 4060 Ti"), "driver_version": fact(driver),
         "memory_pool_ids": ["gpu-1-vram"]}]}, "memory": {"pools": [
             {"id": "gpu-1-vram", "kind": "dedicated_vram", "total_bytes": fact(total_gib << 30),
              "available_bytes": fact(available_gib << 30)}]}}


def test_saved_draft_on_wsl_survives_usage_changes_but_not_driver_or_vram_changes(tmp_path):
    measured = {"gguf-pin": {"coding": {"draft": True, "draft_tokens": 3, "speed": 40.0,
                                      "context": 2048, "label": "CUDA", "purpose": "coding"}}}
    save_tuning(tmp_path, hardware_fingerprint(report(16, 15, "572.61")), measured)
    assert load_tuning(tmp_path, hardware_fingerprint(report(16, 8, "572.61"))) == measured
    assert not load_tuning(tmp_path, hardware_fingerprint(report(8, 7, "572.61")))
    assert not load_tuning(tmp_path, hardware_fingerprint(report(16, 15, "580.80")))
