#!/usr/bin/env python3
"""Local release bundles for local-llm-compass: build, verify, install/upgrade, roll back.

  # Build (gate = test-results/local/summary.md of scripts/test-local.sh on the same clean commit)
  python3 scripts/release.py build --version 1.0.0 --output-dir releases [--source .] \
      [--gate-report test-results/local/summary.md] [--previous-manifest OLD/release-manifest.json]
  python3 scripts/release.py build ... --staging-unverified   # no passing gate: staging-only bundle
  python3 scripts/release.py build ... --no-cache             # rebuild all layers (reproducibility check)

  # In an unpacked bundle (all commands verify every checksum first and refuse on mismatch)
  python3 scripts/release.py verify --bundle .
  python3 scripts/release.py install --bundle . --project local-llm-compass --env-file ~/compass.env \
      [--backup-dir backups]   # required when the project already has data: backup, then upgrade
  python3 scripts/release.py rollback --bundle PREVIOUS_BUNDLE --backup backups/<backup> \
      --project local-llm-compass --env-file ~/compass.env

A bundle holds the web/api images (`docker save`), the agent wheels the api serves (copied out of
the api image, so they are byte-identical), a compose file that runs those images (no build),
.env.example, config/, datasets/, these ops scripts, RELEASE_NOTES.ko.md, release-manifest.json
(version, tag, source commit, image ids, package and file checksums, alembic head, release gate,
platform support matrix) and SHA256SUMS. Nothing is pushed, tagged or published: publishing
needs explicit release permission (.github/workflows/release.yml `publish` input).
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True  # Keep a verified bundle free of new files.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import backup as backup_tool  # noqa: E402
import compose_ops as ops  # noqa: E402
import restore as restore_tool  # noqa: E402

SCHEMA = "compass-release-v1"
REPOSITORY = "eouya2/local-llm-compass"
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
                    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
                    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?")
GATE_SUITES = ("agent", "contract", "backend", "recommendation", "web", "integration")
OPS_SCRIPTS = ("backup.py", "restore.py", "release.py", "compose_ops.py")
BUNDLE_DIRS = ("config", "datasets")
IGNORED = {"__pycache__", ".env", ".DS_Store"}
NOT_SIGNED = "번들과 manifest는 서명하지 않습니다. checksum은 전송 중 손상·교체를 감지하지만 출처를 증명하지 않습니다."
# Support matrix. Status comes from evidence files present in the released source:
# required platforms without evidence block the build; others fall back to NOT_TESTED.
PLATFORMS = (
    {"id": "cpu-inference", "support": "required", "runtime": "llama.cpp CPU",
     "evidence": {"Apple M5 Max, macOS arm64": "docs/evidence/hw05/MODEL_MATRIX_M5.json",
                  "AMD Ryzen 7 8745HS, WSL2 x86_64": "docs/evidence/hw05/MODEL_MATRIX_WSL2.json"}},
    {"id": "apple-mlx-inference", "support": "conditional: Apple Silicon macOS", "runtime": "mlx-lm",
     "evidence": {"Apple M5 Max": "docs/evidence/hw04/MLX_M5_MAX_JOB.json"}},
    {"id": "apple-metal-inference", "support": "conditional: Apple Silicon macOS", "runtime": "llama.cpp Metal",
     "evidence": {"Apple M5 Max": "docs/evidence/hw04/LLAMA_SPEC_M5_METAL_JOB.json"}},
    {"id": "apple-mlx-training", "support": "conditional: Apple Silicon macOS", "runtime": "mlx-lm LoRA/QLoRA",
     "evidence": {"Apple M5 Max": "docs/evidence/hw04/TRAINING_M5_MLX.json"}},
    {"id": "nvidia-cuda-inference", "support": "conditional: NVIDIA GPU with a matching CUDA runtime",
     "runtime": "llama.cpp CUDA",
     "evidence": {"NVIDIA DGX Spark GB10, Linux aarch64": "docs/evidence/hw05/MODEL_MATRIX_SPARK_CUDA_1.json",
                  "NVIDIA RTX 4080 SUPER, WSL2 x86_64 (contributor-submitted, llama.cpp only)":
                      "docs/evidence/hw05/rtx-cuda-retry.json"},
     "not_tested": ["other NVIDIA devices", "product plan/consent/job E2E on a discrete x86_64 NVIDIA GPU"]},
    {"id": "nvidia-card-vllm", "support": "conditional: local Linux x86_64 or WSL2, dedicated NVIDIA GPU and GPU-enabled Docker",
     "runtime": "vLLM (digest-pinned local image)", "evidence": {},
     "not_tested": ["physical GPU model loading and generation", "llama.cpp CUDA versus vLLM comparison on RTX"]},
    {"id": "nvidia-cuda-training", "support": "conditional: NVIDIA GPU with bf16", "runtime": "PyTorch/PEFT LoRA/QLoRA",
     "evidence": {"NVIDIA DGX Spark GB10 (LoRA)": "docs/evidence/hw04/CUDA_TRAINING_SPARK_LORA.json",
                  "NVIDIA DGX Spark GB10 (QLoRA)": "docs/evidence/hw04/CUDA_TRAINING_SPARK_QLORA.json"},
     "not_tested": ["discrete x86_64 NVIDIA GPU (e.g. RTX) LoRA/QLoRA"]},
    {"id": "amd-intel-gpu", "support": "unsupported: CPU fallback (WSL2 AMD/Intel GPUs are not used)",
     "runtime": None, "evidence": {}},
)


def git(source, *args):
    return ops.run(["git", "-C", str(source), *args]).strip()


def parse_gate_report(text):
    suites = dict(re.findall(r"^\| (\w+) \| (PASS|FAIL) \|", text, re.MULTILINE))
    match = re.search(r"^source_commit ([0-9a-f]{40}) worktree (clean|dirty)\b", text, re.MULTILINE)
    return {"suites": suites, "commit": match and match[1], "worktree": match and match[2]}


def gate_status(report, commit):
    """PASSED only when every suite passed on exactly this clean commit."""
    reasons = []
    if report["commit"] != commit:
        reasons.append(f"report commit {report['commit']} is not the source commit")
    if report["worktree"] != "clean":
        reasons.append("tests ran on a modified worktree")
    for suite in GATE_SUITES:
        if report["suites"].get(suite) != "PASS":
            reasons.append(f"suite {suite}: {report['suites'].get(suite, 'not run')}")
    return {"status": "FAILED" if reasons else "PASSED", "reasons": reasons, "suites": report["suites"]}


def migration_chain(versions):
    """Ordered alembic revisions of a single-head chain, read from the migration files."""
    parents = {}
    for path in sorted(Path(versions).glob("*.py")):
        text = path.read_text()
        revision = re.search(r'^revision = "([^"]+)"', text, re.MULTILINE)
        parent = re.search(r'^down_revision = (?:None|"([^"]+)")', text, re.MULTILINE)
        if not revision or not parent:
            raise ops.OpsError(f"{path.name}: no revision/down_revision")
        parents[revision[1]] = parent[1]
    children = {}
    for revision, parent in parents.items():
        children.setdefault(parent, []).append(revision)
    chain, current = [], None
    while current in children:
        if len(children[current]) != 1:
            raise ops.OpsError(f"alembic branches after {current}: {sorted(children[current])}")
        current = children[current][0]
        chain.append(current)
    if len(chain) != len(parents):
        raise ops.OpsError("alembic revisions do not form one chain")
    return chain


def platform_matrix(source):
    rows = []
    for platform in PLATFORMS:
        evidence = [{"hardware": hardware, "file": path, "sha256": ops.sha256_file(Path(source) / path)}
                    for hardware, path in platform["evidence"].items() if (Path(source) / path).is_file()]
        if platform["support"].startswith("unsupported"):
            status = "UNSUPPORTED"
        elif evidence:
            status = "VERIFIED" if platform["support"] == "required" else "MEASURED"
        else:
            status = "NOT_TESTED"
        if platform["support"] == "required" and status != "VERIFIED":
            raise ops.OpsError(f"required platform {platform['id']} has no evidence in the source")
        rows.append({"id": platform["id"], "support": platform["support"], "runtime": platform["runtime"],
                     "status": status, "measured_on": evidence, "not_tested": platform.get("not_tested", [])})
    return rows


def release_compose(text, images):
    """compose.yml with each built service's `build:` block replaced by its released image."""
    lines, output, service, replaced = text.splitlines(), [], None, set()
    index = 0
    while index < len(lines):
        line = lines[index]
        key = re.fullmatch(r"  ([A-Za-z0-9_.-]+):\s*", line)
        if key:
            service = key[1]
        if re.fullmatch(r"    build:.*", line) and service in images:
            index += 1
            if line.strip() == "build:":
                while index < len(lines) and (lines[index].startswith("      ") or not lines[index].strip()):
                    index += 1
            output += [f"    image: {images[service]}", "    pull_policy: never"]
            replaced.add(service)
            continue
        output.append(line)
        index += 1
    if replaced != set(images):
        raise ops.OpsError(f"compose.yml has no build block for {sorted(set(images) - replaced)}")
    if re.search(r"^\s+build:", "\n".join(output), re.MULTILINE):
        raise ops.OpsError("compose.yml still builds a service from source")
    return "\n".join(output) + "\n"


