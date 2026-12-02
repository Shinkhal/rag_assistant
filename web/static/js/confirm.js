/* Ask before a destructive form is submitted. Delegated on the document so it
   also covers markup replaced later (the chat history is re-rendered after
   every turn). */
(() => {
  document.addEventListener('submit', (event) => {
    const form = event.target.closest('form[data-confirm]');
    if (form && !window.confirm(form.dataset.confirm)) event.preventDefault();
  });
})();
