"""Bounded OCI-layout byte inspection, without extraction or runtime execution."""

from __future__ import annotations

import re
import stat
from pathlib import Path

from .artifact_io import hash_stream, json_stream, open_regular
from .planning_validation import MAX_INPUT_BYTES, PlanError

_INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
_MANIFEST_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
_CONFIG_TYPES = {
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json",
}
_LAYER_TYPES = {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.oci.image.layer.v1.tar+zstd",
    "application/vnd.oci.image.layer.nondistributable.v1.tar",
    "application/vnd.oci.image.layer.nondistributable.v1.tar+gzip",
    "application/vnd.oci.image.layer.nondistributable.v1.tar+zstd",
    "application/vnd.docker.image.rootfs.diff.tar",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
    "application/vnd.docker.image.rootfs.foreign.diff.tar.gzip",
}
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_MAX_DESCRIPTORS = 128
_MAX_INDEX_DEPTH = 4


def _digest(value):
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise PlanError("oci_unsupported_digest")
    return value


def _platform(value):
    if not isinstance(value, dict):
        raise PlanError("oci_invalid_platform")
    if any(not isinstance(value.get(key), str) or not value[key]
           for key in ("os", "architecture")):
        raise PlanError("oci_invalid_platform")
    if "variant" in value and (not isinstance(value["variant"], str) or not value["variant"]):
        raise PlanError("oci_invalid_platform")
    return value["os"], value["architecture"], value.get("variant")


