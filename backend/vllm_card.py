"""Read-only owner preview. This route never creates a job, executes card code, or pulls weights/images."""
from collections import Counter
import hashlib
import json
import re
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Request
import httpx2
from starlette.exceptions import HTTPException

import catalog as c
from contract import ROOT, VLLM_CARD
import models as m
from recommendations_api import owned_report

router = APIRouter(prefix="/api/v1", include_in_schema=False)
IMAGE = json.loads((ROOT / "vendor/vllm-image.json").read_text(encoding="utf-8"))
REPO = re.compile(r"Qwen/Qwen3-(?:(?:0\.6|1\.7|4|8|14|32)B(?:-Base)?|4B-(?:Instruct|Thinking)-2507)")
SHARD = re.compile(r"model-(\d{5})-of-(\d{5})\.safetensors")
SIDECARS = {"config.json", "tokenizer_config.json", "tokenizer.json", "generation_config.json", "model.safetensors.index.json"}
# Also pinned by the reviewed Qwen3-0.6B training manifest. The other admitted chat
# revisions share this exact tokenizer asset; unknown LFS tokenizer contents are not inspected.
QWEN_BPE = ("aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4", 11422654)
HF = "https://huggingface.co"
MIB = 2**20
GIB = 2**30


def reject(detail):
    raise HTTPException(422, detail)


def observed(fact):
    return fact.get("value") if fact.get("status") == "observed" else None


def version(value):
    return tuple(map(int, value.split("."))) if isinstance(value, str) and re.fullmatch(r"\d{1,4}(?:\.\d{1,4}){1,2}", value) else ()


