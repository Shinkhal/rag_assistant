/* Chat composer: posts a question and renders the Server-Sent Event stream.
   This is the only JavaScript in the app; no framework, no build step. */
(() => {
  const form = document.getElementById('composer');
  if (!form) return;

  const messages = document.getElementById('messages');
  const live = document.getElementById('live');
  const answer = live.querySelector('[data-live-answer]');
  const liveSources = live.querySelector('[data-live-sources]');
  const meta = live.querySelector('[data-live-meta]');
  const title = document.querySelector('[data-chat-title]');
  const box = form.querySelector('textarea[name="question"]');
  const submit = form.querySelector('button[type="submit"]');
  const csrf = form.querySelector('input[name="csrf_token"]').value;
  const conversationInput = form.querySelector('input[name="conversation_id"]');
  const scopeAll = document.querySelector('[data-scope-all]');
  const scopeBoxes = [...document.querySelectorAll('[data-scope]')];

  let streaming = false;
  let liveText = '';
  const enabled = !box.disabled;

  // ---- document scope ------------------------------------------------
  // No boxes ticked means "search the whole collection".
  if (scopeAll) {
    scopeAll.addEventListener('change', () => {
      if (scopeAll.checked) scopeBoxes.forEach((box) => { box.checked = false; });
    });
    scopeBoxes.forEach((box) => box.addEventListener('change', () => {
      if (box.checked) scopeAll.checked = false;
      if (!scopeBoxes.some((item) => item.checked)) scopeAll.checked = true;
    }));
  }

  if (!enabled) return;

  // ---- composer ------------------------------------------------------
  function autosize() {
    box.style.height = 'auto';
    box.style.height = `${Math.min(box.scrollHeight, 220)}px`;
  }

  function scroll() {
    messages.scrollTop = messages.scrollHeight;
  }

  function clearLive() {
    liveText = '';
    answer.textContent = '';
    liveSources.innerHTML = '';
    meta.textContent = '';
    meta.className = 'answer-meta';
  }

  function escapeHtml(value) {
    return value.replace(/[&<>\"']/g, (character) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[character]));
  }

  function formatAnswer(value) {
    let html = escapeHtml(value);
    html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    html = html.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    html = html.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, '<em>$1</em>');
    return html.replace(/\[S(\d+)\]/g,
      '<sup class="cite"><a href="#S$1">S$1</a></sup>');
  }

  function paintAnswer() {
    answer.innerHTML = formatAnswer(liveText);
  }

  // The live node is reused while an answer streams. Before starting the
  // next question, freeze the completed answer as a normal assistant turn so
  // clearing the live node cannot erase the conversation on screen.
  function archiveLive() {
    if (live.hidden) return;
    const hasContent = answer.textContent.trim() || liveSources.innerHTML.trim()
      || meta.textContent.trim();
    if (!hasContent) return;

    const archived = live.cloneNode(true);
    archived.removeAttribute('id');
    archived.hidden = false;
    archived.className = 'turn assistant';
    messages.insertBefore(archived, live);
  }

  function setBusy(state) {
    streaming = state;
    submit.disabled = state;
    box.readOnly = state;
    live.classList.toggle('streaming', state);
  }

  function showError(message) {
    meta.textContent = message || 'The answer could not be completed.';
    meta.classList.add('error');
  }

  function addUserTurn(question) {
    const empty = messages.querySelector('.empty');
    if (empty) empty.remove();
    const article = document.createElement('article');
    article.className = 'turn user';
    const bubble = document.createElement('p');
    bubble.className = 'bubble';
    bubble.textContent = question;
    article.appendChild(bubble);
    messages.insertBefore(article, live);
  }

  function renderSources(list) {
    liveSources.innerHTML = '';
    if (!list || !list.length) return;
    const details = document.createElement('details');
    details.className = 'sources';
    const summary = document.createElement('summary');
    summary.textContent = `${list.length} footnote${list.length === 1 ? '' : 's'}`;
    details.appendChild(summary);

    const ol = document.createElement('ol');
    ol.className = 'source-list';
    for (const source of list) {
      const li = document.createElement('li');
      li.id = source.source_id;

      const id = document.createElement('span');
      id.className = 'source-id';
      id.textContent = source.source_id;

      const file = document.createElement('span');
      file.className = 'source-file';
      file.textContent = source.filename + (source.page ? ` · p. ${source.page}` : '');

      const excerpt = document.createElement('p');
      excerpt.className = 'source-excerpt';
      excerpt.textContent = source.excerpt;

      li.append(id, file, excerpt);
      ol.appendChild(li);
    }
    details.appendChild(ol);
    liveSources.appendChild(details);
  }

  function refreshHistory(activeId) {
    const target = document.getElementById('history');
    if (!target) return;
    fetch(`${form.dataset.historyUrl}?current=${encodeURIComponent(activeId)}`)
      .then((response) => (response.ok ? response.text() : ''))
      .then((html) => { if (html) target.innerHTML = html; })
      .catch(() => {});
  }

  function handle(event, data) {
    switch (event) {
      case 'conversation':
        conversationInput.value = data.id;
        history.replaceState({}, '', `/c/${data.id}`);
        if (title) title.textContent = data.question.slice(0, 80);
        refreshHistory(data.id);
        break;
      case 'status':
        meta.textContent = data.phase === 'retrieving'
          ? 'Searching your documents…'
          : 'Understanding the question…';
        break;
      case 'sources':
        renderSources(data);
        break;
      case 'token':
        liveText += data.text;
        paintAnswer();
        scroll();
        break;
      case 'done':
        renderSources(data.sources);
        meta.textContent = `Answered in ${((data.retrieval_ms + data.generation_ms) / 1000).toFixed(2)}s`
          + ` · ${data.sources.length} footnote${data.sources.length === 1 ? '' : 's'}`
          + (data.insufficient_evidence ? ' · Not enough evidence in the selected documents' : '');
        // The title is only written once the question is persisted, so the
        // sidebar is refreshed here rather than on the earlier event.
        refreshHistory(conversationInput.value);
        break;
      case 'error':
        showError(data.message);
        // A partial answer may still have been kept for this turn.
        refreshHistory(conversationInput.value);
        break;
      default:
        break;
    }
  }

  function parseFrame(block) {
    let name = 'message';
    let data = '';
    for (const line of block.split('\n')) {
      if (line.startsWith('event: ')) name = line.slice(7);
      else if (line.startsWith('data: ')) data += line.slice(6);
    }
    return { name, data };
  }

  async function streamTurn(payload) {
    const response = await fetch(form.dataset.streamUrl, {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrf, 'HX-Request': 'true' },
      body: payload,
    });
    if (!response.ok || !response.body) {
      let detail = `Request failed (${response.status}).`;
      try {
        const body = await response.json();
        if (body && body.detail) detail = body.detail;
      } catch { /* not JSON */ }
      throw new Error(detail);
    }

    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let split;
      while ((split = buffer.indexOf('\n\n')) !== -1) {
        const block = buffer.slice(0, split);
        buffer = buffer.slice(split + 2);
        const frame = parseFrame(block);
        if (frame.data) handle(frame.name, JSON.parse(frame.data));
      }
    }
    if (buffer.trim()) {
      const frame = parseFrame(buffer);
      if (frame.data) handle(frame.name, JSON.parse(frame.data));
    }
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (streaming) return;
    const question = box.value.trim();
    if (!question) return;

    archiveLive();
    addUserTurn(question);
    clearLive();
    meta.textContent = 'Understanding the question…';
    live.hidden = false;
    scroll();
    setBusy(true);

    const payload = new FormData(form);
    payload.set('question', question);

    try {
      await streamTurn(payload);
      if (!liveText) {
        liveText = 'No answer was returned.';
        paintAnswer();
      }
    } catch (error) {
      showError(error.message);
    } finally {
      setBusy(false);
      box.value = '';
      autosize();
      box.focus();
      scroll();
    }
  });

  box.addEventListener('input', autosize);
  box.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  document.querySelectorAll('[data-suggestion]').forEach((button) => {
    button.addEventListener('click', () => {
      box.value = button.dataset.suggestion;
      autosize();
      box.focus();
    });
  });

  autosize();
})();
