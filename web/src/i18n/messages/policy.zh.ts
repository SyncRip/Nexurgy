// S5（执行策略一致性）的简体中文文案，并入 zh.ts。只有 S5 在这里加键；键必须与 policy.en.ts 一致。
import type { PolicyKey } from './policy.en';

export const policyZh: Record<PolicyKey, string> = {
  // 策略来源（显式选择，否则项目当前默认；请求所接续的版本只记作来源）
  'pol.source.label': '策略来源',
  'pol.source.explicit': '本次请求选择',
  'pol.source.inherited': '继承自 {label}',
  'pol.source.project_default': '项目默认：Turbo',
  'pol.source.project_default_now': '项目当前默认',
  'pol.source.default': '默认',
  'pol.source.short.explicit': '显式选择',
  'pol.source.short.inherited': '继承',
  'pol.source.short.project_default': '项目默认',
  'pol.source.short.default': '默认',
  'pol.source.of': '{label} 用的是{policy}模式。',
  'pol.follow': '改用项目默认',
  'pol.loading': '正在确定执行策略…',
  'pol.unknown': '无法确认本次请求将使用的执行策略；以开始时服务器的结果为准。',

  // 重跑：原执行冻结的策略与本次重跑将冻结的策略并列
  'pol.rerun.original': '原执行',
  'pol.rerun.willUse': '本次重跑',
  'pol.rerun.unknown': '无法确认本次重跑将使用的执行策略；以开始时服务器的结果为准。',
  'pol.rerun.differs.default': '本次重跑不会沿用原执行的{from}模式：未指定策略的重跑使用项目当前默认（{to}）。',
  'pol.rerun.differs.explicit': '已选择{to}模式；原执行用的是{from}模式。',
  'pol.rerun.keep': '如需沿用原策略，请在上方选择{from}。',

  // 显式切换的后果
  'pol.cons.confirm_required': '标准模式会要求先确认上游的 {n} 个假设。',
  'pol.cons.confirm_upstream': '正常模式：上游有 {n} 个假设尚未确认，确认之前结果仍未经校验。',
  'pol.cons.corrected': '上游有 {n} 个值已被人更正：请先用更正后的值生成新版本，再用正常模式运行。',
  'pol.cons.turbo_over_standard': '来源是正常模式；选 Turbo 会把缺失值记为假设，跳过复核和验收（自动检查照常运行）。',

  // 确认这些假设（一处列出，一次确认）
  'pol.confirm.open': '确认这些假设',
  'pol.confirm.title': '确认上游假设',
  'pol.confirm.hint': '这些值由 AI 或规则采用，没有人给出过。只确认你核对过的值：确认人记为你。值不对属于工程变更（生成新版本），不在这里改。',
  'pol.confirm.counts': '待确认 {pending} · 已确认 {confirmed} · 已更正 {corrected}',
  'pol.confirm.all': '全部确认（{n}）',
  'pol.confirm.one': '确认',
  'pol.confirm.running': '确认中…',
  'pol.confirm.done': '已确认 {n} 个假设',
  'pol.confirm.none': '上游没有待确认的假设。',
  'pol.confirm.blocked': '有值已被更正，不能直接用正常模式接手：请先用更正后的值生成新版本。',
  'pol.confirm.retryHint': '确认后重试这一步：它会以正常模式继续，并把这些值当作已确认的事实。',
  'pol.confirm.state.unconfirmed': '待确认',
  'pol.confirm.state.confirmed': '已确认',
  'pol.confirm.state.corrected': '已更正',
  'pol.confirm.by': '{name} 确认',
  'pol.confirm.correctedTo': '已更正为 {value}：需新版本',
  'pol.confirm.owner.engineering_spec_version': '规格 {label}',
  'pol.confirm.owner.assembly_revision': '装配 {label}',
  'pol.confirm.owner.model_revision': '零件 {label}',
  'pol.confirm.owner.other': '{label}',

  // 装配修订：确认假设
  'pol.asm.title': '待确认的假设',
  'pol.asm.hint': '这个修订依据的、由 AI 或规则采用的值。只有全部检查通过、且每个值（它自己的、规格的、零件的）都经人确认后，才算已校验。',
  'pol.asm.pending': '尚待通过的检查：{list}',
  'pol.asm.upstream': '组成它的 {n} 个零件 / 子装配修订尚未校验。',
  'pol.asm.ofSpec': '在规格上确认',
  'pol.asm.verified': '已校验：检查全部通过，所有值都已确认。',

  // 项目设置：默认 Turbo
  'pol.project.title': '默认 Turbo',
  'pol.project.hint':
    '新请求使用当前项目默认，包括从旧结果重新运行或重新提取。Turbo 会把缺失值记为假设，跳过复核、审批和验收；几何、装配和图纸的自动检查照常运行，带未确认假设的结果仍标记为未经校验。已有运行、重试和子操作保留启动时的设置。',
  'pol.project.on': '已开启：新请求使用 Turbo',
  'pol.project.off': '已关闭：新请求使用正常模式',

  // 服务端代码
  'error.upstream_assumptions_unconfirmed': '这份 Turbo 规格含 AI 采用的值：需要有人先确认，才能用于正常模式。',
  'error.upstream_assumptions_corrected': '这份 Turbo 规格有值已被人更正：请在规格页回答（生成新版本），再用新版本运行。',
  'error.turbo_clarification_refused': 'Turbo 运行中有步骤要求澄清；Turbo 不会停下来等回答。',
  'error.invalid_source_type': '未知的来源类型。',
  'wf.nerr.upstream_assumptions_unconfirmed': '这份 Turbo 规格含 AI 采用的值：确认这些假设后，重试这一步即可按正常模式继续。',
  'wf.nerr.upstream_assumptions_corrected': '这份 Turbo 规格有值已被人更正：请用更正后的值生成新版本，再从新版本运行。',
  'wf.nerr.turbo_clarification_refused': 'Turbo 运行中有步骤要求澄清（协议错误）；上游采用的值是已知事实。',
};