def eligible_devices(report):
    system = report["system"]
    env = observed(system["execution_context"])
    if (report["report_kind"] != "observation" or observed(system["os"]) != "linux"
            or observed(system["architecture"]) != "x86_64" or env not in {"native_host", "wsl"}
            or (env == "wsl" and observed(system["wsl_version"]) != 2)):
        raise HTTPException(409, "Linux x86_64 네이티브 또는 WSL2 실행 환경의 현재 관측이 필요합니다.")
    floor = version(IMAGE["min_driver_wsl" if env == "wsl" else "min_driver_linux"])
    evidence = {e["id"]: e for e in report["evidence"] if e["kind"] == "local_probe" and e["scope"] == "device"}
    pools = {p["id"]: p for p in report["memory"]["pools"] if p["scope"] == "device" and p["kind"] == "dedicated_vram"}
    eligible = []
    devices = report["gpu_inventory"]["devices"]
    model_counts = Counter(observed(d["model"]) for d in devices if observed(d["vendor"]) == "nvidia")
    for device in devices:
        name = observed(device["model"])
        if (observed(device["vendor"]) != "nvidia" or not name or model_counts[name] != 1
                or version(observed(device["driver_version"])) < floor):
            continue
        arch = device["architecture"]
        cap = re.fullmatch(r"sm_([1-9]\d?)(\d)", observed(arch) or "")
        if not cap or arch["evidence_id"] not in evidence:
            continue
        cc = f"{cap[1]}.{cap[2]}"
        if version(cc) < version(IMAGE["min_compute_capability"]) or int(cap[1]) not in {8, 9, 10, 12}:
            continue
        linked = [pools[p] for p in device["memory_pool_ids"] if p in pools]
        if len(linked) != 1:
            continue
        total, free = (observed(linked[0][f]) for f in ("total_bytes", "available_bytes"))
        if type(total) is not int or type(free) is not int or not 0 < free <= total:
            continue
        # vLLM accepts a fraction of TOTAL VRAM. Quantize down, preserving the observed
        # 1 GiB free margin (including on a WSL display GPU) and an 80% utilization ceiling.
        percent = min(80, (free - GIB) * 100 // total)
        limit = observed(device["addressable_memory_limit_bytes"])
        if limit is not None:
            percent = min(percent, limit * 100 // total)
        if percent < 1:
            continue
        eligible.append(dict(device_id=device["id"], driver_version=observed(device["driver_version"]),
                             compute_capability=cc, vram_total_bytes=total, gpu_name=observed(device["model"]),
                             available_vram_bytes=free, vram_budget_bytes=total * percent // 100,
                             gpu_memory_utilization_percent=percent))
    if not eligible:
        raise HTTPException(409, "NVIDIA 전용 VRAM·가용 여유분, 지원 드라이버·연산 능력 관측이 필요합니다. 진단을 갱신하세요.")
    return eligible


def fetch(client, url, cap, deadline):
    """Only fixed anonymous HF API/raw URLs. No redirects, arbitrary hosts, content encoding or retries."""
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HTTPException(503, "Hugging Face 메타데이터 시간 제한을 넘었습니다.")
        with client.stream("GET", url, timeout=min(5, remaining), headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code in {401, 403, 404}:
                reject("공개된 무게이트 모델 revision과 파일만 사용할 수 있습니다.")
            if response.status_code != 200:
                raise HTTPException(503, "Hugging Face 메타데이터를 읽을 수 없습니다.")
            if response.headers.get("content-encoding", "identity") != "identity":
                reject("압축된 메타데이터 응답은 사용할 수 없습니다.")
            data = bytearray()
            for chunk in response.iter_raw(chunk_size=64 * 1024):
                if len(data) + len(chunk) > cap:
                    reject("모델 메타데이터 크기 제한을 초과했습니다.")
                if time.monotonic() >= deadline:
                    raise HTTPException(503, "Hugging Face 메타데이터 시간 제한을 넘었습니다.")
                data.extend(chunk)
            return data
    except (httpx2.HTTPError, OSError):
        raise HTTPException(503, "Hugging Face 메타데이터 연결에 실패했습니다.") from None


def object_json(data):
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        reject("모델 메타데이터 JSON을 해석할 수 없습니다.")
    if not isinstance(value, dict):
        reject("모델 메타데이터 객체가 필요합니다.")
    return value


def snapshot(repo, revision, ctx, read):
    if not REPO.fullmatch(repo):
        reject("이 경로는 공식 Qwen3 dense BF16/FP16 모델만 지원합니다. 다른 형식은 llama.cpp GGUF 후보를 확인하세요.")
    info = object_json(read(f"{HF}/api/models/{repo}/revision/{revision}?blobs=true", 2 * MIB))
    if (info.get("id") != repo or info.get("sha") != revision or info.get("private") is not False
            or info.get("gated") is not False or info.get("disabled") is not False
            or info.get("pipeline_tag") != "text-generation" or info.get("library_name") != "transformers"):
        reject("요청한 공개 텍스트 생성 모델의 정확한 revision을 확인하지 못했습니다.")
    siblings = info.get("siblings")
    if not isinstance(siblings, list) or len(siblings) > 512:
        reject("파일 목록이 없거나 제한을 초과했습니다.")
    selected, weights = {}, set()
    for entry in siblings:
        name = entry.get("rfilename") if isinstance(entry, dict) else None
        if not isinstance(name, str):
            reject("잘못된 파일 목록입니다.")
        if name in SIDECARS or name == "model.safetensors" or SHARD.fullmatch(name):
            if name in selected or type(entry.get("size")) is not int or not 0 < entry["size"] <= 16 * GIB:
                reject("파일 크기 또는 고유 경로를 확인하지 못했습니다.")
            selected[name] = entry
            if name.endswith(".safetensors"):
                weights.add(name)
        elif name.endswith(".safetensors") or name.endswith(".py") or name == "adapter_config.json":
            reject("추가 가중치·어댑터·사용자 코드가 있는 스냅샷은 지원하지 않습니다.")
    if (not {"config.json", "tokenizer_config.json", "tokenizer.json"} <= selected.keys()
            or not 1 <= len(weights) <= 64 or sum(e["size"] for e in selected.values()) > 96 * GIB):
        reject("필수 구성·토크나이저·가중치 파일이 없거나 크기 제한을 초과했습니다.")
    if weights == {"model.safetensors"}:
        if "model.safetensors.index.json" in selected:
            reject("단일 가중치와 샤드 인덱스가 충돌합니다.")
    elif ("model.safetensors.index.json" not in selected or weights != {
            f"model-{n:05d}-of-{len(weights):05d}.safetensors" for n in range(1, len(weights) + 1)}):
        reject("샤드 가중치 전체와 인덱스가 필요합니다.")

    files, configs = [], {}
    for name, entry in sorted(selected.items()):
        size, lfs = entry["size"], entry.get("lfs")
        source = f"{HF}/{repo}/resolve/{revision}/{name}"
        if lfs is not None:
            sha = lfs.get("sha256") if isinstance(lfs, dict) else None
            if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha) or lfs.get("size") != size:
                reject("정확한 SHA-256과 파일 크기가 필요합니다.")
            if name not in weights and (name != "tokenizer.json" or (sha, size) != QWEN_BPE):
                reject("고정된 소형 JSON 구성만 지원합니다.")
        else:
            cap = 16 * MIB if name == "tokenizer.json" else MIB
            if name in weights or size > cap:
                reject("가중치 LFS SHA-256 또는 제한된 크기의 JSON이 필요합니다.")
            data = read(f"{HF}/{repo}/raw/{revision}/{name}", size)
            # Git blob IDs are SHA-1 over a header + content, not the SHA-256 of the file itself.
            blob = hashlib.sha1(f"blob {size}\0".encode(), usedforsecurity=False)
            blob.update(data)
            if len(data) != size or blob.hexdigest() != entry.get("blobId"):
                reject("고정 revision의 JSON 파일 크기·Git 식별자가 일치하지 않습니다.")
            sha = hashlib.sha256(data).hexdigest()
            configs[name] = object_json(data)
        files.append(dict(path=name, source=source, checksum="sha256:" + sha, size_bytes=size))
    config, tokenizer = configs["config.json"], configs["tokenizer_config.json"]
    if (config.get("architectures") != ["Qwen3ForCausalLM"] or config.get("model_type") != "qwen3"
            or any(k in data for data in configs.values() for k in (
                "auto_map", "custom_pipelines", "quantization_config", "quantization", "compression_config"))
            or tokenizer.get("tokenizer_class") not in ("Qwen2Tokenizer", "Qwen2TokenizerFast")):
        reject("내장 Qwen3 아키텍처·토크나이저만 지원합니다. 원격 코드와 양자화 구성은 허용되지 않습니다.")
    tokenizer_model = configs.get("tokenizer.json", {}).get("model")
    if "tokenizer.json" in configs and (not isinstance(tokenizer_model, dict) or tokenizer_model.get("type") != "BPE"
                                        or not tokenizer_model.get("vocab") or not tokenizer_model.get("merges")):
        reject("Qwen3 BPE 토크나이저가 필요합니다.")
    if "model.safetensors.index.json" in configs:
        mappings = configs["model.safetensors.index.json"].get("weight_map")
        if (not isinstance(mappings, dict) or not mappings or not all(isinstance(v, str) for v in mappings.values())
                or set(mappings.values()) != weights):
            reject("인덱스가 정확한 전체 가중치 샤드를 가리켜야 합니다.")
    precision = config.get("torch_dtype", config.get("dtype"))
    dtype = {"bfloat16": "BF16", "float16": "F16"}.get(precision) if isinstance(precision, str) else None
    stats = info.get("safetensors")
    params = stats.get("total") if isinstance(stats, dict) else None
    weights_bytes = sum(selected[name]["size"] for name in weights)
    if (not dtype or type(params) is not int or params <= 0 or stats.get("parameters") != {dtype: params}
            or not 2 * params < weights_bytes <= 2 * params + len(weights) * 16 * MIB):
        reject("파일 크기와 일치하는 원본 BF16/FP16 가중치만 지원합니다. GGUF/GPTQ/AWQ/FP8은 이 경로로 실행하지 않습니다.")
    dims = [config.get(k) for k in ("num_hidden_layers", "num_key_value_heads", "head_dim", "max_position_embeddings")]
    if not all(type(v) is int and v > 0 for v in dims) or ctx > dims[-1]:
        reject("컨텍스트 상한 또는 KV 캐시 구성을 확인할 수 없습니다.")
    layers, kv_heads, head_dim, _ = dims
    return files, precision, weights_bytes + 2 * GIB + ctx * 2 * layers * kv_heads * head_dim * 2


async def owner_body(request: Request, actor: c.Actor):
    if actor.role != "user":
        raise HTTPException(403, "로컬 소유자만 계획을 조회할 수 있습니다.")
    return await c.body(request, m.VllmCardRequest)


@router.post(VLLM_CARD, response_model=m.VllmCardPlan)
def preview(host_id: m.ID, actor: c.Actor, value: Annotated[dict, Depends(owner_body)]):
    request = {"host_id": host_id, "report_id": value["report_id"], "snapshot_id": None}
    with c.transaction(actor) as conn:
        devices = eligible_devices(owned_report(conn, actor, request))
    # Never hold a database lock across remote metadata I/O. Recheck the selected report afterwards.
    deadline = time.monotonic() + 25
    with httpx2.Client(follow_redirects=False) as client:
        files, precision, needed = snapshot(value["repo"], value["revision"], value["context_length"],
                                            lambda url, cap: fetch(client, url, cap, deadline))
    best = max(devices, key=lambda d: d["vram_budget_bytes"])
    if needed > best["vram_budget_bytes"]:
        raise HTTPException(409, "원본 가중치·현재 컨텍스트의 KV 캐시·엔진 여유분이 단일 GPU VRAM 예산을 초과합니다.")
    with c.transaction(actor) as conn:
        owned_report(conn, actor, request)
    return dict(**value, **best, host_id=host_id, files=files, precision=precision,
                model_bytes=sum(item["size_bytes"] for item in files), estimated_vram_bytes=needed,
                **{k: IMAGE[k] for k in ("image", "image_bytes", "engine_version")})
