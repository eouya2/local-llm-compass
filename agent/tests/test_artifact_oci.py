"""Synthetic local OCI byte fixtures; these never demonstrate runnable images."""

import hashlib
import json
from copy import deepcopy

import pytest

from compass_agent.artifact_io import ReadBudget
from compass_agent.artifact_oci import _Inspector, inspect_oci_artifact
from compass_agent.planning_validation import MAX_INPUT_BYTES, PlanError

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
OCI_LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"
DOCKER_INDEX = "application/vnd.docker.distribution.manifest.list.v2+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
DOCKER_CONFIG = "application/vnd.docker.container.image.v1+json"
DOCKER_LAYER = "application/vnd.docker.image.rootfs.diff.tar.gzip"
ENVIRONMENT = {"kind": "oci_image", "platform": "linux/amd64"}


def encoded(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


class Layout:
    def __init__(self, tmp_path, *, docker=False, architecture="amd64", variant=None):
        self.path = tmp_path.resolve() / "image"
        self.path.mkdir()
        (self.path / "blobs" / "sha256").mkdir(parents=True)
        (self.path / "oci-layout").write_bytes(encoded({"imageLayoutVersion": "1.0.0"}))
        self.index_type = DOCKER_INDEX if docker else OCI_INDEX
        self.manifest_type = DOCKER_MANIFEST if docker else OCI_MANIFEST
        self.config_type = DOCKER_CONFIG if docker else OCI_CONFIG
        self.layer_type = DOCKER_LAYER if docker else OCI_LAYER
        self.layer = self.blob(b"synthetic opaque layer bytes; deliberately not executed", self.layer_type)
        self.configuration = {
            "architecture": architecture, "os": "linux",
            "rootfs": {"type": "layers", "diff_ids": ["sha256:" + "a" * 64]},
        }
        if variant is not None:
            self.configuration["variant"] = variant
        self.config = self.blob(encoded(self.configuration), self.config_type)
        self.manifest = {
            "schemaVersion": 2, "mediaType": self.manifest_type,
            "config": self.config, "layers": [self.layer],
        }
        self.root = self.blob(encoded(self.manifest), self.manifest_type)
        self.selected = [self.root, self.config, self.layer]
        self.publish()

    def blob_path(self, descriptor):
        return self.path / "blobs" / "sha256" / descriptor["digest"].split(":", 1)[1]

    def blob(self, content, media_type):
        descriptor = {
            "mediaType": media_type,
            "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
            "size": len(content),
        }
        self.blob_path(descriptor).write_bytes(content)
        return descriptor

    def publish(self, *, extra=()):
        catalog = {"schemaVersion": 2, "manifests": [self.root, *extra]}
        (self.path / "index.json").write_bytes(encoded(catalog))
        unique = {entry["digest"]: entry["size"] for entry in self.selected}
        self.artifact = {
            "id": "test-image", "kind": "image", "role": "runtime", "format": "oci",
            "source": "registry.example.invalid/synthetic@" + self.root["digest"],
            "checksum": self.root["digest"], "download_bytes": sum(unique.values()),
            "installed_bytes": 99999999,
        }

    def replace_manifest(self):
        self.root = self.blob(encoded(self.manifest), self.manifest_type)
        self.selected = [self.root, self.manifest["config"], *self.manifest["layers"]]
        self.publish()

    def replace_config(self):
        self.config = self.blob(encoded(self.configuration), self.config_type)
        self.manifest["config"] = self.config
        self.replace_manifest()

    def wrap(self, *, extras=(), platform=True):
        child = deepcopy(self.root)
        if platform:
            child["platform"] = {
                "os": self.configuration["os"], "architecture": self.configuration["architecture"],
            }
            if "variant" in self.configuration:
                child["platform"]["variant"] = self.configuration["variant"]
        self.root = self.blob(encoded({
            "schemaVersion": 2, "mediaType": self.index_type, "manifests": [child, *extras],
        }), self.index_type)
        self.selected.append(self.root)
        self.publish()

    def inspect(self, *, environment=None, budget=None, path=None):
        return inspect_oci_artifact(
            self.artifact, path or self.path,
            runtime_environment=environment or ENVIRONMENT,
            budget=budget or ReadBudget(),
        )


def expect_error(layout, code, **kwargs):
    with pytest.raises(PlanError) as caught:
        layout.inspect(**kwargs)
    assert caught.value.code == code
    assert str(layout.path) not in str(caught.value)


@pytest.mark.parametrize("docker", [False, True])
@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("architecture", ["amd64", "arm64"])
def test_direct_and_indexed_images_are_read_only(tmp_path, docker, indexed, architecture):
    layout = Layout(tmp_path, docker=docker, architecture=architecture)
    if indexed:
        layout.wrap()
    before = {path.relative_to(layout.path): path.read_bytes()
              for path in layout.path.rglob("*") if path.is_file()}
    result = layout.inspect(environment={"kind": "oci_image", "platform": "linux/" + architecture})
    after = {path.relative_to(layout.path): path.read_bytes()
             for path in layout.path.rglob("*") if path.is_file()}
    assert after == before
    assert result["checksum"] == layout.root["digest"]
    assert result["size_bytes"] == layout.artifact["download_bytes"]
    assert result["blob_count"] == (4 if indexed else 3)
    assert result["platform"] == "linux/" + architecture
    assert "installed_bytes" not in result
    assert "oci_runtime_execution_not_verified" in result["checks"]
    assert "oci_gpu_compatibility_not_verified" in result["checks"]
    assert "oci_python_packages_not_verified" in result["checks"]
    assert "oci_diff_id_content_not_verified" in result["checks"]
    assert "oci_installed_size_not_verified" in result["checks"]
    assert str(layout.path) not in json.dumps(result)


def test_unselected_platform_blob_is_not_required(tmp_path):
    layout = Layout(tmp_path)
    missing = {"mediaType": OCI_MANIFEST, "digest": "sha256:" + "b" * 64,
               "size": 500, "platform": {"os": "linux", "architecture": "arm64"}}
    layout.wrap(extras=[missing])
    assert layout.inspect()["blob_count"] == 4


def test_inspected_unselected_index_bytes_are_not_download_bytes(tmp_path):
    layout = Layout(tmp_path)
    missing = {"mediaType": OCI_MANIFEST, "digest": "sha256:" + "b" * 64,
               "size": 500, "platform": {"os": "linux", "architecture": "arm64"}}
    other = layout.blob(encoded({"schemaVersion": 2, "mediaType": OCI_INDEX,
                                 "manifests": [missing]}), OCI_INDEX)
    layout.wrap(extras=[other])
    result = layout.inspect()
    assert result["blob_count"] == 4
    assert result["size_bytes"] == layout.artifact["download_bytes"]


def test_repeated_layers_count_unique_bytes_only(tmp_path):
    layout = Layout(tmp_path)
    layout.configuration["rootfs"]["diff_ids"] *= 2
    layout.manifest["layers"] *= 2
    layout.replace_config()
    assert layout.inspect()["blob_count"] == 3


def test_empty_image_layers_are_valid(tmp_path):
    layout = Layout(tmp_path)
    layout.configuration["rootfs"]["diff_ids"] = []
    layout.manifest["layers"] = []
    layout.replace_config()
    assert layout.inspect()["blob_count"] == 2


@pytest.mark.parametrize("blob_name", ["root", "config", "layer"])
def test_corrupted_blob_is_rejected(tmp_path, blob_name):
    layout = Layout(tmp_path)
    path = layout.blob_path(getattr(layout, blob_name))
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    expect_error(layout, "artifact_checksum_mismatch")


@pytest.mark.parametrize("blob_name", ["root", "config", "layer"])
def test_missing_blob_is_reported(tmp_path, blob_name):
    layout = Layout(tmp_path)
    layout.blob_path(getattr(layout, blob_name)).unlink()
    with pytest.raises(FileNotFoundError):
        layout.inspect()


@pytest.mark.parametrize("blob_name", ["root", "config", "layer"])
def test_blob_size_mismatch_is_rejected(tmp_path, blob_name):
    layout = Layout(tmp_path)
    with layout.blob_path(getattr(layout, blob_name)).open("ab") as handle:
        handle.write(b"extra")
    expect_error(layout, "artifact_size_mismatch")


def test_oversized_json_blob_is_rejected_before_parsing(tmp_path):
    layout = Layout(tmp_path)
    layout.root = layout.blob(b" " * (MAX_INPUT_BYTES + 1), OCI_MANIFEST)
    layout.selected = [layout.root]
    layout.publish()
    expect_error(layout, "input_too_large")


def test_download_bytes_must_match_unique_selected_blobs(tmp_path):
    layout = Layout(tmp_path)
    layout.artifact["download_bytes"] += 1
    expect_error(layout, "artifact_size_mismatch")


@pytest.mark.parametrize("os,architecture", [("windows", "amd64"), ("linux", "arm64")])
def test_direct_config_platform_must_match_target(tmp_path, os, architecture):
    layout = Layout(tmp_path)
    layout.configuration.update(os=os, architecture=architecture)
    layout.replace_config()
    expect_error(layout, "oci_platform_mismatch")


def test_index_declared_target_must_match_config(tmp_path):
    layout = Layout(tmp_path)
    layout.configuration["architecture"] = "arm64"
    layout.replace_config()
    layout.configuration["architecture"] = "amd64"  # Descriptor lies; blob remains arm64.
    layout.wrap()
    expect_error(layout, "oci_platform_mismatch")


def test_index_without_target_is_rejected(tmp_path):
    layout = Layout(tmp_path, architecture="arm64")
    layout.wrap()
    expect_error(layout, "oci_platform_missing")


def test_index_manifest_without_platform_is_not_guessed(tmp_path):
    layout = Layout(tmp_path)
    layout.wrap(platform=False)
    expect_error(layout, "oci_platform_missing")


def test_duplicate_target_is_ambiguous(tmp_path):
    layout = Layout(tmp_path)
    duplicate = deepcopy(layout.root)
    duplicate["platform"] = {"os": "linux", "architecture": "amd64"}
    layout.wrap(extras=[duplicate])
    expect_error(layout, "oci_ambiguous_platform")


def test_explicit_single_arm_variant_matches_config(tmp_path):
    layout = Layout(tmp_path, architecture="arm64", variant="v8")
    layout.wrap()
    assert layout.inspect(environment={"kind": "oci_image", "platform": "linux/arm64"})[
        "platform"] == "linux/arm64"


def test_arm_variant_selection_never_guesses(tmp_path):
    layout = Layout(tmp_path, architecture="arm64", variant="v8")
    other = {"mediaType": OCI_MANIFEST, "digest": "sha256:" + "b" * 64, "size": 100,
             "platform": {"os": "linux", "architecture": "arm64", "variant": "v9"}}
    layout.wrap(extras=[other])
    expect_error(layout, "oci_ambiguous_platform",
                 environment={"kind": "oci_image", "platform": "linux/arm64"})


def test_variant_descriptor_must_agree_with_config(tmp_path):
    layout = Layout(tmp_path, architecture="arm64", variant="v8")
    layout.configuration["variant"] = "v9"
    layout.wrap()
    expect_error(layout, "oci_platform_mismatch",
                 environment={"kind": "oci_image", "platform": "linux/arm64"})


@pytest.mark.parametrize("depth", [1, 4])
def test_bounded_nested_indexes_are_supported(tmp_path, depth):
    layout = Layout(tmp_path)
    for _ in range(depth):
        layout.wrap()
    assert layout.inspect()["blob_count"] == 3 + depth


def test_index_depth_is_bounded(tmp_path):
    layout = Layout(tmp_path)
    for _ in range(5):
        layout.wrap()
    expect_error(layout, "oci_index_depth_limit")


def test_graph_cycle_guard_without_forging_sha256_fixed_point(tmp_path, monkeypatch):
    # A real self-referential SHA256 blob is infeasible to synthesize. Exercise only
    # graph traversal with a stub document, not a fake successful integrity check.
    inspector = _Inspector(tmp_path.resolve(), ReadBudget(), "linux/amd64")
    descriptor = {"mediaType": OCI_INDEX, "digest": "sha256:" + "a" * 64, "size": 1}
    monkeypatch.setattr(inspector, "_document", lambda _descriptor: {"manifests": [descriptor]})
    with pytest.raises(PlanError, match="^oci_graph_cycle$"):
        inspector._select(descriptor)


def test_descriptor_count_is_bounded(tmp_path):
    layout = Layout(tmp_path)
    extra = {"mediaType": OCI_MANIFEST, "digest": "sha256:" + "b" * 64, "size": 1,
             "platform": {"os": "linux", "architecture": "arm64"}}
    layout.wrap(extras=[extra] * 128)
    expect_error(layout, "oci_descriptor_limit")


@pytest.mark.parametrize("change", [{"size": 1}, {"mediaType": DOCKER_MANIFEST},
                                    {"platform": {"os": "linux", "architecture": "arm64"}}])
def test_conflicting_duplicate_descriptors_are_rejected(tmp_path, change):
    layout = Layout(tmp_path)
    duplicate = deepcopy(layout.root)
    duplicate["platform"] = {"os": "linux", "architecture": "amd64"}
    duplicate.update(change)
    layout.wrap(extras=[duplicate])
    expect_error(layout, "oci_conflicting_descriptor")


@pytest.mark.parametrize("digest", ["sha512:" + "a" * 128, "sha256:../outside",
                                   "sha256:" + "A" * 64])
def test_unsupported_or_unsafe_digests_are_rejected(tmp_path, digest):
    layout = Layout(tmp_path)
    layout.root["digest"] = digest
    layout.publish()
    expect_error(layout, "oci_unsupported_digest")


@pytest.mark.parametrize("where", ["root", "config", "layer"])
def test_unsupported_media_types_are_rejected(tmp_path, where):
    layout = Layout(tmp_path)
    getattr(layout, where)["mediaType"] = "application/octet-stream"
    if where == "root":
        layout.publish()
    else:
        layout.replace_manifest()
    expect_error(layout, "oci_unsupported_media_type")


@pytest.mark.parametrize("where", ["root", "config", "layer"])
def test_external_blob_urls_are_never_followed(tmp_path, where):
    layout = Layout(tmp_path)
    getattr(layout, where)["urls"] = ["https://example.invalid/private"]
    if where == "root":
        layout.publish()
    else:
        layout.replace_manifest()
    expect_error(layout, "oci_external_blob_unsupported")


@pytest.mark.parametrize("value", [None, {}, {"type": "not-layers", "diff_ids": []},
                                   {"type": "layers", "diff_ids": []},
                                   {"type": "layers", "diff_ids": [123]}])
def test_invalid_rootfs_is_rejected(tmp_path, value):
    layout = Layout(tmp_path)
    layout.configuration["rootfs"] = value
    layout.replace_config()
    code = "oci_unsupported_digest" if isinstance(value, dict) and value.get("diff_ids") == [123] \
        else "oci_invalid_rootfs"
    expect_error(layout, code)


def test_pinned_source_and_checksum_must_agree(tmp_path):
    layout = Layout(tmp_path)
    layout.artifact["source"] = "registry.example.invalid/synthetic@sha256:" + "c" * 64
    expect_error(layout, "oci_pinned_root_mismatch")


def test_pinned_digest_must_be_in_layout_catalog(tmp_path):
    layout = Layout(tmp_path)
    layout.artifact["checksum"] = "sha256:" + "c" * 64
    layout.artifact["source"] = "registry.example.invalid/synthetic@" + layout.artifact["checksum"]
    expect_error(layout, "oci_pinned_root_missing")


def test_duplicate_pinned_roots_are_rejected(tmp_path):
    layout = Layout(tmp_path)
    layout.publish(extra=[layout.root])
    expect_error(layout, "oci_ambiguous_root")


def test_layout_version_must_be_supported(tmp_path):
    layout = Layout(tmp_path)
    (layout.path / "oci-layout").write_bytes(encoded({"imageLayoutVersion": "2.0.0"}))
    expect_error(layout, "oci_layout_version_unsupported")


@pytest.mark.parametrize("payload,code", [
    (b'{"schemaVersion":2,"schemaVersion":2}', "duplicate_json_key"),
    (b'{"schemaVersion":NaN}', "non_finite_number"),
    (b'\xff', "invalid_json"),
    (b'[]', "oci_invalid_document"),
])
def test_layout_json_is_strict(tmp_path, payload, code):
    layout = Layout(tmp_path)
    (layout.path / "index.json").write_bytes(payload)
    expect_error(layout, code)


@pytest.mark.parametrize("relative", ["oci-layout", "index.json", "blobs", "blobs/sha256",
                                      "layer"])
def test_layout_links_are_rejected(tmp_path, relative):
    layout = Layout(tmp_path)
    path = layout.blob_path(layout.layer) if relative == "layer" else layout.path / relative
    target = tmp_path.resolve() / "outside"
    path.rename(target)
    path.symlink_to(target, target_is_directory=target.is_dir())
    with pytest.raises(PlanError):
        layout.inspect()


def test_symlink_layout_root_is_rejected(tmp_path):
    layout = Layout(tmp_path)
    link = tmp_path.resolve() / "linked-image"
    link.symlink_to(layout.path, target_is_directory=True)
    expect_error(layout, "oci_unsafe_path", path=link)


def test_parent_traversal_is_rejected(tmp_path):
    layout = Layout(tmp_path)
    expect_error(layout, "oci_unsafe_path", path=layout.path / ".." / "image")


def test_nonregular_layer_is_rejected_without_opening_fifo(tmp_path):
    import os

    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO fixture requires POSIX")
    layout = Layout(tmp_path)
    path = layout.blob_path(layout.layer)
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(PlanError):
        layout.inspect()


def test_global_read_budget_is_enforced(tmp_path):
    layout = Layout(tmp_path)
    budget = ReadBudget(limit_bytes=16)
    expect_error(layout, "inspection_budget_exceeded", budget=budget)
    assert budget.consumed <= 16


def test_missing_runtime_metadata_is_not_invented(tmp_path):
    layout = Layout(tmp_path)
    with pytest.raises(PlanError, match="^artifact_metadata_missing$"):
        inspect_oci_artifact(layout.artifact, layout.path, runtime_environment=None,
                             budget=ReadBudget())


@pytest.mark.parametrize("platform", ["windows/amd64", "linux/arm/v7", "linux/arm64/v8", None])
def test_unsupported_runtime_platform_is_explicit(tmp_path, platform):
    layout = Layout(tmp_path)
    expect_error(layout, "oci_unsupported_platform",
                 environment={"kind": "oci_image", "platform": platform})


@pytest.mark.parametrize("size", [True, -1, 1.5, "10", None])
def test_descriptor_sizes_are_nonnegative_integers(tmp_path, size):
    layout = Layout(tmp_path)
    layout.root["size"] = size
    # Keep artifact metadata valid while corrupting only the layout descriptor.
    (layout.path / "index.json").write_bytes(encoded({
        "schemaVersion": 2, "manifests": [layout.root],
    }))
    expect_error(layout, "oci_invalid_descriptor")


@pytest.mark.parametrize("media", [[], {}, None, 2, "application/octet-stream"])
def test_catalog_media_type_errors_are_sanitized(tmp_path, media):
    layout = Layout(tmp_path)
    (layout.path / "index.json").write_bytes(encoded({
        "schemaVersion": 2, "mediaType": media, "manifests": [layout.root],
    }))
    expect_error(layout, "oci_invalid_index")


@pytest.mark.parametrize("change", [{"schemaVersion": True}, {"schemaVersion": 1},
                                   {"mediaType": OCI_INDEX}, {"mediaType": []}])
def test_manifest_schema_and_descriptor_media_type_must_agree(tmp_path, change):
    layout = Layout(tmp_path)
    layout.manifest.update(change)
    layout.replace_manifest()
    expect_error(layout, "oci_invalid_document")


@pytest.mark.parametrize("platform", [None, [], {}, {"os": "linux"},
                                      {"os": "linux", "architecture": "amd64", "variant": ""}])
def test_invalid_descriptor_platform_is_sanitized(tmp_path, platform):
    layout = Layout(tmp_path)
    layout.root["platform"] = platform
    layout.publish()
    expect_error(layout, "oci_invalid_platform")


def test_large_layer_is_hashed_with_bounded_reads(tmp_path):
    layout = Layout(tmp_path)
    layout.layer = layout.blob(b"x" * (9 * 1024 * 1024), OCI_LAYER)
    layout.manifest["layers"] = [layout.layer]
    layout.replace_manifest()
    assert layout.inspect()["size_bytes"] == layout.artifact["download_bytes"]


def test_layer_bytes_consume_global_budget(tmp_path):
    layout = Layout(tmp_path)
    layout.layer = layout.blob(b"x" * (2 * 1024 * 1024), OCI_LAYER)
    layout.manifest["layers"] = [layout.layer]
    layout.replace_manifest()
    expect_error(layout, "inspection_budget_exceeded",
                 budget=ReadBudget(limit_bytes=1024 * 1024))


def test_wrong_environment_kind_is_not_oci(tmp_path):
    layout = Layout(tmp_path)
    expect_error(layout, "runtime_environment_mismatch",
                 environment={"kind": "python_wheels", "platform": "linux/amd64"})
