/* Library page: confirm destructive actions and poll ingestion jobs while
   any upload is still being indexed. Stops as soon as the queue is idle. */
(() => {
  document.querySelectorAll('[data-confirm]').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  const jobs = document.getElementById('jobs');
  if (!jobs) return;

  const url = jobs.dataset.jobsUrl || '/partials/jobs';
  let timer = null;

  function stop() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  async function refresh() {
    try {
      const response = await fetch(url, { headers: { 'HX-Request': 'false' } });
      if (!response.ok) {
        stop();
        return;
      }
      const parsed = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = parsed.getElementById('jobs');
      if (!next) {
        stop();
        return;
      }
      jobs.innerHTML = next.innerHTML;
      jobs.dataset.active = next.dataset.active;
      if (next.dataset.active !== '1') stop();
    } catch {
      /* transient network error: try again on the next tick */
    }
  }

  if (jobs.dataset.active === '1') timer = setInterval(refresh, 4000);
})();
