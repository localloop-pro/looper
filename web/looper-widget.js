/* LOOPER Web Search Widget — embed on any page to add the "Hey Looper" search bar */

(() => {
  // API base is configurable (F3.3): window.LocalLoopConfig.looperApi
  // (e.g. "https://api.localloop.ai") — falls back to local dev.
  const configured =
    (window.LocalLoopConfig && window.LocalLoopConfig.looperApi) ||
    (window.LooperJarvisConfig && window.LooperJarvisConfig.apiBase) ||
    'http://localhost:8000';
  const API_BASE = configured.replace(/\/$/, '').replace(/\/api$/, '') + '/api';

  // Create widget container
  const widget = document.createElement('div');
  widget.id = 'looper-widget';
  widget.innerHTML = `
    <div class="looper-container">
      <button class="looper-toggle" id="looper-toggle" aria-label="Ask Looper">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>
        </svg>
      </button>
      <div class="looper-panel" id="looper-panel" style="display:none">
        <div class="looper-header">
          <span>🏠 Hey Looper!</span>
          <button class="looper-close" id="looper-close" aria-label="Close Looper">&times;</button>
        </div>
        <div class="looper-chat" id="looper-chat" role="log" aria-live="polite">
          <div class="looper-msg looper-bot">
            Hey! I'm Looper, your local connection guide. Ask me anything about businesses, services, or what's happening in the area. 🏠
          </div>
        </div>
        <div class="looper-input-row">
          <input type="text" class="looper-input" id="looper-input"
                 placeholder="e.g. good café near Bondi Beach..."
                 aria-label="Ask Looper">
          <button class="looper-send" id="looper-send" aria-label="Send">➤</button>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(widget);

  // Elements
  const toggle = document.getElementById('looper-toggle');
  const panel = document.getElementById('looper-panel');
  const close = document.getElementById('looper-close');
  const chat = document.getElementById('looper-chat');
  const input = document.getElementById('looper-input');
  const send = document.getElementById('looper-send');

  // Toggle panel
  // Move focus with the swap so keyboard users never land on a hidden button.
  toggle.onclick = () => { panel.style.display = 'block'; toggle.style.display = 'none'; input.focus(); };
  close.onclick = () => { panel.style.display = 'none'; toggle.style.display = 'flex'; toggle.focus(); };

  // Add message to chat
  function addMessage(text, isUser = false) {
    const div = document.createElement('div');
    div.className = `looper-msg ${isUser ? 'looper-user' : 'looper-bot'}`;
    div.textContent = text;
    chat.appendChild(div);
    chat.scrollTop = chat.scrollHeight;
  }

  let searching = false;
  const SEARCH_TIMEOUT_MS = 15000;
  // How long the browser's location question may stay unanswered before
  // Looper searches without a location.
  const LOCATION_WAIT_MS = 30000;

  // The browser's own timeout only starts once permission is given, so an
  // unanswered question needs this limit too. Resolves null for no location.
  function getLocation() {
    if (!navigator.geolocation) return Promise.resolve(null);
    return new Promise((resolve) => {
      const timer = setTimeout(() => resolve(null), LOCATION_WAIT_MS);
      const done = (coords) => { clearTimeout(timer); resolve(coords); };
      try {
        navigator.geolocation.getCurrentPosition(pos => done(pos.coords), () => done(null), { timeout: 5000 });
      } catch (e) { done(null); }
    });
  }

  // Send query to LOOPER API
  async function askLooper(query) {
    if (searching) return;
    searching = true;
    addMessage(query, true);
    input.value = '';
    input.disabled = true;
    send.disabled = true;

    // The search clock starts after this step, not while the question is open.
    const coords = await getLocation();
    const controller = new AbortController();
    let timer;
    // Race the entire search, including body parsing. Abort alone cannot
    // guarantee settlement for every host fetch implementation.
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => {
        reject(new Error('Search timed out'));
        controller.abort();
      }, SEARCH_TIMEOUT_MS);
    });

    try {
      const data = await Promise.race([deadline, (async () => {
        const params = new URLSearchParams({ q: query, limit: '5' });
        if (coords) {
          params.set('lat', coords.latitude);
          params.set('lng', coords.longitude);
        }
        const resp = await fetch(`${API_BASE}/search?${params}`, { signal: controller.signal });
        if (!resp.ok) throw new Error('Search unavailable');
        const payload = await resp.json();
        if (!payload || !Array.isArray(payload.results) ||
            (payload.message != null && typeof payload.message !== 'string') ||
            payload.results.some(r => !r || typeof r.name !== 'string' ||
              typeof r.category !== 'string' ||
              (r.avg_rating != null && (!Number.isFinite(r.avg_rating) || r.avg_rating < 0 || r.avg_rating > 5)))) {
          throw new Error('Invalid search response');
        }
        return payload;
      })()]);

      if (data.results && data.results.length > 0) {
        // Build response
        const message = document.createElement('div');
        message.className = 'looper-msg looper-bot';
        message.appendChild(document.createTextNode((data.message || '') + '\n\n'));
        data.results.forEach((r, i) => {
          const stars = r.avg_rating ? '⭐'.repeat(Math.round(r.avg_rating)) : 'No ratings yet';
          const dist = r.distance_km ? ` (${r.distance_km}km)` : '';
          // Plain text: addMessage uses textContent, so **bold** would show raw.
          let resultText = `${i+1}. ${r.name}${dist} — ${r.category}\n`;
          resultText += `   ${stars} · ${r.review_count} review${r.review_count !== 1 ? 's' : ''}\n`;
          if (r.top_review) resultText += `   ${r.top_review}\n`;
          message.appendChild(document.createTextNode(resultText));
          if (typeof r.card_url === 'string') {
            try {
              const url = new URL(r.card_url);
              if (url.protocol === 'http:' || url.protocol === 'https:') {
                const link = document.createElement('a');
                link.href = r.card_url;
                link.textContent = 'View card';
                message.appendChild(link);
              }
            } catch (_) { /* Invalid URLs have no link. */ }
          }
          message.appendChild(document.createTextNode('\n\n'));
        });
        chat.appendChild(message);
        chat.scrollTop = chat.scrollHeight;
      } else {
        addMessage(data.message || "I couldn't find anything matching that yet. Want to be the first to add it? 🌱");
      }
    } catch (err) {
      addMessage("Sorry, I'm having trouble connecting right now. Please try again!");
    } finally {
      clearTimeout(timer);
      searching = false;
      input.disabled = false;
      send.disabled = false;
      if (panel.style.display !== 'none') input.focus();
    }
  }

  // Send on click
  send.onclick = () => {
    const q = input.value.trim();
    if (q) askLooper(q);
  };

  // Send on Enter
  input.onkeydown = (e) => {
    if (e.key === 'Enter') {
      const q = input.value.trim();
      if (q) askLooper(q);
    }
  };
})();
