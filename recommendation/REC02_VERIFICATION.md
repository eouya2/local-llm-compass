# REC-02 검증 기록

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
