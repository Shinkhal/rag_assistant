/* Password visibility toggles on the sign-in and sign-up forms.
   Each button names the input it controls in data-reveal. Toggling changes the
   input type, keeps aria-pressed and the label in sync, and never touches the
   value or its autocomplete hints. */
(() => {
  const SHOW = 'Show password';
  const HIDE = 'Hide password';

  document.querySelectorAll('button[data-reveal]').forEach((button) => {
    const input = document.getElementById(button.dataset.reveal);
    if (!input) return;

    button.addEventListener('click', (event) => {
      const reveal = input.type === 'password';
      input.type = reveal ? 'text' : 'password';
      button.setAttribute('aria-pressed', String(reveal));
      button.setAttribute('aria-label', reveal ? HIDE : SHOW);
      button.title = reveal ? HIDE : SHOW;
      // Pointer users expect to keep typing; keyboard users keep focus on the
      // button so Space or Enter can toggle it back.
      if (event.detail > 0) input.focus({ preventScroll: true });
    });
  });
})();
