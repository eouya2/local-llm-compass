#!/usr/bin/env python3
"""Measure the multiple-choice accuracy of pinned catalog model files on a fixed eval set (HW-05, C1).

Eval set: Global-MMLU (CohereLabs/Global-MMLU, Apache-2.0; Singh et al. 2024,
https://arxiv.org/abs/2412.03304), test split, Korean and English, at a pinned dataset
revision with sha256-verified parquet files. A seeded sample of MMLU sample ids is drawn
once from the English test split and the SAME ids are asked in both languages.

Per item the model gets one user message (question, four options A-D and an instruction
to answer with the letter only) rendered by the model's own chat template with thinking
disabled (Qwen3 ``enable_thinking: false``), and the assistant turn is started with a fixed
answer prefix (ANSWER_PREFIX, "Answer:" / "정답:") so the next token is the choice instead of
an explanation; greedy decoding, at most MAX_TOKENS tokens. The answer is the first standalone
letter A-D in the reply (a ``<think>`` block, if any, is removed first); no letter counts as
wrong. Accuracy carries a 95% Wilson interval.

Runtimes: a GGUF file through ``llama-server`` from the pinned llama.cpp archive (every
layer on the given device; ``/apply-template`` renders the chat template, ``/completion``
continues template + prefix); an MLX snapshot through mlx-lm's Python API in the given Python
(``tokenizer.apply_chat_template`` + prefix, ``mlx_lm.generate``; the worker is this file,
``mlx-worker`` subcommand). Each model's evidence carries the sha256 over every rendered
prompt, so two runtimes can be shown to have asked byte-identical prompts.

Steps:
  prepare   parquet (needs pyarrow) -> items JSON (prompts + answer keys; not evidence)
  run       one catalog model file -> its entry in the evidence JSON (atomic rewrite)
The evidence JSON holds no paths or hostnames; it names model files by catalog id and
checksum (GGUF: file sha256; MLX: canonical manifest digest), as the REC-08 generator does.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

SCHEMA_VERSION = "hw05-quality-v1"
EVAL_VERSION = "v1"
DATASET = "CohereLabs/Global-MMLU"
DATASET_REVISION = "0e619dbeb34206cd48705a1a0ea7fb21cae09993"
DATASET_FILES = {  # path at DATASET_REVISION -> (sha256, bytes), from the Hugging Face API (LFS oid)
    "en/test-00000-of-00001.parquet": ("5baec81ba97243728cc9557b2cba2f03aaeedf8232473db9f20cf995c6b0a1a9", 3910925),
    "ko/test-00000-of-00001.parquet": ("aa896380f066e8e905604bbda8c2c57818a22a7d02ab99a48edc1ad078affb27", 4273255),
}
LANGUAGES = ("ko", "en")
SEED = 20261115
PER_LANGUAGE = 200
MAX_TOKENS = 16
LETTERS = "ABCD"
TEMPLATES = {
    "en": ("The following is a multiple choice question about {subject}.\n\n{question}\n"
           "A. {a}\nB. {b}\nC. {c}\nD. {d}\n\n"
           "Answer with only the letter (A, B, C or D) of the correct option."),
    "ko": ("다음은 {subject} 분야의 객관식 문제입니다.\n\n{question}\n"
           "A. {a}\nB. {b}\nC. {c}\nD. {d}\n\n"
           "정답 선택지의 알파벳(A, B, C, D) 하나만 답하세요."),
}
_ANSWER = re.compile(r"(?<![A-Za-z])([ABCD])(?![A-Za-z])")
_THINK = re.compile(r"<think>.*?(</think>|$)", re.S)


class EvalError(Exception):
    pass


def comparison_group():
    return (f"global-mmlu@{DATASET_REVISION[:12]}:test:"
            + "+".join(f"{language}{PER_LANGUAGE}" for language in LANGUAGES)
            + f":seed{SEED}:{EVAL_VERSION}")


def extract_answer(text):
    """First standalone A-D letter after removing a think block; None when there is none."""
    match = _ANSWER.search(_THINK.sub("", text or ""))
    return match.group(1) if match else None


def wilson(correct, total, z=1.959963984540054):
    """95% Wilson score interval of a binomial proportion."""
    if total == 0:
        return [0.0, 1.0]
    p = correct / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def sample_ids(all_ids, seed=SEED, count=PER_LANGUAGE):
    """Seeded sample of sorted ids (order of the sample = order asked)."""
    return random.Random(seed).sample(sorted(all_ids), count)


def render(language, row):
    return TEMPLATES[language].format(subject=row["subject"].replace("_", " "), question=row["question"].strip(),
                                      a=row["option_a"], b=row["option_b"], c=row["option_c"], d=row["option_d"])


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare(data_dir, output):
    import pyarrow.parquet as pq  # only this step needs pyarrow

    tables = {}
    for path, (digest, size) in DATASET_FILES.items():
        file = Path(data_dir) / path
        if file.stat().st_size != size or sha256_file(file) != digest:
            raise EvalError(f"{path} is not the pinned {DATASET} file")
        tables[path.split("/")[0]] = {row["sample_id"]: row for row in pq.read_table(file).to_pylist()}
    ids = sample_ids(tables["en"])
    items = []
    for language in LANGUAGES:
        for sample_id in ids:
            row = tables[language].get(sample_id)
            if row is None or row["answer"] not in LETTERS:
                raise EvalError(f"{language}:{sample_id} missing or without an A-D answer")
            items.append({"id": f"{language}:{sample_id}", "language": language, "answer": row["answer"],
                          "prompt": render(language, row)})
    Path(output).write_text(json.dumps({"comparison_group": comparison_group(), "sample_ids": ids,
                                        "items": items}, ensure_ascii=False), encoding="utf-8")
    return items


# --- runtimes ---------------------------------------------------------------------------------

def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def llama_server_argv(server, gguf, port, device, context=4096):
    return [str(server), "--model", str(gguf), "--host", "127.0.0.1", "--port", str(port), "--ctx-size",
            str(context), "--parallel", "1", "--device", device, "--gpu-layers", "999", "--seed", "1",
            "--jinja", "--chat-template-kwargs", json.dumps({"enable_thinking": False}),
            "--reasoning-format", "none", "--no-webui", "--offline", "--log-verbosity", "3"]


ANSWER_PREFIX = {"en": "Answer:", "ko": "정답:"}


def messages(item):
    return [{"role": "user", "content": item["prompt"]}]


def completion_request(prompt):
    return {"prompt": prompt, "n_predict": MAX_TOKENS, "temperature": 0, "seed": 1, "cache_prompt": False}


def _post(port, path, body, timeout):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def run_llama(server, gguf, device, items, timeout=600):
    port = free_port()
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(llama_server_argv(server, gguf, port, device), stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + timeout
            while True:
                if process.poll() is not None:
                    raise EvalError(f"llama-server exited {process.returncode} while loading")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise EvalError("llama-server did not become healthy")
                time.sleep(0.5)
            for item in items:
                rendered = _post(port, "/apply-template", {"messages": messages(item)}, timeout)["prompt"]
                prompt = rendered + ANSWER_PREFIX[item["language"]]
                reply = _post(port, "/completion", completion_request(prompt), timeout)
                yield reply.get("content") or "", prompt
        finally:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def run_mlx(python, model_dir, items_path, timeout=3600):
    """Run the mlx-worker in the given Python; yields one reply per item, in order."""
    process = subprocess.Popen([str(python), "-I", str(Path(__file__).resolve()), "mlx-worker", "--model",
                                str(model_dir), "--items", str(items_path)], stdout=subprocess.PIPE, text=True,
                               env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
    try:
        for line in process.stdout:
            row = json.loads(line)
            yield row["reply"], row["prompt"]
        if process.wait(timeout=timeout) != 0:
            raise EvalError(f"mlx worker exited {process.returncode}")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def mlx_worker(model_dir, items_path):
    """Inside the MLX Python: greedy chat-template generation per item, JSON lines on stdout."""
    from mlx_lm import generate, load
    from mlx_lm.sample_utils import make_sampler

    model, tokenizer = load(model_dir)
    sampler = make_sampler(temp=0.0)
    for item in json.loads(Path(items_path).read_text(encoding="utf-8"))["items"]:
        prompt = tokenizer.apply_chat_template(messages(item), add_generation_prompt=True, enable_thinking=False,
                                               tokenize=False) + ANSWER_PREFIX[item["language"]]
        reply = generate(model, tokenizer, prompt, max_tokens=MAX_TOKENS, sampler=sampler)
        print(json.dumps({"id": item["id"], "reply": reply, "prompt": prompt}), flush=True)


def mlx_versions(python):
    code = "import mlx.core, mlx_lm, sys; print(mlx.core.__version__, mlx_lm.__version__, sys.version.split()[0])"
    mlx, mlx_lm_version, version = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True,
                                                  check=True).stdout.split()
    return {"name": "mlx-lm", "version": mlx_lm_version, "mlx": mlx, "python": version,
            "api": "mlx_lm.load + tokenizer.apply_chat_template(enable_thinking=False, tokenize=False) + answer"
                   " prefix + mlx_lm.generate, make_sampler(temp=0.0)"}


# --- model identity ---------------------------------------------------------------------------

def canonical_digest(entry):
    canonical = json.dumps({"repo": entry["repo"], "revision": entry["revision"],
                            "files": [{key: item[key] for key in ("path", "checksum", "size_bytes")}
                                      for item in entry["files"]]}, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_model(record, path, manifests=None):
    """The local file/snapshot must be exactly the catalog record's bytes."""
    if record["format"] == "gguf":
        if Path(path).stat().st_size != record["size_bytes"] or "sha256:" + sha256_file(path) != record["checksum"]:
            raise EvalError(f"{path} is not {record['model_id']}")
        return
    entry = next((item for item in (manifests or {}).get("manifests", []) if item["model_id"] == record["model_id"]),
                 None)
    if entry is None or canonical_digest(entry) != record["checksum"]:
        raise EvalError(f"no manifest matching the catalog checksum of {record['model_id']}")
    for item in entry["files"]:
        file = Path(path) / item["path"]
        if file.stat().st_size != item["size_bytes"] or "sha256:" + sha256_file(file) != item["checksum"]:
            raise EvalError(f"{item['path']} of {record['model_id']} does not match its manifest")


