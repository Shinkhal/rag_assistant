"""Verify the library drag-and-drop upload in a real browser.

Creates a throwaway account, drives the page over the DevTools protocol,
submits dropped files and removes the account afterwards. Run manually with
the server already up (and the worker stopped, so nothing is indexed):

    .venv/bin/python tests/browser_check_upload_drop.py http://127.0.0.1:8000
"""
import asyncio
import json
import re
import secrets
import sys
import uuid

import httpx
from sqlalchemy import create_engine, text

from backend.config import get_settings
from browser_tools import Browser, check, chrome_available

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')
EMAIL = f"drop-check-{uuid.uuid4().hex[:10]}@example.com"
PASSWORD = secrets.token_urlsafe(12)

# Installed once; each call drops the given File objects (same instances on a
# second call keep their lastModified, exactly like re-dragging a real file).
DROP_HELPER = """
window.__fireDrop = (files) => {
  const transfer = new DataTransfer();
  files.forEach((file) => transfer.items.add(file));
  const zone = document.querySelector('[data-dropzone]');
  ['dragenter', 'dragover', 'drop'].forEach((type) => zone.dispatchEvent(new DragEvent(type, {
    bubbles: true, cancelable: true, dataTransfer: transfer,
  })));
  return true;
};
"""

FIRST_DROP = """
window.__keep = [
  new File(['alpha'], 'drop-one.txt', {type: 'text/plain'}),
  new File(['beta'], 'drop-two.txt', {type: 'text/plain'}),
];
window.__fireDrop(window.__keep)
"""

SUMMARY = """
(() => JSON.stringify({
  chips: [...document.querySelectorAll('.pick-name')].map((node) => node.textContent),
  notice: document.querySelector('[data-drop-notice]').textContent,
  noticeHidden: document.querySelector('[data-drop-notice]').hidden,
  noticeWarn: document.querySelector('[data-drop-notice]').classList.contains('warn'),
  button: document.querySelector('[data-upload-submit]').textContent,
  disabled: document.querySelector('[data-upload-submit]').disabled,
  inputFiles: document.getElementById('file-input').files.length,
  listHidden: document.querySelector('[data-picked]').hidden,
  dragging: document.querySelector('[data-dropzone]').classList.contains('dragging'),
}))()
"""


def make_account():
    with httpx.Client(base_url=BASE, follow_redirects=True, timeout=30) as client:
        page = client.get("/signup")
        client.post("/signup", data={
            "username": "Drop Check", "email": EMAIL, "password": PASSWORD,
            "confirm": PASSWORD, "csrf_token": CSRF.search(page.text).group(1),
        })
        page = client.get("/signin")
        response = client.post("/signin", data={
            "email": EMAIL, "password": PASSWORD,
            "csrf_token": CSRF.search(page.text).group(1),
        })
        assert response.status_code == 200, response.status_code
        return client.cookies.get("di_session"), client.cookies.get("di_csrf")


def cleanup():
    engine = create_engine(get_settings().database_url)
    with engine.begin() as connection:
        user_id = connection.execute(text("SELECT id FROM users WHERE email = :email"),
                                     {"email": EMAIL}).scalar()
        if user_id:
            params = {"user": user_id}
            connection.execute(text("DELETE FROM document_chunks WHERE document_id IN "
                                    "(SELECT id FROM documents WHERE user_id = :user)"), params)
            connection.execute(text("DELETE FROM documents WHERE user_id = :user"), params)
            connection.execute(text("DELETE FROM ingestion_jobs WHERE user_id = :user"), params)
            connection.execute(text("DELETE FROM users WHERE id = :user"), params)
        print(f"  removed account {user_id}")


