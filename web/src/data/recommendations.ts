import ready from './rec07/ready.json'
import lora from './rec07/lora.json'
import qlora from './rec07/qlora.json'
import unknown from './rec07/unknown.json'
import overBudget from './rec07/over-budget.json'
import invalid from './rec07/invalid.json'
import type { RecommendationResponse } from '../types/recommendation'
// Exact upstream fixtures. No hardware input is used to manufacture a recommendation.
export const fixtures = { ready, lora, qlora, unknown, 'over-budget': overBudget, invalid }
export type Scenario = keyof typeof fixtures
export function responseFor(scenario: Scenario) {
  return fixtures[scenario].response as RecommendationResponse
}
