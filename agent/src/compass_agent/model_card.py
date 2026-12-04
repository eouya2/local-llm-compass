"""Read public Hub cards as data and project them onto already-admitted candidates.

No Hub credentials, redirects, third-party requests, model downloads or card commands.
A name in prose is not a build identity; a base model is not necessarily a conversion.
"""

import http.client
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit


_HOST = "huggingface.co"
_ROOT = "https://" + _HOST
_SHA = re.compile(r"[0-9a-f]{40}")
_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,95}")
_FILE_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]{0,180}")
_RESERVED = {"api", "datasets", "spaces", "collections", "docs", "models", "organizations",
             "users", "settings", "papers", "buckets", "kernels", "oauth"}
_QUERY_CAP = 8
_BYTE_CAP = 384 * 1024
_TIME_CAP = 10


def _repo(value):
    if not isinstance(value, str) or len(value) > 193:
        return False
    parts = value.split("/")
    return (len(parts) == 2 and parts[0].lower() not in _RESERVED
            and all(_PART.fullmatch(p) and ".." not in p and "--" not in p
                    and not p.endswith((".", "-", ".git")) for p in parts))


def _target(value):
    """Return (repo, optional revision, optional literal relative path)."""
    invalid = ValueError("Hugging Face 모델의 소유자/저장소 또는 안전한 HTTPS 모델 URL을 입력하세요.")
    if not isinstance(value, str) or len(value) > 1200 or not value.isascii():
        raise invalid
    value = value.strip(" ")
    if _repo(value):
        return value, None, None
    if any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise invalid
    url = urlsplit(value)
    if (url.scheme != "https" or url.netloc != _HOST or "\\" in value or "%" in url.path
            or url.query not in ("", "download=true", "download=1")):
        raise invalid
    parts = url.path.removeprefix("/").removesuffix("/").split("/")
    repo = "/".join(parts[:2])
    if not _repo(repo):
        raise invalid
    if len(parts) == 2:
        return repo, None, None
    if len(parts) < 4 or not _PART.fullmatch(parts[3]) or ".." in parts[3]:
        raise invalid
    if parts[2] == "tree" and len(parts) == 4:
        return repo, parts[3], None
    if (parts[2] not in {"blob", "resolve", "raw"} or len(parts) < 5
            or any(not _FILE_PART.fullmatch(p) or ".." in p for p in parts[4:])):
        raise invalid
    return repo, parts[3], "/".join(parts[4:])


