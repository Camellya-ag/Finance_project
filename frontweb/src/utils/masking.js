// 脱敏规则（FR-006 / OQ-16）
// 身份证、手机号：保留前 3 后 4；姓名：只留姓；银行卡：只留后 4。
// 客户看本人数据不掩码金额；员工视图默认掩码证件、手机号、银行卡。

export const TAG_SOURCE_CONFIDENCE = {
  风评问卷: 0.9,
  AI对话提取: 0.6,
  用户自述: 0.4,
  默认: 0.2,
}

export function maskName(name = '') {
  if (!name) return ''
  return `${name.charAt(0)}**`
}

export function maskPhone(phone = '') {
  if (!phone) return ''
  return phone.length <= 7 ? phone : `${phone.slice(0, 3)}****${phone.slice(-4)}`
}

export function maskIdCard(id = '') {
  if (!id) return ''
  return id.length <= 7 ? id : `${id.slice(0, 3)}********${id.slice(-4)}`
}

export function maskBankCard(card = '') {
  if (!card) return ''
  return `****${card.slice(-4)}`
}

export function maskText(text = '') {
  return String(text)
    .replace(/\b1[3-9]\d{9}\b/g, (m) => maskPhone(m))
    .replace(/\b\d{17}[\dXx]\b/g, (m) => maskIdCard(m))
    .replace(/\b\d{16,19}\b/g, (m) => maskBankCard(m))
}

export function visibleCustomer(customer, { isStaff, fullView = false, ownCustomer = false } = {}) {
  if (!customer) return null
  if (!isStaff || ownCustomer) {
    // 客户看本人：姓名只留姓是展示约定；金额不掩码
    return {
      ...customer,
      displayName: maskName(customer.name),
      phone: maskPhone(customer.phoneRaw || customer.phone),
      idCard: maskIdCard(customer.idCardRaw || customer.idCard),
      bankCard: maskBankCard(customer.bankCardRaw || customer.bankCard),
      amountVisible: true,
    }
  }
  return {
    ...customer,
    displayName: fullView ? customer.name : maskName(customer.name),
    phone: fullView ? (customer.phoneRaw || customer.phone) : maskPhone(customer.phoneRaw || customer.phone),
    idCard: fullView ? (customer.idCardRaw || customer.idCard) : maskIdCard(customer.idCardRaw || customer.idCard),
    bankCard: fullView ? (customer.bankCardRaw || customer.bankCard) : maskBankCard(customer.bankCardRaw || customer.bankCard),
    amountVisible: fullView,
  }
}
