// Reviewed guide content (FE-06). Every entry names the repository file it is taken from; nothing
// here is a guess. Failure codes: the fixed set the agent (agent/src/compass_agent/job_worker.py
// _ERROR_CODES, _RUN_ERRORS, _RUNNER_STATES, JobRefused) and the backend (backend/job_control.py
// expire_leases) put into a job result. Verification: docs/evidence (HW-04 jobs, HW-05 model matrix).
import type { CandidateEvidence, EvidenceKind } from '../api/types'

export type FailureEntry = { code: string; title: string; cause: string; action: string; source: string }

const WORKER = 'agent/src/compass_agent/job_worker.py'
const AGENT_README = 'agent/README.ko.md'
const PROFILES_DOC = 'docs/RUNTIME_PROFILES.ko.md'
const ARTIFACT_FILES = 'agent/src/compass_agent/artifact_files.py'
const CUDA_CHILD = 'agent/src/compass_agent/cuda_training_product_child.py'

export const FAILURES: FailureEntry[] = [
  // Refused by the agent's own checks before any download (failed / NOT_TESTED).
  { code: 'JOB_WORKLOAD_UNSUPPORTED', title: '실행할 수 없는 작업 유형', source: WORKER,
    cause: '해당 작업 유형에 필요한 실측 지원 설정·고정 데이터셋·런타임 조합이 없거나 맞지 않습니다.',
    action: '학습 후보의 지원 근거를 확인하고 하드웨어를 다시 진단하세요. 지원되지 않는 조합을 직접 만들어 실행하지 마세요.' },
  { code: 'JOB_BACKEND_UNSUPPORTED', title: '지원하지 않는 실행 엔진', source: WORKER,
    cause: '설정의 실행 엔진 또는 런타임 프로필 백엔드가 맞지 않습니다. 추론과 학습은 각각 지원된 런타임 조합만 실행합니다.',
    action: '추천 결과에서 다른 후보를 고르거나 하드웨어를 다시 진단해 새로 추천받으세요.' },
  { code: 'TRAINING_NOT_MEASURED', title: '학습 실측 지원 없음', source: 'backend/job_control.py',
    cause: '해당 학습 설정이 승인된 실측 설정과 고정 런타임 recipe에 맞지 않습니다. NVIDIA 학습 실측은 DGX Spark GB10(Linux aarch64)뿐이며 Linux x86_64·WSL2 외장 GPU는 미검증입니다.',
    action: '차단을 우회하지 마세요. 승인과 실제 학습 실측 증적이 확보되기 전에는 이 조합을 실행할 수 없습니다.' },
  { code: 'TRAINING_NON_FINITE', title: '유한하지 않은 학습 수치', source: WORKER,
    cause: '학습 손실·검증 손실 또는 gradient에서 유한하지 않은 수치가 보고됐습니다.',
    action: '학습 성공으로 해석하지 말고 로그·설정·증적 번들을 확인하세요.' },
  { code: 'ADAPTER_RELOAD_FAILED', title: '어댑터 재로드 검증 실패', source: WORKER,
    cause: '저장한 어댑터를 다시 불러온 출력이 검증 조건에 맞지 않습니다.',
    action: '어댑터가 검증됐다고 판단하지 마세요. 작업 상세와 증적 번들을 확인하세요.' },
  { code: 'RUNTIME_PLATFORM_UNSUPPORTED', title: '이 운영체제·아키텍처용 런타임 없음', source: WORKER,
    cause: '에이전트에 이 PC의 운영체제·아키텍처와 정확히 맞는 런타임 프로필이 없거나, 실행 프로세스를 관리할 수 없는 플랫폼입니다. 네이티브 Windows는 실행을 지원하지 않습니다.',
    action: 'macOS(Apple Silicon) 또는 Linux(x86_64·aarch64)에서 에이전트를 실행하세요. Windows에서는 WSL2 안의 Linux로 실행합니다.' },
  { code: 'RUNTIME_PROFILE_MISMATCH', title: '런타임 프로필 불일치', source: WORKER,
    cause: '서버가 보낸 런타임 정보가 에이전트에 들어 있는 고정 프로필과 한 글자라도 다릅니다. 에이전트는 일부만 맞는 런타임을 받지 않습니다.',
    action: '서버와 에이전트가 같은 버전의 런타임 프로필 표를 쓰는지 확인한 뒤 하드웨어를 다시 진단하고 새로 추천받으세요.' },
  { code: 'MODEL_NOT_ALLOWED', title: '허용되지 않은 모델 정보', source: WORKER,
    cause: '모델의 고정 버전·checksum·주소(HTTPS)·라이선스·크기 정보가 규칙에 맞지 않거나 설정의 모델과 다릅니다. MLX 모델은 파일 목록이 catalog checksum과 일치해야 하며 config.json과 safetensors 파일이 있어야 합니다.',
    action: '카탈로그에 활성 상태로 등록된 모델 후보를 다시 추천받아 선택하세요.' },
  { code: 'MODEL_TOO_LARGE', title: '모델 파일이 너무 큼', source: WORKER,
    cause: '모델 파일이 에이전트의 상한 256 GiB(274,877,906,944 bytes)를 넘습니다.',
    action: '256 GiB 이하인 더 작은 모델이나 더 낮은 양자화 후보를 고르세요. 파일 상한은 이 PC의 메모리에 들어간다는 보장이 아닙니다.' },
  { code: 'SPECULATIVE_CONFIG_INVALID', title: '추측 디코딩 설정 오류', source: WORKER,
    cause: '추측 디코딩 설정이 초안 모델과 초안 토큰 수(1–8)만으로 이뤄지지 않았거나 토큰 수가 범위를 벗어났습니다.',
    action: '서버가 만든 후보의 설정이므로 다시 추천받아 계획을 새로 만드세요.' },
  { code: 'DRAFT_MODEL_NOT_ALLOWED', title: '허용되지 않은 초안 모델', source: PROFILES_DOC,
    cause: '초안 모델의 형식이 본 모델과 다르거나(MLX↔MLX, GGUF↔GGUF여야 함), 고정 정보가 규칙에 맞지 않거나 256 GiB를 넘습니다.',
    action: '다시 추천받아 같은 형식의 초안 모델이 붙은 후보를 고르거나, 초안 모델이 없는 후보를 고르세요.' },
  { code: 'DRAFT_TOKENIZER_MISMATCH', title: '초안 모델 tokenizer 불일치', source: PROFILES_DOC,
    cause: '초안 모델의 tokenizer가 본 모델과 다릅니다(MLX는 tokenizer 파일 checksum, GGUF는 tokenizer 메타데이터 digest를 비교). 실행 전에 거절합니다.',
    action: '본 모델과 같은 tokenizer를 쓰는 초안 모델 후보를 고르거나 초안 모델이 없는 후보로 실행하세요.' },
  { code: 'JOB_INPUT_INVALID', title: '실행 입력 오류', source: WORKER,
    cause: '프롬프트(1–4,096자, NUL 문자 없음), 최대 생성 토큰(1–1,024), 실행 방식(한 번 실행·대화), 대화 대기 시간(60–3,600초) 중 하나가 범위를 벗어났거나 추론 작업에 데이터셋이 붙었습니다.',
    action: '작업 실행 화면에서 프롬프트와 최대 생성 토큰, 대화 대기 시간을 범위 안으로 고쳐 다시 실행하세요.' },
  { code: 'JOB_CONTEXT_UNSUPPORTED', title: '문맥 길이 오류', source: WORKER,
    cause: '문맥 길이가 256–32,768 토큰(256 단위)이 아니거나 최대 생성 토큰이 문맥 길이 이상입니다.',
    action: '최대 생성 토큰을 문맥 길이보다 작게 줄이거나, 지원 범위의 문맥 길이 후보를 고르세요.' },
  { code: 'JOB_REQUEST_INVALID', title: '실행 요청 생성 실패', source: WORKER,
    cause: '입력과 프로필 검사는 통과했지만 에이전트가 만든 실행 요청이 실행기 schema 검사를 통과하지 못했습니다.',
    action: '사용자가 고칠 수 있는 입력 문제가 아닙니다. 다른 후보로 실행해 보고, 반복되면 작업 로그와 증적 번들을 개발팀에 전달하세요.' },
  { code: 'GPU_UNAVAILABLE', title: 'GPU를 사용할 수 없음', source: WORKER,
    cause: '실행 전 에이전트 자체 GPU 검사(제조사, 실행 환경, 드라이버 최소 버전, MLX는 macOS 26 이상)를 통과하지 못했거나, 실행했지만 요청한 GPU 장치가 초기화되지 않았습니다. CPU로 몰래 바꿔 실행하지 않습니다.',
    action: 'GPU 드라이버를 확인하세요(CUDA 13 프로필은 NVIDIA 드라이버 580.65.06 이상, CUDA 12는 570.26 이상, MLX는 macOS 26 이상). 맞출 수 없으면 CPU 후보를 고르세요.' },
  // Download and cache (failed / NOT_TESTED).
  { code: 'ARTIFACT_DOWNLOAD_TIMEOUT', title: '다운로드 시간 초과', source: AGENT_README,
    cause: '런타임이나 모델을 정해진 시간 안에 받지 못했습니다. 큰 파일의 시간 제한은 크기에 비례해 늘어납니다(최소 512 KiB/s 기준).',
    action: '네트워크를 확인하고 다시 실행하세요. 받은 부분은 보존되어 다음 시도에서 이어받습니다. 느린 회선이면 에이전트를 --job-download-timeout을 늘려 다시 연결하세요.' },
  { code: 'ARTIFACT_DOWNLOAD_FAILED', title: '다운로드 실패', source: AGENT_README,
    cause: 'HTTPS 응답·redirect·길이가 올바르지 않거나, 재시도할 수 없는 네트워크·TLS 오류가 났거나, 일시 오류 재시도 3회를 모두 썼습니다.',
    action: '네트워크와 프록시·방화벽을 확인한 뒤 다시 실행하세요. 받은 부분이 있으면 다시 해시를 확인하고 이어받습니다.' },
  { code: 'ARTIFACT_VERIFICATION_FAILED', title: '파일 검증 실패', source: AGENT_README,
    cause: '받은 파일의 크기나 SHA-256이 계획의 고정값과 다르거나, 검증 뒤 또는 실행 중에 파일이 바뀌었습니다.',
    action: '다시 실행하세요. 잘못 받은 부분 파일은 버려집니다. 작업 폴더의 cache에 손상된 항목이 남아 있으면 에이전트가 자동으로 지우지 않으므로, 확인 후 그 항목을 옮기거나 지우고 다시 실행하세요.' },
  { code: 'ARTIFACT_CACHE_FAILED', title: '캐시 권한·입출력 오류', source: AGENT_README,
    cause: '작업 폴더의 cache가 소유자 전용 일반 폴더·파일이 아니거나(symlink 포함), 읽기·쓰기·정리 중 입출력 오류가 났습니다.',
    action: 'cache 폴더와 파일이 에이전트 실행 사용자 소유이고 0700/0600 권한인지, 같은 volume에서 hard link를 지원하는지 확인한 뒤 다시 실행하세요.' },
  { code: 'ARTIFACT_INSUFFICIENT_STORAGE', title: '캐시 디스크 공간 부족', source: AGENT_README,
    cause: '받기 전에 cache가 있는 디스크의 여유 공간이 "남은 크기 + max(1 GiB, 10%)"보다 작았거나, 받는 중에 디스크가 가득 찼습니다.',
    action: '그만큼 디스크 공간을 비운 뒤 다시 실행하세요. 받기 전 검사에서 멈춘 경우 받은 부분은 보존됩니다.' },
  { code: 'INSUFFICIENT_WORKSPACE', title: '작업 폴더 공간 부족', source: AGENT_README,
    cause: '작업 실행 폴더(jobs)에 런타임 압축 해제·모델 복사·로그를 둘 공간이 부족합니다. jobs와 cache가 다른 파일시스템이면 모델 크기 + max(1 GiB, 10%)가 더 필요합니다.',
    action: '작업 폴더 디스크의 공간을 확보하세요. 가능하면 cache와 jobs를 같은 파일시스템에 두어 복사 대신 hard link를 쓰게 하세요.' },
  { code: 'RUNTIME_INSTALL_FAILED', title: 'MLX 런타임 설치 실패', source: PROFILES_DOC,
    cause: '검증된 Python wheel을 검증된 CPython에 네트워크 없이 설치(pip --no-index --require-hashes)하는 단계가 실패했습니다.',
    action: '다시 실행하세요. 설치도 작업 시간 제한을 따르므로 시간이 모자랐다면 에이전트를 --job-timeout을 늘려(최대 3600초) 다시 연결하세요.' },
  { code: 'RUNNER_IO_FAILED', title: '작업 입출력 실패', source: AGENT_README,
    cause: '실행 준비나 결과 기록 중 작업 폴더의 파일 읽기·쓰기가 실패했습니다.',
    action: '작업 폴더의 디스크 공간과 쓰기 권한을 확인한 뒤 다시 실행하세요.' },
  { code: 'RUNNER_START_FAILED', title: '실행 시작 실패', source: WORKER,
    cause: '위 항목에 해당하지 않는 준비·시작 단계의 오류입니다(프로세스 시작 실패, 모델 메타데이터 오류 등). 내부 오류 문장은 서버로 보내지 않습니다.',
    action: '작업 로그의 오류 줄을 확인하고 다시 실행하세요. 반복되면 다른 후보를 고르거나 증적 번들을 개발팀에 전달하세요.' },
  // Process ran (failed / FAILED unless noted).
  { code: 'RUNTIME_CONFIGURATION_MISMATCH', title: '실제 실행 설정 불일치', source: AGENT_README,
    cause: '런타임이 실제로 연 문맥 길이가 요청과 다르거나 확인되지 않았습니다. MLX 한 번 실행에서는 프롬프트와 생성 토큰 합이 문맥 길이를 넘은 경우입니다.',
    action: 'MLX라면 프롬프트나 최대 생성 토큰을 줄이거나 더 긴 문맥 길이 후보를 고르세요. llama.cpp에서 반복되면 작업 로그를 개발팀에 전달하세요.' },
  { code: 'GPU_OFFLOAD_INCOMPLETE', title: 'GPU 오프로드 불완전', source: AGENT_README,
    cause: 'GPU 장치는 잡혔지만 모델(추측 디코딩이면 초안 모델 포함)의 레이어가 전부 GPU에 올라가지 않았습니다. 일부만 GPU로 처리한 결과는 성공으로 보지 않으며 CPU로 자동 전환하지 않습니다.',
    action: '에이전트가 자동으로 해결하지 않습니다. 같은 모델의 CPU 후보나 다른 GPU 후보로 실행하고, 반복되면 작업 로그의 GPU offload 줄을 개발팀에 전달하세요.' },
  { code: 'RUNNER_OUTPUT_INVALID', title: '생성 결과 없음', source: PROFILES_DOC,
    cause: '런타임은 정상 종료했지만 답변 또는 토큰 통계(timings)를 남기지 않았습니다.',
    action: '다시 실행해 보고, 반복되면 작업 로그와 증적 번들을 개발팀에 전달하세요.' },
  { code: 'RUNNER_TIMEOUT', title: '실행 시간 초과', source: AGENT_README,
    cause: '모델 실행이 작업 시간 제한을 넘었습니다. 대화 모드에서는 서버 준비나 답변 하나가 제한을 넘은 경우입니다.',
    action: '최대 생성 토큰을 줄이거나 더 빠른 후보를 고르세요. 에이전트의 --job-timeout(기본 600초, 최대 3600초)을 늘려 다시 연결할 수도 있습니다.' },
  { code: 'OUTPUT_LIMIT', title: '출력 한도 초과', source: AGENT_README,
    cause: '런타임의 출력과 로그 합계가 한도(한 번 실행 1 MiB, 대화 서버 16 MiB)를 넘어 중단했습니다.',
    action: '최대 생성 토큰을 줄여 다시 실행하세요. 로그까지 합한 한도라 이것만으로 해결되지 않을 수 있습니다.' },
  { code: 'RUNNER_EXIT_FAILED', title: '런타임 비정상 종료', source: AGENT_README,
    cause: '런타임 프로세스가 0이 아닌 종료 코드로 끝났습니다. 대화 서버가 도중에 종료된 경우도 포함합니다.',
    action: '작업 로그의 오류 줄을 확인하고 다시 실행하세요. 반복되면 다른 후보를 고르거나 증적 번들을 개발팀에 전달하세요.' },
  { code: 'RUNNER_FAILED', title: '알 수 없는 실행 종료', source: WORKER,
    cause: '실행기가 결과 기록을 남기지 않았거나 알 수 없는 상태로 끝났습니다(방어적 기본값).',
    action: '다시 실행해 보고, 반복되면 작업 로그와 증적 번들을 개발팀에 전달하세요.' },
  { code: 'RUNNER_STOPPED', title: '에이전트에서 중지됨', source: AGENT_README,
    cause: '이 PC에서 에이전트가 종료(Ctrl+C·SIGTERM)되어 작업이 중지됐습니다. 웹에서 취소하거나 대화를 끝낸 경우는 실패가 아니라 “취소됨”으로 기록됩니다.',
    action: '에이전트를 다시 연결한 뒤 다시 실행하세요.' },
  { code: 'RUNNER_CLEANUP_FAILED', title: '실행 정리 실패', source: AGENT_README,
    cause: '실행이 끝난 뒤 프로세스 종료나 작업 폴더의 런타임·모델 사본 정리에 실패했습니다. 파일이 남아 있을 수 있어 에이전트는 자동 재시도와 수동 정리를 거부합니다.',
    action: '자동으로 정리하는 방법은 없습니다. 작업 폴더의 jobs/ 아래에 그 작업의 런타임·모델 사본이 남아 있을 수 있으니 작업 로그와 함께 확인하세요.' },
  // Training datasets (failed; download NOT_TESTED, verification FAILED).
  { code: 'DATASET_DOWNLOAD_FAILED', title: '학습 데이터셋 다운로드 실패', source: WORKER,
    cause: '작업에 고정된 학습 데이터셋 manifest나 파일을 서버에서 받지 못했습니다. 학습은 시작하지 않았습니다.',
    action: '에이전트 연결과 네트워크를 확인한 뒤 다시 실행하세요. 반복되면 데이터셋이 서버에서 활성 상태인지 확인하세요.' },
  { code: 'DATASET_VERIFICATION_FAILED', title: '학습 데이터셋 검증 실패', source: WORKER,
    cause: '받은 데이터셋 manifest의 checksum이나 형식, 또는 데이터셋 파일의 checksum이 작업에 고정된 값과 다릅니다.',
    action: '학습 결과로 해석하지 마세요. 다시 실행하고, 반복되면 데이터셋 revision과 작업 로그를 개발팀에 전달하세요.' },
  // The trained adapter of an MLX chat job (refused or failed before the chat starts).
  { code: 'ADAPTER_DOWNLOAD_FAILED', title: '학습 어댑터 다운로드 실패', source: WORKER,
    cause: '대화 작업에 지정된 학습 어댑터 파일(adapter_config.json, adapters.safetensors)을 서버에서 받지 못했습니다. 대화는 시작하지 않았습니다.',
    action: '에이전트 연결과 네트워크를 확인한 뒤 다시 실행하세요. 반복되면 작업 이력에서 원래 학습 작업의 어댑터가 서버에 저장되어 있는지 확인하세요.' },
  { code: 'ADAPTER_VERIFICATION_FAILED', title: '학습 어댑터 검증 실패', source: WORKER,
    cause: '받은 어댑터 파일의 크기나 SHA-256 checksum이 작업에 고정된 값과 다릅니다. 그 파일로는 모델을 띄우지 않았습니다.',
    action: '다시 실행하세요. 반복되면 학습 작업 식별값과 작업 로그를 개발팀에 전달하세요.' },
  { code: 'ADAPTER_NOT_ALLOWED', title: '어댑터를 쓸 수 없는 작업', source: WORKER,
    cause: '학습 어댑터는 MLX의 계속 대화 작업에서만 불러옵니다. 구동 확인(답변 하나)이나 MLX가 아닌 실행 엔진의 작업에 어댑터가 지정되어 에이전트가 실행을 거부했습니다.',
    action: '어댑터를 학습한 것과 같은 MLX 모델 후보를 골라 계속 대화로 다시 시작하세요.' },
  { code: 'ADAPTER_GRANT_INVALID', title: '어댑터 정보 불일치', source: WORKER,
    cause: '서버가 작업과 함께 보낸 어댑터 정보(파일 이름·checksum·크기)가 형식에 맞지 않거나, 작업 입력이 지정한 학습 작업과 다릅니다. 에이전트는 어댑터를 받지 않고 실행을 거부했습니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 서버와 에이전트의 버전이 같은지 확인한 뒤 새 대화 작업으로 다시 시작하세요.' },
  { code: 'MODEL_PRECISION_UNSUPPORTED', title: '학습 기반 모델 정밀도 불일치', source: CUDA_CHILD,
    cause: 'CUDA 학습의 기반 모델 snapshot에 양자화 설정이 들어 있습니다. CUDA 학습은 양자화되지 않은 기반 모델만 받으며, QLoRA의 4bit 변환은 실행 중에 합니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 다시 추천받아 카탈로그의 학습용 기반 모델 후보를 고르세요.' },
  // CUDA training worker (Linux x86_64 · WSL2; product path NOT_TESTED, failed / FAILED).
  { code: 'CUDA_DRIVER_UNAVAILABLE', title: 'NVIDIA 드라이버를 확인할 수 없음', source: CUDA_CHILD,
    cause: 'NVML(libnvidia-ml.so.1)로 NVIDIA 드라이버 버전을 읽지 못했습니다. CUDA toolkit 버전으로 드라이버를 추정하지 않습니다.',
    action: 'nvidia-smi가 동작하는지 확인하세요. WSL2라면 Windows 쪽 NVIDIA 드라이버가 WSL을 지원하는지 확인한 뒤 다시 실행하세요.' },
  { code: 'CUDA_DRIVER_TOO_OLD', title: 'NVIDIA 드라이버 버전 낮음', source: CUDA_CHILD,
    cause: 'NVIDIA 드라이버가 CUDA 학습 프로필의 최소 버전 580.65.06보다 낮습니다.',
    action: '드라이버를 580.65.06 이상으로 직접 업데이트한 뒤 다시 진단하고 실행하세요. 에이전트는 드라이버를 설치하지 않습니다.' },
  { code: 'CUDA_BF16_UNSUPPORTED', title: 'GPU가 BF16 학습을 지원하지 않음', source: CUDA_CHILD,
    cause: 'GPU의 compute capability가 8.0 미만이거나 BF16 연산을 지원하지 않습니다. 측정된 학습 설정은 BF16을 전제로 합니다.',
    action: 'compute capability 8.0 이상 NVIDIA GPU에서 실행하거나, Apple Silicon의 MLX 학습 후보를 쓰세요.' },
  { code: 'CUDA_DEVICE_UNSUPPORTED', title: '지원하지 않는 CUDA 장치', source: WORKER,
    cause: 'CUDA 학습 실행기가 이 GPU를 측정된 학습 조건에 맞지 않는 장치로 보고했습니다.',
    action: '다른 장비나 MLX 학습 후보를 쓰세요. 반복되면 작업 로그를 개발팀에 전달하세요.' },
  { code: 'CUDA_OUT_OF_MEMORY', title: 'GPU 메모리 부족', source: CUDA_CHILD,
    cause: '학습 중 PyTorch가 GPU 메모리 부족(OutOfMemoryError)을 보고했습니다.',
    action: '다른 GPU 프로그램을 종료하고 다시 실행하거나, 더 작은 모델·QLoRA 후보를 고르세요. 설정을 직접 바꾸지 마세요.' },
  { code: 'CUDA_NF4_UNAVAILABLE', title: 'QLoRA 4bit(NF4) 사용 불가', source: CUDA_CHILD,
    cause: '고정된 bitsandbytes의 CUDA 13.0 라이브러리(libbitsandbytes_cuda130.so)나 NF4 double-quant 기능을 쓸 수 없습니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. LoRA 후보로 실행하거나 작업 로그와 증적 번들을 개발팀에 전달하세요.' },
  { code: 'CUDA_TRAINING_FAILED', title: 'CUDA 학습 실행 실패', source: CUDA_CHILD,
    cause: '위 항목에 해당하지 않는 CUDA 학습 실행 오류입니다. 내부 오류 문장은 서버로 보내지 않습니다.',
    action: '학습 성공으로 해석하지 마세요. 작업 로그의 오류 줄을 확인하고, 반복되면 증적 번들을 개발팀에 전달하세요.' },
  // Pinned Linux runtime and wheel inspection before installation (failed / NOT_TESTED).
  { code: 'RUNTIME_WHEEL_PLATFORM_MISMATCH', title: 'Python wheel 플랫폼 불일치', source: ARTIFACT_FILES,
    cause: '고정 Python wheel의 태그가 대상 Python 버전·Linux 플랫폼(x86_64·aarch64, manylinux 2.28 이하)과 맞지 않습니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 서버와 에이전트의 런타임 프로필 버전이 같은지 확인하고 다시 추천받으세요.' },
  { code: 'RUNTIME_WHEEL_CLOSURE_INVALID', title: 'Python wheel 의존성 불일치', source: ARTIFACT_FILES,
    cause: 'wheel이 요구하는 의존성이 고정된 wheel 묶음과 정확히 맞지 않습니다. 에이전트는 추가 패키지를 받지 않습니다.',
    action: '설치를 우회하지 마세요. 런타임 프로필 버전을 확인하고, 반복되면 작업 로그를 개발팀에 전달하세요.' },
  { code: 'RUNTIME_GLIBC_UNSUPPORTED', title: 'glibc 요구 버전 초과', source: ARTIFACT_FILES,
    cause: '고정 런타임의 네이티브 라이브러리가 지원 기준(glibc 2.28)보다 새 glibc를 요구합니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 작업 로그를 개발팀에 전달하세요.' },
  { code: 'RUNTIME_CXXABI_UNSUPPORTED', title: 'C++ ABI 요구 버전 초과', source: ARTIFACT_FILES,
    cause: '고정 런타임의 네이티브 라이브러리가 지원 기준(GLIBCXX 3.4.25, CXXABI 1.3.11)보다 새 C++ 런타임을 요구합니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 작업 로그를 개발팀에 전달하세요.' },
  { code: 'RUNTIME_NATIVE_DEPENDENCY_MISSING', title: '네이티브 라이브러리 누락', source: ARTIFACT_FILES,
    cause: '고정 런타임·wheel의 네이티브 라이브러리가 필요로 하는 라이브러리를 검사한 파일과 고정 OS 라이브러리 목록 안에서 찾지 못했습니다.',
    action: '시스템 라이브러리를 직접 설치해 우회하지 마세요. 작업 로그를 개발팀에 전달하세요.' },
  { code: 'RUNTIME_NATIVE_DEPENDENCY_UNSUPPORTED', title: '지원하지 않는 네이티브 의존성', source: ARTIFACT_FILES,
    cause: '네이티브 라이브러리가 지원하지 않는 로더나 이름 형식의 의존성을 요구합니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 작업 로그를 개발팀에 전달하세요.' },
  { code: 'RUNTIME_NATIVE_LIBRARY_COLLISION', title: '네이티브 라이브러리 경로 충돌', source: ARTIFACT_FILES,
    cause: '서로 다른 고정 파일이 같은 경로의 네이티브 라이브러리를 설치하려고 합니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 작업 로그를 개발팀에 전달하세요.' },
  { code: 'RUNTIME_LIBRARY_PATH_UNSAFE', title: '안전하지 않은 라이브러리 검색 경로', source: ARTIFACT_FILES,
    cause: '네이티브 라이브러리의 검색 경로(RPATH·RUNPATH)가 런타임 폴더 안의 $ORIGIN 상대 경로가 아닙니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 작업 로그를 개발팀에 전달하세요.' },
  { code: 'RUNTIME_PROJECTION_INVALID', title: 'CUDA 런타임 구성 불일치', source: 'agent/src/compass_agent/cuda_runtime_projection.py',
    cause: '고정 CPython·PyTorch wheel에서 제외·재작성할 파일 목록(CUDA 학습 런타임 projection)이 실제 파일과 맞지 않습니다.',
    action: '사용자가 고칠 수 있는 입력이 아닙니다. 작업 로그를 개발팀에 전달하세요.' },
  { code: 'ARTIFACT_UPLOAD_FAILED', title: '어댑터 업로드 실패', source: WORKER,
    cause: '학습은 끝났지만 어댑터 파일을 서버에 올리지 못했습니다(네트워크 오류 3회, 임대 만료, 파일 변경, 서버 저장 공간 부족 등). 서버는 업로드·검증되지 않은 어댑터를 결과로 받지 않으므로 성공으로 기록하지 않습니다.',
    action: '에이전트 연결과 서버 저장 공간을 확인한 뒤 다시 실행하세요. 작업 로그의 “Adapter upload failed” 줄에 원인 코드가 있습니다.' },
  // Recorded by the backend.
  { code: 'LEASE_EXPIRED', title: '작업 임대 만료', source: 'backend/job_control.py',
    cause: '에이전트가 작업 임대를 갱신하지 못했습니다. 서버의 시간 초과 상태는 실제 프로세스 중지 확인을 뜻하지 않습니다.',
    action: '작업 이력에서 기존 상태와 로그를 복원하고 에이전트 연결을 확인하세요. 중지·정리 확인 전에는 새 작업이나 같은 설정으로 재실행하지 마세요.' },
]

