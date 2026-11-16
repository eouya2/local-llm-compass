"""Dependency-free identity of complete product CUDA training runtime bundles.

Copied byte-for-byte into distribution packages. Each recipe v1 is immutable under its own
profile id; the projection rules of one architecture never apply to the other's bytes.
"""
import hashlib
import json

PROFILE_X86_64 = "pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64"
PROFILE_AARCH64 = "pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64"
RUNTIME_PROJECTION = "cuda-training-runtime-projection-v1"
CUDA_TRAINING_CWD_POLICY = "private-empty-owner-0500-v1"

_PYTHON_EXCLUDED_ROOTS = (
    "python/lib/itcl4.3.8", "python/lib/thread3.0.6", "python/lib/tcl9",
    "python/lib/tcl9.0", "python/lib/tk9.0", "python/lib/python3.13/tkinter",
    "python/share/terminfo",
)
_PIP_WINDOWS_LAUNCHERS = tuple(
    "python/lib/python3.13/site-packages/pip/_vendor/distlib/" + name
    for name in ("t32.exe", "t64-arm.exe", "t64.exe", "w32.exe", "w64-arm.exe", "w64.exe"))
_SETUPTOOLS_WINDOWS_LAUNCHERS = (
    "setuptools/cli-32.exe", "setuptools/cli-64.exe", "setuptools/cli-arm64.exe", "setuptools/cli.exe",
    "setuptools/gui-32.exe", "setuptools/gui-64.exe", "setuptools/gui-arm64.exe", "setuptools/gui.exe",
)
_NVSHMEM_UNUSED_TRANSPORTS = tuple("nvidia/nvshmem/lib/" + name for name in (
    "nvshmem_bootstrap_mpi.so.3", "nvshmem_bootstrap_shmem.so.3", "nvshmem_bootstrap_pmix.so.3",
    "nvshmem_transport_ibdevx.so.3", "nvshmem_transport_ibgda.so.3", "nvshmem_transport_libfabric.so.3",
    "nvshmem_transport_ucx.so.3"))
_COMMON_WHEEL_OWNERS = {
    "bitsandbytes/": ("bitsandbytes", "0.50.2"),
    "nvidia/nvshmem/": ("nvidia-nvshmem-cu13", "3.3.24"),
    "nvidia/cu13/lib/libcufile_rdma.so.1": ("nvidia-cufile", "1.15.0.42"),
    "setuptools/": ("setuptools", "84.2.1"),
}
_CUSPARSELT_CWD = {
    "nvidia/cusparselt/lib/libcusparseLt.so.0": {"tag": 29, "original": "$ORIGIN:", "normalized": "$ORIGIN"},
}

