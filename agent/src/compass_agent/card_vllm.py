"""Opt-in local-owner vLLM trial. No worker lease, daemon reconfiguration, published port or shell."""
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
import selectors
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time

from .card_vllm_model import GIB, GPU, checked_plan, delete_snapshot, preview_delete, snapshot
from .card_vllm_desktop import integration_socket, local_desktop_peer, safe_os_entry
from .chat_session import SAMPLING
from .model_cache import _check_free_space


# All executable text here is installed with Compass, never taken from a card or model.
# A WSL/container toolkit which ignores --gpus device=... must fail BEFORE running the engine.
_GPU_CHECK = '''import os, sys, torch
if torch.cuda.device_count() != 1 or str(torch.cuda.get_device_properties(0).uuid).lower() != sys.argv[1].lower():
    sys.exit("CUDA device assignment mismatch")
'''
_BOOT = _GPU_CHECK + '''os.execv(sys.executable, [sys.executable, '-I', '-m', 'vllm.entrypoints.openai.api_server', *sys.argv[2:]])
'''
_PROVE_MOUNT = _GPU_CHECK + '''from pathlib import Path
nonce = Path('/proof').read_bytes()
if len(nonce) != 32: sys.exit(1)
print(nonce.hex(), flush=True)
'''
_READY = '''import http.client, time
for _ in range(600):
    c = http.client.HTTPConnection('127.0.0.1', 8000, timeout=2)
    try:
        c.request('GET','/health')
        if c.getresponse().status == 200: break
    except OSError: pass
    finally: c.close()
    time.sleep(1)
else: raise SystemExit(1)
'''
# Timestamp on the API's loopback client, before Docker transports a delta to the UI.
# 0.10.2 continuous_usage_stats is cumulative on EACH choice; do not count text chunks as tokens.
_STREAM = '''import http.client, json, os, sys, time
body = sys.stdin.buffer.read(262145)
if len(body) > 262144: raise SystemExit(1)
c = http.client.HTTPConnection('127.0.0.1', 8000, timeout=90)
t = time.monotonic()
c.request('POST', '/v1/completions', body, {'Content-Type':'application/json','Authorization':'Bearer '+os.environ['VLLM_API_KEY']})
r = c.getresponse()
if r.status != 200:
    print(json.dumps({'error_status':r.status}), flush=True); raise SystemExit(1)
while True:
    line = r.readline(131073)
    elapsed = time.monotonic()-t
    if not line or len(line) > 131072: raise SystemExit(1)
    if not line.startswith(b'data: '): continue
    data = line[6:].strip()
    if data == b'[DONE]': break
    chunk = json.loads(data)
    choices = chunk['choices']
    print(json.dumps([elapsed, choices[0]['text'] if choices else None, chunk['usage']['completion_tokens']]), flush=True)
print('"done"', flush=True)
'''


def _program(*choices):
    """Only an installed OS tool, never a card-supplied path, alias or untrusted PATH entry."""
    for choice in choices:
        try:
            path = Path(choice).resolve(strict=True)
            for p in (path, *path.parents):
                if not safe_os_entry(p):
                    raise ValueError('시스템 관리 도구의 소유권을 확인할 수 없습니다.')
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
        except FileNotFoundError:
            continue
    raise ValueError(f'설치된 {Path(choices[0]).name} 명령을 찾을 수 없습니다.')