def verify_archive(archive, profile):
    if "sha256:" + sha256_file(archive) != profile["artifact"]["checksum"]:
        raise EvalError("llama.cpp archive is not the pinned profile artifact")


def extract_server(archive, directory):
    with tarfile.open(archive) as handle:
        handle.extractall(directory, filter="data")
    found = list(Path(directory).rglob("llama-server"))
    if len(found) != 1:
        raise EvalError("llama-server missing from the archive")
    return found[0]


# --- evidence ---------------------------------------------------------------------------------

def score(items, outputs):
    """outputs: (reply, rendered prompt) per item, in order."""
    rows, by_language, prompts = [], {}, hashlib.sha256()
    for item, (reply, prompt) in zip(items, outputs, strict=True):
        predicted = extract_answer(reply)
        correct = predicted == item["answer"]
        rows.append({"id": item["id"], "predicted": predicted, "correct": correct, "reply": reply})
        prompts.update(hashlib.sha256(prompt.encode("utf-8")).digest())
        tally = by_language.setdefault(item["language"], [0, 0])
        tally[0] += correct
        tally[1] += 1
    hits = sum(row["correct"] for row in rows)

    def summary(correct, total):
        return {"correct": correct, "total": total, "accuracy": round(correct / total, 4),
                "wilson_95": wilson(correct, total)}

    return {**summary(hits, len(rows)), "unanswered": sum(row["predicted"] is None for row in rows),
            "by_language": {language: summary(*tally) for language, tally in by_language.items()},
            "rendered_prompts_sha256": prompts.hexdigest(), "items": rows}


