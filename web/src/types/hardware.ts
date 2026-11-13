export type GpuInventoryStatus = 'complete' | 'partial' | 'unknown'

export type HardwareInfo = {
  cpu: string
  gpu: string
  ram: string
  gpuStatus: GpuInventoryStatus

  
  memoryType: 'shared' | 'dedicated' | 'unknown'

  
  sharedMemoryGb: string

  
  environment: 'host' | 'guest' | 'unknown'
}
