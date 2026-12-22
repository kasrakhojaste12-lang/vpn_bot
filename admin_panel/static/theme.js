/* انتخاب پوسته پنل مدیریت: روشن / تیره / خودکار (پیش‌فرض خودکار)
 * این اسکریپت پیش از بارگذاری CSS و رندر صفحه اجرا می‌شود تا پرش رنگ ایجاد نشود.
 */
(function () {
  'use strict';

  var STORAGE_KEY = 'vpn_admin_theme';
  var MODES = ['auto', 'light', 'dark'];
  var media = (window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null);

  function normalizeMode(value) {
    return MODES.indexOf(value) !== -1 ? value : 'auto';
  }

  function resolveMode(mode) {
    mode = normalizeMode(mode);
    if (mode === 'dark') return 'dark';
    if (mode === 'light') return 'light';
    return media && media.matches ? 'dark' : 'light';
  }

  function readMode() {
    try {
      return normalizeMode(localStorage.getItem(STORAGE_KEY) || 'auto');
    } catch (e) {
      return 'auto';
    }
  }

  function writeMode(mode) {
    try {
      localStorage.setItem(STORAGE_KEY, mode);
    } catch (e) { /* حالت خصوصی / دسترسی نداشتن به localStorage */ }
  }

  function applyTheme() {
    var mode = readMode();
    var resolved = resolveMode(mode);
    var root = document.documentElement;
    if (!root) return resolved;
    root.setAttribute('data-theme-mode', mode);
    root.setAttribute('data-theme', resolved);
    root.style.colorScheme = resolved;
    try {
      window.dispatchEvent(new CustomEvent('admin-theme-change', {
        detail: { mode: mode, theme: resolved },
      }));
    } catch (e) { /* مرورگرهای قدیمی */ }
    return resolved;
  }

  function setMode(mode, persist) {
    mode = normalizeMode(mode);
    if (persist !== false) writeMode(mode);
    return applyTheme();
  }

  function cycleMode() {
    var current = readMode();
    // چرخه: خودکار → روشن → تیره → خودکار
    var next = current === 'auto' ? 'light' : (current === 'light' ? 'dark' : 'auto');
    setMode(next, true);
    return next;
  }

  function modeLabel(mode) {
    mode = normalizeMode(mode);
    if (mode === 'light') return 'روشن';
    if (mode === 'dark') return 'تیره';
    return 'خودکار (پیروی از سیستم)';
  }

  function modeIcon(mode) {
    mode = normalizeMode(mode);
    if (mode === 'light') return '☀️';
    if (mode === 'dark') return '🌙';
    return '🌓';
  }

  // اعمال فوری پیش از رندر (این فایل در <head> و پیش از CSS لود می‌شود)
  applyTheme();

  if (media) {
    var onSystemChange = function () {
      if (readMode() === 'auto') applyTheme();
    };
    if (media.addEventListener) media.addEventListener('change', onSystemChange);
    else if (media.addListener) media.addListener(onSystemChange);
  }

  // همگام‌سازی بین تب‌های باز پنل
  window.addEventListener('storage', function (ev) {
    if (ev.key === STORAGE_KEY) applyTheme();
  });

  window.AdminTheme = {
    STORAGE_KEY: STORAGE_KEY,
    getMode: readMode,
    getResolved: function () { return resolveMode(readMode()); },
    setMode: setMode,
    cycleMode: cycleMode,
    refresh: applyTheme,
    label: modeLabel,
    icon: modeIcon,
  };
})();
