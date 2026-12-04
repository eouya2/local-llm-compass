"""Private, revision-pinned Qwen3 snapshots for the local-owner vLLM trial only."""
from contextlib import contextmanager
import hashlib
from importlib.resources import files
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time

from .cache_manager import _activity
from .model_cache import _check_free_space, _download, download_budget
from .owner_api import agent_identity, OwnerApiError

GIB = 1024**3
SIDECARS = {'config.json', 'generation_config.json', 'tokenizer.json', 'tokenizer_config.json',
            'model.safetensors.index.json'}
REQUIRED = {'config.json', 'tokenizer.json', 'tokenizer_config.json'}
SHARD = re.compile(r'model-(\d{5})-of-(\d{5})\.safetensors')
REPO = re.compile(r'Qwen/Qwen3-(?:(?:0\.6|1\.7|4|8|14|32)B(?:-Base)?|4B-(?:Instruct|Thinking)-2507)')
GPU = re.compile(r'GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def descriptor():
    return json.loads(files('compass_agent.plan_contracts').joinpath('vllm-image.json').read_text('utf-8'))


def checked_plan(plan, agent_root):
    if not agent_root or os.name != 'posix':
        raise ValueError('설치된 로컬 에이전트가 필요합니다.')
    root = Path(agent_root).absolute()
    if root.resolve(strict=True) != root or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o022:
        raise ValueError('에이전트 경로의 심볼릭 링크는 허용하지 않습니다.')
    try:
        _, host = agent_identity(root)
    except OwnerApiError as exc:
        raise ValueError('로컬 에이전트 소유자를 확인할 수 없습니다.') from exc
    pin = descriptor()
    if (not isinstance(plan, dict) or plan.get('host_id') != host or
            any(plan.get(k) != pin[k] for k in ('image', 'image_bytes', 'engine_version')) or
            not re.fullmatch(r'vllm/vllm-openai@sha256:[0-9a-f]{64}', pin['image'])):
        raise ValueError('설치된 소유자 또는 공식 런타임 고정값이 다릅니다.')
    repo, rev, ctx = plan.get('repo'), plan.get('revision'), plan.get('context_length')
    if (not isinstance(repo, str) or not REPO.fullmatch(repo) or not isinstance(rev, str) or
            not re.fullmatch('[0-9a-f]{40}', rev) or
            'device_uuid' in plan or not re.fullmatch(r'gpu-\d{1,4}', str(plan.get('device_id'))) or
            not isinstance(plan.get('gpu_name'), str) or not 0 < len(plan['gpu_name']) <= 256 or
            not all(re.fullmatch(r'\d+(?:\.\d+){1,3}', str(plan.get(k))) for k in ('driver_version', 'compute_capability')) or
            not all(type(plan.get(k)) is int and plan[k] > 0 for k in ('estimated_vram_bytes', 'vram_total_bytes')) or
            type(ctx) is not int or not 512 <= ctx <= 8192):
        raise ValueError('지원하지 않는 모델·리비전·GPU·컨텍스트입니다.')
    total, free = plan['vram_total_bytes'], plan.get('available_vram_bytes')
    pct, budget = plan.get('gpu_memory_utilization_percent'), plan.get('vram_budget_bytes')
    if (type(free) is not int or not 0 < free <= total or type(pct) is not int or
            not 1 <= pct <= min(80, (free-GIB)*100//total) or type(budget) is not int or
            budget != total*pct//100 or plan['estimated_vram_bytes'] > budget):
        raise ValueError('보고서의 GPU 메모리 예산을 확인할 수 없습니다.')
    entries = plan.get('files')
    if (plan.get('precision') not in ('bfloat16', 'float16') or not isinstance(entries, list)
            or not 4 <= len(entries) <= 64+len(SIDECARS)):
        raise ValueError('모델 파일 목록이 올바르지 않습니다.')
    names = set()
    for f in entries:
        if not isinstance(f, dict) or f.keys() != {'path', 'source', 'checksum', 'size_bytes'}:
            raise ValueError('모델 파일 고정값이 올바르지 않습니다.')
        name, size = f['path'], f['size_bytes']
        if (not isinstance(name, str) or name in names or not (name in SIDECARS or
                name == 'model.safetensors' or SHARD.fullmatch(name)) or
                f['source'] != f'https://huggingface.co/{repo}/resolve/{rev}/{name}' or
                not re.fullmatch(r'sha256:[0-9a-f]{64}', str(f['checksum'])) or type(size) is not int or
                not 0 < size <= (16*1024**2 if name == 'tokenizer.json' else 1024**2 if name in SIDECARS else 16*GIB)):
            raise ValueError('안전한 공개 safetensors 파일만 사용할 수 있습니다.')
        names.add(name)
    shards = sorted(n for n in names if SHARD.fullmatch(n))
    if (not REQUIRED <= names or len(shards) > 64 or ('model.safetensors' in names) == bool(shards) or
            ('model.safetensors.index.json' in names) != bool(shards) or
            shards != [f'model-{i:05}-of-{len(shards):05}.safetensors' for i in range(1, len(shards)+1)] or
            type(plan.get('model_bytes')) is not int or
            sum(f['size_bytes'] for f in entries) != plan['model_bytes'] or plan['model_bytes'] > 96*GIB):
        raise ValueError('불완전하거나 크기가 다른 safetensors 스냅샷입니다.')
    return pin


def _key(plan):
    pins = sorted((x['path'], x['checksum'], x['size_bytes']) for x in plan['files'])
    return hashlib.sha256(json.dumps([plan['repo'], plan['revision'], pins]).encode()).hexdigest()


def _stamp(path, *, directory=False):
    st = path.lstat()
    if (not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1) or
            st.st_uid != os.getuid() or st.st_mode & 0o077):
        raise ValueError('공유되거나 소유권이 불분명한 캐시 항목입니다.')
    # Directories change mtime when a receipt is replaced; their identity is enough.
    return [st.st_dev, st.st_ino] if directory else [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _shape(directory, plan):
    model = directory / 'model'
    ids = [_stamp(directory, directory=True), _stamp(model, directory=True)]
    names = {f['path'] for f in plan['files']}
    if {p.name for p in model.iterdir()} != names:
        raise ValueError('스냅샷에 알 수 없는 파일이 있습니다.')
    payloads = {x['path']: _stamp(model / x['path']) for x in plan['files']}
    if any(payloads[x['path']][2] != x['size_bytes'] for x in plan['files']):
        raise ValueError('스냅샷 파일 크기가 다릅니다.')
    return {'dirs': ids, 'payloads': payloads, 'key': _key(plan)}


def _preview(directory, plan):
    if {p.name for p in directory.iterdir()} != {'model', 'receipt.json'}:
        raise ValueError('Compass 전용 스냅샷이 아닙니다.')
    record = directory / 'receipt.json'
    receipt_stamp = _stamp(record)
    if receipt_stamp[2] > 65536:
        raise ValueError('스냅샷 영수증이 올바르지 않습니다.')
    receipt = json.loads(record.read_bytes())
    if (receipt.get('shape') != _shape(directory, plan) or
            not re.fullmatch(r'[a-f0-9]{32}', str(receipt.get('use')))):
        raise ValueError('승인 후 스냅샷이 바뀌었습니다.')
    return {'path': str(directory), 'size_bytes': plan['model_bytes'], 'use': receipt['use'],
            'receipt': receipt_stamp}


def _record(directory, plan):
    value = {'shape': _shape(directory, plan), 'use': secrets.token_hex(16)}
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
        try:
            f.write(json.dumps(value).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, directory / 'receipt.json')
        finally:
            Path(f.name).unlink(missing_ok=True)


def _json(raw):
    def distinct(pairs):
        result = dict(pairs)
        if len(pairs) != len(result):
            raise ValueError('JSON 키가 중복됩니다.')
        return result
    obj = json.loads(raw, object_pairs_hook=distinct)
    if not isinstance(obj, dict):
        raise ValueError('올바른 모델 메타데이터가 아닙니다.')
    return obj


def _tensors(path, dtype):
    with path.open('rb') as f:
        n = int.from_bytes(f.read(8), 'little')
        if not 2 <= n <= 16*1024**2:
            raise ValueError('safetensors 헤더가 아닙니다.')
        header = _json(f.read(n))
        size = os.fstat(f.fileno()).st_size - 8 - n
    header.pop('__metadata__', None)
    offsets = []
    for spec in header.values():
        if not isinstance(spec, dict) or spec.get('dtype') != dtype:
            raise ValueError('BF16/FP16 dense 가중치만 지원합니다.')
        dims, span = spec.get('shape'), spec.get('data_offsets')
        if (not isinstance(dims, list) or len(dims) > 8 or any(type(x) is not int or not 1 <= x <= 2**32 for x in dims) or
                not isinstance(span, list) or len(span) != 2 or any(type(x) is not int for x in span) or
                span[1] - span[0] != 2*math.prod(dims)):
            raise ValueError('잘못된 safetensors 텐서 레이아웃입니다.')
        offsets.append(span)
    end = 0
    for start, stop in sorted(offsets):
        if start != end:
            raise ValueError('잘못된 safetensors 오프셋입니다.')
        end = stop
    if not offsets or end != size:
        raise ValueError('불완전한 safetensors 파일입니다.')
    return header.keys()


def _validate_model(model, plan):
    configs = {f['path']: _json((model / f['path']).read_bytes()) for f in plan['files'] if f['path'] in SIDECARS}
    cfg, tok = configs['config.json'], configs['tokenizer_config.json']
    bpe = configs['tokenizer.json'].get('model')
    if not isinstance(bpe, dict) or bpe.get('type') != 'BPE' or not bpe.get('vocab') or not bpe.get('merges'):
        raise ValueError('내장 Qwen3 BPE 토크나이저만 지원합니다.')
    if (cfg.get('model_type') != 'qwen3' or cfg.get('architectures') != ['Qwen3ForCausalLM'] or
            cfg.get('torch_dtype', cfg.get('dtype')) != plan['precision'] or
            tok.get('tokenizer_class') not in ('Qwen2Tokenizer', 'Qwen2TokenizerFast') or
            type(cfg.get('max_position_embeddings')) is not int or cfg['max_position_embeddings'] < plan['context_length'] or
            any(k in obj for obj in configs.values() for k in (
                'auto_map', 'quantization_config', 'quantization', 'compression_config', 'custom_pipelines',
                'configuration_files', 'trust_remote_code', 'gguf_file', 'fast_tokenizer_files')) or
            any(k.endswith('_file') and v is not None for k, v in tok.items())):
        raise ValueError('안전한 내장 Qwen3 텍스트 모델/토크나이저 구성이 아닙니다.')
    mapping = {}
    for f in plan['files']:
        if f['path'].endswith('.safetensors'):
            for t in _tensors(model / f['path'], {'bfloat16': 'BF16', 'float16': 'F16'}[plan['precision']]):
                if t in mapping:
                    raise ValueError('중복된 텐서입니다.')
                mapping[t] = f['path']
    index = configs.get('model.safetensors.index.json')
    if index is not None and index.get('weight_map') != mapping:
        raise ValueError('샤드 인덱스와 실제 텐서가 다릅니다.')
    for k in ('num_hidden_layers', 'num_key_value_heads', 'head_dim'):
        if type(cfg.get(k)) is not int or not 0 < cfg[k] <= 16384:
            raise ValueError('KV 캐시 크기를 확인할 수 없습니다.')
    weight = sum(f['size_bytes'] for f in plan['files'] if f['path'].endswith('.safetensors'))
    return weight + 2*GIB + 4*cfg['num_hidden_layers']*cfg['num_key_value_heads']*cfg['head_dim']*plan['context_length']


def _cache(agent_root):
    return Path(agent_root) / 'card-vllm-cache'


def preview_delete(plan, *, agent_root):
    checked_plan(plan, agent_root)
    with _activity(_cache(agent_root), exclusive=True, create=False) as root:
        if root is None or not (root / _key(plan)).exists():
            return None
        return _preview(root / _key(plan), plan)


def delete_snapshot(plan, *, agent_root, preview):
    """Recheck the exact displayed receipt under the trial lock. Never touch Docker images."""
    checked_plan(plan, agent_root)
    with _activity(_cache(agent_root), exclusive=True, create=False) as root:
        if root is None or not preview or _preview(root / _key(plan), plan) != preview:
            raise ValueError('삭제 미리보기 이후 스냅샷이 바뀌었거나 재사용됐습니다.')
        directory = root / _key(plan)
        for f in plan['files']:
            (directory / 'model' / f['path']).unlink()
        (directory / 'model').rmdir()
        (directory / 'receipt.json').unlink()
        directory.rmdir()


@contextmanager
def snapshot(plan, agent_root, cancel, *, allow_model_download):
    """Caller has consented. Hold the cache lock through use, not just acquisition."""
    with _activity(_cache(agent_root), exclusive=True) as root:
        final = root / _key(plan)
        created = not final.exists()
        if created:
            if not allow_model_download:
                raise ValueError('캐시가 바뀌었습니다. 모델 다운로드를 다시 승인하세요.')
            _check_free_space(root, plan['model_bytes'])
            with tempfile.TemporaryDirectory(dir=root, prefix='.stage-') as temp:
                directory = Path(temp) / 'snapshot'
                directory.mkdir(mode=0o700)
                model = directory / 'model'
                model.mkdir(mode=0o700)
                for f in plan['files']:
                    _download(f['source'], model / f['path'], f['size_bytes'], f['checksum'],
                              time.monotonic() + download_budget(120, f['size_bytes']), cancel)
                estimate = _validate_model(model, plan)
                _record(directory, plan)
                directory.rename(final)
        else:
            before = _preview(final, plan)
            for f in plan['files']:
                digest = hashlib.sha256()
                with (final / 'model' / f['path']).open('rb') as source:
                    while chunk := source.read(1024**2):
                        if cancel.is_set():
                            raise RuntimeError('모델 검증을 중단했습니다.')
                        digest.update(chunk)
                if 'sha256:' + digest.hexdigest() != f['checksum']:
                    raise ValueError('캐시 SHA-256 검증에 실패했습니다.')
            estimate = _validate_model(final / 'model', plan)
            if _preview(final, plan) != before:
                raise ValueError('검증 중 스냅샷이 바뀌었습니다.')
            _record(final, plan)  # reuse invalidates an earlier comparison's deletion approval
        yield final / 'model', estimate, _preview(final, plan) if created else None