def _socket():
    # Reject non-default contexts, even when the local default socket also exists.
    # We do not scan contexts or silently replace an active remote daemon with another daemon.
    config = Path(os.environ.get('DOCKER_CONFIG') or Path.home()/'.docker') / 'config.json'
    context = os.environ.get('DOCKER_CONTEXT')
    if not context and config.exists():
        with config.open('rb') as f:
            raw = f.read(1024**2+1)
        if len(raw) > 1024**2:
            raise ValueError('Docker 컨텍스트를 확인할 수 없습니다.')
        context = json.loads(raw).get('currentContext')
    if context not in ('default', '', None) or os.environ.get('DOCKER_TLS_VERIFY') or os.environ.get('DOCKER_CERT_PATH'):
        raise ValueError('기본 로컬 Unix Docker 데몬만 지원합니다. 원격 컨텍스트는 사용할 수 없습니다.')
    uid = os.getuid()
    allowed = {'unix:///var/run/docker.sock': ('/run/docker.sock', 0),
               'unix:///run/docker.sock': ('/run/docker.sock', 0),
               f'unix:///run/user/{uid}/docker.sock': (f'/run/user/{uid}/docker.sock', uid)}
    setting = os.environ.get('DOCKER_HOST') or 'unix:///var/run/docker.sock'
    wsl = platform.system() == 'Linux' and 'wsl2' in platform.release().lower()
    if setting not in allowed:
        if not wsl or not setting.startswith('unix://') or not integration_socket(setting[7:]):
            raise ValueError('원격 또는 확인할 수 없는 Docker 소켓은 사용할 수 없습니다.')
        allowed[setting] = (setting[7:], 0)
    canonical, owner = allowed[setting]
    path = Path(canonical)
    resolved = path.resolve(strict=True)
    if resolved != path:
        if not (wsl and path == Path('/run/docker.sock') and path.lstat().st_uid == 0
                and owner == 0 and integration_socket(resolved)):
            raise ValueError('다른 Docker 소켓을 가리키는 링크입니다.')
        path = resolved
    attrs = path.lstat()
    if not stat.S_ISSOCK(attrs.st_mode) or attrs.st_uid != owner or attrs.st_mode & 0o002:
        raise ValueError('로컬 Docker 소켓 소유권을 확인할 수 없습니다.')
    # A local filename alone does not make an ssh/socat-forwarded socket a local engine.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        client.connect(str(path))
        pid, uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != owner:
        raise ValueError('Docker 소켓 상대 소유자가 다릅니다.')
    if wsl and owner == 0 and local_desktop_peer(path, pid, _program):
        return 'unix://' + str(path), True
    if pid <= 0 or path != Path(canonical) or integration_socket(path):
        raise ValueError('Docker Desktop의 로컬 WSL 통합 소켓을 확인할 수 없습니다.')
    if pid == 1 and uid == 0 and Path('/proc/1/comm').read_text().strip() == 'systemd':
        ctl = _program('/usr/bin/systemctl')
        if _run([ctl, 'show', 'docker.socket', '-p', 'Triggers', '--value'])[1] != 'docker.service':
            raise ValueError('로컬 Docker socket-activation을 확인할 수 없습니다.')
        pid = int(_run([ctl, 'show', 'docker.service', '-p', 'MainPID', '--value'])[1])
    proc = Path('/proc') / str(pid)
    if proc.stat().st_uid != owner or (proc/'comm').read_text().strip() != 'dockerd':
        raise ValueError('전달된 Docker 소켓은 지원하지 않습니다. 로컬 dockerd가 필요합니다.')
    # A root-owned service is trusted by the OS. Also verify the executable identity
    # for owner-provided rootless sockets (their creator can choose any process name).
    if owner != 0 and (proc/'exe').resolve(strict=True) != Path(_program('/usr/bin/dockerd', '/usr/local/bin/dockerd')):
        raise ValueError('rootless Docker 데몬의 실행 파일을 확인할 수 없습니다.')
    return 'unix://' + canonical, False


def _platform():
    release = platform.release().lower()
    if (platform.system() != 'Linux' or platform.machine().lower() not in ('x86_64', 'amd64') or
            Path('/.dockerenv').exists() or Path('/run/.containerenv').exists() or
            ('microsoft' in release and 'wsl2' not in release)):
        raise ValueError('vLLM은 Linux x86_64 네이티브 또는 WSL2 로컬 에이전트에서만 지원합니다.')
    return 'wsl' if 'wsl2' in release else 'linux'


