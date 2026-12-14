(function () {
  const root = document.documentElement;
  const storageKey = 'softmart-theme';

  function readTheme() {
    try {
      const saved = localStorage.getItem(storageKey)
        || localStorage.getItem('theme')
        || localStorage.getItem('softmart-admin-theme');
      return saved === 'light' ? 'light' : 'dark';
    } catch (error) {
      return 'dark';
    }
  }

  function applyTheme(theme, persist) {
    const value = theme === 'light' ? 'light' : 'dark';
    root.dataset.theme = value;
    root.dataset.adminTheme = value;
    if (document.body) {
      document.body.classList.toggle('light-theme', value === 'light');
      document.body.classList.toggle('dark-theme', value === 'dark');
    }
    const themeColor = document.querySelector('meta[name="theme-color"]');
    if (themeColor) themeColor.content = value === 'light' ? '#f4f7fb' : '#071326';

    document.querySelectorAll('[data-theme-toggle]').forEach(function (button) {
      const light = value === 'light';
      button.setAttribute('aria-pressed', String(light));
      button.setAttribute('aria-label', light ? 'Switch to dark mode' : 'Switch to light mode');
      button.title = light ? 'Switch to dark mode' : 'Switch to light mode';
      const icon = button.querySelector('[data-theme-icon]');
      if (icon) icon.className = light ? 'bi bi-moon-stars-fill' : 'bi bi-sun-fill';
      const label = button.querySelector('[data-theme-label]');
      if (label) label.textContent = light ? 'Light' : 'Dark';
      if (!icon && !label) button.textContent = light ? '🌙' : '☀️';
    });

    if (persist) {
      try {
        localStorage.setItem(storageKey, value);
        localStorage.setItem('theme', value);
        localStorage.setItem('softmart-admin-theme', value);
      } catch (error) {
        // Keep the selected theme for this page when browser storage is disabled.
      }
    }
    window.dispatchEvent(new CustomEvent('softmart-theme-change', { detail: value }));
  }

  applyTheme(readTheme(), false);

  window.addEventListener('storage', function (event) {
    if (event.key === storageKey || event.key === 'theme' || event.key === 'softmart-admin-theme') {
      applyTheme(event.newValue || 'dark', false);
    }
  });

  document.querySelectorAll('[data-theme-toggle]').forEach(function (button) {
    button.addEventListener('click', function (event) {
      event.preventDefault();
      applyTheme(root.dataset.theme === 'light' ? 'dark' : 'light', true);
    });
  });
})();
