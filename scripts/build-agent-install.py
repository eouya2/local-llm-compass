"""Build the served agent wheel and pinned CPython 3.13 dependency wheel closure."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

DEPENDENCIES = ["jsonschema==4.25.1", "packaging==26.3", "attrs==26.1.0",
                "jsonschema-specifications==2025.9.1", "referencing==0.37.0",
                "rpds-py==2026.9.1", "psutil==7.2.2", "nvidia-ml-py==13.615.71",
                # Terminal app (compass_agent.tui): Textual and its pure-Python closure.
                "textual==8.2.8", "rich==15.0.0", "markdown-it-py==4.3.0", "mdit-py-plugins==0.7.0",
                "mdurl==0.1.2", "linkify-it-py==2.2.0", "platformdirs==4.14.5", "pygments==2.21.0",
                "typing-extensions==4.16.0"]
TARGETS = {"macos-arm64": "macosx_11_0_arm64", "macos-x86_64": "macosx_10_13_x86_64",
           "linux-arm64": "manylinux_2_17_aarch64", "linux-x86_64": "manylinux_2_17_x86_64"}


def run(*args):
    subprocess.run([sys.executable, "-m", "pip", *args], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target", choices=TARGETS, action="append")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    run("wheel", "--no-deps", "--wheel-dir", str(args.output), str(args.agent.resolve()))
    agent = next(args.output.glob("local_llm_compass_agent-*.whl"))
    manifest = {}
    for target in args.target or TARGETS:
        destination = args.output / target
        destination.mkdir(exist_ok=True)
        run("download", "--dest", str(destination), "--only-binary=:all:", "--no-deps",
            "--python-version", "313", "--implementation", "cp", "--abi", "cp313",
            "--abi", "abi3", "--abi", "none", "--platform", TARGETS[target],
            *([] if target != "linux-x86_64" else ["--platform", "manylinux_2_28_x86_64"]), *DEPENDENCIES)
        manifest[target] = [{"path": str(path.relative_to(args.output)),
                             "checksum": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()}
                            for path in [agent, *sorted(destination.glob("*.whl"))]]
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
