/* پنل مدیریت ربات VPN — SPA فارسی RTL (Vanilla JS، بدون وابستگی خارجی) */
(function () {
  'use strict';

  // ===================== وضعیت =====================
  const state = {
    csrf: null,
    user: null,
    setupRequired: false,
    setupTokenRequired: false,
    meta: null,
    tab: 'overview',
    menuItems: [],
    menuPlans: [],
    menuEditor: null,
    previewPath: [],
    previewPlan: null,
    previewShortage: false,
    drag: null,
    dropTarget: null,
    _menuUI: null,
    users: { q: '', page: 1, perPage: 20 },
    txs: { type: '', status: '', page: 1, perPage: 20 },
    wallet: { userId: '', page: 1, perPage: 30 },
    plans: [],
    discounts: [],
    broadcastPollTimer: null,
  };

  const TABS = [
    { id: 'overview', icon: 'layout-dashboard', label: 'داشبورد' },
    { id: 'menu', icon: 'layout-grid', label: 'منو و دکمه‌ها' },
    { id: 'texts', icon: 'file-text', label: 'متن‌ها' },
    { id: 'users', icon: 'users', label: 'کاربران' },
    { id: 'orders', icon: 'receipt-text', label: 'سفارش‌ها' },
    { id: 'wallet', icon: 'wallet', label: 'کیف پول و بازپرداخت' },
    { id: 'plans', icon: 'package', label: 'پلن‌ها' },
    { id: 'discounts', icon: 'tag', label: 'کدهای تخفیف' },
    { id: 'broadcast', icon: 'megaphone', label: 'پیام همگانی' },
    { id: 'settings', icon: 'settings', label: 'تنظیمات' },
    { id: 'panel', icon: 'server', label: 'پنل PasarGuard' },
  ];

  const BROADCAST_AUDIENCE_LABEL = {
    all: 'همه کاربران',
    active: 'کاربران با سرویس فعال',
    no_service: 'کاربران بدون سرویس',
    expiring: 'منقضی‌شده یا نزدیک انقضا',
  };
  const BROADCAST_STATUS_LABEL = {
    pending: 'در صف ارسال',
    running: 'در حال ارسال',
    completed: 'تکمیل‌شده',
    failed: 'ناموفق',
  };
  const DISCOUNT_REDEMPTION_STATUS_LABEL = {
    reserved: 'رزروشده (در انتظار پرداخت)',
    used: 'استفاده‌شده',
    released: 'آزادشده',
  };

  const TX_TYPE_LABEL = { charge: 'شارژ کیف پول', purchase: 'خرید سرویس' };
  const TX_STATUS_LABEL = {
    pending: 'در انتظار بررسی',
    approved: 'تایید شده',
    rejected: 'رد شده',
    awaiting_delivery: 'در انتظار ساخت/ارسال کانفیگ',
    delivering: 'در حال تحویل دستی',
    delivery_uncertain: 'نیازمند بررسی تحویل دستی',
    refund_pending: 'در انتظار تکمیل بازپرداخت',
    delivered: 'تحویل دستی',
    provisioned: 'ساخته و تحویل شد',
    failed: 'ناموفق در ساخت کانفیگ',
    cancelled: 'لغو / بازپرداخت‌شده',
  };
  const PAYMENT_STATE_LABEL = {
    held: 'رزرو شده (هنوز کسر نشده)',
    released: 'رزرو آزاد شد',
    charged: 'کسر شده از کیف پول',
    legacy_charged: 'کسر شده (سفارش قدیمی)',
    refunded: 'بازپرداخت به کیف پول',
  };
  const PAYMENT_METHOD_LABEL = { wallet: 'کیف پول', receipt: 'فیش / کارت‌به‌کارت' };
  const ORDER_EVENT_LABEL = {
    auto_approved: 'تایید خودکار (auto)',
    instant_approved: 'ارسال فوری از کیف پول (instant/wallet)',
    manual_approved: 'تایید دستی',
    retry_started: 'تلاش مجدد',
    provisioning_failed: 'ناموفق در ساخت',
    provisioned: 'ساخته و تحویل شد',
    delivered: 'تحویل دستی',
    refunded: 'بازگشت وجه به کیف پول',
    panel_cleanup: 'پاک‌سازی کاربر پنل',
  };
  const PANEL_AUTH_MODE_LABEL = { auto: 'تشخیص خودکار', api_key: 'کلید API', password: 'نام کاربری و رمز' };

  // ===================== ابزارهای DOM =====================
  function appendChildren(node, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      if (child instanceof Node) node.appendChild(child);
      else node.appendChild(document.createTextNode(String(child)));
    }
  }

  let fieldId = 0;
  function h(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class' || key === 'className') node.className = value;
        else if (key === 'text') node.textContent = value;
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else if (key === 'style') Object.assign(node.style, value);
        else if (key.startsWith('on') && typeof value === 'function') {
          node.addEventListener(key.slice(2).toLowerCase(), value);
        } else if (key === 'checked' || key === 'disabled' || key === 'selected' || key === 'draggable') {
          node[key] = !!value;
        } else if (key === 'value') {
          node.value = value;
        } else {
          node.setAttribute(key, value === true ? '' : String(value));
        }
      }
    }
    appendChildren(node, children);
    if (tag === 'table' && node.tHead && node.classList.contains('tbl')) {
      const headings = [...node.tHead.rows[0].cells].map(cell => cell.textContent.trim());
      node.classList.add('records');
      for (const row of node.tBodies[0].rows) {
        for (const cell of row.cells) {
          const label = headings[cell.cellIndex];
          if (label && label !== 'عملیات') cell.dataset.label = label;
          else cell.classList.add('record-actions');
        }
      }
    }
    if (node.classList.contains('field')) {
      const label = node.querySelector(':scope > label:not([for])');
      const field = node.querySelector('input, textarea, select');
      if (label && field && !label.contains(field)) {
        if (!field.id) field.id = 'form-field-' + (++fieldId);
        label.htmlFor = field.id;
      }
    }
    return node;
  }

  function clear(node) {
    node.replaceChildren();
    return node;
  }

  function fa(n) {
    return Number(n || 0).toLocaleString('fa-IR');
  }

  function fmtToman(n) {
    return fa(n) + ' تومان';
  }

  // ===================== توست / مودال =====================
  function glyph(name, size = 20) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'glyph');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('width', size);
    svg.setAttribute('height', size);
    const use = document.createElementNS(ns, 'use');
    use.setAttribute('href', '/admin/static/icons.svg#' + name);
    svg.appendChild(use);
    return svg;
  }

  function mark() {
    return h('img', { class: 'brand-mark', width: '36', height: '40', src: '/admin/static/mark.svg', alt: '' });
  }

  // Kobra Toast interaction: pause on contact, swipe out or dismiss explicitly.
  let toastTimer;
  function toast(message, type) {
    const el = document.getElementById('toast');
    clearTimeout(toastTimer);
    function hide() { clearTimeout(toastTimer); el.className = 'toast'; el.inert = true; }
    let pointer = null;
    el.inert = false;
    el.className = 'toast show ' + (type === 'err' ? 'err' : type === 'ok' ? 'ok' : '');
    el.replaceChildren(glyph(type === 'err' ? 'circle-alert' : 'circle-check'), h('span', null, message),
      h('button', { type:'button', 'aria-label':'بستن پیام', onClick:hide }, glyph('x', 16)));
    let remaining = 4800, start;
    function resume() {
      if (!el.classList.contains('show') || el.matches(':hover, :focus-within') || pointer !== null || start != null) return;
      start = performance.now();
      toastTimer = setTimeout(hide, remaining);
    }
    el.onmouseenter = el.onfocusin = () => {
      if (start == null) return;
      clearTimeout(toastTimer);
      remaining -= performance.now() - start;
      start = null;
    };
    el.onmouseleave = el.onfocusout = () => queueMicrotask(resume);
    el.onpointerdown = e => {
      if (e.target.closest('button')) return;
      pointer = e.clientX; el.setPointerCapture(e.pointerId); el.onmouseenter();
    };
    el.onpointerup = e => {
      const dismiss = pointer !== null && Math.abs(e.clientX - pointer) >= 44;
      pointer = null;
      if (dismiss) hide(); else resume();
    };
    el.onpointercancel = () => { pointer = null; resume(); };
    resume();
  }

  let activeClose;
  function openModal(content, opts = {}) {
    const parentClose = activeClose;
    const root = document.getElementById('modal-root');
    const overlay = h('dialog', { class: 'modal-overlay' });
    const dialog = h('div', { class: 'modal' + (opts.wide ? ' wide' : '') }, content);
    const heading = dialog.querySelector('h2, h3');
    if (heading) {
      if (!heading.id) heading.id = 'modal-title-' + (++fieldId);
      overlay.setAttribute('aria-labelledby', heading.id);
    }
    let closed = false;
    const close = () => {
      if (closed) return;
      closed = true;
      if (activeClose === close) activeClose = parentClose;
      overlay.close();
      overlay.remove();
      if (opts.onClose) opts.onClose();
    };
    activeClose = close;
    overlay.addEventListener('cancel', e => { e.preventDefault(); close(); });
    overlay.addEventListener('mousedown', e => { if (e.target === overlay) close(); });
    overlay.appendChild(dialog);
    root.appendChild(overlay);
    overlay.showModal();
    return { close, dialog };
  }

  function confirmDialog(title, message, confirmLabel, danger) {
    return new Promise((resolve) => {
      let done = false;
      const finish = (val) => { if (!done) { done = true; resolve(val); } };
      const { close } = openModal(h('div', null,
        h('h3', { text: title }),
        h('p', { class: 'muted', style: { whiteSpace: 'pre-line' } }, message),
        h('div', { class: 'modal-actions' },
          h('button', { class: 'btn ghost', type: 'button', onClick: () => { finish(false); close(); } }, 'انصراف'),
          h('button', { class: 'btn ' + (danger ? 'danger' : ''), type: 'button', onClick: () => { finish(true); close(); } }, confirmLabel || 'تایید')
        )
      ), { onClose: () => finish(false) });
    });
  }

  // ===================== API =====================
  async function api(path, opts) {
    opts = opts || {};
    const method = opts.method || 'GET';
    const headers = { Accept: 'application/json' };
    let body;
    if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(opts.body);
    }
    if (method !== 'GET' && state.csrf) headers['X-CSRF-Token'] = state.csrf;

    let res;
    try {
      res = await fetch('/admin/api' + path, { method, headers, body, credentials: 'same-origin' });
    } catch (e) {
      throw new Error('امکان ارتباط با سرور وجود ندارد.');
    }
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }

    if (!res.ok) {
      const err = new Error((data && data.error) || ('خطای سرور (' + res.status + ')'));
      err.status = res.status;
      err.fields = (data && data.fields) || {};
      if (res.status === 401 && !opts.noAuthHandler) showAuth();
      throw err;
    }
    return data || {};
  }

  async function apiUpload(path, formData) {
    const headers = { Accept: 'application/json' };
    if (state.csrf) headers['X-CSRF-Token'] = state.csrf;
    let res;
    try {
      res = await fetch('/admin/api' + path, { method: 'POST', headers, body: formData, credentials: 'same-origin' });
    } catch (e) {
      throw new Error('امکان ارتباط با سرور وجود ندارد.');
    }
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      const err = new Error((data && data.error) || ('خطای سرور (' + res.status + ')'));
      err.status = res.status;
      err.fields = (data && data.fields) || {};
      if (res.status === 401) showAuth();
      throw err;
    }
    return data || {};
  }

  function makeThemeToggle(className) {
    const icon = h('span', { class: 'theme-icon', 'aria-hidden': 'true' });
    const text = h('span', { class: 'theme-label' }, 'خودکار');
    const btn = h('button', {
      class: className || 'btn ghost sm theme-toggle',
      type: 'button',
      title: 'تغییر پوسته (خودکار / روشن / تیره)',
      'aria-label': 'تغییر پوسته پنل',
      onClick: (e) => {
        e.stopPropagation();
        if (window.AdminTheme) window.AdminTheme.cycleMode();
      },
    }, icon, text);
    const sync = () => {
      const mode = window.AdminTheme ? window.AdminTheme.getMode() : 'auto';
      const labels = { auto: 'خودکار', light: 'روشن', dark: 'تیره' };
      const icons = { auto: 'monitor', light: 'sun', dark: 'moon' };
      icon.replaceChildren(glyph(icons[mode] || icons.auto, 18));
      btn.setAttribute('aria-label', 'تغییر پوسته پنل، ' + labels[mode]);
      text.textContent = labels[mode] || labels.auto;
      const resolved = window.AdminTheme ? window.AdminTheme.getResolved() : 'light';
      btn.title = 'پوسته: ' + (labels[mode] || labels.auto) + ' — کلیک برای تغییر (اکنون ' + (resolved === 'dark' ? 'تیره' : 'روشن') + ')';
    };
    const onTheme = () => {
      if (!btn.isConnected) {
        window.removeEventListener('admin-theme-change', onTheme);
        return;
      }
      sync();
    };
    window.addEventListener('admin-theme-change', onTheme);
    sync();
    return btn;
  }

  // ===================== ورود / راه‌اندازی اولیه =====================
  async function showAuth() {
    state.user = null;
    try {
      const status = await api('/auth/status', { noAuthHandler: true });
      state.csrf = status.csrf_token;
      state.setupRequired = status.setup_required;
      state.setupTokenRequired = status.setup_token_required;
    } catch (e) { /* فرم ورود با توکن قبلی نمایش داده می‌شود */ }
    renderAuth();
  }

  function renderAuth() {
    while (activeClose) activeClose();
    const isSetup = !!state.setupRequired;
    const errBox = h('div', { class: 'error-box hidden', role: 'alert', style: { marginBottom: '12px' } });
    const showErr = (msg) => { errBox.textContent = msg; errBox.classList.remove('hidden'); };
    const hideErr = () => errBox.classList.add('hidden');

    const username = h('input', { class: 'input', id: 'auth-username', type: 'text', autocomplete: 'username', placeholder: 'admin', dir: 'ltr', required: true });
    const password = h('input', { class: 'input', id: 'auth-password', type: 'password', autocomplete: isSetup ? 'new-password' : 'current-password', required: true });
    const confirm = isSetup ? h('input', { class: 'input', id: 'auth-confirm', type: 'password', autocomplete: 'new-password', required: true }) : null;
    const setupToken = (isSetup && state.setupTokenRequired) ? h('input', { class: 'input', id: 'auth-setup-token', type: 'password', autocomplete: 'off', dir: 'ltr' }) : null;
    const submit = h('button', { class: 'btn block beam', type: 'submit' }, isSetup ? 'ساخت حساب و ورود' : 'ورود به پنل');

    const form = h('form', {
      onSubmit: async (e) => {
        e.preventDefault();
        hideErr();
        const u = username.value.trim();
        const p = password.value;
        if (!u || !p) { showErr('نام کاربری و رمز عبور را وارد کنید.'); return; }
        if (isSetup) {
          if (p.length < 8) { showErr('رمز عبور باید حداقل ۸ نویسه باشد.'); return; }
          if (p !== confirm.value) { showErr('تکرار رمز عبور مطابقت ندارد.'); return; }
          if (setupToken && !setupToken.value) { showErr('کد راه‌اندازی را وارد کنید.'); return; }
        }
        submit.disabled = true;
        submit.setAttribute('aria-busy', 'true');
        try {
          const body = { username: u, password: p };
          if (isSetup && setupToken) body.setup_token = setupToken.value;
          const data = await api(isSetup ? '/auth/setup' : '/auth/login', { method: 'POST', body, noAuthHandler: true });
          state.csrf = data.csrf_token;
          state.user = data.username;
          state.setupRequired = false;
          if (isSetup) toast('حساب مدیریت ساخته شد. خوش آمدید!', 'ok');
          await enterApp();
        } catch (err) {
          const firstField = err.fields && Object.values(err.fields)[0];
          showErr(firstField || err.message || 'خطا در ورود');
          submit.disabled = false;
          submit.removeAttribute('aria-busy');
        }
      },
    },
      h('div', { class: 'field' }, h('label', { for: 'auth-username' }, 'نام کاربری'), username),
      h('div', { class: 'field' }, h('label', { for: 'auth-password' }, isSetup ? 'رمز عبور (حداقل ۸ نویسه)' : 'رمز عبور'), password),
      isSetup ? h('div', { class: 'field' }, h('label', { for: 'auth-confirm' }, 'تکرار رمز عبور'), confirm) : null,
      setupToken ? h('div', { class: 'field' }, h('label', { for: 'auth-setup-token' }, 'کد راه‌اندازی اولیه (ADMIN_SETUP_TOKEN)'), setupToken) : null,
      errBox,
      submit
    );

    const card = h('div', { class: 'auth-card' },
      h('div', { class: 'auth-logo' }, mark()),
      h('h1', null, isSetup ? 'راه‌اندازی اولیه پنل مدیریت' : 'ورود به پنل مدیریت'),
      h('p', { class: 'sub' }, isSetup
        ? 'هیچ حساب مدیری وجود ندارد. اولین حساب مدیریت را با نام کاربری و رمز عبور قوی بسازید.'
        : 'ربات فروش VPN — مدیریت منو، متن‌ها، کاربران، سفارش‌ها و پلن‌ها'),
      form
    );
    document.getElementById('app').replaceChildren(h('div', { class: 'auth-wrap' }, makeThemeToggle('theme-fab'), card, h('div', {class:'auth-art', 'aria-hidden':'true'})));
    if (!compact.matches) username.focus({preventScroll: true});
  }

  async function enterApp() {
    if (!state.meta) state.meta = await api('/meta');
    renderShell();
    await switchTab(viewFromHash(), false);
  }

  async function logout() {
    try { await api('/auth/logout', { method: 'POST', body: {} }); } catch (e) { /* ignore */ }
    toast('از پنل خارج شدید.', 'ok');
    await showAuth();
  }

  // ===================== پوسته اصلی =====================
  const compact = window.matchMedia('(max-width: 60rem)');
  const tabById = new Map(TABS.map(t => [t.id, t]));
  const navGroups = [
    ['مدیریت', ['overview', 'orders', 'users', 'wallet']],
    ['فروشگاه', ['plans', 'discounts']],
    ['ربات تلگرام', ['menu', 'texts', 'broadcast']],
    ['سیستم', ['panel', 'settings']],
  ];

  // BoardUI DashboardSidebar's NavItem: current page, compact label and trailing counter.
  function navItem(id) {
    const t = tabById.get(id);
    return h('button', { type: 'button', class: 'tab', dataset: { tab: id },
      'aria-label': t.label, onClick: () => switchTab(id) },
      glyph(t.icon), h('span', { class: 'tab-label' }, t.label),
      id === 'orders' ? h('span', { class: 'count', id: 'todo-count', hidden: true }) : null);
  }

  function setNavigation(open) {
    const shell = document.querySelector('.workspace');
    if (!shell) return;
    const mobile = compact.matches;
    const nav = document.getElementById('tabs');
    shell.classList.toggle('drawer-open', mobile && open);
    shell.classList.toggle('condensed', !mobile && !open);
    nav.inert = mobile && !open;
    const trigger = document.getElementById('nav-toggle');
    trigger.setAttribute('aria-expanded', String(open));
    trigger.setAttribute('aria-label', open ? 'جمع کردن منو' : 'باز کردن منو');
    trigger.replaceChildren(glyph(mobile ? 'menu' : open ? 'panel-right-close' : 'panel-right-open'));
    nav.querySelectorAll('.tab').forEach(b => b.title = !open && !mobile ? b.getAttribute('aria-label') : '');
    shell.querySelector('.stage').inert = mobile && open;
    if (mobile && open) nav.querySelector('.tab.active')?.focus();
  }

  function dismissNavigation() {
    if (!document.querySelector('.drawer-open')) return;
    setNavigation(false);
    document.getElementById('nav-toggle').focus();
  }

  compact.addEventListener('change', () => setNavigation(!compact.matches));
  document.addEventListener('keydown', (event) => {
    if (!document.querySelector('.workspace') || document.querySelector('.modal')) return;
    if (event.key === 'Escape') {
      dismissNavigation();
      const account = document.querySelector('.account[open], .quick-info[open]');
      if (account) { account.open = false; account.querySelector('summary').focus(); }
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      dismissNavigation();
      const lookup = document.getElementById('user-lookup');
      lookup.focus();
      lookup.select();
    }
  });
  document.addEventListener('click', (event) => {
    const account = document.querySelector('.account[open]');
    if (account && !account.contains(event.target)) account.open = false;
    const help = document.querySelector('.quick-info[open]');
    if (help && !help.contains(event.target)) help.open = false;
  });

  function renderShell() {
    const toggle = h('button', { type: 'button', id: 'nav-toggle', class: 'icon-btn', 'aria-controls': 'tabs',
      onClick: () => setNavigation(toggle.getAttribute('aria-expanded') !== 'true') });
    const search = h('input', { id: 'user-lookup', type: 'search', placeholder: 'جستجوی کاربر یا شناسه…',
      'aria-label': 'جستجوی کاربر یا شناسه', 'aria-keyshortcuts': 'Control+k Meta+k', autocomplete: 'off' });
    const account = h('details', { class: 'account' },
      h('summary', { 'aria-label': 'حساب ' + state.user },
        h('span', { class: 'avatar self', 'aria-hidden': 'true' }, Array.from(state.user || 'م')[0].toUpperCase()),
        h('bdi', null, state.user), glyph('chevron-down', 16)),
      h('div', { class: 'account-options' },
        h('button', { type: 'button', onClick: () => { account.open = false; account.querySelector('summary').focus(); openPasswordModal(); } }, glyph('key-round'), 'تغییر رمز'),
        h('button', { type: 'button', onClick: logout }, glyph('log-out'), 'خروج')));
    const rail = h('nav', { class: 'tabs', id: 'tabs', 'aria-label': 'بخش‌های پنل' },
      h('div', { class: 'brand' }, mark(), h('div', { class: 'brand-name' },
        h('strong', null, 'پنل مدیریت ربات VPN'), h('small', { dir: 'ltr' }, 'VPN Bot Admin Panel')),
        h('button', { class: 'icon-btn drawer-close', 'aria-label': 'بستن منو', type: 'button', onClick: dismissNavigation }, glyph('x'))),
      h('div', { class: 'rail-scroll' }, navGroups.map(([name, ids]) =>
        h('div', { class: 'nav-group', role: 'group', 'aria-label': name },
          h('div', { class: 'nav-name' }, name), ids.map(navItem)))));
    const bar = h('header', { class: 'topbar' },
      toggle, h('span', { class: 'separator', 'aria-hidden': 'true' }),
      h('form', { class: 'lookup', role: 'search', onSubmit: e => {
        e.preventDefault();
        state.users.q = search.value.trim().replace(/^@/, '').replace(/[۰-۹]/g, d => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d));
        state.users.page = 1;
        search.value = '';
        switchTab('users');
      } }, glyph('search'), search, h('kbd', { dir: 'ltr' }, navigator.platform.includes('Mac') ? '⌘ K' : 'Ctrl K')),
      h('div', { class: 'top-actions' }, makeThemeToggle(), h('span', { class: 'separator', 'aria-hidden': 'true' }), account));
    document.getElementById('app').replaceChildren(
      h('div', { class: 'workspace' },
        h('button', { class: 'backdrop', type: 'button', tabIndex: '-1', 'aria-label': 'بستن منو', onClick: dismissNavigation }), rail,
        h('div', { class: 'stage' }, bar,
          h('div', { class: 'page' },
            h('div', { class: 'page-title' }, h('h1', { id: 'view-title', tabindex: '-1' }),
              h('div', { class: 'date-tools' }, glyph('calendar-days', 17), h('span', { id: 'today' }),
                h('button', { type: 'button', class: 'icon-btn refresh', 'aria-label': 'به‌روزرسانی داشبورد', title: 'به‌روزرسانی داشبورد', onClick: () => switchTab('overview') }, glyph('refresh-cw', 16)))),
            h('main', { class: 'content', id: 'content', 'aria-labelledby': 'view-title' })))));
    setNavigation(!compact.matches);
  }

  function loading() {
    return h('div', { class: 'loading ui-sklc-loading', role: 'status', 'aria-busy': 'true', 'aria-label': 'در حال بارگذاری' },
      [1,2,3,4,5].map(() => h('span', { class: 'ui-sklc', 'aria-hidden': 'true' })));
  }

  function openOrders(type = '', status = '') {
    Object.assign(state.txs, { page: 1, type, status });
    switchTab('orders');
  }

  function selectedView(id) {
    dismissNavigation();
    const account = document.querySelector('.account');
    if (account) account.open = false;
    document.getElementById('view-title').textContent = tabById.get(id).label;
    document.getElementById('today').textContent = new Intl.DateTimeFormat('fa-IR', {
      weekday: 'long', year: 'numeric', month: 'long', day: 'numeric'
    }).format(new Date());
    document.querySelector('.refresh').hidden = id !== 'overview';
    document.querySelectorAll('#tabs .tab').forEach(b => {
      const selected = b.dataset.tab === id;
      b.classList.toggle('active', selected);
      if (selected) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    window.scrollTo(0, 0);
  }

  function viewFromHash() {
    const [id, filter] = location.hash.slice(1).split('?');
    if (id === 'orders') {
      const params = new URLSearchParams(filter);
      const type = params.get('type'), status = params.get('status');
      state.txs.type = Object.hasOwn(TX_TYPE_LABEL, type) ? type : '';
      state.txs.status = Object.hasOwn(TX_STATUS_LABEL, status) ? status : '';
      state.txs.page = Math.max(1, Math.min(100000, parseInt(params.get('page'), 10) || 1));
    }
    return tabById.has(id) ? id : 'overview';
  }
  window.addEventListener('hashchange', () => {
    if (document.querySelector('.workspace')) switchTab(viewFromHash(), false);
  });

  async function switchTab(id, push = true) {
    if (!tabById.has(id)) return;
    if (push && location.hash !== '#' + id) history.pushState(null, '', '#' + id);
    while (activeClose) activeClose();
    selectedView(id);
    state.tab = id;
    if (id !== 'overview') document.getElementById('todo-count').hidden = true;
    if (state.broadcastPollTimer) {
      clearTimeout(state.broadcastPollTimer);
      state.broadcastPollTimer = null;
    }
    // Each navigation owns its response; a slow request can't replace a later view.
    const previous = document.getElementById('content');
    if (!previous) return;
    const content = previous.cloneNode(false);
    content.dataset.view = id;
    content.appendChild(loading());
    previous.replaceWith(content);
    try {
      if (id === 'overview') await renderOverview(content);
      else if (id === 'menu') await renderMenuTab(content);
      else if (id === 'texts') await renderTextsTab(content);
      else if (id === 'users') await renderUsersTab(content);
      else if (id === 'orders') await renderOrdersTab(content);
      else if (id === 'wallet') await renderWalletTab(content);
      else if (id === 'plans') await renderPlansTab(content);
      else if (id === 'discounts') await renderDiscountsTab(content);
      else if (id === 'broadcast') await renderBroadcastsTab(content);
      else if (id === 'settings') await renderSettingsTab(content);
      else if (id === 'panel') await renderPanelTab(content);
    } catch (err) {
      if (err.status === 401) return;
      if (!content.isConnected) return;
      clear(content).appendChild(h('div', { class: 'error-box', role:'alert' }, 'خطا در بارگذاری: ' + err.message,
        h('button', { type:'button', class:'btn ghost sm', onClick: () => switchTab(id) }, 'تلاش دوباره')));
    }
  }

  function openPasswordModal() {
    const cur = h('input', { class: 'input', type: 'password', autocomplete: 'current-password', dir: 'ltr' });
    const nw = h('input', { class: 'input', type: 'password', autocomplete: 'new-password', dir: 'ltr' });
    const cf = h('input', { class: 'input', type: 'password', autocomplete: 'new-password', dir: 'ltr' });
    const errBox = h('div', { class: 'error-box hidden', style: { marginBottom: '10px' } });
    const show = (m) => { errBox.textContent = m; errBox.classList.remove('hidden'); };
    const saveBtn = h('button', {
      class: 'btn', type: 'button', onClick: async () => {
        errBox.classList.add('hidden');
        if (!cur.value || !nw.value) { show('همه فیلدها را پر کنید.'); return; }
        if (nw.value.length < 8) { show('رمز جدید باید حداقل ۸ نویسه باشد.'); return; }
        if (nw.value !== cf.value) { show('تکرار رمز جدید مطابقت ندارد.'); return; }
        saveBtn.disabled = true;
        try {
          const res = await api('/auth/change-password', { method: 'POST', body: { current_password: cur.value, new_password: nw.value } });
          modal.close();
          toast(res.message || 'رمز عبور تغییر کرد.', 'ok');
          await showAuth();
        } catch (err) {
          show((err.fields && Object.values(err.fields)[0]) || err.message);
          saveBtn.disabled = false;
        }
      },
    }, 'تغییر رمز');
    const content = h('div', null,
      h('h3', null, 'تغییر رمز عبور'),
      errBox,
      h('div', { class: 'field' }, h('label', null, 'رمز عبور فعلی'), cur),
      h('div', { class: 'field' }, h('label', null, 'رمز عبور جدید (حداقل ۸ نویسه)'), nw),
      h('div', { class: 'field' }, h('label', null, 'تکرار رمز عبور جدید'), cf),
      h('div', { class: 'modal-actions' },
        h('button', { class: 'btn ghost', type: 'button', onClick: () => modal.close() }, 'انصراف'),
        saveBtn
      )
    );
    const modal = openModal(content);
  }

  // ===================== داشبورد =====================
  // Rows come from the same ledger as Orders. Filters and review links never change an order.
  function recentList(content) {
    const list = h('div', { class: 'recent-body', 'aria-live': 'polite' });
    const filters = h('div', { class: 'segments', role: 'group', 'aria-label': 'نوع تراکنش' });
    let generation = 0;
    async function show(type) {
      const token = ++generation;
      for (const button of filters.children) button.setAttribute('aria-pressed', String(button.dataset.kind === type));
      list.replaceChildren(loading());
      try {
        const data = await api('/transactions?per_page=6&page=1&type=' + type);
        if (token !== generation || !list.isConnected) return;
        if (!data.transactions.length) {
          list.replaceChildren(h('div', { class: 'empty' }, glyph('inbox', 28), 'هنوز تراکنشی ثبت نشده است.'));
          return;
        }
        const rows = data.transactions.map(t => {
          const user = t.first_name || t.username || String(t.user_id);
          const typeText = t.type === 'purchase' ? t.plan_title || t.plan_key || TX_TYPE_LABEL.purchase : TX_TYPE_LABEL.charge;
          const date = new Date(t.created_at.replace(' ', 'T') + 'Z');
          const dateText = Number.isFinite(date.getTime()) ? date.toLocaleString('fa-IR', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }) : t.created_at;
          const who = h('button', { type: 'button', class: 'person', onClick: () => openUserModal(t.user_id, content),
            'aria-label': 'جزئیات کاربر ' + user, title: user },
            h('span', { class: 'avatar tone-' + (t.user_id % 5), 'aria-hidden': 'true' }, Array.from(user)[0]),
            h('span', { class: 'person-details' }, h('bdi', null, user), h('small', { dir: 'ltr' }, '#' + fa(t.id))));
          const amount = t.type === 'charge' && !t.amount ? '—' : fa(t.amount);
          const label = { awaiting_delivery: 'در انتظار ارسال', provisioned: 'تحویل شده', pending: 'در انتظار تأیید',
            approved: t.type === 'charge' ? 'تأیید شده' : 'در حال پردازش', failed: 'ناموفق' }[t.status] || TX_STATUS_LABEL[t.status] || t.status;
          const status = txStatusBadge(t.status);
          status.textContent = label;
          if (t.type === 'purchase' && t.status === 'approved') status.className = 'badge blue';
          const symbol = status.classList.contains('green') ? 'circle-check' : status.classList.contains('red') ? 'circle-x' : 'clock-3';
          status.prepend(glyph(symbol, 14));
          return h('tr', null, h('td', null, who), h('td', { class: 'recent-type' }, h('bdi', null, typeText)),
            h('td', { class: 'recent-amount' + (amount === '—' ? ' unpriced' : '') }, amount), h('td', { class: 'recent-state', title: TX_STATUS_LABEL[t.status] }, status),
            h('td', { class: 'recent-time' }, dateText));
        });
        list.replaceChildren(h('table', { class: 'ledger', 'aria-label': 'آخرین تراکنش‌ها' },
          h('thead', null, h('tr', null, ['کاربر / سفارش','شرح','مبلغ (تومان)','وضعیت','زمان'].map(x => h('th', {scope:'col'}, x)))),
          h('tbody', null, rows)));
      } catch (error) {
        if (!list.isConnected || token !== generation) return;
        list.replaceChildren(h('div', { class:'empty' }, error.message,
          h('button', { class:'btn ghost sm', type:'button', onClick: () => show(type) }, 'تلاش دوباره')));
      }
    }
    for (const [value, label] of [['','همه'],['purchase','خرید'],['charge','شارژ']]) {
      filters.appendChild(h('button', { type:'button', dataset:{ kind:value }, onClick: () => show(value) }, label));
    }
    const section = h('section', { class: 'card recent' },
      h('div', { class: 'block-head' }, h('h2', null, 'آخرین تراکنش‌ها'), filters), list,
      h('button', { class:'see-all', type:'button', onClick: () => openOrders(filters.querySelector('[aria-pressed=true]').dataset.kind) },
        'مشاهده همه تراکنش‌ها', glyph('arrow-left', 16)));
    show('');
    return section;
  }

  function renderStats(stats) {
    const metric = (name, label, value, caption, href) => h('a', { class:'metric stat', href },
      h('span', { class:'stat-line' }, glyph(name, 19), label, glyph('arrow-up-left', 16)),
      h('strong', { class:'val' }, fa(value)), h('span', { class:'stat-caption' }, caption));
    const people = [h('span', { class:'stat' }, fa(stats.active_users) + ' فعال'),
      h('span', { class:'stat' }, fa(stats.banned_users) + ' مسدود')];
    return h('div', {class:'stats-grid'},
      h('a', { class:'metric stat vault', href:'#wallet' },
        h('span', { class: 'stat-line' }, glyph('wallet', 20), 'مجموع موجودی کیف پول‌ها'),
        h('strong', { class:'val' }, h('bdi', null, fa(stats.total_wallet_sum)), h('small', null, 'تومان')),
        h('span', { class:'stat-caption' }, 'دفتر کیف پول', glyph('chevron-left', 16))),
      metric('users', 'کل کاربران', stats.total_users, people, '#users'),
      metric('package-check', 'خریدهای موفق', stats.successful_purchases, 'مشاهده خریدها', '#orders?type=purchase'),
      metric('credit-card', 'شارژهای تاییدشده', stats.successful_charges, 'مشاهده شارژها', '#orders?type=charge&status=approved'));
  }

  function reviewQueue(stats) {
    const items = [
      ['file-clock','فیش‌های در انتظار تایید',stats.pending_charges,'charge','pending','amber'],
      ['package','سفارش‌های در انتظار کانفیگ',stats.pending_purchases,'purchase','awaiting_delivery','blue'],
      ['triangle-alert','ساخت کانفیگ ناموفق',stats.failed_purchases,'purchase','failed','red'],
    ];
    const total = items.reduce((sum, item) => sum + item[2], 0);
    const count = document.getElementById('todo-count');
    count.hidden = !total;
    count.textContent = fa(total);
    count.title = fa(total) + ' مورد نیازمند بررسی';
    return h('section', { class:'card queue' }, h('div', { class:'block-head' }, h('h2', null, 'نیازمند بررسی'),
      h('span', { class:'queue-count' }, fa(total) + ' مورد')),
      items.map(([name, label, value, type, status, tone]) => h('a', { class:'queue-row stat ' + tone,
        href: '#orders?type=' + type + '&status=' + status }, glyph(name, 19), h('span', null, label),
        h('strong', null, fa(value)), glyph('chevron-left', 16))));
  }

  async function renderOverview(content) {
    const stats = await api('/overview');
    if (state.tab !== 'overview' || !content.isConnected) return;
    const shortcuts = [['menu','مدیریت منو'],['texts','ویرایش متن‌ها'],['users','کاربران'],['orders','سفارش‌ها'],['plans','پلن‌ها'],['panel','پنل PasarGuard']];
    const tools = h('section', {class:'card shortcuts'},
      h('div', {class:'block-head'}, h('h2', null, 'دسترسی سریع'),
        h('details', {class:'quick-info'}, h('summary', {'aria-label':'راهنمای مدیریت زنده ربات'}, glyph('circle-help')),
          h('div', {class:'quick-note'}, h('h3', null, 'مدیریت زنده ربات'),
            h('p', null, 'هر تغییری که در بخش «منو و دکمه‌ها» یا «متن‌ها» ذخیره کنید، بلافاصله (بدون ری‌استارت) در ربات اعمال می‌شود. ' +
              'منو به‌صورت درختی و در همه سطوح (زیرمنوها، دسته‌های پلن، صفحه تأیید خرید و ...) قابل ویرایش است و پلن‌های فروش از بخش «پلن‌ها» مدیریت می‌شوند.')))),
      h('div', {class:'quick-grid'}, shortcuts.map(([id, label]) =>
        h('button', {type:'button', onClick: () => switchTab(id)}, glyph(tabById.get(id).icon, 18), label))));
    content.replaceChildren(renderStats(stats), h('div', {class:'desk'}, recentList(content),
      h('div', {class:'overview-side'}, reviewQueue(stats), tools)));
  }

  // ===================== منوی داینامیک (درخت کامل) =====================
  function colorInfo(key) {
    const colors = (state.meta && state.meta.colors) || [];
    return colors.find((c) => c.key === key) || { key: 'default', kind: 'default', label: 'پیش‌فرض' };
  }

  function colorRender(key) {
    const info = colorInfo(key);
    if (info.kind === 'native') {
      if (state.meta && state.meta.native_style_enabled) return { native: info.native, emoji: '' };
      return { native: null, emoji: info.emoji || '' };
    }
    if (info.kind === 'emoji') return { native: null, emoji: info.emoji || '' };
    return { native: null, emoji: '' };
  }

  function displayLabel(item) {
    const r = colorRender(item.color);
    return ((r.emoji ? r.emoji + ' ' : '') + (item.label || '')).trim();
  }

  function renderPlaceholders(tpl, extra) {
    const ctx = Object.assign({}, (state.meta && state.meta.preview_context) || {}, { first_name: 'کاربر' }, extra || {});
    return String(tpl || '').replace(/\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g, (m, k) => (k in ctx ? String(ctx[k]) : m));
  }

  function itemById(id) {
    return state.menuItems.find((i) => i.id === id) || null;
  }

  function childrenOf(parentId) {
    const pid = parentId === undefined ? null : parentId;
    return state.menuItems
      .filter((i) => (i.parent_id === null || i.parent_id === undefined ? null : i.parent_id) === pid)
      .slice()
      .sort((a, b) => (a.sort_order - b.sort_order) || (a.id - b.id));
  }

  function descendantsOf(id) {
    const result = [];
    const stack = [id];
    while (stack.length) {
      const cur = stack.pop();
      state.menuItems.filter((i) => i.parent_id === cur).forEach((c) => { result.push(c.id); stack.push(c.id); });
    }
    return result;
  }

  function chainTo(id) {
    const path = [];
    let cur = itemById(id);
    let guard = 0;
    while (cur && guard++ < 100) {
      path.unshift(cur.id);
      cur = cur.parent_id === null || cur.parent_id === undefined ? null : itemById(cur.parent_id);
    }
    return path;
  }

  function isParentCapable(item) {
    const types = (state.meta && state.meta.parent_capable_types) || ['submenu', 'purchase_confirm'];
    return !!item && types.includes(item.action_type);
  }

  function isSystemContainer(item) {
    const types = (state.meta && state.meta.system_container_types) || ['purchase_confirm'];
    return !!item && types.includes(item.action_type);
  }

  function typeInfo(key) {
    return ((state.meta && state.meta.action_types) || []).find((t) => t.key === key) || { key: key, label: key, hint: '', creatable: true };
  }

  function planCategoryLabel(key) {
    const c = ((state.meta && state.meta.plan_categories) || []).find((x) => x.key === key);
    return c ? c.label : key;
  }

  function builtinLabel(key) {
    const a = ((state.meta && state.meta.builtin_actions) || []).find((x) => x.key === key);
    return a ? a.label : key;
  }

  function itemPathLabel(id) {
    const parts = chainTo(id).map((x) => itemById(x)).filter(Boolean).map((i) => i.label);
    return ['منوی اصلی'].concat(parts).join(' › ');
  }

  function shortTypeBadge(item) {
    const t = item.action_type;
    if (t === 'text') return 'متن پاسخ';
    if (t === 'submenu') return 'زیرمنو';
    if (t === 'builtin') return 'اکشن داخلی';
    if (t === 'plan_list') return 'دسته پلن';
    if (t === 'goto') return 'پرش به منو';
    if (t === 'url') return 'لینک';
    if (t === 'webapp') return 'وب‌اپ';
    if (t === 'confirm_purchase') return 'تأیید خرید';
    if (t === 'discount_code') return 'کد تخفیف';
    if (t === 'wallet_topup') return 'شارژ از کمبود';
    if (t === 'custom_volume') return 'حجم دلخواه';
    if (t === 'purchase_confirm') return 'صفحه سیستمی';
    return t;
  }

  function gotoLabel(item) {
    const target = parseInt(String(item.action_key || '0'), 10) || 0;
    if (target <= 0) return 'منوی اصلی';
    const dest = itemById(target);
    return dest ? dest.label : ('#' + target);
  }

  function draftFor(item) {
    const ed = state.menuEditor;
    if (ed && ed.id && item && ed.id === item.id) return Object.assign({}, item, ed);
    return item;
  }

  function previewItemsFor(parentId) {
    const ed = state.menuEditor;
    const items = childrenOf(parentId).map(draftFor).filter((i) => (i.parent_id ?? null) === parentId);
    if (ed && (ed.parent_id ?? null) === parentId && !items.some((i) => i.id === ed.id)) {
      items.push({ ...ed, id: ed.id || 'draft' });
    }
    return items;
  }

  function effectiveBackTarget(parentId) {
    if (parentId === null || parentId === undefined) return 0;
    const parent = itemById(parentId);
    if (parent && parent.action_type === 'purchase_confirm') {
      return parent.parent_id === null || parent.parent_id === undefined ? 0 : parent.parent_id;
    }
    return parentId;
  }

  function activeFlowContainer() {
    return state.menuItems.map(draftFor).find((i) => i.action_type === 'purchase_confirm' && i.is_active) || null;
  }

  function itemBuildable(item) {
    if (!item) return false;
    const t = item.action_type;
    if (t === 'purchase_confirm') return false;
    if (t === 'builtin') return !!item.action_key && ((state.meta.builtin_actions) || []).some((a) => a.key === item.action_key);
    if (t === 'url') return !!(item.url && item.url.trim());
    if (t === 'webapp') {
      const url = (item.url || '').trim();
      if (url) return url.indexOf('https://') === 0;
      return !!(state.meta && state.meta.webapp_configured);
    }
    if (t === 'plan_list') return true;
    if (t === 'goto') return true;
    if (t === 'confirm_purchase') return true;
    if (t === 'discount_code') return true;
    if (t === 'wallet_topup') return true;
    if (t === 'custom_volume') return true;
    return t === 'text' || t === 'submenu';
  }

  function previewPathForEditing(ed) {
    if (!ed) return [];
    if (ed.id && ed.action_type === 'purchase_confirm') return chainTo(ed.id);
    if (ed.parent_id !== null && ed.parent_id !== undefined) {
      if (itemById(ed.parent_id)) return chainTo(ed.parent_id);
      return [];
    }
    return [];
  }

  async function refreshMenuItems() {
    const data = await api('/menu');
    state.menuItems = data.items || [];
  }

  async function renderMenuTab(content) {
    const [menuData, plansData, meta] = await Promise.all([api('/menu'), api('/plans'), api('/meta')]);
    if (state.tab !== 'menu' || !content.isConnected) return;
    state.meta = meta;
    state.menuItems = menuData.items || [];
    state.menuPlans = plansData.plans || [];
    state.menuEditor = null;
    state.previewPath = [];
    state.previewPlan = null;
    state.previewShortage = false;
    buildMenuLayout(content);
  }

  function buildMenuLayout(content) {
    const treeContainer = h('div', { id: 'menu-tree' });
    const editorContainer = h('div', { id: 'menu-editor' });
    const previewPathEl = h('div', { class: 'preview-path', id: 'preview-path' });
    const previewControls = h('div', { class: 'preview-controls', id: 'preview-controls' });
    const previewContainer = h('div', { id: 'preview-chat', class: 'phone-chat' });
    const previewNote = h('div', { class: 'preview-note', id: 'preview-note' });
    state._menuUI = { treeContainer, editorContainer, previewPathEl, previewControls, previewContainer, previewNote };

    content.replaceChildren(
      h('div', { class: 'menu-layout' },
        h('section', { class: 'card' },
          h('div', { class: 'card-head' },
            h('h2', null, 'ساختار منو'),
            h('button', { class: 'btn sm', type: 'button', onClick: () => openItemEditor(null, null) }, glyph('plus', 16), 'افزودن گزینه')
          ),
          h('p', { class: 'hint' },
            'همه سطوح منو این‌جا قابل مدیریت هستند: روی هر گزینه کلیک کنید تا ویرایش شود، با دکمه ＋ زیرگزینه اضافه کنید، با کشیدن (Drag & Drop) یا دکمه‌های ↑ ↓ ترتیب را تغییر دهید. در پیش‌نمایش تلفن نیز می‌توانید با کلیک روی دکمه‌ها در زیرمنوها حرکت کنید.'
          ),
          treeContainer
        ),
        h('div', { class: 'menu-side' },
          h('section', { class: 'card' }, h('h3', null, 'ویرایش گزینه'), editorContainer),
          h('section', { class: 'card' },
            h('h3', null, 'پیش‌نمایش زنده تلگرام (تعاملی)'),
            previewPathEl,
            previewControls,
            h('div', { class: 'phone' },
              h('div', { class: 'phone-top' },
                h('div', { class: 'phone-avatar' }, glyph('bot', 18)),
                h('div', null, h('strong', null, 'ربات VPN'), h('small', null, 'bot'))
              ),
              previewContainer
            ),
            previewNote
          )
        )
      )
    );
    renderTree();
    renderEditor();
    renderPreview();
  }

  function clearDropClasses() {
    document.querySelectorAll('.tree-row.drop-before, .tree-row.drop-after').forEach((el) => {
      el.classList.remove('drop-before', 'drop-after');
    });
  }

  function renderTree() {
    const ui = state._menuUI;
    if (!ui) return;
    clear(ui.treeContainer);
    renderTreeLevel(ui.treeContainer, null, 0);
  }

  function renderTreeLevel(container, parentId, depth) {
    const items = childrenOf(parentId);
    if (!items.length && depth === 0) {
      container.appendChild(h('div', { class: 'empty' }, 'هنوز گزینه‌ای در منوی اصلی نیست. از دکمه «افزودن گزینه» استفاده کنید.'));
      return;
    }
    items.forEach((item, idx) => container.appendChild(buildTreeNode(item, idx, items, depth)));
  }

  function buildTreeNode(item, idx, siblings, depth) {
    const ed = state.menuEditor;
    const isEditing = ed && ed.id === item.id;
    const eff = isEditing ? Object.assign({}, item, ed) : item;
    const system = item.action_type === 'purchase_confirm';

    const row = h('div', {
      class: 'tree-row' + (item.is_active ? '' : ' inactive') + (isEditing ? ' selected' : '') + (system ? ' system-node' : ''),
      draggable: true,
      dataset: { id: String(item.id), parent: String(item.parent_id === null || item.parent_id === undefined ? 0 : item.parent_id) },
    });

    row.addEventListener('dragstart', (e) => {
      state.drag = { id: item.id, parentId: item.parent_id === undefined ? null : item.parent_id };
      state.dropTarget = null;
      e.dataTransfer.effectAllowed = 'move';
      try { e.dataTransfer.setData('text/plain', String(item.id)); } catch (_) {}
      row.classList.add('dragging');
      e.stopPropagation();
    });
    row.addEventListener('dragend', () => {
      state.drag = null;
      state.dropTarget = null;
      clearDropClasses();
      row.classList.remove('dragging');
    });
    row.addEventListener('dragover', (e) => {
      const drag = state.drag;
      if (!drag) return;
      const targetParent = item.parent_id === undefined ? null : item.parent_id;
      if (drag.parentId !== targetParent || drag.id === item.id) return;
      e.preventDefault();
      e.stopPropagation();
      clearDropClasses();
      const rect = row.getBoundingClientRect();
      const before = e.clientY < rect.top + rect.height / 2;
      row.classList.add(before ? 'drop-before' : 'drop-after');
      state.dropTarget = { id: item.id, before };
    });
    row.addEventListener('drop', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      const drag = state.drag;
      const target = state.dropTarget;
      clearDropClasses();
      row.classList.remove('dragging');
      if (!drag || !target || drag.id === target.id) return;
      const parentId = item.parent_id === undefined ? null : item.parent_id;
      if (drag.parentId !== parentId) return;
      const ids = childrenOf(parentId).map((i) => i.id).filter((id) => id !== drag.id);
      let insertAt = ids.indexOf(target.id);
      if (insertAt < 0) insertAt = ids.length;
      if (!target.before) insertAt += 1;
      ids.splice(insertAt, 0, drag.id);
      state.drag = null;
      state.dropTarget = null;
      await applyMenuOrder(parentId, ids);
    });
    row.addEventListener('click', (e) => {
      if (e.target.closest('button')) return;
      openItemEditor(item);
    });

    const upBtn = h('button', {
      class: 'icon-btn', type: 'button', title: 'انتقال به بالا', 'aria-label': 'انتقال به بالا', disabled: idx === 0,
      onClick: (e) => { e.stopPropagation(); moveItem(item, -1); },
    }, glyph('arrow-up', 16));
    const downBtn = h('button', {
      class: 'icon-btn', type: 'button', title: 'انتقال به پایین', 'aria-label': 'انتقال به پایین', disabled: idx === siblings.length - 1,
      onClick: (e) => { e.stopPropagation(); moveItem(item, 1); },
    }, glyph('arrow-down', 16));
    const editBtn = h('button', {
      class: 'icon-btn', type: 'button', title: 'ویرایش', 'aria-label': 'ویرایش',
      onClick: (e) => { e.stopPropagation(); openItemEditor(item); },
    }, glyph('pencil', 16));
    const addChildBtn = isParentCapable(item)
      ? h('button', {
          class: 'icon-btn', type: 'button',
          title: system ? 'افزودن دکمه به صفحه تأیید خرید' : 'افزودن زیرگزینه',
          'aria-label': system ? 'افزودن دکمه به صفحه تأیید خرید' : 'افزودن زیرگزینه',
          onClick: (e) => { e.stopPropagation(); openItemEditor(null, item.id); },
        }, glyph('plus', 16))
      : null;
    const plansBtn = item.action_type === 'plan_list'
      ? h('button', {
          class: 'icon-btn', type: 'button', title: 'مدیریت پلن‌های این دسته (تب پلن‌ها)', 'aria-label': 'مدیریت پلن‌ها',
          onClick: (e) => { e.stopPropagation(); switchTab('plans'); },
        }, glyph('package', 16))
      : null;
    const delBtn = system
      ? null
      : h('button', {
          class: 'icon-btn danger', type: 'button', title: 'حذف', 'aria-label': 'حذف',
          onClick: (e) => { e.stopPropagation(); deleteMenuItem(item); },
        }, glyph('x', 16));

    const mainEl = h('div', { class: 'tree-main' });
    if (system) {
      mainEl.appendChild(h('span', { class: 'tree-label' }, eff.label));
      mainEl.appendChild(h('span', { class: 'badge amber' }, 'صفحه سیستمی'));
      mainEl.appendChild(h('span', { class: 'badge' }, 'فقط دکمه‌های داخلش در ربات دیده می‌شوند'));
    } else {
      mainEl.appendChild(h('span', { class: 'tree-label' }, displayLabel(eff)));
      mainEl.appendChild(h('span', { class: 'badge blue' }, shortTypeBadge(eff)));
      if (eff.action_type === 'builtin') mainEl.appendChild(h('span', { class: 'badge purple mono' }, eff.action_key || ''));
      if (eff.action_type === 'plan_list') mainEl.appendChild(h('span', { class: 'badge amber' }, planCategoryLabel(eff.action_key)));
      if (eff.action_type === 'goto') mainEl.appendChild(h('span', { class: 'badge' }, '→ ' + gotoLabel(eff)));
      if (eff.action_type === 'submenu') mainEl.appendChild(h('span', { class: 'badge amber' }, fa(item.children_count || 0) + ' زیرگزینه'));
      if (!eff.is_active) mainEl.appendChild(h('span', { class: 'badge red' }, 'غیرفعال'));
    }

    row.append(
      h('span', { class: 'drag-handle' }, '⋮⋮'),
      h('span', { class: 'color-dot c-' + (system ? 'system' : (eff.color || 'default')) }),
      mainEl,
      h('div', { class: 'tree-actions' }, upBtn, downBtn, editBtn, addChildBtn, plansBtn, delBtn)
    );

    const node = h('div', { class: 'tree-node' }, row);
    if (isParentCapable(item)) {
      const sub = h('div', { class: 'tree-children' });
      const kids = childrenOf(item.id);
      if (kids.length) renderTreeLevel(sub, item.id, depth + 1);
      else sub.appendChild(h('div', { class: 'tree-empty' },
        system ? 'هنوز دکمه‌ای در صفحه تأیید خرید نیست — با دکمه ＋ اضافه کنید'
          : 'زیرمنوی خالی — با دکمه ＋ زیرگزینه اضافه کنید'));
      node.appendChild(sub);
    }
    return node;
  }

  async function applyMenuOrder(parentId, ids) {
    const previous = state.menuItems.map((i) => Object.assign({}, i));
    ids.forEach((id, index) => {
      const it = state.menuItems.find((i) => i.id === id);
      if (it) it.sort_order = index;
    });
    renderTree();
    renderPreview();
    try {
      await api('/menu/reorder', { method: 'POST', body: { parent_id: parentId, ids } });
      toast('ترتیب جدید ذخیره شد.', 'ok');
    } catch (err) {
      state.menuItems = previous;
      renderTree();
      renderPreview();
      toast('خطا در ذخیره ترتیب: ' + err.message, 'err');
    }
  }

  async function moveItem(item, delta) {
    const parentId = item.parent_id === undefined ? null : item.parent_id;
    const siblings = childrenOf(parentId);
    const index = siblings.findIndex((s) => s.id === item.id);
    const target = index + delta;
    if (target < 0 || target >= siblings.length) return;
    const ids = siblings.map((s) => s.id);
    const tmp = ids[index];
    ids[index] = ids[target];
    ids[target] = tmp;
    await applyMenuOrder(parentId, ids);
  }

  function openItemEditor(item, presetParent) {
    if (item) {
      state.menuEditor = Object.assign({}, item);
    } else {
      state.menuEditor = {
        id: null,
        parent_id: presetParent === undefined ? null : presetParent,
        label: '',
        color: 'default',
        action_type: 'text',
        action_key: null,
        response_text: '',
        url: '',
        new_row: 1,
        is_active: 1,
      };
    }
    state.previewPlan = null;
    state.previewPath = previewPathForEditing(state.menuEditor);
    renderTree();
    renderEditor();
    renderPreview();
    const labelInput = document.getElementById('f-label');
    if (labelInput) {
      labelInput.focus();
      try { labelInput.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (e) {}
    }
  }

  function buildSwatchChip(c) {
    if (c.kind === 'native') return h('span', { class: 'chip n-' + c.native });
    if (c.kind === 'emoji') return h('span', { class: 'chip emoji-chip' }, c.emoji);
    return h('span', { class: 'chip n-default' });
  }

  function buildEditorBreadcrumb(ed) {
    const bar = h('div', { class: 'breadcrumb' });
    bar.appendChild(h('button', {
      type: 'button',
      onClick: () => { state.menuEditor = null; state.previewPath = []; state.previewPlan = null; renderTree(); renderEditor(); renderPreview(); },
    }, 'منوی اصلی'));
    let chain = [];
    if (ed.id) chain = chainTo(ed.id);
    else if (ed.parent_id !== null && ed.parent_id !== undefined) chain = chainTo(ed.parent_id);
    chain.forEach((id) => {
      const it = itemById(id);
      if (!it) return;
      bar.appendChild(h('span', { class: 'crumb-sep' }, '›'));
      if (ed.id === id) {
        bar.appendChild(h('span', { class: 'crumb-cur' }, it.label));
      } else {
        bar.appendChild(h('button', { type: 'button', onClick: () => openItemEditor(it) }, it.label));
      }
    });
    if (!ed.id) {
      bar.appendChild(h('span', { class: 'crumb-sep' }, '›'));
      bar.appendChild(h('span', { class: 'crumb-cur' }, 'گزینه جدید'));
    }
    return bar;
  }

  function renderEditor() {
    const ui = state._menuUI;
    if (!ui) return;
    clear(ui.editorContainer);
    const ed = state.menuEditor;
    if (!ed) {
      ui.editorContainer.appendChild(h('p', { class: 'hint', style: { margin: 0 } },
        'برای ویرایش، روی یکی از گزینه‌های منو (در هر سطحی) کلیک کنید یا با دکمه «افزودن گزینه» گزینه جدید بسازید. برای ساخت زیرمنو، گزینه‌ای با نوع «باز کردن زیرمنو» بسازید و سپس با دکمه ＋ زیرگزینه اضافه کنید.'));
      return;
    }

    ui.editorContainer.appendChild(buildEditorBreadcrumb(ed));

    const errorsEl = h('div', { class: 'error-box hidden', style: { marginBottom: '10px' } });
    const fieldErrors = {};
    const makeErr = (name) => {
      const e = h('div', { class: 'field-error hidden' });
      fieldErrors[name] = e;
      return e;
    };
    const clearErrors = () => {
      clear(errorsEl);
      errorsEl.classList.add('hidden');
      Object.values(fieldErrors).forEach((e) => { e.textContent = ''; e.classList.add('hidden'); });
    };
    const normalizeFields = (fields) => {
      const out = {};
      Object.entries(fields || {}).forEach(([k, v]) => {
        if (k === 'action_key') {
          const suffix = ed.action_type === 'builtin' ? 'builtin_action_key'
            : ed.action_type === 'plan_list' ? 'plan_list_action_key'
            : ed.action_type === 'goto' ? 'goto_action_key' : 'action_key';
          out[suffix] = v;
        } else {
          out[k] = v;
        }
      });
      return out;
    };
    const showErrors = (fields, general) => {
      clearErrors();
      const normalized = normalizeFields(fields);
      const unassigned = [];
      Object.entries(normalized).forEach(([name, msg]) => {
        if (fieldErrors[name]) {
          fieldErrors[name].textContent = msg;
          fieldErrors[name].classList.remove('hidden');
        } else {
          unassigned.push(msg);
        }
      });
      const hasAssigned = Object.keys(normalized).some((k) => !!fieldErrors[k]);
      if (general && (!hasAssigned || unassigned.length)) {
        errorsEl.textContent = unassigned.length ? unassigned.join(' ') : general;
        errorsEl.classList.remove('hidden');
      }
    };

    // --- والد ---
    const parentSelect = h('select', { class: 'select', id: 'f-parent' });
    parentSelect.appendChild(h('option', { value: '0' }, 'منوی اصلی'));
    const excluded = new Set();
    if (ed.id) {
      excluded.add(ed.id);
      descendantsOf(ed.id).forEach((id) => excluded.add(id));
    }
    state.menuItems
      .filter((i) => isParentCapable(i) && !excluded.has(i.id))
      .forEach((i) => parentSelect.appendChild(h('option', { value: String(i.id) }, itemPathLabel(i.id))));
    const currentParent = ed.parent_id === null || ed.parent_id === undefined ? 0 : ed.parent_id;
    parentSelect.value = String(currentParent);
    if (parentSelect.value !== String(currentParent)) {
      parentSelect.value = '0';
      ed.parent_id = null;
    }

    // --- نوع اکشن ---
    const typeSelect = h('select', { class: 'select', id: 'f-type' });
    const typeHint = h('div', { class: 'type-hint' });

    function selectedParentItem() {
      const v = parentSelect.value;
      return v === '0' ? null : itemById(Number(v));
    }

    function rebuildTypeOptions() {
      const parentItem = selectedParentItem();
      const options = ((state.meta && state.meta.action_types) || []).filter((t) => {
        if (!t.creatable) return false;
        if (t.allowed_parent_types && !(parentItem && t.allowed_parent_types.includes(parentItem.action_type))) return false;
        return true;
      });
      const current = typeInfo(ed.action_type);
      if (!options.some((o) => o.key === ed.action_type)) {
        const suffix = current.creatable ? '' : (isSystemContainer({ action_type: current.key }) ? ' (سیستمی)' : ' (نیازمند والد مجاز)');
        options.push(Object.assign({}, current, { creatable: false, suffix }));
      }
      clear(typeSelect);
      options.forEach((t) => {
        const suffix = t.suffix !== undefined ? t.suffix : (t.creatable ? '' : ' (سیستمی)');
        typeSelect.appendChild(h('option', { value: t.key }, t.label + suffix));
      });
      typeSelect.value = ed.action_type;
      typeSelect.disabled = ed.action_type === 'purchase_confirm';
    }
    rebuildTypeOptions();

    // --- رنگ ---
    const swatchWrap = h('div', { class: 'swatches' });
    ((state.meta && state.meta.colors) || []).forEach((c) => {
      const btn = h('button', {
        class: 'swatch' + (ed.color === c.key ? ' selected' : ''),
        type: 'button',
        dataset: { color: c.key },
        onClick: () => {
          ed.color = c.key;
          swatchWrap.querySelectorAll('.swatch').forEach((b) => b.classList.toggle('selected', b.dataset.color === c.key));
          renderTree();
          renderPreview();
        },
      }, buildSwatchChip(c), h('span', null, c.label));
      swatchWrap.appendChild(btn);
    });
    let colorHintText;
    if (state.meta.native_style_enabled) {
      colorHintText = 'رنگ‌های آبی/سبز/قرمز به‌صورت استایل رسمی دکمه تلگرام (فیلد style در Bot API 9.4) ارسال می‌شوند. رنگ‌های ایموجی به‌صورت پیشوند 🟢🔴🔵🟡⚪ کنار متن دکمه نمایش داده می‌شوند.';
    } else if (state.meta.native_style_supported) {
      colorHintText = 'استایل بومی دکمه‌ها در تنظیمات (USE_NATIVE_BUTTON_STYLE) غیرفعال است؛ همه رنگ‌ها با پیشوند ایموجی 🟢🔴🔵🟡⚪ نمایش داده می‌شوند.';
    } else {
      colorHintText = 'نسخه فعلی کتابخانه aiogram از فیلد style پشتیبانی نمی‌کند؛ رنگ‌ها با پیشوند ایموجی 🟢🔴🔵🟡⚪ نمایش داده می‌شوند.';
    }

    // --- برچسب ---
    const labelInput = h('input', { class: 'input', id: 'f-label', type: 'text', maxlength: '64', placeholder: 'مثال: 📦 سرویس‌های من' });
    labelInput.value = ed.label || '';
    labelInput.addEventListener('input', () => {
      ed.label = labelInput.value;
      renderPreview();
    });
    const labelText = h('label', { for: 'f-label' });
    const labelHint = h('div', { class: 'hint' });

    // --- اکشن داخلی ---
    const builtinSelect = h('select', { class: 'select', id: 'f-builtin' });
    ((state.meta && state.meta.builtin_actions) || []).forEach((a) => builtinSelect.appendChild(h('option', { value: a.key }, a.label)));
    const builtinKeys = ((state.meta && state.meta.builtin_actions) || []).map((a) => a.key);
    builtinSelect.value = builtinKeys.includes(ed.action_key) ? ed.action_key : (builtinKeys[0] || '');
    if (ed.action_type === 'builtin') ed.action_key = builtinSelect.value;
    builtinSelect.addEventListener('change', () => { ed.action_key = builtinSelect.value; renderPreview(); });
    const builtinGroup = h('div', { class: 'field' },
      h('label', { for: 'f-builtin' }, 'اکشن داخلی ربات'), builtinSelect, makeErr('builtin_action_key'));

    // --- دسته پلن‌ها ---
    const planCategorySelect = h('select', { class: 'select', id: 'f-plancat' });
    ((state.meta && state.meta.plan_categories) || []).forEach((c) => planCategorySelect.appendChild(h('option', { value: c.key }, c.label)));
    const catKeys = ((state.meta && state.meta.plan_categories) || []).map((c) => c.key);
    planCategorySelect.value = catKeys.includes(ed.action_key) ? ed.action_key : (catKeys[0] || 'volume');
    if (ed.action_type === 'plan_list') ed.action_key = planCategorySelect.value;
    planCategorySelect.addEventListener('change', () => { ed.action_key = planCategorySelect.value; renderPreview(); });
    const managePlansBtn = h('button', { class: 'btn-link', type: 'button', onClick: () => switchTab('plans') }, 'رفتن به تب پلن‌ها');
    const planCategoryGroup = h('div', { class: 'field' },
      h('label', { for: 'f-plancat' }, 'دسته پلن‌ها'),
      planCategorySelect, makeErr('plan_list_action_key'),
      h('div', { class: 'plan-link-row' },
        h('span', { class: 'hint', style: { margin: 0 } }, 'دکمه‌های هر پلن به‌صورت خودکار از جدول پلن‌ها ساخته می‌شوند (عنوان، قیمت، نوع و ترتیب).'),
        managePlansBtn
      )
    );

    // --- مقصد پرش (goto) ---
    const gotoTargets = state.menuItems
      .filter((i) => i.is_active && state.meta.goto_target_types.includes(i.action_type) && i.id !== ed.id)
      .slice()
      .sort((a, b) => itemPathLabel(a.id).localeCompare(itemPathLabel(b.id), 'fa'));
    const gotoSelect = h('select', { class: 'select', id: 'f-goto' });
    gotoSelect.appendChild(h('option', { value: '0' }, 'منوی اصلی'));
    gotoTargets.forEach((i) => gotoSelect.appendChild(h('option', { value: String(i.id) }, itemPathLabel(i.id))));
    const currentGoto = String(ed.action_key === null || ed.action_key === undefined || ed.action_key === '' ? '0' : ed.action_key);
    if (!Array.from(gotoSelect.options).some((o) => o.value === currentGoto)) {
      gotoSelect.appendChild(h('option', { value: currentGoto, disabled: true }, 'مقصد نامعتبر (#' + currentGoto + ') — مقصد جدید انتخاب کنید'));
    }
    gotoSelect.value = currentGoto;
    if (ed.action_type === 'goto') ed.action_key = gotoSelect.value;
    gotoSelect.addEventListener('change', () => { ed.action_key = gotoSelect.value; renderPreview(); });
    const gotoGroup = h('div', { class: 'field' },
      h('label', { for: 'f-goto' }, 'منوی مقصد'), gotoSelect, makeErr('goto_action_key'));

    // --- متن پاسخ ---
    const responseLabel = h('label', { for: 'f-response' });
    const responseInput = h('textarea', { class: 'textarea', id: 'f-response', rows: '5', placeholder: 'متن پاسخ…' });
    responseInput.value = ed.response_text || '';
    responseInput.addEventListener('input', () => {
      ed.response_text = responseInput.value;
      renderPreview();
    });
    const responseHint = h('div', { class: 'hint' });
    const responseField = h('div', { class: 'field' },
      responseLabel, responseInput, makeErr('response_text'), responseHint
    );

    // --- لینک ---
    const urlInput = h('input', { class: 'input', id: 'f-url', type: 'text', dir: 'ltr', placeholder: 'https://…' });
    urlInput.value = ed.url || '';
    urlInput.addEventListener('input', () => { ed.url = urlInput.value; renderPreview(); });
    const urlHint = h('div', { class: 'hint' });
    const urlField = h('div', { class: 'field' },
      h('label', { for: 'f-url' }, 'آدرس لینک'), urlInput, makeErr('url'), urlHint);

    // --- چک‌باکس‌ها ---
    const newRowCheck = h('input', { type: 'checkbox' });
    newRowCheck.checked = !!ed.new_row;
    newRowCheck.addEventListener('change', () => { ed.new_row = newRowCheck.checked ? 1 : 0; renderPreview(); });
    const activeCheck = h('input', { type: 'checkbox' });
    activeCheck.checked = !!ed.is_active;
    activeCheck.addEventListener('change', () => { ed.is_active = activeCheck.checked ? 1 : 0; renderTree(); renderPreview(); });

    function syncTypeFields() {
      const t = ed.action_type;
      const info = typeInfo(t);
      typeHint.textContent = info.hint || '';
      builtinGroup.classList.toggle('hidden', t !== 'builtin');
      planCategoryGroup.classList.toggle('hidden', t !== 'plan_list');
      gotoGroup.classList.toggle('hidden', t !== 'goto');
      responseField.classList.toggle('hidden', !['text', 'submenu', 'plan_list', 'purchase_confirm', 'discount_code'].includes(t));
      urlField.classList.toggle('hidden', !['url', 'webapp'].includes(t));

      labelText.textContent = t === 'purchase_confirm' ? 'عنوان داخلی گروه' : 'متن دکمه (حداکثر ۶۴ نویسه)';
      const labelHints = {
        purchase_confirm: 'این عنوان فقط در پنل و درخت منو دیده می‌شود؛ «صفحه تأیید خرید» در ربات دکمه نیست.',
        confirm_purchase: 'متن دکمه «تأیید خرید» که در حالت موجودی کافی در صفحه خلاصه پلن نمایش داده می‌شود.',
        discount_code: 'برچسب دکمه «کد تخفیف» در حالت عادی. برچسب حالت حذف کد اعمال‌شده را در فیلد «متن پاسخ» تنظیم کنید.',
        wallet_topup: 'برچسب دکمه شارژ کیف پول که فقط در حالت کمبود موجودی به‌جای دکمه تأیید نمایش داده می‌شود.',
        custom_volume: 'برچسب دکمه «حجم دلخواه» در لیست پلن‌های حجمی. متن پیام‌ها، حداقل/حداکثر، قیمت هر گیگابایت و مدت در تب «پلن‌ها» قابل تنظیم‌اند.',
      };
      labelHint.textContent = labelHints[t] || '';

      const responseTitles = {
        text: 'متن پاسخ (الزامی)',
        submenu: 'متن سرصفحه زیرمنو (اختیاری)',
        plan_list: 'متن سرصفحه لیست پلن‌ها (اختیاری)',
        purchase_confirm: 'متن صفحه تأیید خرید / خلاصه پلن (اختیاری)',
        discount_code: 'برچسب دکمه در حالت حذف کد تخفیف (اختیاری)',
      };
      responseLabel.textContent = responseTitles[t] || 'متن پاسخ';
      const responseHints = {
        text: 'متغیرهای قابل استفاده: {first_name}، {date}، {time}، {channel}، {support}، {balance}. قالب‌بندی HTML تلگرام (مثل <b> و <code>) پشتیبانی می‌شود.',
        submenu: 'اختیاری؛ اگر خالی باشد نام دکمه نمایش داده می‌شود. متغیرهایی مثل {first_name} و {balance} قابل استفاده‌اند. دکمه بازگشت به‌صورت خودکار به این صفحه اضافه می‌شود.',
        plan_list: 'در این متن {category_title} با نام همین دکمه جایگزین می‌شود. متن پیش‌فرض: «' + ((state.meta.default_category_header || '').replace(/\n/g, ' / ')) + '». دکمه‌های پلن از تب «پلن‌ها» ساخته می‌شوند.',
        purchase_confirm: 'این متن هنگام انتخاب پلن نمایش داده می‌شود. متغیرها: {plan_title}، {plan_price}، {plan_duration}، {balance}. اگر خالی باشد متن پیش‌فرض استفاده می‌شود.',
        discount_code: 'وقتی کد تخفیف اعمال شده باشد، این برچسب روی همان دکمه نمایش داده می‌شود؛ اگر خالی بماند «❌ حذف کد تخفیف» استفاده می‌شود. حداکثر ۶۴ نویسه.',
      };
      responseHint.textContent = responseHints[t] || '';
      urlHint.textContent = t === 'webapp'
        ? 'برای وب‌اپ باید لینک با https:// شروع شود. اگر خالی بگذارید، از WEBAPP_URL تنظیمات محیطی استفاده می‌شود.'
        : 'لینک باید با http:// یا https:// یا tg:// شروع شود.';
    }

    parentSelect.addEventListener('change', () => {
      ed.parent_id = parentSelect.value === '0' ? null : Number(parentSelect.value);
      rebuildTypeOptions();
      syncTypeFields();
      state.previewPath = previewPathForEditing(ed);
      renderTree();
      renderPreview();
    });

    typeSelect.addEventListener('change', () => {
      ed.action_type = typeSelect.value;
      // مقدار پیش‌فرض action_key برای نوع جدید
      if (ed.action_type === 'builtin') {
        const keys = ((state.meta.builtin_actions) || []).map((a) => a.key);
        if (!keys.includes(ed.action_key)) ed.action_key = keys[0] || '';
        builtinSelect.value = ed.action_key;
      } else if (ed.action_type === 'plan_list') {
        const keys = ((state.meta.plan_categories) || []).map((c) => c.key);
        if (!keys.includes(ed.action_key)) ed.action_key = keys[0] || 'volume';
        planCategorySelect.value = ed.action_key;
      } else if (ed.action_type === 'goto') {
        if (!/^\d+$/.test(String(ed.action_key === null || ed.action_key === undefined ? '' : ed.action_key))) ed.action_key = '0';
        gotoSelect.value = String(ed.action_key);
      } else {
        ed.action_key = null;
      }
      syncTypeFields();
      renderTree();
      renderPreview();
    });
    syncTypeFields();

    const saveBtn = h('button', { class: 'btn', type: 'button' }, ed.id ? 'ذخیره تغییرات' : 'ساخت گزینه');
    const cancelBtn = h('button', {
      class: 'btn ghost', type: 'button',
      onClick: () => { state.menuEditor = null; state.previewPlan = null; renderTree(); renderEditor(); renderPreview(); },
    }, 'انصراف');
    const deleteBtn = (ed.id && !isSystemContainer(ed)) ? h('button', {
      class: 'btn danger sm', type: 'button',
      onClick: () => deleteMenuItem(ed),
    }, 'حذف این گزینه') : null;

    saveBtn.addEventListener('click', async () => {
      clearErrors();
      const isEdit = !!ed.id;
      const payload = {
        parent_id: ed.parent_id === undefined ? null : ed.parent_id,
        label: (ed.label || '').trim(),
        color: ed.color,
        action_type: ed.action_type,
        action_key: ['builtin', 'plan_list', 'goto'].includes(ed.action_type)
          ? String(ed.action_key === null || ed.action_key === undefined ? '' : ed.action_key)
          : null,
        response_text: ed.response_text || '',
        url: ed.url || '',
        new_row: !!ed.new_row,
        is_active: !!ed.is_active,
      };
      const localFields = {};
      if (!payload.label || payload.label.length > 64) localFields.label = 'متن دکمه باید بین ۱ تا ۶۴ نویسه باشد.';
      if (payload.action_type === 'text' && !payload.response_text.trim()) localFields.response_text = 'متن پاسخ الزامی است.';
      if (payload.action_type === 'builtin' && !((state.meta.builtin_actions) || []).some((a) => a.key === payload.action_key)) {
        localFields.action_key = 'اکشن داخلی انتخاب‌شده نامعتبر است.';
      }
      if (payload.action_type === 'plan_list' && !((state.meta.plan_categories) || []).some((c) => c.key === payload.action_key)) {
        localFields.action_key = 'دسته پلن انتخاب‌شده نامعتبر است.';
      }
      if (payload.action_type === 'url' && !payload.url.trim()) localFields.url = 'آدرس لینک الزامی است.';
      if (payload.action_type === 'custom_volume') {
        const parentItem = payload.parent_id !== null ? itemById(payload.parent_id) : null;
        if (!parentItem || parentItem.action_type !== 'plan_list' || parentItem.action_key !== 'volume') {
          localFields.parent_id = 'گزینه «حجم دلخواه» فقط داخل لیست پلن‌های حجمی قابل تعریف است.';
        }
      }
      if (['confirm_purchase', 'discount_code', 'wallet_topup'].includes(payload.action_type)) {
        const parentItem = payload.parent_id !== null ? itemById(payload.parent_id) : null;
        if (!parentItem || parentItem.action_type !== 'purchase_confirm') {
          const parentMsgs = {
            confirm_purchase: 'دکمه «تأیید خرید» فقط داخل «صفحه تأیید خرید» قابل تعریف است.',
            discount_code: 'دکمه «کد تخفیف» فقط داخل «صفحه تأیید خرید» قابل تعریف است.',
            wallet_topup: 'دکمه «شارژ کیف پول (کمبود موجودی)» فقط داخل «صفحه تأیید خرید» قابل تعریف است.',
          };
          localFields.parent_id = parentMsgs[payload.action_type];
        }
      }
      if (Object.keys(localFields).length) {
        showErrors(localFields, 'لطفاً خطاهای فرم را برطرف کنید.');
        toast('لطفاً خطاهای فرم را برطرف کنید.', 'err');
        return;
      }
      saveBtn.disabled = true;
      try {
        const res = await api(isEdit ? '/menu/' + ed.id : '/menu', {
          method: isEdit ? 'PUT' : 'POST',
          body: payload,
        });
        await refreshMenuItems();
        const saved = state.menuItems.find((i) => i.id === res.item.id);
        state.menuEditor = saved ? Object.assign({}, saved) : null;
        state.previewPlan = null;
        state.previewPath = previewPathForEditing(state.menuEditor);
        renderTree();
        renderEditor();
        renderPreview();
        toast(isEdit
          ? 'تغییرات ذخیره شد و بلافاصله در ربات اعمال می‌شود.'
          : 'گزینه جدید ساخته شد و بلافاصله در ربات نمایش داده می‌شود.', 'ok');
      } catch (err) {
        showErrors(err.fields || {}, err.message || 'خطا در ذخیره');
        toast(err.message || 'خطا در ذخیره', 'err');
        saveBtn.disabled = false;
      }
    });

    ui.editorContainer.append(
      errorsEl,
      typeHint,
      h('div', { class: 'form-grid' },
        h('div', { class: 'field' }, h('label', { for: 'f-parent' }, 'منوی والد'), parentSelect, makeErr('parent_id')),
        h('div', { class: 'field' }, h('label', { for: 'f-type' }, 'نوع اکشن'), typeSelect)
      ),
      h('div', { class: 'field' }, labelText, labelInput, makeErr('label'), labelHint),
      builtinGroup,
      planCategoryGroup,
      gotoGroup,
      responseField,
      urlField,
      h('div', { class: 'field', id: 'f-color-field' }, h('label', null, 'رنگ / استایل دکمه'), swatchWrap, h('div', { class: 'hint' }, colorHintText)),
      h('div', { class: 'field', style: { display: 'flex', gap: '18px', flexWrap: 'wrap' } },
        h('label', { class: 'check-row' }, newRowCheck, 'شروع در سطر جدید'),
        h('label', { class: 'check-row' }, activeCheck, 'فعال (نمایش در ربات)')
      ),
      h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' } },
        saveBtn, cancelBtn, deleteBtn
      )
    );
  }

  async function deleteMenuItem(item) {
    const childCount = descendantsOf(item.id).length;
    const extra = childCount > 0 ? '\n' + fa(childCount) + ' زیرگزینه نیز همراه آن حذف می‌شود.' : '';
    const ok = await confirmDialog(
      'حذف گزینه',
      'آیا از حذف «' + item.label + '» مطمئن هستید؟' + extra + '\nاین تغییر بلافاصله در ربات اعمال می‌شود و قابل بازگشت نیست.',
      'حذف', true
    );
    if (!ok) return;
    try {
      await api('/menu/' + item.id, { method: 'DELETE' });
      const removedIds = new Set([item.id, ...descendantsOf(item.id)]);
      if (state.menuEditor && state.menuEditor.id && removedIds.has(state.menuEditor.id)) state.menuEditor = null;
      state.previewPath = state.previewPath.filter((id) => !removedIds.has(id));
      if (state.previewPlan) state.previewPlan = null;
      await refreshMenuItems();
      renderTree();
      renderEditor();
      renderPreview();
      toast('گزینه حذف شد.', 'ok');
    } catch (err) {
      const msg = (err.fields && Object.values(err.fields)[0]) || err.message || 'خطا در حذف';
      toast(msg, 'err');
    }
  }

  // ---------- پیش‌نمایش تعاملی ----------

  function goPreview(ids) {
    state.previewPath = ids;
    renderPreview();
  }

  function onPreviewItemClick(item, isDraft) {
    if (isDraft) {
      toast('این گزینه هنوز ذخیره نشده است؛ ابتدا آن را ذخیره کنید.', '');
      return;
    }
    const eff = draftFor(item);
    const t = eff.action_type;
    if (t === 'goto') {
      const target = parseInt(String(eff.action_key || '0'), 10) || 0;
      state.previewPlan = null;
      goPreview(target > 0 ? chainTo(target) : []);
    } else if (t === 'confirm_purchase') {
      toast('این دکمه در ربات فرایند خرید از کیف پول را آغاز می‌کند.', '');
    } else if (t === 'discount_code') {
      toast('این دکمه در ربات صفحه دریافت کد تخفیف را باز می‌کند.', '');
    } else if (t === 'wallet_topup') {
      toast('این دکمه فقط در حالت کمبود موجودی نمایش داده می‌شود و جریان شارژ کیف پول را آغاز می‌کند.', '');
    } else if (t === 'custom_volume') {
      state.previewPlan = null;
      goPreview(state.previewPath.concat([eff.id]));
    } else if (t === 'submenu' || t === 'text' || t === 'plan_list') {
      state.previewPlan = null;
      goPreview(state.previewPath.concat([eff.id]));
    } else if (t === 'builtin') {
      toast('اکشن داخلی ربات: ' + builtinLabel(eff.action_key), '');
    } else if (t === 'url') {
      toast('لینک: ' + (eff.url || ''), '');
    } else if (t === 'webapp') {
      toast('وب‌اپ: ' + (eff.url || 'WEBAPP_URL'), '');
    }
  }

  function previewBackRow(targetId, label) {
    return h('div', { class: 'tg-rows' },
      h('div', { class: 'tg-row' },
        h('button', {
          class: 'tg-btn', type: 'button', title: label,
          onClick: () => {
            state.previewPlan = null;
            goPreview(targetId > 0 ? chainTo(targetId) : []);
          },
        }, label)
      )
    );
  }

  function appendPreviewRows(container, items) {
    const wrap = h('div', { class: 'tg-rows' });
    let currentRow = null;
    let appended = 0;
    items.forEach((item) => {
      if (item.action_type === 'purchase_confirm') return; // گروه سیستمی دکمه نیست
      const isDraft = item.id === 'draft';
      const renderable = itemBuildable(item);
      if (!renderable) return;
      const r = colorRender(item.color);
      const label = ((r.emoji ? r.emoji + ' ' : '') + (item.label || 'برچسب دکمه')).trim();
      const dim = !item.is_active;
      const btn = h('button', {
        class: 'tg-btn' + (r.native ? ' native-' + r.native : '') + (dim ? ' dim' : ''),
        type: 'button',
        title: dim ? label + ' (در ربات نمایش داده نمی‌شود)' : label,
        onClick: dim ? null : () => onPreviewItemClick(item, isDraft),
      }, label);
      if (!currentRow || appended === 0 || item.new_row) {
        currentRow = h('div', { class: 'tg-row' });
        wrap.appendChild(currentRow);
      }
      currentRow.appendChild(btn);
      appended += 1;
    });
    if (appended > 0) container.appendChild(wrap);
    return appended;
  }

  function renderPreview() {
    const ui = state._menuUI;
    if (!ui) return;
    const chat = ui.previewContainer;
    clear(chat);
    const ed = state.menuEditor;
    const meta = state.meta || {};

    // مسیر فعلی پیش‌نمایش (حذف شناسه‌های ناموجود)
    const fallback = { id: 'fallback', label: 'صفحه تأیید خرید', action_type: 'purchase_confirm' };
    state.previewPath = state.previewPath.filter((id) => id === fallback.id || !!itemById(id));
    const pathItems = state.previewPath.map((id) => id === fallback.id ? fallback : draftFor(itemById(id)));
    const viewRaw = pathItems.length ? pathItems[pathItems.length - 1] : null;
    const viewItem = viewRaw ? draftFor(viewRaw) : null;

    // مسیر (Breadcrumb) پیش‌نمایش
    let pathText = 'منوی اصلی';
    pathItems.forEach((it) => { pathText += ' › ' + (it.action_type === 'purchase_confirm' ? it.label : displayLabel(it)); });
    if (viewItem && viewItem.action_type === 'purchase_confirm' && state.previewPlan) {
      pathText += ' › پلن: ' + state.previewPlan.title;
    }
    if (ui.previewPathEl) ui.previewPathEl.textContent = pathText;
    if (ui.previewControls) {
      clear(ui.previewControls);
      if (viewItem && viewItem.action_type === 'purchase_confirm') {
        const modeBtn = (shortage, label) => h('button', {
          class: 'btn sm' + (!!state.previewShortage === shortage ? '' : ' ghost'),
          type: 'button',
          onClick: () => { state.previewShortage = shortage; renderPreview(); },
        }, label);
        ui.previewControls.append(
          modeBtn(false, '💳 موجودی کافی (تأیید خرید)'),
          modeBtn(true, '⚠️ کمبود موجودی (شارژ کیف پول)')
        );
      }
    }

    let note = 'گزینه‌های غیرفعال و غیرقابل‌نمایش در ربات پنهان می‌شوند (در این پیش‌نمایش کم‌رنگ نشان داده شده‌اند). روی دکمه‌های پیش‌نمایش کلیک کنید تا مثل تلگرام در زیرمنوها حرکت کنید.';

    if (!viewItem) {
      // منوی اصلی
      chat.appendChild(h('div', { class: 'bubble' }, renderPlaceholders(meta.preview_welcome || '')));
      const items = previewItemsFor(null);
      const count = appendPreviewRows(chat, items);
      if (!count) chat.appendChild(h('div', { class: 'bubble system' }, 'منوی خالی'));
    } else if (viewItem.action_type === 'submenu') {
      chat.appendChild(h('div', { class: 'bubble' }, renderPlaceholders(viewItem.response_text || viewItem.label)));
      const items = previewItemsFor(viewItem.id);
      appendPreviewRows(chat, items);
      const target = effectiveBackTarget(viewItem.parent_id);
      chat.appendChild(previewBackRow(target, meta.preview_btn_back || '🔙 بازگشت'));
    } else if (viewItem.action_type === 'text') {
      chat.appendChild(h('div', { class: 'bubble' }, renderPlaceholders(viewItem.response_text || '…')));
      const target = effectiveBackTarget(viewItem.parent_id);
      const label = (viewItem.parent_id === null || viewItem.parent_id === undefined)
        ? (meta.preview_btn_back_main || '🔙 بازگشت به منوی اصلی')
        : (meta.preview_btn_back || '🔙 بازگشت');
      chat.appendChild(previewBackRow(target, label));
    } else if (viewItem.action_type === 'plan_list') {
      const category = viewItem.action_key || 'volume';
      const template = viewItem.response_text || meta.default_category_header || '';
      chat.appendChild(h('div', { class: 'bubble' }, renderPlaceholders(template, { category_title: viewItem.label })));
      const plans = (state.menuPlans || []).filter((p) => category === 'special' || p.type === category);
      const flow = activeFlowContainer();
      const cvMeta = meta.custom_volume || {};
      const cvEnabled = !!(cvMeta.settings && cvMeta.settings.enabled);
      const customItems = category === 'volume' && cvEnabled
        ? previewItemsFor(viewItem.id).filter((i) => i.action_type === 'custom_volume' && i.is_active)
        : [];
      if (plans.length) {
        const rowsWrap = h('div', { class: 'tg-rows' });
        plans.forEach((p) => {
          rowsWrap.appendChild(h('div', { class: 'tg-row' },
            h('button', {
              class: 'tg-btn', type: 'button', title: p.title,
              onClick: () => {
                state.previewPlan = p;
                goPreview(state.previewPath.concat([flow ? flow.id : fallback.id]));
              },
            }, p.title + ' - ' + p.duration_text + ' - ' + p.price_text)
          ));
        });
        chat.appendChild(rowsWrap);
      }
      if (customItems.length) appendPreviewRows(chat, customItems);
      if (plans.length || customItems.length) {
        chat.appendChild(h('div', { class: 'bubble system preview-plan-note' },
          'دکمه‌های پلن‌ها از جدول پلن‌ها ساخته می‌شوند و گزینه «حجم دلخواه» یک آیتم قابل ویرایش در همین درخت منو است. روی هر کدام کلیک کنید تا پیش‌نمایش بعدی را ببینید.'));
      } else {
        chat.appendChild(h('div', { class: 'bubble system' }, 'پلنی در این دسته وجود ندارد.'));
      }
      const target = effectiveBackTarget(viewItem.parent_id);
      chat.appendChild(previewBackRow(target, meta.preview_btn_back || '🔙 بازگشت'));
    } else if (viewItem.action_type === 'purchase_confirm') {
      const samplePlan = state.previewPlan || (state.menuPlans[0] || { title: 'پلن نمونه', price: 90000 });
      const priceVal = Number(samplePlan.price || 0);
      const priceText = samplePlan.price_text || fmtToman(priceVal);
      const planDuration = samplePlan.duration_text || '';
      const shortageMode = !!state.previewShortage;
      const sampleBalance = shortageMode ? (priceVal > 10000 ? 10000 : 0) : Math.max(priceVal, 10000);
      const shortageAmount = Math.max(priceVal - sampleBalance, 0);
      const textCtx = {
        plan_title: samplePlan.title,
        plan_price: priceText,
        price: priceText,
        final_price: priceText,
        original_price: priceText,
        plan_duration: planDuration,
        balance: fmtToman(sampleBalance),
        shortage: fmtToman(shortageAmount),
      };
      let template;
      if (shortageMode) {
        template = meta.preview_shortage_text || '🛒 پلن انتخابی: {plan_title}\n💵 قیمت: {price}\n\n👛 موجودی کیف پول شما: {balance}\n⚠️ برای پرداخت از کیف پول {shortage} کمبود دارید.';
      } else {
        template = (viewItem.is_active && viewItem.response_text) || meta.default_plan_summary || '';
      }
      chat.appendChild(h('div', { class: 'bubble' }, renderPlaceholders(template, textCtx)));
      const allItems = previewItemsFor(viewItem.id).filter((i) => i.is_active);
      const flowItems = allItems.filter((i) => {
        if (i.action_type === 'confirm_purchase') return !shortageMode;
        if (i.action_type === 'wallet_topup') return shortageMode;
        return true;
      });
      if (allItems.length) {
        appendPreviewRows(chat, flowItems);
      } else {
        // fallback فقط وقتی گروه/page هنوز هیچ دکمه فعالی در دیتابیس ندارد
        const buy = state.menuItems.find((i) => i.legacy_key === 'menu_buy');
        const cancelTarget = buy ? String(buy.id) : '0';
        const fallbackItems = shortageMode ? [
          { action_type: 'wallet_topup', label: '💳 شارژ کیف پول', is_active: true },
        ] : [
          { action_type: 'confirm_purchase', label: '✅ تایید و پرداخت از کیف پول', is_active: true },
        ];
        fallbackItems.push({ action_type: 'discount_code', label: meta.preview_btn_apply_discount || '🏷 کد تخفیف', is_active: true });
        fallbackItems.push({ action_type: 'goto', label: meta.preview_btn_back || '🔙 انصراف', action_key: cancelTarget, is_active: true });
        appendPreviewRows(chat, fallbackItems);
      }
      note = 'این صفحه پس از انتخاب پلن در ربات نمایش داده می‌شود. متن خلاصه پلن، متن کمبود موجودی و همه دکمه‌ها (تأیید/شارژ کیف پول، کد تخفیف، انصراف) از همین‌جا و تب «متن‌های ربات» قابل ویرایش‌اند. با دکمه‌های بالا حالت موجودی کافی و کمبود موجودی را ببینید.';
    } else if (viewItem.action_type === 'custom_volume') {
      const cv = meta.custom_volume || {};
      const cvs = cv.settings || {};
      const cvt = cv.texts || {};
      const promptTpl = cvt.custom_volume_prompt_text || '📏 حجم دلخواه خود را به گیگابایت وارد کنید.\n\n🔻 حداقل: {min} گیگابایت\n🔺 حداکثر: {max} گیگابایت';
      const prompt = String(promptTpl).replaceAll('{min}', String(cvs.min_gb != null ? cvs.min_gb : 10)).replaceAll('{max}', String(cvs.max_gb != null ? cvs.max_gb : 500));
      chat.appendChild(h('div', { class: 'bubble' }, prompt));
      chat.appendChild(h('div', { class: 'tg-rows' }, h('div', { class: 'tg-row' },
        h('button', { class: 'tg-btn', type: 'button', title: cvt.custom_volume_cancel_label || '🔙 انصراف' },
          cvt.custom_volume_cancel_label || '🔙 انصراف')
      )));
      note = 'این گزینه با کلیک روی «حجم دلخواه» نمایش داده می‌شود. متن پیام، پیام‌های خطا، قالب عنوان پلن و برچسب دکمه انصراف از تب «متن‌ها» و حداقل/حداکثر/قیمت/مدت از بخش «حجم دلخواه» در تب «پلن‌ها» قابل ویرایش‌اند.';
    } else if (viewItem.action_type === 'builtin') {
      chat.appendChild(h('div', { class: 'bubble system' }, 'اکشن داخلی ربات: ' + builtinLabel(viewItem.action_key)));
    } else if (viewItem.action_type === 'url' || viewItem.action_type === 'webapp') {
      chat.appendChild(h('div', { class: 'bubble system' }, 'این دکمه کاربر را به لینک/وب‌اپ باز می‌کند: ' + (viewItem.url || 'WEBAPP_URL')));
    } else {
      chat.appendChild(h('div', { class: 'bubble system' }, 'پیش‌نمایش این نوع گزینه در دسترس نیست.'));
    }

    if (ed && ed.action_type === 'webapp' && !itemBuildable(ed)) {
      note = 'آدرس وب‌اپ تنظیم نشده است؛ تا زمانی که https یا WEBAPP_URL تنظیم شود این دکمه در ربات نمایش داده نمی‌شود.';
    }
    if (ui.previewNote) ui.previewNote.textContent = note;
  }

  // ===================== متن‌های ربات =====================
  async function renderTextsTab(content) {
    const data = await api('/texts');
    if (state.tab !== 'texts' || !content.isConnected) return;
    const texts = data.texts || [];
    const variables = data.variables || {};

    const varDetails = h('details', { class: 'card' },
      h('summary', { style: { cursor: 'pointer', fontWeight: '600' } }, 'راهنمای متغیرهای قابل استفاده در متن‌ها'),
      h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: '6px', marginTop: '10px' } },
        Object.entries(variables).map(([k, desc]) => h('span', { class: 'var-chip' }, k + ' → ' + desc))
      )
    );

    function buildTextCard(t) {
      const ta = h('textarea', { class: 'textarea', rows: '3', spellcheck: 'false', dir: 'auto', 'aria-label': t.description || t.key });
      ta.value = t.value || '';
      const saveBtn = h('button', { class: 'btn sm', type: 'button', disabled: true }, 'ذخیره');
      const resetBtn = h('button', { class: 'btn ghost sm', type: 'button', disabled: true }, 'بازنشانی');
      const dirty = h('span', { class: 'dirty-dot hidden' }, '● تغییرات ذخیره‌نشده');
      const errEl = h('div', { class: 'field-error hidden' });
      const sync = () => {
        const isDirty = ta.value !== t.value;
        saveBtn.disabled = !isDirty;
        resetBtn.disabled = !isDirty;
        dirty.classList.toggle('hidden', !isDirty);
      };
      ta.addEventListener('input', sync);
      resetBtn.addEventListener('click', () => {
        ta.value = t.value;
        errEl.classList.add('hidden');
        sync();
      });
      saveBtn.addEventListener('click', async () => {
        saveBtn.disabled = true;
        errEl.classList.add('hidden');
        try {
          const res = await api('/texts/' + encodeURIComponent(t.key), { method: 'PUT', body: { value: ta.value } });
          t.value = res.value;
          sync();
          toast('متن «' + t.key + '» ذخیره شد و بلافاصله در ربات اعمال می‌شود.', 'ok');
        } catch (err) {
          errEl.textContent = (err.fields && Object.values(err.fields)[0]) || err.message;
          errEl.classList.remove('hidden');
          saveBtn.disabled = false;
        }
      });
      const varsChips = (t.variables || []).map((v) => h('span', { class: 'var-chip mono' }, v));
      return h('div', { class: 'card text-card' },
        h('div', { class: 'text-card-head' },
          h('span', { class: 'key mono' }, t.key),
          h('span', { class: 'desc' }, t.description || '')
        ),
        ta,
        varsChips.length ? h('div', { class: 'vars' },
          h('span', { class: 'muted', style: { fontSize: '12px' } }, 'متغیرهای استفاده‌شده:'),
          varsChips
        ) : null,
        errEl,
        h('div', { class: 'text-card-foot' },
          dirty,
          h('div', { style: { display: 'flex', gap: '6px' } }, resetBtn, saveBtn)
        )
      );
    }

    content.replaceChildren(
      varDetails,
      texts.length
        ? h('div', { class: 'tiles' }, texts.map(buildTextCard))
        : h('div', { class: 'empty' }, 'متنی یافت نشد.')
    );
  }

  // ===================== کاربران =====================
  function txStatusCell(t) {
    const parts = [txStatusBadge(t.status)];
    if (t.type === 'purchase' && t.approval_mode === 'auto') {
      parts.push(h('div', { style: { marginTop: '4px' } }, h('span', { class: 'badge blue' }, 'خودکار (auto)')));
    } else if (t.type === 'purchase' && t.approval_mode === 'instant') {
      parts.push(h('div', { style: { marginTop: '4px' } }, h('span', { class: 'badge green' }, 'ارسال فوری (کیف پول)')));
    } else if (t.type === 'purchase' && t.approval_mode === 'manual') {
      parts.push(h('div', { style: { marginTop: '4px' } }, h('span', { class: 'badge' }, 'دستی')));
    }
    if (t.type === 'purchase' && Array.isArray(t.history) && t.history.length) {
      const events = t.history.map((ev) => {
        const label = ORDER_EVENT_LABEL[ev.event] || ev.event;
        const actor = ev.actor_type === 'auto' ? 'auto' : (ev.actor_username || ev.actor_type || '');
        return label + (actor ? ' [' + actor + ']' : '');
      });
      parts.push(h('details', {class:'order-history'}, h('summary',null,'تاریخچه'), h('div',null, events.join('، '))));
    }
    return h('td', null, parts);
  }

  function txStatusBadge(status) {
    const cls = status === 'approved' || status === 'delivered' || status === 'provisioned' ? 'green'
      : status === 'rejected' || status === 'failed' || status === 'cancelled' ? 'red'
      : status === 'awaiting_delivery' ? 'blue' : 'amber';
    return h('span', { class: 'badge ' + cls }, TX_STATUS_LABEL[status] || status);
  }

  function provisioningCell(t) {
    if (t.type !== 'purchase') return '—';
    const parts = [];
    const ps = t.provisioning_status;
    if (ps === 'provisioned') {
      const label = t.provisioning_action === 'extend' ? 'تمدید شد در پنل' : 'ساخته شد در پنل';
      parts.push(h('span', { class: 'badge green' }, label));
    } else if (ps === 'uncertain') {
      parts.push(h('span', { class: 'badge amber' }, 'نتیجه عملیات پنل نامشخص است'));
    } else if (ps === 'failed') {
      parts.push(h('span', { class: 'badge red' }, 'ناموفق'));
    } else if (ps === 'approved') {
      parts.push(h('span', { class: 'badge blue' }, 'در حال ساخت…'));
    } else if (ps === 'pending') {
      parts.push(h('span', { class: 'badge amber' }, 'در صف ساخت'));
    } else if (t.status === 'delivered') {
      parts.push(h('span', { class: 'badge' }, 'تحویل دستی'));
    } else {
      parts.push(h('span', { class: 'muted' }, '—'));
    }
    if (t.panel_username) {
      parts.push(h('div', { class: 'mono', style: { fontSize: '12px', marginTop: '4px', direction: 'ltr', textAlign: 'right' } }, t.panel_username));
    }
    if ((ps === 'failed' || ps === 'uncertain' || t.status === 'failed') && t.provisioning_error) {
      const attempts = t.provisioning_attempts ? ' (تلاش ' + fa(t.provisioning_attempts) + ')' : '';
      parts.push(h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '4px', maxWidth: '260px', whiteSpace: 'normal' } },
        String(t.provisioning_error).slice(0, 160) + attempts));
    }
    return h('div', null, parts);
  }

  async function runOrderAction(t, action, btn) {
    const isApprove = action === 'approve';
    const ok = await confirmDialog(
      isApprove ? 'تایید و ساخت خودکار کانفیگ' : 'تلاش مجدد ساخت کانفیگ',
      isApprove
        ? 'سفارش #' + t.id + ' (کاربر ' + t.user_id + (t.plan_title ? ' — ' + t.plan_title : '') + ') تایید شود؟\nکانفیگ در پنل PasarGuard ساخته و لینک اشتراک + QR برای کاربر ارسال می‌شود.'
        : 'تلاش مجدد برای ساخت/ارسال کانفیگ سفارش #' + t.id + '؟',
      isApprove ? 'تایید و ساخت' : 'تلاش مجدد', false
    );
    if (!ok) return;
    if (btn) btn.disabled = true;
    try {
      const res = await api('/orders/' + t.id + '/' + action, { method: 'POST', body: {} });
      toast(res.message || (res.ok ? 'با موفقیت انجام شد.' : 'ساخت کانفیگ ناموفق بود.'), res.ok ? 'ok' : 'err');
    } catch (err) {
      toast(err.message, 'err');
    }
    const content = document.getElementById('content');
    if (state.tab === 'orders' && content) await renderOrdersTab(content);
  }

  async function refreshOrdersAfterAction() {
    const content = document.getElementById('content');
    if (state.tab === 'orders' && content) await renderOrdersTab(content);
  }

  function openChargeApproveModal(t) {
    const amountInput = h('input', {
      class: 'input', type: 'number', min: '1', step: '1', dir: 'ltr',
      id: 'charge-amount-input', placeholder: 'مبلغ فیش (تومان)',
    });
    const errEl = h('div', { class: 'field-error hidden' });
    const showErr = (msg) => { errEl.textContent = msg; errEl.classList.remove('hidden'); };
    const submitBtn = h('button', { class: 'btn', id: 'charge-approve-submit', type: 'button' }, 'تایید و شارژ کیف پول');
    const modal = openModal(h('div', null,
      h('h3', null, 'تایید فیش شارژ #' + t.id),
      h('p', { class: 'muted', style: { fontSize: '13px' } },
        'کاربر ' + t.user_id + (t.first_name ? ' — ' + t.first_name : '') + '. مبلغ فیش واریزی را وارد کنید؛ پس از تایید، موجودی کیف پول کاربر افزایش می‌یابد و پیام تایید همراه با دکمه «خرید» برای او ارسال می‌شود.'),
      h('div', { class: 'field', style: { marginBottom: '10px' } }, amountInput),
      errEl,
      h('div', { class: 'modal-actions' },
        h('button', { class: 'btn ghost', type: 'button', onClick: () => modal.close() }, 'انصراف'),
        submitBtn
      )
    ));
    submitBtn.addEventListener('click', async () => {
      errEl.classList.add('hidden');
      const value = Number(amountInput.value);
      if (!Number.isInteger(value) || value <= 0) { showErr('مبلغ معتبر (عدد صحیح مثبت) وارد کنید.'); return; }
      submitBtn.disabled = true;
      try {
        const res = await api('/orders/' + t.id + '/approve-charge', { method: 'POST', body: { amount: value } });
        toast(res.message || 'شارژ تایید شد.', 'ok');
        modal.close();
        await refreshOrdersAfterAction();
      } catch (err) {
        showErr((err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در تایید شارژ');
        submitBtn.disabled = false;
      }
    });
    amountInput.focus();
  }

  function openChargeRejectModal(t) {
    const reasonInput = h('textarea', {
      class: 'textarea', rows: '3', maxlength: '300', id: 'charge-reject-reason-input',
      placeholder: 'دلیل رد فیش (اختیاری — برای کاربر ارسال می‌شود)',
    });
    const errEl = h('div', { class: 'field-error hidden' });
    const submitBtn = h('button', { class: 'btn danger', id: 'charge-reject-submit', type: 'button' }, 'رد فیش و اطلاع به کاربر');
    const modal = openModal(h('div', null,
      h('h3', null, 'رد فیش شارژ #' + t.id),
      h('p', { class: 'muted', style: { fontSize: '13px' } },
        'کاربر ' + t.user_id + (t.first_name ? ' — ' + t.first_name : '') + '. در صورت تمایل دلیل رد را وارد کنید؛ متن قابل ویرایش به کاربر ارسال می‌شود.'),
      h('div', { class: 'field', style: { marginBottom: '10px' } }, reasonInput),
      errEl,
      h('div', { class: 'modal-actions' },
        h('button', { class: 'btn ghost', type: 'button', onClick: () => modal.close() }, 'انصراف'),
        submitBtn
      )
    ));
    submitBtn.addEventListener('click', async () => {
      errEl.classList.add('hidden');
      submitBtn.disabled = true;
      try {
        const res = await api('/orders/' + t.id + '/reject-charge', {
          method: 'POST', body: { reason: reasonInput.value.trim() },
        });
        toast(res.message || 'فیش رد شد.', 'ok');
        modal.close();
        await refreshOrdersAfterAction();
      } catch (err) {
        errEl.textContent = err.message || 'خطا در رد فیش';
        errEl.classList.remove('hidden');
        submitBtn.disabled = false;
      }
    });
    reasonInput.focus();
  }

  async function runOrderRefund(t, btn) {
    const held = t.payment_state === 'held';
    const charged = t.payment_state === 'legacy_charged' || t.payment_state === 'charged';
    const detail = held
      ? 'سفارش #' + t.id + ' (کاربر ' + t.user_id + ') لغو می‌شود، رزرو مبلغ ' + fmtToman(t.amount || 0) + ' آزاد و به موجودی قابل‌استفاده کیف پول کاربر برگردانده می‌شود. هیچ کانفیگی ساخته/ارسال نمی‌شود.'
      : charged
        ? 'سفارش #' + t.id + ' (کاربر ' + t.user_id + ') لغو و مبلغ ' + fmtToman(t.amount || 0) + ' به کیف پول کاربر برگردانده می‌شود. هیچ کانفیگی ساخته/ارسال نمی‌شود.'
        : 'سفارش #' + t.id + ' (کاربر ' + t.user_id + ') لغو می‌شود. هیچ کانفیگی ساخته/ارسال نمی‌شود.';
    const reasonInput = h('textarea', {
      class: 'textarea', rows: '3', maxlength: '300', id: 'order-refund-reason-input',
      placeholder: 'دلیل بازگشت وجه (اختیاری — برای کاربر ارسال می‌شود)',
    });
    if (t.status === 'refund_pending') reasonInput.value = t.refund_reason || '';
    const errEl = h('div', { class: 'field-error hidden' });
    const submitBtn = h('button', { class: 'btn danger', id: 'order-refund-submit', type: 'button' }, 'تایید و بازگشت وجه به کیف پول');
    const modal = openModal(h('div', null,
      h('h3', null, 'عدم ارسال و بازگشت وجه سفارش #' + t.id),
      h('p', { class: 'muted', style: { fontSize: '13px', whiteSpace: 'normal' } }, detail),
      h('div', { class: 'field', style: { marginBottom: '10px' } }, reasonInput),
      errEl,
      h('div', { class: 'modal-actions' },
        h('button', { class: 'btn ghost', type: 'button', onClick: () => modal.close() }, 'انصراف'),
        submitBtn
      )
    ));
    submitBtn.addEventListener('click', async () => {
      errEl.classList.add('hidden');
      submitBtn.disabled = true;
      try {
        const res = await api('/orders/' + t.id + '/refund', {
          method: 'POST', body: { reason: reasonInput.value.trim() },
        });
        toast(res.message || 'سفارش لغو شد.', res.result?.customer_notified === false ? 'err' : 'ok');
        modal.close();
        const content = document.getElementById('content');
        if (state.tab === 'orders' && content) await renderOrdersTab(content);
        else if (state.tab === 'wallet' && content) await renderWalletTab(content);
      } catch (err) {
        errEl.textContent = err.message || 'خطا در بازگشت وجه';
        errEl.classList.remove('hidden');
        submitBtn.disabled = false;
        if (err.status === 502 || err.status === 409) await refreshOrdersAfterAction();
      }
    });
    reasonInput.focus();
  }

  function buildTxTable(txs, showUser, withActions) {
    const headers = ['شناسه', ...(showUser ? ['کاربر'] : []), 'نوع', 'پلن', 'مبلغ', 'وضعیت', ...(withActions ? ['ساخت کانفیگ (پنل)'] : []), 'تاریخ', ...(withActions ? ['عملیات'] : [])];
    const rows = txs.map((t) => {
      let actionsCell = null;
      if (withActions) {
        const btns = [];
        if (t.type === 'charge' && t.status === 'pending') {
          const ab = h('button', { class: 'btn sm', type: 'button' }, glyph('check',16), 'تایید شارژ');
          ab.addEventListener('click', () => openChargeApproveModal(t));
          btns.push(ab);
          const rj = h('button', { class: 'btn ghost sm', type: 'button' }, glyph('x',16), 'رد فیش');
          rj.addEventListener('click', () => openChargeRejectModal(t));
          btns.push(rj);
        }
        if (t.type === 'charge' && t.has_receipt) {
          const rb = h('button', { class: 'btn ghost sm', type: 'button' }, glyph('camera',16), 'مشاهده فیش');
          rb.addEventListener('click', () => window.open('/admin/api/orders/' + t.id + '/receipt', '_blank'));
          btns.push(rb);
        }
        if (t.type === 'purchase' && t.status === 'awaiting_delivery') {
          const b = h('button', { class: 'btn sm', type: 'button' }, 'تایید و ساخت کانفیگ');
          b.addEventListener('click', () => runOrderAction(t, 'approve', b));
          btns.push(b);
        } else if (t.type === 'purchase' && t.status === 'failed') {
          const b = h('button', { class: 'btn sm', type: 'button' }, glyph('rotate-cw',16), 'تلاش مجدد');
          b.addEventListener('click', () => runOrderAction(t, 'retry', b));
          btns.push(b);
        }
        const retryRefund = t.status === 'refund_pending';
        const needsReview = t.provisioning_status === 'uncertain' ||
          (t.provisioning_applied && t.provisioning_action === 'extend');
        if (t.type === 'purchase' && !t.refunded_at && (retryRefund ||
            (['awaiting_delivery', 'failed', 'pending'].includes(t.status) && !needsReview))) {
          const rb = h('button', { class: 'btn ghost sm', type: 'button' },
            retryRefund ? 'تلاش مجدد بازپرداخت' : 'عدم ارسال و بازگشت وجه به کیف پول');
          rb.addEventListener('click', () => runOrderRefund(t, rb));
          btns.push(rb);
        }
        actionsCell = h('td', null, btns.length ? h('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } }, btns) : h('span', { class: 'muted' }, '—'));
      }
      return h('tr', null,
        h('td', { class: 'mono' }, '#' + t.id),
        showUser ? h('td', null, h('bdi', null, t.first_name || t.username || '—'), h('small', { class: 'mono customer-id' }, String(t.user_id))) : null,
        h('td', null, TX_TYPE_LABEL[t.type] || t.type),
        h('td', null,
          h('div', null, t.plan_title || t.plan_key || '—'),
          (t.plan_type === 'custom_volume' || t.plan_key === 'custom_volume') && t.volume_gb != null
            ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '2px', whiteSpace: 'normal' } },
                'حجم دلخواه: ' + fa(t.volume_gb) + ' گیگابایت' +
                (t.price_per_gb != null ? ' • هر گیگابایت: ' + fmtToman(t.price_per_gb) : ''))
            : null
        ),
        h('td', null,
          h('strong', null, t.type === 'purchase' || t.amount ? fmtToman(t.amount) : '—'),
          t.discount_code ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '2px' } },
            t.discount_code + ' — تخفیف ' + fmtToman(t.discount_amount || 0)) : null,
          (t.type === 'purchase' && t.payment_state) ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '2px' } },
            (PAYMENT_STATE_LABEL[t.payment_state] || t.payment_state)) : null,
          (t.type === 'purchase' && t.payment_method) ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '2px' } },
            'روش پرداخت: ' + (PAYMENT_METHOD_LABEL[t.payment_method] || t.payment_method)) : null,
          (t.type === 'purchase' && t.refunded_by) ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '2px', whiteSpace: 'normal' } },
            'بازگشت وجه توسط ' + t.refunded_by + (t.refund_reason ? ' — ' + t.refund_reason : '')) : null,
          (t.type === 'purchase' && t.refunded_at) ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '2px' } },
            'بازگشت وجه: ' + fmtToman(t.refund_amount)) : null,
          (t.type === 'charge' && t.status === 'rejected' && t.reject_reason) ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '2px', whiteSpace: 'normal' } },
            'دلیل رد: ' + t.reject_reason) : null
        ),
        txStatusCell(t),
        withActions ? h('td', { class: 'wrap' }, provisioningCell(t)) : null,
        h('td', { class: 'mono' }, (t.created_at || '').slice(0, 16)),
        actionsCell
      );
    });
    return h('div', { class: 'table-wrap transaction-scroll', tabindex:'0', role:'region', 'aria-label':'تراکنش‌ها' },
      h('table', { class: 'tbl' },
        h('thead', null, h('tr', null, headers.map((x) => h('th', null, x)))),
        h('tbody', null, rows)
      )
    );
  }

  async function renderUsersTab(content) {
    const u = state.users;
    const qs = new URLSearchParams({ page: String(u.page), per_page: String(u.perPage) });
    if (u.q) qs.set('q', u.q);
    const data = await api('/users?' + qs.toString());
    if (state.tab !== 'users' || !content.isConnected) return;

    const searchInput = h('input', { class: 'input', type: 'search', 'aria-label':'جستجوی کاربران', placeholder: 'جستجو با آیدی، نام یا نام کاربری…' });
    searchInput.value = u.q;
    const doSearch = () => { u.q = searchInput.value.trim(); u.page = 1; renderUsersTab(content); };
    searchInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); doSearch(); } });

    const rows = data.users.map((user) => h('tr', null,
      h('td', { class: 'mono' }, String(user.telegram_id)),
      h('td', null, h('div', {class:'user-name'}, h('span', {class:'avatar tone-' + user.telegram_id % 5, 'aria-hidden':'true'}, Array.from(user.first_name || user.username || '؟')[0]), h('bdi', null, user.first_name || '—'))),
      h('td', { class: 'mono' }, user.username ? '@' + user.username : '—'),
      h('td', null, fmtToman(user.wallet_balance)),
      h('td', null, fa(user.invite_count || 0)),
      h('td', null, user.is_banned ? h('span', { class: 'badge red' }, 'مسدود') : h('span', { class: 'badge green' }, 'فعال')),
      h('td', { class: 'mono' }, (user.created_at || '').slice(0, 16)),
      h('td', null, h('button', { class: 'btn ghost sm', type: 'button', onClick: () => openUserModal(user.telegram_id, content) }, 'جزئیات'))
    ));

    const totalPages = Math.max(1, Math.ceil((data.total || 0) / u.perPage));
    const pager = h('div', { class: 'pager' },
      h('button', { class: 'btn ghost sm', type: 'button', disabled: u.page <= 1, onClick: () => { u.page -= 1; renderUsersTab(content); } }, 'قبلی'),
      h('span', null, 'صفحه ' + fa(u.page) + ' از ' + fa(totalPages) + ' (مجموع ' + fa(data.total) + ' کاربر)'),
      h('button', { class: 'btn ghost sm', type: 'button', disabled: u.page >= totalPages, onClick: () => { u.page += 1; renderUsersTab(content); } }, 'بعدی')
    );

    content.replaceChildren(h('section', { class: 'card' },
      h('div', { class: 'card-head' }, h('h2', null, 'کاربران ربات'), h('span', { class: 'muted' }, 'مجموع ' + fa(data.total))),
      h('div', { class: 'toolbar' },
        searchInput,
        h('button', { class: 'btn sm', type: 'button', onClick: doSearch }, 'جستجو')
      ),
      data.users.length
        ? h('div', { class: 'table-wrap' },
            h('table', { class: 'tbl' },
              h('thead', null, h('tr', null, ['آیدی تلگرام', 'نام', 'نام کاربری', 'موجودی کل کیف پول', 'دعوت‌ها', 'وضعیت', 'تاریخ عضویت', ''].map((x) => h('th', null, x)))),
              h('tbody', null, rows)
            ))
        : h('div', { class: 'empty' }, 'کاربری یافت نشد.'),
      pager
    ));
  }

  async function openUserModal(tgId, content) {
    let data;
    try {
      data = await api('/users/' + tgId);
    } catch (err) {
      toast(err.message, 'err');
      return;
    }
    const holder = h('div');
    const fill = () => {
      const u = data.user;
      const infoRows = [
        ['آیدی تلگرام', String(u.telegram_id)],
        ['نام', u.first_name || '—'],
        ['نام کاربری', u.username ? '@' + u.username : '—'],
        ['موجودی کل کیف پول', u.balance_text],
        ['رزرو شده', u.held_text],
        ['قابل استفاده', u.available_text],
        ['تعداد دعوت موفق', fa(u.invite_count || 0)],
        ['معرف (referred_by)', u.referred_by ? String(u.referred_by) : '—'],
        ['تاریخ عضویت', u.created_at || '—'],
      ];
      const banBtn = h('button', {
        class: 'btn sm ' + (u.is_banned ? '' : 'danger'),
        type: 'button',
        onClick: async () => {
          const next = !u.is_banned;
          const ok = await confirmDialog(
            next ? 'مسدود کردن کاربر' : 'رفع مسدودی',
            next ? 'آیا می‌خواهید این کاربر را مسدود کنید؟' : 'آیا می‌خواهید مسدودی این کاربر را بردارید؟',
            next ? 'مسدود کن' : 'رفع مسدودی', next
          );
          if (!ok) return;
          try {
            await api('/users/' + u.telegram_id + '/ban', { method: 'POST', body: { banned: next } });
            u.is_banned = next;
            toast(next ? 'کاربر مسدود شد.' : 'مسدودی کاربر برداشته شد.', 'ok');
            fill();
            if (state.tab === 'users' && content.isConnected) renderUsersTab(content);
          } catch (err) {
            toast(err.message, 'err');
          }
        },
      }, u.is_banned ? 'رفع مسدودی' : 'مسدود کردن');

      clear(holder).append(
        h('h3', null, 'جزئیات کاربر'),
        h('div', { class: 'table-wrap', style: { marginBottom: '12px' } },
          h('table', { class: 'tbl', style: { minWidth: '0' } },
            h('tbody', null, infoRows.map(([k, v]) => h('tr', null, h('th', null, k), h('td', { class: 'wrap' }, v))))
          )
        ),
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px', gap: '8px', flexWrap: 'wrap' } },
          h('div', { style: { display: 'flex', gap: '8px', alignItems: 'center' } },
            h('strong', null, 'وضعیت:'),
            u.is_banned ? h('span', { class: 'badge red' }, 'مسدود') : h('span', { class: 'badge green' }, 'فعال')
          ),
          banBtn
        ),
        h('strong', null, 'تراکنش‌ها'),
        (data.transactions && data.transactions.length)
          ? h('div', { style: { marginTop: '8px' } }, buildTxTable(data.transactions, false))
          : h('div', { class: 'empty' }, 'این کاربر تراکنشی ندارد.'),
        h('div', { class: 'modal-actions' },
          h('button', { class: 'btn ghost sm', type: 'button', onClick: () => modal.close() }, 'بستن')
        )
      );
    };
    if (!content.isConnected) return;
    fill();
    const modal = openModal(holder, { wide: true });
  }

  // ===================== سفارش‌ها / تراکنش‌ها =====================
  async function renderOrdersTab(content) {
    const tx = state.txs;
    const qs = new URLSearchParams({ page: String(tx.page), per_page: String(tx.perPage) });
    if (tx.type) qs.set('type', tx.type);
    if (tx.status) qs.set('status', tx.status);
    const address = new URLSearchParams(qs);
    address.delete('per_page');
    if (tx.page === 1) address.delete('page');
    history.replaceState(null, '', '#orders' + (address.size ? '?' + address : ''));
    const data = await api('/transactions?' + qs.toString());
    if (state.tab !== 'orders' || !content.isConnected || location.hash !== '#orders' + (address.size ? '?' + address : '')) return;

    const typeSel = h('select', { class: 'select', 'aria-label': 'نوع تراکنش', onChange: () => { tx.type = typeSel.value; tx.page = 1; renderOrdersTab(content); } },
      h('option', { value: '' }, 'همه انواع'),
      h('option', { value: 'purchase' }, 'خرید سرویس'),
      h('option', { value: 'charge' }, 'شارژ کیف پول')
    );
    typeSel.value = tx.type;
    const statusSel = h('select', { class: 'select', 'aria-label': 'وضعیت تراکنش', onChange: () => { tx.status = statusSel.value; tx.page = 1; renderOrdersTab(content); } },
      h('option', { value: '' }, 'همه وضعیت‌ها'),
      Object.entries(TX_STATUS_LABEL).map(([k, v]) => h('option', { value: k }, v))
    );
    statusSel.value = tx.status;

    const totalPages = Math.max(1, Math.ceil((data.total || 0) / tx.perPage));
    const pager = h('div', { class: 'pager' },
      h('button', { class: 'btn ghost sm', type: 'button', disabled: tx.page <= 1, onClick: () => { tx.page -= 1; renderOrdersTab(content); } }, 'قبلی'),
      h('span', null, 'صفحه ' + fa(tx.page) + ' از ' + fa(totalPages) + ' (مجموع ' + fa(data.total) + ')'),
      h('button', { class: 'btn ghost sm', type: 'button', disabled: tx.page >= totalPages, onClick: () => { tx.page += 1; renderOrdersTab(content); } }, 'بعدی')
    );

    content.replaceChildren(h('section', { class: 'card' },
      h('div', { class: 'card-head' }, h('h2', null, 'سفارش‌ها و تراکنش‌ها'), h('span', { class: 'muted' }, 'مجموع ' + fa(data.total))),
      h('div', { class: 'toolbar' }, typeSel, statusSel),
      data.transactions.length ? buildTxTable(data.transactions, true, true) : h('div', { class: 'empty' }, 'تراکنشی یافت نشد.'),
      pager
    ));
  }

  // ===================== کیف پول: دفتر تراکنش و بازپرداخت‌ها =====================
  async function renderWalletTab(content) {
    const w = state.wallet;
    const qs = new URLSearchParams({ page: String(w.page), per_page: String(w.perPage) });
    if (w.userId) qs.set('user_id', w.userId);
    const [ledger, candidates] = await Promise.all([
      api('/wallet/ledger?' + qs.toString()),
      api('/wallet/refund-candidates'),
    ]);
    if (state.tab !== 'wallet' || !content.isConnected) return;

    // سفارش‌های تحویل‌نشده‌ای که قبلاً از کیف پول کسر شده‌اند
    const candRows = (candidates.candidates || []).map((c) => h('tr', null,
      h('td', { class: 'mono' }, '#' + c.id),
      h('td', null, h('span', { class: 'mono' }, String(c.user_id)), c.username ? ' (@' + c.username + ')' : '', c.first_name ? ' — ' + c.first_name : ''),
      h('td', null, c.amount_text),
      h('td', null, c.plan_key || '—'),
      h('td', null, txStatusBadge(c.status)),
      h('td', { class: 'mono' }, (c.created_at || '').slice(0, 16)),
      h('td', null, h('button', { class: 'btn sm danger', type: 'button', onClick: (e) => runOrderRefund(c, e.currentTarget) }, 'بازپرداخت به کیف پول'))
    ));
    const candidatesCard = h('section', { class: 'card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'سفارش‌های کسرشده بدون تحویل (نیازمند بررسی/بازپرداخت)'),
        h('span', { class: 'muted' }, 'مجموع ' + fa((candidates.candidates || []).length))
      ),
      h('div', { class: 'muted', style: { marginBottom: '10px', fontSize: '13px' } },
        'این سفارش‌ها قبلاً از کیف پول کاربر کسر شده‌اند اما تحویل نشده‌اند. بازپرداخت فقط با تایید شما انجام می‌شود و مبلغ را به کیف پول کاربر برمی‌گرداند (در دفتر کیف پول ثبت می‌شود).'),
      candRows.length
        ? h('div', { class: 'table-wrap' },
            h('table', { class: 'tbl' },
              h('thead', null, h('tr', null, ['شناسه', 'کاربر', 'مبلغ', 'پلن', 'وضعیت', 'تاریخ', 'عملیات'].map((x) => h('th', null, x)))),
              h('tbody', null, candRows)
            ))
        : h('div', { class: 'empty' }, 'سفارش کسرشده و تحویل‌نشده‌ای وجود ندارد.')
    );

    const userInput = h('input', { class: 'input', type: 'search', 'aria-label':'فیلتر با آیدی عددی کاربر', placeholder: 'فیلتر با آیدی عددی کاربر…', dir: 'ltr' });
    userInput.value = w.userId;
    const applyFilter = () => {
      w.userId = userInput.value.trim();
      if (w.userId && !/^\d+$/.test(w.userId)) { toast('آیدی کاربر باید عددی باشد.', 'err'); return; }
      w.page = 1;
      renderWalletTab(content);
    };
    userInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); applyFilter(); } });

    const summary = ledger.summary;
    const summaryBox = summary ? h('div', { class: 'mini-stats', style: { marginBottom: '10px' } },
      h('div', { class: 'mini-stat' }, h('span', null, 'موجودی کل'), h('strong', null, summary.balance_text)),
      h('div', { class: 'mini-stat' }, h('span', null, 'رزروشده (هولد فعال)'), h('strong', null, summary.held_text)),
      h('div', { class: 'mini-stat' }, h('span', null, 'قابل‌استفاده'), h('strong', null, summary.available_text))
    ) : null;

    const ledgerRows = (ledger.entries || []).map((e) => h('tr', null,
      h('td', { class: 'mono' }, (e.created_at || '').slice(0, 19)),
      h('td', null, h('span', { class: 'mono' }, String(e.user_id)), e.username ? ' (@' + e.username + ')' : ''),
      h('td', null, e.type_label),
      h('td', { class: 'ledger-amount ' + (e.is_credit ? 'credit' : 'debit') },
        (e.is_credit ? '+' : '−') + ' ' + e.amount_text),
      h('td', null, e.hold_amount ? ((e.hold_amount > 0 ? '+' : '−') + ' ' + e.hold_amount_text) : '—'),
      h('td', null, e.balance_text),
      h('td', null, e.available_text),
      h('td', { class: 'mono' }, e.transaction_id ? '#' + e.transaction_id : '—'),
      h('td', { class: 'wrap' }, e.description || '—')
    ));

    const totalPages = Math.max(1, Math.ceil((ledger.total || 0) / w.perPage));
    const pager = h('div', { class: 'pager' },
      h('button', { class: 'btn ghost sm', type: 'button', disabled: w.page <= 1, onClick: () => { w.page -= 1; renderWalletTab(content); } }, 'قبلی'),
      h('span', null, 'صفحه ' + fa(w.page) + ' از ' + fa(totalPages) + ' (مجموع ' + fa(ledger.total || 0) + ' رکورد)'),
      h('button', { class: 'btn ghost sm', type: 'button', disabled: w.page >= totalPages, onClick: () => { w.page += 1; renderWalletTab(content); } }, 'بعدی')
    );

    const ledgerCard = h('section', { class: 'card' },
      h('div', { class: 'card-head' }, h('h2', null, 'دفتر تراکنش‌های کیف پول'), h('span', { class: 'muted' }, 'تمام شارژ، رزرو، پرداخت، آزادسازی و بازپرداخت‌ها')),
      h('div', { class: 'toolbar' }, userInput,
        h('button', { class: 'btn sm', type: 'button', onClick: applyFilter }, 'فیلتر'),
        w.userId ? h('button', { class: 'btn ghost sm', type: 'button', onClick: () => { w.userId = ''; w.page = 1; renderWalletTab(content); } }, 'حذف فیلتر') : null
      ),
      summaryBox,
      ledgerRows.length
        ? h('div', { class: 'table-wrap' },
            h('table', { class: 'tbl' },
              h('thead', null, h('tr', null, ['تاریخ', 'کاربر', 'نوع', 'مبلغ', 'اثر روی رزرو', 'موجودی کل', 'موجودی قابل‌استفاده', 'تراکنش', 'توضیح'].map((x) => h('th', null, x)))),
              h('tbody', null, ledgerRows)
            ))
        : h('div', { class: 'empty' }, 'رکوردی در دفتر کیف پول یافت نشد.'),
      pager
    );

    content.replaceChildren(candidatesCard, ledgerCard);
  }

  // ===================== تنظیمات اعلان‌ها =====================
  function buildMembershipCard(data) {
    const ms = data.membership || {};
    const enabledCb = h('input', { type: 'checkbox', id: 'set-membership-enabled' });
    enabledCb.checked = !!ms.enabled;
    const badge = h('span', { class: 'badge ' + (ms.enabled ? 'green' : 'red'), id: 'set-membership-status' },
      ms.enabled ? 'روشن' : 'خاموش');
    enabledCb.addEventListener('change', () => {
      badge.textContent = enabledCb.checked ? 'روشن' : 'خاموش';
      badge.className = 'badge ' + (enabledCb.checked ? 'green' : 'red');
    });
    const allowCb = h('input', { type: 'checkbox', id: 'set-membership-allow-on-error' });
    allowCb.checked = ms.allow_on_error !== false;
    const verifiedCount = h('span', { id: 'set-membership-verified-count' }, 'کاربران تأییدشده: ' + fa(ms.verified_count || 0));
    const channelsBox = h('div', { id: 'set-membership-channels' });

    function addChannelRow(channel) {
      const ch = channel || {};
      const chatInput = h('input', {
        class: 'input membership-chat-id', type: 'text', dir: 'ltr', autocomplete: 'off',
        placeholder: '-1001234567890 یا @channel', value: ch.chat_id || '',
      });
      const urlInput = h('input', {
        class: 'input membership-join-url', type: 'text', dir: 'ltr', autocomplete: 'off',
        placeholder: 'https://t.me/+InviteLink', value: ch.join_url || '',
      });
      const labelInput = h('input', {
        class: 'input membership-label', type: 'text', autocomplete: 'off',
        placeholder: 'برچسب دکمه (اختیاری — پیش‌فرض: عضویت در کانال)', value: ch.label || '',
      });
      const row = h('div', { class: 'membership-channel-row' },
        h('div', { class: 'channel-row-head' },
          h('span', null, 'کانال'),
          h('button', {
            class: 'icon-btn danger membership-remove', type: 'button',
            title: 'حذف کانال', 'aria-label': 'حذف کانال',
            onClick: () => row.remove(),
          }, glyph('x', 16))
        ),
        h('div', { class: 'membership-channel-grid' },
          h('div', { class: 'field' },
            h('label', null, 'شناسه کانال (Channel ID یا @username)'),
            chatInput
          ),
          h('div', { class: 'field' },
            h('label', null, 'لینک عضویت / دعوت کانال (URL دکمه)'),
            urlInput
          ),
          h('div', { class: 'field' },
            h('label', null, 'برچسب دکمه این کانال (اختیاری)'),
            labelInput
          )
        )
      );
      channelsBox.appendChild(row);
    }

    function collectChannels() {
      return Array.from(channelsBox.querySelectorAll('.membership-channel-row')).map((row) => ({
        chat_id: (row.querySelector('.membership-chat-id').value || '').trim(),
        join_url: (row.querySelector('.membership-join-url').value || '').trim(),
        label: (row.querySelector('.membership-label').value || '').trim(),
      }));
    }

    const initialChannels = Array.isArray(ms.channels) ? ms.channels : [];
    if (initialChannels.length) initialChannels.forEach((ch) => addChannelRow(ch));
    else addChannelRow(null);

    const addBtn = h('button', {
      class: 'btn ghost sm', id: 'set-membership-add-channel', type: 'button',
      onClick: () => addChannelRow(null),
    }, glyph('plus', 16), 'افزودن کانال');

    const errBox = h('div', { class: 'field-error hidden', id: 'set-membership-error' });
    const testBox = h('div', { id: 'set-membership-test-result' });
    const testBtn = h('button', {
      class: 'btn ghost', id: 'set-membership-test', type: 'button',
    }, 'تست وضعیت ربات در کانال');
    testBtn.addEventListener('click', async () => {
      testBtn.disabled = true;
      clear(testBox).appendChild(h('div', { class: 'muted' }, 'در حال تست وضعیت ربات در کانال‌ها…'));
      const channels = collectChannels().filter((ch) => ch.chat_id);
      try {
        const res = await api('/membership/test', { method: 'POST', body: { channels } });
        const rows = res.results || [];
        clear(testBox);
        if (!rows.length) {
          testBox.appendChild(h('div', { class: 'muted' }, 'نتیجه‌ای برای نمایش نیست.'));
        }
        rows.forEach((r) => {
          const ok = !!r.ok;
          const metaParts = ['شناسه: ' + (r.chat_id || '—')];
          if (r.bot_status) metaParts.push('وضعیت ربات: ' + r.bot_status);
          if (r.members_count != null) metaParts.push('تعداد اعضا: ' + fa(r.members_count));
          if (r.title) metaParts.push('عنوان: ' + r.title);
          testBox.appendChild(h('div', { class: 'test-result-row ' + (ok ? 'ok' : 'err') },
            h('strong', null, (ok ? 'موفق: ' : 'ناموفق: ') + (r.title || r.chat_id || 'کانال')),
            h('div', { class: 'result-detail' }, r.message || ''),
            h('div', { class: 'result-detail mono', style: { direction: 'rtl', unicodeBidi: 'plaintext' } }, metaParts.join(' — '))
          ));
        });
      } catch (err) {
        clear(testBox).appendChild(h('div', { class: 'field-error' },
          (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در تست کانال'));
      } finally {
        testBtn.disabled = false;
      }
    });

    const saveBtn = h('button', {
      class: 'btn', id: 'set-save-membership', type: 'button',
    }, 'ذخیره تنظیمات عضویت اجباری');
    saveBtn.addEventListener('click', async () => {
      saveBtn.disabled = true;
      errBox.classList.add('hidden');
      const body = {
        membership: {
          enabled: enabledCb.checked,
          allow_on_error: allowCb.checked,
          channels: collectChannels(),
        },
      };
      try {
        const res = await api('/settings', { method: 'PUT', body });
        const saved = res.membership || body.membership;
        enabledCb.checked = !!saved.enabled;
        allowCb.checked = saved.allow_on_error !== false;
        badge.textContent = saved.enabled ? 'روشن' : 'خاموش';
        badge.className = 'badge ' + (saved.enabled ? 'green' : 'red');
        if (res.membership && res.membership.verified_count != null) {
          verifiedCount.textContent = 'کاربران تأییدشده: ' + fa(res.membership.verified_count || 0);
        }
        toast('تنظیمات عضویت اجباری ذخیره شد و بلافاصله اعمال می‌شود.', 'ok');
      } catch (err) {
        errBox.textContent = (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در ذخیره';
        errBox.classList.remove('hidden');
      } finally {
        saveBtn.disabled = false;
      }
    });

    const textKeys = (ms.text_keys || [
      'membership_welcome_join_text', 'membership_join_notice_text', 'membership_btn_join', 'membership_btn_check',
      'membership_not_joined_text', 'membership_success_text', 'membership_blocked_text',
    ]);
    return h('section', { class: 'card settings-card', id: 'membership-settings-card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'عضویت اجباری در کانال'),
        h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' } },
          h('span', { class: 'badge blue', id: 'set-membership-verified-count-wrap' }, verifiedCount),
          badge
        )
      ),
      h('div', { class: 'membership-policy' },
        h('div', null,
          h('p', { class: 'hint' },
            'وقتی روشن باشد، کاربران غیرادمین تا زمانی که در همه کانال‌های زیر عضو نشوند نمی‌توانند از امکانات ربات (منو، دستورها، خرید، کیف پول، تست رایگان و…) استفاده کنند. ' +
            'کاربر باید در همه کانال‌ها عضو شود؛ برای هر کانال یک دکمه لینک و یک دکمه «✅ عضو شدم» نمایش داده می‌شود. ادمین‌های ADMIN_IDS همیشه مجاز هستند و پیام‌های همگانی/سیستمی از این بررسی معاف‌اند.'
          ),
          h('label', { class: 'check-row' },
            enabledCb,
            h('div', null,
              h('strong', null, 'فعال بودن عضویت اجباری'),
              h('div', { class: 'muted' },
                'پیش‌فرض خاموش است تا زمان تنظیم کانال‌ها. اگر خاموش باشد هیچ بررسی عضویتی انجام نمی‌شود.')
            )
          )
        ),
        h('div', null,
          h('label', { class: 'check-row' },
            allowCb,
            h('div', null,
              h('strong', null, 'اجازه دادن به کاربران هنگام خطای بررسی عضویت (پیشنهادشده)'),
              h('div', { class: 'muted' },
                'اگر getChatMember خطا داد (ربات ادمین نیست، شناسه اشتباه، 429/خطای API) و این گزینه روشن باشد، کاربران موقتاً مجاز می‌شوند تا فروشگاه از کار نیفتد؛ خطا برای ادمین‌ها (با محدودیت نرخ) ارسال می‌شود. اگر خاموش باشد، در زمان خطا کاربران غیرادمین مسدود می‌مانند.')
            )
          ),
          h('div', { class: 'hint' },
            'متن‌ها و برچسب‌های دکمه‌ها از تب «متن‌ها» قابل ویرایش هستند: ' + textKeys.join('، '))
        )
      ),
      h('div', { class: 'membership-channels' },
        h('h3', null, 'کانال‌ها'),
        h('div', { class: 'hint' },
          'برای هر کانال، شناسه عددی (مثل -1001234567890) یا @username را برای بررسی getChatMember و لینک عضویت/دعوت را برای دکمه شیشه‌ای وارد کنید. ' +
          'برای کانال خصوصی، شناسه عددی کانال را وارد و لینک دعوت آن را قرار دهید. ربات باید در هر کانال ادمین باشد.'),
        channelsBox,
        addBtn
      ),
      errBox,
      h('div', { class: 'settings-actions' },
        saveBtn,
        testBtn,
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('texts') }, 'ویرایش متن‌های عضویت اجباری')
      ),
      testBox
    );
  }

  async function renderSettingsTab(content) {
    const data = await api('/settings');
    if (state.tab !== 'settings' || !content.isConnected) return;

    const toggle = h('input', { type: 'checkbox', id: 'set-new-user-notify' });
    toggle.checked = !!data.new_user_notify;
    const ta = h('textarea', {
      class: 'textarea', id: 'set-new-user-notify-text', rows: '10', spellcheck: 'false', dir: 'auto',
    });
    ta.value = data.new_user_notify_text || '';
    const errEl = h('div', { class: 'field-error hidden' });
    const vars = data.new_user_notify_variables || [];
    const saveBtn = h('button', { class: 'btn', id: 'set-save-notifications', type: 'button' }, 'ذخیره تنظیمات');
    saveBtn.addEventListener('click', async () => {
      saveBtn.disabled = true;
      errEl.classList.add('hidden');
      try {
        const res = await api('/settings', {
          method: 'PUT',
          body: { new_user_notify: toggle.checked, new_user_notify_text: ta.value },
        });
        ta.value = res.new_user_notify_text || ta.value;
        toast('تنظیمات اعلان‌ها ذخیره شد و بلافاصله اعمال می‌شود.', 'ok');
      } catch (err) {
        errEl.textContent = (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در ذخیره';
        errEl.classList.remove('hidden');
      } finally {
        saveBtn.disabled = false;
      }
    });

    const newUserCard = h('section', { class: 'card settings-card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'اعلان کاربر جدید به ادمین‌ها'),
        h('span', { class: 'muted' }, 'فقط برای اولین /start هر کاربر')
      ),
      h('label', { class: 'check-row' },
        toggle,
        h('div', null,
          h('strong', null, 'ارسال اعلان عضویت کاربر جدید'),
          h('div', { class: 'muted' },
            'وقتی روشن باشد، با اولین /start هر کاربر جدید پیامی شامل آیدی، نام کاربری، نام (کلیک‌پذیر)، زمان عضویت و تعداد کل کاربران برای همه ادمین‌های ADMIN_IDS ارسال می‌شود.')
        )
      ),
      h('div', { class: 'field' },
        h('label', null, 'متن اعلان (قابل ویرایش)'),
        ta
      ),
      h('div', { class: 'vars' },
        vars.length ? vars.map((v) => h('span', { class: 'var-chip mono' }, v)) : null
      ),
      h('div', { class: 'hint' },
        'متغیرهای پرکاربرد: {user_mention} (نام کلیک‌پذیر)، {telegram_id}، {username}، {full_name}، {join_time}، {user_count}. همین متن در تب «متن‌ها» با کلید admin_new_user_notify_text هم قابل ویرایش است.'
      ),
      errEl,
      h('div', { class: 'settings-actions' },
        saveBtn,
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('texts') }, 'رفتن به تب متن‌ها')
      )
    );

    // ---------- حالت تایید خودکار سفارش‌ها ----------
    const mkNum = (id, value, min, max, label, step) => {
      const inp = h('input', { class: 'input', id, type: 'number', min: String(min), max: String(max), step: String(step || '1'), dir: 'ltr' });
      inp.value = value != null ? String(value) : '';
      return h('div', { class: 'field' },
        h('label', null, label),
        inp
      );
    };
    const aa = data.auto_approve || {};
    const aaEnabled = h('input', { type: 'checkbox', id: 'set-auto-approve-enabled' });
    aaEnabled.checked = !!aa.enabled;
    const aaStatusBadge = h('span', { class: 'badge ' + (aa.enabled ? 'green' : 'red'), id: 'set-auto-approve-status' },
      aa.enabled ? 'روشن' : 'خاموش');
    const aaLabels = {
      wallet: 'فقط پرداخت از کیف پول (پیش‌فرض)',
      wallet_receipt: 'کیف پول + کارت‌به‌کارت/فیش',
      all: 'همه سفارش‌ها',
    };
    const aaScopeOptions = data.auto_approve_scopes || Object.entries(aaLabels).map(([key, label]) => ({ key, label }));
    const aaScope = h('select', { class: 'select', id: 'set-auto-approve-scope' },
      aaScopeOptions.map((o) => h('option', { value: o.key }, o.label || aaLabels[o.key] || o.key))
    );
    aaScope.value = aa.scope || 'wallet';
    const aaMaxAmount = mkNum('set-auto-approve-max-amount', aa.max_amount != null ? aa.max_amount : 0, 0, 1000000000000, 'سقف مبلغ خرید (تومان — ۰ = بدون محدودیت)');
    const aaDailyLimit = mkNum('set-auto-approve-daily-limit', aa.daily_limit_per_user != null ? aa.daily_limit_per_user : 0, 0, 1000, 'سقف تعداد سفارش خودکار هر کاربر در روز (۰ = بدون محدودیت)');
    const aaErr = h('div', { class: 'field-error hidden' });
    const aaSave = h('button', { class: 'btn', id: 'set-save-auto-approve', type: 'button' }, 'ذخیره تنظیمات تایید خودکار');
    aaEnabled.addEventListener('change', () => {
      aaStatusBadge.textContent = aaEnabled.checked ? 'روشن' : 'خاموش';
      aaStatusBadge.className = 'badge ' + (aaEnabled.checked ? 'green' : 'red');
    });
    aaSave.addEventListener('click', async () => {
      aaSave.disabled = true;
      aaErr.classList.add('hidden');
      const body = {
        auto_approve: {
          enabled: aaEnabled.checked,
          scope: aaScope.value,
          max_amount: Number(aaMaxAmount.querySelector('input').value),
          daily_limit_per_user: Number(aaDailyLimit.querySelector('input').value),
        },
      };
      try {
        const res = await api('/settings', { method: 'PUT', body });
        const saved = res.auto_approve || body.auto_approve;
        aaEnabled.checked = !!saved.enabled;
        aaStatusBadge.textContent = saved.enabled ? 'روشن' : 'خاموش';
        aaStatusBadge.className = 'badge ' + (saved.enabled ? 'green' : 'red');
        toast('تنظیمات حالت تایید خودکار ذخیره شد و بلافاصله اعمال می‌شود.', 'ok');
      } catch (err) {
        aaErr.textContent = (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در ذخیره';
        aaErr.classList.remove('hidden');
      } finally {
        aaSave.disabled = false;
      }
    });
    const autoApproveCard = h('section', { class: 'card settings-card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'حالت تایید خودکار سفارش‌ها'),
        aaStatusBadge
      ),
      h('label', { class: 'check-row' },
        aaEnabled,
        h('div', null,
          h('strong', null, 'فعال بودن «حالت تایید خودکار»'),
          h('div', { class: 'muted' },
            'وقتی روشن باشد، سفارش‌های خرید واجد شرایط بدون کلیک ادمین تایید و کانفیگ آن‌ها در PasarGuard ساخته و برای کاربر ارسال می‌شود. پیش‌فرض خاموش است.')
        )
      ),
      h('div', { class: 'field' },
        h('label', null, 'دامنه تایید خودکار'),
        aaScope
      ),
      h('div', { class: 'settings-fields' }, aaMaxAmount, aaDailyLimit),
      h('div', { class: 'hint hint-warning' },
        'هشدار: اگر دامنه را «کیف پول + کارت‌به‌کارت/فیش» یا «همه سفارش‌ها» انتخاب کنید، سفارش‌های پرداخت‌شده با فیش/کارت‌به‌کارت بدون بررسی انسانی ادمین به‌صورت خودکار تایید می‌شوند. برای بررسی دستی فیش‌ها، گزینه «فقط پرداخت از کیف پول» را نگه دارید.'),
      h('div', { class: 'hint' },
        'سفارش‌های بالاتر از سقف مبلغ یا خارج از سقف روزانه کاربر، به‌صورت دستی منتظر تایید ادمین می‌مانند. هر تایید خودکار با نشانه auto در تاریخچه سفارش ثبت می‌شود.'),
      aaErr,
      h('div', { class: 'settings-actions' },
        aaSave,
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('texts') }, 'ویرایش متن‌های تایید خودکار')
      )
    );

    // ---------- ارسال فوری کانفیگ برای خرید از کیف پول ----------
    const id = data.instant_delivery || {};
    const idEnabled = h('input', { type: 'checkbox', id: 'set-instant-delivery-enabled' });
    idEnabled.checked = id.enabled !== false;
    const idStatusBadge = h('span', { class: 'badge ' + (idEnabled.checked ? 'green' : 'red'), id: 'set-instant-delivery-status' },
      idEnabled.checked ? 'روشن' : 'خاموش');
    idEnabled.addEventListener('change', () => {
      idStatusBadge.textContent = idEnabled.checked ? 'روشن' : 'خاموش';
      idStatusBadge.className = 'badge ' + (idEnabled.checked ? 'green' : 'red');
    });
    const idMaxAmount = mkNum(
      'set-instant-delivery-max-amount',
      id.max_amount ? id.max_amount : '',
      0, 1000000000000,
      'حداکثر مبلغ هر خرید فوری (تومان — خالی = بدون محدودیت)'
    );
    idMaxAmount.querySelector('input').placeholder = 'خالی = بدون محدودیت';
    const idErr = h('div', { class: 'field-error hidden', id: 'set-instant-delivery-error' });
    const idSave = h('button', { class: 'btn', id: 'set-save-instant-delivery', type: 'button' }, 'ذخیره تنظیمات ارسال فوری');
    idSave.addEventListener('click', async () => {
      idSave.disabled = true;
      idErr.classList.add('hidden');
      const rawMax = (idMaxAmount.querySelector('input').value || '').trim();
      const maxAmount = rawMax === '' ? 0 : Number(rawMax);
      const body = {
        instant_delivery: {
          enabled: idEnabled.checked,
          max_amount: maxAmount,
        },
      };
      try {
        const res = await api('/settings', { method: 'PUT', body });
        const saved = res.instant_delivery || body.instant_delivery;
        idEnabled.checked = saved.enabled !== false;
        idStatusBadge.textContent = idEnabled.checked ? 'روشن' : 'خاموش';
        idStatusBadge.className = 'badge ' + (idEnabled.checked ? 'green' : 'red');
        const savedMax = Number(saved.max_amount || 0);
        idMaxAmount.querySelector('input').value = savedMax > 0 ? String(savedMax) : '';
        toast('تنظیمات ارسال فوری کانفیگ ذخیره شد و بلافاصله اعمال می‌شود.', 'ok');
      } catch (err) {
        idErr.textContent = (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در ذخیره';
        idErr.classList.remove('hidden');
      } finally {
        idSave.disabled = false;
      }
    });
    const instantDeliveryCard = h('section', { class: 'card settings-card', id: 'instant-delivery-settings-card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'ارسال فوری کانفیگ برای خرید از کیف پول'),
        idStatusBadge
      ),
      h('label', { class: 'check-row' },
        idEnabled,
        h('div', null,
          h('strong', null, 'فعال بودن «ارسال فوری کانفیگ برای خرید از کیف پول»'),
          h('div', { class: 'muted' },
            'وقتی روشن باشد، خرید از کیف پول (پس از کد تخفیف) بلافاصله در پنل PasarGuard ساخته و لینک اشتراک + QR برای کاربر ارسال می‌شود و دیگر نیازی به تایید ادمین نیست. پیش‌فرض روشن است.')
        )
      ),
      idMaxAmount,
      h('div', { class: 'hint' },
        'اگر مبلغ سفارش از سقف بیشتر باشد یا این گزینه خاموش باشد، همان مسیر قبلی (حالت تایید خودکار در صورت فعال بودن، وگرنه اعلان ادمین با دکمه‌های تایید/ارسال دستی/بازگشت وجه) اجرا می‌شود. ' +
        'پرداخت‌های فیش/کارت‌به‌کارت و شارژ کیف پول مشمول این گزینه نیستند. پول فقط پس از ساخت موفق کانفیگ از کیف پول کسر می‌شود و در صورت خطا رزرو آزاد و سفارش وارد وضعیت تلاش مجدد می‌شود.'),
      h('div', { class: 'hint' },
        'این گزینه جدا از «حالت تایید خودکار سفارش‌ها» است؛ سفارش‌های تحویل‌شده فوری هرگز دوباره توسط حالت تایید خودکار پردازش نمی‌شوند و هر خرید فوری با نشانه instant/wallet در تاریخچه سفارش ثبت می‌شود.'),
      idErr,
      h('div', { class: 'settings-actions' },
        idSave,
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('texts') }, 'ویرایش متن‌های ارسال فوری')
      )
    );

    // ---------- اعلان‌های کمبود حجم / نزدیک انقضا ----------
    const sn = data.service_notify || {};
    const snEnabled = h('input', { type: 'checkbox', id: 'set-sn-enabled' }); snEnabled.checked = !!sn.enabled;
    const snVolume = h('input', { type: 'checkbox', id: 'set-sn-volume' }); snVolume.checked = !!sn.volume_enabled;
    const snExpiry = h('input', { type: 'checkbox', id: 'set-sn-expiry' }); snExpiry.checked = !!sn.expiry_enabled;
    const snEnded = h('input', { type: 'checkbox', id: 'set-sn-ended' });
    snEnded.checked = sn.ended_enabled != null ? !!sn.ended_enabled : !!sn.expired_enabled;
    const snLowPct = mkNum('set-sn-low-pct', sn.low_volume_percent, 1, 99, 'آستانه عادی کمبود حجم (درصد باقی‌مانده ≤)');
    const snCriticalPct = mkNum('set-sn-critical-pct', sn.critical_volume_percent, 1, 99, 'آستانه هشدار شدید حجم (درصد باقی‌مانده ≤)');
    const snExpiryDays = mkNum('set-sn-expiry-days', sn.expiry_days, 1, 365, 'آستانه عادی نزدیک انقضا (روز باقی‌مانده ≤)');
    const snCriticalDays = mkNum('set-sn-critical-days', sn.critical_expiry_days, 1, 365, 'آستانه هشدار شدید انقضا (روز باقی‌مانده ≤)');
    const snErr = h('div', { class: 'field-error hidden' });
    const snSave = h('button', { class: 'btn', id: 'set-save-service-notify', type: 'button' }, 'ذخیره تنظیمات اعلان سرویس‌ها');
    snSave.addEventListener('click', async () => {
      snSave.disabled = true;
      snErr.classList.add('hidden');
      const body = {
        service_notify: {
          enabled: snEnabled.checked,
          volume_enabled: snVolume.checked,
          expiry_enabled: snExpiry.checked,
          ended_enabled: snEnded.checked,
          low_volume_percent: Number(snLowPct.querySelector('input').value),
          critical_volume_percent: Number(snCriticalPct.querySelector('input').value),
          expiry_days: Number(snExpiryDays.querySelector('input').value),
          critical_expiry_days: Number(snCriticalDays.querySelector('input').value),
        },
      };
      try {
        await api('/settings', { method: 'PUT', body });
        toast('تنظیمات اعلان سرویس‌ها ذخیره شد و بلافاصله اعمال می‌شود.', 'ok');
      } catch (err) {
        snErr.textContent = (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در ذخیره';
        snErr.classList.remove('hidden');
      } finally {
        snSave.disabled = false;
      }
    });
    const textKeys = data.service_notify_text_keys || [];
    const serviceCard = h('section', { class: 'card settings-card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'اعلان‌های کمبود حجم و نزدیک‌شدن به انقضا'),
        h('span', { class: 'muted' }, 'بررسی دوره‌ای سرویس‌ها در پنل PasarGuard')
      ),
      h('label', { class: 'check-row' },
        snEnabled,
        h('div', null,
          h('strong', null, 'فعال بودن کل اعلان‌های سرویس'),
          h('div', { class: 'muted' },
            'حلقه پس‌زمینه هر ' + fa(data.service_notify_interval_minutes != null ? data.service_notify_interval_minutes : 5) + ' دقیقه (قابل تنظیم با SERVICE_NOTIFY_INTERVAL_MINUTES) سرویس‌های مشتریان (پولی و تست) را بررسی می‌کند. هر اعلان برای هر سرویس فقط یک بار ارسال می‌شود و با تمدید/افزایش حجم ریست می‌گردد.')
        )
      ),
      h('label', { class: 'check-row' },
        snVolume,
        h('div', null, h('strong', null, 'اعلان کمبود حجم'), h('div', { class: 'muted' }, 'عادی و هشدار شدید'))
      ),
      h('div', { class: 'settings-fields' }, snLowPct, snCriticalPct),
      h('label', { class: 'check-row' },
        snExpiry,
        h('div', null, h('strong', null, 'اعلان نزدیک‌شدن به انقضا'), h('div', { class: 'muted' }, 'عادی و هشدار شدید'))
      ),
      h('div', { class: 'settings-fields' }, snExpiryDays, snCriticalDays),
      h('label', { class: 'check-row' },
        snEnded,
        h('div', null,
          h('strong', null, 'اعلان پایان سرویس (منقضی شدن یا پایان کامل حجم)'),
          h('div', { class: 'muted' },
            'برای هر سرویس پولی و تست، یک بار پس از پایان ارسال می‌شود؛ متن جدا برای تست و سرویس پولی و برچسب دکمه «تمدید سرویس» قابل ویرایش است.')
        )
      ),
      h('div', { class: 'hint' },
        'متن‌های اعلان‌ها و برچسب دکمه‌ها از تب «متن‌ها» قابل ویرایش هستند: ' + textKeys.join('، ')),
      snErr,
      h('div', { class: 'settings-actions' },
        snSave,
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('texts') }, 'ویرایش متن‌های اعلان‌ها')
      )
    );

    // ---------- تست رایگان (Trial) ----------
    const tr = data.trial || {};
    const trEnabled = h('input', { type: 'checkbox', id: 'set-trial-enabled' });
    trEnabled.checked = !!tr.enabled;
    const trDataGb = mkNum('set-trial-data-gb', tr.data_gb != null ? tr.data_gb : 1, 0.01, 1000, 'حجم تست (گیگابایت)', '0.01');
    const trDuration = mkNum('set-trial-duration-hours', tr.duration_hours != null ? tr.duration_hours : 5, 1, 720, 'مدت اعتبار (ساعت)', '1');
    const trConn = mkNum('set-trial-connection-limit', tr.connection_limit != null ? tr.connection_limit : 2, 0, 100, 'محدودیت دستگاه/HWID (۰ = نامحدود)', '1');
    const trErr = h('div', { class: 'field-error hidden' });
    const trSave = h('button', { class: 'btn', id: 'set-save-trial', type: 'button' }, 'ذخیره تنظیمات تست رایگان');
    trSave.addEventListener('click', async () => {
      trSave.disabled = true;
      trErr.classList.add('hidden');
      const body = {
        trial: {
          enabled: trEnabled.checked,
          data_gb: Number(trDataGb.querySelector('input').value),
          duration_hours: Number(trDuration.querySelector('input').value),
          connection_limit: Number(trConn.querySelector('input').value),
        },
      };
      try {
        await api('/settings', { method: 'PUT', body });
        toast('تنظیمات تست رایگان ذخیره شد و بلافاصله اعمال می‌شود.', 'ok');
      } catch (err) {
        trErr.textContent = (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در ذخیره';
        trErr.classList.remove('hidden');
      } finally {
        trSave.disabled = false;
      }
    });
    const trialTextKeys = data.trial_text_keys || [];
    const trialCard = h('section', { class: 'card settings-card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'تست رایگان (دریافت تست)'),
        h('span', { class: 'muted' }, 'هر کاربر تلگرام فقط یک بار')
      ),
      h('label', { class: 'check-row' },
        trEnabled,
        h('div', null,
          h('strong', null, 'فعال بودن دکمه «دریافت تست»'),
          h('div', { class: 'muted' },
            'با غیرفعال شدن، کاربر با زدن دکمه پیام غیرفعال بودن را می‌بیند. کاربر تست با الگوی tg<telegram_id>_test در پنل ساخته می‌شود.')
        )
      ),
      h('div', { class: 'settings-fields' }, trDataGb, trDuration, trConn),
      h('div', { class: 'hint' },
        tr.hwid_note || 'PasarGuard فیلد محدودیت اتصال هم‌زمان ندارد؛ از hwid_limit (محدودیت دستگاه) استفاده می‌شود.'
      ),
      h('div', { class: 'hint' },
        'انقضای کاربران تست توسط خود PasarGuard بر اساس زمان انقضای ست‌شده مدیریت می‌شود (حذف خودکار انجام نمی‌شود). متن‌های تست از تب «متن‌ها» قابل ویرایش هستند: ' + trialTextKeys.join('، ')),
      trErr,
      h('div', { class: 'settings-actions' },
        trSave,
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('texts') }, 'ویرایش متن‌های تست')
      )
    );

    const membershipCard = buildMembershipCard(data);
    const trialListCard = h('section', { class: 'card', id: 'trial-list' });
    content.replaceChildren(
      h('div', { class: 'settings-columns' },
        h('div', { class: 'settings-stack' }, newUserCard, serviceCard),
        h('div', { class: 'settings-stack' }, instantDeliveryCard, autoApproveCard, trialCard)
      ),
      membershipCard, trialListCard
    );
    await loadTrialPage(trialListCard, 1);
  }

  async function loadTrialPage(card, page) {
    clear(card).appendChild(h('div', { class: 'muted' }, 'در حال دریافت فهرست تست‌ها…'));
    let data;
    try {
      data = await api('/trials?per_page=50&page=' + page);
    } catch (err) {
      card.replaceChildren(h('div', { class: 'field-error' }, err.message || 'خطا در دریافت لیست تست‌ها'),
        h('button', { type: 'button', class: 'btn ghost sm', onClick: () => loadTrialPage(card, page) }, 'تلاش مجدد'));
      return;
    }
    const pages = Math.max(1, Math.ceil(data.total / data.per_page));
    const trialRows = data.trials;
    const trialStatusText = (t) => {
      let label = t.status_label || t.status || '';
      if (t.status === 'active' && !t.delivered) label += ' — پیام ارسال نشد';
      return label;
    };
    card.replaceChildren(
      h('div', { class: 'card-head' },
        h('h2', null, 'کاربران تست رایگان'),
        h('span', { class: 'muted' }, 'مجموع: ' + fa(data.total))
      ),
      trialRows.length
        ? h('div', { class: 'table-wrap' },
            h('table', { class: 'tbl' },
              h('thead', null, h('tr', null, ['آیدی تلگرام', 'کاربر', 'نام کاربری پنل', 'وضعیت', 'حجم', 'مدت', 'محدودیت', 'انقضا', 'تاریخ دریافت'].map((x) => h('th', null, x)))),
              h('tbody', null, trialRows.map((t) => h('tr', null,
                h('td', { class: 'mono' }, String(t.telegram_id)),
                h('td', null,
                  (t.display_name || '—') + (t.tg_username ? ' (@' + t.tg_username + ')' : '')
                ),
                h('td', { class: 'mono' }, t.panel_username || '—'),
                h('td', null, trialStatusText(t)),
                h('td', null, t.volume_text || '—'),
                h('td', null, fa(t.duration_hours || 0) + ' ساعت'),
                h('td', null, t.connection_limit_text || '—'),
                h('td', null, t.expire_text || '—'),
                h('td', null, String(t.provisioned_at || t.created_at || '—').replace('T', ' ').slice(0, 16))
              )))
            )
          )
        : h('div', { class: 'empty' }, 'هنوز کاربری تست رایگان دریافت نکرده است.'),
      h('div', { class: 'pager' },
        h('button', { class: 'btn ghost sm', type: 'button', disabled: page <= 1, onClick: () => loadTrialPage(card, page - 1) }, 'قبلی'),
        h('span', null, 'صفحه ' + fa(page) + ' از ' + fa(pages)),
        h('button', { class: 'btn ghost sm', type: 'button', disabled: page >= pages, onClick: () => loadTrialPage(card, page + 1) }, 'بعدی')
      )
    );
  }

  // ===================== پلن‌ها =====================
  function planTypeBadge(type) {
    return type === 'unlimited'
      ? h('span', { class: 'badge purple' }, 'نامحدود')
      : h('span', { class: 'badge blue' }, 'حجمی');
  }

  function buildPlanCard(plan, content) {
    const detail = plan.type === 'unlimited'
      ? fa(plan.users || 0) + ' کاربره'
      : fa(plan.volume_gb || 0) + ' گیگابایت';
    const duration = plan.duration_days ? fa(plan.duration_days) + ' روزه' : 'بدون انقضا';
    return h('div', { class: 'card plan-card' },
      h('div', { class: 'title' }, plan.title),
      h('div', { class: 'price' }, fmtToman(plan.price)),
      h('div', { class: 'meta' }, planTypeBadge(plan.type), h('span', { class: 'badge' }, detail), h('span', { class: 'badge' }, duration)),
      h('div', { class: 'muted mono', style: { fontSize: '12px' } }, plan.plan_key),
      h('div', { class: 'actions' },
        h('button', { class: 'btn sm', type: 'button', onClick: () => openPlanModal(plan, content) }, 'ویرایش'),
        h('button', { class: 'btn danger sm', type: 'button', onClick: () => deletePlan(plan, content) }, 'حذف')
      )
    );
  }

  function customDurationLabel(days) {
    const n = Number(days) || 0;
    if (n <= 0) return 'بدون انقضا';
    if (n % 30 === 0) return String(n / 30) + ' ماهه';
    return String(n) + ' روزه';
  }

  function fillTemplate(tpl, values) {
    let out = String(tpl || '');
    Object.entries(values || {}).forEach(([key, value]) => {
      out = out.split('{' + key + '}').join(String(value));
    });
    return out;
  }

  function buildCustomVolumeSettingsCard(payload, menuItems, meta, content) {
    const settings = payload.settings || {};
    const texts = payload.texts || {};
    const limits = payload.limits || {};
    const mkNum = (id, value, min, max, label) => {
      const inp = h('input', { class: 'input mono', id, type: 'number', min: String(min), max: String(max), step: '1', dir: 'ltr' });
      inp.value = value != null ? String(value) : '';
      return { inp, field: h('div', { class: 'field' }, h('label', { for: id }, label), inp) };
    };
    const enabledInput = h('input', { type: 'checkbox', id: 'cv-enabled' });
    enabledInput.checked = !!settings.enabled;
    const minField = mkNum('cv-min-gb', settings.min_gb, limits.min_gb || 1, limits.max_gb || 1000000, 'حداقل حجم (گیگابایت)');
    const maxField = mkNum('cv-max-gb', settings.max_gb, limits.min_gb || 1, limits.max_gb || 1000000, 'حداکثر حجم (گیگابایت)');
    const priceField = mkNum('cv-price-per-gb', settings.price_per_gb, 1, limits.price_per_gb || 1000000000, 'قیمت هر گیگابایت (تومان)');
    const daysField = mkNum('cv-duration-days', settings.duration_days, 1, limits.duration_days || 3650, 'مدت اعتبار سرویس (روز)');
    const errBox = h('div', { class: 'error-box hidden', id: 'cv-error', style: { marginBottom: '10px' }, role: 'alert' });
    const previewEl = h('div', { class: 'phone-chat', id: 'cv-preview', style: { marginTop: '10px', gap: '8px' } });
    const flow = (menuItems || []).find((i) => i.action_type === 'purchase_confirm' && i.is_active);
    const flowChildren = flow
      ? (menuItems || []).filter((i) => i.parent_id === flow.id && i.is_active).slice().sort((a, b) => (a.sort_order - b.sort_order) || (a.id - b.id))
      : [];
    const promptTpl = texts.custom_volume_prompt_text || '📏 حجم دلخواه خود را به گیگابایت وارد کنید.\n\n🔻 حداقل: {min} گیگابایت\n🔺 حداکثر: {max} گیگابایت\n\nفقط عدد را بفرستید. مثال: 50';
    const titleTpl = texts.custom_volume_title_format || '📊 سرویس حجمی | {volume} گیگابایت | {duration}';
    const cancelTpl = texts.custom_volume_cancel_label || '🔙 انصراف';
    const confirmTpl = (flow && flow.response_text) || meta.default_plan_summary || '📦 پلن انتخابی: {plan_title}\n💵 قیمت: {plan_price}\n💰 موجودی فعلی کیف پول شما: {balance}\n\nدر صورت تایید، مبلغ فوق از کیف پول شما کسر می‌شود.';
    const numOr = (inp, fallback) => {
      const n = Number(inp.value);
      return Number.isFinite(n) && n > 0 ? Math.trunc(n) : fallback;
    };
    const botToman = (n) => String(Math.trunc(Number(n) || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, '٬') + ' تومان';
    function updatePreview() {
      const low = numOr(minField.inp, settings.min_gb != null ? settings.min_gb : 10);
      const highRaw = numOr(maxField.inp, settings.max_gb != null ? settings.max_gb : 500);
      const high = Math.max(low, highRaw);
      const ppg = numOr(priceField.inp, settings.price_per_gb != null ? settings.price_per_gb : 3500);
      const days = numOr(daysField.inp, settings.duration_days != null ? settings.duration_days : 30);
      const sample = Math.max(low, Math.min(50, high));
      const title = fillTemplate(titleTpl, {
        volume: String(sample),
        days: String(days),
        duration: customDurationLabel(days),
      });
      const price = sample * ppg;
      const priceText = botToman(price);
      const prompt = fillTemplate(promptTpl, { min: String(low), max: String(high) });
      const balance = Math.max(price, 10000);
      const confirmText = renderPlaceholders(confirmTpl, {
        plan_title: title,
        plan_price: priceText,
        price: priceText,
        final_price: priceText,
        original_price: priceText,
        balance: botToman(balance),
        plan_duration: customDurationLabel(days),
        shortage: botToman(0),
      });
      const visibleFlow = flowChildren.filter((i) => i.action_type !== 'wallet_topup');
      const buttons = visibleFlow.length
        ? visibleFlow
        : [
            { label: '✅ تایید و پرداخت از کیف پول', color: 'default', action_type: 'confirm_purchase' },
            { label: '🏷 کد تخفیف', color: 'default', action_type: 'discount_code' },
            { label: '🔙 انصراف', color: 'default', action_type: 'goto' },
          ];
      const buttonRows = h('div', { class: 'tg-rows' });
      buttons.forEach((item) => {
        const r = colorRender(item.color || 'default');
        const label = ((r.emoji ? r.emoji + ' ' : '') + (item.label || '')).trim();
        buttonRows.appendChild(h('div', { class: 'tg-row' },
          h('button', { class: 'tg-btn' + (r.native ? ' native-' + r.native : ''), type: 'button' }, label)));
      });
      previewEl.replaceChildren(
        h('div', { class: 'preview-section-title' }, 'پیش‌نمایش پیام ورود حجم (نمونه: ' + fa(sample) + ' گیگابایت)'),
        h('div', { class: 'bubble' }, prompt),
        h('div', { class: 'tg-rows' }, h('div', { class: 'tg-row' },
          h('button', { class: 'tg-btn', type: 'button' }, cancelTpl))),
        h('div', { class: 'preview-section-title' }, 'پیش‌نمایش صفحه تأیید خرید'),
        h('div', { class: 'bubble' }, confirmText),
        buttonRows
      );
    }
    [enabledInput, minField.inp, maxField.inp, priceField.inp, daysField.inp].forEach((el) => {
      el.addEventListener('input', updatePreview);
      el.addEventListener('change', updatePreview);
    });
    updatePreview();
    const saveBtn = h('button', { class: 'btn', id: 'cv-save', type: 'button' }, 'ذخیره تنظیمات حجم دلخواه');
    saveBtn.addEventListener('click', async () => {
      errBox.classList.add('hidden');
      const low = Number(minField.inp.value);
      const high = Number(maxField.inp.value);
      const ppg = Number(priceField.inp.value);
      const days = Number(daysField.inp.value);
      const fields = {};
      if (!Number.isInteger(low) || low < 1) fields.min_gb = 'حداقل حجم باید عدد صحیح مثبت باشد.';
      if (!Number.isInteger(high) || high < 1) fields.max_gb = 'حداکثر حجم باید عدد صحیح مثبت باشد.';
      if (Number.isInteger(low) && Number.isInteger(high) && low > high) fields.min_gb = 'حداقل حجم نمی‌تواند بیشتر از حداکثر باشد.';
      if (!Number.isInteger(ppg) || ppg < 1) fields.price_per_gb = 'قیمت هر گیگابایت باید عدد صحیح مثبت باشد.';
      if (!Number.isInteger(days) || days < 1) fields.duration_days = 'مدت اعتبار باید عدد صحیح مثبت باشد.';
      if (Object.keys(fields).length) {
        errBox.textContent = Object.values(fields).join(' ');
        errBox.classList.remove('hidden');
        return;
      }
      saveBtn.disabled = true;
      try {
        const res = await api('/custom-volume', {
          method: 'PUT',
          body: { enabled: enabledInput.checked, min_gb: low, max_gb: high, price_per_gb: ppg, duration_days: days },
        });
        if (state.meta) state.meta.custom_volume = res;
        toast('تنظیمات حجم دلخواه ذخیره شد و بلافاصله در ربات اعمال می‌شود.', 'ok');
        updatePreview();
      } catch (err) {
        const msg = (err.fields && Object.values(err.fields).join(' ')) || err.message || 'خطا در ذخیره';
        errBox.textContent = msg;
        errBox.classList.remove('hidden');
      } finally {
        saveBtn.disabled = false;
      }
    });
    return h('section', { class: 'card', id: 'custom-volume-settings-card', style: { marginBottom: '16px' } },
      h('div', { class: 'card-head' },
        h('h2', null, 'حجم دلخواه'),
        h('span', { class: 'badge ' + (settings.enabled ? 'green' : 'red'), id: 'cv-status-badge' }, settings.enabled ? 'فعال' : 'غیرفعال')
      ),
      h('p', { class: 'hint' },
        'گزینه «حجم دلخواه» در لیست پلن‌های حجمی نمایش داده می‌شود و کاربر حجم را به گیگابایت وارد می‌کند. قیمت به‌صورت سرور و از حاصل «حجم × قیمت هر گیگابایت» محاسبه می‌شود. برچسب دکمه، رنگ، ترتیب و فعال‌بودن گزینه در تب «منو و دکمه‌ها» (زیر دسته حجمی) قابل مدیریت است و متن پیام‌ها/قالب عنوان در تب «متن‌ها» قابل ویرایش‌اند.'
      ),
      h('label', { class: 'check-row', style: { marginBottom: '10px' } }, enabledInput,
        h('span', null, 'فعال بودن گزینه «حجم دلخواه» در ربات')),
      h('div', { class: 'settings-fields' }, minField.field, maxField.field, priceField.field, daysField.field),
      errBox,
      h('div', { class: 'settings-actions' },
        saveBtn,
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('texts') }, 'ویرایش متن‌های حجم دلخواه'),
        h('button', { class: 'btn ghost', type: 'button', onClick: () => switchTab('menu') }, 'مدیریت دکمه حجم دلخواه در منو')
      ),
      previewEl
    );
  }

  async function renderPlansTab(content) {
    const [data, cvData, menuData, meta] = await Promise.all([
      api('/plans'), api('/custom-volume'), api('/menu'), api('/meta'),
    ]);
    if (state.tab !== 'plans' || !content.isConnected) return;
    state.plans = data.plans || [];
    const customCard = buildCustomVolumeSettingsCard(cvData, menuData.items || [], meta, content);
    content.replaceChildren(
      h('div', { class: 'card-head' },
        h('h2', null, 'پلن‌های فروش'),
        h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } },
          h('button', { class: 'btn ghost sm', type: 'button', onClick: () => switchTab('menu') }, 'بازگشت به منو'),
          h('button', { class: 'btn sm', type: 'button', onClick: () => openPlanModal(null, content) }, glyph('plus', 16), 'افزودن پلن')
        )
      ),
      h('p', { class: 'hint' },
        'تغییرات پلن‌ها بلافاصله در ربات و فروشگاه Mini App اعمال می‌شود. دکمه‌های پلن‌ها در زیرمنوهای «خرید سرویس» (دسته‌های «نامگذاری/نامحدود»، «حجمی» و «پیشنهاد ویژه») به‌صورت خودکار از همین جدول ساخته می‌شوند: ' +
        'دسته «نامحدود» پلن‌های نوع unlimited، دسته «حجمی» پلن‌های نوع volume و دسته «پیشنهاد ویژه» همه پلن‌ها را نمایش می‌دهد. برای تغییر متن/رنگ دکمه‌های دسته‌ها و صفحه تأیید خرید به تب «منو و دکمه‌ها» بروید.'
      ),
      customCard,
      state.plans.length
        ? h('div', { class: 'tiles' }, state.plans.map((p) => buildPlanCard(p, content)))
        : h('div', { class: 'empty' }, 'هنوز پلنی تعریف نشده است.')
    );
  }

  async function deletePlan(plan, content) {
    const ok = await confirmDialog(
      'حذف پلن',
      'آیا از حذف پلن «' + plan.title + '» (' + plan.plan_key + ') مطمئن هستید؟\nاین پلن از منوی خرید ربات حذف می‌شود؛ تراکنش‌های قبلی حفظ می‌شوند.',
      'حذف', true
    );
    if (!ok) return;
    try {
      await api('/plans/' + encodeURIComponent(plan.plan_key), { method: 'DELETE' });
      toast('پلن حذف شد.', 'ok');
      await renderPlansTab(content);
    } catch (err) {
      toast(err.message, 'err');
    }
  }

  function openPlanModal(plan, content) {
    const isEdit = !!plan;
    const errBox = h('div', { class: 'error-box hidden', style: { marginBottom: '10px' } });
    const fieldErrors = {};
    const makeErr = (name) => { const e = h('div', { class: 'field-error hidden' }); fieldErrors[name] = e; return e; };
    const showErrors = (fields, general) => {
      errBox.classList.add('hidden');
      Object.values(fieldErrors).forEach((e) => { e.textContent = ''; e.classList.add('hidden'); });
      const extra = [];
      Object.entries(fields || {}).forEach(([k, v]) => {
        if (fieldErrors[k]) { fieldErrors[k].textContent = v; fieldErrors[k].classList.remove('hidden'); }
        else extra.push(v);
      });
      if (extra.length || (general && !Object.keys(fields || {}).length)) {
        errBox.textContent = extra.join(' ') || general;
        errBox.classList.remove('hidden');
      }
    };

    const keyInput = h('input', { class: 'input mono', type: 'text', maxlength: '32', dir: 'ltr', placeholder: 'مثلاً vol_60', disabled: isEdit });
    keyInput.value = plan ? plan.plan_key : '';
    const titleInput = h('input', { class: 'input', type: 'text', maxlength: '100', placeholder: 'مثلاً ۶۰ گیگابایت' });
    titleInput.value = plan ? plan.title : '';
    const priceInput = h('input', { class: 'input mono', type: 'number', min: '0', step: '1000', dir: 'ltr', placeholder: '90000' });
    priceInput.value = plan ? plan.price : '';
    const typeSelect = h('select', { class: 'select' },
      h('option', { value: 'volume' }, 'حجمی (بر اساس گیگابایت)'),
      h('option', { value: 'unlimited' }, 'نامحدود (بر اساس تعداد کاربر)')
    );
    typeSelect.value = plan ? plan.type : 'volume';
    const volInput = h('input', { class: 'input mono', type: 'number', min: '1', step: '1', dir: 'ltr' });
    volInput.value = plan && plan.volume_gb != null ? plan.volume_gb : '';
    const usersInput = h('input', { class: 'input mono', type: 'number', min: '1', step: '1', dir: 'ltr' });
    usersInput.value = plan && plan.users != null ? plan.users : '';
    const durationInput = h('input', { class: 'input mono', type: 'number', min: '0', step: '1', dir: 'ltr', placeholder: 'مثلاً 30 — خالی یا 0 = بدون انقضا' });
    durationInput.value = plan && plan.duration_days != null ? plan.duration_days : '';
    const volField = h('div', { class: 'field' }, h('label', null, 'حجم (گیگابایت)'), volInput, makeErr('volume_gb'));
    const usersField = h('div', { class: 'field' }, h('label', null, 'تعداد کاربر'), usersInput, makeErr('users'));
    const durationField = h('div', { class: 'field' },
      h('label', null, 'مدت اعتبار سرویس در پنل (روز — خالی یا ۰ = بدون انقضا)'),
      durationInput, makeErr('duration_days'),
      h('div', { class: 'hint', style: { marginTop: '4px' } }, 'پس از تایید سفارش، تاریخ انقضای کاربر در پنل PasarGuard به اندازه این تعداد روز از زمان تایید تنظیم می‌شود.')
    );
    const sync = () => {
      volField.classList.toggle('hidden', typeSelect.value !== 'volume');
      usersField.classList.toggle('hidden', typeSelect.value !== 'unlimited');
    };
    typeSelect.addEventListener('change', sync);
    sync();

    const saveBtn = h('button', { class: 'btn', type: 'button' }, isEdit ? 'ذخیره تغییرات' : 'ساخت پلن');
    saveBtn.addEventListener('click', async () => {
      showErrors({}, '');
      const fields = {};
      const key = keyInput.value.trim();
      if (!isEdit && !/^[a-zA-Z0-9_-]{1,32}$/.test(key)) fields.plan_key = 'کلید پلن باید ۱ تا ۳۲ نویسه شامل حروف انگلیسی، عدد، _ یا - باشد.';
      const title = titleInput.value.trim();
      if (!title) fields.title = 'عنوان پلن الزامی است.';
      const price = Number(priceInput.value);
      if (priceInput.value === '' || !Number.isInteger(price) || price < 0) fields.price = 'قیمت باید عدد صحیح نامنفی باشد.';
      const payload = { title: title, price: price, type: typeSelect.value, volume_gb: null, users: null, duration_days: null };
      if (typeSelect.value === 'volume') {
        const vol = Number(volInput.value);
        if (volInput.value === '' || !Number.isInteger(vol) || vol < 1) fields.volume_gb = 'حجم باید عدد صحیح مثبت باشد.';
        payload.volume_gb = vol;
      } else {
        const users = Number(usersInput.value);
        if (usersInput.value === '' || !Number.isInteger(users) || users < 1) fields.users = 'تعداد کاربر باید عدد صحیح مثبت باشد.';
        payload.users = users;
      }
      if (durationInput.value.trim() !== '') {
        const days = Number(durationInput.value);
        if (!Number.isInteger(days) || days < 0 || days > 36500) fields.duration_days = 'مدت اعتبار باید عدد صحیح بین ۰ تا ۳۶۵۰۰ روز باشد.';
        else if (days > 0) payload.duration_days = days;
      }
      if (Object.keys(fields).length) {
        Object.entries(fields).forEach(([k, v]) => {
          if (fieldErrors[k]) { fieldErrors[k].textContent = v; fieldErrors[k].classList.remove('hidden'); }
        });
        return;
      }
      saveBtn.disabled = true;
      try {
        if (isEdit) {
          await api('/plans/' + encodeURIComponent(plan.plan_key), { method: 'PUT', body: payload });
        } else {
          payload.plan_key = key;
          await api('/plans', { method: 'POST', body: payload });
        }
        modal.close();
        toast(isEdit ? 'پلن ویرایش شد؛ تغییرات بلافاصله در ربات اعمال می‌شود.' : 'پلن جدید ساخته شد.', 'ok');
        if (state.tab === 'plans' && content.isConnected) await renderPlansTab(content);
      } catch (err) {
        showErrors(err.fields || {}, err.message || 'خطا در ذخیره پلن');
        saveBtn.disabled = false;
      }
    });

    const modal = openModal(h('div', null,
      h('h3', null, isEdit ? 'ویرایش پلن' : 'افزودن پلن جدید'),
      errBox,
      h('div', { class: 'field' }, h('label', null, 'کلید پلن (انگلیسی، یکتا، غیرقابل تغییر پس از ساخت)'), keyInput, makeErr('plan_key')),
      h('div', { class: 'field' }, h('label', null, 'عنوان پلن'), titleInput, makeErr('title')),
      h('div', { class: 'form-grid' },
        h('div', { class: 'field' }, h('label', null, 'قیمت (تومان)'), priceInput, makeErr('price')),
        h('div', { class: 'field' }, h('label', null, 'نوع پلن'), typeSelect)
      ),
      volField,
      usersField,
      durationField,
      h('div', { class: 'modal-actions' },
        h('button', { class: 'btn ghost', type: 'button', onClick: () => modal.close() }, 'انصراف'),
        saveBtn
      )
    ));
  }

  // ===================== کدهای تخفیف =====================
  function discountStatusBadge(d) {
    if (!d.is_active) return h('span', { class: 'badge red' }, 'غیرفعال');
    if (d.is_expired) return h('span', { class: 'badge amber' }, 'منقضی');
    return h('span', { class: 'badge green' }, 'فعال');
  }

  function planTitleByKey(key) {
    if (key === 'custom_volume') return '📏 حجم دلخواه (پلن حجمی پویا)';
    const plan = (state.plans || []).find((p) => p.plan_key === key);
    return plan ? plan.title : key;
  }

  async function renderDiscountsTab(content) {
    const [data, plansData] = await Promise.all([api('/discounts'), api('/plans')]);
    if (state.tab !== 'discounts' || !content.isConnected) return;
    state.plans = plansData.plans || [];
    state.discounts = data.discounts || [];

    const rows = state.discounts.map((d) => {
      const allowedText = (d.allowed_plans && d.allowed_plans.length)
        ? d.allowed_plans.map(planTitleByKey).join('، ')
        : 'همه پلن‌ها';
      const expiresText = d.expires_at_local
        ? d.expires_at_local.replace('T', ' ')
        : 'بدون انقضا';
      const remainingText = d.max_uses == null
        ? 'نامحدود'
        : fa(d.remaining_uses) + ' از ' + fa(d.max_uses);
      const toggleBtn = h('button', {
        class: 'btn ghost sm', type: 'button',
        onClick: () => toggleDiscount(d, content),
      }, d.is_active ? 'غیرفعال‌سازی' : 'فعال‌سازی');
      return h('tr', null,
        h('td', { class: 'mono', dir: 'ltr' }, d.code),
        h('td', null, fa(d.percent) + '٪'),
        h('td', null, remainingText),
        h('td', null, 'استفاده: ' + fa(d.used_count) + ' | رزرو: ' + fa(d.reserved_count)),
        h('td', null, d.per_user_limit == null ? '—' : fa(d.per_user_limit)),
        h('td', null, expiresText, d.is_expired ? h('span', { class: 'badge amber', style: { marginInlineStart: '6px' } }, 'منقضی') : null),
        h('td', { class: 'wrap' }, allowedText),
        h('td', null, discountStatusBadge(d)),
        h('td', null, d.total_discount_text),
        h('td', null, h('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } },
          h('button', { class: 'btn sm', type: 'button', onClick: () => openDiscountModal(d, content) }, 'ویرایش'),
          h('button', { class: 'btn ghost sm', type: 'button', onClick: () => openDiscountUsages(d) }, 'کاربران و آمار'),
          toggleBtn,
          h('button', { class: 'btn danger sm', type: 'button', onClick: () => deleteDiscount(d, content) }, 'حذف')
        ))
      );
    });

    content.replaceChildren(h('section', { class: 'card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'کدهای تخفیف'),
        h('button', { class: 'btn sm', type: 'button', onClick: () => openDiscountModal(null, content) }, glyph('plus', 16), 'ساخت کد تخفیف')
      ),
      h('p', { class: 'hint' },
        'کدها غیرحساس به بزرگی/کوچکی حروف هستند. هر استفاده هنگام اعمال کد در صفحه تأیید خرید «رزرو» می‌شود و با پرداخت موفق «استفاده‌شده» می‌گردد؛ با لغو خرید (/cancel) یا رهاکردن آن، رزرو آزاد می‌شود. سقف کل شامل رزروها و استفاده‌های موفق است.'
      ),
      state.discounts.length
        ? h('div', { class: 'table-wrap' },
            h('table', { class: 'tbl' },
              h('thead', null, h('tr', null,
                ['کد', 'درصد تخفیف', 'باقی‌مانده', 'استفاده/رزرو', 'سقف هر کاربر', 'انقضا', 'پلن‌های مجاز', 'وضعیت', 'مجموع تخفیف', 'عملیات'].map((x) => h('th', null, x))
              )),
              h('tbody', null, rows)
            ))
        : h('div', { class: 'empty' }, 'هنوز کد تخفیفی ساخته نشده است.')
    ));
  }

  async function toggleDiscount(d, content) {
    try {
      await api('/discounts/' + d.id, { method: 'PUT', body: { is_active: !d.is_active } });
      toast(d.is_active ? 'کد تخفیف غیرفعال شد.' : 'کد تخفیف فعال شد.', 'ok');
      await renderDiscountsTab(content);
    } catch (err) {
      toast(err.message, 'err');
    }
  }

  async function deleteDiscount(d, content) {
    const ok = await confirmDialog(
      'حذف کد تخفیف',
      'آیا از حذف کد «' + d.code + '» مطمئن هستید؟\nسابقه استفاده‌های این کد نیز حذف می‌شود (اطلاعات تخفیف روی سفارش‌های قبلی حفظ می‌شود).',
      'حذف', true
    );
    if (!ok) return;
    try {
      await api('/discounts/' + d.id, { method: 'DELETE' });
      toast('کد تخفیف حذف شد.', 'ok');
      await renderDiscountsTab(content);
    } catch (err) {
      toast(err.message, 'err');
    }
  }

  function openDiscountModal(discount, content) {
    const isEdit = !!discount;
    const errBox = h('div', { class: 'error-box hidden', style: { marginBottom: '10px' }, role: 'alert' });
    const codeInput = h('input', { class: 'input mono', id: 'dc-code', type: 'text', maxlength: '32', dir: 'ltr', placeholder: isEdit ? '' : 'خالی = تولید خودکار (مثلاً OFF20)' });
    codeInput.value = isEdit ? (discount.code || '') : '';
    const percentInput = h('input', { class: 'input mono', id: 'dc-percent', type: 'number', min: '1', max: '100', step: '1', dir: 'ltr', placeholder: '1 تا 100' });
    percentInput.value = isEdit ? discount.percent : '';
    const maxUsesInput = h('input', { class: 'input mono', id: 'dc-max-uses', type: 'number', min: '1', step: '1', dir: 'ltr', placeholder: 'خالی = نامحدود' });
    maxUsesInput.value = isEdit && discount.max_uses != null ? discount.max_uses : '';
    const perUserInput = h('input', { class: 'input mono', id: 'dc-per-user', type: 'number', min: '1', max: '1000', step: '1', dir: 'ltr' });
    perUserInput.value = isEdit ? discount.per_user_limit : 1;
    const expiresInput = h('input', { class: 'input mono', id: 'dc-expires', type: 'datetime-local', dir: 'ltr' });
    expiresInput.value = isEdit && discount.expires_at_local ? discount.expires_at_local : '';
    const activeBox = h('input', { type: 'checkbox', id: 'dc-active' });
    activeBox.checked = isEdit ? !!discount.is_active : true;

    const selectedPlans = new Set((isEdit && discount.allowed_plans) ? discount.allowed_plans.map(String) : []);
    const choices = [...state.plans];
    if (!choices.some((p) => p.plan_key === 'custom_volume')) {
      choices.push({ plan_key: 'custom_volume', title: '📏 حجم دلخواه (پلن حجمی پویا)' });
    }
    for (const key of selectedPlans) {
      if (!choices.some((p) => p.plan_key === key)) {
        choices.push({ plan_key: key, title: 'پلن حذف‌شده — برای ذخیره تیک را بردارید' });
      }
    }
    const planChecks = choices.map((p) => {
      const cb = h('input', { type: 'checkbox' });
      cb.checked = selectedPlans.has(p.plan_key);
      cb.addEventListener('change', () => {
        if (cb.checked) selectedPlans.add(p.plan_key);
        else selectedPlans.delete(p.plan_key);
      });
      return h('label', { class: 'check-row' }, cb, h('span', null, p.title, ' ', h('span', { class: 'muted mono', dir: 'ltr', style: { fontSize: '12px' } }, p.plan_key)));
    });

    const saveBtn = h('button', { class: 'btn', type: 'button' }, isEdit ? 'ذخیره تغییرات' : 'ساخت کد تخفیف');
    const showErr = (msg) => { errBox.textContent = msg; errBox.classList.remove('hidden'); };
    saveBtn.addEventListener('click', async () => {
      errBox.classList.add('hidden');
      const codeVal = codeInput.value.trim();
      if (isEdit && !codeVal) { showErr('کد تخفیف نمی‌تواند خالی باشد.'); return; }
      if (!percentInput.value) { showErr('درصد تخفیف را وارد کنید.'); return; }
      const payload = {
        code: codeVal,
        percent: Number(percentInput.value),
        max_uses: maxUsesInput.value.trim() === '' ? null : Number(maxUsesInput.value),
        per_user_limit: perUserInput.value.trim() === '' ? 1 : Number(perUserInput.value),
        expires_at: expiresInput.value || null,
        allowed_plans: Array.from(selectedPlans),
        is_active: activeBox.checked,
      };
      saveBtn.disabled = true;
      try {
        if (isEdit) await api('/discounts/' + discount.id, { method: 'PUT', body: payload });
        else await api('/discounts', { method: 'POST', body: payload });
        modal.close();
        toast(isEdit ? 'کد تخفیف ویرایش شد.' : 'کد تخفیف ساخته شد.', 'ok');
        if (state.tab === 'discounts' && content.isConnected) await renderDiscountsTab(content);
      } catch (err) {
        const fieldMsg = err.fields && Object.values(err.fields).length ? Object.values(err.fields).join(' ') : err.message;
        showErr(fieldMsg || 'خطا در ذخیره کد تخفیف');
        saveBtn.disabled = false;
      }
    });

    const modal = openModal(h('div', null,
      h('h3', null, isEdit ? 'ویرایش کد تخفیف' : 'ساخت کد تخفیف جدید'),
      errBox,
      h('div', { class: 'form-grid' },
        h('div', { class: 'field' },
          h('label', null, isEdit ? 'کد تخفیف' : 'کد تخفیف (اختیاری)'),
          codeInput,
          h('div', { class: 'hint' }, 'غیرحساس به بزرگی/کوچکی حروف؛ فقط حروف انگلیسی، عدد، _ یا -')
        ),
        h('div', { class: 'field' }, h('label', null, 'درصد تخفیف (۱ تا ۱۰۰)'), percentInput)
      ),
      h('div', { class: 'form-grid' },
        h('div', { class: 'field' }, h('label', null, 'سقف کل استفاده'), maxUsesInput),
        h('div', { class: 'field' }, h('label', null, 'سقف استفاده هر کاربر'), perUserInput)
      ),
      h('div', { class: 'field' },
        h('label', null, 'تاریخ و ساعت انقضا (اختیاری — خالی = بدون انقضا)'), expiresInput,
        h('div', { class: 'hint' }, 'بر اساس ساعت محلی سرور ذخیره می‌شود.')
      ),
      h('div', { class: 'field' },
        h('label', null, 'محدود به پلن‌های خاص (هیچ‌کدام = همه پلن‌ها)'),
        h('div', { class: 'check-list' }, planChecks.length ? planChecks : h('div', { class: 'muted' }, 'پلنی تعریف نشده است.'))
      ),
      h('label', { class: 'check-row', style: { marginTop: '8px' } }, activeBox, h('span', null, 'کد فعال باشد')),
      h('div', { class: 'modal-actions' },
        h('button', { class: 'btn ghost', type: 'button', onClick: () => modal.close() }, 'انصراف'),
        saveBtn
      )
    ));
  }

  async function openDiscountUsages(d) {
    const data = await api('/discounts/' + d.id + '/usages');
    const info = data.discount || d;
    const usages = data.usages || [];
    const statCard = (label, val) => h('div', { class: 'mini-stat' }, h('small', { class: 'muted' }, label), h('strong', null, val));
    const table = usages.length
      ? h('div', { class: 'table-wrap' }, h('table', { class: 'tbl' },
          h('thead', null, h('tr', null, ['کاربر', 'وضعیت', 'پلن', 'قیمت اصلی', 'تخفیف', 'مبلغ نهایی', 'تراکنش', 'زمان'].map((x) => h('th', null, x)))),
          h('tbody', null, usages.map((u) => h('tr', null,
            h('td', null, h('span', { class: 'mono' }, String(u.user_id)), (u.first_name || u.username) ? ' — ' + (u.first_name || u.username) : ''),
            h('td', null, DISCOUNT_REDEMPTION_STATUS_LABEL[u.status] || u.status),
            h('td', null, u.plan_key ? planTitleByKey(u.plan_key) : '—'),
            h('td', null, fmtToman(u.original_amount || 0)),
            h('td', null, fmtToman(u.discount_amount || 0)),
            h('td', null, fmtToman(u.final_amount || 0)),
            h('td', { class: 'mono' }, u.transaction_id ? '#' + u.transaction_id : '—'),
            h('td', { class: 'mono' }, (u.used_at || u.created_at || '').slice(0, 16))
          )))
        ))
      : h('div', { class: 'empty' }, 'هنوز هیچ کاربری از این کد استفاده نکرده است.');
    const usagesModal = openModal(h('div', null,
      h('h3', null, 'آمار کد تخفیف ', h('span', { class: 'mono', dir: 'ltr' }, info.code)),
      h('div', { class: 'mini-stats' },
        statCard('تعداد استفاده موفق', fa(info.used_count) + ' بار'),
        statCard('رزرو فعال', fa(info.reserved_count) + ' بار'),
        statCard('باقی‌مانده', info.max_uses == null ? 'نامحدود' : fa(info.remaining_uses) + ' از ' + fa(info.max_uses)),
        statCard('مجموع تخفیف داده‌شده', fmtToman(info.total_discount || 0))
      ),
      h('p', { class: 'hint' }, 'کاربران زیر شامل استفاده‌های موفق، رزروهای فعال و رزروهای آزادشده هستند.'),
      table,
      h('div', { class: 'modal-actions' },
        h('button', { class: 'btn ghost', type: 'button', onClick: () => usagesModal.close() }, 'بستن')
      )
    ), { wide: true });
  }

  // ===================== پیام همگانی (Broadcast) =====================
  function broadcastProgressEl(b) {
    const target = Number(b.target_count || 0);
    const processed = Number(b.processed_count != null ? b.processed_count :
      (Number(b.sent_count || 0) + Number(b.failed_count || 0) + Number(b.blocked_count || 0)));
    const pct = target > 0 ? Math.min(100, Math.round((processed / target) * 100))
      : (b.status === 'completed' ? 100 : 0);
    return h('div', { class: 'progress-wrap' },
      h('div', { class: 'progress' }, h('span', { style: { width: pct + '%' } })),
      h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '3px' } },
        fa(processed) + ' از ' + fa(target) + ' (' + fa(pct) + '٪)')
    );
  }

  function broadcastStatusBadge(status) {
    const cls = status === 'completed' ? 'green' : status === 'failed' ? 'red' :
      status === 'running' ? 'blue' : 'amber';
    return h('span', { class: 'badge ' + cls }, BROADCAST_STATUS_LABEL[status] || status);
  }

  function broadcastHistoryTable(rows) {
    if (!rows.length) return h('div', { class: 'empty' }, 'هنوز پیام همگانی ارسال نشده است.');
    return h('div', { class: 'table-wrap' },
      h('table', { class: 'tbl' },
        h('thead', null, h('tr', null,
          ['#', 'زمان', 'ادمین', 'مخاطب', 'محتوا', 'وضعیت', 'گزارش (موفق/ناموفق/بلاک)', 'پیشرفت'].map((x) => h('th', null, x))
        )),
        h('tbody', null, rows.map((b) => h('tr', null,
          h('td', { class: 'mono' }, '#' + b.id),
          h('td', { class: 'mono' }, (b.created_at || '').slice(0, 16)),
          h('td', null, b.admin_username || (b.admin_id ? String(b.admin_id) : '—')),
          h('td', null, BROADCAST_AUDIENCE_LABEL[b.audience] || b.audience),
          h('td', { class: 'wrap', style: { maxWidth: '280px' } },
            h('div', { class: 'muted', style: { fontSize: '12px' } }, b.content_type === 'photo' ? 'متن + تصویر' : 'متن'),
            h('div', { style: { whiteSpace: 'pre-wrap', fontSize: '12px', maxHeight: '80px', overflow: 'hidden' } }, b.text_preview || b.text || '—')
          ),
          h('td', null, broadcastStatusBadge(b.status), b.error ? h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '3px' } }, b.error) : null),
          h('td', null,
            h('span', { class: 'badge green' }, 'ارسال‌شده: ' + fa(b.sent_count)),
            ' ',
            h('span', { class: 'badge red' }, 'ناموفق: ' + fa(b.failed_count)),
            ' ',
            h('span', { class: 'badge amber' }, 'مسدود: ' + fa(b.blocked_count))
          ),
          h('td', { style: { minWidth: '140px' } }, broadcastProgressEl(b))
        )))
      )
    );
  }

  async function renderBroadcastsTab(content) {
    const data = await api('/broadcasts');
    if (state.tab !== 'broadcast' || !content.isConnected) return;

    const errBox = h('div', { class: 'error-box hidden', style: { marginBottom: '10px' }, role: 'alert' });
    const showErr = (m) => { errBox.textContent = m; errBox.classList.remove('hidden'); };
    const hideErr = () => errBox.classList.add('hidden');

    const audienceSel = h('select', { class: 'select', id: 'bc-audience' },
      Object.entries(BROADCAST_AUDIENCE_LABEL).map(([k, v]) => h('option', { value: k }, v))
    );
    const formatSel = h('select', { class: 'select', id: 'bc-format' },
      h('option', { value: 'HTML' }, 'HTML (تگ‌هایی مثل <b> و <a>)'),
      h('option', { value: 'MarkdownV2' }, 'MarkdownV2'),
      h('option', { value: '' }, 'متن ساده (بدون فرمت)')
    );
    const textInput = h('textarea', {
      class: 'input', id: 'bc-text', rows: '6', maxlength: '4096', dir: 'auto',
      placeholder: 'متن پیام همگانی را اینجا بنویسید… (در صورت انتخاب HTML می‌توانید از تگ‌ها استفاده کنید)',
    });

    let photoFileId = null;
    let photoObjectUrl = null;
    let uploadVersion = 0;
    const previewBtn = h('button', { class: 'btn', type: 'button', id: 'bc-preview-btn' }, glyph('eye',16), 'پیش‌نمایش و تأیید ارسال');
    const photoInput = h('input', { type: 'file', id: 'bc-photo', accept: 'image/jpeg,image/png,image/webp' });
    const photoStatus = h('div', { class: 'muted', style: { fontSize: '12px', marginTop: '4px' } }, 'تصویری انتخاب نشده است (اختیاری — حداکثر ۵ مگابایت).');
    const photoThumb = h('img', { alt: 'preview', style: { display: 'none', maxWidth: '180px', maxHeight: '110px', borderRadius: '8px', border: '1px solid var(--border)', marginTop: '6px' } });
    const removePhotoBtn = h('button', { class: 'btn ghost sm', type: 'button', style: { display: 'none', marginTop: '6px' } }, 'حذف تصویر');

    function resetPhoto() {
      uploadVersion++;
      previewBtn.disabled = false;
      photoFileId = null;
      photoInput.value = '';
      if (photoObjectUrl) { try { URL.revokeObjectURL(photoObjectUrl); } catch (e) {} photoObjectUrl = null; }
      photoThumb.style.display = 'none';
      photoThumb.removeAttribute('src');
      removePhotoBtn.style.display = 'none';
      photoStatus.textContent = 'تصویری انتخاب نشده است (اختیاری — حداکثر ۵ مگابایت).';
    }
    removePhotoBtn.addEventListener('click', resetPhoto);
    photoInput.addEventListener('change', async () => {
      const file = photoInput.files && photoInput.files[0];
      resetPhoto();
      if (!file) return;
      const version = uploadVersion;
      hideErr();
      if (file.size > 5 * 1024 * 1024) {
        showErr('حجم تصویر بیش از ۵ مگابایت است.');
        return;
      }
      previewBtn.disabled = true;
      removePhotoBtn.style.display = 'inline-flex';
      photoStatus.textContent = 'در حال آپلود تصویر…';
      const fd = new FormData();
      fd.append('photo', file, file.name || 'broadcast.jpg');
      try {
        const res = await apiUpload('/broadcasts/photo', fd);
        if (version !== uploadVersion) return;
        if (!res.photo_file_id) throw new Error('شناسه تصویر از تلگرام دریافت نشد.');
        photoFileId = res.photo_file_id;
        photoObjectUrl = URL.createObjectURL(file);
        photoThumb.src = photoObjectUrl;
        photoThumb.style.display = 'block';
        photoStatus.textContent = 'تصویر آپلود شد: ' + file.name;
        previewBtn.disabled = false;
      } catch (err) {
        if (version !== uploadVersion) return;
        resetPhoto();
        showErr(err.message || 'آپلود تصویر ناموفق بود.');
      }
    });

    function buildPayload() {
      return {
        text: textInput.value,
        format: formatSel.value,
        photo_file_id: photoFileId,
        audience: audienceSel.value,
      };
    }

    function validateClient(payload) {
      if (!payload.text.trim() && !payload.photo_file_id) return 'متن پیام یا تصویر الزامی است.';
      if (!payload.photo_file_id && payload.text.length > 4096) return 'متن پیام حداکثر ۴۰۹۶ کاراکتر است.';
      if (payload.photo_file_id && payload.text.length > 1024) return 'کپشن تصویر حداکثر ۱۰۲۴ کاراکتر است.';
      return '';
    }

    previewBtn.addEventListener('click', async () => {
      const version = uploadVersion;
      hideErr();
      const payload = buildPayload();
      const vErr = validateClient(payload);
      if (vErr) { showErr(vErr); return; }
      previewBtn.disabled = true;
      try {
        const res = await api('/broadcasts/preview', { method: 'POST', body: payload });
        if (version !== uploadVersion || !previewBtn.isConnected) return;
        previewBtn.disabled = false;
        const count = Number(res.count || 0);
        const sendBtn = h('button', { class: 'btn', type: 'button' }, 'تأیید و ارسال به ' + fa(count) + ' کاربر');
        const confirmModal = openModal(h('div', null,
          h('h3', null, 'پیش‌نمایش و تأیید پیام همگانی'),
          h('div', { class: 'mini-stats' },
            h('div', { class: 'mini-stat' }, h('small', { class: 'muted' }, 'مخاطب'), h('strong', null, BROADCAST_AUDIENCE_LABEL[payload.audience] || payload.audience)),
            h('div', { class: 'mini-stat' }, h('small', { class: 'muted' }, 'تعداد گیرندگان'), h('strong', { id: 'bc-preview-count' }, fa(count) + ' کاربر')),
            h('div', { class: 'mini-stat' }, h('small', { class: 'muted' }, 'فرمت'), h('strong', { dir: 'ltr' }, payload.format || 'متن ساده'))
          ),
          payload.photo_file_id ? h('div', { class: 'hint' }, 'این پیام همراه با تصویر ارسال می‌شود' + (photoObjectUrl ? ' (تصویر انتخاب‌شده در فرم).' : '.')) : null,
          h('div', { class: 'preview-card' },
            h('div', { class: 'muted', style: { fontSize: '12px', marginBottom: '4px' } }, 'متن پیام (همان‌طور که برای کاربران ارسال می‌شود):'),
            h('div', { class: 'preview-card-text', dir: 'auto' }, payload.text || '—')
          ),
          h('p', { class: 'hint' }, 'با تأیید، ارسال در پس‌زمینه و با محدودیت نرخ تلگرام آغاز می‌شود. گزارش پیشرفت و نتیجه در بخش تاریخچه همین صفحه نمایش داده می‌شود.'),
          h('div', { class: 'modal-actions' },
            h('button', { class: 'btn ghost', type: 'button', onClick: () => confirmModal.close() }, 'انصراف'),
            sendBtn
          )
        ));
        sendBtn.addEventListener('click', async () => {
          sendBtn.disabled = true;
          try {
            const created = await api('/broadcasts', { method: 'POST', body: payload });
            confirmModal.close();
            toast('پیام همگانی در صف ارسال قرار گرفت (' + fa(created.target_count || count) + ' گیرنده).', 'ok');
            textInput.value = '';
            resetPhoto();
            await refreshHistory();
          } catch (err) {
            toast(err.message || 'خطا در شروع ارسال', 'err');
            sendBtn.disabled = false;
          }
        });
      } catch (err) {
        if (version !== uploadVersion) return;
        previewBtn.disabled = false;
        const fieldMsg = err.fields && Object.values(err.fields).length ? Object.values(err.fields).join(' ') : err.message;
        showErr(fieldMsg || 'خطا در پیش‌نمایش پیام');
      }
    });

    const formCard = h('section', { class: 'card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'ارسال پیام همگانی'),
        h('span', { class: 'muted' }, 'فقط مدیران')
      ),
      h('div', { class: 'broadcast-fields' },
        h('div', { class: 'field' }, h('label', { for: 'bc-audience' }, 'مخاطب (دسته گیرندگان)'), audienceSel),
        h('div', { class: 'field' }, h('label', { for: 'bc-format' }, 'فرمت متن'), formatSel),
        h('div', { class: 'field broadcast-message' },
          h('label', { for: 'bc-text' }, 'متن پیام'),
          textInput,
          h('div', { class: 'hint' }, 'حداکثر ۴۰۹۶ کاراکتر برای متن، یا ۱۰۲۴ کاراکتر کپشن در صورت انتخاب تصویر. برای پیش‌نمایش و ارسال، ابتدا مرحله تأیید را طی کنید.')
        ),
        h('div', { class: 'field' },
          h('label', { for: 'bc-photo' }, 'تصویر (اختیاری — JPEG/PNG/WEBP)'),
          photoInput, photoStatus, photoThumb, removePhotoBtn
        )
      ),
      errBox, previewBtn
    );

    const historyWrap = h('div', null, broadcastHistoryTable(data.broadcasts || []));
    const refreshBtn = h('button', { class: 'btn ghost sm', type: 'button' }, glyph('refresh-cw',16), 'بروزرسانی');
    const historyCard = h('section', { class: 'card' },
      h('div', { class: 'card-head' },
        h('h2', null, 'تاریخچه پیام‌های همگانی'),
        refreshBtn
      ),
      historyWrap
    );

    async function refreshHistory() {
      try {
        const fresh = await api('/broadcasts');
        if (state.tab !== 'broadcast' || !historyWrap.isConnected) return;
        clear(historyWrap).appendChild(broadcastHistoryTable(fresh.broadcasts || []));
        schedulePoll(fresh.broadcasts || []);
      } catch (err) { /* ignore polling errors */ }
    }
    function schedulePoll(rows) {
      if (state.broadcastPollTimer) { clearTimeout(state.broadcastPollTimer); state.broadcastPollTimer = null; }
      const active = rows.some((r) => r.status === 'pending' || r.status === 'running');
      if (!active) return;
      state.broadcastPollTimer = setTimeout(async () => {
        state.broadcastPollTimer = null;
        if (state.tab !== 'broadcast' || !historyWrap.isConnected) return;
        try {
          const fresh = await api('/broadcasts');
          if (state.tab !== 'broadcast' || !historyWrap.isConnected) return;
          clear(historyWrap).appendChild(broadcastHistoryTable(fresh.broadcasts || []));
          schedulePoll(fresh.broadcasts || []);
        } catch (err) { /* ignore */ }
      }, 1200);
    }
    refreshBtn.addEventListener('click', refreshHistory);

    content.replaceChildren(formCard, historyCard);
    schedulePoll(data.broadcasts || []);
  }

  // ===================== پنل PasarGuard =====================
  async function renderPanelTab(content) {
    const s = await api('/panel/settings');
    if (state.tab !== 'panel' || !content.isConnected) return;

    const errBox = h('div', { class: 'error-box hidden', style: { marginBottom: '10px' }, role: 'alert' });
    const showErr = (m) => { errBox.textContent = m; errBox.classList.remove('hidden'); };
    const hideErr = () => errBox.classList.add('hidden');

    const urlInput = h('input', { class: 'input mono', id: 'panel-url', type: 'url', dir: 'ltr', maxlength: '300', placeholder: 'https://panel.example.com:8000' });
    urlInput.value = s.url || '';
    const authSel = h('select', { class: 'select', id: 'panel-auth-mode' },
      h('option', { value: 'auto' }, PANEL_AUTH_MODE_LABEL.auto + ' (کلید API در اولویت)'),
      h('option', { value: 'api_key' }, 'کلید API — هدر X-Api-Key'),
      h('option', { value: 'password' }, 'نام کاربری و رمز ادمین — POST /api/admin/token')
    );
    authSel.value = s.auth_mode || 'auto';
    const userInput = h('input', { class: 'input mono', id: 'panel-username', type: 'text', dir: 'ltr', maxlength: '128', autocomplete: 'off', placeholder: 'admin' });
    userInput.value = s.username || '';
    const passInput = h('input', {
      class: 'input', id: 'panel-password', type: 'password', dir: 'ltr', maxlength: '256', autocomplete: 'new-password',
      placeholder: s.has_password ? 'ذخیره شده — برای تغییر، رمز جدید را وارد کنید' : 'رمز عبور ادمین پنل',
    });
    const clearPassBox = h('input', { type: 'checkbox', id: 'panel-clear-password' });
    const keyInput = h('input', {
      class: 'input mono', id: 'panel-api-key', type: 'password', dir: 'ltr', maxlength: '200', autocomplete: 'off',
      placeholder: s.has_api_key ? 'ذخیره شده (pg_key_…) — برای تغییر، کلید جدید را وارد کنید' : 'pg_key_…',
    });
    const clearKeyBox = h('input', { type: 'checkbox', id: 'panel-clear-api-key' });
    const groupsInput = h('input', { class: 'input mono', id: 'panel-group-ids', type: 'text', dir: 'ltr', maxlength: '600', placeholder: 'مثلاً 1,2 — خالی = تشخیص خودکار از پنل' });
    groupsInput.value = (s.group_ids || []).join(',');
    let selectedGroups = new Set((s.group_ids || []).map(String));
    const groupChecks = [];
    function syncGroupChecks() {
      groupChecks.forEach(({ id, cb }) => { cb.checked = selectedGroups.has(String(id)); });
    }
    groupsInput.addEventListener('input', () => {
      selectedGroups = new Set(groupsInput.value.replace(/،/g, ',').split(',').map((x) => x.trim()).filter(Boolean));
      syncGroupChecks();
    });

    const groupsBox = h('div', { id: 'panel-groups-list' },
      h('div', { class: 'muted', style: { fontSize: '12px' } }, 'برای مشاهده گروه‌های پنل روی «دریافتن گروه‌ها از پنل» کلیک کنید.')
    );

    function renderGroupList(groups) {
      groupChecks.length = 0;
      if (!groups.length) {
        clear(groupsBox).appendChild(h('div', { class: 'muted' }, 'گروهی در پنل یافت نشد. ابتدا در PasarGuard گروه بسازید.'));
        return;
      }
      const rows = groups.map((g) => {
        const cb = h('input', { type: 'checkbox' });
        cb.checked = selectedGroups.has(String(g.id));
        groupChecks.push({ id: g.id, cb });
        cb.addEventListener('change', () => {
          if (cb.checked) selectedGroups.add(String(g.id));
          else selectedGroups.delete(String(g.id));
          const known = groups.map((x) => String(x.id)).filter((id) => selectedGroups.has(id));
          const extra = Array.from(selectedGroups).filter((id) => !groups.some((x) => String(x.id) === id));
          groupsInput.value = known.concat(extra).join(',');
        });
        return h('label', { class: 'check-row' },
          cb,
          h('div', null,
            h('div', null,
              h('strong', { class: 'mono', dir: 'ltr' }, '#' + g.id), ' — ' + (g.name || 'بدون نام'),
              g.is_disabled ? h('span', { class: 'badge red', style: { marginRight: '6px' } }, 'غیرفعال') : null
            ),
            h('div', { class: 'muted', style: { fontSize: '12px' } },
              'inbound tags: ' + ((g.inbound_tags || []).join(', ') || '—') +
              (g.total_users != null ? ' — کاربران: ' + fa(g.total_users) : '')
            )
          )
        );
      });
      clear(groupsBox).append(...rows);
    }

    const fetchGroupsBtn = h('button', {
      class: 'btn ghost sm', id: 'panel-fetch-groups', type: 'button', onClick: async () => {
        fetchGroupsBtn.disabled = true;
        clear(groupsBox).appendChild(h('div', { class: 'muted' }, 'در حال دریافت گروه‌ها از پنل…'));
        try {
          const res = await api('/panel/groups');
          renderGroupList(res.groups || []);
          if ((res.configured_group_ids || []).length && !selectedGroups.size) {
            selectedGroups = new Set(res.configured_group_ids.map(String));
            groupsInput.value = Array.from(selectedGroups).join(',');
            syncGroupChecks();
          }
          toast('گروه‌ها دریافت شد.', 'ok');
        } catch (err) {
          clear(groupsBox).appendChild(h('div', { class: 'error-box' }, err.message || 'خطا در دریافت گروه‌ها'));
        } finally {
          fetchGroupsBtn.disabled = false;
        }
      },
    }, 'دریافتن گروه‌ها از پنل');

    const testBox = h('div', { id: 'panel-test-result', style: { marginTop: '10px' } });
    const renderTestResult = (res) => {
      if (res.ok) {
        const groupsCount = Array.isArray(res.groups) ? res.groups.length : 0;
        clear(testBox).appendChild(h('div', {
          class: 'success-box',
        },
          'اتصال موفق — ادمین: ' + (res.admin_username || '—') +
          ' — روش احراز هویت: ' + (PANEL_AUTH_MODE_LABEL[res.auth_mode] || res.auth_mode) +
          ' — تأخیر: ' + fa(res.latency_ms || 0) + ' میلی‌ثانیه — گروه‌ها: ' + fa(groupsCount) +
          (res.groups_error ? ' (خطا در دریافت گروه‌ها: ' + res.groups_error + ')' : '')
        ));
      } else {
        clear(testBox).appendChild(h('div', { class: 'error-box', style: { marginBottom: '0' } },
          'اتصال ناموفق: ' + (res.error || 'خطای ناشناخته')));
      }
    };

    const saveBtn = h('button', {
      class: 'btn', id: 'panel-save', type: 'button', onClick: async () => {
        hideErr();
        saveBtn.disabled = true;
        const payload = {};
        if (urlInput.value.trim() !== (s.url || '')) payload.url = urlInput.value.trim();
        if (userInput.value.trim() !== (s.username || '')) payload.username = userInput.value.trim();
        if (authSel.value !== (s.auth_mode || 'auto')) payload.auth_mode = authSel.value;
        if (groupsInput.value.trim() !== (s.group_ids || []).join(',')) payload.group_ids = groupsInput.value.trim();
        if (passInput.value) payload.password = passInput.value;
        else if (clearPassBox.checked) payload.clear_password = true;
        if (keyInput.value.trim()) payload.api_key = keyInput.value.trim();
        else if (clearKeyBox.checked) payload.clear_api_key = true;
        try {
          await api('/panel/settings', { method: 'PUT', body: payload });
          toast('تنظیمات پنل ذخیره شد.', 'ok');
          await renderPanelTab(content);
        } catch (err) {
          const detail = err.fields && Object.keys(err.fields).length
            ? Object.values(err.fields).join(' ')
            : (err.message || 'خطا در ذخیره تنظیمات');
          showErr(detail);
          saveBtn.disabled = false;
        }
      },
    }, 'ذخیره تنظیمات');

    const testBtn = h('button', {
      class: 'btn ghost', id: 'panel-test', type: 'button', onClick: async () => {
        testBtn.disabled = true;
        clear(testBox).appendChild(h('div', { class: 'muted' }, 'در حال تست اتصال…'));
        try {
          const res = await api('/panel/test', { method: 'POST', body: {} });
          renderTestResult(res);
        } catch (err) {
          clear(testBox).appendChild(h('div', { class: 'error-box', style: { marginBottom: '0' } }, err.message || 'خطا در تست اتصال'));
        } finally {
          testBtn.disabled = false;
        }
      },
    }, 'تست اتصال');

    const resetBtn = h('button', {
      class: 'btn ghost sm', id: 'panel-reset', type: 'button', onClick: async () => {
        const ok = await confirmDialog(
          'بازنشانی به مقادیر .env',
          'همه بازنویسی‌های ذخیره‌شده در پنل وب حذف می‌شوند و تنظیمات از فایل .env خوانده می‌شود. ادامه می‌دهید؟',
          'بازنشانی', true
        );
        if (!ok) return;
        try {
          await api('/panel/settings', { method: 'PUT', body: { reset_to_env: true } });
          toast('تنظیمات از .env بارگذاری شد.', 'ok');
          await renderPanelTab(content);
        } catch (err) {
          toast(err.message, 'err');
        }
      },
    }, 'بازنشانی به .env');

    const overriddenKeys = Object.keys(s.overridden || {}).filter((k) => s.overridden[k]);
    const overrideNames = {
      url: 'آدرس پنل', username: 'نام کاربری', password: 'رمز عبور',
      api_key: 'کلید API', auth_mode: 'روش احراز هویت', group_ids: 'گروه‌ها',
    };

    content.replaceChildren(
      h('section', { class: 'card' },
        h('div', { class: 'card-head' },
          h('h2', null, 'اتصال به پنل PasarGuard'),
          h('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center' } },
            s.configured ? h('span', { class: 'badge green' }, 'تنظیم شده') : h('span', { class: 'badge amber' }, 'تنظیم نشده'),
            h('span', { class: 'badge' }, 'روش مؤثر: ' + (PANEL_AUTH_MODE_LABEL[s.effective_auth_mode] || s.effective_auth_mode))
          )
        ),
        h('p', { class: 'hint', style: { marginBottom: '10px' } },
          'آدرس و کلید API پنل را اینجا یا در فایل .env (PANEL_URL / PANEL_API_KEY یا PANEL_USERNAME / PANEL_PASSWORD) تنظیم کنید. ' +
          'کلید API با هدر X-Api-Key ارسال می‌شود؛ در حالت نام کاربری/رمز، توکن از POST /api/admin/token گرفته و به‌صورت خودکار تازه می‌شود. ' +
          'مقادیر خالی از .env خوانده می‌شوند و با خالی گذاشتن فیلد رمز/کلید، مقدار ذخیره‌شده تغییر نمی‌کند.'
        ),
        overriddenKeys.length
          ? h('div', { class: 'hint', style: { marginBottom: '10px' } },
              'مقادیر بازنویسی‌شده از پنل وب: ' + overriddenKeys.map((k) => overrideNames[k] || k).join('، '))
          : null,
        errBox,
        h('div', { class: 'field' }, h('label', null, 'آدرس پنل (PANEL_URL)'), urlInput),
        h('div', { class: 'form-grid' },
          h('div', { class: 'field' }, h('label', null, 'روش احراز هویت (PANEL_AUTH_MODE)'), authSel),
          h('div', { class: 'field' }, h('label', null, 'نام کاربری ادمین (PANEL_USERNAME)'), userInput)
        ),
        h('div', { class: 'form-grid' },
          h('div', { class: 'field' },
            h('label', null, 'رمز عبور ادمین (PANEL_PASSWORD)'), passInput,
            s.has_password
              ? h('label', { class: 'check-row' }, clearPassBox, 'حذف رمز ذخیره‌شده در پنل وب (بازگشت به .env)')
              : null
          ),
          h('div', { class: 'field' },
            h('label', null, 'کلید API (PANEL_API_KEY)'), keyInput,
            s.has_api_key
              ? h('label', { class: 'check-row' }, clearKeyBox, 'حذف کلید API ذخیره‌شده در پنل وب (بازگشت به .env)')
              : null
          )
        ),
        h('div', { class: 'field' },
          h('label', null, 'گروه‌های پیش‌فرض کاربر جدید (PANEL_GROUP_IDS)'),
          h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } }, groupsInput, fetchGroupsBtn),
          groupsBox,
          h('div', { class: 'hint', style: { marginTop: '6px' } },
            'گروه در PasarGuard تعیین‌کننده inbound های کاربر است. اگر خالی باشد، در صورت وجود فقط یک گروه فعال همان انتخاب می‌شود و در غیر این صورت باید گروه(ها) را انتخاب کنید.')
        ),
        h('div', { style: { display: 'flex', gap: '8px', flexWrap: 'wrap', marginTop: '12px' } }, saveBtn, testBtn, resetBtn),
        testBox
      ),
      h('section', { class: 'card' },
        h('h2', null, 'جریان ساخت خودکار کانفیگ'),
        h('p', { class: 'hint', style: { lineHeight: '1.9' } },
          'پس از تایید سفارش (دکمه «⚡ تایید و ساخت کانفیگ» در پیام ادمین تلگرام یا دکمه «تایید و ساخت کانفیگ» در تب سفارش‌ها)، کاربر پنل با نام tg<telegram_id>_<order_id> ساخته می‌شود ' +
          'و حجم/انقضای پلن روی آن اعمال می‌شود؛ سپس لینک اشتراک، کد QR، حجم و تاریخ انقضا و راهنمای اتصال برای کاربر ارسال می‌شود. ' +
          'اگر کاربر از قبل سرویس فعال در پنل داشته باشد، همان کاربر پنل تمدید/شارژ حجم می‌شود (حجم اضافه و مدت پلن به مقدار فعلی اضافه می‌شود). ' +
          'در صورت خطای پنل، سفارش به وضعیت «ناموفق» می‌رود و تلاش مجدد خودکار و دستی (دکمه «🔁 تلاش مجدد») انجام می‌شود. ' +
          'متن‌های «در حال آماده‌سازی» و «تحویل کانفیگ» از تب «متن‌ها» (provisioning_pending_text و config_delivery_text) قابل ویرایش هستند.'
        )
      )
    );
  }

  // ===================== شروع =====================
  async function boot() {
    try {
      const status = await api('/auth/status', { noAuthHandler: true });
      state.csrf = status.csrf_token;
      state.setupRequired = status.setup_required;
      state.setupTokenRequired = status.setup_token_required;
      if (status.authenticated) {
        state.user = status.username;
        await enterApp();
      } else {
        renderAuth();
      }
    } catch (err) {
      document.getElementById('app').replaceChildren(
        h('div', { class: 'auth-wrap' },
          h('div', { class: 'auth-card' },
            h('h1', null, 'خطا در بارگذاری پنل'),
            h('div', { class: 'error-box' }, err.message || 'خطای ناشناخته'),
            h('button', { class: 'btn block', type: 'button', style: { marginTop: '12px' }, onClick: () => window.location.reload() }, 'تلاش دوباره')
          )
        )
      );
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
