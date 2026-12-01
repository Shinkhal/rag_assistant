/* Library upload: drag and drop, plus a list of the files that will be sent.
   The plain <input type="file"> stays the source of truth, so the form still
   submits normally (no fetch, no JSON) and works with JavaScript disabled.
   Dropped files are written back into input.files through a DataTransfer. */
(() => {
  const zone = document.querySelector('[data-dropzone]');
  const form = document.querySelector('[data-upload]');
  if (!zone || !form) return;

  const input = form.querySelector('input[type="file"]');
  const picked = form.querySelector('[data-picked]');
  const notice = form.querySelector('[data-drop-notice]');
  const submit = form.querySelector('[data-upload-submit]');
  if (!input || !picked || !notice || !submit) return;

  const maxBytes = Number(form.dataset.maxBytes || 0) || Infinity;
  const allowed = ['.pdf', '.txt', '.md', '.csv'];
  const many = (count) => `${count} document${count === 1 ? '' : 's'}`;

  // The browser's FileList is read-only, so rebuild it from our own array.
  let files = [];

  function supported(file) {
    const name = (file.name || '').toLowerCase();
    return allowed.some((suffix) => name.endsWith(suffix));
  }

  function size(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function say(message) {
    notice.textContent = message;
    notice.hidden = !message;
    notice.classList.toggle('warn', Boolean(message) && /skipped|larger/i.test(message));
  }

  function sync() {
    const transfer = new DataTransfer();
    files.forEach((file) => transfer.items.add(file));
    input.files = transfer.files;
    // Leave the control empty so the same file can be picked again later.
    if (files.length === 0) input.value = '';
    render();
  }

  function render() {
    picked.replaceChildren();
    files.forEach((file, index) => {
      const row = document.createElement('li');
      row.className = 'pick';

      const name = document.createElement('span');
      name.className = 'pick-name';
      name.textContent = file.name;

      const weight = document.createElement('span');
      weight.className = 'pick-size';
      weight.textContent = size(file.size);

      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'pick-remove';
      remove.dataset.remove = String(index);
      remove.setAttribute('aria-label', `Remove ${file.name}`);
      remove.textContent = '✕';

      row.append(name, weight, remove);
      picked.append(row);
    });

    picked.hidden = files.length === 0;
    submit.disabled = files.length === 0;
    submit.textContent = files.length ? `Upload ${many(files.length)}` : 'Upload and start indexing';
    zone.classList.toggle('has-files', files.length > 0);
  }

  function add(incoming) {
    const problems = [];
    let oversized = 0;
    let skipped = 0;
    let duplicates = 0;

    for (const file of incoming) {
      if (!supported(file)) {
        skipped += 1;
        continue;
      }
      if (file.size > maxBytes) {
        oversized += 1;
        continue;
      }
      if (files.some((kept) => kept.name === file.name && kept.size === file.size
          && kept.lastModified === file.lastModified)) {
        duplicates += 1;
        continue;
      }
      files.push(file);
    }

    if (skipped) problems.push(`skipped ${many(skipped)} of an unsupported type`);
    if (oversized) problems.push(`skipped ${many(oversized)} larger than ${size(maxBytes)}`);
    if (duplicates) problems.push(`${many(duplicates)} already on the list`);

    sync();
    if (problems.length) say(`${problems.join(' · ')}.`);
    else if (files.length) say(`${many(files.length)} ready to upload.`);
    else say('');
  }

  // ---- picking -------------------------------------------------------
  input.addEventListener('change', () => {
    const chosen = [...input.files];
    files = [];
    add(chosen);
  });

  picked.addEventListener('click', (event) => {
    const button = event.target.closest('[data-remove]');
    if (!button) return;
    files.splice(Number(button.dataset.remove), 1);
    sync();
    say(files.length ? `${many(files.length)} ready to upload.` : '');
  });

  // ---- dropping ------------------------------------------------------
  const carriesFiles = (event) => Array.from(event.dataTransfer?.types || []).includes('Files');
  let depth = 0;

  zone.addEventListener('dragenter', (event) => {
    if (!carriesFiles(event)) return;
    event.preventDefault();
    depth += 1;
    zone.classList.add('dragging');
  });

  zone.addEventListener('dragover', (event) => {
    if (!carriesFiles(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    zone.classList.add('dragging');
  });

  zone.addEventListener('dragleave', (event) => {
    if (!carriesFiles(event)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0) zone.classList.remove('dragging');
  });

  zone.addEventListener('drop', (event) => {
    if (!carriesFiles(event)) return;
    event.preventDefault();
    depth = 0;
    zone.classList.remove('dragging');
    add([...event.dataTransfer.files]);
  });

  // Dropping anywhere else would make the browser open the file instead of
  // staying on the page.
  ['dragover', 'drop'].forEach((type) => {
    window.addEventListener(type, (event) => {
      if (!zone.contains(event.target)) event.preventDefault();
    });
  });

  render();
})();