export function failureEntry(code: string) {
  return FAILURES.find(entry => entry.code === code)
}

export function guideAnchor(code: string) {
  return `guide-error-${code}`
}

// C8 candidate `evidence`: where a candidate's memory, speed and quality figures come from. `measured`
// = that exact model file measured on our hardware (REC08 evidence), `estimated` = computed from
// parameter count and quantization; null/absent = the server sent no basis for that figure.
export const memoryEvidenceNotes: Record<EvidenceKind, string> = { measured: '실측 근거 기반 예상치', estimated: '추정치 · 파라미터·양자화로 계산' }
export const UNSTATED_MEMORY_NOTE = '추정치 · 실측값 아님'
export const speedEvidenceNotes: Record<EvidenceKind, string> = {
  measured: '실측 · 우리 장비에서 이 모델 파일로 잰 생성 속도', estimated: '추정 · 파라미터·양자화로 계산' }
export const qualityEvidenceNotes: Record<EvidenceKind, string> = {
  measured: '실측 · 우리 장비에서 이 모델 파일로 푼 Global-MMLU 정답률', estimated: '추정 · 파라미터·양자화로 계산' }

export function memoryEvidenceNote(evidence: CandidateEvidence | null | undefined) {
  if (evidence?.memory === 'estimated' && evidence.memory_basis === 'fitted') return '모델과 설정으로 계산한 메모리 추정치 · 실행 실측값 아님'
  return evidence?.memory ? memoryEvidenceNotes[evidence.memory] : UNSTATED_MEMORY_NOTE
}

