// 跨视图元数据缓存（画像名/定义、判据维度名、通过线）；切项目或重建判据集时失效
import { api } from './api.js';

let personaCache = null;
let rubricDimNames = null;
let rubricDims = null;
let passLine = null;
let passLoaded = false;

export function resetMeta() {
  personaCache = null;
  resetRubricMeta();
}

export function resetRubricMeta() {
  rubricDimNames = null;
  rubricDims = null;
  passLine = null;
  passLoaded = false;
}

export function resetPersonaMeta() {
  personaCache = null;
}

export async function loadPersonaMeta(force = false) {
  if (!personaCache || force) {
    const ps = await api('/api/personas');
    const list = ps.personas || [];
    personaCache = {
      list,
      names: Object.fromEntries(list.map(p => [p.id, p.name])),
      defs: Object.fromEntries(list.map(p =>
        [p.id, p.name + ' · 锚点：' + (p.anchor || '—') + ' · 负面：' + (p.negative || '—')])),
    };
  }
  return personaCache;
}

export const getPersonaName = id =>
  (personaCache && personaCache.names[id] ? `${id} ${personaCache.names[id]}` : id);

export const getPersonaDef = id =>
  (personaCache && personaCache.defs[id]) || getPersonaName(id);

export async function loadRubricMeta(force = false) {
  if (rubricDimNames !== null && !force) return rubricDimNames;
  try {
    const r = await api('/api/rubrics');
    const m = {};
    (r.rubrics || []).forEach(rb => Object.entries(rb.dimensions || {})
      .forEach(([k, d]) => { m[k] = d.name || k; }));
    rubricDimNames = m;
  } catch (_) {
    rubricDimNames = {};
  }
  return rubricDimNames;
}

export const dimShort = ref => {
  if (!rubricDimNames || !ref || !ref.includes('#')) return ref || '';
  const dim = ref.split('#')[1];
  return rubricDimNames[dim] ? `${dim} ${rubricDimNames[dim]}` : ref;
};

export const getRubricDimName = key => (rubricDimNames && rubricDimNames[key]) || null;

export async function getRubricDims() {
  if (rubricDims) return rubricDims;
  const r = await api('/api/rubrics');
  const rub = (r.rubrics || [])[0] || {};
  const dims = rub.dimensions || {};
  rubricDims = Object.keys(dims).sort().map(k => ({
    id: k,
    name: dims[k].name || k,
    weight: dims[k].weight != null ? dims[k].weight : 0.2,
  }));
  return rubricDims;
}

export async function getPassLine() {
  if (passLoaded) return passLine;
  try {
    const r = await api('/api/rubrics');
    const rb = (r.rubrics || [])[0] || {};
    passLine = (rb.pass_rule && rb.pass_rule.min_total != null) ? rb.pass_rule.min_total : null;
    passLoaded = true;
  } catch (_) {
    passLine = null;
    passLoaded = false;
  }
  return passLine;
}
