(() => {
  // Register at the root on every route, including an already-installed PWA.
  // Installation UI may be absent or standalone mode may return early.
  if ('serviceWorker' in navigator && (location.protocol === 'https:' || location.hostname === 'localhost')) {
    navigator.serviceWorker.register('/service-worker.js', { scope: '/', updateViaCache: 'none' }).catch(() => {});
  }
  const card = document.querySelector('[data-pwa-install-card]');
  if (!card) return;
  const button = card.querySelector('[data-pwa-install-button]');
  const help = card.querySelector('[data-pwa-help]');
  const lang = (document.documentElement.lang || 'en').toLowerCase().startsWith('hi') ? 'hi' : 'en';
  const strings = lang === 'hi' ? {
    title: 'ShopCoin ऐप इंस्टॉल करें', description: 'अपने शॉपिंग रिवॉर्ड, बिल और वॉलेट जल्दी खोलने के लिए ShopCoin इंस्टॉल करें।',
    button: 'ऐप इंस्टॉल करें', android: 'Android: Chrome मेन्यू ⋮ खोलें और “Install app” या “Add to Home screen” चुनें।',
    ios: 'iPhone/iPad: Safari में Share बटन दबाएँ, फिर “Add to Home Screen” चुनें।'
  } : {
    title: 'Install ShopCoin App', description: 'Install ShopCoin on your device for quick access to your shopping rewards, bills and wallet.',
    button: 'Install App', android: 'Android: Open the Chrome menu ⋮ and choose “Install app” or “Add to Home screen”.',
    ios: 'iPhone/iPad: In Safari, tap Share, then choose “Add to Home Screen”.'
  };
  card.querySelector('[data-pwa-title]').textContent = strings.title;
  card.querySelector('[data-pwa-description]').textContent = strings.description;
  button.textContent = strings.button;
  const standalone = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  if (standalone) return;

  let installPrompt = null;
  const showHelp = (text) => { help.textContent = text; help.hidden = false; card.hidden = false; };
  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    installPrompt = event;
    button.hidden = false;
    card.hidden = false;
  });
  button.addEventListener('click', async () => {
    if (!installPrompt) return;
    installPrompt.prompt();
    await installPrompt.userChoice;
    installPrompt = null;
    button.hidden = true;
  });
  window.addEventListener('appinstalled', () => { card.hidden = true; });

  const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
  const isAndroidChrome = /android/i.test(navigator.userAgent) && /chrome/i.test(navigator.userAgent);
  if (isIOS) showHelp(strings.ios);
  else if (isAndroidChrome) showHelp(strings.android);

})();