def _remaining(cancel, deadline):
    if cancel is not None and cancel.is_set():
        raise RuntimeError('로컬 vLLM 실행을 중단했습니다.')
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError('로컬 vLLM 응답 시간이 초과되었습니다.')
    return min(0.2, remaining)


def _run(args, *, env=None, timeout=10, cancel=None, check=True):
    deadline = time.monotonic() + timeout
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env if env is not None else {'PATH': os.defpath, 'LANG': 'C'}) as p:
        try:
            while True:
                try:
                    out, _ = p.communicate(timeout=_remaining(cancel, deadline))
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if p.poll() is None:
                p.kill()
        if check and p.returncode:
            raise RuntimeError('로컬 Docker/NVIDIA 명령을 실행할 수 없습니다. 데몬 권한과 Container Toolkit을 확인하세요.')
        return p.returncode, out.decode('utf-8', errors='strict').strip()


def _version(version):
    if not isinstance(version, str) or not re.fullmatch(r'\d{1,5}(?:\.\d{1,5}){1,3}', version):
        raise ValueError('버전을 확인할 수 없습니다.')
    return tuple(int(x) for x in version.split('.'))


def _gpu(plan, pin, estimate, cancel):
    system = _platform()
    smi = _program('/usr/bin/nvidia-smi', '/usr/lib/wsl/lib/nvidia-smi')
    _, out = _run([smi, '--query-gpu=uuid,name,driver_version,compute_cap,memory.total,memory.free',
                   '--format=csv,noheader,nounits'], cancel=cancel)
    matches = []
    for row in out.splitlines():
        fields = [s.strip() for s in row.split(',')]
        if len(fields) != 6 or not GPU.fullmatch(fields[0]):
            raise ValueError('로컬 NVIDIA GPU를 확인할 수 없습니다.')
        identity, model, driver, cc, total, free = fields
        if (model != plan['gpu_name'] or driver != plan['driver_version'] or
                cc != plan['compute_capability'] or int(total)*1024**2 != plan['vram_total_bytes']):
            continue
        matches.append((identity, driver, cc, int(total)*1024**2, int(free)*1024**2))
    if len(matches) != 1:
        raise ValueError('보고서의 GPU와 일치하는 로컬 장치를 하나로 특정할 수 없습니다.')
    identity, driver, cc, total, free = matches[0]
    reserved = total*plan['gpu_memory_utilization_percent']//100
    if (_version(driver) < _version(pin['min_driver_'+system]) or
            _version(cc) < _version(pin['min_compute_capability']) or _version(cc)[0] not in (8, 9, 10, 12) or
            not 0 < estimate <= reserved <= free-GIB):
        raise ValueError('GPU 드라이버·컴퓨트 능력 또는 현재 여유 전용 메모리가 부족합니다.')
    return identity


