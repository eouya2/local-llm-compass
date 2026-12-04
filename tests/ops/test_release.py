import json
from pathlib import Path
import re

import pytest

import compose_ops as ops
import release
from conftest import FakeCompose

ROOT = Path(__file__).resolve().parents[2]
COMMIT = "1" * 40
REPORT = """| suite | result | last summary line |
| --- | --- | --- |
| agent | PASS | 1 passed |
| contract | PASS | 1 passed |
| backend | PASS | 1 passed |
| recommendation | PASS | 1 passed |
| web | PASS | Tests 1 passed |
| integration | PASS | 1 passed |

source_commit {commit} worktree {worktree} on Darwin arm64, 2026-11-16T00:00:00Z
"""


@pytest.mark.parametrize("version", ["1.0.0", "0.9.0-rc.1", "1.2.3-alpha.0+build.7"])
def test_semver_accepts(version):
    assert release.SEMVER.fullmatch(version)


@pytest.mark.parametrize("version", ["1.0", "v1.0.0", "01.0.0", "1.0.0-01", "1.0.0-", "1.0.0+"])
def test_semver_rejects(version):
    assert not release.SEMVER.fullmatch(version)


def gate(text=REPORT, commit=COMMIT, worktree="clean"):
    return release.gate_status(release.parse_gate_report(text.format(commit=COMMIT, worktree=worktree)), commit)


def test_gate_passes_only_all_suites_on_the_same_clean_commit():
    assert gate()["status"] == "PASSED"
    assert gate(worktree="dirty")["reasons"] == ["tests ran on a modified worktree"]
    assert gate(commit="2" * 40)["status"] == "FAILED"
    assert gate(REPORT.replace("| web | PASS", "| web | FAIL"))["reasons"] == ["suite web: FAIL"]
    assert gate(REPORT.replace("| integration | PASS | 1 passed |\n", ""))["reasons"] == ["suite integration: not run"]
    assert gate("no summary")["status"] == "FAILED"


def test_build_without_a_passing_gate_is_refused_before_building(tmp_path):
    with pytest.raises(ops.OpsError, match="release gate failed: no test-local summary"):
        release.build_export(ROOT, COMMIT, "0", "1.0.0", tmp_path / "out")
    report = tmp_path / "summary.md"
    report.write_text(REPORT.format(commit=COMMIT, worktree="clean").replace("| backend | PASS", "| backend | FAIL"))
    with pytest.raises(ops.OpsError, match="suite backend: FAIL"):
        release.build_export(ROOT, COMMIT, "0", "1.0.0", tmp_path / "out", gate_report=report)
    assert not (tmp_path / "out").exists()


def test_build_rejects_a_non_semver_version(tmp_path):
    with pytest.raises(ops.OpsError, match="not a semantic version"):
        release.build(ROOT, "1.0", tmp_path)


def write_migrations(directory, pairs):
    directory.mkdir(exist_ok=True)
    for index, (revision, parent) in enumerate(pairs):
        down = "None" if parent is None else f'"{parent}"'
        (directory / f"{index:04d}.py").write_text(f'revision = "{revision}"\ndown_revision = {down}\n')
    return directory


def test_migration_chain_orders_revisions_and_rejects_branches(tmp_path):
    assert release.migration_chain(write_migrations(tmp_path / "a", [("c", "b"), ("a", None), ("b", "a")])) == ["a", "b", "c"]
    with pytest.raises(ops.OpsError, match="branches"):
        release.migration_chain(write_migrations(tmp_path / "b", [("a", None), ("b", "a"), ("c", "a")]))
    with pytest.raises(ops.OpsError, match="one chain"):
        release.migration_chain(write_migrations(tmp_path / "c", [("a", None), ("x", "missing")]))


def test_repository_migrations_form_one_chain():
    chain = release.migration_chain(ROOT / "backend/migrations/versions")
    assert chain[0] == "0001_core" and len(chain) == len(list((ROOT / "backend/migrations/versions").glob("*.py")))