async def main():
    if not chrome_available():
        raise SystemExit("google-chrome is not installed")

    session, csrf = make_account()
    try:
        async with Browser(BASE) as page:
            await page.set_cookie("di_session", session)
            await page.set_cookie("di_csrf", csrf)

            print("library page")
            await page.goto("/library")
            empty = json.loads(await page.evaluate(SUMMARY))
            check("drops start empty", empty["chips"] == [] and empty["listHidden"])
            check("upload disabled until files exist", empty["disabled"] is True)
            check("no notice yet", empty["noticeHidden"] is True)

            print("drag highlight")
            await page.evaluate("""
                (() => {
                  const transfer = new DataTransfer();
                  transfer.items.add(new File(['x'], 'hover.txt', {type: 'text/plain'}));
                  document.querySelector('[data-dropzone]').dispatchEvent(
                    new DragEvent('dragenter', {bubbles: true, cancelable: true,
                                                dataTransfer: transfer}));
                })()
            """)
            hover = json.loads(await page.evaluate(SUMMARY))
            check("zone highlights while dragging", hover["dragging"] is True)
            await page.screenshot("/tmp/opencode/library-dragging.png")
            await page.evaluate("""
                document.querySelector('[data-dropzone]').dispatchEvent(
                  new DragEvent('dragleave', {bubbles: true, cancelable: true,
                    dataTransfer: new DataTransfer()}))
            """)

            print("drop two files")
            await page.evaluate(DROP_HELPER)
            await page.evaluate(FIRST_DROP)
            two = json.loads(await page.evaluate(SUMMARY))
            check("two chips listed", two["chips"] == ["drop-one.txt", "drop-two.txt"],
                  json.dumps(two["chips"]))
            check("files reach the form control", two["inputFiles"] == 2,
                  str(two["inputFiles"]))
            check("button counts the files", two["button"] == "Upload 2 documents")
            check("notice reports readiness",
                  two["notice"] == "2 documents ready to upload." and not two["noticeWarn"])
            await page.screenshot("/tmp/opencode/library-dropped.png")

            print("duplicates and rejections")
            await page.evaluate("window.__fireDrop([window.__keep[0]])")
            duplicate = json.loads(await page.evaluate(SUMMARY))
            check("duplicate not added", len(duplicate["chips"]) == 2)
            check("duplicate explained", "already on the list" in duplicate["notice"],
                  duplicate["notice"])

            await page.evaluate("""
                window.__fireDrop([new File(['MZ'], 'setup.exe',
                                            {type: 'application/x-msdownload'})])
            """)
            rejected = json.loads(await page.evaluate(SUMMARY))
            check("unsupported file skipped", len(rejected["chips"]) == 2)
            check("skip explained as a warning",
                  "unsupported type" in rejected["notice"] and rejected["noticeWarn"],
                  rejected["notice"])

            await page.evaluate("""
                window.__fireDrop([new File([new ArrayBuffer(6 * 1024 * 1024)],
                                            'huge.pdf', {type: 'application/pdf'})])
            """)
            oversized = json.loads(await page.evaluate(SUMMARY))
            check("oversized file refused", len(oversized["chips"]) == 2)
            check("size limit explained", "larger than 5.0 MB" in oversized["notice"],
                  oversized["notice"])

            print("removing a file")
            await page.click('.pick-remove')
            one = json.loads(await page.evaluate(SUMMARY))
            check("chip removed", one["chips"] == ["drop-two.txt"], json.dumps(one["chips"]))
            check("control follows the list", one["inputFiles"] == 1)
            check("button updates", one["button"] == "Upload 1 document")

            print("submit")
            await page.click('[data-upload-submit]')
            for _ in range(200):
                url = await page.evaluate("location.href")
                if "queued=" in url:
                    break
                await asyncio.sleep(0.05)
            body = await page.evaluate("document.body.innerText")
            check("redirected with a count", "queued=1" in url, url)
            check("notice confirms the queue", "Queued 1 document" in body)
            jobs = await page.evaluate("document.getElementById('jobs').innerText")
            check("job row for the dropped file", "drop-two.txt" in jobs, jobs.replace("\n", " | "))
            check("other file was not sent", "drop-one.txt" not in jobs)
            await page.screenshot("/tmp/opencode/library-queued.png")
    finally:
        print("cleaning up")
        cleanup()

    print("screenshots in /tmp/opencode")
    print("\nbrowser drag-and-drop checks passed")


asyncio.run(main())
