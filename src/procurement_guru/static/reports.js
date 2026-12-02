'use strict';
const button = document.getElementById('copy-report');
if (button) button.addEventListener('click', async () => {
  const status = document.getElementById('copy-status');
  try {
    const text = Array.from(document.querySelectorAll('.export-content')).map(el => el.value).join('\n');
    await navigator.clipboard.writeText(text);
    status.textContent = 'Report copied.';
  } catch (_) {
    status.textContent = 'Clipboard unavailable. Select the report text or use Download Report.';
  }
});
