import { useState } from 'react'
import HardwarePage from './pages/HardwarePage'
import HardwareConsentPage from './pages/HardwareConsentPage'
import type { HardwareInfo } from './types/hardware'
import './App.css'

function App() {
  const [page, setPage] = useState(0)

  const [hardware, setHardware] = useState<HardwareInfo>({
    cpu: '',
    gpu: '',
    ram: '',
    gpuStatus: 'unknown',
    memoryType: 'unknown',
    sharedMemoryGb: '',
    environment: 'unknown',
  })

  return (
    <>
      {page === 0 && (
        <HardwarePage
          hardware={hardware}
          onChange={setHardware}
          onNext={() => setPage(1)}
        />
      )}

      {page === 1 && (
        <>
          <div className="back-area">
            <button
              type="button"
              className="cancel-button"
              onClick={() => setPage(0)}
            >
              ← 이전
            </button>
          </div>

          <HardwareConsentPage hardware={hardware} />
        </>
      )}
    </>
  )
}

export default App
