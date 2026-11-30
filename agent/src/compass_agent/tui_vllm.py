"""Local-only vLLM UI boundary. The HTTP preview is data, never a command or a lease."""
import asyncio
from contextlib import ExitStack, asynccontextmanager
import threading

from . import card_vllm
from .owner_api import OwnerApiError, agent_identity, gib


class TrialStopped(Exception):
    """The owner pressed Esc while a local trial operation was running."""


def require_owner(root, api, host):
    if root is None or agent_identity(root) != (api.base, host):
        raise OwnerApiError("이 PC에 설치한 에이전트와 서버·호스트가 일치할 때만 로컬 vLLM을 실행할 수 있습니다.")


def binding(plan):
    """Facts whose change would invalidate a local owner's review."""
    return tuple(plan[k] for k in ('repo', 'revision', 'device_id', 'gpu_name', 'driver_version', 'compute_capability',
                                    'vram_total_bytes', 'context_length', 'image', 'engine_version', 'precision',
                                    'model_bytes', 'image_bytes', 'files', 'estimated_vram_bytes', 'vram_budget_bytes',
                                    'gpu_memory_utilization_percent'))


def review_rows(plan, inspection):
    image_disk = []
    if not inspection['image_cached'] and not inspection['image_storage_known']:
        image_disk.append(('이미지 저장 공간', 'Docker Desktop 가상 디스크 여유 공간은 확인 불가. '
                           '압축 해제에는 표시한 전송량보다 더 많은 공간이 필요합니다.'))
    return [
        ('원본', plan['repo'] + '@' + plan['revision']),
        ('장치', f"{plan['gpu_name']} · {plan['device_id']} · CC {plan['compute_capability']} · 드라이버 {plan['driver_version']}"),
        ('문맥 · 가중치', f"{plan['context_length']:,}토큰 · safetensors {plan['precision']}"),
        ('VRAM', f"예상 {gib(plan['estimated_vram_bytes'])} · 예산 {gib(plan['vram_budget_bytes'])} "
                 f"({plan['gpu_memory_utilization_percent']}%) · 진단 시 가용 {gib(plan['available_vram_bytes'])} · 실측 피크 미보고"),
        ('공식 이미지', plan['image']),
        ('이미지', ('로컬 고정 이미지 재사용 · 네트워크로 다시 받지 않음' if inspection['image_cached'] else
                    '동의 시 Docker Hub에서 위 digest의 linux/amd64 이미지만 받음')
                   + f" · 압축 크기 {gib(plan['image_bytes'])} · 압축 해제 후 더 클 수 있음 · 공유 레이어 보관"),
        *image_disk,
        ('모델 스냅샷', f"전체 {gib(plan['model_bytes'])} · 추가 다운로드 {gib(inspection['model_download_bytes'])}"),
        ('합계', f"추가 다운로드 상한 {gib(inspection['download_bytes'])} · Docker·드라이버는 자동 설치하지 않음"),
        ('실행 범위', '이 PC에서만 실행 · 읽기 전용 모델 · 컨테이너 네트워크 차단 · 카드 명령·옵션·커스텀 코드 실행 안 함'),
        *[(f['path'], f"{f['size_bytes']:,} B · {f['checksum']}") for f in plan['files']],
    ]


async def interruptible(app, cancel, function, *args):
    """Do not leave an outstanding thread using files/a container after Esc or app shutdown."""
    stop = app.waiting = asyncio.get_running_loop().create_future()
    work = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        done, _ = await asyncio.wait({stop, work}, return_when=asyncio.FIRST_COMPLETED)
        if stop not in done:
            return work.result()
        cancel.set()
        await asyncio.gather(work, return_exceptions=True)
        raise TrialStopped()
    except asyncio.CancelledError:
        cancel.set()
        await asyncio.shield(asyncio.gather(work, return_exceptions=True))
        raise
    finally:
        app.waiting = None


@asynccontextmanager
async def session(app, plan, max_tokens, inspection, sampling):
    require_owner(app.agent_root, app.api, app.host_id)
    cancel = threading.Event()
    stack = ExitStack()
    try:
        context = card_vllm.open_trial(plan, agent_root=app.agent_root, max_tokens=max_tokens, cancel=cancel,
                                       allow_image_pull=not inspection['image_cached'],
                                       allow_model_download=inspection['model_download_bytes'] > 0, sampling=sampling)
        trial = await interruptible(app, cancel, stack.enter_context, context)
        yield trial, cancel
    finally:
        cancel.set()
        await asyncio.to_thread(stack.close)
