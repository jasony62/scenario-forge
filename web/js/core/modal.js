// 页内模态框服务：Promise 风格；支持校验、字段错误定位、提交态、焦点圈定、Esc 关闭
// onSubmit 存在时：按钮进提交态，成功自动关窗并 resolve(结果)，失败在弹窗内显示错误并保留输入
import { $, $$ } from './dom.js';

let active = null;
let escHandler = null;

export function collectModalFields() {
  const out = {};
  $$('#modal-body input, #modal-body select').forEach(el => {
    if (el.id) out[el.id] = el.value;
  });
  return out;
}

export function closeModal() {
  if (active) active.finish(null);
}

export function modal(title, bodyHtml, opts = {}) {
  return new Promise(resolve => {
    const mask = $('#modal-mask');
    const modalEl = $('#modal');
    const titleEl = $('#modal-title');
    const bodyEl = $('#modal-body');
    const errEl = $('#modal-err');
    const okBtn = $('#modal-ok');
    const cancelBtn = $('#modal-cancel');

    titleEl.textContent = title;
    bodyEl.innerHTML = bodyHtml;
    errEl.textContent = '';
    modalEl.classList.toggle('wide', !!opts.wide);
    okBtn.textContent = opts.okText || '确定';
    okBtn.className = opts.okClass ? `btn ${opts.okClass}` : 'btn ok';
    okBtn.disabled = false;
    cancelBtn.style.display = opts.noCancel ? 'none' : '';

    const firstInput = bodyEl.querySelector('input[type=text]');
    let settled = false;
    let submitted = false;
    let afterCleanup = null;
    const prevFocus = document.activeElement;

    const cleanup = () => {
      okBtn.onclick = null;
      cancelBtn.onclick = null;
      mask.onclick = null;
      modalEl.onkeydown = null;
      if (firstInput) firstInput.onkeydown = null;
      if (escHandler) {
        document.removeEventListener('keydown', escHandler);
        escHandler = null;
      }
      if (afterCleanup) {
        try { afterCleanup(); } catch (_) { /* ignore */ }
        afterCleanup = null;
      }
    };

    const finish = value => {
      if (settled) return;
      settled = true;
      cleanup();
      mask.classList.remove('show');
      if (active && active.finish === finish) active = null;
      if (prevFocus && prevFocus.focus) { try { prevFocus.focus(); } catch (_) { /* ignore */ } }
      resolve(value);
    };
    active = { finish };

    const showError = msg => {
      submitted = false;
      okBtn.disabled = false;
      okBtn.textContent = opts.okText || '确定';
      errEl.textContent = msg || '';
    };

    const markFieldError = err => {
      const m = err.match(/^(.+?)：/);
      if (!m) return;
      const fields = $$('#modal-body input, #modal-body select');
      const target = fields.find(x => x.id && (x.id.includes(m[1]) || (x.placeholder || '').includes(m[1])));
      if (!target) return;
      fields.forEach(x => { x.style.outline = ''; });
      target.style.outline = '2px solid var(--warn)';
      target.focus();
    };

    const submit = async () => {
      if (submitted) return;
      const fields = collectModalFields();
      $$('#modal-body input, #modal-body select').forEach(x => { x.style.outline = ''; });
      if (opts.validate) {
        const err = opts.validate(fields);
        if (err) {
          errEl.textContent = err;
          markFieldError(err);
          return;
        }
      }
      errEl.textContent = '';
      if (opts.onSubmit) {
        submitted = true;
        okBtn.disabled = true;
        okBtn.textContent = '提交中…';
        try {
          const result = await opts.onSubmit(fields);
          finish(result === undefined ? true : result);
        } catch (e) {
          showError((e && e.message) || String(e));
        }
        return;
      }
      finish(opts.valueGetter ? opts.valueGetter(fields) : true);
    };

    okBtn.onclick = submit;
    cancelBtn.onclick = () => { if (!submitted) finish(null); };
    mask.onclick = e => { if (e.target === mask && !submitted) finish(null); };
    if (firstInput) {
      firstInput.onkeydown = e => {
        if (e.key === 'Enter' && !submitted) { e.preventDefault(); okBtn.click(); }
      };
    }
    if (!opts.noCancel) {
      escHandler = e => { if (e.key === 'Escape' && !submitted) finish(null); };
      document.addEventListener('keydown', escHandler);
    }
    modalEl.onkeydown = e => {
      if (e.key !== 'Tab') return;
      const focusables = $$('#modal button:not([disabled]), #modal input, #modal select, #modal a[href], #modal summary')
        .filter(el => el.offsetParent !== null);
      if (!focusables.length) return;
      const first = focusables[0], last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) { last.focus(); e.preventDefault(); }
      else if (!e.shiftKey && document.activeElement === last) { first.focus(); e.preventDefault(); }
    };

    mask.classList.add('show');
    (firstInput || okBtn).focus();
    if (opts.afterOpen) {
      const ret = opts.afterOpen();
      if (typeof ret === 'function') afterCleanup = ret;
    }
  });
}