class _Docker:
    def __init__(self, config):
        endpoint, self.desktop_wsl = _socket()
        self.prefix = [_program('/usr/bin/docker', '/usr/local/bin/docker'), '--config', config, '--host', endpoint]
        self.env = {'PATH': os.defpath, 'LANG': 'C', 'HOME': config}

    def run(self, args, **kw):
        return _run(self.prefix+args, env=self.env, **kw)

    def prerequisites(self, plan, cancel=None):
        fields = '{{.OSType}}|{{.Architecture}}|{{json .SecurityOptions}}|{{json .Runtimes}}|{{.OperatingSystem}}|{{.DockerRootDir}}'
        _, value = self.run(['info', '--format', fields], cancel=cancel)
        os_type, arch, options, runtimes, operating_system, daemon_dir = value.split('|', 5)
        # Desktop can expose NVIDIA GPU requests without listing a separate named runtime.
        # Its bind+GPU attestation below is mandatory before any model is staged.
        if (os_type != 'linux' or arch not in ('x86_64', 'amd64') or
                (operating_system != 'Docker Desktop' if self.desktop_wsl else 'nvidia' not in json.loads(runtimes))):
            raise ValueError('로컬 Linux amd64 Docker와 NVIDIA Container Toolkit이 필요합니다.')
        user = '0:0' if 'name=rootless' in json.loads(options) else f'{os.getuid()}:{os.getgid()}'
        return user, None if self.desktop_wsl else Path(daemon_dir)

    def cached(self, plan, cancel):
        status, image = self.run(['image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}|{{json .RepoDigests}}',
                                  plan['image']], check=False, cancel=cancel)
        if status:
            return False
        target, digests = image.split('|', 1)
        names = json.loads(digests)
        accepted = {plan['image'], 'docker.io/'+plan['image']}
        if target != 'linux/amd64' or not isinstance(names, list) or not any(name in accepted for name in names):
            raise ValueError('공식 Docker 이미지 다이제스트 또는 플랫폼이 다릅니다.')
        return True


def _inspection(docker, plan, agent_root, cancel):
    user, daemon_dir = docker.prerequisites(plan, cancel)
    image_cached = docker.cached(plan, cancel)
    model_bytes = 0 if preview_delete(plan, agent_root=agent_root) else plan['model_bytes']
    image_bytes = 0 if image_cached else plan['image_bytes']
    # Compressed transfer is known exactly; decompressed storage isn't. Allow three
    # archive sizes plus our usual headroom, adding the model on a shared volume.
    cache = Path(agent_root) / 'card-vllm-cache'
    volume = cache if cache.exists() else Path(agent_root)
    if image_bytes and daemon_dir is not None:
        if not daemon_dir.is_absolute() or not daemon_dir.is_dir():
            raise ValueError('Docker 이미지 저장소의 여유 공간을 확인할 수 없습니다.')
        same = daemon_dir.stat().st_dev == volume.stat().st_dev
        _check_free_space(daemon_dir, 3*image_bytes + (model_bytes if same else 0))
    if model_bytes:
        _check_free_space(volume, model_bytes)
    return user, {'device_id': plan['device_id'], 'image': plan['image'], 'image_cached': image_cached,
                  'desktop_wsl': daemon_dir is None, 'image_storage_known': daemon_dir is not None,
                  'image_bytes': plan['image_bytes'], 'model_bytes': plan['model_bytes'], 'model_download_bytes': model_bytes,
                  'download_bytes': model_bytes + image_bytes, 'context_length': plan['context_length']}


def inspect_trial(plan, *, agent_root):
    """No pull, download or container creation; shared images are never removed."""
    pin = checked_plan(plan, agent_root)
    _gpu(plan, pin, plan['estimated_vram_bytes'], None)
    with tempfile.TemporaryDirectory() as config:
        return _inspection(_Docker(config), plan, agent_root, None)[1]


def _bind(source, destination):
    if re.search(r'[,"\x00-\x1f]', str(source)):
        raise ValueError('Docker bind mount에 안전하지 않은 경로입니다.')
    return f'type=bind,src={source},dst={destination},readonly'


def _isolation(user, gpu, name, token):
    return ['create', '--pull=never', '--platform=linux/amd64', '--name', name, '--label', 'compass.trial='+token,
            '--network=none', '--ipc=private', '--shm-size=1g', '--read-only', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--pids-limit=512', '--user', user, '--log-driver=none',
            '--tmpfs', '/tmp:rw,nosuid,nodev,exec,size=2g,mode=1777', '--gpus', 'device='+gpu,
    ]


