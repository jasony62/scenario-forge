// 业务枚举中文名与展示格式化（与后端枚举对齐）

export const STATUS_CN = {
  candidate: '候选', active: '活跃', covered: '已覆盖', deprecated: '已淘汰',
  derived: '已派生', claimed: '开发已领', delivered: '已交付评估', evaluated: '评估完成',
};

export const OP_CN = {
  created: '创建', updated: '更新', deleted: '删除', deprecated: '淘汰', merged: '合并',
  suite_built: '组卷', derived_demand: '派生需求卡', report: '评估报告',
};

export const F_CN = { F1: '阻断', F2: '显著受损', F3: '体验瑕疵', F4: '潜在风险' };

export const SUITE_CN = { built: '已组卷', consumed: '已消费', closed: '已关轮' };

export const OP_PROPS_CN = {
  new_scenario: '新建场景', update_scenario: '修改场景', delete_scenario: '删除场景',
  append_failure_mode: '追加失败模式', status_change: '状态变更', merge: '合并场景',
  merge_scenarios: '合并场景', deprecate: '软淘汰',
};

export const FIELD_CN = {
  task: '任务', expected_outcome: '预期结果', failure_modes: '预判失败模式',
  persona_anchor: '画像锚点', task_axis: '任务轴', acceptance_ref: '判据引用',
};

export const PROPS_BY_CN = { 'human(console)': '控制台（人工）', evaluator: '评估智能体' };

export const valTxt = v => (typeof v === 'string' ? v : JSON.stringify(v));

export const relTime = ts => {
  const t = new Date(ts), now = new Date(), diffH = (now - t) / 3600000;
  if (diffH < 1) return Math.max(1, Math.round(diffH * 60)) + ' 分钟前';
  if (diffH < 24) return Math.round(diffH) + ' 小时前';
  if (diffH < 48) return '昨天';
  return Math.round(diffH / 24) + ' 天前';
};

// 台账原因中文化（保留原始英文数值，只把常见模板翻成可读中文）
export const cnReason = r => {
  if (!r) return '';
  let t = String(r).replace(/"/g, '“');
  const map = [
    [/^add_persona (P-\d+) (.+)$/, '新增画像 $1「$2」'],
    [/^remove persona (P-\d+) (.+)$/, '移除画像 $1「$2」'],
    [/^set_grid tasks=(.+)$/, '设置任务轴：$1'],
    [/^model migration v0\.9\.0/, '模型迁移 v0.9.0（旧粒度卡清理）'],
    [/^init rubric/, '初始化判据集'],
    [/^update_scenario: \[(.+)\]$/, '修改场景字段（$1）'],
    [/^append_failure_mode\(auto\)$/, '追加失败模式（自动）'],
    [/^append_failure_mode$/, '追加失败模式'],
    [/^status_change -> (\w+)$/, '状态变更为 $1'],
    [/^merged into (SC-\d+)$/, '并入 $1'],
    [/^reject: (.+)$/, '驳回：$1'],
    [/^derive (SUITE-.+)$/, '从 $1 派生需求卡'],
    [/^close suite (SUITE-.+)$/, '关闭场景集 $1'],
    [/^void (SUITE-.+)$/, '作废场景集 $1'],
    [/^demand (DM-[^:]+): (\w+) -> (\w+) \((.+)\)$/, '需求卡 $1：$2 → $3（$4）'],
    [/^persona_coverage:(.+)$/, '组卷·画像覆盖：$1'],
    [/^axis_quota:(T\d+)$/, '组卷·轴配额：$1'],
    [/^failure_priority:?([F/\d]*)$/, '组卷·失败优先'],
  ];
  for (const [re, rep] of map) {
    if (re.test(t)) return t.replace(re, rep);
  }
  return t;
};
