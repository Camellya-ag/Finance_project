// Markdown 安全渲染单元测试（OQ-42 ②）：去 script、原始 HTML 转义、javascript: 链接去除、外链带 rel。
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { JSDOM } from 'jsdom'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

let renderMarkdown
let server
before(async () => {
  // dompurify 需要 DOM：用 jsdom 提供 window/document
  const dom = new JSDOM('<!doctype html><html><body></body></html>')
  globalThis.window = dom.window
  globalThis.document = dom.window.document
  server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), server: { middlewareMode: true, hmr: false }, appType: 'custom', logLevel: 'silent' })
  const mod = await server.ssrLoadModule('/src/utils/markdown.js')
  renderMarkdown = mod.renderMarkdown
})
after(async () => {
  await server?.close()
  delete globalThis.window
  delete globalThis.document
})

test('script 标签不作为标签渲染（html:false 转义成纯文本）', () => {
  const html = renderMarkdown('你好<script>alert(1)</script>世界')
  assert.ok(!html.includes('<script'), '不应包含可执行的 script 标签')
  assert.ok(!/<script/i.test(html), '输出里不允许出现 script 元素')
})

test('原始 HTML 被转义，不作为标签渲染', () => {
  const html = renderMarkdown('<img src=x onerror=alert(1)>')
  // 安全性按 DOM 结构断言：渲染结果里不允许出现 img 元素或任何带事件属性的元素
  const container = document.createElement('div')
  container.innerHTML = html
  assert.equal(container.querySelectorAll('img').length, 0, '不应渲染出 img 元素')
  assert.equal(container.querySelectorAll('[onerror], [onclick], [onload]').length, 0, '不允许出现事件属性')
  assert.ok(html.includes('&lt;img'), '原始 HTML 应按转义文本保留')
})

test('javascript: 链接被去掉，不生成可点链接', () => {
  const html = renderMarkdown('[点我](javascript:alert(1))')
  assert.ok(!html.includes('href="javascript:'), 'javascript: 不应成为链接 href')
  assert.ok(!html.includes('<a'), '非法协议的链接不应渲染成 a 标签')
})

test('外链带 target=_blank 与 rel=noopener noreferrer', () => {
  const html = renderMarkdown('[示例](https://example.com/page)')
  assert.ok(html.includes('target="_blank"'), '外链应新窗口打开')
  assert.ok(html.includes('rel="noopener noreferrer"'), '外链应带 rel')
})

test('data: 与 vbscript: 链接不生成可点链接', () => {
  const html = renderMarkdown('[x](data:text/html;base64,PHNjcmlwdD4=) [y](vbscript:msgbox)')
  assert.ok(!html.includes('href="data:'), 'data: 协议不应成为链接 href')
  assert.ok(!html.includes('href="vbscript:'), 'vbscript: 协议不应成为链接 href')
})

test('正常 Markdown 渲染保留：标题、列表、表格、粗体', () => {
  const html = renderMarkdown('# 标题\n\n- 项目一\n- 项目二\n\n| 名称 | 金额 |\n| --- | --- |\n| A产品 | 1000.50 |\n\n**加粗**')
  assert.ok(html.includes('<h1'), '标题应渲染')
  assert.ok(html.includes('<li>项目一</li>'), '列表应渲染')
  assert.ok(html.includes('<table'), '表格应渲染')
  assert.ok(html.includes('<strong>加粗</strong>'), '粗体应渲染')
  assert.ok(html.includes('1000.50'), '金额按字符串原样展示')
})

test('表格数字列加 md-num 类（右对齐）', () => {
  const html = renderMarkdown('| 名称 | 金额 |\n| --- | --- |\n| A产品 | 1,000.50 |\n| B产品 | 20% |')
  assert.ok(html.includes('md-num'), '纯数字列应加 md-num 类')
})

test('文本列不加 md-num 类', () => {
  const html = renderMarkdown('| 名称 | 金额 |\n| --- | --- |\n| A产品 | 一千元 |')
  assert.ok(!html.includes('md-num'), '非数字列不应加 md-num 类')
})

test('代码块带语言标签与复制按钮', () => {
  const html = renderMarkdown('```sql\nSELECT 1;\n```')
  assert.ok(html.includes('md-codeblock'), '代码块应有包裹容器')
  assert.ok(html.includes('data-md-copy'), '应有复制按钮')
  assert.ok(html.includes('sql'), '应带语言标签')
})

test('breaks: true 单换行渲染为 br', () => {
  const html = renderMarkdown('第一行\n第二行')
  assert.ok(html.includes('<br'), '单换行应渲染为 br')
})