def relative_paths(compose_text):
    return sorted(set(re.findall(r"(?<![\w.])\./([A-Za-z0-9_./-]+)", compose_text)))


def bundle_files(bundle):
    files = {}
    for path in sorted(Path(bundle).rglob("*")):
        relative = path.relative_to(bundle)
        if path.is_file() and not IGNORED & set(relative.parts) and relative.as_posix() not in (
                "release-manifest.json", "SHA256SUMS"):
            files[relative.as_posix()] = ops.file_entry(path)
    return files


def sha256sums(bundle, files):
    lines = [f"{entry['sha256'][7:]}  {name}" for name, entry in sorted(files.items())]
    lines.append(f"{ops.sha256_file(Path(bundle) / 'release-manifest.json')[7:]}  release-manifest.json")
    return "\n".join(lines) + "\n"


def verify_bundle(bundle):
    """The manifest, if every listed file, SHA256SUMS and no unlisted file agree; else OpsError."""
    bundle = Path(bundle)
    try:
        manifest = json.loads((bundle / "release-manifest.json").read_text())
        sums = (bundle / "SHA256SUMS").read_text()
    except (OSError, ValueError):
        raise ops.OpsError("release-manifest.json or SHA256SUMS is missing or unreadable") from None
    if manifest.get("schema_version") != SCHEMA:
        raise ops.OpsError("unsupported release manifest schema")
    problems = ops.check_files(bundle, manifest["files"])
    extra = set(bundle_files(bundle)) - set(manifest["files"])
    problems += [f"{name}: not in the manifest" for name in sorted(extra)]
    if sums != sha256sums(bundle, manifest["files"]):
        problems.append("SHA256SUMS does not match release-manifest.json")
    for target, packages in manifest["agent_packages"]["targets"].items():
        for package in packages:
            entry = manifest["files"].get("agent/" + package["path"])
            if entry is None or entry["sha256"] != package["checksum"]:
                problems.append(f"agent package {package['path']} ({target}) checksum differs")
    if problems:
        raise ops.OpsError("bundle verification failed: " + "; ".join(problems))
    return manifest


