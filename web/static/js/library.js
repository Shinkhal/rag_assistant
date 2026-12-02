/* Library page: poll ingestion jobs while any upload is still being indexed.
   Stops as soon as the queue is idle. Destructive forms are confirmed by the
   shared confirm.js. */
(() => {
  const jobs = document.getElementById('jobs');
  if (!jobs) return;

  const url = jobs.dataset.jobsUrl || '/partials/jobs';
  const uploadPending = jobs.dataset.uploadPending === '1';
  let timer = null;

  // The upload redirect can arrive before the worker has committed its job.
  // Remove the one-shot query string before polling so the eventual reload
  // does not start the pending state again.
  if (uploadPending) history.replaceState({}, '', '/library');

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
      if (next.dataset.active !== '1') {
        stop();
        if (uploadPending) window.location.reload();
      }
    } catch {
      /* transient network error: try again on the next tick */
    }
  }

  if (jobs.dataset.active === '1' || uploadPending) {
    refresh();
    timer = setInterval(refresh, 4000);
  }
})();
