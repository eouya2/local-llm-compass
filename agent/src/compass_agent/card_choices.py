"""Selection helpers for comparing already admitted model-card routes, never installers."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from .owner_api import ENGINE_KO, observed, tuning_key


def platform_for(report):
    """Discovery only. The recommendation and the separate vLLM admission remain authoritative."""
    system = report['system']
    os_name, arch, context = (observed(system.get(k)) for k in ('os', 'architecture', 'execution_context'))
    if os_name == 'macos' and arch in ('arm64', 'aarch64'):
        return 'mac'
    if os_name != 'linux' or arch != 'x86_64' or not (
            context == 'native_host' or context == 'wsl' and observed(system.get('wsl_version')) == 2):
        return None
    dedicated = {p['id'] for p in report['memory']['pools'] if p['kind'] == 'dedicated_vram' and p['scope'] == 'device'}
    devices = report['gpu_inventory']['devices']
    if any(observed(g.get('vendor')) == 'nvidia' and dedicated.intersection(g['memory_pool_ids']) for g in devices):
        return 'nvidia'
    return None


def sole_cuda_device(report):
    """A report id isn't a CUDA ordinal. Other known vendors don't make CUDA0 ambiguous."""
    devices = report['gpu_inventory']['devices']
    if any(not observed(g.get('vendor')) for g in devices):
        return None
    nvidia = [g['id'] for g in devices if observed(g.get('vendor')) == 'nvidia']
    return nvidia[0] if len(nvidia) == 1 else None


@dataclass(frozen=True)
class LocalVllm:
    """A local owner preview. Not a server recommendation, installation plan or job candidate."""
    plan: dict
    alternative: bool
    sole_device: str | None
    sampling: dict | None = None


def route_model(item):
    if isinstance(item, LocalVllm):
        return item.plan['repo'] + '@' + item.plan['revision'][:12]
    return (item.get('model_info') or {}).get('repo') or item['configuration']['model_id']


def choice_key(item):
    if isinstance(item, LocalVllm):
        p = item.plan
        return ('local-vllm', p['repo'], p['revision'], p['image'], p['device_id'], p['gpu_name'],
                p['vram_total_bytes'], p['context_length'], p['precision'])
    config, runtime = item['configuration'], item['runtime']
    return (tuning_key(item), config['backend_version'], runtime['device_id'], config['context_length'], config['batch_size'])


def route_name(item):
    if isinstance(item, LocalVllm):
        p = item.plan
        return f"vLLM {p['engine_version']} · safetensors {p['precision']} · 문맥 {p['context_length']:,}"
    conf, runtime = item['configuration'], item['runtime']
    return f"{ENGINE_KO.get(runtime['backend'], runtime['backend'])} {conf['backend_version']} · {conf['quantization']} · 문맥 {conf['context_length']:,}"


def comparable(left, right):
    if isinstance(right, LocalVllm):
        left, right = right, left
    if isinstance(left, LocalVllm):
        return (not isinstance(right, LocalVllm) and right['runtime']['backend'] == 'cuda'
                and right['runtime']['device_id'] == left.sole_device == left.plan['device_id']
                and right['configuration']['context_length'] == left.plan['context_length'])
    a, b = left['configuration'], right['configuration']
    return (left['runtime']['profile_id'] != right['runtime']['profile_id'] and
            all(a[k] == b[k] for k in ('context_length', 'batch_size')))


def preference_path(root, host, card):
    identity = [host, card['repo'], card['revision'], card.get('file'), card.get('quantization')]
    key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    return Path(root) / ('card-choice-' + key + '.json')


def saved_choice(path, candidates):
    if path is None:
        return None
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > 4096:
                return None
            key = json.loads(f.read(4097))
    except (OSError, ValueError):
        return None
    return next((c for c in candidates if list(choice_key(c)) == key), None)


def save_choice(path, candidate):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.card-choice-', delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(json.dumps(choice_key(candidate)).encode())
            f.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
