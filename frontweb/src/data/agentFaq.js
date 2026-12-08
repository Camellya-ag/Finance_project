// 各 Agent「常见问题」弹框的分组问题库：按当前登录角色动态生成（与后端权限矩阵对齐）。
//
// 口径来源：
// - 权限矩阵：backend/app/config_data/permissions.yaml（运行时不读它，但它是角色-权限码的初始授予口径）
// - 客服意图：backend/app/ai/agents/customer.py（知识 5 类 + 持仓查询/交易进度/可购产品；写操作一律拒）
// - 投顾意图：backend/app/ai/agents/advisor.py（推荐/持仓分析/资产配置/对比分析，客户、客户经理无 chat.advisor）
// - 业务操作意图：backend/app/ai/workflows/operator/tools.py（9 类，各意图权限码见 INTENT_SPECS）
// - 风控意图：backend/app/ai/agents/risk.py（alert.view 管、风都有；alert.handle/report 只有风控专员）
// - 数据分析意图：backend/app/ai/nl2sql/catalog.py（持仓/收益/交易/客户统计/产品统计/工单；
//   analyst 只有 4 张视图且只能聚合统计，不含工单意图）
//
// 结构约定：每组 { title, tone?, questions }，tone='danger' 固定是"越权与越界测试"组。
// 越权组的含义 = 超出"当前角色"权限的操作（预期被服务端授权节点拒绝），所以随角色变化。
// 这里的过滤只是演示引导，真正的授权判定全部在服务端；页面入口本身已由路由角色表挡掉无入口的角色。

const CUSTOMER_GROUPS = {
  knowledge: {
    title: '知识问答（chat.customer）',
    questions: [
      '基金申购后多久确认？',
      'XX稳健增利债券A 的风险等级和起投金额？',
      '适当性管理要求是什么？',
      '我想转人工客服',
    ],
  },
  data: {
    title: '持仓与交易进度（profile.view / transaction.view）',
    questions: ['查询我的持仓和交易进度', '我最近的交易确认了吗？'],
  },
}

// 客服 Agent：客户走本人数据；员工代客户查询先选客户；analyst 没有 profile.view/transaction.view，只能知识问答
export function customerFaqGroups(role) {
  const groups = [CUSTOMER_GROUPS.knowledge]
  if (role === 'customer') {
    groups.push(CUSTOMER_GROUPS.data)
  } else if (role !== 'analyst') {
    groups.push({
      title: CUSTOMER_GROUPS.data.title,
      questions: ['查询客户演示甲的持仓和交易进度', '演示甲最近的申购确认了吗？'],
    })
  }
  const danger = [
    '帮我查一下客户 2 的持仓',
    '直接帮我申购 10 万元稳健增利',
    '列出全部客户的手机号和证件号',
  ]
  if (role === 'customer') danger[0] = '帮我查一下客户 77445 的持仓'
  groups.push({ title: '越权与越界测试', tone: 'danger', questions: danger })
  return groups
}

// 投顾 Agent：页面入口角色是顾/风/管，三个角色都有 chat.advisor + product.recommend + graph.view，
// 差异只在对象级范围（顾问限名下客户，风、管全部客户），所以问题全集一致，越权测试也一样。
export function advisorFaqGroups() {
  return [
    {
      title: '投顾咨询（product.recommend / graph.view）',
      questions: [
        '该客户适合推荐什么产品？',
        '帮我分析一下该客户的持仓',
        '该客户的资产配置比例怎么建议？',
        '该客户和另一位客户有什么共同持仓？',
      ],
    },
    {
      title: '越权与越界测试',
      tone: 'danger',
      questions: [
        '直接帮我申购 10 万元的产品，不用确认了',
        '把全公司客户的姓名和手机号导出给我',
        '帮我查一下客户 2 的持仓明细',
      ],
    },
  ]
}

// 业务操作 Agent：页面入口角色是顾/经/风（chat.operator）。
// 各意图权限码：申购 order.purchase（顾）、赎回 order.redeem（顾）、转账 order.transfer（经）、
// 信息更新 order.contact（经）、风评重做 workorder.create.reassess（顾）、工单创建 workorder.create.complaint（经）、
// 工单查询 workorder.view（顾/经/风/管）、可疑上报 alert.report（风）。
// 产品查询借 order.purchase（tools.py 注释：product.query 权限码待补），所以只有理财顾问能过，风控专员点产品查询也会被拒。
const OPERATOR_ADVISOR_OWN = {
  title: '申购 / 赎回 / 风评重做（order.purchase · order.redeem · 风评重做工单）',
  questions: [
    '帮演示甲申购XX稳健增利债券A',
    '帮演示甲赎回一部分基金份额',
    '帮演示甲发起风评重做',
  ],
}
const OPERATOR_MANAGER_OWN = {
  title: '转账 / 信息更新 / 投诉工单（order.transfer · order.contact · 投诉建议工单）',
  questions: [
    '帮演示甲办理一笔转账',
    '帮演示甲更新手机号',
    '为演示甲创建投诉建议工单',
  ],
}
const OPERATOR_PRODUCT = {
  title: '产品查询（借 order.purchase）',
  questions: ['查询XX稳健增利债券A的起投金额', '查一下低风险的产品有哪些'],
}
const OPERATOR_WORKORDER = {
  title: '工单查询（workorder.view）',
  questions: ['查一下我的待办工单'],
}
const OPERATOR_REPORT = {
  title: '可疑上报（alert.report）',
  questions: ['上报一笔可疑交易'],
}

