// 对话工作台的纯逻辑辅助：抽出成独立模块便于单元测试（node --test）

// 本人姓名取值顺序（API 1.5 / 台账 1）：real_name > display_name > username。
// real_name 由后端在登录响应的 user 里下发，未合并前自动落到 display_name。
export function resolveSelfName(raw) {
  return raw?.real_name || raw?.display_name || raw?.username || ''
}

// 等待首个流式 delta 时是否再画一条独立的"转圈"行（台账 3 的根因修复）：
// 发送时已推入一条空的流式占位助手消息，打字动画直接画在这条消息里，
// 任何时候页面上同一轮回答只有一条助手消息，不能再出现第二条带独立头像的行。
export function showStandaloneTypingRow(messages) {
  if (!Array.isArray(messages) || !messages.length) return true
  const last = messages[messages.length - 1]
  // 末尾是空占位（或尚未收到正文的）助手消息时，动画已在该消息里，无需独立行
  if (last.role === 'assistant') {
    const hasText = (last.blocks || []).some((b) => b?.type === 'text' && b.content)
    return hasText || (!last.streaming && last.completed)
  }
  return true
}

// 单条助手消息是否显示"转圈"动画：还没有任何正文与结构化块时
export function showTypingInMessage(msg) {
  if (!msg || msg.role !== 'assistant') return false
  const blocks = msg.blocks || []
  const hasContent = blocks.some((b) => b?.type === 'text' && b.content) || blocks.some((b) => b && b.type !== 'text')
  return !hasContent
}
