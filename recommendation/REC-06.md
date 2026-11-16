# REC-06 플랫폼·소스·라이선스 계약 초안

Refs #22. 최초 기준은 develop `a45ac4d`이며 HW 리뷰 반영 후 `354c96c`를 병합했다.
REC-07 참조 `95f2db8237a3a9208ae43ae41116f6220e37db55`는 #43을 통해 develop에
병합되어 함께 포함된다. 공개 모듈은 rec06_contract와 rec07_contract를 모두 보존한다.
이 초안은 전체 계약 동결, 실제 장비 연동 또는 실행 승인이 아니다.

## 파일과 검증

- `contracts/rec06/catalog.json`: 고정 소스 4개, 플랫폼 16개, 작업별 행 49개(Apple Metal 추론은 MLX-LM과 llama.cpp 두 행).
- `contracts/rec06/licenses/`: 해당 revision의 원본 LICENSE bytes와 카탈로그 SHA-256.
- `contracts/rec06/schema.json`: 구조 검사용 JSON Schema.
- `rec06_contract.py`: 구조·참조·정책 검증과 로컬 LICENSE checksum 검사.
- `fixtures/rec06-handoff.json`: 모델 정보가 없는 합성 HW-04 인계와 예상 거부/부족 결과.

소비자는 `load_catalog(path)`로 읽는다. JSON Schema만 통과한 객체를 검증된
카탈로그로 취급하지 않는다. 식별자 중복, 행별 근거 소속, 플랫폼/소스 참조,
runner 대응, 라이선스 파일 checksum은 Python 의미 검증 단계에서 검사한다.
`Catalog.model_validate`만 호출하면 파일 bytes 검사는 수행되지 않는다.
이는 REC-07의 공개 요청/응답 wire schema를 대체하는 계약이 아니다.

```python
from rec06_contract import ModelMetadata, inspect_handoff, load_catalog

catalog = load_catalog("contracts/rec06/catalog.json")
# fixture의 row_id/model을 전달하면 expected와 같은 metadata 준비 상태가 나온다.
# 모델의 실제 지원 판정은 REC-01의 정확한 Cell과 근거로 별도 수행한다.
```

## 플랫폼·작업 범위

| 경로 | 구분 | 초안 상태 |
| --- | --- | --- |
| CPU llama.cpp, Linux/macOS/Windows | 필수 추론 경로 | 조건부; Windows native 실행기는 차단 상태 |
| Apple Silicon MLX-LM | 선택 경로 | 추론/LoRA/QLoRA 각각 조건부 |
| Apple Silicon llama.cpp Metal | 선택 경로 | GGUF 추론 조건부, runner `metal-native` |
| NVIDIA dGPU Linux/WSL/Windows | 선택 경로 | llama.cpp 추론, PEFT 학습의 조건부 후보 |
| NVIDIA Spark Linux aarch64 | 선택 경로 | llama.cpp 추론은 Spark 확인을 조건으로 조건부(dGPU 결과를 승계하지 않음), 학습은 unknown |
| AMD iGPU WSL/Windows, dGPU Linux | ROCm/HIP·Vulkan 후보 | 세 작업 모두 unknown; REC-07 runner 매핑 미확정 |

`support`는 **프로젝트 경로 계약** 상태다. `unsupported`인 CPU 학습 행은
이번 프로젝트 adapter 계약에 없다는 뜻이며 upstream 전체가 학습 불가능하다는
주장이 아니다. `conditional`은 특정 모델·드라이버·빌드의 실행 성공을 뜻하지 않는다.
`implementation`과 `execution_validation`은 별도이며 이 초안의 모든 행은
`NOT_TESTED`다. HW-04의 특정 M5 개발용 smoke 결과도 플랫폼 전체의 PASSED로
복사하지 않는다. 선택 MLX 미설치가 필수 CPU 경로를 막지 않는다.

