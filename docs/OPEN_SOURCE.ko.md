# 수업 외 오픈소스 활용 기록

언어 자체나 PostgreSQL 사용만으로 이 평가 항목을 충족했다고 기록하지 않습니다. 팀원이 수업에서 배우지 않은 도구인지 공통 설계 Issue에서 확인하고 실제 연동 증적을 남깁니다.

| 후보 | 사용 목적 | 라이선스·버전 확인 | 완료 조건 |
| --- | --- | --- | --- |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | CPU 추론·GGUF 모델 실행·실행 로그 수집, CUDA 확보 시 GPU 추론 | 선택 commit/tag의 LICENSE 및 의존성 기록 | 실제 API/agent 연동과 모델 smoke test |
| [MLX-LM](https://github.com/ml-explore/mlx-lm) | Apple Silicon 추론·LoRA/양자화 LoRA | 선택 commit/tag의 LICENSE 및 지원 문서 기록 | 실제 Mac에서 실행·학습 검증 시 추가 |
| [PEFT](https://github.com/huggingface/peft) / [bitsandbytes](https://github.com/bitsandbytes-foundation/bitsandbytes) | CUDA LoRA / 4bit QLoRA 학습 | 선택 GPU·PyTorch·Transformers·양자화 조합의 버전·라이선스·호환성 기록 | 장비 확보 시 짧은 학습·adapter 저장·재로딩 검증 |

아직 도구의 특정 버전과 사용 모델은 고정하지 않았습니다. 도입 Issue에서 버전, 공식 출처, 라이선스 파일, 설치 경로, 사용하는 기능, 수업 미사용 확인 근거를 남기고 선택합니다. 모델 가중치와 데이터셋의 라이선스는 실행 도구의 라이선스와 별도로 확인합니다. gated 모델의 동의·토큰은 사용자가 관리하며 저장소와 로그에 기록하지 않습니다.

MLX-LM의 [공식 LoRA 문서](https://github.com/ml-explore/mlx-lm/blob/56230fa02b8ff8330daf26dc95c28480423ed5fe/mlx_lm/LORA.md)는 비양자화 원본의 LoRA와 양자화 원본의 QLoRA를 구분합니다. 이 표현을 사용하되 CUDA PEFT/bitsandbytes의 지원 조건을 MLX에 그대로 적용하지 않습니다.

프로젝트 자체의 공개 배포 라이선스는 팀 합의 전 추가하지 않습니다. 외부 오픈소스와 모델의 라이선스 준수 의무는 비공개 개발에서도 확인합니다.