def _args(plan, model, user, gpu, name, token):
    return _isolation(user, gpu, name, token) + [
            '--mount', _bind(model, '/model'), '-e', 'HF_HUB_OFFLINE=1',
            '-e', 'TRANSFORMERS_OFFLINE=1', '-e', 'VLLM_NO_USAGE_STATS=1', '-e', 'DO_NOT_TRACK=1',
            '-e', 'HOME=/tmp', '-e', 'XDG_CACHE_HOME=/tmp/cache', '-e', 'VLLM_API_KEY',
            '-e', 'VLLM_HOST_IP=127.0.0.1', '-e', 'GLOO_SOCKET_IFNAME=lo', '-e', 'NCCL_SOCKET_IFNAME=lo',
            '--entrypoint', '/usr/bin/python3', plan['image'], '-I', '-c', _BOOT, gpu[4:],
            '--model', '/model', '--served-model-name', 'compass-local', '--host', '127.0.0.1', '--port', '8000',
            '--load-format', 'safetensors', '--generation-config', 'vllm', '--enforce-eager',
            '--gpu-memory-utilization', f"{plan['gpu_memory_utilization_percent']/100:.2f}",
            '--max-num-seqs', '1', '--max-model-len', str(plan['context_length'])]


@contextmanager
def _container(docker, args, name, token, cancel):
    cid = None
    try:
        # Once sent, wait for create's receipt even if the UI cancels: we need the exact ID to clean up.
        _remaining(cancel, time.monotonic()+45)
        _, result = docker.run(args, timeout=45)
        if not re.fullmatch('[a-f0-9]{64}', result):
            raise RuntimeError('생성한 컨테이너 ID를 확인할 수 없습니다.')
        cid = result
        yield cid
    finally:
        if cid is None:
            # Creation can have reached the daemon before the CLI was interrupted.
            rc, out = docker.run(['container', 'inspect', '--format', '{{.Id}}|{{index .Config.Labels "compass.trial"}}',
                                  name], check=False)
            if not rc:
                found, _, label = out.partition('|')
                if re.fullmatch('[a-f0-9]{64}', found) and label == token:
                    cid = found
        if cid:
            rc, _ = docker.run(['rm', '--force', '--volumes', cid], timeout=45, check=False)
            if rc:
                raise RuntimeError(f'전용 컨테이너 정리를 확인할 수 없습니다. 로컬 Docker에서 확인하세요: {name}')


def _desktop_proof(docker, image, agent_root, gpu, user, cancel):
    # Never send the nonce in the request. A valid reply proves the VM sees THIS
    # distro's freshly created read-only file and exactly the GPU seen by local nvidia-smi.
    # Mount only the disposable file, not the agent root, credentials, weights or home.
    with tempfile.NamedTemporaryFile(dir=agent_root) as f:
        nonce = secrets.token_bytes(32)
        f.write(nonce)
        f.flush()
        label = secrets.token_hex(16)
        name = 'compass-desktop-proof-'+label
        args = _isolation(user, gpu, name, label) + ['--mount', _bind(f.name, '/proof'), '--entrypoint',
                '/usr/bin/python3', image, '-I', '-c', _PROVE_MOUNT, gpu[4:]]
        with _container(docker, args, name, label, cancel) as cid:
            _, seen = docker.run(['start', '--attach', cid], timeout=90, cancel=cancel)
            if not secrets.compare_digest(seen, nonce.hex()):
                raise ValueError('Docker Desktop에서 현재 WSL 파일 경로와 단일 GPU를 확인할 수 없습니다.')


def _sampling(value):
    if value is None:
        value = SAMPLING
    ranges = {'temperature': (0, 2), 'top_p': (0, 1), 'top_k': (0, 10000), 'min_p': (0, 1),
              'repetition_penalty': (0, 10), 'presence_penalty': (-2, 2)}
    if (not isinstance(value, dict) or not {'temperature', 'top_p'} <= value.keys() <= ranges.keys() or
            any(type(n) not in (int, float) or not math.isfinite(n) or not ranges[k][0] <= n <= ranges[k][1]
                for k, n in value.items()) or value['top_p'] == 0 or value.get('repetition_penalty') == 0 or
            type(value.get('top_k', 0)) is not int):
        raise ValueError('지원하지 않는 생성 샘플링 설정입니다.')
    # llama.cpp uses zero for disabled top-k, vLLM uses -1.
    return {**value, 'top_k': value.get('top_k') or -1}