def evidence_source(tmp_path, skip=()):
    for platform in release.PLATFORMS:
        for path in platform["evidence"].values():
            if path not in skip:
                (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
                (tmp_path / path).write_text("{}")
    return tmp_path


def test_platform_matrix_separates_required_measured_and_not_tested(tmp_path):
    training = [path for platform in release.PLATFORMS if platform["id"] == "nvidia-cuda-training"
                for path in platform["evidence"].values()]
    rows = {row["id"]: row for row in release.platform_matrix(evidence_source(tmp_path, skip=training))}
    assert rows["cpu-inference"]["status"] == "VERIFIED"
    assert rows["apple-mlx-inference"]["status"] == "MEASURED"
    assert rows["nvidia-cuda-training"]["status"] == "NOT_TESTED" and not rows["nvidia-cuda-training"]["measured_on"]
    assert rows["nvidia-cuda-training"]["not_tested"] == ["discrete x86_64 NVIDIA GPU (e.g. RTX) LoRA/QLoRA"]
    assert rows["nvidia-card-vllm"]["status"] == "NOT_TESTED" and not rows["nvidia-card-vllm"]["measured_on"]
    assert rows["amd-intel-gpu"]["status"] == "UNSUPPORTED"


def test_platform_matrix_blocks_a_release_without_cpu_evidence(tmp_path):
    with pytest.raises(ops.OpsError, match="required platform cpu-inference"):
        release.platform_matrix(evidence_source(tmp_path, skip=("docs/evidence/hw05/MODEL_MATRIX_M5.json",
                                                                "docs/evidence/hw05/MODEL_MATRIX_WSL2.json")))


def test_repository_matrix_reports_cuda_training_only_where_measured():
    rows = {row["id"]: row for row in release.platform_matrix(ROOT)}
    assert rows["cpu-inference"]["status"] == "VERIFIED"
    assert all("x86_64" not in item["hardware"] for item in rows["nvidia-cuda-training"]["measured_on"])


def test_release_compose_runs_released_images_without_build():
    images = {"web": "local-llm-compass-web:1.0.0", "api": "local-llm-compass-api:1.0.0"}
    text = release.release_compose((ROOT / "compose.yml").read_text(), images)
    assert "build:" not in text and "additional_contexts" not in text
    for service, image in images.items():
        block = re.search(rf"^  {service}:\n((?:    .*\n|\n)+)", text, re.MULTILINE)[1]
        assert f"    image: {image}\n    pull_policy: never\n" in block
    assert "image: postgres:17-alpine" in text and "postgres_data:/var/lib/postgresql/data" in text
    assert set(release.relative_paths(text)) == {"config/rec08-cpu-inputs.demo.json", "datasets",
                                                 "config/model-discovery.json"}


def test_release_compose_requires_every_built_service():
    with pytest.raises(ops.OpsError, match="no build block"):
        release.release_compose("services:\n  web:\n    image: x\n", {"web": "y"})


def make_bundle(tmp_path, gate_status="PASSED"):
    bundle = tmp_path / "bundle"
    (bundle / "agent/macos-arm64").mkdir(parents=True)
    (bundle / "images").mkdir()
    wheel = bundle / "agent/macos-arm64/dep.whl"
    wheel.write_bytes(b"wheel")
    (bundle / "images/api.tar").write_bytes(b"image")
    (bundle / "compose.yml").write_text("services: {}\n")
    manifest = {"schema_version": release.SCHEMA, "version": "1.0.0", "release_gate": {"status": gate_status},
                "source": {"commit": COMMIT}, "database": {"alembic_head": "0013_x"},
                "images": {"api": {"tag": "local-llm-compass-api:1.0.0", "id": "sha256:1", "file": "images/api.tar"}},
                "agent_packages": {"targets": {"macos-arm64": [{"path": "macos-arm64/dep.whl",
                                                                "checksum": ops.sha256_file(wheel)}]}}}
    manifest["files"] = release.bundle_files(bundle)
    (bundle / "release-manifest.json").write_text(json.dumps(manifest))
    (bundle / "SHA256SUMS").write_text(release.sha256sums(bundle, manifest["files"]))
    return bundle


def test_verify_accepts_an_intact_bundle_and_ignores_bytecode(tmp_path):
    bundle = make_bundle(tmp_path)
    (bundle / "scripts/__pycache__").mkdir(parents=True)
    (bundle / "scripts/__pycache__/x.pyc").write_bytes(b"")
    assert release.verify_bundle(bundle)["version"] == "1.0.0"


@pytest.mark.parametrize("tamper,message", [
    (lambda b: (b / "images/api.tar").write_bytes(b"imagf"), "images/api.tar: checksum mismatch"),
    (lambda b: (b / "agent/macos-arm64/dep.whl").unlink(), "dep.whl: missing"),
    (lambda b: (b / "agent/macos-arm64/evil.whl").write_bytes(b"x"), "evil.whl: not in the manifest"),
    (lambda b: (b / "SHA256SUMS").write_text("0" * 64 + "  compose.yml\n"), "SHA256SUMS does not match"),
])
def test_verify_refuses_a_tampered_bundle(tmp_path, tamper, message):
    bundle = make_bundle(tmp_path)
    tamper(bundle)
    with pytest.raises(ops.OpsError, match=message):
        release.verify_bundle(bundle)


def test_verify_refuses_agent_checksum_drift_even_with_consistent_file_list(tmp_path):
    bundle = make_bundle(tmp_path)
    manifest = json.loads((bundle / "release-manifest.json").read_text())
    manifest["agent_packages"]["targets"]["macos-arm64"][0]["checksum"] = "sha256:" + "0" * 64
    (bundle / "release-manifest.json").write_text(json.dumps(manifest))
    (bundle / "SHA256SUMS").write_text(release.sha256sums(bundle, manifest["files"]))
    with pytest.raises(ops.OpsError, match="agent package macos-arm64/dep.whl"):
        release.verify_bundle(bundle)


@pytest.fixture
def docker(monkeypatch):
    calls = []
    monkeypatch.setattr(ops, "run", lambda argv, **kwargs: calls.append(argv) or "")
    return calls


def test_install_refuses_a_tampered_bundle_before_any_docker_call(tmp_path, docker):
    bundle = make_bundle(tmp_path)
    (bundle / "images/api.tar").write_bytes(b"imagf")
    with pytest.raises(ops.OpsError, match="checksum mismatch"):
        release.install(bundle, "demo", tmp_path / "env")
    assert docker == []


def test_install_refuses_an_unverified_bundle_unless_allowed(tmp_path, docker, monkeypatch):
    bundle = make_bundle(tmp_path, gate_status="UNVERIFIED_STAGING")
    with pytest.raises(ops.OpsError, match="release gate is UNVERIFIED_STAGING"):
        release.install(bundle, "demo", tmp_path / "env")
    assert docker == []


def test_install_over_existing_data_requires_a_backup(tmp_path, docker, monkeypatch):
    target = FakeCompose(running=("db", "api"))
    monkeypatch.setattr(ops, "Compose", lambda *args: target)
    with pytest.raises(ops.OpsError, match="pass --backup-dir"):
        release.install(make_bundle(tmp_path), "demo", tmp_path / "env")
    assert docker == [] and target.calls == []


def test_install_refuses_an_image_whose_loaded_id_differs(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "run", lambda argv, **kwargs: "sha256:2\n" if "inspect" in argv else "")
    target = FakeCompose(running=(), volumes={})
    monkeypatch.setattr(ops, "Compose", lambda *args: target)
    with pytest.raises(ops.OpsError, match="loaded api image id sha256:2 != manifest sha256:1"):
        release.install(make_bundle(tmp_path), "demo", tmp_path / "env")
    assert target.calls == []


def upgrade_target(monkeypatch, loaded_id):
    target = FakeCompose(running=("db", "api"), volumes={"postgres_data": "demo_postgres_data"})
    monkeypatch.setattr(ops, "Compose", lambda *args: target)
    monkeypatch.setattr(ops, "run", lambda argv, **kwargs: loaded_id if "inspect" in argv else "")
    return target


def test_upgrade_starts_nothing_between_the_backup_and_the_new_version(tmp_path, volumes, monkeypatch):
    target = upgrade_target(monkeypatch, "sha256:1\n")
    result = release.install(make_bundle(tmp_path), "demo", tmp_path / "env", backup_dir=tmp_path / "backups")
    assert target.commands() == ["up", "stop", "pg_dump", "up"]  # db up, backup, then the new stack
    assert result["upgraded_from"] == "1.0.0" and result["backup"].startswith(str(tmp_path / "backups"))


def test_upgrade_restarts_the_previous_api_when_images_do_not_load(tmp_path, volumes, monkeypatch):
    target = upgrade_target(monkeypatch, "sha256:2\n")
    with pytest.raises(ops.OpsError, match="loaded api image id"):
        release.install(make_bundle(tmp_path), "demo", tmp_path / "env", backup_dir=tmp_path / "backups")
    assert target.commands() == ["up", "stop", "pg_dump", "start"] and target.running("api")


def test_release_notes_list_new_migrations_and_untested_platforms():
    manifest = {"version": "1.1.0", "tag": "v1.1.0", "source": {"commit": COMMIT, "commit_time": "t"},
                "release_gate": {"status": "PASSED", "reasons": []},
                "database": {"alembic_head": "b", "migrations": ["a", "b"]},
                "images": {"api": {"tag": "api:1.1.0", "id": "sha256:1"}},
                "platforms": [{"id": "nvidia-cuda-training", "support": "conditional", "status": "MEASURED",
                               "measured_on": [{"hardware": "GB10"}], "not_tested": ["RTX"]}],
                "known_limitations": ["unsigned"]}
    previous = {"version": "1.0.0", "source": {"commit": "2" * 40}, "database": {"alembic_head": "a", "migrations": ["a"]}}
    notes = release.release_notes(manifest, previous)
    assert "새 migration: `b`" in notes and "| nvidia-cuda-training | conditional | MEASURED | GB10 | RTX |" in notes
    assert "업데이트 지원 이전 버전: 1.0.0" in notes and "- unsigned" in notes
