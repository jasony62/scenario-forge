// 表单草稿保命（失败不焚稿）：按项目 + 表单类型 + id 存 sessionStorage
import { getProject } from './project.js';

const DRAFT_PREFIX = 'sf-draft-';

export const draftKey = (kind, id) => `${DRAFT_PREFIX}${getProject()}:${kind}:${id}`;

export const saveDraft = (key, fields) => {
  try { sessionStorage.setItem(key, JSON.stringify(fields)); } catch (_) { /* 存储不可用则忽略 */ }
};

export const clearDraft = key => {
  try { sessionStorage.removeItem(key); } catch (_) { /* ignore */ }
};

export const loadDraft = key => {
  try { return JSON.parse(sessionStorage.getItem(key)) || null; } catch (_) { return null; }
};
