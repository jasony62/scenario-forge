// 标尺卷段（挂在「考卷」页下半）：卷清单、成绩/抓住率/趋势/闸门、冻结与出分入口
// 红线：不内置智能体；冻结/运行/出分是本机人专属（智能体令牌 403），抓判与趋势只读
import { $, esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { modal } from '../core/modal.js';
import { toast } from '../core/toast.js';
import { registerAction } from '../core/actions.js';
import { relTime } from '../core/labels.js';

const MODE_CN = { training: '训练中', guarded: '已守护' };
const WAKE_CN = {
  defect_recur: '缺陷复发', score_regression: '分数回退', unstable_rerun: '复跑不稳',
  missing_observation: '观测缺失', catch_miss: '抓住率未达标', catch_unmeasured: '抓住率未测',
};
const CATCH_CN = { unmeasured: '未注入', pass: '通过', blocking: '阻断' };

const num = v => (v == null || v === '' ? '—' : Number(v).toFixed(2).replace(/\.00$/, '').replace(/(\.\d)0$/, '$1'));
const pct = v => (v == null ? '—' : Math.round(Number(v) * 100) + '%');

export async function loadBench() {
  const wrap = $('#bench-list');
  if (!wrap) return;
  wrap.innerHTML = '<div class="empty-note">加载标尺卷…</div>';
  let j;
  try {
    j = await api('/api/benches');
  } catch (e) {
    wrap.innerHTML = `<div class="empty-note">标尺卷清单读取失败：${esc(e.message)}</div>`;
    return;
  }
  const list = j.benches || [];
  const sum = j.summary || {};
  $('#bench-summary').innerHTML = list.length
    ? `共 <b>${esc(sum.benches ?? list.length)}</b> 卷 · 主卷 <b>${esc(sum.primary ?? 0)}</b>（空 <b style="color:${(sum.primary_empty ?? 0) ? 'var(--warn)' : 'inherit'}">${esc(sum.primary_empty ?? 0)}</b>）· 存档 <b>${esc(sum.archive ?? 0)}</b> · 有成绩 <b>${esc(sum.with_scores ?? 0)}</b> 卷 · 成绩行 <b>${esc(sum.score_rows ?? 0)}</b> · 抓住率已判 <b>${esc(sum.catch_measured ?? 0)}</b> 卷
      <span style="color:var(--sub)">（空卷只统计主卷；抓住率未注入 ≠ 100% 抓住）</span>`
    : '';
  if (!list.length) {
    wrap.innerHTML = `<div class="empty-note">尚无标尺卷。标尺卷 = 从活库冻结出的不可变评测基线；
      <button class="btn" style="padding:2px 10px" data-action="bench:freeze">冻结第一卷</button></div>`;
    return;
  }
  const rows = list.map(b => {
    if (b.broken) {
      return `<tr><td>${esc(b.bench_id)}</td><td colspan="6" style="color:var(--warn)">清单不可用：${esc(b.broken)}</td></tr>`;
    }
    const sc = b.scores || {};
    const last = sc.last;
    const c = b.catch || {};
    const g = b.gate || {};
    const aligned = !g.mode ? null : (g.mode === 'training' ? '训练中' : '已守护');
    const catchBadge = c.status === 'unmeasured'
      ? `<span class="badge" title="未注入缺陷版本，抓住率不可判">未注入</span>`
      : `<span class="badge ${c.ok ? 'active' : 'deprecated'}" title="${esc(c.caught ?? '')}/${esc(c.total ?? '')} 抓住，误报 ${esc(c.control_violations ?? 0)}">${esc(CATCH_CN[c.status] || c.status)} ${pct(c.catch_rate)}</span>`;
    return `<tr>
      <td style="white-space:nowrap"><a href="javascript:void(0)" style="color:var(--accent)" data-action="bench:trend" data-bench="${esc(b.bench_id)}">${esc(b.bench_id)}</a>
        ${b.role === 'archive' ? '<span class="badge deprecated" title="旧判据版本留档卷：0 行不算告警">存档</span>' : '<span class="badge active" title="当前判据版本的主卷：要求有成绩">主卷</span>'}
        <div style="color:var(--sub);font-size:11.5px">${esc(b.members_count)} 卡 · ${esc(b.rubric_ref)} · 线 ${esc(num(b.pass_line))}</div></td>
      <td style="white-space:nowrap">${sc.rows ? `${esc(sc.rows)} 行 / ${esc(sc.strategy_versions)} 版` : '<span style="color:var(--warn)">0 行（未跑）</span>'}
        ${last ? `<div style="color:var(--sub);font-size:11.5px">最近 ${esc(last.strategy_version)} · ${esc(last.candidate || '—')}</div>` : ''}</td>
      <td style="white-space:nowrap">${last ? `${num(last.mean_total)} / ${pct(last.pass_rate)}` : '—'}
        ${last ? `<div style="color:var(--sub);font-size:11.5px">F1/F2 ${esc(last.f1_count ?? 0)} · ${esc(relTime(last.run_at))}</div>` : ''}</td>
      <td style="white-space:nowrap">${catchBadge}
        ${c.records ? `<div style="color:var(--sub);font-size:11.5px">${esc(c.records)} 次判定</div>` : `<div style="color:var(--sub);font-size:11.5px">${b.probes ? '有探针清单，待判定' : '无探针清单'}</div>`}</td>
      <td style="white-space:nowrap">${g.mode ? `<span class="badge ${esc(g.mode)}">${esc(MODE_CN[g.mode] || g.mode)}</span><div style="color:var(--sub);font-size:11.5px">${esc(g.decided_by || '')} · ${esc((g.decided_at || '').slice(0, 10))}</div>` : '<span style="color:var(--sub)">未定</span>'}</td>
      <td style="white-space:nowrap;font-size:12px">
        <a href="javascript:void(0)" style="color:var(--accent)" data-action="bench:trend" data-bench="${esc(b.bench_id)}">趋势</a>
        <span style="color:var(--line)">|</span>
        <a href="javascript:void(0)" style="color:var(--accent)" data-action="bench:run" data-bench="${esc(b.bench_id)}">运行</a>
        <span style="color:var(--line)">|</span>
        <a href="javascript:void(0)" style="color:var(--accent)" data-action="bench:score" data-bench="${esc(b.bench_id)}">出分</a>
        <span style="color:var(--line)">|</span>
        <a href="javascript:void(0)" style="color:var(--accent)" data-action="bench:catch" data-bench="${esc(b.bench_id)}">抓判</a>
        <div style="color:var(--sub);font-size:11.5px">冻结 ${esc((b.frozen_at || '').slice(0, 10))} ${aligned ? '· 建议见趋势' : ''}</div>
      </td></tr>`;
  }).join('');
  wrap.innerHTML = `<table>
    <tr><th>卷号 / 卷面</th><th>成绩</th><th>最近一次</th><th>抓住率</th><th>闸门</th><th>操作</th></tr>
    ${rows}</table>
    <div style="color:var(--sub);font-size:12px;margin-top:6px">${esc(j.note || '')}</div>`;
}

// ---------------------------------------------------------------- 冻结（人专属）
registerAction('bench:freeze', async () => {
  const f = await modal('冻结新标尺卷',
    `<div>从当前活库冻结一卷不可变评测基线（成员冻结、快照只读；卷号只增不改）。</div>
     <div style="margin-top:8px">卷号（留空自动递增）：</div>
     <input type="text" id="bf-id" placeholder="如 BENCH-007">
     <div style="margin-top:8px">按已有场景集冻结（可选，填了就不用手填成员）：</div>
     <input type="text" id="bf-suite" placeholder="如 SUITE-20261226-04">
     <div style="margin-top:8px">成员场景（逗号分隔；填了场景集可留空）：</div>
     <input type="text" id="bf-members" placeholder="如 SC-001,SC-004,SC-019">
     <div style="margin-top:8px">通过线 / 备注：</div>
     <div style="display:flex;gap:8px"><input type="text" id="bf-pass" placeholder="4.0" style="width:90px">
       <input type="text" id="bf-note" placeholder="如 rubric-v2 + 可执行断言" style="flex:1"></div>`,
    { okText: '冻结', wide: true, onSubmit: async fields => {
      const body = {};
      if (fields['bf-id'].trim()) body.bench_id = fields['bf-id'].trim().toUpperCase();
      if (fields['bf-suite'].trim()) body.suite = fields['bf-suite'].trim();
      const ms = fields['bf-members'].split(/[,，\s]+/).map(x => x.trim()).filter(Boolean);
      if (ms.length) body.members = ms;
      if (fields['bf-pass'].trim()) body.pass_line = fields['bf-pass'].trim();
      if (fields['bf-note'].trim()) body.note = fields['bf-note'].trim();
      if (!body.suite && !ms.length) throw new Error('缺少成员：填场景集或成员场景清单');
      return apiPost('/api/bench-freeze', body);
    } });
  if (!f) return;
  toast(`已冻结 ${f.bench_id}（${f.members || f.members_count || ''} 卡）`);
  loadBench();
});

// ---------------------------------------------------------------- 运行（人专属；只生成基准场景集）
registerAction('bench:run', async b => {
  const f = await modal(`运行标尺卷 ${b.bench}`,
    `<div>按冻结清单生成一次性基准场景集（不改活库业务与只读快照）；随后由外置执行者按卷跑评测并回写报告。</div>
     <div style="margin-top:8px">运行标识 run_id（必填，不同考生用不同前缀）：</div>
     <input type="text" id="br-run" placeholder="如 RUN-006-C2" value="RUN-${esc(String(b.bench).replace('BENCH-', ''))}-${Date.now().toString().slice(-4)}">
     <div style="margin-top:8px">考生 / 重复序号 / 备注：</div>
     <div style="display:flex;gap:8px"><input type="text" id="br-cand" placeholder="如 sf-cli-1" style="flex:1">
       <input type="text" id="br-rep" placeholder="1" style="width:70px">
       <input type="text" id="br-note" placeholder="备注（可选）" style="flex:1"></div>`,
    { okText: '生成基准场景集', onSubmit: async fields => {
      const body = { bench: b.bench, run_id: fields['br-run'].trim() };
      if (!body.run_id) throw new Error('缺少 run_id');
      if (fields['br-cand'].trim()) body.candidate = fields['br-cand'].trim();
      if (fields['br-rep'].trim()) body.repeat = fields['br-rep'].trim();
      if (fields['br-note'].trim()) body.note = fields['br-note'].trim();
      return apiPost('/api/bench-run', body);
    } });
  if (!f) return;
  toast(`已生成基准场景集 ${f.suite_id || ''}（${f.members ?? ''} 卡），交外置执行者跑评测`);
  loadBench();
});

// ---------------------------------------------------------------- 出分（人专属）
registerAction('bench:score', async b => {
  const f = await modal(`按标尺卷 ${b.bench} 出分`,
    `<div>按卷与场景集从对应报告读出成绩，幂等追加 scores.jsonl；先校验 members_hash 与快照一致。</div>
     <div style="margin-top:8px">场景集编号（SUITE-xxxx）：</div>
     <input type="text" id="bs-suite" placeholder="如 SUITE-20261226-04">
     <div style="margin-top:8px">重复序号 / 策略版本兜底（仅报告无 agent_id 时可用）：</div>
     <div style="display:flex;gap:8px"><input type="text" id="bs-rep" placeholder="留空=1" style="width:90px">
       <input type="text" id="bs-ver" placeholder="如 v5" style="flex:1"></div>`,
    { okText: '出分', onSubmit: async fields => {
      const body = { bench: b.bench, suite: fields['bs-suite'].trim().toUpperCase() };
      if (!body.suite) throw new Error('缺少场景集编号');
      if (fields['bs-rep'].trim()) body.repeat = fields['bs-rep'].trim();
      if (fields['bs-ver'].trim()) body.strategy_version = fields['bs-ver'].trim();
      return apiPost('/api/bench-score', body);
    } });
  if (!f) return;
  const row = f.row || {};
  toast(f.duplicate
    ? `该行已存在（${row.strategy_version} · ${num(row.mean_total)}），未重复追加`
    : `已出分：${row.strategy_version} · ${num(row.mean_total)} · pass ${pct(row.pass_rate)} · F1/F2 ${row.f1_count}`);
  loadBench();
});

// ---------------------------------------------------------------- 抓判（评估侧自检）
registerAction('bench:catch', async b => {
  const f = await modal(`抓住率判定 ${b.bench}`,
    `<div>按 <code>bench/&lt;卷&gt;.probes.json</code> 探针清单，看注入缺陷是否被对应卡判失败。判失败取并集（F1/F2、观测 fail/blocked、总分低于通过线）。</div>
     <div style="margin-top:8px;color:var(--sub);font-size:12.5px">无清单时返回 not_applicable、catch_rate=null——未注入不等于 100% 抓住。清单与注入版本由外置执行者提供，系统不代做。</div>
     <div style="margin-top:8px">场景集编号（从该集报告判定）：</div>
     <input type="text" id="bc-suite" placeholder="如 SUITE-20261226-04">
     <div style="margin-top:8px">探针清单路径（留空用默认）：</div>
     <input type="text" id="bc-probes" placeholder="projects/&lt;项目&gt;/bench/BENCH-xxx.probes.json">`,
    { okText: '判定', onSubmit: async fields => {
      const body = { bench: b.bench };
      if (fields['bc-suite'].trim()) body.suite = fields['bc-suite'].trim().toUpperCase();
      if (fields['bc-probes'].trim()) body.probes = fields['bc-probes'].trim();
      if (!body.suite) throw new Error('缺少场景集编号（抓判按该集报告的评测条目判定）');
      return apiPost('/api/bench-catch', body);
    } });
  if (!f) return;
  if (f.status === 'not_applicable') {
    toast('未注入：没有探针清单，抓住率不可判（不是 100%）', 6000);
  } else {
    toast(`抓住率 ${pct(f.catch_rate)}（${f.caught}/${f.total}，误报 ${f.control_violations}）——${f.gate === 'pass' ? '通过' : '阻断转训练'}`,
      f.gate === 'pass' ? 4000 : 7000);
  }
  loadBench();
});

// ---------------------------------------------------------------- 趋势（只读详情）
registerAction('bench:trend', async b => {
  let t;
  try {
    t = await api(`/api/bench-trend?bench=${encodeURIComponent(b.bench)}`);
  } catch (e) { toast('趋势读取失败：' + e.message); return; }
  const conv = t.convergence || {};
  const rec = t.recommendation || {};
  const ga = t.gate_alignment || {};
  const series = (t.series || []).map(s => `<tr><td>${esc(s.strategy_version)}</td><td>${esc(s.runs)}</td>
    <td>${num(s.mean_total)}</td><td>${pct(s.pass_rate)}</td><td>${esc(s.f1_count)}</td>
    <td style="font-size:12px">${esc((s.failed_scenarios || []).join('、') || '—')}</td></tr>`).join('');
  const wakes = (t.wake_events || []).map(w => `<li><b>${esc(WAKE_CN[w.type] || w.type)}</b>：${esc(w.basis || '')}
    ${w.scenario_id ? `（${esc(w.scenario_id)}）` : ''}</li>`).join('') || '<li style="color:var(--sub)">无唤醒事件</li>';
  const c = t.catch || {};
  const body = `
    <div style="margin-bottom:8px"><b>${esc(t.bench_id)}</b> · 通过线 ${esc(num(t.pass_line))} · 可判版本 ${esc(t.versions)} / 窗口 ${esc(t.window)} · 容差 ${esc(t.eps)}</div>
    <table style="margin-bottom:10px"><tr><th>策略版本</th><th>跑次</th><th>均分</th><th>通过率</th><th>F1/F2</th><th>失败场景</th></tr>${series || '<tr><td colspan="6" style="color:var(--warn)">尚无成绩行（该卷未被任何版本跑过）</td></tr>'}</table>
    <div style="margin-bottom:6px"><b>收敛</b>${conv.converged ? '已收敛' : '未收敛'}（窗口版本 ${esc((conv.window_versions || []).join('、') || '—')}，极差 ${esc(conv.spread ?? '不可算')}，窗口内 F1 ${esc(conv.f1_in_window ?? 0)}）</div>
    <div style="margin-bottom:6px"><b>抓住率</b>${c.records ? `${pct(c.catch_rate)}（${esc(c.caught)}/${esc(c.total)}，误报 ${esc(c.control_violations)}）` : '未测（未注入缺陷版本）'}</div>
    <div style="margin-bottom:6px"><b>唤醒事件</b><ul style="margin:2px 0 0 18px;line-height:1.6">${wakes}</ul></div>
    <div style="margin-bottom:6px"><b>建议</b><span class="badge ${esc(rec.mode || '')}">${esc(MODE_CN[rec.mode] || rec.mode || '—')}</span>
      <ul style="margin:2px 0 0 18px;line-height:1.6">${(rec.reasons || []).map(r => `<li>${esc(r)}</li>`).join('') || '<li style="color:var(--sub)">无</li>'}</ul></div>
    <div><b>闸门对齐</b>${ga.decided ? `${esc(MODE_CN[ga.decided] || ga.decided)}（${esc(ga.decided_by || '')} · ${esc((ga.decided_at || '').slice(0, 16))}${ga.pr_id ? ' · ' + esc(ga.pr_id) : ''}）` : '未定'}
      ${ga.aligned === false ? '<span style="color:var(--warn)"> ⚠ 已定闸门与建议不一致</span>' : (ga.aligned ? ' ✓ 一致' : '')}</div>`;
  await modal(`趋势与闸门 · ${b.bench}`, body,
    { okText: '关闭', noCancel: true, wide: true });
});

// ---------------------------------------------------------------- 金丝雀结果（只读）
registerAction('canary:result', async () => {
  let j;
  try { j = await api('/api/canary-result'); } catch (e) { toast('巡检结果读取失败：' + e.message); return; }
  if (!j.exists) {
    await modal('金丝雀巡检结果', `<div style="color:var(--sub)">${esc(j.note || '尚无巡检结果')}</div>`,
      { okText: '关闭', noCancel: true });
    return;
  }
  const rows = (j.canaries || []).map(c => `<tr>
    <td>${esc(c.id)}</td><td style="font-size:12.5px">${esc(c.name || '')}</td>
    <td>${c.caught ? '<span class="badge active">已抓住</span>' : '<span class="badge deprecated">漏检</span>'}</td>
    <td style="font-size:11.5px;color:var(--sub)">${esc(c.effective_path || '')}</td></tr>`).join('');
  const cnt = j.counts || {};
  await modal(`金丝雀巡检结果（${j.generated_at || ''}）`,
    `<div style="margin-bottom:8px">共 <b>${esc(cnt.total ?? 0)}</b> 项缺陷注入，抓到 <b>${esc((cnt.by_status || {}).caught ?? 0)}</b> 项
       ${j.version ? `· 生成于 v${esc(j.version)}` : ''}</div>
     <table><tr><th>编号</th><th>缺陷</th><th>结果</th><th>生效路径</th></tr>${rows}</table>
     <div style="margin-top:8px;color:var(--sub);font-size:12px">只在一次性副本上注入，不改活库；重跑请用命令行 <code>canary</code>（人专属）。</div>`,
    { okText: '关闭', noCancel: true, wide: true });
});
