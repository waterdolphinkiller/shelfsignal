/* Lightweight EN / 华语 bilingual switcher for ShelfSignal static GEO/SEO site */
(function () {
  function getLang() {
    try { return localStorage.getItem('ss_site_lang') || 'en'; } catch (e) { return 'en'; }
  }
  function setLang(v) {
    try { localStorage.setItem('ss_site_lang', v); } catch (e) {}
  }
  function apply() {
    const lang = getLang();
    document.documentElement.lang = lang === 'zh' ? 'zh-Hans' : 'en';
    document.querySelectorAll('[data-en][data-zh]').forEach(el => {
      el.textContent = lang === 'zh' ? el.getAttribute('data-zh') : el.getAttribute('data-en');
    });
    const btn = document.getElementById('siteLangBtn');
    if (btn) btn.textContent = lang === 'en' ? '华语' : 'EN';
  }
  window.toggleSiteLang = function () {
    setLang(getLang() === 'en' ? 'zh' : 'en');
    apply();
  };
  document.addEventListener('DOMContentLoaded', apply);
})();
