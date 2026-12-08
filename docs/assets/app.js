const tabButtons = document.querySelectorAll('.tab-btn');
const tabContents = document.querySelectorAll('.showcase-content');

tabButtons.forEach((btn) => {
  btn.addEventListener('click', () => {
    tabButtons.forEach((b) => b.classList.remove('active'));
    tabContents.forEach((c) => c.classList.remove('active'));
    btn.classList.add('active');
    const target = document.getElementById(btn.dataset.tab);
    if (target) target.classList.add('active');
  });
});

const copyBtn = document.getElementById('copyBtn');
const installSnippet = `git clone https://github.com/Patopatetico2-lab/ducksdrive.git\ncd ducksdrive\nchmod +x install.sh\n./install.sh`;

if (copyBtn) {
  copyBtn.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(installSnippet);
      const original = copyBtn.textContent;
      copyBtn.textContent = copyBtn.dataset.copiedLabel || 'Copied! ✓';
      setTimeout(() => {
        copyBtn.textContent = original;
      }, 2000);
    } catch (_) {
      // Clipboard API unavailable in restricted contexts
    }
  });
}
