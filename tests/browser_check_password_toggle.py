"""Verify the sign-in and sign-up password toggles in a real browser.

Run manually with the server already up:

    .venv/bin/python tests/browser_check_password_toggle.py http://127.0.0.1:8000
"""
import asyncio
import json
import sys

from browser_tools import Browser, check, chrome_available

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")

STATE = """
(() => {
  const button = document.querySelector('button[data-reveal="%s"]');
  const input = document.getElementById('%s');
  return JSON.stringify({
    type: input.type,
    value: input.value,
    pressed: button.getAttribute('aria-pressed'),
    label: button.getAttribute('aria-label'),
    eye: getComputedStyle(button.querySelector('.icon-show')).display,
    slash: getComputedStyle(button.querySelector('.icon-hide')).display,
    focus: document.activeElement.id,
  });
})()
"""


async def main():
    if not chrome_available():
        raise SystemExit("google-chrome is not installed")

    async with Browser(BASE) as page:
        print("sign-in")
        await page.goto("/signin")
        hidden = json.loads(await page.evaluate(STATE % ("password", "password")))
        check("starts hidden", hidden["type"] == "password")
        check("button announces Show",
              hidden["label"] == "Show password" and hidden["pressed"] == "false")
        check("eye icon visible", hidden["eye"] != "none" and hidden["slash"] == "none")
        await page.screenshot("/tmp/opencode/signin-hidden.png")

        await page.evaluate("document.getElementById('password').value = 'correct horse battery'")
        await page.click('button[data-reveal="password"]')
        shown = json.loads(await page.evaluate(STATE % ("password", "password")))
        check("reveals on click", shown["type"] == "text")
        check("value kept", shown["value"] == "correct horse battery")
        check("button announces Hide",
              shown["label"] == "Hide password" and shown["pressed"] == "true")
        check("slash icon visible", shown["slash"] != "none" and shown["eye"] == "none")
        check("focus returns to the input", shown["focus"] == "password")
        await page.screenshot("/tmp/opencode/signin-shown.png")

        await page.click('button[data-reveal="password"]')
        again = json.loads(await page.evaluate(STATE % ("password", "password")))
        check("hides again", again["type"] == "password" and again["pressed"] == "false")

        print("sign-up")
        await page.goto("/signup")
        await page.evaluate("""
            document.getElementById('password').value = 'first-secret';
            document.getElementById('confirm-password').value = 'second-secret';
        """)
        await page.click('button[data-reveal="confirm-password"]')
        state = json.loads(await page.evaluate("""
            (() => {
              const input = document.getElementById('password');
              const confirm = document.getElementById('confirm-password');
              return JSON.stringify({
                first: input.type,
                confirm: confirm.type,
                confirmValue: confirm.value,
                confirmPressed: document.querySelector(
                  'button[data-reveal="confirm-password"]').getAttribute('aria-pressed'),
                firstPressed: document.querySelector(
                  'button[data-reveal="password"]').getAttribute('aria-pressed'),
              });
            })()
        """))
        check("each field toggles independently",
              state["first"] == "password" and state["confirm"] == "text", json.dumps(state))
        check("confirm keeps its value", state["confirmValue"] == "second-secret")
        check("aria state follows each field",
              state["firstPressed"] == "false" and state["confirmPressed"] == "true")
        await page.screenshot("/tmp/opencode/signup-toggle.png")

    print("screenshots in /tmp/opencode")
    print("\nbrowser password checks passed")


asyncio.run(main())
