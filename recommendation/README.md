# REC-01 지원 행렬 초안 v0.1

행 하나는 작업·실행기·OS·가속기·백엔드 버전·정밀도·모델·revision·라이선스 조합이다. Python 계약은 support_matrix.py의 Cell, Evidence, Decision에 정의한다. fixtures/placeholder.json은 세 실행 경로의 합성 입력이다. 추론 근거를 LoRA나 QLoRA에 재사용하지 않는다.

근거에는 같은 행의 적용 버전, 공식 문서 URL 또는 코드·실측 artifact 참조, 수집일과 만료일을 기록한다. 유효기간은 양 끝 날짜를 포함한다. 근거가 충돌하거나 유효한 근거가 없으면 unknown이다. 추정치는 별도 estimates에 가정·단위·만료일과 함께 기록하고 판정에 사용하지 않는다.

supported는 유효 근거가 지원을 나타낼 때, conditional은 추가 조건 확인이 필요할 때, unsupported는 미지원 근거가 있을 때 쓴다. placeholder는 항상 추천 대상에서 제외한다. 모델 revision·라이선스 누락도 추천을 차단한다. 실제 실행 상태는 별개로 보존하며 성공과 실패에는 실행 기록이 필요하다.

recommendation 폴더에서 `python -m unittest discover -s tests -v`로 실행한다. CI는 `python -m pip install -e ".[test]"` 후 같은 테스트를 pytest로 실행한다.

HW-01의 단위·누락값 규칙과 BE-01의 응답 계약을 맞추고 하드웨어·백엔드 리뷰를 받은 뒤 버전을 올리고 예제를 고정한다.
