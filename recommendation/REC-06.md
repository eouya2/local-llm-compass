# REC-06 플랫폼·소스·라이선스 계약 초안

Refs #22. 기준 develop은 `a45ac4d`, REC-07 참조는
`95f2db8237a3a9208ae43ae41116f6220e37db55`다. 미병합 REC-07 구현은 복사하지
않았다. 이 초안은 전체 계약 동결, 실제 장비 연동 또는 실행 승인이 아니다.

## 파일과 검증

- `contracts/rec06/catalog.json`: 고정 소스 4개, 플랫폼 14개, 작업별 행 42개.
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
| NVIDIA dGPU Linux/WSL/Windows | 선택 경로 | llama.cpp 추론, PEFT 학습의 조건부 후보 |
| NVIDIA Spark Linux aarch64 | 선택 경로 | dGPU 결과를 승계하지 않고 unknown |
| AMD iGPU WSL/Windows, dGPU Linux | ROCm/HIP·Vulkan 후보 | 세 작업 모두 unknown; REC-07 runner 매핑 미확정 |

`support`는 **프로젝트 경로 계약** 상태다. `unsupported`인 CPU 학습 행은
이번 프로젝트 adapter 계약에 없다는 뜻이며 upstream 전체가 학습 불가능하다는
주장이 아니다. `conditional`은 특정 모델·드라이버·빌드의 실행 성공을 뜻하지 않는다.
`implementation`과 `execution_validation`은 별도이며 이 초안의 모든 행은
`NOT_TESTED`다. HW-04의 특정 M5 개발용 smoke 결과도 플랫폼 전체의 PASSED로
복사하지 않는다. 선택 MLX 미설치가 필수 CPU 경로를 막지 않는다.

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
