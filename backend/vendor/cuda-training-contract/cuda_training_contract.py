"""Dependency-free identity of a complete product CUDA training runtime bundle.

Copied byte-for-byte into distribution packages; recipe v1 is immutable under PROFILE_ID.
"""
import hashlib
import json

PROFILE_ID = "pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64"
RUNTIME_PROJECTION = "cuda-training-runtime-projection-v1"
CUDA_TRAINING_PYTHON_EXCLUDED_ROOTS = (
    "python/lib/itcl4.3.8", "python/lib/thread3.0.6", "python/lib/tcl9",
    "python/lib/tcl9.0", "python/lib/tk9.0", "python/lib/python3.13/tkinter",
    "python/share/terminfo",
)
CUDA_TRAINING_PYTHON_EXCLUDED_PATHS = (
    "python/lib/libtcl9.0.so", "python/lib/libtcl9tk9.0.so",
    "python/lib/python3.13/lib-dynload/_tkinter.cpython-313-x86_64-linux-gnu.so",
    "python/lib/python3.13/site-packages/pip/_vendor/distlib/t32.exe",
    "python/lib/python3.13/site-packages/pip/_vendor/distlib/t64-arm.exe",
    "python/lib/python3.13/site-packages/pip/_vendor/distlib/t64.exe",
    "python/lib/python3.13/site-packages/pip/_vendor/distlib/w32.exe",
    "python/lib/python3.13/site-packages/pip/_vendor/distlib/w64-arm.exe",
    "python/lib/python3.13/site-packages/pip/_vendor/distlib/w64.exe",
)
CUDA_TRAINING_WHEEL_EXCLUDED_PATHS = (
    "bitsandbytes/libbitsandbytes_cuda118.so", "bitsandbytes/libbitsandbytes_cuda121.so",
    "bitsandbytes/libbitsandbytes_cuda124.so", "bitsandbytes/libbitsandbytes_cuda126.so",
    "bitsandbytes/libbitsandbytes_cuda128.so", "bitsandbytes/libbitsandbytes_cuda132.so",
    "bitsandbytes/libbitsandbytes_rocm64.so", "bitsandbytes/libbitsandbytes_rocm70.so",
    "bitsandbytes/libbitsandbytes_rocm71.so", "bitsandbytes/libbitsandbytes_rocm714.so",
    "bitsandbytes/libbitsandbytes_rocm715.so", "bitsandbytes/libbitsandbytes_rocm72.so",
    "bitsandbytes/libbitsandbytes_xpu2025.so", "bitsandbytes/libbitsandbytes_xpu2026.so",
    "nvidia/nvshmem/lib/nvshmem_bootstrap_mpi.so.3",
    "nvidia/nvshmem/lib/nvshmem_bootstrap_shmem.so.3",
    "nvidia/nvshmem/lib/nvshmem_bootstrap_pmix.so.3",
    "nvidia/nvshmem/lib/nvshmem_transport_ibdevx.so.3",
    "nvidia/nvshmem/lib/nvshmem_transport_ibgda.so.3",
    "nvidia/nvshmem/lib/nvshmem_transport_libfabric.so.3",
    "nvidia/nvshmem/lib/nvshmem_transport_ucx.so.3",
    "nvidia/cu13/lib/libcufile_rdma.so.1",
    "setuptools/cli-32.exe", "setuptools/cli-64.exe", "setuptools/cli-arm64.exe", "setuptools/cli.exe",
    "setuptools/gui-32.exe", "setuptools/gui-64.exe", "setuptools/gui-arm64.exe", "setuptools/gui.exe",
)
CUDA_TRAINING_WHEEL_EXCLUSION_OWNERS = {
    "bitsandbytes/": ("bitsandbytes", "0.50.2"),
    "nvidia/nvshmem/": ("nvidia-nvshmem-cu13", "3.3.24"),
    "nvidia/cu13/lib/libcufile_rdma.so.1": ("nvidia-cufile", "1.15.0.42"),
    "setuptools/": ("setuptools", "84.2.1"),
}
CUDA_TRAINING_WHEEL_RUNPATH_REWRITES = {
    "bitsandbytes/libbitsandbytes_cuda130.so": {
        "tag": 29, "original": "/usr/local/cuda-13.0/targets/x86_64-linux/lib", "replacement": "$ORIGIN",
    },
    "functorch/_C.cpython-313-x86_64-linux-gnu.so": {
        "tag": 29,
        "original": "$ORIGIN/../torch/lib:/lib/intel64:/lib/intel64_win:/lib/win-x64:/usr/local/cuda/lib64",
        "replacement": "$ORIGIN/../torch/lib",
    },
}
CUDA_TRAINING_CWD_POLICY = "private-empty-owner-0500-v1"
CUDA_TRAINING_WHEEL_CWD_NORMALIZATIONS = {
    "nvidia/cusparselt/lib/libcusparseLt.so.0": {
        "tag": 29, "original": "$ORIGIN:", "normalized": "$ORIGIN",
    },
}


def runtime_bundle_checksum(runtime):
    """Bind CPython, every wheel, accelerator policy and immutable recipe profile."""
    value = {key: runtime[key] for key in (
        "profile_id", "name", "version", "backend", "entrypoint", "extra_artifacts", "accelerator")}
    value["artifact"] = {key: runtime[key] for key in (
        "source", "checksum", "download_bytes", "installed_bytes", "format")}
    value["runtime_projection"] = {
        "id": RUNTIME_PROJECTION, "excluded_roots": CUDA_TRAINING_PYTHON_EXCLUDED_ROOTS,
        "excluded_paths": CUDA_TRAINING_PYTHON_EXCLUDED_PATHS,
        "excluded_wheel_paths": CUDA_TRAINING_WHEEL_EXCLUDED_PATHS,
        "excluded_wheel_owners": CUDA_TRAINING_WHEEL_EXCLUSION_OWNERS,
        "wheel_runpath_rewrites": CUDA_TRAINING_WHEEL_RUNPATH_REWRITES,
        "cwd_policy": CUDA_TRAINING_CWD_POLICY,
        "unchanged_wheel_cwd_normalizations": CUDA_TRAINING_WHEEL_CWD_NORMALIZATIONS,
    }
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
