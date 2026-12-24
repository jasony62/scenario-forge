// 当前项目（所有 API / 草稿 / 缓存都按项目隔离）
let current = new URLSearchParams(location.search).get('project') || 'default';

export const getProject = () => current;

export function setProject(name, { syncUrl = true } = {}) {
  current = name || 'default';
  if (syncUrl) {
    const u = new URL(location);
    u.searchParams.set('project', current);
    history.replaceState(null, '', u);
  }
}
