// Markdown 安全渲染（OQ-42 ②）：markdown-it 关闭原始 HTML，渲染后过 DOMPurify，
// 全项目只有经 renderMarkdown() 的输出允许进 v-html。
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'

const md = new MarkdownIt({
  html: false, // 原始 HTML 一律按文本转义，不进入输出
  linkify: true,
  breaks: true,
})

// 外链统一在新窗口打开并带 noopener noreferrer（OQ-42 ②）
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  tokens[idx].attrSet('target', '_blank')
  tokens[idx].attrSet('rel', 'noopener noreferrer')
  return self.renderToken(tokens, idx, options)
}

// 代码块带语言标签和复制按钮；复制由组件里的 click 事件代理完成（v-html 内容不进 Vue 事件系统）
md.renderer.rules.fence = (tokens, idx) => {
  const token = tokens[idx]
  const lang = (token.info || '').trim().split(/\s+/)[0] || ''
  const code = md.utils.escapeHtml(token.content)
  return `<div class="md-codeblock"><div class="md-codeblock-head"><span class="md-codeblock-lang">${md.utils.escapeHtml(lang) || 'code'}</span><button type="button" class="md-copy-btn" data-md-copy>复制</button></div><pre><code class="language-${md.utils.escapeHtml(lang)}">${code}</code></pre></div>`
}

// 表格包一层 div，过宽时横向滚动（OQ-42 表格美化）
md.renderer.rules.table_open = () => '<div class="md-table-wrap"><table>'
md.renderer.rules.table_close = () => '</table></div>'

// 数字右对齐：tbody 里某列每一行都是纯数值（含千分位、小数、百分号、货币符号）时，
// 该列 td/th 加 md-num 类，由 CSS 右对齐。金额按字符串原样展示，这里只判断形状不改内容。
const NUMERIC_CELL = /^[-+]?[¥$€]?[\d,]*\.?\d+%?$/
md.core.ruler.push('numeric_table_cols', (state) => {
  const tokens = state.tokens
  for (let i = 0; i < tokens.length; i++) {
    if (tokens[i].type !== 'table_open') continue
    const rows = []
    let j = i + 1
    while (j < tokens.length && tokens[j].type !== 'table_close') {
      if (tokens[j].type === 'tr_open') {
        const cells = []
        j += 1
        while (j < tokens.length && tokens[j].type !== 'tr_close') {
          if (tokens[j].type === 'td_open' || tokens[j].type === 'th_open') {
            const openTok = tokens[j]
            const inlineTok = tokens[j + 1]?.type === 'inline' ? tokens[j + 1] : null
            cells.push({ openTok, text: (inlineTok?.content || '').trim() })
          }
          j += 1
        }
        rows.push({ cells, isHead: cells.some((c) => c.openTok.type === 'th_open') })
      }
      j += 1
    }
    const bodyRows = rows.filter((r) => !r.isHead && r.cells.length)
    if (!bodyRows.length) continue
    const colCount = Math.max(...bodyRows.map((r) => r.cells.length))
    for (let c = 0; c < colCount; c++) {
      const numeric = bodyRows.every((r) => {
        const text = r.cells[c]?.text
        return text && NUMERIC_CELL.test(text)
      })
      if (!numeric) continue
      for (const r of rows) {
        const cell = r.cells[c]
        if (cell) cell.openTok.attrJoin('class', 'md-num')
      }
    }
  }
})

// DOMPurify 口径：允许 data-md-copy 这类 data-* 属性（复制按钮用），不允许事件属性与 javascript: 链接。
// target 不在默认白名单里，外链新窗口需要显式放行（OQ-42 ②）。
const PURIFY_CONFIG = {
  USE_PROFILES: { html: true },
  ALLOW_DATA_ATTR: true,
  ADD_ATTR: ['target'],
}

export function renderMarkdown(text) {
  const input = text == null ? '' : String(text)
  return DOMPurify.sanitize(md.render(input), PURIFY_CONFIG)
}

// 事件代理：复制按钮是 v-html 里的原生按钮，需要宿主组件在容器上监听 click 后调用
export function isMarkdownCopyTarget(target) {
  return Boolean(target?.closest?.('[data-md-copy]'))
}
export function markdownCopyText(target) {
  const wrap = target?.closest?.('.md-codeblock')
  return wrap?.querySelector('pre code')?.textContent ?? ''
}