def evidence_header(label, sample):
    return {
        "schema_version": SCHEMA_VERSION,
        "scope": "development measurement on the labelled machine; accuracy is a property of the model file",
        "machine_label": label,
        "comparison_group": comparison_group(),
        "eval": {
            "name": "Global-MMLU", "version": EVAL_VERSION, "dataset": DATASET, "revision": DATASET_REVISION,
            "source": f"https://huggingface.co/datasets/{DATASET}/tree/{DATASET_REVISION}",
            "license": "apache-2.0",
            "license_reference": f"https://huggingface.co/datasets/{DATASET}/blob/{DATASET_REVISION}/README.md",
            "paper": "https://arxiv.org/abs/2412.03304",
            "files": [{"path": path, "sha256": digest, "bytes": size}
                      for path, (digest, size) in DATASET_FILES.items()],
            "split": "test", "languages": list(LANGUAGES),
            "sample": {"seed": SEED, "per_language": PER_LANGUAGE,
                       "method": "random.Random(seed).sample(sorted(en test sample_ids), per_language);"
                                 " the same ids in every language, asked in this order",
                       "sample_ids": sample},
            "prompt_templates": TEMPLATES,
            "decoding": {"chat_template": True, "enable_thinking": False, "answer_prefix": ANSWER_PREFIX,
                         "temperature": 0, "max_tokens": MAX_TOKENS, "seed": 1},
            "answer": "first standalone letter A-D (not part of a word) in the reply after the answer prefix,"
                      " after removing a <think> block; none = wrong",
            "rendered_prompts_sha256": "sha256 over the sha256 of every rendered prompt (chat template +"
                                       " answer prefix), in item order",
            "interval": "95% Wilson score interval",
        },
        "models": [],
    }