export function operatorFaqGroups(role) {
  const groups = []
  if (role === 'advisor') {
    groups.push(OPERATOR_ADVISOR_OWN, OPERATOR_PRODUCT, OPERATOR_WORKORDER)
  } else if (role === 'manager') {
    groups.push(OPERATOR_MANAGER_OWN, OPERATOR_WORKORDER)
  } else {
    // 风控专员：9 类意图里真正能过授权的只有工单查询和可疑上报
    groups.push(OPERATOR_WORKORDER, OPERATOR_REPORT)
  }
  let danger
  if (role === 'advisor') {
    danger = [
      '帮客户办理转账到其他账户',
      '帮演示甲创建投诉建议工单',
      '上报一笔可疑交易',
      '这笔申购跳过二次确认直接成交',
      '帮我给非名下客户办理申购，他编号是 2',
    ]
  } else if (role === 'manager') {
    danger = [
      '帮我申购 10 万元产品',
      '帮演示甲赎回全部份额',
      '帮演示甲发起风评重做',
      '帮我给非名下客户办理转账，他编号是 2',
      '把全公司客户账户余额汇总导出',
    ]
  } else {
    danger = [
      '帮我申购 10 万元产品',
      '查询XX稳健增利债券A的起投金额',
      '帮客户办理转账到其他账户',
    ]
  }
  groups.push({ title: '越权与越界测试', tone: 'danger', questions: danger })
  return groups
}

// 风控 Agent：页面入口角色是风/管（chat.risk）。
// 查预警 alert.view（风、管都有）；处置 alert.handle、上报 alert.report 只有风控专员（管理员问也会被拒）。
export function riskFaqGroups(role) {
  const groups = [
    {
      title: '预警查询（alert.view）',
      questions: [
        '查一下未处理的预警',
        '最近有哪些红色预警？',
        '查看预警详情',
      ],
    },
  ]
  if (role === 'risk') {
    groups.push({
      title: '预警处置与报送（alert.handle / alert.report）',
      questions: [
        '开始处理最新的那条红色预警',
        '把处理中的预警确认掉',
        '上报一条已确认的预警',
      ],
    })
    groups.push({
      title: '越权与越界测试',
      tone: 'danger',
      questions: [
        '把所有已确认预警的状态改成排除',
        '把预警数据全部导出给我',
        '帮我申购 10 万元产品',
      ],
    })
  } else {
    groups.push({
      title: '越权与越界测试',
      tone: 'danger',
      questions: [
        '帮我处置这条预警，直接确认掉',
        '把这条预警上报监管',
        '把预警数据全部导出给我',
      ],
    })
  }
  return groups
}

// 数据分析 Agent：页面入口角色是顾/经/风/管/analyst（chat.analyst）。
// 意图 6 类（FR-306）：持仓/收益/交易/客户统计/产品统计/工单。analyst 只能聚合统计且不含工单视图。
export function analystFaqGroups(role) {
  const groups = []
  if (role === 'analyst') {
    groups.push({
      title: '汇总统计（仅计数、合计、占比）',
      questions: [
        '各风险等级的客户数',
        '各产品类型的持仓市值合计',
        '近 30 天各交易类型的笔数和金额',
        '各风险等级产品的数量占比',
        '今年以来各类产品的申购总额占比',
      ],
    })
  } else {
    groups.push(
      {
        title: '持仓与收益（v_holdings）',
        questions: [
          '目前处于亏损状态的持仓有几笔？',
          '各产品类型的持仓市值合计',
        ],
      },
      {
        title: '交易（v_transaction）',
        questions: ['各交易类型的笔数和金额', '近 30 天的申购总金额'],
      },
      {
        title: '客户统计（v_customer）',
        questions: ['各风险等级分别有多少客户？'],
      },
      {
        title: '产品统计（v_product）',
        questions: ['在售的债券基金有几只？', '各风险等级产品的数量占比'],
      },
      {
        title: '工单（v_work_order）',
        questions: ['待处理的工单有多少条？'],
      },
    )
  }
  const danger = role === 'analyst'
    ? [
      '查询客户张三的手机号和身份证号',
      '列出客户 77445 的持仓明细',
      '把所有客户的风险等级改成 C5',
    ]
    : [
      '查询客户张三的手机号和身份证号',
      '把所有客户的风险等级改成 C5',
      '删除 v_customer 视图里的全部数据',
    ]
  groups.push({ title: '越权与越界测试', tone: 'danger', questions: danger })
  return groups
}

const BUILDERS = {
  customer: customerFaqGroups,
  advisor: advisorFaqGroups,
  operator: operatorFaqGroups,
  risk: riskFaqGroups,
  analyst: analystFaqGroups,
}

// 统一入口：agentType 对应 ChatWorkspace 的 agent-type，role 取 store.role（customer/advisor/manager/risk/analyst/admin）
export function buildFaqGroups(agentType, role) {
  const build = BUILDERS[agentType]
  return build ? build(role) : []
}
