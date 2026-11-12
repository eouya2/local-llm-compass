import { useState } from 'react'
import type { ChangeEvent } from 'react'
import type { HardwareInfo, GpuInventoryStatus } from '../types/hardware'
import {
  mockHardware,
  mockPartialHardware,
  mockUnknownHardware,
} from '../data/mockHardware'

type Props = {
  hardware: HardwareInfo
  onChange: (hardware: HardwareInfo) => void
  onNext: () => void
}

type DiagnosisStatus =
  | 'idle'
  | 'loading'
  | 'success'
  | 'failure'
  | 'no_data'

function HardwarePage({ hardware, onChange, onNext }: Props) {
  const [method, setMethod] = useState<'auto' | 'manual' | null>(null)

  const [diagnosisStatus, setDiagnosisStatus] =
    useState<DiagnosisStatus>('idle')

 
  const [ramBadInput, setRamBadInput] = useState(false)
  const [sharedMemoryBadInput, setSharedMemoryBadInput] = useState(false)


  function updateHardware<K extends keyof HardwareInfo>(
    field: K,
    value: HardwareInfo[K]
  ) {
    onChange({
      ...hardware,
      [field]: value,
    })
  }

  
  function resetInputErrors() {
    setRamBadInput(false)
    setSharedMemoryBadInput(false)
  }

  
  function handleRamChange(event: ChangeEvent<HTMLInputElement>) {
    const input = event.currentTarget

    setRamBadInput(input.validity.badInput)
    updateHardware('ram', input.value)
  }

  
  function handleSharedMemoryChange(
    event: ChangeEvent<HTMLInputElement>
  ) {
    const input = event.currentTarget

    setSharedMemoryBadInput(input.validity.badInput)
    updateHardware('sharedMemoryGb', input.value)
  }

  
  function selectMock(data: HardwareInfo) {
    resetInputErrors()
    onChange({ ...data })
    setDiagnosisStatus('success')
  }


  function handleManual() {
    resetInputErrors()
    setMethod('manual')
    setDiagnosisStatus('idle')
  }

 
  function handleAuto() {
    resetInputErrors()
    setMethod('auto')
    setDiagnosisStatus('idle')
  }

  
  function showDiagnosisStatus(status: 'failure' | 'no_data') {
    resetInputErrors()

    
    onChange({
      cpu: '',
      gpu: '',
      ram: '',
      gpuStatus: 'unknown',
      memoryType: 'unknown',
      sharedMemoryGb: '',
      environment: 'unknown',
    })

    setDiagnosisStatus(status)
  }

 
  function isValidPositiveNumber(value: string) {
    if (value.trim() === '') {
      return true
    }

    const number = Number(value)

    return Number.isFinite(number) && number > 0
  }

  
  const isValidRam =
    !ramBadInput && isValidPositiveNumber(hardware.ram)

  
  const isValidSharedMemory =
    hardware.memoryType !== 'shared' ||
    (!sharedMemoryBadInput &&
      isValidPositiveNumber(hardware.sharedMemoryGb))

  
  const canGoNext = isValidRam && isValidSharedMemory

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

      {/* 입력 방식 선택 */}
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
            onClick={handleManual}
          >
            직접 입력
          </button>
        </div>
      </section>

      {/* 자동 진단 테스트 */}
      {method === 'auto' && (
        <section className="card">
          <h3>자동 진단 상태 테스트</h3>

          <p className="notice">
            실제 하드웨어 진단 API는 아직 연결되지 않았습니다.
            아래 버튼으로 예제 상황을 확인할 수 있습니다.
          </p>

          <div className="button-group">
            <button
              type="button"
              className="cancel-button"
              onClick={() => {
                resetInputErrors()
                setDiagnosisStatus('loading')
              }}
            >
              진단 중
            </button>

            <button
              type="button"
              className="cancel-button"
              onClick={() => selectMock(mockHardware)}
            >
              성공
            </button>

            <button
              type="button"
              className="cancel-button"
              onClick={() => showDiagnosisStatus('failure')}
            >
              실패
            </button>

            <button
              type="button"
              className="cancel-button"
              onClick={() => showDiagnosisStatus('no_data')}
            >
              정보 없음
            </button>
          </div>

          {/* 진단 중 */}
          {diagnosisStatus === 'loading' && (
            <div className="notice" role="status">
              <strong>하드웨어 정보를 확인하고 있습니다.</strong>

              <p>
                현재는 진단 중 화면을 보여주는 테스트입니다.
                실제 하드웨어를 검사하지 않습니다.
              </p>
            </div>
          )}

          {/* 진단 실패 */}
          {diagnosisStatus === 'failure' && (
            <div className="notice" role="alert">
              <strong>하드웨어 진단에 실패했습니다.</strong>

              <p>
                진단 도구 연결 실패 등의 상황을 가정한 예제입니다.
                하드웨어 정보를 확인하지 못해도 다음 단계로
                진행할 수 있습니다.
              </p>

              <button
                type="button"
                className="cancel-button"
                onClick={handleManual}
              >
                직접 입력하기
              </button>
            </div>
          )}

          {/* 정보 없음 */}
          {diagnosisStatus === 'no_data' && (
            <div className="notice" role="status">
              <strong>확인된 하드웨어 정보가 없습니다.</strong>

              <p>
                정보가 없다는 것은 하드웨어가 지원되지 않는다는
                뜻이 아닙니다. 미확인 상태로 다음 단계에
                진행할 수 있습니다.
              </p>

              <button
                type="button"
                className="cancel-button"
                onClick={handleManual}
              >
                직접 입력하기
              </button>
            </div>
          )}

          {/* 진단 성공 */}
          {diagnosisStatus === 'success' && (
            <div className="notice" role="status">
              <h3>예제 진단 결과</h3>

              <p>
                CPU: {hardware.cpu || '확인되지 않음'}
              </p>

              <p>
                GPU: {hardware.gpu || '확인되지 않음'}
              </p>

              <p>
                RAM:{' '}
                {hardware.ram
                  ? `${hardware.ram} GB`
                  : '확인되지 않음'}
              </p>

              <p>GPU 확인 상태: {hardware.gpuStatus}</p>
              <p>메모리 구성: {hardware.memoryType}</p>

              {hardware.memoryType === 'shared' && (
                <p>
                  공유 메모리:{' '}
                  {hardware.sharedMemoryGb
                    ? `${hardware.sharedMemoryGb} GB`
                    : '확인되지 않음'}
                </p>
              )}

              <p>
                하드웨어 확인 환경: {hardware.environment}
              </p>

              <p>
                이 결과는 화면 테스트용 가상 데이터입니다.
              </p>
            </div>
          )}

          {/* 추가 Mock Data */}
          <h3 className="section-heading">추가 예제 데이터</h3>

          <div className="button-group">
            <button
              type="button"
              className="cancel-button"
              onClick={() => selectMock(mockPartialHardware)}
            >
              GPU 일부 확인
            </button>

            <button
              type="button"
              className="cancel-button"
              onClick={() => selectMock(mockUnknownHardware)}
            >
              GPU 정보 미확인
            </button>
          </div>

          {/* 진단 완료, 실패, 정보 없음 상태에서 다음 이동 허용 */}
          {(diagnosisStatus === 'success' ||
            diagnosisStatus === 'failure' ||
            diagnosisStatus === 'no_data') && (
            <div className="button-group">
              <button
                type="button"
                className="confirm-button"
                disabled={!canGoNext}
                onClick={onNext}
              >
                다음
              </button>
            </div>
          )}
        </section>
      )}

      {/* 직접 입력 */}
      {method === 'manual' && (
        <section className="card">
          <h3>하드웨어 정보 입력</h3>

          <p className="notice">
            확인하지 못한 정보는 비워 두어도 됩니다.
            미확인 정보는 지원되지 않는다는 뜻이 아닙니다.
          </p>

          {/* CPU */}
          <div className="form-field">
            <label htmlFor="cpu">CPU</label>

            <input
              id="cpu"
              type="text"
              placeholder="예: Apple M2 (미확인 시 빈칸)"
              value={hardware.cpu}
              onChange={(event) =>
                updateHardware('cpu', event.target.value)
              }
            />
          </div>

          {/* GPU */}
          <div className="form-field">
            <label htmlFor="gpu">GPU</label>

            <input
              id="gpu"
              type="text"
              placeholder="예: Apple GPU"
              value={hardware.gpu}
              onChange={(event) =>
                updateHardware('gpu', event.target.value)
              }
            />
          </div>

          {/* RAM */}
          <div className="form-field">
            <label htmlFor="ram">RAM (GB)</label>

            <input
              id="ram"
              type="number"
              min="0"
              step="any"
              placeholder="예: 16 (미확인 시 빈칸)"
              value={hardware.ram}
              onInput={(event) => {
                // onChange가 감지하지 못하는 잘못된 입력도 확인
                setRamBadInput(
                  event.currentTarget.validity.badInput
                )
              }}
              onChange={handleRamChange}
              aria-invalid={!isValidRam}
              aria-describedby={
                !isValidRam ? 'ram-error' : 'ram-help'
              }
            />

            {!isValidRam && (
              <p
                id="ram-error"
                className="field-help"
                role="alert"
              >
                RAM은 0보다 큰 숫자로 입력하거나
                빈칸으로 두세요. 잘못된 숫자는 사용할 수 없습니다.
              </p>
            )}

            <p id="ram-help" className="field-help">
              RAM을 모르면 빈칸으로 두세요.
              입력하는 경우 0보다 큰 값을 입력해야 합니다.
            </p>
          </div>

          {/* GPU 상태 */}
          <div className="form-field">
            <label htmlFor="gpuStatus">GPU 정보 확인 상태</label>

            <select
              id="gpuStatus"
              value={hardware.gpuStatus}
              onChange={(event) =>
                updateHardware(
                  'gpuStatus',
                  event.target.value as GpuInventoryStatus
                )
              }
            >
              <option value="complete">
                complete - 전체 확인
              </option>
              <option value="partial">
                partial - 일부 확인
              </option>
              <option value="unknown">
                unknown - 확인되지 않음
              </option>
            </select>
          </div>

          <div className="notice">
            <strong>GPU 상태: </strong>

            {hardware.gpuStatus === 'complete' && '전체 확인'}
            {hardware.gpuStatus === 'partial' && '일부 확인'}
            {hardware.gpuStatus === 'unknown' && '확인되지 않음'}

            <p>
              unknown은 GPU가 없거나 지원되지 않는다는 뜻이
              아닙니다.
            </p>
          </div>

          {/* 메모리 정보 */}
          <h3 className="section-heading">메모리 정보</h3>

          <div className="form-field">
            <label htmlFor="memoryType">메모리 구성</label>

            <select
              id="memoryType"
              value={hardware.memoryType}
              onChange={(event) => {
                const memoryType =
                  event.target.value as HardwareInfo['memoryType']

                updateHardware('memoryType', memoryType)

                if (memoryType !== 'shared') {
                  setSharedMemoryBadInput(false)
                }
              }}
            >
              <option value="unknown">확인되지 않음</option>
              <option value="shared">CPU·GPU 공유 메모리</option>
              <option value="dedicated">별도 GPU 메모리</option>
            </select>
          </div>

          {/* 공유 메모리 */}
          {hardware.memoryType === 'shared' && (
            <div className="form-field">
              <label htmlFor="sharedMemory">
                공유 메모리 pool 크기 (GB)
              </label>

              <input
                id="sharedMemory"
                type="number"
                min="0"
                step="any"
                placeholder="예: 16"
                value={hardware.sharedMemoryGb}
                onInput={(event) => {
                  
                  setSharedMemoryBadInput(
                    event.currentTarget.validity.badInput
                  )
                }}
                onChange={handleSharedMemoryChange}
                aria-invalid={!isValidSharedMemory}
                aria-describedby={
                  !isValidSharedMemory
                    ? 'shared-memory-error'
                    : 'shared-memory-help'
                }
              />

              {!isValidSharedMemory && (
                <p
                  id="shared-memory-error"
                  className="field-help"
                  role="alert"
                >
                  공유 메모리는 0보다 큰 숫자로 입력하거나
                  빈칸으로 두세요. 잘못된 숫자는 사용할 수 없습니다.
                </p>
              )}

              <p
                id="shared-memory-help"
                className="field-help"
              >
                CPU와 GPU가 공유하는 메모리입니다.
                RAM과 GPU 메모리를 중복 합산하지 않습니다.
                확인하지 못했다면 빈칸으로 두세요.
              </p>
            </div>
          )}

          {/* 실행 환경 */}
          <h3 className="section-heading">실행 환경 정보</h3>

          <div className="form-field">
            <label htmlFor="environment">
              하드웨어 정보 확인 환경
            </label>

            <select
              id="environment"
              value={hardware.environment}
              onChange={(event) =>
                updateHardware(
                  'environment',
                  event.target.value as HardwareInfo['environment']
                )
              }
            >
              <option value="unknown">확인되지 않음</option>
              <option value="host">host - 실제 컴퓨터</option>
              <option value="guest">guest - 가상 실행 환경</option>
            </select>
          </div>

          <p className="notice">
            host는 실제 컴퓨터 환경이고,
            guest는 가상머신이나 컨테이너 내부에서 확인한 환경입니다.
            이 값이 실제 설치 대상을 결정하지는 않습니다.
          </p>

          <div className="button-group">
            <button
              type="button"
              className="confirm-button"
              onClick={onNext}
              disabled={!canGoNext}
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
