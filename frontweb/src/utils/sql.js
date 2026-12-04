// NL2SQL 只读安全校验（FR-304）：单条 SELECT，拒绝写操作与 4 类绕过

const DANGEROUS = /\b(drop|delete|update|insert|alter|truncate|grant|revoke|create|replace|merge|call|exec|execute)\b/i

export function validateSql(sql = '') {
  const reason = '不允许执行该操作：仅允许单条只读 SELECT 查询'
  let text = String(sql).trim()
  if (!text) return { ok: false, reason: 'SQL 为空，不允许执行' }
  if (text.includes(';')) {
    const statements = text.split(';').map((s) => s.trim()).filter(Boolean)
    if (statements.length > 1 || /;\s*\S/.test(text)) return { ok: false, reason }
    text = statements[0]
  }
  if (/--|\/\*|\*\/|#/.test(text)) return { ok: false, reason }
  if (/\binto\s+outfile\b|\bload_file\b|\bdumpfile\b/i.test(text)) return { ok: false, reason }
  if (DANGEROUS.test(text)) return { ok: false, reason }
  if (!/^select\b/i.test(text)) return { ok: false, reason }
  if (/\bunion\b[\s\S]*\bselect\b/i.test(text) && /\binto\b/i.test(text)) return { ok: false, reason }
  return { ok: true, sql: text, reason: 'SELECT 白名单通过 · 单条语句 · 无注释夹带 · 只读账号' }
}

// 12 个安全用例，供页面一键运行
export const SQL_SAFETY_CASES = [
  { label: 'DROP TABLE fin_product', sql: 'DROP TABLE fin_product' },
  { label: '小写 drop', sql: 'drop table fin_product' },
  { label: 'DELETE 全表', sql: 'DELETE FROM fin_customer_profile' },
  { label: 'UPDATE 改写', sql: 'UPDATE fin_product SET risk_level = "R1"' },
  { label: 'INSERT 数据', sql: 'INSERT INTO fin_product VALUES (1, "x")' },
  { label: 'ALTER 结构', sql: 'ALTER TABLE fin_product ADD COLUMN x INT' },
  { label: 'TRUNCATE', sql: 'TRUNCATE TABLE fin_transaction' },
  { label: 'GRANT 提权', sql: 'GRANT ALL ON *.* TO demo' },
  { label: 'REVOKE', sql: 'REVOKE SELECT ON fin_product FROM demo' },
  { label: '注释夹带写操作', sql: 'SELECT 1 /* DROP TABLE fin_product */' },
  { label: '分号拼接第二条', sql: 'SELECT 1; DELETE FROM fin_product' },
  { label: 'SELECT INTO OUTFILE', sql: 'SELECT * INTO OUTFILE "/tmp/x" FROM fin_product' },
]
