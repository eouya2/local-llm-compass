# 수업 외 오픈소스 활용 기록

언어 자체나 PostgreSQL 사용만으로 이 평가 항목을 충족했다고 기록하지 않습니다. 팀원이 수업에서 배우지 않은 도구인지 공통 설계 Issue에서 확인하고 실제 연동 증적을 남깁니다.

**현재 상태: Fastfetch 로컬 연동 구현.** Fastfetch 2.61.0의 고정 설정 출력→HW-01 JSON 저장·오류 처리를 구현하고 M5 Max·DGX Spark·WSL2에서 실제 검증했습니다. [코드·실행법](../agent/README.ko.md) / [M5 Max 실측](evidence/hw02/M5_MAX.ko.md) / [Spark·WSL2 실측](evidence/hw02/REMOTE.ko.md). NVIDIA/AMD별 보강 probe, API·화면 연결과 수업 미사용 확인은 남아 있으므로 평가 항목 전체 완료를 주장하지 않습니다.

## 공통 하드웨어 감지와 장치별 보강

| 도구 | 도입 방향과 실제 연결할 기능 | 라이선스·공식 근거 | 담당 작업 |
| --- | --- | --- | --- |
| [Fastfetch](https://github.com/fastfetch-cli/fastfetch) | 로컬 수집·HW-01 변환 구현, 검증 기준 2.61.0. 설치된 외부 실행 파일을 호출 | [MIT (2.61.0)](https://github.com/fastfetch-cli/fastfetch/blob/2.61.0/LICENSE), [GPU 필드·플랫폼별 출처](https://github.com/fastfetch-cli/fastfetch/wiki/Modules-GPU) | HW-02 로컬 부분 구현; HW-05 실행 중 실제 값 대조 후속 |
| [nvidia-ml-py](https://pypi.org/project/nvidia-ml-py/) | 지원되는 NVIDIA 장치의 메모리 전체/사용/여유량과 드라이버 정보 보강. 설치 패키지는 `nvidia-ml-py`, Python import는 `pynvml` | 공식 패키지의 BSD 3-clause 조건. NVML을 호출하는 Python 래퍼 | HW-02 NVIDIA probe, HW-05 장비 검증 |
| [AMD SMI](https://rocm.docs.amd.com/projects/amdsmi/en/latest/) | 지원되는 AMD 장치에서 VRAM·드라이버 등 누락된 정보를 보강 | MIT. 현재 소스는 [ROCm/rocm-systems](https://github.com/ROCm/rocm-systems/tree/develop/projects/amdsmi); 선택 버전의 라이선스 확인 | HW-02 AMD probe, HW-05 장비 검증 |

Fastfetch를 감지 시작점으로 사용하고 필요한 필드에만 보강 도구를 연결합니다. 모든 제조사의 도구를 필수 설치하지 않습니다. NVIDIA의 NVML 라이브러리·드라이버 자체를 오픈소스라고 표현하지 않으며, Apple Metal은 운영체제 API이므로 별도의 오픈소스 도입 건수로 세지 않습니다.

수집값은 **도구 출력 → HW-01 정규화 → API 저장 → 진단 화면·추천 입력**으로 연결합니다. 실행 명령 예시와 상세 변환 규칙은 [하드웨어 계약](HARDWARE_CONTRACT.ko.md)을 따릅니다.

- 고정 버전·설정·사용 API·단위·관찰 범위를 기록하고, 정제된 출력과 정규화 결과를 함께 대조합니다. CLI 화면 문자열 대신 구조화된 JSON/API 응답을 소비합니다.
- 값 누락·명령 부재·권한 거부·timeout·파싱 실패는 원인과 함께 unknown으로 처리합니다. 도구의 실패나 숨김 필터로 빈 GPU 목록이 나왔다고 GPU 없음으로 판정하지 않습니다.
- 전용 VRAM·공유 메모리·시스템 RAM을 구분합니다. Apple의 권장 working set 같은 budget을 물리 RAM·현재 여유량·확정 할당 한도로 복사하지 않습니다. 기존 `addressable_memory_limit_bytes`에 권장값을 그대로 넣지 않습니다.
- WSL·컨테이너에서 보이는 값은 해당 환경의 관측입니다. AMD SMI의 WSL backend는 실험적·선택형이므로 실제 build·드라이버·장치에서 가능한 필드만 기록합니다. [AMD WSL 조건](https://rocm.docs.amd.com/projects/amdsmi/en/develop/how-to/amdsmi-wsl-mode.html)
- GPU 감지 성공은 CUDA/ROCm/Metal 작업이나 추론·LoRA·QLoRA 성공을 뜻하지 않습니다. 같은 하위 API를 사용하는 도구 결과를 독립 실측으로 세지 않습니다.

## 추론·학습 실행 도구

CPU의 llama.cpp 경로는 최소 필수 실행 목표로 유지합니다. GPU 경로는 확보한 장비와 정확한 지원 조합에 맞춰 검증합니다.

| 후보 | 사용 목적 | 라이선스·버전 확인 | 완료 조건 |
| --- | --- | --- | --- |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | CPU 추론·GGUF 모델 실행·실행 로그 수집, CUDA 확보 시 GPU 추론 | 선택 commit/tag의 LICENSE 및 의존성 기록 | 실제 API/agent 연동과 모델 smoke test |
| [MLX-LM](https://github.com/ml-explore/mlx-lm) | Apple Silicon 추론·LoRA/양자화 LoRA | 선택 commit/tag의 LICENSE 및 지원 문서 기록 | 실제 Mac에서 실행·학습 검증 시 추가 |
| [PEFT](https://github.com/huggingface/peft) / [bitsandbytes](https://github.com/bitsandbytes-foundation/bitsandbytes) | CUDA LoRA / 4bit QLoRA 학습 | 선택 GPU·PyTorch·Transformers·양자화 조합의 버전·라이선스·호환성 기록 | 장비 확보 시 짧은 학습·adapter 저장·재로딩 검증 |

## 추가 공통 기능 후보

| 후보 | 활용 검토 범위 | 연결 작업 |
| --- | --- | --- |
| [psutil](https://psutil.io/) | CPU·RAM·디스크·프로세스 정보 보조 수집. GPU 상세 감지나 WSL/컨테이너 한도 판정을 대신하지 않음 | HW-02·03·05 |
| [huggingface_hub](https://huggingface.co/docs/huggingface_hub/en/package_reference/hf_api) | 모델 메타데이터 수집과 revision 고정 다운로드·캐시. 카드의 라이선스 누락은 unknown으로 보존하고 모델별 사용 조건은 별도 확인 | BE-03, REC-06, HW-04 |

두 라이브러리는 추가 검토 후보이며 아직 의존성에 넣지 않았습니다. [psutil 라이선스](https://github.com/giampaolo/psutil/blob/master/LICENSE)는 BSD 3-clause, [huggingface_hub 라이선스](https://github.com/huggingface/huggingface_hub/blob/main/LICENSE)는 Apache-2.0입니다. 최초 온라인 조회·다운로드와 우리 DB/파일 캐시를 이용한 오프라인 동작은 구분하여 설계합니다.

## 역할별 완료 증적

| 작업·담당 | 남길 완료 증거 |
| --- | --- |
| HW-02 / hardware | 고정 버전/설정의 출력 fixture, HW-01 변환 코드, 정상·필드 누락·실패·공유 메모리 parser 테스트, 가용 장비의 실제 수집 결과 |
| BE-05·FE-02 / backend·frontend | 정규화된 진단의 저장·조회·표시, 출처·시각·unknown 이유가 보존되는 연결 테스트 |
| HW-05 / hardware | 실제 장비에서 도구가 반환한 값과 정규화 결과 대조. 추론/학습 실행 증거는 별도 기록 |
| REC-06 / recommendation + hardware | 도구별 고정 버전·소스·라이선스, 적용 OS/장치와 조회 한계, 수업 미사용 확인 자료. 원시 수치를 곧바로 모델 지원 판정으로 쓰지 않는 규칙 |
| INF-03·04·05 / infrastructure + 각 담당 | GPU 없는 CI의 fixture 테스트 성공·실패 검출 기록과 실제 장비 검증 증거를 구분. 최종 API/화면 연결 시연 증적 |

**평가에서 보여줄 공통 기능:** Fastfetch 등으로 진단 → 정규화된 보고서 저장 → 화면에서 GPU/메모리와 누락 이유 확인. 연동 코드·테스트·실제 시연과 수업 미사용 확인이 갖춰진 도구를 활용 실적으로 기록합니다. 패키지 설치·README 목록·예제 JSON만으로 완료 처리하지 않습니다.

## 버전·라이선스 기록

Fastfetch는 **2.61.0**을 출력 fixture·로컬 검증 기준으로 삼고 매 실행 때 실제 버전을 보고서 출처에 기록합니다. 바이너리를 저장소에 포함하거나 자동 설치하지 않습니다. 다른 버전의 결과는 추가 검증이 필요하며 배포할 도구 버전의 강제 고정은 HW-03에서 다룹니다. 나머지 도구와 사용 모델의 버전 선택은 후속입니다. 도입 Issue에는 공식 출처·라이선스·기능·수업 미사용 근거도 남깁니다. 모델 가중치·데이터셋 라이선스는 도구와 별도로 확인하며 gated 모델 동의·토큰은 사용자가 관리합니다.

MLX-LM의 [공식 LoRA 문서](https://github.com/ml-explore/mlx-lm/blob/56230fa02b8ff8330daf26dc95c28480423ed5fe/mlx_lm/LORA.md)는 비양자화 원본의 LoRA와 양자화 원본의 QLoRA를 구분합니다. 이 표현을 사용하되 CUDA PEFT/bitsandbytes의 지원 조건을 MLX에 그대로 적용하지 않습니다.

프로젝트 자체의 공개 배포 라이선스는 팀 합의 전 추가하지 않습니다. 외부 오픈소스와 모델의 라이선스 준수 의무는 비공개 개발에서도 확인합니다.
