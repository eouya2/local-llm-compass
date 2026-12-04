"""Local-owner runtime contract tests. No GPU, real image, model download or Docker daemon required."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

from compass_agent import card_vllm as v, card_vllm_desktop as desktop, card_vllm_model as m, model_cache


UUID = 'GPU-00112233-4455-6677-8899-aabbccddeeff'
CID = 'a'*64


@pytest.fixture
def data(tmp_path, monkeypatch):
    root = tmp_path.resolve() / 'agent'
    root.mkdir(mode=0o700)
    cred = root / 'credential.json'
    cred.write_text(json.dumps({'server_url': 'http://127.0.0.1:8000', 'host_id': 'host-1'}))
    cred.chmod(0o600)
    cfg = {'torch_dtype': 'bfloat16', 'model_type': 'qwen3', 'architectures': ['Qwen3ForCausalLM'],
           'max_position_embeddings': 40960, 'num_hidden_layers': 28, 'num_key_value_heads': 8, 'head_dim': 128}
    def tensor(dtype='BF16'):
        header = json.dumps({'layer': {'dtype': dtype, 'shape': [1], 'data_offsets': [0,2]}}).encode()
        return len(header).to_bytes(8, 'little') + header + b'\0\0'
    blobs = {'model.safetensors': tensor(), 'config.json': json.dumps(cfg).encode(),
             'tokenizer_config.json': b'{"tokenizer_class":"Qwen2Tokenizer", "chat_template":"not executed"}',
             'tokenizer.json': b'{"model":{"type":"BPE","vocab":{"hello":1},"merges":["le lo"]}}'}
    pin = m.descriptor()
    total = 16384*1024**2
    plan = {'host_id': 'host-1', 'repo': 'Qwen/Qwen3-0.6B', 'revision': 'a'*40, 'device_id': 'gpu-0',
            'gpu_name': 'NVIDIA Toy', 'driver_version': '570.124.06', 'compute_capability': '8.9',
            'vram_total_bytes': total, 'available_vram_bytes': total-2*m.GIB, 'vram_budget_bytes': total*70//100,
            'gpu_memory_utilization_percent': 70, 'context_length': 512, 'precision': 'bfloat16',
            **{k: pin[k] for k in ('image', 'image_bytes', 'engine_version')}}
    def pins():
        plan['files'] = [{'path': name, 'source': f"https://huggingface.co/{plan['repo']}/resolve/{plan['revision']}/{name}",
                          'checksum': 'sha256:'+hashlib.sha256(blob).hexdigest(), 'size_bytes': len(blob)}
                         for name, blob in blobs.items()]
        plan['model_bytes'] = sum(map(len, blobs.values()))
        plan['estimated_vram_bytes'] = 2*m.GIB + 4*28*8*128*512 + len(blobs['model.safetensors'])
    pins()
    downloads = []
    @contextmanager
    def open_url(url, timeout, **options):
        downloads.append(url)
        blob = blobs[url.split('/')[-1]]
        stream = io.BytesIO(blob)
        stream.headers = {'Content-Length': str(len(blob))}
        stream.status = 200
        yield stream
    monkeypatch.setattr(model_cache, '_open_url', open_url)
    return plan, root, blobs, pins, downloads


@pytest.mark.parametrize('field,bad', [('device_uuid', UUID), ('host_id', 'different-owner'),
    ('image', 'example/other:latest'), ('engine_version', '0.0'), ('repo','other/Qwen3-0.6B'),
    ('revision','main'), ('context_length', True), ('context_length',8193), ('image_bytes', 0),
    ('gpu_memory_utilization_percent', 81), ('estimated_vram_bytes', 1<<50), ('vram_budget_bytes', 0)])
def test_untrusted_plan_never_stages_downloads(data, field, bad):
    plan, root, _, _, downloads = data
    with pytest.raises(ValueError):
        with v.open_trial({**plan, field: bad}, agent_root=root, max_tokens=2):
            pytest.fail('must reject before creating session')
    assert not downloads and not (root/'card-vllm-cache').exists()


@pytest.mark.parametrize('kind',['path','source','checksum','duplicate','shard','pickle'])
def test_untrusted_file_pins(data,kind):
    plan, root, *_ = data
    f = plan['files'][0]
    if kind == 'path': f['path'] = '../model.safetensors'
    if kind == 'source': f['source'] += '?credential=anything'
    if kind == 'checksum': f['checksum'] = 'sha256:abc'
    if kind == 'duplicate': plan['files'].append(f)
    if kind in ('shard','pickle'):
        f['path'] = 'model-00002-of-00003.safetensors' if kind == 'shard' else 'model.bin'
        f['source'] = f['source'].rsplit('/',1)[0]+'/'+f['path']
    with pytest.raises(ValueError): m.checked_plan(plan,root)


def test_exact_acquisition_reuse_lock_and_exclusive_deletion(data):
    plan, root, blobs, _, downloads = data
    cancel = threading.Event()
    assert m.preview_delete(plan, agent_root=root) is None
    with m.snapshot(plan, root, cancel, allow_model_download=True) as (model, estimate, created):
        assert estimate == plan['estimated_vram_bytes'] and created['size_bytes'] == plan['model_bytes']
        assert {p.name: p.read_bytes() for p in model.iterdir()} == blobs
        with pytest.raises(ValueError, match='cache_busy'):
            m.delete_snapshot(plan,agent_root=root,preview=created)
    assert len(downloads) == len(blobs)
    assert m.preview_delete(plan, agent_root=root) == created
    with m.snapshot(plan, root, cancel, allow_model_download=False) as (_, _, repeat):
        assert repeat is None
    with pytest.raises(ValueError): m.delete_snapshot(plan,agent_root=root,preview=created)
    assert len(downloads) == len(blobs)
    current = m.preview_delete(plan,agent_root=root)
    m.delete_snapshot(plan,agent_root=root,preview=current)
    assert not model.exists() and (root/'credential.json').is_file()


@pytest.mark.parametrize('change',['extra','symlink','hardlink','rewrite','receipt'])
def test_changed_snapshot_not_deleted(data,change):
    plan, root, *_ = data
    with m.snapshot(plan, root, threading.Event(), allow_model_download=True) as (model, _, preview): pass
    entry = model/'config.json'
    outside = root/'unrelated'
    outside.write_bytes(entry.read_bytes())
    outside.chmod(0o600)
    if change == 'extra': (model/'new-file').touch()
    if change == 'symlink': entry.unlink(); entry.symlink_to(outside)
    if change == 'hardlink': entry.unlink(); os.link(outside,entry)
    if change == 'rewrite': entry.write_bytes(b'x'*entry.stat().st_size)
    if change == 'receipt': (model.parent/'receipt.json').write_text('{}')
    with pytest.raises(ValueError): m.delete_snapshot(plan,agent_root=root,preview=preview)
    assert outside.exists() and entry.exists() and (model/'model.safetensors').exists()


@pytest.mark.parametrize('bad',['auto_map','pickle','checksum','truncated','tokenizer_class','bad_bpe','mixed_dtype'])
def test_refuse_bad_model_bytes_and_remove_partial_staging(data,bad):
    plan, root, blobs, pins, _ = data
    if bad == 'auto_map':
        config = json.loads(blobs['config.json']); config['auto_map'] = {'AutoModel':'evil.Model'}
        blobs['config.json'] = json.dumps(config).encode()
    elif bad == 'tokenizer_class': blobs['tokenizer_config.json'] = b'{"tokenizer_class":"ForeignCode"}'
    elif bad == 'pickle': blobs['model.safetensors'] = b'not safetensors at all'
    elif bad == 'truncated': blobs['model.safetensors'] = blobs['model.safetensors'][:-1]
    elif bad == 'bad_bpe': blobs['tokenizer.json'] = b'{"model":{"type":"other"}}'
    elif bad == 'mixed_dtype': blobs['model.safetensors'] = blobs['model.safetensors'].replace(b'BF16', b'F32 ')
    pins()
    if bad == 'checksum': plan['files'][0]['checksum'] = 'sha256:'+'b'*64
    with pytest.raises(ValueError):
        with m.snapshot(plan,root,threading.Event(),allow_model_download=True): pass
    assert m.preview_delete(plan,agent_root=root) is None
    assert not list((root/'card-vllm-cache').glob('.stage-*'))


def test_gpu_is_only_local_and_unambiguous(data, monkeypatch):
    plan, root, *_ = data
    monkeypatch.setattr(v, '_platform', lambda: 'linux')
    monkeypatch.setattr(v, '_program', lambda *_: '/installed/smi')
    row = UUID+', NVIDIA Toy, 570.124.06, 8.9, 16384, 14000'
    response = [row]
    monkeypatch.setattr(v, '_run', lambda *a,**kw:(0,'\n'.join(response)))
    def gpu(): return v._gpu(plan,m.descriptor(),plan['estimated_vram_bytes'],None)
    assert gpu() == UUID
    response += [row.replace('00112233','44556677')]
    with pytest.raises(ValueError): gpu()
    response[:] = [row.replace('14000','11500')]
    with pytest.raises(ValueError): gpu()
    response[:] = [row.replace('570.124.06','555.55')]
    with pytest.raises(ValueError): gpu()


def test_remote_context_never_falls_back_to_local_socket(monkeypatch,tmp_path):
    monkeypatch.setenv('DOCKER_CONFIG',str(tmp_path))
    monkeypatch.setenv('DOCKER_HOST','ssh://remote')
    with pytest.raises(ValueError): v._socket()
    monkeypatch.delenv('DOCKER_HOST')
    (tmp_path/'config.json').write_text('{"currentContext":"remote-user"}')
    with pytest.raises(ValueError): v._socket()


class Daemon:
    def __init__(self, root):
        self.root, self.env, self.commands, self.image = root, {}, [], False
    def prerequisites(self, plan, cancel): return '1000:1000', self.root
    def cached(self, plan, cancel): return self.image
    def run(self, args, **kw):
        self.commands.append(args)
        if args[0] == 'pull': self.image = True
        return 0, CID if args[0]=='create' else ''


def test_consent_pull_staging_and_exception_teardown(data,monkeypatch):
    plan, root, _, _, downloads = data
    daemon = Daemon(root)
    monkeypatch.setattr(v,'_Docker',lambda *_:daemon)
    monkeypatch.setattr(v,'_gpu',lambda *a:UUID)
    space=[]
    monkeypatch.setattr(v,'_check_free_space',lambda volume,n:space.append(n))
    inspection = v.inspect_trial(plan,agent_root=root)
    assert not inspection['image_cached'] and inspection['download_bytes'] == plan['image_bytes']+plan['model_bytes']
    assert max(space) >= plan['image_bytes']+plan['model_bytes'] and not daemon.commands and not downloads
    assert UUID not in str(inspection)
    with pytest.raises(ValueError):
        with v.open_trial(plan,agent_root=root,max_tokens=64): pass
    assert not daemon.commands and not downloads
    with pytest.raises(KeyboardInterrupt):
        with v.open_trial(plan,agent_root=root,max_tokens=64,allow_image_pull=True) as trial:
            assert trial.cleanup_preview
            raise KeyboardInterrupt
    commands = daemon.commands
    assert [args[0] for args in commands] == ['pull','create','start','exec','rm']
    assert commands[0] == ['pull','--quiet','--platform','linux/amd64',m.descriptor()['image']]
    create = commands[1]
    assert create[create.index('--gpus')+1] == 'device='+UUID
    assert create[create.index('--gpu-memory-utilization')+1] == '0.70'
    assert create[create.index('--max-model-len')+1] == '512'
    assert {'--pull=never','--network=none','--read-only','--cap-drop=ALL','HF_HUB_OFFLINE=1','VLLM_API_KEY'} <= set(create)
    assert not {'--privileged','--trust-remote-code','--ipc=host','-p','--publish-all'} & set(create)
    assert len([a for a in create if a.startswith('type=bind,') and a.endswith('dst=/model,readonly')]) == 1
    assert commands[-1] == ['rm','--force','--volumes',CID]
    assert v.inspect_trial(plan,agent_root=root)['download_bytes'] == 0
    with v.open_trial(plan,agent_root=root,max_tokens=64,allow_model_download=False) as trial:
        assert trial.cleanup_preview is None
    assert sum(c[0]=='pull' for c in commands) == 1
    assert len(downloads) == len(plan['files'])


def test_cancellation_rolls_back_only_own_container(data):
    plan,root,*_ = data
    class Interrupted(Daemon):
        def run(self,args,**kw):
            self.commands.append(args)
            if args[0]=='create': raise KeyboardInterrupt
            return 0, CID+'|'+self.label
    daemon=Interrupted(root)
    for actual, deleted in [('someone-else',False),('expected',True)]:
        daemon.commands.clear(); daemon.label=actual
        with pytest.raises(KeyboardInterrupt):
            with v._container(daemon,['create'],'random-name','expected',None): pass
        assert (['rm','--force','--volumes',CID] in daemon.commands) == deleted


def test_actual_client_pipes_and_cancel_reaping(tmp_path):
    # Real subprocess/selector/stdio contract, not a mounted GPU image. Never use a shell.
    class CLI: env = dict(os.environ)
    cli = CLI()
    cli.prefix = [sys.executable,'-c','import sys; assert sys.stdin.buffer.read()==b"hello"; print(\'"done"\')']
    assert list(v._events(cli,CID,b'hello',threading.Event())) == ['done']
    pidfile=tmp_path/'pid'
    cli.prefix = [sys.executable,'-c',f'import os,time,pathlib;pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid()));time.sleep(60)']
    stop=threading.Event()
    def cancel():
        for i in range(500):
            if pidfile.exists(): break
            time.sleep(.005)
        stop.set()
    thread=threading.Thread(target=cancel); thread.start()
    try:
        with pytest.raises(RuntimeError): list(v._events(cli,CID,b'payload',stop))
    finally:
        thread.join()
    with pytest.raises(ProcessLookupError): os.kill(int(pidfile.read_text()),0)


def test_decode_rate_is_not_ttft_or_end_to_end(data,monkeypatch):
    plan, *_ = data
    packets = [[10.0, '안', 2], [10.5,'녕',5], [11.0,None,5], 'done']
    sent = []
    def events(_,cid,payload,cancel):
        sent.append(json.loads(payload)); yield from packets
    monkeypatch.setattr(v,'_events',events)
    trial=v._Trial(None, CID, threading.Event(), 8, None, plan['repo'],v._sampling(None))
    messages=[{'role':'user','content':'hello'},{'role':'assistant','content':'hi'},{'role':'user','content':'again'}]
    chunks=[]
    out=trial.chat(messages,on_text=chunks.append)
    assert out == {'text':'안녕','completion_tokens':5,'first_content_seconds':10.0,'generation_tokens_per_second':6.0,
                   'prompt_tokens_per_second':None}
    assert chunks == ['안','녕'] and sent[0]['seed']==1 and sent[0]['max_tokens']==8
    assert all(m['content'] in sent[0]['prompt'] for m in messages)
    assert sent[0]['top_p']==.8 and sent[0]['temperature']==.7
    packets[:]=[[.3,'x',1],[1.0,None,1],'done']
    assert trial.chat(messages)['generation_tokens_per_second'] is None
    packets[:] = [[.3, 'x', 9], 'done']
    with pytest.raises(ValueError): trial.chat(messages)
    with pytest.raises(ValueError): v._sampling({'temperature':1,'top_p':.8,'host':'example.org'})
    with pytest.raises(ValueError): v._sampling({'temperature':float('nan'),'top_p':1})


def test_only_exact_official_linux_amd64_image_is_reused(data, monkeypatch):
    plan, *_ = data
    docker = object.__new__(v._Docker)
    value = []
    monkeypatch.setattr(docker, 'run', lambda *a, **kw: (0, '|'.join(value)))
    for arch in ('linux/arm64', 'linux/amd64'):
        for ref in (plan['image'], 'docker.io/'+plan['image'], 'other/'+plan['image'], 'vllm/vllm-openai:latest'):
            value[:] = [arch, json.dumps([ref])]
            if arch == 'linux/amd64' and ref in (plan['image'], 'docker.io/'+plan['image']):
                assert docker.cached(plan, None)
            else:
                with pytest.raises(ValueError):
                    docker.cached(plan, None)


def test_sse_client_decodes_real_loopback_response(data):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import subprocess

    plan, *_ = data
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen.append((self.path, self.headers['Authorization'],
                         json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for choice, count in [([{'text':'Hello'}], 1), ([{'text':'!'}], 2), ([], 2)]:
                event = json.dumps({'choices': choice, 'usage': {'completion_tokens': count}})
                self.wfile.write(f'data: {event}\n\n'.encode())
            self.wfile.write(b'data: [DONE]\n\n')

    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        server.timeout = 3
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        # Only redirect the container's fixed port to this fixture's ephemeral one.
        prefix = ('import http.client\nC=http.client.HTTPConnection\n'
                  f'http.client.HTTPConnection=lambda host,port,**kw: C(host,{server.server_port},**kw)\n')
        body = v._request([{'role':'user','content':'Hi'}], 2, plan['repo'], v._sampling(None))
        try:
            result = subprocess.run([sys.executable, '-I', '-c', prefix+v._STREAM], input=body,
                                    capture_output=True, env={**os.environ,'VLLM_API_KEY':'fixture'}, timeout=3, check=True)
        finally:
            thread.join()
    output = [json.loads(line) for line in result.stdout.splitlines()]
    assert [event[1:] for event in output[:-1]] == [['Hello', 1], ['!', 2], [None, 2]]
    assert output[-1] == 'done'
    assert seen == [('/v1/completions', 'Bearer fixture', json.loads(body))]


def test_wsl_socket_requires_specific_shared_kernel_mount_provenance():
    path = Path('/run/docker.sock')
    base = '/docker-desktop-bind-mounts/Ubuntu/docker.sock'
    mounts = {'/run/docker.sock': ('0:123', base, 'tmpfs', []),
              '/mnt/wsl': ('0:123', '/', 'tmpfs', ['rw', 'shared:1'])}
    assert desktop._mapped_socket(path, mounts)
    for base, dev, fs in [('/arbitrary/docker.sock', '0:123','tmpfs'),
                           ('/docker-desktop-bind-mounts/Ubuntu/docker.sock','0:555','tmpfs'),
                           ('/docker-desktop-bind-mounts/Ubuntu/docker.sock','0:123','fuse')]:
        mounts['/run/docker.sock'] = (dev,base,fs,[])
        assert not desktop._mapped_socket(path, mounts)
    socket_file = Path('/mnt/wsl/docker-desktop/shared-sockets/guest-services/docker.proxy.sock')
    mounts = {str(socket_file.parent): ('0:45','/guest-services','tmpfs',['shared:99'])}
    assert desktop._mapped_socket(socket_file, mounts)
    assert not desktop._mapped_socket(socket_file.parent/'backend.sock', mounts)
    assert not desktop.integration_socket('/mnt/wsl/docker-desktop/shared-sockets/host-services/backend.sock')
    assert not desktop.integration_socket('/mnt/wsl/docker-desktop-bind-mounts/../docker.sock')


def test_wsl_desktop_requires_identified_engine_and_never_uses_vm_path(data,monkeypatch):
    plan, root, *_ = data
    docker = object.__new__(v._Docker)
    docker.desktop_wsl = True
    os_names = ['Docker Desktop', 'Ubuntu']
    monkeypatch.setattr(docker, 'run', lambda *a, **kw: (0,'linux|amd64|[]|{}|'+os_names.pop(0)+'|/var/lib/docker'))
    assert docker.prerequisites(plan)[1] is None
    with pytest.raises(ValueError):
        docker.prerequisites(plan)
    class VM(Daemon):
        def prerequisites(self,plan,cancel): return '1000:1000',None
    calls = []
    monkeypatch.setattr(v,'_check_free_space',lambda path, size: calls.append((path,size)))
    _, preview = v._inspection(VM(root),plan,root,None)
    assert preview['desktop_wsl'] and not preview['image_storage_known']
    assert calls == [(root,plan['model_bytes'])]  # never substitute the distro's FS for the VM's image disk


@pytest.mark.parametrize('same_host',[False,True])
def test_wsl_desktop_proves_file_namespace_and_gpu_before_weights(data,monkeypatch,same_host):
    plan, root, _, _, downloads = data
    class Bridge(Daemon):
        def prerequisites(self,plan,cancel): return '1000:1000',None
        def run(self,args,**kw):
            if args[0]=='create' and v._PROVE_MOUNT in args:
                assert args[args.index('--gpus')+1] == 'device='+UUID
                bind=args[args.index('--mount')+1]
                source=Path(bind.split(',',2)[1].removeprefix('src='))
                assert source.parent == root and source.name != 'credential.json' and 'dst=/proof,readonly' in bind
                self.proof=source.read_bytes().hex()
                assert self.proof not in str(args) and not downloads
            if args[:2] == ['start','--attach']:
                self.commands.append(args)
                return 0, self.proof if same_host else '0000'
            return super().run(args,**kw)
    daemon=Bridge(root)
    monkeypatch.setattr(v,'_Docker',lambda *_:daemon)
    monkeypatch.setattr(v,'_gpu',lambda *a:UUID)
    context=v.open_trial(plan,agent_root=root,max_tokens=4,allow_image_pull=True)
    if same_host:
        with context as trial:
            assert trial.cleanup_preview and downloads
        assert [c[0] for c in daemon.commands] == ['pull','create','start','rm','create','start','exec','rm']
    else:
        with pytest.raises(ValueError), context:
            pytest.fail('foreign namespace must never receive model')
        assert not downloads and [c[0] for c in daemon.commands] == ['pull','create','start','rm']
    assert not [f for f in root.iterdir() if f.name.startswith('tmp')]
