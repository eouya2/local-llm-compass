import { useState } from 'react'
import HardwarePage from './pages/HardwarePage'
import HardwareConsentPage from './pages/HardwareConsentPage'
import './App.css'

type HardwareInfo = {
  cpu: string
  gpu: string
  ram: string
}

function App() {
  const [page, setPage] = useState(0)

  const [hardware, setHardware] = useState<HardwareInfo>({
    cpu: '',
    gpu: '',
    ram: '',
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
          <HardwareConsentPage />
        </>
      )}
    </>
  )
}

export default App
