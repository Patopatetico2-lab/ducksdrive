// Preview screenshot switcher
const previewTabs = document.querySelectorAll('.preview-tab');
const previewPanels = document.querySelectorAll('.preview-panel');
const previewCaption = document.getElementById('previewCaption');

previewTabs.forEach((tab) => {
  tab.addEventListener('click', () => {
    previewTabs.forEach((t) => {
      t.classList.remove('active');
      t.setAttribute('aria-selected', 'false');
    });
    previewPanels.forEach((p) => p.classList.remove('active'));

    tab.classList.add('active');
    tab.setAttribute('aria-selected', 'true');
    const target = document.getElementById(tab.dataset.preview);
    if (target) target.classList.add('active');
    if (previewCaption && tab.dataset.caption) {
      previewCaption.textContent = tab.dataset.caption;
    }
  });
});

// Installation method tabs
const installTabs = document.querySelectorAll('.install-tab');
const installPanels = document.querySelectorAll('.install-panel');

installTabs.forEach((tab) => {
  tab.addEventListener('click', () => {
    installTabs.forEach((t) => {
      t.classList.remove('active');
      t.setAttribute('aria-selected', 'false');
    });
    installPanels.forEach((p) => p.classList.remove('active'));

    tab.classList.add('active');
    tab.setAttribute('aria-selected', 'true');
    const target = document.getElementById(tab.dataset.install);
    if (target) target.classList.add('active');
  });
});

// Copy active install command
const copyInstallBtn = document.getElementById('copyInstallBtn');
if (copyInstallBtn) {
  const labelSpan = copyInstallBtn.querySelector('span');
  const defaultLabel = copyInstallBtn.dataset.copyLabel || 'Copy';
  const copiedLabel = copyInstallBtn.dataset.copiedLabel || 'Copied';
  let resetTimer = null;

  copyInstallBtn.addEventListener('click', async () => {
    const activeCmd = document.querySelector('.install-panel.active .install-cmd');
    const text = activeCmd ? (activeCmd.dataset.raw || activeCmd.textContent.trim()) : '';
    if (!text) return;

    try {
      await navigator.clipboard.writeText(text);
      if (labelSpan) labelSpan.textContent = copiedLabel;
      if (resetTimer) clearTimeout(resetTimer);
      resetTimer = setTimeout(() => {
        if (labelSpan) labelSpan.textContent = defaultLabel;
      }, 1800);
    } catch (_) {
      // Clipboard API unavailable in restricted contexts
    }
  });
}

// Light / dark theme toggle
const themeToggle = document.getElementById('themeToggle');
if (themeToggle) {
  const getEffectiveTheme = () => {
    const explicit = document.documentElement.getAttribute('data-theme');
    if (explicit === 'dark' || explicit === 'light') return explicit;
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  };

  themeToggle.addEventListener('click', () => {
    const next = getEffectiveTheme() === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try {
      localStorage.setItem('ducksdrive-theme', next);
    } catch (_) {
      // Storage unavailable
    }
  });
}
