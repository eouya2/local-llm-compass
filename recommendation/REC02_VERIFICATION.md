# REC-02 검증 기록

## PR #71 CI 줄바꿈 수정 — 2026-11-14 KST

사용자 제공 CI 로그: Linux/Python 3.13.18/pytest 9.2.0, 1 failed / 88 passed.
실패 검사는 test_measured_source_bytes_and_model_context_binding의 원본 SHA-256 대조다.
기록한 Windows CRLF 해시 315acb9b858de2be3987e1d4a7c0cd291e3898ea9f5ed18849b531dcefdaa4e9와
Git이 LF로 변환한 f7085f25a5c0ad28efc334865825a63a3366fbc0fbfab9d7f72b3e00730dd568이 달랐다.
기존 원본 bytes에서 CRLF만 LF로 변환하면 CI 해시와 정확히 일치함을 재현했다.

수정: 원본 자료 파일을 LF로 저장하고, .gitattributes에서 해당 파일에만 text eol=lf를 적용한다.
source_sha256도 LF 파일 bytes에 맞추고 byte 형식을 metadata에 명시한다.
테스트의 read_bytes()/SHA-256 대조는 변경하지 않았고 JSON 재직렬화/해시 우회/skip은 없다.

```text
python -m pytest tests -q
89 passed in 3.20s
python -m ruff check rec02_memory.py tests/test_rec02_memory.py
All checks passed!
```

별도 임시 Git 저장소에서 CRLF 입력을 add하고 core.autocrlf=true/false 각각 checkout-index로
내보낸 결과, 두 경우 모두 LF bytes와 f7085f25a5c0ad28efc334865825a63a3366fbc0fbfab9d7f72b3e00730dd568을 확인했다.
이 검사는 로컬 Git의 줄바꿈 변환 회귀이며 수정 후 원격 CI 성공은 push 뒤 확인해야 한다.

2026-11-14 KST, 기준 develop 9cbb6fc3ff2292931a986e60838f911f9bccfe57.
별도 Git archive 작업 폴더에서 구현했으며 아직 사용자 브랜치에 커밋하지 않았다.
Windows / Python 3.13.4 / pytest 8.4.2 / Pydantic 2.14.3 / jsonschema 4.26.0 / Ruff 0.14.4.

recommendation 폴더에서 실행:

```text
python -m pytest tests -q
89 passed in 2.97s

python -m ruff check rec02_memory.py tests/test_rec02_memory.py
All checks passed!
```

기존 27개 + REC-02 신규 62개다. 기존 namespace/wire 검사는 CI와 같은
BE-01 1452c2ccba7905bdc83f47afc082139e37023f81 사본을 .contracts/backend에 두고 실행했다.
테스트를 skip하거나 기존 assertion을 수정하지 않았다.

초기 계산기 실행: 84 passed in 3.07s. 이후 MLX quantization을 GGML layout으로
계산하지 않도록 보완하고 frozen fixture·실측 source 연결 회귀를 추가했다.
추가 후 89 passed in 2.93s, formatting 후 최종 결과는 위와 같다.
이 REC-02 작업에서 검출된 pytest 실패는 없으며, 리뷰 과정에서 범위 제한을 명시했다.

검사: 양자화 block metadata/row padding, 정확한 parameter 합, KV context/sequence,
prompt batch와 profile 결합, 0/null/음수 예산, GPU limit, 단일 unified pool,
host/VRAM 각각의 초과, unknown NVML topology, 모델 pin/license, 지원 만료/작업 구분,
공개 schema 및 CPU/MLX/CUDA fixture 재생, M5 원본 checksum·모델/context 연결과 signed error.

M5 source는 #68 head 77552e7에 포함된 팀 실측 자료이며 이 세션에서 측정하지 않았다.
RSS 기반 파생 요구량과 RSS의 비교는 **독립 모델 예측 정확도 검증이 아니다**.
실제 tensor metadata/profile 기반 예측과 별도 실측을 대조하는 완료 조건은 아직 남아 있다.
실제 agent 감지/설치/모델 실행, BE 저장·조회, REC-08 연결, 원격 CI는 미검증이다.
추정치를 실측 또는 실행 PASSED로 표시하지 않았다. #18 종료는 후속 연결 이후 판단한다.

## Hardware review 반영 — 2026-11-14

적용 기준: PR #71의 eab3c02 이후 수정. Windows/Python 3.13.4에서 recommendation
디렉터리를 작업 경로로 `python -m pytest tests -q` 실행: **122 passed in 3.31s**.
기존 89개 + 리뷰 회귀 33개. 변경 Python 3개 파일의 Ruff 0.14.4 검사 통과.
초기 실행은 저장소 루트에서 모듈 경로 없이 호출해 import collection 오류가 발생했다.
제품 코드를 우회하지 않고 CI와 같은 recommendation 작업 경로로 다시 실행했다.

- M5/Spark CPU unified 단일 pool 허용, GPU limit을 CPU에 전용하지 않음.
- arm64 CPU Q8_0/Q4_K/Q6_K 재배치 비용 0/null을 needs_information으로 처리.
- 14B의 12 GiB 가용·1 GiB 예약·M5 REPACK 로그 비용 입력은 does_not_fit.
  Linux 대조는 계산 회귀이며 Spark 실측 검증으로 표시하지 않는다.
- dedicated_vram wire enum과 physical_host/unknown scope 정보 부족 처리.
- 6개 고정 GGUF의 실제 tensor/KV metadata로 estimate()의 weights/KV를 검사.
  두 context씩 12개 KV 결과가 기존 M5 로그와 일치한다. 전체 RSS 오차 검증은 아님.
- 3000 context b12110 입력은 effective length 확인 필요. 3072 × 2 sequences는
  전체 6144 context로 계산되며 CLI 총 context를 sequence마다 재사용하지 않도록 문서화.
- 원본 scope 문자열과 LF Git blob ID를 fixture에 기록. 파생 RSS 범위 assertion 제거.

GGUF는 HTTP range로 각 파일 앞 8 MiB만 취득했다. 전체 모델 실행/다운로드/hash 재계산은
수행하지 않았다. checksum은 기존 고정 HW-05 metadata에 결합되며 부분 취득 해시는 별도다.
양의 extra_weight_bytes 검사는 누락 방지이며 값의 충분성까지 인증하지 않는다.
profile adapter/정책의 실제 RSS 검증, REC-08/BE 연결, 원격 CI는 후속 확인 항목이다.
