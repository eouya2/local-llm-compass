import type { HardwareInfo } from '../types/hardware'


export const mockHardware: HardwareInfo = {
  cpu: 'Apple M2',
  gpu: 'Apple GPU',
  ram: '16',
  gpuStatus: 'complete',
  memoryType: 'shared',
  sharedMemoryGb: '16',
  environment: 'host',
}


export const mockPartialHardware: HardwareInfo = {
  cpu: 'Intel Core i7',
  gpu: 'NVIDIA GPU (세부 모델 미확인)',
  ram: '32',
  gpuStatus: 'partial',
  memoryType: 'dedicated',
  sharedMemoryGb: '',
  environment: 'guest',
}


export const mockUnknownHardware: HardwareInfo = {
  cpu: 'AMD Ryzen 5',
  gpu: '',
  ram: '16',
  gpuStatus: 'unknown',
  memoryType: 'unknown',
  sharedMemoryGb: '',
  environment: 'unknown',
}