class _Inspector:
    def __init__(self, path, budget, target):
        # Do not resolve(): resolving would silently follow a supplied symlink.
        self.path = Path(path).absolute()
        if ".." in self.path.parts:
            raise PlanError("oci_unsafe_path")
        self.budget = budget
        self.target = tuple(target.split("/"))
        self.facts = {}
        self.platforms = {}
        self.verified = {}
        self.documents = {}
        self.descriptor_count = 0
        self.directories = {}

    def _directories(self, path):
        for directory in reversed(path.parent.parents):
            self._directory(directory)
        self._directory(path.parent)

    def _directory(self, path):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise PlanError("oci_unsafe_path")
        identity = info.st_dev, info.st_ino
        previous = self.directories.setdefault(path, identity)
        if previous != identity:
            raise PlanError("artifact_changed_during_inspection")

    def _layout_json(self, name):
        path = self.path / name
        self._directories(path)
        with open_regular(path, self.budget) as stream:
            value = json_stream(stream)
        self._directories(path)
        if not isinstance(value, dict):
            raise PlanError("oci_invalid_document")
        return value

    def _descriptor(self, value, allowed):
        self.descriptor_count += 1
        if self.descriptor_count > _MAX_DESCRIPTORS:
            raise PlanError("oci_descriptor_limit")
        if not isinstance(value, dict):
            raise PlanError("oci_invalid_descriptor")
        digest = _digest(value.get("digest"))
        size = value.get("size")
        media = value.get("mediaType")
        if type(size) is not int or size < 0:
            raise PlanError("oci_invalid_descriptor")
        if not isinstance(media, str) or media not in allowed:
            raise PlanError("oci_unsupported_media_type")
        if "urls" in value and value["urls"] != []:
            raise PlanError("oci_external_blob_unsupported")
        platform = _platform(value["platform"]) if "platform" in value else None
        facts = size, media
        if digest in self.facts and self.facts[digest] != facts:
            raise PlanError("oci_conflicting_descriptor")
        self.facts[digest] = facts
        if platform is not None:
            if digest in self.platforms and self.platforms[digest] != platform:
                raise PlanError("oci_conflicting_descriptor")
            self.platforms[digest] = platform
        return digest, platform

    def _blob(self, descriptor, *, document=False):
        digest = descriptor["digest"]
        if digest in self.verified:
            return self.documents.get(digest)
        path = self.path / "blobs" / "sha256" / digest.split(":", 1)[1]
        self._directories(path)
        with open_regular(path, self.budget) as stream:
            if stream.size != descriptor["size"]:
                raise PlanError("artifact_size_mismatch")
            if document and stream.size > MAX_INPUT_BYTES:
                raise PlanError("input_too_large")
            measured, size = hash_stream(stream, expected_size=descriptor["size"])
            if measured != digest:
                raise PlanError("artifact_checksum_mismatch")
            value = None
            if document:
                stream.seek(0)
                value = json_stream(stream)
                if not isinstance(value, dict):
                    raise PlanError("oci_invalid_document")
        self._directories(path)
        self.verified[digest] = size
        if document:
            self.documents[digest] = value
        return value

    def _document(self, descriptor):
        value = self._blob(descriptor, document=True)
        if (type(value.get("schemaVersion")) is not int or value["schemaVersion"] != 2
                or value.get("mediaType", descriptor["mediaType"]) != descriptor["mediaType"]):
            raise PlanError("oci_invalid_document")
        return value

    def _entries(self, value):
        entries = value.get("manifests")
        if not isinstance(entries, list) or not entries:
            raise PlanError("oci_invalid_index")
        for entry in entries:
            self._descriptor(entry, _INDEX_TYPES | _MANIFEST_TYPES)
        return entries

    def _select(self, descriptor, *, depth=0, active=frozenset(), inherited=None):
        digest = descriptor["digest"]
        if digest in active:
            raise PlanError("oci_graph_cycle")
        declared = _platform(descriptor["platform"]) if "platform" in descriptor else None
        if declared is not None and declared[:2] != self.target:
            return []
        if inherited is not None and declared is not None:
            if (inherited[:2] != declared[:2]
                    or (inherited[2] is not None and declared[2] is not None
                        and inherited[2] != declared[2])):
                raise PlanError("oci_platform_mismatch")
        platform = declared or inherited
        if inherited is not None and inherited[2] is not None and platform[2] is None:
            platform = inherited
        if descriptor["mediaType"] in _INDEX_TYPES:
            if depth >= _MAX_INDEX_DEPTH:
                raise PlanError("oci_index_depth_limit")
            value = self._document(descriptor)
            matches = []
            for entry in self._entries(value):
                matches.extend(self._select(entry, depth=depth + 1,
                                            active=active | {digest}, inherited=platform))
            return matches
        # Index entries must supply a platform (possibly inherited from an index).
        # A directly pinned manifest instead uses its authenticated config below.
        if depth and platform is None:
            raise PlanError("oci_platform_missing")
        return [(descriptor, platform, active | {digest})]

    def inspect(self, artifact):
        layout = self._layout_json("oci-layout")
        if layout.get("imageLayoutVersion") != "1.0.0":
            raise PlanError("oci_layout_version_unsupported")
        catalog = self._layout_json("index.json")
        catalog_media = catalog.get("mediaType", "application/vnd.oci.image.index.v1+json")
        if (type(catalog.get("schemaVersion")) is not int or catalog["schemaVersion"] != 2
                or not isinstance(catalog_media, str) or catalog_media not in _INDEX_TYPES):
            raise PlanError("oci_invalid_index")
        entries = self._entries(catalog)
        roots = [entry for entry in entries if entry["digest"] == artifact["checksum"]]
        if len(roots) != 1:
            raise PlanError("oci_pinned_root_missing" if not roots else "oci_ambiguous_root")
        matches = self._select(roots[0])
        if len(matches) != 1:
            raise PlanError("oci_platform_missing" if not matches else "oci_ambiguous_platform")
        selected, platform, selected_digests = matches[0]
        manifest = self._document(selected)
        config = manifest.get("config")
        self._descriptor(config, _CONFIG_TYPES)
        layers = manifest.get("layers")
        if not isinstance(layers, list):
            raise PlanError("oci_invalid_manifest")
        for layer in layers:
            self._descriptor(layer, _LAYER_TYPES)
        configuration = self._blob(config, document=True)
        actual = _platform(configuration)
        if actual[:2] != self.target or (platform is not None and platform[2] != actual[2]):
            raise PlanError("oci_platform_mismatch")
        rootfs = configuration.get("rootfs")
        if (not isinstance(rootfs, dict) or rootfs.get("type") != "layers"
                or not isinstance(rootfs.get("diff_ids"), list)
                or len(rootfs["diff_ids"]) != len(layers)):
            raise PlanError("oci_invalid_rootfs")
        for diff_id in rootfs["diff_ids"]:
            _digest(diff_id)
        selected_digests = selected_digests | {config["digest"]}
        for layer in layers:
            self._blob(layer)
            selected_digests = selected_digests | {layer["digest"]}
        size = sum(self.verified[digest] for digest in selected_digests)
        if size != artifact["download_bytes"]:
            raise PlanError("artifact_size_mismatch")
        for directory in tuple(self.directories):
            self._directory(directory)
        return {
            "checksum": artifact["checksum"],
            "size_bytes": size,
            "blob_count": len(selected_digests),
            "platform": "/".join(self.target),
            "checks": [
                "oci_layout_version_verified", "oci_pinned_root_verified",
                "oci_selected_blob_digests_verified", "oci_selected_blob_sizes_verified",
                "oci_target_config_verified", "oci_rootfs_diff_id_structure_verified",
                "oci_download_bytes_verified", "oci_layers_not_extracted",
                "oci_diff_id_content_not_verified", "oci_installed_size_not_verified",
                "oci_runtime_execution_not_verified", "oci_gpu_compatibility_not_verified",
                "oci_python_packages_not_verified",
            ],
        }


def inspect_oci_artifact(artifact, path, *, runtime_environment, budget):
    """Verify selected image graph bytes, not an installed filesystem or runnable image.

    ``download_bytes`` counts unique pinned/selected index, manifest, config and
    layer blobs, excluding the layout catalog and unselected platform subgraphs.
    Compressed-layer diff_ids are checked for shape only; no layer is unpacked.
    """
    if runtime_environment is None:
        raise PlanError("artifact_metadata_missing")
    if runtime_environment.get("kind") != "oci_image":
        raise PlanError("runtime_environment_mismatch")
    target = runtime_environment.get("platform")
    if not isinstance(target, str) or target not in {"linux/amd64", "linux/arm64"}:
        raise PlanError("oci_unsupported_platform")
    checksum = _digest(artifact.get("checksum"))
    source = artifact.get("source")
    if not isinstance(source, str) or "@" not in source or source.rsplit("@", 1)[1] != checksum:
        raise PlanError("oci_pinned_root_mismatch")
    return _Inspector(path, budget, target).inspect(artifact)
