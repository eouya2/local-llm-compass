import { useState } from 'react'
import type { HardwareInfo } from '../types/hardware'

type Props = {
  hardware: HardwareInfo
}

function HardwareConsentPage({ hardware }: Props) {
  const [agreed, setAgreed] = useState(false)
  const [message, setMessage] = useState('')

  // 입력값이 없으면 확인되지 않음으로 표시
  function displayValue(value: string) {
    return value.trim() || '확인되지 않음'
  }

  function getMemoryType() {
    if (hardware.memoryType === 'shared') {
      return 'CPU·GPU 공유 메모리'
    }

    if (hardware.memoryType === 'dedicated') {
      return '별도 GPU 메모리'
    }

    return '확인되지 않음'
  }

  // 하드웨어를 확인한 환경
  // 실제 설치 계획의 실행 대상과는 구분
  function getEnvironment() {
    if (hardware.environment === 'host') {
      return 'host - 실제 컴퓨터'
    }

    if (hardware.environment === 'guest') {
      return 'guest - 가상 실행 환경'
    }

    return '확인되지 않음'
  }

  function getGpuStatus() {
    if (hardware.gpuStatus === 'complete') {
      return '전체 확인'
    }

    if (hardware.gpuStatus === 'partial') {
      return '일부 확인'
    }

    return '확인되지 않음'
  }

  // 예시 계획 확인
  function handleConfirm() {
    if (!agreed) return

    setMessage(
      '예시 설치 계획을 확인했습니다. 실제 설치나 동의 API 요청은 진행되지 않았습니다.'
    )
  }

  // 예시 확인 취소
  function handleCancel() {
    setAgreed(false)
    setMessage('확인을 취소했습니다. 실행된 작업은 없습니다.')
  }

  return (
    <main className="container">
      <header className="header">
        <h1>Local LLM Compass</h1>
        <p>내 컴퓨터 환경에 맞는 로컬 LLM 실행 준비</p>
      </header>

      <div className="step">
        <span>STEP 02 · 설치 계획 확인</span>
        <h2>하드웨어 진단 및 설치 계획</h2>
        <p>
          입력한 하드웨어 정보와 예시 설치 계획을 확인해 주세요.
        </p>
      </div>

      {/* 1. 하드웨어 정보 */}
      <section className="card">
        <h3>1. 하드웨어 정보 확인</h3>

        <p className="description">
          앞 화면에서 입력하거나 예제 데이터로 선택한 정보입니다.
          실제 진단으로 검증된 결과는 아닙니다.
        </p>

        <div className="info-row">
          <span>CPU</span>
          <strong>{displayValue(hardware.cpu)}</strong>
        </div>

        <div className="info-row">
          <span>GPU</span>
          <strong>{displayValue(hardware.gpu)}</strong>
        </div>

        <div className="info-row">
          <span>RAM</span>
          <strong>
            {hardware.ram.trim()
              ? `${hardware.ram} GB`
              : '확인되지 않음'}
          </strong>
        </div>

        <div className="info-row">
          <span>GPU 확인 상태</span>
          <strong>{getGpuStatus()}</strong>
        </div>

        <div className="info-row">
          <span>메모리 구성</span>
          <strong>{getMemoryType()}</strong>
        </div>

        {hardware.memoryType === 'shared' && (
          <div className="info-row">
            <span>공유 메모리 pool</span>
            <strong>
              {hardware.sharedMemoryGb.trim()
                ? `${hardware.sharedMemoryGb} GB`
                : '확인되지 않음'}
            </strong>
          </div>
        )}

        <div className="info-row">
          <span>하드웨어 확인 환경</span>
          <strong>{getEnvironment()}</strong>
        </div>

        <div className="info-row">
          <span>디스크 여유 공간</span>
          <strong className="unknown">확인되지 않음</strong>
        </div>

        <p className="notice">
          확인되지 않은 정보는 지원 불가를 의미하지 않습니다.
          공유 메모리는 RAM과 GPU 메모리를 중복 합산하지 않습니다.
        </p>
      </section>

      {/* 2. 설치 계획 */}
      <section className="card">
        <h3>2. 설치 계획</h3>

        <p className="description">
          실제 설치 계획 API가 아직 연결되지 않았습니다.
          아래 내용은 화면 구성을 확인하기 위한 예시입니다.
        </p>

        <div className="info-row">
          <span>실행 방식</span>
          <strong>미정 (백엔드 연동 필요)</strong>
        </div>

        {/* 수정: 하드웨어 확인 환경과 설치 대상을 구분 */}
        <div className="info-row">
          <span>설치 계획의 실행 대상</span>
          <strong className="unknown">
            미정 (계획 응답 대기)
          </strong>
        </div>

        <div className="info-row">
          <span>추천 모델</span>
          <strong>미정</strong>
        </div>

        <div className="info-row">
          <span>모델 버전</span>
          <strong>미정</strong>
        </div>

        <div className="info-row">
          <span>설치 변경 사항</span>
          <strong>계획 생성 후 확인 가능</strong>
        </div>

        <div className="info-row">
          <span>설치 패키지 / 이미지</span>
          <strong>미정</strong>
        </div>

        <div className="info-row">
          <span>필요한 권한</span>
          <strong>확인 필요</strong>
        </div>

        <div className="info-row">
          <span>예상 다운로드 용량</span>
          <strong className="unknown">확인되지 않음</strong>
        </div>

        <div className="info-row">
          <span>필요 디스크 용량</span>
          <strong className="unknown">확인 필요</strong>
        </div>

        <div className="info-row">
          <span>설치 명령어</span>
          <strong>계획 확정 후 확인 필요</strong>
        </div>

        <div className="info-row">
          <span>계획 버전</span>
          <strong>미발급</strong>
        </div>

        <div className="info-row">
          <span>계획 식별값</span>
          <strong>미발급</strong>
        </div>

        <div className="info-row">
          <span>계획 유효기간</span>
          <strong>미발급</strong>
        </div>

        <p className="notice">
          실제 설치 전에는 변경 사항과 필요한 권한,
          위험 요소 및 복구 방법을 확인해야 합니다.
          현재는 설치 계획이 확정되지 않았습니다.
        </p>

        <p className="notice">
          하드웨어에서 확인한 host/guest 환경은
          실제 설치 대상이 아닙니다.
          설치 대상은 서버에서 계획이 확정된 뒤
          별도로 표시됩니다.
        </p>
      </section>

      {/* 3. 설치 위험 및 복구 안내 */}
      <section className="card">
        <h3>3. 설치 전 확인 사항</h3>

        <p className="description">
          실제 설치를 진행하기 전에 다음 내용을 확인해야 합니다.
        </p>

        <div className="info-row">
          <span>설치 위험 요소</span>
          <strong>계획 확정 후 안내</strong>
        </div>

        <div className="info-row">
          <span>기존 환경 변경 여부</span>
          <strong>확인 필요</strong>
        </div>

        <div className="info-row">
          <span>복구 방법</span>
          <strong>확인 필요</strong>
        </div>

        <p className="notice">
          현재는 실제 설치 계획이 없으므로 위험 요소와
          복구 방법을 확정할 수 없습니다.
          설치 명령이나 시스템 변경은 실행하지 않습니다.
        </p>
      </section>

      {/* 4. 예시 계획 확인 */}
      <section className="card">
        <h3>4. 예시 계획 확인</h3>

        <p className="description">
          아래 체크박스는 예시 화면을 확인했다는 의미입니다.
          실제 설치 실행에 대한 동의는 아닙니다.
        </p>

        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={agreed}
            onChange={(event) => {
              setAgreed(event.target.checked)
              setMessage('')
            }}
          />

          <span>
            현재 계획은 예시이며 실제 설치나
            시스템 변경이 진행되지 않는다는 내용을 확인했습니다.
          </span>
        </label>

        <div className="button-group">
          <button
            type="button"
            className="cancel-button"
            onClick={handleCancel}
          >
            취소
          </button>

          <button
            type="button"
            className="confirm-button"
            onClick={handleConfirm}
            disabled={!agreed}
          >
            확인 완료
          </button>
        </div>

        {message && (
          <p className="result-message" role="status">
            {message}
          </p>
        )}
      </section>

      <footer>
        FE-02 프로토타입 · Mock Data · 실제 설치 없음
      </footer>
    </main>
  )
}

export default HardwareConsentPage