# Per profile: target ELF identity and the exact, immutable projection of its pinned bytes.
PROFILES = {
    PROFILE_X86_64: {
        "architecture": "x86_64", "elf_machine": 62, "interpreter": "/lib64/ld-linux-x86-64.so.2",
        "excluded_roots": _PYTHON_EXCLUDED_ROOTS,
        "excluded_paths": (
            "python/lib/libtcl9.0.so", "python/lib/libtcl9tk9.0.so",
            "python/lib/python3.13/lib-dynload/_tkinter.cpython-313-x86_64-linux-gnu.so",
            *_PIP_WINDOWS_LAUNCHERS),
        "excluded_wheel_paths": (
            "bitsandbytes/libbitsandbytes_cuda118.so", "bitsandbytes/libbitsandbytes_cuda121.so",
            "bitsandbytes/libbitsandbytes_cuda124.so", "bitsandbytes/libbitsandbytes_cuda126.so",
            "bitsandbytes/libbitsandbytes_cuda128.so", "bitsandbytes/libbitsandbytes_cuda132.so",
            "bitsandbytes/libbitsandbytes_rocm64.so", "bitsandbytes/libbitsandbytes_rocm70.so",
            "bitsandbytes/libbitsandbytes_rocm71.so", "bitsandbytes/libbitsandbytes_rocm714.so",
            "bitsandbytes/libbitsandbytes_rocm715.so", "bitsandbytes/libbitsandbytes_rocm72.so",
            "bitsandbytes/libbitsandbytes_xpu2025.so", "bitsandbytes/libbitsandbytes_xpu2026.so",
            *_NVSHMEM_UNUSED_TRANSPORTS, "nvidia/cu13/lib/libcufile_rdma.so.1", *_SETUPTOOLS_WINDOWS_LAUNCHERS),
        "excluded_wheel_owners": _COMMON_WHEEL_OWNERS,
        "wheel_runpath_rewrites": {
            "bitsandbytes/libbitsandbytes_cuda130.so": {
                "tag": 29, "original": "/usr/local/cuda-13.0/targets/x86_64-linux/lib", "replacement": "$ORIGIN",
            },
            "functorch/_C.cpython-313-x86_64-linux-gnu.so": {
                "tag": 29,
                "original": "$ORIGIN/../torch/lib:/lib/intel64:/lib/intel64_win:/lib/win-x64:/usr/local/cuda/lib64",
                "replacement": "$ORIGIN/../torch/lib",
            },
        },
        "unchanged_wheel_cwd_normalizations": _CUSPARSELT_CWD,
    },
    PROFILE_AARCH64: {
        "architecture": "aarch64", "elf_machine": 183, "interpreter": "/lib/ld-linux-aarch64.so.1",
        "excluded_roots": _PYTHON_EXCLUDED_ROOTS,
        "excluded_paths": (
            "python/lib/libtcl9.0.so", "python/lib/libtcl9tk9.0.so",
            "python/lib/python3.13/lib-dynload/_tkinter.cpython-313-aarch64-linux-gnu.so",
            *_PIP_WINDOWS_LAUNCHERS),
        "excluded_wheel_paths": (
            "bitsandbytes/libbitsandbytes_cuda118.so", "bitsandbytes/libbitsandbytes_cuda121.so",
            "bitsandbytes/libbitsandbytes_cuda124.so", "bitsandbytes/libbitsandbytes_cuda126.so",
            "bitsandbytes/libbitsandbytes_cuda128.so", "bitsandbytes/libbitsandbytes_cuda132.so",
            *_NVSHMEM_UNUSED_TRANSPORTS, "nvidia/cu13/lib/libcufile_rdma.so.1", *_SETUPTOOLS_WINDOWS_LAUNCHERS),
        "excluded_wheel_owners": _COMMON_WHEEL_OWNERS,
        # aarch64 (SBSA) builds carry their own absolute build-host slots; only these three are shortened.
        "wheel_runpath_rewrites": {
            "bitsandbytes/libbitsandbytes_cuda130.so": {
                "tag": 29, "original": "/usr/local/cuda-13.0/targets/sbsa-linux/lib", "replacement": "$ORIGIN",
            },
            "functorch/_C.cpython-313-aarch64-linux-gnu.so": {
                "tag": 29, "original": "$ORIGIN/../torch/lib:/usr/local/cuda/lib64:/usr/local/lib",
                "replacement": "$ORIGIN/../torch/lib",
            },
            "torch/bin/torch_shm_manager": {
                "tag": 29, "original": "$ORIGIN/../lib:/usr/local/lib", "replacement": "$ORIGIN/../lib",
            },
        },
        "unchanged_wheel_cwd_normalizations": _CUSPARSELT_CWD,
        # NVIDIA's published aarch64 cuSPARSELt wheel declares a non-standard WHEEL Tag (sbsa) while
        # installers select it by its manylinux2014_aarch64 filename. Admitted only for these exact bytes.
        "wheel_tag_exceptions": {
            "nvidia_cusparselt_cu13-0.8.0-py3-none-manylinux2014_aarch64.whl": {
                "checksum": "sha256:400c6ed1cf6780fc6efedd64ec9f1345871767e6a1a0a552a1ea0578117ea77c",
                "declared_tags": ("py3-none-manylinux2014_sbsa",),
            },
        },
    },
}
PROFILE_BY_ARCHITECTURE = {rules["architecture"]: profile_id for profile_id, rules in PROFILES.items()}


def runtime_bundle_checksum(runtime):
    """Bind CPython, every wheel, accelerator policy and this profile's immutable recipe/projection."""
    rules = PROFILES[runtime["profile_id"]]
    value = {key: runtime[key] for key in (
        "profile_id", "name", "version", "backend", "entrypoint", "extra_artifacts", "accelerator")}
    value["artifact"] = {key: runtime[key] for key in (
        "source", "checksum", "download_bytes", "installed_bytes", "format")}
    value["runtime_projection"] = {
        "id": RUNTIME_PROJECTION, "excluded_roots": rules["excluded_roots"],
        "excluded_paths": rules["excluded_paths"],
        "excluded_wheel_paths": rules["excluded_wheel_paths"],
        "excluded_wheel_owners": rules["excluded_wheel_owners"],
        "wheel_runpath_rewrites": rules["wheel_runpath_rewrites"],
        "cwd_policy": CUDA_TRAINING_CWD_POLICY,
        "unchanged_wheel_cwd_normalizations": rules["unchanged_wheel_cwd_normalizations"],
    }
    if rules.get("wheel_tag_exceptions"):
        value["runtime_projection"]["wheel_tag_exceptions"] = rules["wheel_tag_exceptions"]
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