def _request(messages, max_tokens, repo, sampling):
    if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
        raise ValueError('빈 대화 또는 너무 긴 대화입니다.')
    parts = []
    for message in messages:
        if (not isinstance(message, dict) or message.keys() != {'role', 'content'} or
                message['role'] not in ('user','assistant','system') or not isinstance(message['content'], str) or
                len(message['content']) > 65536):
            raise ValueError('텍스트 대화만 지원합니다.')
        parts.extend(('<|im_start|>', message['role'], '\n', message['content'], '<|im_end|>\n'))
    # Compass renders the admitted family's assistant prefix, NOT Jinja from the repository.
    parts.append('<|im_start|>assistant\n')
    if repo.endswith('-Thinking-2507'):
        parts.append('<think>\n')
    elif not repo.endswith('-Instruct-2507'):
        parts.append('<think>\n\n</think>\n\n')
    data = json.dumps({'model': 'compass-local', 'prompt': ''.join(parts), 'max_tokens': max_tokens,
                       **sampling, 'seed': 1, 'stop': ['<|im_end|>', '<|endoftext|>'], 'stream': True,
                       'stream_options': {'include_usage': True, 'continuous_usage_stats': True}},
                      ensure_ascii=False).encode()
    if len(data) > 262144:
        raise ValueError('대화 입력이 너무 큽니다.')
    return data


def _events(docker, cid, payload, cancel):
    args = docker.prefix + ['exec', '-i', cid, '/usr/bin/python3', '-I', '-c', _STREAM]
    deadline = time.monotonic() + 300
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=docker.env, bufsize=0) as p:
        try:
            with selectors.DefaultSelector() as sel:
                for stream, event in ((p.stdin, selectors.EVENT_WRITE), (p.stdout, selectors.EVENT_READ)):
                    os.set_blocking(stream.fileno(), False)
                    sel.register(stream, event)
                pending = memoryview(payload)
                buf = bytearray()
                total = 0
                while sel.get_map():
                    for key, event in sel.select(_remaining(cancel, deadline)):
                        if event == selectors.EVENT_WRITE:
                            pending = pending[os.write(key.fd, pending):]
                            if not pending:
                                sel.unregister(key.fileobj)
                                p.stdin.close()
                        else:
                            chunk = os.read(key.fd, 65536)
                            if not chunk:
                                sel.unregister(key.fileobj)
                                continue
                            total += len(chunk)
                            if total > 4*1024**2:
                                raise ValueError('응답 크기 제한을 넘었습니다.')
                            buf.extend(chunk)
                            while (end := buf.find(b'\n')) >= 0:
                                yield json.loads(buf[:end])
                                del buf[:end+1]
                while p.poll() is None:
                    time.sleep(_remaining(cancel, deadline))
                if buf or p.returncode:
                    raise RuntimeError('로컬 모델이 응답을 마치지 못했습니다.')
        finally:
            if p.poll() is None:
                p.kill()


