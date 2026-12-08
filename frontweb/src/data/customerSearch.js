// 远程搜索协调器：候选与加载状态只跟随"当前最新一次查询"。
// 竞态场景：连续输入触发多次并发查询，响应按网络时序乱序返回——
// 旧查询晚返回时不得覆盖新查询的候选，也不得把 loading 提前复位。
// 最新性按"发起顺序"判定（seq 单调递增），与完成顺序无关；
// loading 用计数法收尾：每次发起的查询完成都会扣减，避免失败/乱序响应把状态卡死。
// 纯逻辑无 Vue 依赖，便于 node:test 注入可控延时的 fetcher 做乱序复现。

export function createSearchCoordinator({ fetcher, onCommit, onState }) {
  let seq = 0
  let pending = 0
  let fetching = false

  function emitState() {
    const loading = pending > 0 || fetching
    if (onState) onState(loading)
  }

  async function run(keyword, mySeq) {
    let rows = null
    try {
      rows = await fetcher(keyword)
    } catch {
      rows = null // 网络异常与 null 返回同等对待：不提交、不污染候选
    }
    pending -= 1
    if (mySeq === seq) {
      fetching = false
      // 只有最新一次查询的结果允许提交；null（接口不可用/失败）不提交
      if (rows !== null && rows !== undefined && onCommit) onCommit(keyword, rows)
    }
    emitState()
  }

  return {
    // 发起一次查询；若已有在途查询，旧查询结果将被丢弃（哪怕它晚返回）
    search(keyword) {
      seq += 1
      pending += 1
      fetching = true
      emitState()
      run(keyword, seq)
    },
    loading() {
      return pending > 0 || fetching
    },
    // 当前最新查询关键词序号（调试用）
    currentSeq() {
      return seq
    },
  }
}
