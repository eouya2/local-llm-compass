# 작업 증적 내보내기

소유자가 빈 JSON 객체와 `Idempotency-Key`로 `POST /api/v1/jobs/{job_id}/evidence-bundle`을 호출한다.
응답은 JSON manifest, schema version, manifest의 SHA-256을 포함한다. 같은 키를 다시 쓰면 같은 응답을 반환한다.
내보내기는 감사 이벤트에 기록된다.

manifest에는 고정 모델 revision과 checksum, 알려진 라이선스, 관측 상태, 추천 추정값, 동의 상태·버전,
작업 이벤트, 실행 검증 상태와 산출물 메타데이터가 포함된다. 미수집·unknown 관측 상태를 구분한다.
서버는 사전에 정한 필드만 내보낸다. 원본 하드웨어 보고서, 사용자 입력과 자유 텍스트 로그, 자격 증명,
로컬 경로, 가중치와 산출물 본문은 응답에 포함되지 않는다.

응답을 `bundle.json`에 저장하고 backend에서 `python -m evidence_bundle bundle.json`으로 검증한다.
checksum은 manifest 무결성 확인에 사용한다. 실기기 기록 연결, 다운로드 가능한 산출물과 통합 환경은 #11의 후속 검증 범위다.
