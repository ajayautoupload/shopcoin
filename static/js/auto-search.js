(() => {
  document.querySelectorAll('form[data-auto-search]').forEach((form) => {
    const search = form.querySelector('input[type="search"], input[name="q"]');
    const selects = form.querySelectorAll('select');
    const dates = form.querySelectorAll('input[type="date"]');
    let timer;
    search?.addEventListener('input', () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => form.requestSubmit(), 350);
    });
    selects.forEach((select) => select.addEventListener('change', () => form.requestSubmit()));
    dates.forEach((date) => date.addEventListener('change', () => form.requestSubmit()));
  });
})();
