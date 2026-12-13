
  // Texts come from locales/<lang>.json (section "web"); main.py puts them here (US6).


  // Opened as the Telegram mini app: Telegram puts its signed initData in the
  // URL hash (#tgWebAppData=...). The server checks the signature and reuses the
  // MySDU/Moodle sign-ins the student already made in the bot.
  const telegramReady = (async () => {
    const initData = new URLSearchParams(window.location.hash.slice(1)).get('tgWebAppData');
    if (!initData) return;
    window.history.replaceState(null, '', window.location.pathname + window.location.search);
    try {
      await fetch('/api/me/telegram', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-SDU-Hub': '1' }, body: JSON.stringify({ init_data: initData }) });
    } catch { /* the site still works; the student can sign in by hand */ }
  })();
  // An event for the Telegram app around the mini app (core.telegram.org/api/web-events).
  // In an ordinary browser there is nobody to tell.
  function telegramEvent(name, data = '') {
    try {
      if (window.TelegramWebviewProxy) window.TelegramWebviewProxy.postEvent(name, JSON.stringify(data));
      else if (window.parent !== window) window.parent.postMessage(JSON.stringify({ eventType: name, eventData: data }), 'https://web.telegram.org');
    } catch { /* an old Telegram version */ }
  }
  const history = [];
  let busy = false;
  let chatEpoch = 0;
  let signInQuestion = null;
  let oauthNotice = null;
  let guideLoaded = false;
  let lang = pickInitialLang();

  const $ = (id) => document.getElementById(id);
  const thread = $("thread"), messages = $("messages"), input = $("input"), sendBtn = $("send");
  // A text in the chosen language, else English, else nothing (the page then
  // keeps the English wording written in the HTML).
  const t = (key) => (I18N[lang] || {})[key] ?? (I18N.en || {})[key] ?? "";

  function pickInitialLang() {
    try {
      const saved = localStorage.getItem("lang");
      if (saved && I18N[saved]) return saved;
    } catch { /* storage may be unavailable */ }
    const nav = (navigator.language || "en").slice(0, 2).toLowerCase();
    return I18N[nav] ? nav : "en";
  }

  function applyLang() {
    document.documentElement.lang = lang;
    document.title = t("title") || document.title;
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const value = t(el.dataset.i18n);
      if (value) el.textContent = value;
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      const value = t(el.dataset.i18nPlaceholder);
      if (value) el.placeholder = value;
    });
    document.querySelectorAll("[data-i18n-label]").forEach((el) => {
      const value = t(el.dataset.i18nLabel);
      if (value) el.setAttribute("aria-label", value);
    });
    input.placeholder = t("placeholder");
    input.setAttribute("aria-label", t("inputLabel"));
    document.querySelectorAll(".lang").forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.lang === lang)));

    const chips = $("chips");
    chips.textContent = "";
    (t("chips") || []).forEach((text) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.textContent = text;
      b.addEventListener("click", () => send(text));
      chips.appendChild(b);
    });

    renderEvents();
    if (eventFeed && eventLang !== lang) loadEvents();
    renderWeek();
    if ($("panel-events").classList.contains("active")) loadNews(); else if (newsFeed) renderNews();
    if ($('account-dialog').open) renderAccountDialog();
    guideLoaded = false;
    if ($("panel-guide").classList.contains("active")) loadGuide();
    if (window.SDUMap) window.SDUMap.relabel();
  }

  document.querySelectorAll(".lang").forEach((b) =>
    b.addEventListener("click", () => {
      lang = b.dataset.lang;
      try { localStorage.setItem("lang", lang); } catch { /* ignore */ }
      applyLang();
    }));

  /* --- text rendering (DOM only, no innerHTML) --- */
  // **bold**, [text](https://link) and Markdown escapes such as "Add \- Drop".
  function renderInline(parent, raw) {
    const text = raw.replace(/\\([\\`*_{}\[\]()#+\-.!|>~])/g, "$1");
    const pattern = /\[([^\[\]\n]+)\]\((https?:\/\/[^\s()]+)\)|\*\*(.+?)\*\*/g;
    let last = 0, m;
    while ((m = pattern.exec(text))) {
      if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
      if (m[1] !== undefined) {
        const a = document.createElement("a");
        a.href = m[2];
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        renderInline(a, m[1]);
        parent.appendChild(a);
      } else {
        const s = document.createElement("strong");
        renderInline(s, m[3]);
        parent.appendChild(s);
      }
      last = pattern.lastIndex;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }
  function renderRich(parent, text) {
    parent.textContent = "";
    renderInline(parent, text.replace(/^(\s*)[*-]\s+/gm, "$1• "));
  }

  /* --- chat --- */
  function addMessage(role, text) {
    const el = document.createElement("div");
    el.className = "msg " + role;
    renderRich(el, text);
    thread.appendChild(el);
    messages.scrollTop = messages.scrollHeight;
    return el;
  }

  async function send(raw) {
    const text = raw.trim();
    if (!text || busy) return;
    const epoch = chatEpoch;
    busy = true;
    sendBtn.disabled = true;
    $("empty").hidden = true;

    addMessage("user", text);
    const pending = addMessage("bot", t("pending"));
    pending.classList.add("pending");
    input.value = "";
    input.style.height = "auto";

    try {
      await telegramReady;
      const res = await fetch("/api/me/chat", {
        credentials: "same-origin",
        method: "POST",
        headers: { "Content-Type": "application/json", "X-SDU-Hub": "1" },
        body: JSON.stringify({ message: text, history: history.slice(-10), lang }),
      });
      // A proxy error page (HTML, e.g. a timeout) must not show as a JSON parse error.
      const data = await res.json().catch(() => ({}));
      if (epoch !== chatEpoch) return;
      if (!res.ok) throw new Error(typeof data.detail === "string" && data.detail !== "invalid_input" ? data.detail : t("unknownError"));
      if (typeof data.reply !== "string") throw new Error(t("unknownError"));
      pending.classList.remove("pending");
      renderRich(pending, data.reply);
      if (['mysdu', 'moodle'].includes(data.sign_in)) {
        const signIn = el('button', 'text-button', t('accountSignIn') + ' · ' + (data.sign_in === 'mysdu' ? 'MySDU' : 'Moodle'));
        signIn.type = 'button';
        signIn.addEventListener('click', () => { signInQuestion = text; openAccount(data.sign_in); });
        pending.append(signIn);
      }
      history.push({ role: "user", text }, { role: "assistant", text: data.reply });
    } catch (err) {
      if (epoch !== chatEpoch) return;
      pending.classList.remove("pending");
      pending.classList.add("error");
      renderRich(pending, err instanceof TypeError ? t("offline") : err.message);
    } finally {
      busy = false;
      sendBtn.disabled = false;
      messages.scrollTop = messages.scrollHeight;
      input.focus();
    }
  }

  $("form").addEventListener("submit", (e) => { e.preventDefault(); send(input.value); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(input.value); }
  });
  input.addEventListener("input", () => {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 140) + "px";
  });

  /* --- tabs --- */
  const VIEWS = ["home", "chat", "events", "map", "schedule", "guide"];
  function showTab(name) {
    if (!VIEWS.includes(name)) name = "home";
    VIEWS.forEach((n) => {
      $("panel-" + n).classList.toggle("active", n === name);
      $("tab-" + n).setAttribute("aria-selected", String(n === name));
    });
    document.querySelectorAll(".tabbar [data-view]").forEach((b) => {
      if (b.dataset.view === name) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
    document.body.dataset.view = name;
    // Telegram closes a mini app that is swiped down. On the map the same move drags the plan,
    // so there the swipe is off and the app is full height; its header still closes it.
    if (name === "map") telegramEvent("web_app_expand");
    telegramEvent("web_app_setup_swipe_behavior", { allow_vertical_swipe: name !== "map" });
    if (name === "guide" && !guideLoaded) loadGuide();
    if (name === "map") openMap();
    window.scrollTo({ top: 0, behavior: "instant" });
    if (name === "events" && !eventFeed) loadEvents();
    if (name === "events" && newsLang !== lang) loadNews();
    if (name === "schedule") loadWeek();
  }
  document.querySelectorAll("[data-view]").forEach(button => button.addEventListener("click", () => showTab(button.dataset.view)));

  /* --- registration guide (US2) --- */
  const cells = (line) => line.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
  const isTableRule = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes("|");

  function renderGuide(container, text) {
    container.textContent = "";
    let list = null, listType = null;
    const closeList = () => { list = null; listType = null; };
    const addItem = (type, content) => {
      if (listType !== type) {
        list = document.createElement(type);
        listType = type;
        container.appendChild(list);
      }
      const li = document.createElement("li");
      renderInline(li, content);
      list.appendChild(li);
    };
    const lines = text.split("\n");
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line || line.startsWith("<!--")) { closeList(); continue; }
      let m;
      if (line.startsWith("|") && isTableRule(lines[i + 1] || "")) {
        closeList();
        const table = document.createElement("table");
        const head = table.createTHead().insertRow();
        cells(line).forEach((c) => { const th = document.createElement("th"); renderInline(th, c); head.appendChild(th); });
        const body = table.createTBody();
        for (i += 2; i < lines.length && lines[i].trim().startsWith("|"); i++) {
          const row = body.insertRow();
          cells(lines[i]).forEach((c) => renderInline(row.insertCell(), c));
        }
        i--;  // the for-loop moves on to the first line after the table
        container.appendChild(table);
      } else if ((m = line.match(/^(#{1,3})\s+(.*)/))) {
        closeList();
        const h = document.createElement(m[1].length === 1 ? "h2" : "h3");
        renderInline(h, m[2]);
        container.appendChild(h);
      } else if ((m = line.match(/^\d+\.\s+(.*)/))) {
        addItem("ol", m[1]);
      } else if ((m = line.match(/^[-*]\s+(.*)/))) {
        addItem("ul", m[1]);
      } else {
        closeList();
        const p = document.createElement("p");
        renderInline(p, line);
        container.appendChild(p);
      }
    }
  }
  // "Not published" is final; a temporary failure gets a Retry button.
  function guideMessage(body, text, retry) {
    body.textContent = "";
    const p = document.createElement("p");
    p.textContent = text;
    body.appendChild(p);
    if (retry) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "send";
      b.textContent = t("retry");
      b.addEventListener("click", loadGuide);
      body.appendChild(b);
    }
  }
  async function loadGuide() {
    const body = $("guide-body");
    body.textContent = t("guideLoading");
    const requestedLang = lang;
    try {
      const res = await fetch("/api/guide?lang=" + requestedLang);
      if (requestedLang !== lang) return; // language changed while loading
      if (res.status === 404) {
        const data = await res.json().catch(() => ({}));
        guideMessage(body, data.detail || t("guideError"), false);
        return;
      }
      if (!res.ok) throw new Error();
      renderGuide(body, await res.text());
      guideLoaded = true;
    } catch {
      if (requestedLang === lang) guideMessage(body, t("guideError"), true);
    }
  }



  let eventFeed = null, eventsError = false, eventsBusy = false, showPast = false;
  // SDU Life publishes each event in one language: the server translates it into
  // the site's language (event_translation.py). eventLang: the feed's language.
  let eventLang = null, openedEvent = null;
  const eventDetails = new Map();  // "<id>:<lang>" -> {event, note}
  let telegramURL = 'https://t.me/sdu_hub_bot';
  let weekData = null, weekBusy = false, weekError = false, weekSequence = 0, requestedWeek = null;
  let activeAccount = null, authPhase = 'credentials', authBusy = false, rememberAvailable = false;
  const days = ['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su'];
  const dayKeys = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const campusDay = (value) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Almaty', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(value));
  const eventDate = (event) => {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Asia/Almaty', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
    }).formatToParts(new Date(event.date)).map(part => [part.type, part.value]));
    return `${parts.day}.${parts.month}.${parts.year}` + (event.has_time ? ` · ${parts.hour}:${parts.minute}` : '');
  };

  function botLink(start) {
    const url = new URL(telegramURL);
    if (start) url.searchParams.set('start', start);
    return url.href;
  }
  function updateBotLinks() {
    document.querySelectorAll('[data-bot-link]').forEach(a => { a.href = botLink(a.dataset.botStart); });
  }
  fetch('/api/config').then(r => r.ok ? r.json() : Promise.reject()).then(data => {
    const url = new URL(data.telegram_url);
    if (url.protocol === 'https:' && url.hostname === 't.me') telegramURL = url.href;
    rememberAvailable = data.remember_me === true;
    updateBotLinks();
    renderWeek();
  }).catch(() => {});

  function eventCard(event) {
    const card = el('article', 'event-card');
    const art = el('div', 'event-art');
    if (event.image && /^https:\/\/(life\.sdu\.edu\.kz|s3\.twcstorage\.ru)\//.test(event.image)) {
      const img = document.createElement('img');
      img.src = event.image; img.alt = event.title; img.loading = 'lazy';
      img.addEventListener('error', () => { img.remove(); art.append(el('span', 'event-fallback', 'SDU')); }, { once: true });
      art.append(img);
    } else art.append(el('span', 'event-fallback', 'SDU'));
    const content = el('div', 'event-content');
    content.append(el('p', 'event-date', eventDate(event)), el('h3', '', event.title), el('p', 'organizer', event.organizer));
    const button = el('button', 'text-button', t('eventDetails')); button.type = 'button';
    button.addEventListener('click', () => openEvent(event));
    content.append(button); card.append(art, content);
    return card;
  }
  function eventMessage(container, message, retry = false) {
    const box = el('div', 'empty-state'); box.append(el('p', '', message));
    if (retry) {
      const button = el('button', 'text-button', t('retry')); button.style.marginTop = '16px';
      button.addEventListener('click', loadEvents); box.append(button);
    }
    container.append(box);
  }
  function renderEvents() {
    $('events-upcoming').setAttribute('aria-pressed', String(!showPast));
    $('events-all').setAttribute('aria-pressed', String(showPast));
    $('refresh-events').disabled = eventsBusy;
    $('events-status').textContent = eventFeed?.stale ? t('eventStale') : '';
    const today = campusDay(Date.now());
    ['home-events', 'all-events'].forEach(id => {
      const container = $(id); container.replaceChildren();
      if (!eventFeed) { eventMessage(container, t(eventsError ? 'eventsError' : 'loadingEvents'), eventsError); return; }
      const upcoming = eventFeed.events.filter(e => campusDay(e.date) >= today);
      const rows = id === 'home-events' ? upcoming.slice(0, 3) : showPast ? [...eventFeed.events].reverse() : upcoming;
      if (!rows.length) { eventMessage(container, t('eventsEmpty')); return; }
      rows.forEach(event => container.append(eventCard(event)));
    });
  }
  async function loadEvents() {
    if (eventsBusy) return;
    const requested = lang;
    eventsBusy = true; eventsError = false; renderEvents();
    try {
      const res = await fetch('/api/events?lang=' + encodeURIComponent(requested));
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (!Array.isArray(data.events)) throw new Error();
      eventFeed = data; eventLang = requested;
    } catch { eventsError = true; if (eventFeed) eventFeed.stale = true; }
    finally {
      eventsBusy = false; renderEvents();
      if (eventFeed && !eventsError && eventLang !== lang) loadEvents();  // the language changed meanwhile
    }
  }
  // note: null while the description loads, '' for none, or a locale key.
  function renderEventDetail(event, note) {
    const container = $('event-detail'); container.replaceChildren();
    const content = el('div', 'dialog-content');
    content.append(el('p', 'event-date', eventDate(event)), el('h2', '', event.title), el('p', 'organizer', event.organizer + ' · ' + (event.venue || t('eventVenue'))));
    if (note === null) content.append(el('p', 'muted', t('eventLoading')));
    else {
      const description = el('p'); renderRich(description, event.description || ''); content.append(description);
      if (note) content.append(el('p', 'caption', t(note)));
    }
    const link = el('a', 'button', t('eventDetails'));
    if (/^https:\/\/life\.sdu\.edu\.kz\/en\/events\/\d+$/.test(event.url)) link.href = event.url;
    else link.href = 'https://life.sdu.edu.kz/en';
    link.target = '_blank'; link.rel = 'noopener noreferrer'; content.append(link);
    container.append(content);
  }
  async function openEvent(event) {
    const key = event.id + ':' + lang;
    const showing = () => openedEvent === key && $('event-dialog').open;
    openedEvent = key;
    const known = eventDetails.get(key);
    renderEventDetail(known ? known.event : event, known ? known.note : null);
    $('close-event').setAttribute('aria-label', t('dismiss'));
    if (!$('event-dialog').open) $('event-dialog').showModal();
    if (known) return;
    try {
      const res = await fetch('/api/events/' + encodeURIComponent(event.id) + '?lang=' + encodeURIComponent(lang));
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (!data.event || typeof data.event.description !== 'string') throw new Error();
      const note = { translated: 'eventTranslated', failed: 'eventUntranslated' }[data.translation] || '';
      if (data.translation !== 'failed') eventDetails.set(key, { event: data.event, note });  // a failure is tried again
      if (showing()) renderEventDetail(data.event, note);
    } catch {
      if (showing()) renderEventDetail(event, '');
    }
  }
  $('close-event').addEventListener('click', () => $('event-dialog').close());
  $('event-dialog').addEventListener('click', event => { if (event.target === $('event-dialog')) $('event-dialog').close(); });
  $('events-upcoming').addEventListener('click', () => { showPast = false; renderEvents(); });
  $('events-all').addEventListener('click', () => { showPast = true; renderEvents(); });
  $('refresh-events').addEventListener('click', loadEvents);

  /* --- announcements: sdu.edu.kz + Telegram channels, by topic --- */
  let newsFeed = null, newsLang = null, newsBusy = false, newsError = false, newsTopic = 'all', newsSource = 'all';
  const NEWS_TOPICS = ['all', 'academic', 'events', 'admission', 'scholarships', 'career', 'international', 'research', 'sports', 'general'];
  const safeNewsURL = (url) => /^https:\/\/(sdu\.edu\.kz|t\.me)\/[^\s"<>]*$/.test(url || '');
  function renderNews() {
    const topics = t('newsTopics') || {}, sources = t('newsSources') || {};
    const topicBox = $('news-topics'); topicBox.replaceChildren();
    NEWS_TOPICS.forEach(name => {
      const b = el('button', 'chip', topics[name] || name); b.type = 'button';
      b.setAttribute('aria-pressed', String(newsTopic === name));
      b.addEventListener('click', () => { newsTopic = name; renderNews(); });
      topicBox.append(b);
    });
    const sourceBox = $('news-sources'); sourceBox.replaceChildren();
    ['all', 'website', 'telegram'].forEach(name => {
      const b = el('button', '', sources[name] || name); b.type = 'button';
      b.setAttribute('aria-pressed', String(newsSource === name));
      b.addEventListener('click', () => { newsSource = name; renderNews(); });
      sourceBox.append(b);
    });
    const notes = [];
    if (newsFeed?.stale) notes.push(t('newsStale'));
    $('news-status').textContent = notes.join(' ');
    const list = $('news-list'); list.replaceChildren();
    if (!newsFeed) {
      const box = el('div', 'empty-state'); box.append(el('p', '', t(newsError ? 'newsError' : 'newsLoading')));
      if (newsError) { const retry = el('button', 'text-button', t('retry')); retry.style.marginTop = '16px'; retry.addEventListener('click', loadNews); box.append(retry); }
      list.append(box); return;
    }
    const rows = newsFeed.items.filter(item => (newsTopic === 'all' || item.topics.includes(newsTopic)) && (newsSource === 'all' || item.source === newsSource));
    if (!rows.length) { const box = el('div', 'empty-state'); box.append(el('p', '', t('newsEmpty'))); list.append(box); return; }
    rows.slice(0, 20).forEach(item => {
      const card = el('article', 'news-card');
      const when = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Almaty', day: '2-digit', month: '2-digit', year: 'numeric' }).format(new Date(item.published));
      card.append(el('p', 'news-meta', `${({ website: '🌐', telegram: '✈️' })[item.source] || '📰'} ${sources[item.source] ? sources[item.source].replace(/^\S+\s/, '') : item.source} · ${when}`));
      card.append(el('h3', '', item.title));
      if (item.summary) card.append(el('p', '', item.summary.length > 220 ? item.summary.slice(0, 219) + '…' : item.summary));
      const tags = el('div', 'news-tags'); item.topics.forEach(name => tags.append(el('span', '', topics[name] || name))); card.append(tags);
      if (safeNewsURL(item.url)) { const a = el('a', 'text-button', t('newsOpen') + ' →'); a.href = item.url; a.target = '_blank'; a.rel = 'noopener noreferrer'; card.append(a); }
      list.append(card);
    });
  }
  async function loadNews() {
    if (newsBusy) return;
    newsBusy = true; newsError = false;
    const requested = lang;
    if (newsLang !== requested) newsFeed = null;
    renderNews();
    try {
      const res = await fetch('/api/announcements?lang=' + encodeURIComponent(requested));
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (!Array.isArray(data.items)) throw new Error();
      if (requested === lang) { newsFeed = data; newsLang = requested; }
    } catch { newsError = true; }
    finally { newsBusy = false; renderNews(); if (newsLang !== lang && !newsError) loadNews(); }
  }

  function formatDate(value) {
    const [year, month, day] = value.split('-');
    return `${day}.${month}.${year}`;
  }
  function accountMessage(status) {
    return t(({ ready: 'accountConnected', disconnected: 'accountDisconnected', expired: 'accountExpired', unavailable: 'accountUnavailable', code_required: 'portalCodeRequired', permission_required: 'portalPermissionRequired', not_configured: 'oauthStorageRequired' })[status] || 'accountDisconnected');
  }
  let taskFilter = 'all';
  function monthEntries() {
    const lessons = taskFilter === 'completed' ? [] : weekData?.mysdu?.items || [];
    const deadlines = (weekData?.moodle?.items || []).filter(item => taskFilter === 'all' || (taskFilter === 'completed' ? item.completed === true : item.completed !== true));
    return [...lessons, ...deadlines].map(item => ({ ...item, date: item.source === 'moodle' ? item.due.slice(0, 10) : item.date,
      sort: item.source === 'moodle' ? item.due.slice(11, 16) : item.start }));
  }
  let openDay = null;
  function openCalendarDay(dateKey) {
    openDay = dateKey;
    const detail = $('calendar-detail'); detail.replaceChildren();
    const day = new Date(dateKey + 'T12:00:00Z');
    // Russian needs the genitive ("3 декабря"); not every browser has Kazakh dates, so KZ and EN keep the month names.
    const title = el('h3', '', lang === 'ru'
      ? new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC', day: 'numeric', month: 'long', year: 'numeric' }).format(day)
      : day.getUTCDate() + ' ' + t('calendarMonths')[day.getUTCMonth()] + ' ' + day.getUTCFullYear());
    title.id = 'calendar-detail-title'; detail.append(title);
    const entries = monthEntries().filter(item => item.date === dateKey).sort((a, b) => a.sort.localeCompare(b.sort));
    if (!entries.length) detail.append(el('p', 'caption', t(['mysdu', 'moodle'].some(source => weekData?.[source]?.status === 'unavailable') ? 'weekSourceError' : 'calendarDayEmpty')));
    const list = el('div', 'day-list'); detail.append(list);
    entries.forEach(item => {
      const moodleItem = item.source === 'moodle';
      const row = el('article', 'day-entry' + (moodleItem ? ' deadline' : '') + (item.completed === true ? ' done' : ''));
      const time = el('div', 'day-time'); time.append(el('strong', '', item.sort));
      if (!moodleItem && item.end) time.append(el('span', '', item.end));
      const info = el('div', 'day-info'); info.append(el('strong', '', item.title || item.course));
      const meta = moodleItem
        ? ['Moodle', item.title !== item.course ? item.course : '', (item.completed === true ? '✓ ' : '') + t(item.completed === true ? 'taskCompleted' : item.completed === false ? 'taskPending' : 'taskUnknown')]
        : [item.title !== item.course ? item.course : '', item.section, '📍 ' + (item.room || t('eventVenue'))];
      info.append(el('span', 'day-meta', meta.filter(Boolean).join(' · ')));
      if (moodleItem && /^https:\/\/moodle\.sdu\.edu\.kz\//.test(item.url || '')) {
        const link = el('a', 'day-link', t('calendarOpenMoodle'));
        link.href = item.url; link.target = '_blank'; link.rel = 'noopener noreferrer'; info.append(link);
      }
      const room = !moodleItem && campusRoom(item.room);
      if (room) {
        const where = el('button', 'day-link', '📍 ' + t('mapShowRoom') + ' · ' + room);
        where.type = 'button';
        where.addEventListener('click', () => { $('day-dialog').close(); mapRequest = room; showTab('map'); });
        info.append(where);
      }
      row.append(time, info); list.append(row);
    });
    $('close-day').setAttribute('aria-label', t('dismiss'));
    if (!$('day-dialog').open) { $('day-dialog').showModal(); $('day-dialog').scrollTop = 0; }
  }
  $('close-day').addEventListener('click', () => $('day-dialog').close());
  $('day-dialog').addEventListener('click', event => { if (event.target === $('day-dialog')) $('day-dialog').close(); });
  $('day-dialog').addEventListener('close', () => { openDay = null; });
  function renderWeek() {
    const connections = $('week-accounts'); connections.replaceChildren();
    ['mysdu', 'moodle'].forEach(account => {
      const source = weekData?.[account] || {};
      const status = source.status || 'disconnected';
      // "Remember me": MySDU e-mailed a code while signing in again; only the code is asked.
      const codeOnly = account === 'mysdu' && status === 'code_required' && source.remembered === true;
      const card = el('div', 'connection-card');
      const notes = [codeOnly ? t('portalCodeRemembered') : accountMessage(status)];
      if (source.demo === true) notes.push(t('accountDemo'));
      else if (status === 'ready' && source.remembered === true) notes.push(t('accountRemembered'));
      const info = el('div'); info.append(el('strong', '', account === 'mysdu' ? 'MySDU' : 'Moodle'), el('p', 'caption', notes.join(' · ')));
      const connected = status === 'ready' || status === 'unavailable';
      const action = el('button', 'text-button', t(codeOnly ? 'accountEnterCode' : connected ? 'accountDisconnect' : 'accountConnect'));
      action.type = 'button'; action.disabled = weekBusy;
      action.addEventListener('click', () => codeOnly ? openAccount(account, 'code') : connected ? disconnectAccount(account) : openAccount(account));
      card.append(info, action); connections.append(card);
    });
    // No account yet: one tap tries everything with the test account's sample data.
    const anyConnected = ['mysdu', 'moodle'].some(account => ['ready', 'unavailable', 'code_required'].includes(weekData?.[account]?.status));
    if (weekData && !anyConnected) {
      const demo = el('div', 'connection-card demo-card');
      const text = el('div'); text.append(el('strong', '', t('demoTitle')), el('p', 'caption', t('demoText')));
      const button = el('button', 'button small', t('demoButton'));
      button.type = 'button'; button.disabled = weekBusy;
      button.addEventListener('click', useDemo);
      demo.append(text, button); connections.append(demo);
    }
    const firstKey = weekData?.month_start || requestedWeek || campusDay(Date.now()).slice(0, 7) + '-01';
    const first = new Date(firstKey + 'T12:00:00Z');
    $('week-range').textContent = t('calendarMonths')[first.getUTCMonth()] + ' ' + first.getUTCFullYear();
    const errors = ['mysdu', 'moodle'].filter(account => ['unavailable', 'code_required', 'permission_required', 'not_configured'].includes(weekData?.[account]?.status)).map(account => weekData[account].status === 'not_configured' ? t('oauthStorageRequired') : weekData[account].status === 'code_required' ? t(weekData[account].remembered ? 'portalCodeRemembered' : 'portalCodeRequired') : weekData[account].status === 'permission_required' ? t('portalPermissionRequired') : t('sourceUnavailable').replace('{source}', account === 'mysdu' ? 'MySDU' : 'Moodle'));
    if (oauthNotice) errors.push(oauthNotice);
    if (weekData?.mysdu?.saved_at && weekData.mysdu.items?.length) errors.push(t('calendarSavedCopy').replace('{date}', new Intl.DateTimeFormat('ru-RU', { timeZone: 'Asia/Almaty', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }).format(new Date(weekData.mysdu.saved_at))));
    $('week-status').textContent = weekBusy ? t('weekLoading') : weekError ? t('weekLoadError') : errors.join(' ');
    $('week-status').classList.toggle('source-error', errors.length > 0 || weekError);
    ['previous-week', 'current-week', 'next-week', 'refresh-week'].forEach(id => { $(id).disabled = weekBusy; });
    const grid = $('my-week'); grid.replaceChildren();
    const heading = el('div', 'calendar-weekdays');
    t('calendarWeekdays').forEach(day => heading.append(el('span', '', day)));
    grid.append(heading);
    const cells = el('div', 'calendar-cells'); grid.append(cells);
    const offset = (first.getUTCDay() + 6) % 7;
    for (let i = 0; i < offset; i++) cells.append(el('div', 'calendar-day outside'));
    const count = new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 0)).getUTCDate();
    const entries = monthEntries();
    for (let day = 1; day <= count; day++) {
      const dateKey = firstKey.slice(0, 7) + '-' + String(day).padStart(2, '0');
      const items = entries.filter(item => item.date === dateKey).sort((a, b) => a.sort.localeCompare(b.sort));
      const cell = el('button', 'calendar-day' + (dateKey === weekData?.today ? ' today' : ''));
      cell.type = 'button'; cell.setAttribute('aria-label', formatDate(dateKey) + ' · ' + items.length + ' ' + t('calendarEntries'));
      cell.append(el('span', 'calendar-number', String(day)));
      items.slice(0, 3).forEach(item => cell.append(el('span', 'calendar-item ' + (item.source === 'moodle' ? 'deadline' : 'class') + (item.completed === true ? ' done' : ''),
        (item.completed === true ? '✓ ' : '') + item.sort + ' ' + (item.title || item.course))));
      if (items.length) cell.append(el('span', 'calendar-count', String(items.length)));
      if (items.length > 3) cell.append(el('span', 'calendar-more', '+' + (items.length - 3)));
      cell.addEventListener('click', () => openCalendarDay(dateKey)); cells.append(cell);
    }
    while (cells.children.length % 7) cells.append(el('div', 'calendar-day outside'));
    if (openDay && $('day-dialog').open) openCalendarDay(openDay);
    document.querySelectorAll('[data-task-filter]').forEach(button => { button.setAttribute('aria-pressed', String(button.dataset.taskFilter === taskFilter)); });
  }
  async function loadWeek() {
    const sequence = ++weekSequence;
    weekBusy = true; weekError = false; renderWeek();
    try {
      await telegramReady;
      const response = await fetch('/api/me/month' + (requestedWeek ? '?month=' + encodeURIComponent(requestedWeek) : ''), { cache: 'no-store', credentials: 'same-origin' });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (sequence !== weekSequence) return;
      weekData = data;
    } catch { if (sequence === weekSequence) { weekError = true; weekData = null; } }
    finally { if (sequence === weekSequence) { weekBusy = false; renderWeek(); } }
  }
  function moveWeek(direction) {
    const first = weekData?.month_start || requestedWeek || campusDay(Date.now()).slice(0, 7) + '-01';
    const date = new Date(first + 'T12:00:00Z'); date.setUTCMonth(date.getUTCMonth() + direction);
    requestedWeek = date.toISOString().slice(0, 10); loadWeek();
  }
  document.querySelectorAll('[data-task-filter]').forEach(button => button.addEventListener('click', () => { taskFilter = button.dataset.taskFilter; renderWeek(); }));
  $('previous-week').addEventListener('click', () => moveWeek(-1));
  $('next-week').addEventListener('click', () => moveWeek(1));
  $('current-week').addEventListener('click', () => { requestedWeek = null; loadWeek(); });
  $('refresh-week').addEventListener('click', loadWeek);

  function renderAccountDialog() {
    $('account-brand').textContent = activeAccount === 'mysdu' ? 'MySDU' : 'Moodle';
    $('account-dialog-title').textContent = t(authPhase === 'code' ? 'accountVerifyTitle' : 'accountSignIn');
    $('account-description').textContent = t(authPhase === 'code' ? 'accountCodeHint' : activeAccount === 'mysdu' ? 'accountPortalHint' : 'accountMoodleHint');
    $('account-username-label').textContent = t(activeAccount === 'mysdu' ? 'accountStudentId' : 'accountUsername');
    $('credentials-fields').hidden = authPhase === 'code'; $('code-fields').hidden = authPhase !== 'code';
    $('remember-row').hidden = $('remember-hint').hidden = $('account-remember').disabled = !rememberAvailable;
    $('account-privacy').dataset.i18n = rememberAvailable ? 'accountPrivacyRemember' : 'accountPrivacy';
    $('account-privacy').textContent = t($('account-privacy').dataset.i18n);
    $('account-username').required = authPhase !== 'code'; $('account-password').required = authPhase !== 'code'; $('account-code').required = authPhase === 'code';
    $('account-submit').textContent = t(authBusy ? 'accountSigningIn' : authPhase === 'code' ? 'accountVerify' : 'accountSignIn');
    $('account-submit').disabled = authBusy;
    $('close-account').setAttribute('aria-label', t('dismiss'));
  }
  async function openAccount(account, phase = 'credentials') {
    // MySDU connects directly at my.sdu.edu.kz (student number, password, e-mail code),
    // the same sign-in as the Telegram bot; no third-party provider is involved.
    activeAccount = account; authPhase = phase; $('account-form').reset(); $('account-error').textContent = '';
    renderAccountDialog(); $('account-dialog').showModal(); $(phase === 'code' ? 'account-code' : 'account-username').focus();
  }
  $('close-account').addEventListener('click', () => $('account-dialog').close());
  $('account-dialog').addEventListener('close', () => { $('account-form').reset(); $('account-error').textContent = ''; });
  $('account-form').addEventListener('submit', async event => {
    event.preventDefault(); if (authBusy) return;
    authBusy = true; $('account-error').textContent = ''; renderAccountDialog();
    const code = authPhase === 'code';
    const payload = code ? { code: $('account-code').value.trim() } : { username: $('account-username').value.trim(), password: $('account-password').value, remember: rememberAvailable && $('account-remember').checked };
    // Remove secrets from the visible form immediately; they are sent only to the same-origin account endpoint.
    $('account-password').value = ''; $('account-code').value = '';
    try {
      const response = await fetch('/api/me/' + activeAccount + (code ? '/code' : '/login'), {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-SDU-Hub': '1' }, body: JSON.stringify(payload)
      });
      // A proxy error page (HTML) is "unavailable", not a JSON parse error for the student.
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        if (data.detail === 'account_locked') {
          const minutes = Math.max(1, Math.ceil(Number(response.headers.get('Retry-After') || 900) / 60));
          throw new Error(t('accountLocked').replace('{minutes}', minutes));
        }
        const key = ({ bad_credentials: 'accountBadCredentials', bad_code: 'accountBadCode', session_expired: 'accountExpired', invalid_student_id: 'accountInvalidId', accounts_not_configured: 'accountNotConfigured' })[data.detail] || 'accountUnavailable';
        throw new Error(t(key));
      }
      if (data.status === 'code_required') { authPhase = 'code'; renderAccountDialog(); $('account-code').focus(); }
      else { $('account-dialog').close(); await loadWeek(); clearChat(); const question = signInQuestion; signInQuestion = null; if (question) send(question); }
    } catch (error) { $('account-error').textContent = error instanceof TypeError ? t('weekLoadError') : error.message; }
    finally { payload.password = ''; payload.code = ''; authBusy = false; renderAccountDialog(); }
  });
  async function useDemo() {
    try {
      const response = await fetch('/api/me/demo', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-SDU-Hub': '1' }, body: '{}' });
      if (!response.ok) throw new Error();
      clearChat(); await loadWeek();
    } catch { $('week-status').textContent = t('demoError'); }
  }
  async function disconnectAccount(account) {
    try {
      const response = await fetch('/api/me/disconnect', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-SDU-Hub': '1' }, body: JSON.stringify({ account }) });
      if (!response.ok) throw new Error();
      signInQuestion = null; clearChat();
      await loadWeek();
    } catch { $('week-status').textContent = t('weekLoadError'); }
  }
  function clearChat() { chatEpoch++; history.length = 0; thread.replaceChildren(); $('empty').hidden = false; }
  $('new-chat').addEventListener('click', () => { if (!busy) { signInQuestion = null; clearChat(); input.focus(); } });
  $('navigation').addEventListener('keydown', event => {
    const tabs = [...document.querySelectorAll('#navigation .tab')];
    const index = tabs.indexOf(document.activeElement);
    if (index < 0 || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
    tabs[next].focus(); showTab(tabs[next].dataset.view);
  });
  /* --- theme: light by default, dark when chosen (saved on this device) --- */
  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]').setAttribute('content', theme === 'light' ? '#f3f3f3' : '#14143a');
  }
  applyTheme(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
  $('theme-toggle').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    applyTheme(next);
    try { localStorage.setItem('theme', next); } catch { /* storage may be unavailable */ }
  });

  /* --- help: a message to the SDU Hub administrator (help_desk.py) --- */
  let helpBusy = false;
  function openHelp() {
    $('help-status').textContent = ''; $('help-status').classList.remove('is-ok');
    $('close-help').setAttribute('aria-label', t('dismiss'));
    $('help-dialog').showModal(); $('help-message').focus();
  }
  document.querySelectorAll('#help-open, [data-help]').forEach(button => button.addEventListener('click', openHelp));
  $('close-help').addEventListener('click', () => $('help-dialog').close());
  $('help-dialog').addEventListener('click', event => { if (event.target === $('help-dialog')) $('help-dialog').close(); });
  $('help-form').addEventListener('submit', async event => {
    event.preventDefault(); if (helpBusy) return;
    const message = $('help-message').value.trim();
    const status = $('help-status'); status.classList.remove('is-ok');
    if (message.length < 5) { status.textContent = t('helpTooShort'); return; }
    helpBusy = true; $('help-submit').disabled = true; $('help-submit').textContent = t('helpSending'); status.textContent = '';
    try {
      await telegramReady;
      const response = await fetch('/api/me/help', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-SDU-Hub': '1' },
        body: JSON.stringify({ message, contact: $('help-contact').value.trim(), lang, page: document.body.dataset.view || 'home' }) });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(t(({ too_many: 'helpTooMany', help_not_configured: 'helpNotConfigured' })[data.detail] || 'helpError'));
      status.textContent = t(data.answer_in_telegram ? 'helpSentTelegram' : 'helpSent').replace('{ticket}', String(data.ticket || ''));
      status.classList.add('is-ok');
      $('help-message').value = ''; $('help-contact').value = '';
    } catch (error) { status.textContent = error instanceof TypeError ? t('helpError') : error.message; }
    finally { helpBusy = false; $('help-submit').disabled = false; $('help-submit').textContent = t('helpSend'); }
  });

  /* --- campus map (static/map.js), loaded the first time it opens --- */
  let mapRequest = null, mapLoading = null;
  // "G107", "H 202", "I 110, I 111" -> a room of the main building (blocks A-I).
  function campusRoom(room) {
    const match = /^\s*([A-I])\s?(\d{2,3})\b/.exec(String(room || '').split(',')[0].toUpperCase());
    return match ? match[1] + match[2] : null;
  }
  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = src; script.async = true;
      script.addEventListener('load', resolve, { once: true });
      script.addEventListener('error', reject, { once: true });
      document.head.append(script);
    });
  }
  function openMap() {
    mapLoading = mapLoading || loadScript('/static/map-plan.js').then(() => loadScript('/static/map.js'))
      .then(() => window.SDUMap.mount($('map-root'), t));
    mapLoading.then(() => {
      if (!$('panel-map').classList.contains('active')) return;
      window.SDUMap.show();
      if (mapRequest) { window.SDUMap.focus(mapRequest); mapRequest = null; }
    }).catch(() => { mapLoading = null; });
  }
  const oauthResult = new URLSearchParams(window.location.search).get('sdu');
  const startView = new URLSearchParams(window.location.search).get('view');
  if (['chat', 'events', 'schedule', 'guide', 'map'].includes(startView)) {
    if (startView === 'map') mapRequest = new URLSearchParams(window.location.search).get('room');
    showTab(startView);
  }
  if (oauthResult) { showTab('schedule'); if (oauthResult === 'denied') oauthNotice = t('oauthDenied'); window.history.replaceState(null, '', window.location.pathname); }
  applyLang();
  updateBotLinks();
  loadEvents();
