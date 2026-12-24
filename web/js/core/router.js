// 面板路由：导航切换 + hash 持久化（支持二级子页，如 #agents/connect）+ 加载器注册
import { $$ } from './dom.js';
import { resetPages } from './pagination.js';

const loaders = new Map();
let current = 'overview';
let currentSub = '';

export function registerPanel(name, loader) {
  loaders.set(name, loader);
}

export const getCurrentPanel = () => current;
export const getCurrentSub = () => currentSub;

export function navigateTo(panel, { params = null, updateHash = true } = {}) {
  const loader = loaders.get(panel);
  if (!loader) return Promise.resolve();
  // 面板切换重置分页状态，避免跨面板残留旧页码（项目切换另由 main.js 重置）
  resetPages();
  current = panel;
  currentSub = (params && params.sub) || '';
  $$('nav button').forEach(b => b.classList.toggle('on', b.dataset.p === panel));
  $$('.panel').forEach(el => el.classList.toggle('on', el.id === 'p-' + panel));
  // 子页签高亮（仅智能体页有 subtabs；默认接入配置，见设计文档 §7.1）
  $$('#agent-subtabs button').forEach(b =>
    b.classList.toggle('on', b.dataset.sub === (currentSub || 'connect')));
  if (updateHash) {
    history.replaceState(null, '', '#' + panel + (currentSub ? '/' + currentSub : ''));
  }
  return Promise.resolve(loader(params));
}