Linux x86_64/WSL2 NVIDIA의 LoRA·QLoRA 제품 경로는 고정 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64` recipe, safetensors snapshot과 `config-v1` 학습 설정으로 연결한 개발 경로입니다. 해당 네 행의 구현 상태는 `development_only`, 실행 검증은 계속 `NOT_TESTED`입니다. 동일한 전체 runtime bundle·모델·데이터셋·설정·외장 GPU에 묶인 실제 학습 측정이 있어야 후보로 허용하며, RTX의 추론 측정이나 Spark 공유 메모리 학습 결과로 대체하지 않습니다. 버전·바이트 pin은 상위 검토용 소스 commit과 구분해 [학습 안내](../backend/TRAINING.ko.md)와 [실제 wheel receipt](../docs/evidence/hw04/CUDA_LINUX_WHEEL_RECEIPT.json)를 따릅니다.

DGX Spark(`nvidia-spark`)의 LoRA·QLoRA 행은 고정 `pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64` recipe에 연결한 개발 경로로 `support:"conditional"`, `implementation:"development_only"`이며 실행 검증은 `NOT_TESTED`다. 같은 GB10 host(CPU·GPU·driver·공유 시스템 pool)에서 전체 bundle·모델·데이터셋·설정에 묶인 통합 메모리 학습 실측(allocator 예약 peak + 프로세스 peak RSS)이 있을 때만 후보가 된다. Spark 추론 결과나 x86_64 외장 GPU 학습 결과는 이 행을 승인하지 않는다.

플랫폼 ID는 조회용 profile이며 HW-01 원본 enum이나 보고서 ID가 아니다.
BE/HW가 소유권을 검사한 보고서에서 OS/architecture/execution_context,
runtime backend, GPU vendor/device_kind와 runtime→device→pool 관계를 대조해야 한다.
WSL을 native로 바꾸거나 AMD를 CUDA로 매핑하지 않는다. Spark와 일반 dGPU도
별도로 대조한다. 관측 범위·출처, unknown과 관측된 0을 보존한다.
CPU는 REC-07의 `cpu` 대상 규칙을 따르며 selected/alternatives는 동일 target이다.
이 실제 보고서→profile adapter 및 HW-02 연동 검증은 아직 구현하지 않았다.

## 소스·라이선스와 실행 입력

각 소스는 repository, 40자리 revision, 고정 문서 URL, LICENSE 원본 checksum,
수집일, 선택 이유를 기록한다. llama.cpp는 HW-04 b12110 pin, MLX-LM은 기존 프로젝트
문서 pin을 사용한다. PEFT/bitsandbytes는 2026-11-12 조회한 commit을 검토용으로
고정했으며 검증된 배포 release로 표시하지 않는다. dependency 목록은 완전한
SBOM이 아니며 선택한 binary/wheel의 전이 의존성·버전·라이선스 감사가 남아 있다.
소스 MIT/Apache-2.0 기록은 모델·데이터셋의 사용 허가를 대신하지 않는다.
수업에서 사용하지 않은 도구인지도 강의계획/과제 근거가 없어 `unknown`이다.

HW-04 인계 시 정확한 artifact source/revision/SHA-256/size/platform/build와
모델 revision/license/license reference/format/checksum을 별도로 대조해야 한다.
`inspect_handoff`는 모델 metadata의 누락·placeholder·CI 전용 미확인 라이선스를
표시하는 사전 검사다. 모든 누락이 해소돼도 실행을 승인하거나 모델 지원을
판정하는 API가 아니다. 특히 소스 commit과 실제 binary의 동일성을 이 검사로
증명하지 않는다. 실제 adapter·다운로드·설치는 HW-04의 책임이다.

GGUF와 safetensors snapshot은 서로 대체하지 않는다. LoRA/QLoRA는 각 행의
training 입력과 별도 모델/설정 근거가 필요하다. config-v2의 rank·Dataset snapshot,
target 및 plan digest/재동의 연결이 확정되기 전 학습 실행 전달은 보류한다.
메모리 예약 정책의 값/revision도 이 초안에서 임의로 정하지 않는다.

## 검토·완료 조건

하드웨어 담당은 profile/작업별 근거와 HW-04 입력·출력 계약을, 통합 담당은
의존성/라이선스 기록과 플랫폼별 설치 제약을 검토한다. 실제 HW-02 보고서 연결,
정확한 배포 의존 라이선스, 수업 미사용 근거와 REC-07 합의가 남아 있으므로
이 초안만으로 #22를 닫지 않는다.

recommendation 디렉터리에서 `python -m unittest discover -s tests -v` 또는
`python -m pytest tests -q`로 검증한다. 테스트는 외부 다운로드나 모델 실행 없이
플랫폼/작업 격리, 잘못된 pin·참조·라이선스 bytes, 모델 metadata 누락과 인계 경계를
검사한다. 기존 REC-01 테스트의 고정 BE Git 객체는 여전히 필요하다.


## HW 리뷰 반영 (2026-11-13)

모델 revision은 소스 commit과 별도로 40/64자리 lowercase hex를 받으며 모델 checksum은
`sha256:<64 hex>`만 받는다. LICENSE Snapshot.sha256은 기존 raw 64 hex를 유지한다.
고정 문서 URL은 owner/repo/blob/revision을 경로 구성요소로 대조하고 query/fragment,
빈 경로·점 경로·역슬래시·percent encoding을 거부한다. URL을 정규화해 다른 revision으로
이동시키지 않는다.

Linux aarch64의 `cpu-linux-aarch64`와 WSL x86_64의 `cpu-wsl`을 추가했다.
각각 추론 필수, LoRA/QLoRA는 기존 CPU 행과 같은 상태다. GPU 유형이 unknown이어도
CPU 경로 대조에는 GPU 정보를 요구하지 않는다. 실행 검증 상태는 여전히 NOT_TESTED다.

profile execution_context는 HW-01의 `native_host`/`wsl`과 맞췄다. vm/container/unknown은
이 초안 profile과 매칭하지 않는다. 표시용 device 이름과 별도로 gpu_vendor/device_kind를
보존한다. `Platform.matches`는 이미 상태·scope·소유권·runtime/device/pool 관계를 검증한
값의 키 비교만 수행하며 원본 보고서를 파싱하는 adapter가 아니다.

HW 보완에 따라 Spark는 device_kind=soc를 요구하지 않는다. Linux/aarch64/NVIDIA는
후보 조건이며 일반 NVIDIA dGPU는 x86_64로 한정한다. 이 후보 조건은 Jetson도 만족하므로
자동 선택에는 충분하지 않다. 독립된 근거로 Spark임을 확인한 소비자가
`verified_platform="dgx-spark"`를 공급할 때만 Spark profile과 매칭한다. 현재 HW 보고서만으로
그 근거를 만들 수 없다면 unknown을 유지한다. GPU 모델명 문자열로 추정하지 않는다.
이 확인값은 HW wire 필드 추가가 아니며 실제 공급 adapter는 후속 합의 대상이다.

AMD integrated/discrete는 관측된 device_kind를 요구한다. HW가 WSL adapter flag 관측을
제공하기 전에는 매칭하지 않으며 native Linux의 device_kind가 unknown인 동안
amd-dgpu-linux-* 행도 실제 보고서에서 선택하지 않는다. NVIDIA dGPU와 Apple GPU 역시
요구하는 유형이 unknown이면 선택하지 않는다. Spark/WSL CPU 실측 증적은 해당 CPU 경로의
근거이며 CUDA/ROCm/Vulkan 또는 모델 전체 지원으로 승계하지 않는다.

## GPU 추론 경로 (2026-11-14)

REC-07의 `metal-native` 추가(커밋 `9677fc5`)에 맞춰 `rec07_revision`을 그 커밋으로 올렸다.
`apple-metal-llamacpp-inference` 행을 추가했다: apple-metal 플랫폼, backend llama.cpp, runner
`metal-native`, 조건부, NOT_TESTED. 근거는 고정 revision의 llama.cpp `docs/build.md` Metal 절이다
(macOS에서 Metal이 기본 활성화되어 GPU에서 계산한다). runner 대응 검사는 Metal 플랫폼에서
backend에 따라 llama.cpp→`metal-native`, MLX→`mlx-native`를 요구한다.

`nvidia-spark-inference`는 unknown에서 조건부로 바꿨다. 기존 조건에 "관측된 GPU 모델이 정확히
`NVIDIA GB10`이고 Linux aarch64일 때만 Spark로 확인"을 추가했다. 선택기는 여전히
`verified_platform="dgx-spark"`가 없으면 이 플랫폼과 매칭하지 않는다. x86_64 dGPU 결과를 승계하지 않는다.
백엔드와 HW-04가 이제 GPU 빌드를 받아 실행하므로 llama.cpp GPU 추론 행(Metal, NVIDIA Linux/WSL/Spark)의
`implementation`은 `development_only`다. 실행 검증은 여전히 NOT_TESTED이며 Vulkan 행의 runner는
근거 장비가 없어 null로 둔다.

NVIDIA dGPU와 Apple GPU의 `device_kind`는 HW가 관측하지 않는다. 백엔드 adapter는 GPU 모델명이 아니라
관측된 메모리 구조로만 정한다: Apple GPU가 실행 환경의 `shared_system` pool을 쓰면 `soc`,
GPU가 `dedicated_vram` pool을 가지면 `discrete`. 둘 다 아니면 unknown으로 두어 매칭하지 않는다.