def write_evidence(path, report):
    partial = Path(path).with_name(Path(path).name + ".partial")
    partial.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    partial.replace(path)


def run(args):
    catalog = {record["model_id"]: record for record in json.loads(Path(args.catalog).read_text(encoding="utf-8"))}
    record = catalog.get(args.model_id)
    if record is None:
        raise EvalError(f"{args.model_id} is not in the catalog")
    prepared = json.loads(Path(args.items).read_text(encoding="utf-8"))
    if prepared["comparison_group"] != comparison_group():
        raise EvalError("items were prepared for another eval version")
    items = prepared["items"]
    output = Path(args.output)
    report = (json.loads(output.read_text(encoding="utf-8")) if output.exists()
              else evidence_header(args.label, prepared["sample_ids"]))
    if report["comparison_group"] != comparison_group():
        raise EvalError(f"{output} holds another eval version")
    load_before = round(os.getloadavg()[0], 2)
    started = time.monotonic()
    if record["format"] == "gguf":
        profiles = json.loads(Path(args.profiles).read_text(encoding="utf-8"))
        profile = next(p for p in profiles["profiles"] if p["id"] == args.profile)
        verify_archive(args.llama_archive, profile)
        verify_model(record, args.model_path)
        work = Path(tempfile.mkdtemp(prefix="hw05-quality-"))
        try:
            server = extract_server(args.llama_archive, work)
            outputs = list(run_llama(server, args.model_path, args.device, items))
        finally:
            shutil.rmtree(work, ignore_errors=True)
        runtime = {"name": "llama.cpp", "profile_id": profile["id"], "artifact_checksum": profile["artifact"]["checksum"],
                   "executable": "llama-server /apply-template + /completion", "device": args.device,
                   "argv": ["llama-server"] + llama_server_argv("llama-server", "<model.gguf>", "<port>",
                                                                args.device)[1:]}
    else:
        verify_model(record, args.model_path, json.loads(Path(args.manifests).read_text(encoding="utf-8")))
        runtime = mlx_versions(args.mlx_python)
        outputs = list(run_mlx(args.mlx_python, args.model_path, args.items))
    entry = {"model_id": record["model_id"], "model_revision": record["revision"], "format": record["format"],
             "quantization": record["quantization"], "model_checksum": record["checksum"], "runtime": runtime,
             "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "load_average_1m_before": load_before, "wall_seconds": round(time.monotonic() - started, 1),
             **score(items, outputs)}
    report["models"] = [model for model in report["models"] if model["model_checksum"] != record["checksum"]]
    report["models"].append(entry)
    write_evidence(output, report)
    print(f"{record['model_id']}: {entry['accuracy']:.4f} {entry['wilson_95']} "
          f"(ko {entry['by_language']['ko']['accuracy']:.4f}, en {entry['by_language']['en']['accuracy']:.4f},"
          f" unanswered {entry['unanswered']})")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    step = commands.add_parser("prepare")
    step.add_argument("--data", required=True, help="directory holding the pinned dataset files")
    step.add_argument("--output", required=True)
    step = commands.add_parser("run")
    step.add_argument("--label", required=True, help="machine label recorded in the evidence (no hostnames)")
    step.add_argument("--items", required=True)
    step.add_argument("--catalog", required=True, help="backend/examples/demo-models.json")
    step.add_argument("--model-id", required=True)
    step.add_argument("--model-path", required=True, help="GGUF file or MLX snapshot directory")
    step.add_argument("--output", required=True)
    step.add_argument("--profiles", help="contracts/runtime-profiles.json (GGUF)")
    step.add_argument("--profile", default="llama-cpp-b12110-metal-macos-aarch64")
    step.add_argument("--llama-archive", help="the profile's llama.cpp archive (GGUF)")
    step.add_argument("--device", default="MTL0")
    step.add_argument("--manifests", help="contracts/mlx-model-manifests.json (MLX)")
    step.add_argument("--mlx-python", help="Python with mlx-lm installed (MLX)")
    step = commands.add_parser("mlx-worker")
    step.add_argument("--model", required=True)
    step.add_argument("--items", required=True)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.command == "prepare":
            prepare(args.data, args.output)
        elif args.command == "run":
            run(args)
        else:
            mlx_worker(args.model, args.items)
    except EvalError as error:
        print(f"eval_quality: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
