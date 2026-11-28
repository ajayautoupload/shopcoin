(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const hindi = () => document.documentElement.lang === 'hi';
  const labels = () => hindi()
    ? { failed: 'संदेश भेजा नहीं जा सका।', sound: 'नया संदेश', broadcast: 'ब्रॉडकास्ट भेजा गया।', alerts: 'ध्वनि चालू है', connected: 'कनेक्टेड', reconnecting: 'फिर से जुड़ रहे हैं…', bill: 'ShopCoin बिल', total: 'कुल राशि', paid: 'भुगतान', remaining: 'बाकी', view: 'बिल देखें', read: 'पढ़ा गया', sent: 'भेजा गया', sendBill: 'बिल चैट में भेजा गया।', confirm: 'क्या आप यह संदेश चयनित ग्राहकों को भेजना चाहते हैं?' }
    : { failed: 'Message could not be sent.', sound: 'New chat message', broadcast: 'Broadcast sent.', alerts: 'Sound enabled', connected: 'Connected', reconnecting: 'Reconnecting…', bill: 'ShopCoin Bill', total: 'Total', paid: 'Paid', remaining: 'Remaining', view: 'View bill', read: 'Read', sent: 'Sent', sendBill: 'Bill shared in the chat.', confirm: 'Send this message to the selected customers?' };
  const escapeText = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
  const setUnread = (count) => document.querySelectorAll('[data-chat-unread]').forEach((badge) => {
    count = Math.max(0, Number(count) || 0); badge.textContent = count || ''; badge.style.display = count ? 'inline-grid' : 'none';
  });
  const chat = document.querySelector('[data-chat]');
  let soundEnabled = false;
  let audioContext;
  const beep = () => {
    if (!soundEnabled || document.hidden) return;
    try {
      audioContext ||= new (window.AudioContext || window.webkitAudioContext)();
      if (audioContext.state === 'suspended') audioContext.resume();
      const oscillator = audioContext.createOscillator(); const gain = audioContext.createGain();
      oscillator.frequency.value = 740; gain.gain.value = 0.035; oscillator.connect(gain); gain.connect(audioContext.destination);
      oscillator.start(); oscillator.stop(audioContext.currentTime + 0.12);
    } catch (_) {}
  };
  const request = async (url, options = {}) => {
    const response = await fetch(url, { credentials: 'same-origin', ...options, headers: { 'X-CSRFToken': csrf, ...(options.headers || {}) } });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || labels().failed);
    return data;
  };
  if (chat) {
    const box = chat.querySelector('[data-chat-messages]');
    const status = chat.querySelector('[data-chat-status]');
    const form = chat.querySelector('[data-chat-form]');
    const connection = chat.querySelector('[data-connection-status]');
    let cursor = Math.max(0, ...Array.from(box.querySelectorAll('[data-message-id]'), (node) => Number(node.dataset.messageId) || 0));
    let socket;
    let retryDelay = 1000;
    let fallbackTimer;
    const renderBill = (bill) => `<div class="chat-bill-card"><span class="chat-bill-mark"><i class="fa-solid fa-receipt" aria-hidden="true"></i></span><strong>${labels().bill}</strong><small>${escapeText(bill.number)} · ${escapeText(bill.shop)}</small><dl><div><dt>${labels().total}</dt><dd>₹${escapeText(bill.total)}</dd></div><div><dt>${labels().paid}</dt><dd>₹${escapeText(bill.paid)}</dd></div><div><dt>${labels().remaining}</dt><dd>₹${escapeText(bill.remaining)}</dd></div></dl><small>${escapeText(bill.date)} · ${escapeText(bill.status)}</small><a class="btn btn-sm btn-outline-brand" href="${escapeText(bill.url)}">${labels().view}</a></div>`;
    const append = (message, alertNew = false) => {
      if (!message || box.querySelector(`[data-message-id="${Number(message.id)}"]`)) return false;
      box.querySelector('[data-empty-state]')?.remove();
      const bubble = document.createElement('article'); bubble.className = `chat-bubble ${message.mine ? 'mine' : 'theirs'}`; bubble.dataset.messageId = message.id;
      bubble.innerHTML = `${message.bill ? renderBill(message.bill) : `<p data-no-translate>${escapeText(message.body)}</p>`}<time>${escapeText(message.created_at)}</time>${message.mine ? `<small class="chat-read-status">${message.read ? labels().read : labels().sent}</small>` : ''}`;
      box.append(bubble); box.scrollTop = box.scrollHeight; cursor = Math.max(cursor, Number(message.id) || 0);
      if (alertNew && !message.mine) {
        beep();
        if (!document.hidden && 'Notification' in window && Notification.permission === 'granted') new Notification(labels().sound, { body: message.bill ? `${labels().bill} ${message.bill.number}` : String(message.body || '').slice(0, 180), tag: `shopcoin-chat-${message.id}` });
      }
      return true;
    };
    const refreshRead = async () => { try { const data = await request(chat.dataset.readUrl, { method: 'POST' }); setUnread(data.unread); } catch (_) {} };
    const poll = async () => {
      if (document.hidden) return;
      try {
        const data = await request(`${chat.dataset.pollUrl}?after=${cursor}`, { headers: { 'X-Requested-With': 'XMLHttpRequest' } });
        let addedIncoming = false; data.messages.forEach((message) => { addedIncoming = append(message, true) || addedIncoming; });
        setUnread(data.unread); if (addedIncoming) refreshRead();
      } catch (_) {}
    };
    const startFallback = () => {
      if (!fallbackTimer) fallbackTimer = window.setInterval(poll, 4500);
      if (connection) connection.textContent = labels().reconnecting;
    };
    const connect = () => {
      if (!('WebSocket' in window)) { startFallback(); return; }
      const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/messages/${encodeURIComponent(chat.dataset.conversationId)}/`;
      try { socket = new WebSocket(url); } catch (_) { startFallback(); scheduleReconnect(); return; }
      socket.onopen = () => { retryDelay = 1000; if (connection) connection.textContent = labels().connected; poll(); clearInterval(fallbackTimer); fallbackTimer = null; };
      socket.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data);
          if (data.unread !== undefined) setUnread(data.unread);
          if (data.event === 'message') { if (append(data.message, true) && !data.message.mine) refreshRead(); }
          if (data.event === 'read') data.message_ids.forEach((id) => { const bubble = box.querySelector(`[data-message-id="${Number(id)}"]`); if (bubble?.classList.contains('mine')) { const receipt = bubble.querySelector('.chat-read-status'); if (receipt) receipt.textContent = labels().read; } });
        } catch (_) {}
      };
      socket.onclose = () => { startFallback(); scheduleReconnect(); };
      socket.onerror = () => socket.close();
    };
    const scheduleReconnect = () => { const delay = retryDelay; retryDelay = Math.min(retryDelay * 2, 30000); setTimeout(() => { if (!document.hidden && (!socket || socket.readyState > 1)) connect(); }, delay); };
    form.addEventListener('submit', async (event) => {
      event.preventDefault(); status.textContent = '';
      const textarea = form.elements.body; const body = textarea.value.trim(); if (!body) return;
      const button = form.querySelector('button'); button.disabled = true; form.querySelector('[data-send-spinner]').classList.remove('d-none');
      try { const data = await request(chat.dataset.sendUrl, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ body, client_message_id: crypto.randomUUID() }) }); append(data.message); textarea.value = ''; textarea.focus(); }
      catch (error) { status.textContent = error.message || labels().failed; }
      finally { button.disabled = false; form.querySelector('[data-send-spinner]').classList.add('d-none'); }
    });
    chat.querySelector('[data-enable-alerts]')?.addEventListener('click', async (event) => {
      if ('Notification' in window && Notification.permission === 'default') await Notification.requestPermission();
      soundEnabled = true; try { audioContext ||= new (window.AudioContext || window.webkitAudioContext)(); await audioContext.resume(); beep(); } catch (_) {}
      event.currentTarget.textContent = labels().alerts;
    });
    chat.querySelector('[data-share-bill-button]')?.addEventListener('click', async (event) => {
      const button = event.currentTarget; const share = chat.querySelector('[data-share-bill]'); button.disabled = true;
      try { const data = await request(chat.dataset.billSendUrl, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ bill_id: share.dataset.billId, client_message_id: crypto.randomUUID() }) }); append(data.message); share.remove(); }
      catch (error) { status.textContent = error.message || labels().failed; button.disabled = false; }
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { poll(); if (!socket || socket.readyState > 1) connect(); } });
    refreshRead(); poll(); connect();
  }
  document.querySelector('[data-broadcast-form]')?.addEventListener('submit', async (event) => {
    event.preventDefault(); const form = event.currentTarget; const body = form.elements.body.value.trim();
    const selected = Array.from(form.querySelectorAll('input[name="customer_ids"]:checked'), (input) => input.value);
    const allCount = form.querySelectorAll('input[name="customer_ids"]').length; const count = selected.length || allCount;
    if (!body || !window.confirm(`${count} ${hindi() ? 'ग्राहकों को यह संदेश भेजें?' : labels().confirm}`)) return;
    const button = form.querySelector('button[type="submit"]'); const state = form.querySelector('[data-broadcast-status]'); button.disabled = true;
    try {
      const response = await fetch(form.dataset.sendUrl, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf }, body: JSON.stringify({ body, customer_ids: selected.length ? selected : null, client_message_id: crypto.randomUUID() }) });
      const data = await response.json(); if (!response.ok) throw new Error(data.error || labels().failed);
      state.textContent = `${labels().broadcast} ${data.sent_count}/${data.recipient_count}${data.failed_count ? ` · ${data.failed_count} ${hindi() ? 'विफल' : 'failed'}` : ''}`;
      form.elements.body.value = ''; form.querySelectorAll('input[name="customer_ids"]').forEach((input) => { input.checked = false; }); updateBroadcastPreview();
    } catch (error) { state.textContent = error.message || labels().failed; }
    finally { button.disabled = false; }
  });
  const broadcastForm = document.querySelector('[data-broadcast-form]');
  const updateBroadcastPreview = () => {
    if (!broadcastForm) return;
    const selected = broadcastForm.querySelectorAll('input[name="customer_ids"]:checked').length;
    broadcastForm.querySelector('[data-broadcast-count]').textContent = selected || broadcastForm.querySelectorAll('input[name="customer_ids"]').length;
    broadcastForm.querySelector('[data-broadcast-preview]').textContent = broadcastForm.elements.body.value.trim();
  };
  broadcastForm?.addEventListener('input', updateBroadcastPreview);
  broadcastForm?.addEventListener('change', updateBroadcastPreview);
})();
