(() => {
  const root = document.querySelector('[data-meta-integrations]');
  const button = root?.querySelector('[data-whatsapp-connect]');
  if (!root || !button) return;

  const status = root.querySelector('[data-meta-connection-status]');
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  let signupState = '';
  let signupInfo = null;
  let authorizationCode = '';
  let sdkReady = false;

  const say = (text, isError = false) => {
    status.textContent = text;
    status.classList.toggle('text-danger', isError);
    status.classList.toggle('text-success', !isError);
  };

  const finish = async () => {
    if (!signupState || !signupInfo || !authorizationCode) return;
    button.disabled = true;
    say('Verifying the selected WhatsApp account…');
    try {
      const response = await fetch(root.dataset.whatsappCompleteUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify({
          state: signupState,
          code: authorizationCode,
          business_account_id: String(signupInfo.waba_id || signupInfo.business_account_id || ''),
          phone_number_id: String(signupInfo.phone_number_id || ''),
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'WhatsApp could not be connected.');
      say('WhatsApp Business connected. Reloading account status…');
      window.location.reload();
    } catch (error) {
      say(error.message || 'WhatsApp could not be connected.', true);
      button.disabled = false;
    }
  };

  const onMessage = (event) => {
    if (!['https://www.facebook.com', 'https://web.facebook.com'].includes(event.origin)) return;
    let message = event.data;
    if (typeof message === 'string') {
      try { message = JSON.parse(message); } catch { return; }
    }
    if (!message || message.type !== 'WA_EMBEDDED_SIGNUP') return;
    if (message.event === 'CANCEL' || message.event === 'ERROR') {
      say('WhatsApp signup was cancelled or could not complete.', true);
      return;
    }
    if (message.event === 'FINISH' && message.data && typeof message.data === 'object') {
      signupInfo = message.data;
      void finish();
    }
  };

  const loadSdk = () => new Promise((resolve, reject) => {
    if (sdkReady && window.FB) return resolve();
    window.fbAsyncInit = () => {
      window.FB.init({
        appId: window.shopcoinMetaAppId,
        cookie: true,
        xfbml: false,
        version: window.shopcoinMetaGraphVersion,
      });
      sdkReady = true;
      resolve();
    };
    const script = document.createElement('script');
    script.src = 'https://connect.facebook.net/en_US/sdk.js';
    script.async = true;
    script.onerror = () => reject(new Error('Meta login SDK could not load.'));
    document.head.appendChild(script);
  });

  button.addEventListener('click', async () => {
    button.disabled = true;
    say('Starting secure WhatsApp signup…');
    try {
      const start = await fetch(root.dataset.whatsappStartUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'X-CSRFToken': csrf},
      });
      const config = await start.json();
      if (!start.ok) throw new Error(config.error || 'WhatsApp signup is not configured.');
      signupState = config.state;
      window.shopcoinMetaAppId = config.app_id;
      window.shopcoinMetaGraphVersion = config.graph_api_version;
      await loadSdk();
      window.addEventListener('message', onMessage);
      window.FB.login((response) => {
        authorizationCode = response?.authResponse?.code || '';
        if (!authorizationCode) {
          say('Meta did not return an authorization code. No account was connected.', true);
          button.disabled = false;
          return;
        }
        void finish();
      }, {
        config_id: config.config_id,
        response_type: 'code',
        override_default_response_type: true,
        extras: {setup: {}, featureType: 'whatsapp_business_app_onboarding', sessionInfoVersion: '3'},
      });
    } catch (error) {
      say(error.message || 'WhatsApp signup could not start.', true);
      button.disabled = false;
    }
  });
})();