def release_notes(manifest, previous):
    database, gate = manifest["database"], manifest["release_gate"]
    lines = [f"# local-llm-compass {manifest['version']} 릴리스 노트", "",
             f"- tag: `{manifest['tag']}` (로컬 staging, 생성·push하지 않음)",
             f"- source commit: `{manifest['source']['commit']}` ({manifest['source']['commit_time']})",
             f"- release gate: **{gate['status']}**" + ("" if not gate["reasons"] else " — " + "; ".join(gate["reasons"])),
             f"- DB: PostgreSQL 17, alembic head `{database['alembic_head']}`", ""]
    lines += ["## 이미지", ""]
    lines += [f"- {name}: `{image['tag']}` id `{image['id']}`" for name, image in manifest["images"].items()]
    lines += ["", "## 호환성과 migration", ""]
    if previous:
        old = previous["database"]["migrations"]
        added = database["migrations"][len(old):]
        lines.append(f"- 업데이트 지원 이전 버전: {previous['version']} (`{previous['source']['commit'][:12]}`, "
                     f"alembic `{previous['database']['alembic_head']}`)")
        lines.append("- 새 migration: " + (", ".join(f"`{r}`" for r in added) if added else "없음 (DB 스키마 동일)"))
    else:
        lines.append("- 이전 버전 manifest 없이 만든 릴리스입니다. 업데이트 경로는 검증 기록(RELEASE.ko.md)을 확인합니다.")
    lines += ["- api는 시작할 때 `alembic upgrade head`를 실행합니다. 업데이트 전 `install --backup-dir`가 백업을 먼저 만듭니다.",
              "- 롤백은 이전 번들과 업데이트 전 백업으로 DB를 되돌립니다. 업데이트 뒤 생긴 데이터는 롤백에 포함되지 않습니다.",
              "- 같은 `CATALOG_DATA_KEY`(.env)를 유지해야 저장된 보고서를 읽을 수 있습니다.", "",
              "## 지원 플랫폼", "", "| 플랫폼 | 지원 | 상태 | 측정 장비 | 미검증 |", "| --- | --- | --- | --- | --- |"]
    for row in manifest["platforms"]:
        measured = ", ".join(item["hardware"] for item in row["measured_on"]) or "-"
        lines.append(f"| {row['id']} | {row['support']} | {row['status']} | {measured} | "
                     f"{', '.join(row['not_tested']) or '-'} |")
    lines += ["", "## 알려진 한계", ""] + [f"- {item}" for item in manifest["known_limitations"]]
    return "\n".join(lines) + "\n"


