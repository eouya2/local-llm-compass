# Synthetic Fastfetch parser fixtures

Every JSON file here is **synthetic test data, not a hardware capture**. Names,
versions, capacities, drivers, and core counts are invented test inputs. They do
not establish real device specifications, platform coverage, installed runtimes,
or successful model execution. Tests simulate the collector boundary; their
normalized reports must not be presented as real hardware observations.

Each file is a compact Fastfetch-shaped module array (OS, Kernel, CPU, Memory,
GPU, PhysicalDisk). The CPU model source key is `cpu`. GPU `type`, `platformApi`,
and memory fields deliberately exercise information that needs a separate
verified probe. GPU `type` is trusted only in the WSL fixture, whose
`platformApi` is the `WDDM x.y` form produced by the adapter-flag path.

| Fixture | Parser scenario |
| --- | --- |
| `apple-m5-max-macos.json` | macOS ARM64, Apple GPU and a shared working-set number |
| `linux-x86-nvidia.json` | x86_64 Linux and an NVIDIA discrete GPU |
| `windows-nvidia-dxgi.json` | Windows AMD64 and NVIDIA enumeration through DXGI |
| `linux-arm64-gb10-spark.json` | ARM64 Linux and an NVIDIA GB10 device |
| `wsl-x86-amd-igpu.json` | x86_64 WSL2 and an AMD integrated GPU |
| `linux-amd-dgpu.json` | x86_64 Linux and an AMD discrete GPU |
| `linux-intel-gpu.json` | x86_64 Linux and an Intel GPU |
| `cpu-only-empty-gpu.json` | CPU data with an empty, inconclusive GPU list |

`Memory.total` is the environment observation. `Memory.used` must never produce
an inferred available-memory observation. GPU shared/dedicated totals do not
establish physical RAM, available memory, pool identity, or allocation limits;
Apple's synthetic `memory.shared.total` intentionally differs from RAM total.
Empty GPU output does not prove a CPU-only physical host. The filenames describe
input scenarios, not conclusions that the normalizer is permitted to make.

`PhysicalDisk` entries exercise the medium rule: one SSD, one HDD, an SSD beside
an HDD (unknown), an SSD beside a removable HDD (the removable one is ignored)
and a virtual disk under WSL (unknown). Disk names are invented and are never
copied into a report.

Run from the repository root:

```sh
agent/.venv/bin/python -m pytest agent/tests/test_normalize.py
```

Every normalizer result in this suite passes through Draft 2020-12 JSON Schema
validation with active date-time/URI format assertions and the repository's
`validate_report_semantics` checks before behavior assertions. No hardware,
network access, Fastfetch installation, or runtime installation is needed.
