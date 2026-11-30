(() => {
  if (document.querySelector('[data-chat]')) return;
  const script = document.currentScript;
  const endpoint = script?.dataset.unreadUrl;
  const setUnread = (value) => document.querySelectorAll('[data-chat-unread]').forEach((badge) => {
    const count = Math.max(0, Number(value) || 0);
    badge.textContent = count ? String(count) : '';
    badge.style.display = count ? 'inline-grid' : 'none';
  });
  const wsUrl = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/messages/updates/`;
  let socket;
  let retry = 1000;
  let timer;
  const refresh = async () => {
    if (!endpoint) return;
    try {
      const response = await fetch(endpoint, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
      if (response.ok) setUnread((await response.json()).unread);
    } catch (_) {}
  };
  const connect = () => {
    if (document.querySelector('[data-chat]')) return;
    try { socket = new WebSocket(wsUrl); } catch (_) { schedule(); return; }
    socket.onmessage = (event) => { try { const data = JSON.parse(event.data); if (data.event === 'unread' || data.unread !== undefined) setUnread(data.unread); } catch (_) {} };
    socket.onopen = () => { retry = 1000; clearInterval(timer); timer = null; refresh(); };
    socket.onclose = () => { if (!timer) timer = setInterval(refresh, 15000); schedule(); };
    socket.onerror = () => socket.close();
  };
  function schedule() { setTimeout(() => { if (!document.hidden) connect(); }, retry); retry = Math.min(retry * 2, 30000); }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && (!socket || socket.readyState > 1)) { refresh(); connect(); } });
  connect();
  timer = setInterval(refresh, 15000);
})();
