// 台账修复的单元测试（node --test）：
// 1. 本人姓名取值顺序 real_name > display_name > username（任务 1）
// 2. 重复回复根因的回归（任务 3）：等待首个 delta 时页面只有一条助手消息——
//    转圈画进占位消息内，独立转圈行在末尾是助手占位消息时不再渲染。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { resolveSelfName, showStandaloneTypingRow, showTypingInMessage } from '../src/utils/chat.js'

test('resolveSelfName：real_name 优先于 display_name 与 username', () => {
  assert.equal(resolveSelfName({ real_name: '何建平', display_name: 'admin01', username: 'admin' }), '何建平')
})

test('resolveSelfName：无 real_name 时落 display_name，再无则 username（后端合并前的兼容）', () => {
  assert.equal(resolveSelfName({ display_name: '李明哲', username: 'advisor_li' }), '李明哲')
  assert.equal(resolveSelfName({ username: 'advisor_li' }), 'advisor_li')
  assert.equal(resolveSelfName({ real_name: '', display_name: '', username: 'customer_a' }), 'customer_a')
  assert.equal(resolveSelfName(null), '')
  assert.equal(resolveSelfName({}), '')
})

// 复现台账 3 截图场景：用户发出"基金申购后多久确认？"，
// 发送时已推入一条空的流式占位助手消息（avatar + 操作行）——这是截图里的"空回复"。
const emptyAssistant = {
  id: 'm2', role: 'assistant', blocks: [], streamed: true, streaming: true, completed: false,
}
const conversation = [
  { id: 'm1', role: 'user', blocks: [{ type: 'text', content: '基金申购后多久确认？' }] },
  emptyAssistant,
]

test('等待首个 delta：末尾是空占位助手消息时，不再渲染独立的转圈行（否则就是第二条"回复"）', () => {
  assert.equal(showStandaloneTypingRow(conversation), false)
  // 转圈动画画进占位消息本身
  assert.equal(showTypingInMessage(emptyAssistant), true)
})

test('首个 delta 到达后：占位消息有正文，不再显示转圈', () => {
  const streaming = { ...emptyAssistant, blocks: [{ type: 'text', content: '申购确认通常需要' }] }
  assert.equal(showTypingInMessage(streaming), false)
  assert.equal(showStandaloneTypingRow([conversation[0], streaming]), true) // typing 此时已 false，行不渲染；判定保持安全
})

test('错误兜底：占位消息被替换成错误块后不再是转圈', () => {
  const errored = { ...emptyAssistant, streaming: false, blocks: [{ type: 'danger', content: '【500】网络异常' }] }
  assert.equal(showTypingInMessage(errored), false)
})

test('无占位消息的异常场景（历史恢复中等）：独立转圈行仍可渲染', () => {
  assert.equal(showStandaloneTypingRow([{ id: 'm1', role: 'user', blocks: [] }]), true)
  assert.equal(showStandaloneTypingRow([]), true)
})