export type Verification = {
  profiles: string[]
  platform: string
  runtime: string
  status: 'verified' | 'partial' | 'not_tested' | 'unsupported'
  scope: string
  evidence: string[]
}

// Real inference on real hardware (exit 0, requested context, generated tokens, full offload on
// GPU). Detection, archive checks or fixtures alone are not verification. contracts/runtime-profiles.json
// `verified[]` predates the HW-05 CUDA and MLX runs, so the evidence files below are the source.
export const VERIFICATION: Verification[] = [
  { profiles: ['mlx-lm-0-32-2-macos-aarch64'], platform: 'macOS Apple Silicon', runtime: 'MLX (mlx-lm 0.32.2)', status: 'verified',
    scope: 'Apple M5 Max: 에이전트 작업 경로로 Qwen3-0.6B MLX 실행, Qwen3 MLX 0.6B–14B 문맥 2K/8K(16K/32K 포함) 측정, 1.7B–14B + 0.6B 초안 모델 측정. 초안 수락률은 기록하지 않음.',
    evidence: ['docs/evidence/hw04/MLX_M5_MAX_JOB.json', 'docs/evidence/hw05/MODEL_MATRIX.ko.md'] },
  { profiles: ['llama-cpp-b12110-metal-macos-aarch64'], platform: 'macOS Apple Silicon', runtime: 'llama.cpp Metal', status: 'verified',
    scope: 'Apple M5 Max(MTL0): 전체 레이어 오프로드로 Qwen3 GGUF 0.6B–14B 문맥 2K/8K(16K/32K 포함), 1.7B–14B + 0.6B 초안 모델 측정.',
    evidence: ['docs/evidence/hw04/GPU_M5_MAX_METAL.json', 'docs/evidence/hw05/MODEL_MATRIX.ko.md'] },
  { profiles: ['llama-cpp-b12110-cpu-macos-aarch64'], platform: 'macOS Apple Silicon', runtime: 'llama.cpp CPU', status: 'verified',
    scope: 'Apple M5 Max: 에이전트 작업 경로 E2E, Qwen3 GGUF 0.6B–14B 문맥 2K/8K 측정, 8B + 0.6B 초안 모델 실행.',
    evidence: ['docs/evidence/hw04/JOB_E2E.json', 'docs/evidence/hw05/MODEL_MATRIX.ko.md'] },
  { profiles: ['llama-cpp-b12110-cuda13-linux-aarch64'], platform: 'Linux aarch64 (NVIDIA DGX Spark)', runtime: 'llama.cpp CUDA 13', status: 'verified',
    scope: 'DGX Spark GB10(CUDA 13.4): 전체 레이어 오프로드로 Qwen3 GGUF 0.6B–14B 문맥 2K/8K, 1.7B–14B + 0.6B 초안 모델 측정.',
    evidence: ['docs/evidence/hw05/MODEL_MATRIX_SPARK_CUDA_1.json', 'docs/evidence/hw05/MODEL_MATRIX.ko.md'] },
  { profiles: ['llama-cpp-b12110-cpu-linux-aarch64'], platform: 'Linux aarch64', runtime: 'llama.cpp CPU', status: 'verified',
    scope: 'DGX Spark 네이티브 Ubuntu: 에이전트 작업 경로 E2E(CI용 소형 모델) 성공.',
    evidence: ['docs/evidence/hw04/JOB_E2E.json', 'docs/evidence/hw04/REMOTE_LINUX.json'] },
  { profiles: ['llama-cpp-b12110-cpu-linux-x86-64'], platform: 'Linux x86_64', runtime: 'llama.cpp CPU', status: 'partial',
    scope: 'WSL2(Ryzen 7 8745HS)에서만 확인: 에이전트 작업 경로 E2E, Qwen3 GGUF 0.6B–8B 문맥 2K/8K(14B는 RAM 부족으로 미측정). 네이티브 Linux x86_64는 미검증.',
    evidence: ['docs/evidence/hw04/JOB_E2E.json', 'docs/evidence/hw05/MODEL_MATRIX_WSL2.json'] },
  { profiles: ['llama-cpp-b12110-cuda13-linux-x86-64', 'llama-cpp-b12110-cuda12-linux-x86-64'], platform: 'Linux x86_64 · WSL2 (NVIDIA)', runtime: 'llama.cpp CUDA 13 / 12', status: 'not_tested',
    scope: '프로필과 파일 검사만 있고 실제 GPU 추론 기록이 없습니다.', evidence: [PROFILES_DOC] },
  { profiles: ['llama-cpp-b12110-vulkan-linux-x86-64', 'llama-cpp-b12110-vulkan-linux-aarch64'], platform: 'Linux (AMD·Intel GPU)', runtime: 'llama.cpp Vulkan', status: 'not_tested',
    scope: '실제 GPU 추론 기록이 없습니다. WSL2의 AMD GPU 장비는 CPU로만 측정했습니다.', evidence: [PROFILES_DOC] },
  { profiles: [], platform: 'Windows (네이티브)', runtime: '—', status: 'unsupported',
    scope: '런타임 프로필이 없고 에이전트가 실행 전에 거절합니다. WSL2 안의 Linux로 실행하세요.', evidence: [AGENT_README] },
]

/** The verification row of a runtime profile ("mlx-lm-0.32.2-…" and "mlx-lm-0-32-2-…" name the same profile). */
export function verificationFor(profileId: string) {
  const id = profileId.replaceAll('.', '-')
  return VERIFICATION.find(entry => entry.profiles.includes(id)) ?? null
}
