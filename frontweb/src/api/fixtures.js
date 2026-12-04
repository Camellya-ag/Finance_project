// 验收用例与展示用静态数据统一出口。
// 页面从本模块取“测试数据/展示元数据”，不直接 import src/data/mock.js 的业务数据，
// 也不引用 utils 里的业务判断函数。业务判断一律由后端（或 Mock 实现）返回。

// —— 验收用例数据集 ——
export { ALERT_GRADE_CASES } from '../utils/risk.js'
export { SQL_SAFETY_CASES } from '../utils/sql.js'
export {
  suitabilityCases, RISK_NAMES, checkSuitability,
  scoreToRisk, conservativeLevel, SUITABILITY_RULE_VERSION,
} from '../utils/suitability.js'

// —— 页面演示脚本 / 展示元数据 ——
export {
  demoScenarios, graphCompareCases, PROFILE_DIMENSIONS, calculateQuestionnaire,
  intentTestSet, amountBoundaryCases, CONFIRM_THRESHOLDS,
} from '../data/mock.js'

// —— 指令解析类用例辅助（仅用于页面上的“用例按钮”，不参与真实业务判断） ——
export {
  findCustomerByToken, findCustomerByPhoneSuffix, resolveCustomerFromText,
} from '../data/mock.js'
export {
  extractAmount, extractShares, formatMinor, exceedThreshold,
} from '../utils/amount.js'
