(() => {
  const loader = document.querySelector('[data-navigation-loader]');
  if (!loader) return;
  let showTimer;
  const hide = () => { clearTimeout(showTimer); loader.classList.remove('is-visible'); loader.setAttribute('aria-hidden', 'true'); };
  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[href]');
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (link.target && link.target !== '_self' || link.hasAttribute('download') || link.hasAttribute('data-no-loading')) return;
    let destination;
    try { destination = new URL(link.href, window.location.href); } catch (_) { return; }
    if (destination.origin !== window.location.origin || (destination.pathname === location.pathname && destination.search === location.search)) return;
    clearTimeout(showTimer);
    showTimer = setTimeout(() => { loader.classList.add('is-visible'); loader.setAttribute('aria-hidden', 'false'); }, 110);
  });
  window.addEventListener('pageshow', hide);
  window.addEventListener('pagehide', () => clearTimeout(showTimer));
})();
