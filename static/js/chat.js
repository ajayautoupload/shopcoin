(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const labels = () => document.documentElement.lang === 'hi'
    ? { failed: 'संदेश भेजा नहीं जा सका।', sound: 'नया संदेश', broadcast: 'संदेश भेजा गया।', alerts: 'अलर्ट चालू हैं' }
    : { failed: 'Message could not be sent.', sound: 'New chat message', broadcast: 'Message sent.', alerts: 'Alerts enabled' };
  const escapeText = (value) => String(value).replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const chat = document.querySelector('[data-chat]');
  let soundEnabled = false;
  let audioContext;
  const beep = () => {
    if (!soundEnabled || document.hidden) return;
    try {
      audioContext ||= new (window.AudioContext || window.webkitAudioContext)();
      if (audioContext.state === 'suspended') audioContext.resume();
      const oscillator = audioContext.createOscillator();
      const gain = audioContext.createGain();
      oscillator.frequency.value = 740; gain.gain.value = 0.035;
      oscillator.connect(gain); gain.connect(audioContext.destination);
      oscillator.start(); oscillator.stop(audioContext.currentTime + 0.12);
    } catch (_) {}
  };
  if (chat) {
    const box = chat.querySelector('[data-chat-messages]');
    const status = chat.querySelector('[data-chat-status]');
    const form = chat.querySelector('[data-chat-form]');
    let cursor = Math.max(0, ...Array.from(box.querySelectorAll('[data-message-id]'), (node) => Number(node.dataset.messageId) || 0));
    const append = (message, alertNew = false) => {
      if (box.querySelector(`[data-message-id="${Number(message.id)}"]`)) return;
      box.querySelector('[data-empty-state]')?.remove();
      const bubble = document.createElement('article');
      bubble.className = `chat-bubble ${message.mine ? 'mine' : 'theirs'}`;
      bubble.dataset.messageId = message.id;
      bubble.innerHTML = `<p data-no-translate>${escapeText(message.body)}</p><time>${escapeText(message.created_at)}</time>`;
      box.append(bubble); box.scrollTop = box.scrollHeight;
      cursor = Math.max(cursor, Number(message.id) || 0);
      if (alertNew && !message.mine) {
        beep();
        if (!document.hidden && 'Notification' in window && Notification.permission === 'granted') {
          new Notification(labels().sound, { body: message.body.slice(0, 180), tag: `shopcoin-chat-${message.id}` });
        }
      }
    };
    const request = async (url, options = {}) => {
      const response = await fetch(url, { credentials: 'same-origin', ...options, headers: { 'X-CSRFToken': csrf, ...(options.headers || {}) } });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || labels().failed);
      return data;
    };
    const poll = async () => {
      if (document.hidden) return;
      try {
        const data = await request(`${chat.dataset.pollUrl}?after=${cursor}`, { headers: { 'X-Requested-With': 'XMLHttpRequest' } });
        data.messages.forEach((message) => append(message, true));
        document.querySelectorAll('[data-chat-unread]').forEach((badge) => { badge.textContent = data.unread || ''; badge.style.display = data.unread ? 'inline-grid' : 'none'; });
      } catch (_) {}
    };
    form.addEventListener('submit', async (event) => {
      event.preventDefault(); status.textContent = '';
      const textarea = form.elements.body;
      const body = textarea.value.trim(); if (!body) return;
      const button = form.querySelector('button'); button.disabled = true;
      form.querySelector('[data-send-spinner]').classList.remove('d-none');
      try {
        const data = await request(chat.dataset.sendUrl, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ body, client_message_id: crypto.randomUUID() }) });
        append(data.message); textarea.value = ''; textarea.focus();
      } catch (error) { status.textContent = error.message || labels().failed; }
      finally { button.disabled = false; form.querySelector('[data-send-spinner]').classList.add('d-none'); }
    });
    chat.querySelector('[data-enable-alerts]')?.addEventListener('click', async (event) => {
      if ('Notification' in window && Notification.permission === 'default') await Notification.requestPermission();
      soundEnabled = true;
      try { audioContext ||= new (window.AudioContext || window.webkitAudioContext)(); await audioContext.resume(); beep(); } catch (_) {}
      event.currentTarget.textContent = labels().alerts;
    });
    window.setInterval(poll, 4500); document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    poll();
  }
  document.querySelector('[data-broadcast-form]')?.addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const body = form.elements.body.value.trim();
    if (!body || !window.confirm(`Send this message to ${document.querySelectorAll('.chat-contact').length} connected customers?`)) return;
    const button = form.querySelector('button'); const status = form.querySelector('[data-broadcast-status]'); button.disabled = true;
    try {
      const response = await fetch(form.dataset.sendUrl, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf }, body: JSON.stringify({ body, client_message_id: crypto.randomUUID() }) });
      const data = await response.json(); if (!response.ok) throw new Error(data.error || labels().failed);
      status.textContent = `${labels().broadcast} (${data.sent_count})`; form.elements.body.value = '';
    } catch (error) { status.textContent = error.message || labels().failed; }
    finally { button.disabled = false; }
  });
})();