def _fetch(path, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("모델 카드 조회 시간 한도에 도달했습니다.")
    conn = http.client.HTTPSConnection(_HOST, timeout=min(remaining, 5))
    try:
        conn.request("GET", path, headers={"User-Agent": "local-llm-compass/card-reader"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"Hugging Face 공개 메타데이터/README 조회 실패 (HTTP {response.status}).")
            chunks = bytearray()
            while len(chunks) <= _BYTE_CAP:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("모델 카드 조회 시간 한도에 도달했습니다.")
                if conn.sock is not None:
                    conn.sock.settimeout(min(remaining, 5))
                chunk = response.read1(min(65536, _BYTE_CAP + 1 - len(chunks)))
                if not chunk:
                    return chunks.decode("utf-8-sig")
                chunks.extend(chunk)
            raise ValueError("카드 또는 메타데이터가 조회 크기 한도를 넘습니다.")
    except (OSError, http.client.HTTPException, UnicodeError) as exc:
        raise ValueError("Hugging Face 공개 카드/메타데이터를 읽지 못했습니다.") from exc
    finally:
        conn.close()


def _metadata(repo, ref, deadline, files=False):
    path = f"/api/models/{repo}" + (f"/revision/{ref}" if ref else "")
    path += "?expand=sha&expand=cardData&expand=tags" + ("&expand=siblings" if files else "")
    try:
        data = json.loads(_fetch(path, deadline))
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Hugging Face 모델 응답이 올바르지 않습니다.") from exc
    if (not isinstance(data, dict) or not _repo(data.get("id"))
            or data["id"].lower() != repo.lower() or not isinstance(data.get("sha"), str)
            or not _SHA.fullmatch(data["sha"]) or (ref and _SHA.fullmatch(ref) and ref != data["sha"])):
        raise ValueError("저장소 또는 고정 revision이 일치하지 않습니다.")
    return data


def _lineage(data):
    meta = data.get("cardData")
    meta = meta if isinstance(meta, dict) else {}
    bases = meta.get("base_model", [])
    entries = bases if isinstance(bases, list) else [bases]
    repos = [b.get("repoId") if isinstance(b, dict) else b for b in entries]
    valid = list(dict.fromkeys(b for b in repos if _repo(b)))
    # HF distinguishes quantized from finetune/adapter/merge relationships. Don't
    # accept an untyped base_model, multiple parents or conflicting relation tags.
    tags = data.get("tags")
    relations = {tag.lower() for tag in tags if isinstance(tag, str)
                 and tag.lower().startswith("base_model:")} if isinstance(tags, list) else set()
    conversion = None
    if len(repos) == len(valid) == 1:
        base = valid[0].lower()
        typed = "base_model:quantized:" + base
        relation = meta.get("base_model_relation")
        if ((relation == "quantized" or (relation is None and typed in relations))
                and relations <= {typed, "base_model:" + base}):
            conversion = valid[0]
    return valid, conversion


_ENGINE = {
    "metal": ("llama.cpp", r"(?<![\w])(?:ik[_-])?llama(?:\.cpp|[-_](?:cpp|cli|server|completion))\b"),
    "mlx": ("MLX-LM", r"\bmlx(?:[-_ ]lm)?\b"),
    "vllm": ("vLLM", r"\bvllm\b"), "sglang": ("SGLang", r"\bsglang\b"),
    "ollama": ("Ollama", r"\bollama\b"), "lmstudio": ("LM Studio", r"\blm\s?studio\b"),
    "transformers": ("Transformers", r"\btransformers\b"),
    "ktransformers": ("KTransformers", r"\bktransformers\b"),
}
_ENGINE = {key: (name, re.compile(pattern, re.I)) for key, (name, pattern) in _ENGINE.items()}
_GUIDANCE = re.compile(r"\b(?:us(?:e|es|ing|age)|run(?:ning)?|supports?|supported|requires?|recommended?|"
                       r"inference|deploy(?:ment)?|serv(?:e|ing)|compatible|quick\s?start|engine|backend|"
                       r"load(?:ing)?|fork|build|git clone|install|from transformers import)\b|실행|사용|지원|권장", re.I)
_GENERIC = re.compile(r"\b(?:benchmarks?|leaderboard|references?|citations?|acknowledg\w+|"
                      r"bibliography|credits?|related work)\b|참고문헌", re.I)
_PREFERENCE = {
    key: re.compile(r"(?:\b(?:recommend(?:ed)?(?: (?:using|engine|backend))?|prefer|best results? with|"
                    r"advise using)\s*[:=]?\s*\[?(?:" + rx.pattern + r")|(?:" + rx.pattern +
                    r")\s*(?:(?:is|are) (?:strongly )?recommended|권장|추천))", re.I)
    for key, (_, rx) in _ENGINE.items()
}
_SUPPORT = re.compile(r"\b(?:supports?|supported|compatible)\b|지원", re.I)
_NEG = re.compile(r"\b(?:not|never|unsupported|incompatible|unavailable|cannot|instead of|"
                  r"doesn['’]t|don['’]t|can['’]t|won['’]t|do not|no support|unverified|untested|avoid)\b|미지원|지원하지", re.I)
_FORK = re.compile(r"\b(?:fork(?:ed)?|patched|unofficial|special build|ik[_-]llama|"
                   r"custom[- ](?:build|version|binary|engine|llama|mlx|vllm|sglang))\b|커스텀 빌드|포크", re.I)
_OPTION = re.compile(r"(?<!\S)(--[a-z][\w-]*|-ngl|-fa|-ctk|-ctv)\b", re.I)
_ROUTING_FLAGS = {"--model", "--model-path", "--hf-repo", "--hf-file", "--prompt", "--help"}
_SETTING = re.compile(r"\b(?:temperature|top[_-][pk]|min[_-]p|n_gpu_layers|ctx_size|max_tokens|"
                      r"flash_attn|enable_thinking)\s*[:=]\s*(?:-?\d+(?:\.\d+)?|true|false|on|off)\b", re.I)
_GITHUB = re.compile(r"(?<![a-z0-9:/=?#.%&])https://github\.com/([a-zA-Z0-9_-]+)/([a-zA-Z0-9_.-]+)"
                     r"((?:/[a-zA-Z0-9_+.~-]+)*)(?=$|[\s)>\]\"'`]|[,;.](?:\s|$))", re.I)
_OFFICIAL = {"metal": {"ggml-org/llama.cpp", "ggerganov/llama.cpp"},
             "mlx": {"ml-explore/mlx-lm", "ml-explore/mlx"}, "vllm": {"vllm-project/vllm"},
             "sglang": {"sgl-project/sglang"}, "ollama": {"ollama/ollama"},
             "transformers": {"huggingface/transformers"}}
_QUANT = re.compile(r"(?<![a-z0-9])((?:UD-)?I?Q\d+(?:_[A-Z0-9]+)*|MXFP[48](?:_MOE)?|"
                    r"NVFP4|BF16|F(?:16|32)|[248]-?bit)(?![a-z0-9_])", re.I)
_RELEASE = re.compile(r"\b(?:b\d{3,8}|v\d+(?:\.\d+){1,3})\b", re.I)
_NAMED_REF = re.compile(r"\b(?:commit|revision|tag|branch)\s+([a-z0-9_.-]{1,80})\b", re.I)


def _quant(value):
    found = _QUANT.findall(value)
    return found[-1].upper().replace("-BIT", "BIT") if found else None


def _implementation(text, backend, custom):
    """Return only a safe repository/build reference, not an unrelated Markdown link."""
    for link in _GITHUB.finditer(text):
        repo = link[1] + "/" + link[2].rstrip(".").removesuffix(".git")
        path = link[3].rstrip("/.")
        if (not _repo(repo) or any(p in (".", "..") for p in path.split("/"))
                or (path and not re.fullmatch(r"/(?:releases(?:/(?:tag|download)/[^/]+(?:/[^/]+)?)?|"
                                              r"(?:tree|commit)/[^/]+)", path))):
            continue
        if (repo.lower() in _OFFICIAL.get(backend, ()) or custom
                or _ENGINE[backend][1].search(repo.split("/")[1])):
            return f"https://github.com/{repo}{path}"
    return None


_LLAMA_BACKENDS = ("metal", "cpu", "cuda", "vulkan", "rocm")


def _card_backends(engine, clause):
    if re.search(r"\bwindows[ -]only\b", clause, re.I) and not re.search(r"\bWSL2?\b", clause, re.I):
        return ["windows-native"]
    apple_only = re.search(r"\b(?:macos|apple silicon|metal)[ -]only\b", clause, re.I)
    if engine == "vllm" and (apple_only or re.search(r"\b(?:cpu|rocm)[ -]only\b", clause, re.I)):
        return ["vllm-noncuda"]
    if engine != "metal":  # The registry's llama.cpp family is keyed by its original Metal backend.
        return [engine]
    listed = [b for b in _LLAMA_BACKENDS if re.search(rf"\b{b}\b", clause, re.I)]
    if apple_only:
        return ["metal"] if listed == ["metal"] else ["metal", "cpu"]
    if re.search(r"\blinux[ -]only\b", clause, re.I):
        return [b for b in listed or ["cpu", "cuda", "vulkan", "rocm"] if b != "metal"]
    return listed or list(_LLAMA_BACKENDS)


def _engines(markdown, url):
    rows = {}
    negative, explicit_stock = set(), set()
    lines = markdown.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":
        start = next((i + 1 for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), len(lines))
    heading = lead = ""
    in_comment = False
    for n in range(start, len(lines)):
        line = lines[n].strip()
        # Ignore oversized lines, not a truncated prefix that could drop a negation.
        if len(line) > 2500:
            continue
        if in_comment:
            if "-->" not in line:
                continue
            line = line.partition("-->")[2]
            in_comment = False
        while "<!--" in line:
            before, _, after = line.partition("<!--")
            _, end, tail = after.partition("-->")
            in_comment = not end
            line = before + tail
        if not line or line.startswith(("```", "~~~")):
            continue
        title = re.match(r"^#{1,6}\s+(.+)", line)
        if title:
            heading, lead = title[1], ""
        if _GENERIC.search(heading):
            continue
        line = line.replace("`", "").replace("**", "")
        for clause in re.split(r";|\s+but\s+|,\s*(?=(?:use|run|instead)\b)|\s+instead,\s+", line, flags=re.I):
            engines = [key for key, (_, rx) in _ENGINE.items() if rx.search(clause)]
            flags = [s for s in _OPTION.findall(clause) if s.lower() not in _ROUTING_FLAGS]
            flags.extend(_SETTING.findall(clause))
            custom = bool(_FORK.search(clause))
            if not engines and (flags or custom or "github.com/" in clause):
                engines = [key for key, (_, rx) in _ENGINE.items() if rx.search(lead or heading)]
                if len(engines) != 1:
                    continue
            if _NEG.search(clause):
                for engine in engines:
                    negative.update(_card_backends(engine, clause))
                continue
            executable = re.search(r"(?:llama-(?:cli|server|completion)|mlx_lm\.\w+|vllm serve|sglang\.launch_server)\b", clause, re.I)
            if (not engines or _GENERIC.search(clause) or not (_GUIDANCE.search(clause)
                    or _GUIDANCE.search(heading) or flags or executable or custom or clause.endswith(":")
                    or (title and any(rx.fullmatch(title[1].strip("` ")) for _, rx in _ENGINE.values())))):
                continue
            for backend in engines:
                name = _ENGINE[backend][0]
                link = _implementation(clause, backend, custom) if len(engines) == 1 else None
                release = _RELEASE.search(clause) if len(engines) == 1 else None
                named = _NAMED_REF.search(clause) if len(engines) == 1 else None
                version = named[1] if named else release[0] if release else None
                pinned = bool(version)
                if link:
                    path = urlsplit(link).path.strip("/").split("/")
                    pinned = (pinned or "/".join(path[:2]).lower() not in _OFFICIAL.get(backend, ())
                              or (len(path) >= 4 and path[2] in {"releases", "commit", "tree"}))
                kind = ("custom" if custom or pinned else "settings" if flags and len(engines) == 1
                        else "standard")
                preferred = _PREFERENCE[backend].search(clause)
                backends = _card_backends(backend, clause)
                if not backends:
                    continue
                backend = backends[0]
                if kind == "standard" and re.search(r"\b(stock|official|upstream|standard)\b|공식", clause, re.I):
                    explicit_stock.update(backends)
                options = tuple(dict.fromkeys(flags[:8])) if kind in {"custom", "settings"} else ()
                if preferred:
                    guidance, label = "recommended", "제작자가 이 엔진을 권장합니다."
                elif _SUPPORT.search(clause):
                    guidance, label = "supported", "카드가 호환·지원을 언급합니다."
                elif executable or flags or re.search(r"\b(?:use|run|using|usage|deploy|serve)\b", clause, re.I):
                    guidance, label = "usage", "카드의 실행 안내·예시입니다."
                else:
                    guidance, label = "mentioned", "카드가 엔진 이름을 언급합니다."
                detail = label + " " + {"standard": "빌드 일치나 속도 우위의 근거는 아닙니다.",
                                       "custom": "별도 포크·빌드 또는 릴리스입니다.",
                                       "settings": "카드 설정 (자동 적용 안 함): " + ", ".join(options)}[kind]
                if kind == "custom":
                    detail += " " + " ".join(part for part in [link, version] if part)
                    if options:
                        detail += " · 카드 옵션은 자동 적용하지 않습니다: " + ", ".join(options)
                key = tuple(backends), kind, link if kind == "custom" else None, version, options
                priority = ("mentioned", "usage", "supported", "recommended")
                if (len(rows) < 64 and key not in rows) or (key in rows and
                        priority.index(guidance) > priority.index(rows[key]["guidance"])):
                    rows[key] = dict(backend=backend, name=name, kind=kind, source=f"{url}#L{n + 1}",
                                     detail=detail.strip(), implementation_url=link, implementation_version=version,
                                     guidance=guidance, backends=backends)
        if not title and line.endswith(":"):
            lead = line
        elif not (line.startswith(("-", "$")) or _OPTION.search(line)):
            lead = ""
    # Never turn a heading/name or example command into a stock build when the
    # same card explicitly disclaims that engine or specifies a build/settings.
    specific = {b for r in rows.values() if r["kind"] != "standard" for b in r["backends"]}
    custom = {b for r in rows.values() if r["kind"] == "custom" for b in r["backends"]}
    explicit_stock.update(b for r in rows.values() if r["guidance"] in {"supported", "recommended"}
                          for b in r["backends"] if b not in custom)
    excluded = (specific - explicit_stock) | negative
    admitted = []
    for row in rows.values():
        allowed = [b for b in row["backends"] if b not in (excluded if row["kind"] == "standard" else negative)]
        if allowed:
            admitted.append(dict(row, backend=allowed[0], backends=allowed))
    return admitted, [f"카드에 미지원·미확인 안내가 있습니다: {_ENGINE[b][0] if b in _ENGINE else b}"
                      for b in sorted(negative)]


def read_card(user_input):
    repo, ref, file = _target(user_input)
    if file == "README.md":
        file = None
    if file and not file.lower().endswith((".gguf", ".safetensors")):
        raise ValueError("README 또는 가중치 파일(GGUF·safetensors) 주소를 입력하세요.")
    deadline = time.monotonic() + _TIME_CAP
    data = _metadata(repo, ref, deadline, files=bool(file))
    repo, sha = data["id"], data["sha"]
    siblings = data.get("siblings")
    if file and (not isinstance(siblings, list) or not any(
            isinstance(s, dict) and s.get("rfilename") == file for s in siblings)):
        raise ValueError("요청한 파일이 고정 revision의 파일 목록에 없습니다.")
    bases, conversion = _lineage(data)
    url = f"{_ROOT}/{repo}/blob/{sha}/README.md"
    engines, notes = _engines(_fetch(f"/{repo}/raw/{sha}/README.md", deadline), url)
    if not engines:
        notes.append("README에서 구체적인 긍정 실행 안내를 찾지 못했습니다. 라이브러리 태그만으로 엔진을 추천하지 않습니다.")
    return dict(repo=repo, revision=sha, url=url, base_repos=bases, quantized_from=conversion,
                explicit_revision=bool(ref and ref != "main"), file=file,
                quantization=_quant(file or repo.split("/")[1]), engines=engines, notes=notes)


def engine_matches(engine, candidate, plan=None):
    """Standard names describe families; custom builds require a server-generated plan."""
    runtime = candidate.get("runtime") or {}
    backend = runtime.get("backend")
    if backend not in engine.get("backends", [engine["backend"]]):
        return False
    if engine["kind"] == "standard":
        return True
    link = engine.get("implementation_url")
    if (engine["kind"] != "custom" or not link or not _GITHUB.fullmatch(link) or not plan
            or plan.get("candidate_id") != candidate.get("candidate_id")
            or plan.get("configuration") != candidate.get("configuration")):
        return False
    for change in plan.get("changes", []):
        build = change.get("runtime") or {}
        if (not build or build.get("backend") != backend or build.get("profile_id") != runtime.get("profile_id")
                or build.get("version") != candidate["configuration"].get("backend_version")
                or not _SHA.fullmatch(build.get("source_revision") or "")):
            continue
        # For MLX the main archive is Python, NOT the engine's source or release.
        if build.get("name") != "llama.cpp":
            continue
        asset = build.get("source") or ""
        match = re.fullmatch(r"(https://github\.com/[\w.-]+/[\w.-]+)/releases/download/([^/]+)/[^/]+", asset)
        if not match:
            continue
        version = engine.get("implementation_version")
        if version and version not in {match[2], build["version"], build["source_revision"]}:
            continue
        if link in {asset, match[1], f"{match[1]}/releases/tag/{match[2]}",
                    f"{match[1]}/commit/{build['source_revision']}", f"{match[1]}/tree/{build['source_revision']}"}:
            return True
    return False


def vllm_source(card):
    """A pinned native snapshot to request from the server, not permission to run it.

    A conversion's metadata identifies the original repository, not its exact historical
    commit. Its current pinned native weights must always be offered as a different file.
    """
    base = card.get("quantized_from")
    if base and not _repo(base):
        raise ValueError("모델 카드의 양자화 원본 저장소를 확인하지 못했습니다.")
    if base and base.casefold() != card["repo"].casefold():
        meta = _metadata(base, None, time.monotonic() + _TIME_CAP)
        return meta["id"], meta["sha"], True
    alternative = ((card.get("file") or "").lower().endswith(".gguf")
                   or card.get("quantization") not in (None, "BF16", "F16"))
    return card["repo"], card["revision"], alternative


def vllm_card_guidance(card, plan):
    """Match the approved official distribution; a command with extra flags isn't a build match."""
    version = plan["engine_version"].removeprefix("v")
    official = "https://github.com/vllm-project/vllm"
    release = {official + "/releases/tag/v" + version, official + "/tree/v" + version}
    matched = []
    for engine in card["engines"]:
        if engine["backend"] != "vllm":
            continue
        if engine["kind"] == "standard":
            matched.append(engine)
        elif engine["kind"] == "custom":
            link, tag = engine.get("implementation_url"), engine.get("implementation_version")
            if (link in release and (not tag or tag.removeprefix("v") == version)
                    or link == official and tag and tag.removeprefix("v") == version):
                matched.append(engine)
    return matched


def _artifact(candidate):
    info = candidate.get("model_info") or {}
    config = candidate["configuration"]
    sha = config.get("model_revision")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        return None
    repo = info.get("repo")
    if info.get("artifact_source"):
        try:
            pinned_repo, ref, file = _target(info["artifact_source"])
        except ValueError:
            return None
        if ref != sha or (repo and pinned_repo.lower() != repo.lower()):
            return None
        return pinned_repo, sha, file
    return (repo, sha, None) if _repo(repo) else None


def _plausible(repo, origin):
    # ONLY limits network fan-out. Identity is decided by the pinned metadata.
    name, root = (r.split("/")[1].lower() for r in (repo, origin))
    return re.search(r"(?:^|[-_.])" + re.escape(root) + r"(?:$|[-_.])", name) is not None


def resolve_candidates(card, candidates, *, platform="mac"):
    """Filter the server's candidates for this host, never turning a card mention into an installer."""
    routes = {"mac": {("metal", "llama.cpp"), ("cpu", "llama.cpp"), ("mlx", "mlx")},
              "nvidia": {("cuda", "llama.cpp"), ("cpu", "llama.cpp")}}
    if platform not in routes:
        raise ValueError("지원하지 않는 카드 실행 환경입니다.")
    repo, sha = card["repo"].lower(), card["revision"]
    converted = (card.get("quantized_from") or "").lower()
    origin = converted or repo
    requested_file, requested_quant = card.get("file"), card.get("quantization")
    notes = list(card.get("notes") or [])
    artifacts = [(c, a) for c in candidates if (a := _artifact(c)) is not None]
    # Memoize negative results too: thousands of context/device variants can share a pin.
    keys = dict.fromkeys((r, s) for _, (r, s, _) in artifacts
                         if (r.lower() != repo or s != sha) and _plausible(r, origin))
    deadline = time.monotonic() + _TIME_CAP

    def lookup(key):
        try:
            return (_lineage(_metadata(*key, deadline))[1] or "").lower()
        except ValueError:
            return None

    selected = list(keys)[:_QUERY_CAP]
    parents = {}
    if selected:
        with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
            parents = dict(zip(selected, pool.map(lookup, selected)))
    if len(keys) > len(selected) or any(v is None for v in parents.values()):
        notes.append("일부 후보는 조회 한도 또는 메타데이터 오류로 원본 관계를 확인하지 못해 제외했습니다.")
    matches, alternatives, blocked = [], [], {}
    has_conversion = False
    for candidate, (r, s, f) in artifacts:
        exact_repo = r.lower() == repo and s == sha
        derived = parents.get((r, s)) == origin
        if not exact_repo and not derived:
            continue
        runtime = candidate.get("runtime") or {}
        backend = runtime.get("backend")
        cfg = candidate["configuration"]
        quant = str(cfg.get("quantization", "")).upper().replace("-BIT", "BIT")
        if platform == "mac" and backend == "metal" and quant == "NVFP4":
            blocked["llama.cpp Metal"] = "현재 Compass Metal 빌드는 NVFP4 커널을 지원하지 않습니다."
            continue
        if (candidate.get("execution_validation") == "FAILED" or cfg.get("workload") != "inference"
                or (backend, cfg.get("backend")) not in routes[platform]):
            blocked[str(backend)] = "현재 장비에서 승인된 추론 경로가 아닙니다."
            continue
        # Same revision and exact file, or a direct conversion of the requested
        # original repository. Conversions do not prove an explicit upstream SHA.
        exact_file = not requested_file or requested_file == f
        if (requested_file and backend == "mlx" and re.fullmatch(r"model[^/]*\.safetensors", requested_file)
                and "/tree/" in ((candidate.get("model_info") or {}).get("artifact_source") or "")):
            # The request's pinned siblings include this root weight and the approved
            # MLX snapshot contract includes all model*.safetensors root weights.
            exact_file = True
        if (exact_repo and exact_file and (not requested_quant or requested_quant == quant)) or (
                derived and not converted and r.lower() != repo and not requested_file
                and not requested_quant and not card.get("explicit_revision")):
            matches.append(candidate)
            has_conversion |= not exact_repo
        elif exact_repo and requested_file and not f and (not requested_quant or requested_quant == quant):
            blocked[r + " · " + quant] = "파일 경로를 대조할 수 없어 요청한 파일로 실행하지 않습니다."
        else:
            alternatives.append(candidate)
    if platform == "mac" and requested_quant == "NVFP4" and "gguf" in (requested_file or repo).lower():
        blocked["llama.cpp Metal"] = "현재 Compass Metal 빌드는 NVFP4 커널을 지원하지 않습니다."
    available = {c["runtime"]["backend"] for group in (matches, alternatives) for c in group}
    for engine in card["engines"]:
        if engine["kind"] != "standard" or available.isdisjoint(engine.get("backends", [engine["backend"]])):
            reason = {"custom": "후보 이름만으로 승인하지 않습니다. 실행 계획의 저장소·빌드 대조가 필요합니다.",
                      "settings": "카드 옵션은 안내만 표시하며 승인된 계획을 변경하지 않습니다.",
                      "standard": "이 장비·파일 조합에 해당 엔진의 승인 후보가 없습니다."}[engine["kind"]]
            blocked[engine["name"] + (" · " + engine["implementation_url"] if engine.get("implementation_url") else "")] = reason
    if has_conversion:
        notes.append("고정된 배포 저장소의 양자화 관계와 원본 ID가 일치합니다. 배포 파일과 원본의 바이트가 같다는 뜻은 아닙니다.")
    if not matches:
        notes.append("요청한 모델·파일로 실행할 수 있는 검증된 추천 후보가 없습니다.")
    if alternatives:
        notes.append("대안은 같은 저장소 또는 양자화 원본의 다른 가중치·revision입니다. 요청 파일을 대신하지 않습니다.")
    return dict(matches=matches, alternatives=alternatives,
                blocked=[dict(name=name, reason=reason) for name, reason in blocked.items()], notes=notes)
