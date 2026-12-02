"""Verify that a completed streamed answer survives the next submission.

Run with a server up:

    .venv/bin/python tests/browser_check_chat_history.py http://127.0.0.1:8129
"""
import asyncio
import json
import pathlib
import sys

from browser_tools import Browser, check

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8129").rstrip("/")
SCRIPT = pathlib.Path(__file__).parents[1].joinpath("web/static/js/chat-stream.js").read_text()


HTML = """
<main>
  <div id="messages">
    <article class="turn assistant live" id="live" hidden>
      <div class="answer" data-live-answer></div>
      <div data-live-sources></div>
      <p class="answer-meta" data-live-meta></p>
    </article>
  </div>
  <form id="composer" data-stream-url="/stream" data-history-url="/history">
    <input name="csrf_token" value="test">
    <input name="conversation_id" value="1">
    <textarea name="question"></textarea>
    <button type="submit">Send</button>
  </form>
</main>
"""


async def main():
    async with Browser(BASE, port=9335, profile="/tmp/opencode/chrome-chat-history") as page:
        await page.goto("/signin")
        await page.evaluate(f"document.body.innerHTML = {json.dumps(HTML)}")
        await page.evaluate(f"eval({json.dumps(SCRIPT)})")
        await page.evaluate("""
          (() => {
            const live = document.getElementById('live');
            live.hidden = false;
            live.querySelector('[data-live-answer]').textContent = 'Earlier answer stays here.';
            live.querySelector('[data-live-meta]').textContent = 'Answered';
            window.fetch = async () => ({
              ok: true,
              body: new ReadableStream({start(controller) { controller.close(); }})
            });
            const box = document.querySelector('textarea[name="question"]');
            box.value = 'A new question';
            document.getElementById('composer').requestSubmit();
          })()
        """)
        await asyncio.sleep(0.2)
        result = json.loads(await page.evaluate("""
          (() => JSON.stringify({
            archived: [...document.querySelectorAll('#messages > .turn.assistant:not(.live)')]
              .map((node) => node.querySelector('.answer').textContent),
            user: [...document.querySelectorAll('#messages > .turn.user')]
              .map((node) => node.textContent.trim()),
            live: document.getElementById('live').querySelector('[data-live-answer]').textContent
          }))()
        """))
        check("previous answer remains visible", result["archived"] == ["Earlier answer stays here."])
        check("new question is appended", result["user"] == ["A new question"])
        check("live node is ready for the next answer", result["live"] == "No answer was returned.")

    print("\nchat history browser check passed")


asyncio.run(main())