class _Trial:
    def __init__(self, docker, cid, cancel, cap, preview, repo, sampling):
        self.docker, self.cid, self.cancel = docker, cid, cancel
        self.cap, self.cleanup_preview, self.repo, self.sampling = cap, preview, repo, sampling

    def chat(self, messages, *, on_text=None):
        """One bounded deterministic turn. No invented prompt rate; single-delta decode rate is unknown."""
        parts, done, count = [], False, 0
        first = last = first_content = None
        first_count = 0
        events = _events(self.docker, self.cid, _request(messages, self.cap, self.repo, self.sampling), self.cancel)
        try:
            for item in events:
                if item == 'done':
                    done = True
                    continue
                if isinstance(item, dict) and item.get('error_status') == 400:
                    raise ValueError('입력을 거부했습니다. 대화 길이와 최대 생성 토큰을 줄여 보세요.')
                if done or not isinstance(item, list) or len(item) != 3:
                    raise ValueError('잘못된 vLLM 스트림입니다.')
                elapsed, text, n = item
                if (type(elapsed) not in (int,float) or not math.isfinite(elapsed) or elapsed < (last or 0) or
                        type(n) is not int or not count <= n <= self.cap or
                        (text is None and n != count) or (text is not None and not isinstance(text, str))):
                    raise ValueError('잘못된 vLLM 사용량입니다.')
                if n > count and text is not None:
                    if first is None:
                        first, first_count = elapsed, n
                    last = elapsed
                count = n
                if text:
                    if first_content is None:
                        first_content = elapsed
                    parts.append(text)
                    if on_text:
                        on_text(text)
            if not done:
                raise RuntimeError('로컬 모델의 응답이 중단됐습니다.')
        finally:
            events.close()
        rate = (count-first_count)/(last-first) if first is not None and last > first else None
        return {'text': ''.join(parts), 'completion_tokens': count, 'first_content_seconds': first_content,
                'generation_tokens_per_second': rate, 'prompt_tokens_per_second': None}


@contextmanager
def open_trial(plan, *, agent_root, max_tokens, cancel=None, allow_image_pull=False, allow_model_download=True,
               sampling=None):
    """Only after local-owner consent: stage exactly this plan, serve privately, always reap on exit."""
    sampling = _sampling(sampling)
    # Freeze caller data across validation, acquisition and container start (UI can run another thread).
    plan = json.loads(json.dumps(plan))
    pin = checked_plan(plan, agent_root)
    if type(max_tokens) is not int or not 1 <= max_tokens <= min(2048, plan['context_length']-1):
        raise ValueError('최대 생성 토큰이 세션 예산을 벗어났습니다.')
    cancel = threading.Event() if cancel is None else cancel
    gpu = _gpu(plan, pin, plan['estimated_vram_bytes'], cancel)
    with tempfile.TemporaryDirectory() as config:
        docker = _Docker(config)
        user, info = _inspection(docker, plan, agent_root, cancel)
        if info['model_download_bytes'] and allow_model_download is not True:
            raise ValueError('캐시가 바뀌었습니다. 모델 다운로드를 다시 승인하세요.')
        if not info['image_cached']:
            if allow_image_pull is not True:
                raise ValueError('고정 이미지 다운로드를 먼저 승인하세요.')
            docker.run(['pull', '--quiet', '--platform', 'linux/amd64', pin['image']], timeout=3600, cancel=cancel)
            if not docker.cached(plan, cancel):
                raise RuntimeError('받은 공식 이미지 다이제스트를 확인할 수 없습니다.')
        if info['desktop_wsl']:
            _desktop_proof(docker, pin['image'], agent_root, gpu, user, cancel)
        with snapshot(plan, agent_root, cancel, allow_model_download=allow_model_download is True) as (model, estimate, preview):
            if estimate != plan['estimated_vram_bytes'] or _gpu(plan, pin, estimate, cancel) != gpu:
                raise ValueError('모델 또는 로컬 GPU 상태가 입장 검사 후 바뀌었습니다.')
            token = secrets.token_hex(16)
            docker.env['VLLM_API_KEY'] = secrets.token_urlsafe(32)
            name = 'compass-local-vllm-'+token
            args = _args(plan, model, user, gpu, name, token)
            with _container(docker, args, name, token, cancel) as cid:
                docker.run(['start', cid], timeout=60, cancel=cancel)
                docker.run(['exec', cid, '/usr/bin/python3', '-I', '-c', _READY], timeout=600, cancel=cancel)
                yield _Trial(docker, cid, cancel, max_tokens, preview, plan['repo'], sampling)