def image_tag(name, version):
    return f"local-llm-compass-{name}:{version.replace('+', '_')}"


def build(source, version, output_dir, **options):
    """Build from a `git archive` export of HEAD, so only committed files reach images and bundle."""
    if not SEMVER.fullmatch(version):
        raise ops.OpsError(f"{version} is not a semantic version (MAJOR.MINOR.PATCH[-PRERELEASE][+BUILD])")
    source = Path(source).resolve()
    commit = git(source, "rev-parse", "HEAD")
    if git(source, "status", "--porcelain", "--untracked-files=no"):
        raise ops.OpsError("source worktree has uncommitted changes; release a commit")
    with tempfile.TemporaryDirectory(prefix="compass-release-") as export:
        archive = Path(export) / "source.tar"
        git(source, "archive", "--format=tar", "-o", str(archive), commit)
        (Path(export) / "src").mkdir()
        with tarfile.open(archive) as tar:
            tar.extractall(Path(export) / "src", filter="data")
        return build_export(Path(export) / "src", commit, git(source, "show", "-s", "--format=%ct", commit),
                            version, output_dir, **options)


def build_export(source, commit, epoch, version, output_dir, *, gate_report=None, staging_unverified=False,
                 previous_manifest=None, no_cache=False):
    if gate_report is not None:
        gate = gate_status(parse_gate_report(Path(gate_report).read_text()), commit)
    else:
        gate = {"status": "FAILED", "reasons": ["no test-local summary"], "suites": {}}
    if gate["status"] != "PASSED":
        if not staging_unverified:
            raise ops.OpsError("release gate failed: " + "; ".join(gate["reasons"]))
        gate["status"] = "UNVERIFIED_STAGING"
    previous = json.loads(Path(previous_manifest).read_text()) if previous_manifest else None
    commit_time = datetime.fromtimestamp(int(epoch), timezone.utc).isoformat()
    migrations = migration_chain(source / "backend/migrations/versions")
    if previous and previous["database"]["migrations"] != migrations[:len(previous["database"]["migrations"])]:
        raise ops.OpsError("previous release's migrations are not a prefix of this release's")
    platforms = platform_matrix(source)
    bundle = Path(output_dir).resolve() / f"local-llm-compass-{version}"
    bundle.mkdir(parents=True)
    labels = {"org.opencontainers.image.version": version, "org.opencontainers.image.revision": commit,
              "org.opencontainers.image.source": f"https://github.com/{REPOSITORY}",
              "org.opencontainers.image.created": commit_time}
    contexts = {"web": (source / "web", {}),
                "api": (source / "backend", {"recommendation": source / "recommendation",
                                             "agent": source / "agent", "install_scripts": source / "scripts"})}
    images = {}
    (bundle / "images").mkdir()
    for name, (context, extra) in contexts.items():
        tag = image_tag(name, version)
        ops.run(["docker", "build", "--quiet", *(["--no-cache"] if no_cache else []),
                 "--build-arg", f"SOURCE_DATE_EPOCH={epoch}",
                 *[arg for key, value in labels.items() for arg in ("--label", f"{key}={value}")],
                 *[arg for key, path in extra.items() for arg in ("--build-context", f"{key}={path}")],
                 "-t", tag, str(context)])
        image_id = ops.run(["docker", "image", "inspect", "--format", "{{.Id}}", tag]).strip()
        ops.run(["docker", "save", "-o", str(bundle / f"images/{name}.tar"), tag])
        images[name] = {"tag": tag, "id": image_id, "file": f"images/{name}.tar"}
    container = ops.run(["docker", "create", images["api"]["tag"]]).strip()
    try:
        ops.run(["docker", "cp", f"{container}:/opt/agent-install", str(bundle / "agent")])
    finally:
        ops.run(["docker", "rm", container])
    targets = json.loads((bundle / "agent/manifest.json").read_text())
    for packages in targets.values():
        for package in packages:
            if ops.sha256_file(bundle / "agent" / package["path"]) != package["checksum"]:
                raise ops.OpsError(f"agent package {package['path']} differs from the api image manifest")
    compose = release_compose((source / "compose.yml").read_text(),
                              {name: image["tag"] for name, image in images.items()})
    (bundle / "compose.yml").write_text(compose)
    shutil.copy2(source / ".env.example", bundle / ".env.example")
    for directory in BUNDLE_DIRS:
        shutil.copytree(source / directory, bundle / directory)
    missing = [path for path in relative_paths(compose) if not (bundle / path).exists()]
    if missing:
        raise ops.OpsError(f"compose.yml mounts paths missing from the bundle: {missing}")
    (bundle / "scripts").mkdir()
    for script in OPS_SCRIPTS:
        shutil.copy2(Path(__file__).resolve().parent / script, bundle / "scripts" / script)
    manifest = {
        "schema_version": SCHEMA,
        "product": "local-llm-compass",
        "version": version,
        "tag": "v" + version,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": {"repository": REPOSITORY, "commit": commit, "commit_time": commit_time},
        "release_gate": gate,
        "images": images,
        "agent_packages": {"source": "copied from the api image /opt/agent-install (scripts/build-agent-install.py)",
                           "targets": targets},
        "database": {"engine": "postgres:17-alpine", "alembic_head": migrations[-1], "migrations": migrations},
        "platforms": platforms,
        "upgrade_from": None if previous is None else {
            "version": previous["version"], "commit": previous["source"]["commit"],
            "alembic_head": previous["database"]["alembic_head"]},
        "publish": {"status": "NOT_PUBLISHED",
                    "reason": "local staging only; tagging, registry push and GitHub release need explicit release permission"},
        "known_limitations": [NOT_SIGNED,
                              "agent wheel과 설정 파일은 같은 commit에서 다시 빌드하면 바이트 단위로 같습니다(SOURCE_DATE_EPOCH). "
                              "web/api 이미지 id는 빌드마다 달라질 수 있어 이 번들의 id로 고정·검증합니다.",
                              "온라인 무중단 업데이트는 지원하지 않습니다. 업데이트·롤백 중 api가 잠시 멈추고, "
                              "connect 모드 agent는 이때 종료되므로 다시 등록해 실행합니다.",
                              "에이전트 모델 캐시는 백업하지 않습니다. checksum으로 다시 내려받습니다."]
                             + [f"{row['id']}: {item} NOT_TESTED" for row in platforms for item in row["not_tested"]],
    }
    (bundle / "RELEASE_NOTES.ko.md").write_text(release_notes(manifest, previous))
    manifest["files"] = bundle_files(bundle)
    (bundle / "release-manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    (bundle / "SHA256SUMS").write_text(sha256sums(bundle, manifest["files"]))
    verify_bundle(bundle)
    return bundle


def require_gate(manifest, allow_unverified):
    if manifest["release_gate"]["status"] != "PASSED" and not allow_unverified:
        raise ops.OpsError(f"bundle release gate is {manifest['release_gate']['status']}; "
                           "pass --allow-unverified only for local staging checks")


def load_images(bundle, manifest):
    for name, image in manifest["images"].items():
        ops.run(["docker", "load", "-q", "-i", str(Path(bundle) / image["file"])])
        loaded = ops.run(["docker", "image", "inspect", "--format", "{{.Id}}", image["tag"]]).strip()
        if loaded != image["id"]:
            raise ops.OpsError(f"loaded {name} image id {loaded} != manifest {image['id']}")


def install(bundle, project, env_file, *, backup_dir=None, allow_unverified=False):
    bundle = Path(bundle).resolve()
    manifest = verify_bundle(bundle)
    require_gate(manifest, allow_unverified)
    compose = ops.Compose(project, bundle / "compose.yml", env_file)
    backup = previous = None
    if ops.DB_VOLUME in compose.volumes():
        if backup_dir is None:
            raise ops.OpsError(f"project {project} already has data; pass --backup-dir to back it up and upgrade")
        previous = backup_tool.service_images(compose).get("api", {}).get("version")
        compose("up", "-d", "--wait", ops.DB_SERVICE)
        # The api stays stopped from the backup until the new version starts: no write can land
        # between them (a rollback restores exactly the pre-upgrade state).
        backup = backup_tool.create_backup(compose, backup_dir, restart_api=False)
    try:
        load_images(bundle, manifest)
    except ops.OpsError:
        if backup is not None:
            compose("start", "api")  # Still the previous version's container.
        raise
    try:
        compose("up", "-d", "--no-build", "--remove-orphans", "--wait", "--wait-timeout", "300")
    except ops.OpsError as error:
        hint = "" if backup is None else (f"; roll back: release.py rollback --bundle <previous bundle> "
                                          f"--backup {backup} --project {project} --env-file <env>")
        raise ops.OpsError(f"{error}{hint}") from None
    return {"installed": manifest["version"], "commit": manifest["source"]["commit"], "project": project,
            "upgraded_from": previous, "backup": None if backup is None else str(backup),
            "alembic_head": manifest["database"]["alembic_head"]}


def rollback(bundle, backup, project, env_file, *, allow_unverified=False):
    bundle = Path(bundle).resolve()
    manifest = verify_bundle(bundle)
    require_gate(manifest, allow_unverified)
    load_images(bundle, manifest)
    summary = restore_tool.restore(ops.Compose(project, bundle / "compose.yml", env_file), backup, force=True)
    return {"rolled_back_to": manifest["version"], **summary}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build")
    make.add_argument("--version", required=True)
    make.add_argument("--source", type=Path, default=Path(__file__).resolve().parent.parent)
    make.add_argument("--output-dir", type=Path, required=True)
    make.add_argument("--gate-report", type=Path)
    make.add_argument("--staging-unverified", action="store_true",
                      help="Without a passing gate, build a bundle marked UNVERIFIED_STAGING")
    make.add_argument("--previous-manifest", type=Path)
    make.add_argument("--no-cache", action="store_true", help="Rebuild every image layer (reproducibility checks)")
    check = commands.add_parser("verify")
    check.add_argument("--bundle", type=Path, required=True)
    for name in ("install", "rollback"):
        command = commands.add_parser(name)
        command.add_argument("--bundle", type=Path, required=True)
        command.add_argument("--project", required=True)
        command.add_argument("--env-file", type=Path, required=True)
        command.add_argument("--allow-unverified", action="store_true")
        if name == "install":
            command.add_argument("--backup-dir", type=Path)
        else:
            command.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            result = {"bundle": str(build(args.source, args.version, args.output_dir, gate_report=args.gate_report,
                                          staging_unverified=args.staging_unverified,
                                          previous_manifest=args.previous_manifest, no_cache=args.no_cache))}
        elif args.command == "verify":
            manifest = verify_bundle(args.bundle)
            result = {"verified": True, "version": manifest["version"], "files": len(manifest["files"]),
                      "release_gate": manifest["release_gate"]["status"]}
        elif args.command == "install":
            result = install(args.bundle, args.project, args.env_file, backup_dir=args.backup_dir,
                             allow_unverified=args.allow_unverified)
        else:
            result = rollback(args.bundle, args.backup, args.project, args.env_file,
                              allow_unverified=args.allow_unverified)
    except (ops.OpsError, OSError) as error:
        print(f"release {args.command} refused or failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
