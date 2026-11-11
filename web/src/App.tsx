import { useState } from 'react'
import './App.css'

function App() {
  const [agreed, setAgreed] = useState(false)
  const [message, setMessage] = useState('')


  const hardware = {
    cpu: 'Apple Silicon (예시)',
    gpu: 'Apple GPU (예시)',
    memory: '16GB (예시)',
    disk: '확인되지 않음',
  }

  function handleConfirm() {
    if (!agreed) {
      setMessage('설치 계획에 먼저 동의해 주세요.')
      return
    }

    
    setMessage('동의가 확인되었습니다. 실제 설치는 진행되지 않습니다.')
  }

  function handleCancel() {
    setAgreed(false)
    setMessage('설치 계획을 취소했습니다. 실행된 작업은 없습니다.')
  }

  return (
    <main className="container">
      <header className="header">
        <h1>Local LLM Compass</h1>
        <p>내 컴퓨터 환경에 맞는 로컬 LLM 실행 준비</p>
      </header>

      <div className="step">
        <span>STEP 02</span>
        <h2>하드웨어 진단 및 설치 계획</h2>
        <p>
          확인된 하드웨어 정보와 설치 계획을 살펴본 후
          진행 여부를 선택해 주세요.
        </p>
      </div>

      <section className="card">
        <h3>1. 하드웨어 진단 결과</h3>
        <p className="description">
          아래 정보는 화면 테스트를 위한 예시입니다.
        </p>

        <div className="info-row">
          <span>CPU</span>
          <strong>{hardware.cpu}</strong>
        </div>

        <div className="info-row">
          <span>GPU</span>
          <strong>{hardware.gpu}</strong>
        </div>

        <div className="info-row">
          <span>메모리</span>
          <strong>{hardware.memory}</strong>
        </div>

        <div className="info-row">
          <span>디스크 여유 공간</span>
          <strong className="unknown">{hardware.disk}</strong>
        </div>

        <p className="notice">
          확인되지 않은 정보는 지원 불가를 의미하지 않습니다.
          실제 설치 가능 여부는 추가 확인이 필요합니다.
        </p>
      </section>

      <section className="card">
        <h3>2. 설치 계획</h3>
        <p className="description">
          아래 내용은 예시 계획이며 실제 설치 명령이 아닙니다.
        </p>

        <div className="info-row">
          <span>실행 환경</span>
          <strong>MLX (예시)</strong>
        </div>

        <div className="info-row">
          <span>모델</span>
          <strong>미정</strong>
        </div>

        <div className="info-row">
          <span>모델 버전</span>
          <strong>미정</strong>
        </div>

        <div className="info-row">
          <span>필요 디스크 용량</span>
          <strong className="unknown">확인 필요</strong>
        </div>

        <div className="info-row">
          <span>설치 명령어</span>
          <strong>계획 확정 후 제공</strong>
        </div>

        <p className="notice">
          설치 과정에서 파일 다운로드와 저장 공간 사용이
          발생할 수 있습니다. 정확한 설치 계획과 변경 사항,
          취소 및 복구 방법은 실제 실행 전에 안내해야 합니다.
        </p>
      </section>

      <section className="card">
        <h3>3. 설치 계획 동의</h3>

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
            위 설치 계획을 확인했으며,
            실행 전에 별도 확인이 필요함을 이해했습니다.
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
            동의 확인
          </button>
        </div>

        {message && (
          <p className="result-message" role="status">
            {message}
          </p>
        )}
      </section>

      <footer>
        FE-02 화면 프로토타입 · Mock Data 사용 · 실제 설치 기능 없음
      </footer>
    </main>
  )
}

export default App
