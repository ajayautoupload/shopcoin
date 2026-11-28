document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('form').forEach((form) => {
    form.querySelectorAll('input:not([type=hidden]), textarea, select').forEach((field) => {
      if (field.type === 'checkbox') field.classList.add('form-check-input');
      if (!field.classList.contains('form-control') && field.type !== 'checkbox' && field.type !== 'file') {
        field.classList.add('form-control');
      }
      if (field.type === 'file') field.classList.add('form-control');
    });
  });

  document.querySelectorAll('img[data-fallback]').forEach((image) => {
    const useFallback = () => {
      image.src = image.dataset.fallback;
      image.removeAttribute('data-fallback');
    };
    image.addEventListener('error', useFallback, { once: true });
    if (image.complete && image.naturalWidth === 0) useFallback();
  });

  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches('[data-loading]') || form.dataset.submitting === 'true') return;
    form.dataset.submitting = 'true';
    const button = event.submitter || form.querySelector('button[type="submit"], input[type="submit"]');
    if (!button) return;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    if (button instanceof HTMLButtonElement) {
      const spinner = document.createElement('span');
      spinner.className = 'spinner-border spinner-border-sm ms-2';
      spinner.setAttribute('aria-hidden', 'true');
      button.append(spinner);
    }
  }, true);
});
