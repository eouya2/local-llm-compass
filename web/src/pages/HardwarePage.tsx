import { useState } from 'react'

type HardwareInfo = {
  cpu: string
  gpu: string
  ram: string
}

type Props = {
  hardware: HardwareInfo
  onChange: (hardware: HardwareInfo) => void
  onNext: () => void
}

function HardwarePage({ hardware, onChange, onNext }: Props) {
  const [method, setMethod] = useState<'auto' | 'manual' | null>(null)
  const [status, setStatus] = useState('')

  function updateHardware(field: keyof HardwareInfo, value: string) {
    onChange({
      ...hardware,
      [field]: value,
    })
  }

  function handleAuto() {
    setMethod('auto')
    setStatus('실제 자동 진단 API는 아직 연결되지 않았습니다.')
  }

  return (
    <main className="container">
      <header className="header">
        <h1>Local LLM Compass</h1>
        <p>내 컴퓨터에 맞는 로컬 LLM 찾기</p>
      </header>

      <div className="step">
        <span>STEP 01 · 하드웨어 입력</span>
        <h2>사용 중인 컴퓨터 정보를 알려주세요</h2>
        <p>자동 진단 또는 직접 입력 중 하나를 선택해 주세요.</p>
      </div>

      <section className="card">
        <h3>하드웨어 정보 입력 방식</h3>

        <div className="button-group">
          <button
            type="button"
            className="cancel-button"
            onClick={handleAuto}
          >
            자동 진단
          </button>

          <button
            type="button"
            className="confirm-button"
            onClick={() => {
              setMethod('manual')
              setStatus('')
            }}
          >
            직접 입력
          </button>
        </div>

        {method === 'auto' && (
          <p className="notice" role="status">{status}</p>
        )}
      </section>

      {method === 'manual' && (
        <section className="card">
          <h3>하드웨어 정보 입력</h3>

          <div className="form-field">
            <label htmlFor="cpu">CPU</label>
            <input
              id="cpu"
              type="text"
              placeholder="예: Apple M2"
              value={hardware.cpu}
              onChange={(e) => updateHardware('cpu', e.target.value)}
            />
          </div>

          <div className="form-field">
            <label htmlFor="gpu">GPU</label>
            <input
              id="gpu"
              type="text"
              placeholder="예: Apple GPU"
              value={hardware.gpu}
              onChange={(e) => updateHardware('gpu', e.target.value)}
            />
          </div>

          <div className="form-field">
            <label htmlFor="ram">RAM (GB)</label>
            <input
              id="ram"
              type="number"
              min="1"
              placeholder="예: 16"
              value={hardware.ram}
              onChange={(e) => updateHardware('ram', e.target.value)}
            />
          </div>

          <div className="button-group">
            <button
              type="button"
              className="confirm-button"
              onClick={onNext}
              disabled={
                !hardware.cpu.trim() ||
                !hardware.gpu.trim() ||
                !hardware.ram ||
                Number(hardware.ram) <= 0
              }
            >
              다음
            </button>
          </div>
        </section>
      )}
    </main>
  )
}

export default HardwarePage

