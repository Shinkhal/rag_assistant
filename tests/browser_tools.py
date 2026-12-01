"""Minimal Chrome DevTools Protocol driver for the manual browser checks.

Not imported by the test suite: these checks need a running server and Google
Chrome, so they are run by hand (see README).

    async with Browser("http://127.0.0.1:8000") as page:
        await page.goto("/library")
        print(await page.evaluate("document.title"))
"""
import asyncio
import base64
import json
import shutil
import subprocess
import time
import urllib.parse
import urllib.request

import websockets

CHROME = "google-chrome"


class Page:
    def __init__(self, websocket):
        self.ws = websocket
        self.seq = 0

    async def send(self, method, **params):
        self.seq += 1
        await self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params}))
        while True:
            message = json.loads(await self.ws.recv())
            if message.get("id") != self.seq:
                continue
            if "error" in message:
                raise RuntimeError(f"{method}: {message['error']}")
            return message.get("result", {})

    async def evaluate(self, expression):
        result = await self.send("Runtime.evaluate", expression=expression,
                                 returnByValue=True, awaitPromise=True)
        if result.get("exceptionDetails"):
            raise RuntimeError(json.dumps(result["exceptionDetails"]))
        return result["result"].get("value")

    async def goto(self, path, attempts=200):
        url = path if path.startswith("http") else self.base + path
        await self.send("Page.navigate", url=url)
        for _ in range(attempts):
            if await self.evaluate("document.readyState") == "complete":
                return
            await asyncio.sleep(0.05)
        raise RuntimeError(f"{url} did not finish loading")

    async def click(self, selector):
        """A real pointer click: CDP events carry detail=1, unlike element.click()."""
        box = json.loads(await self.evaluate(f"""
            (() => {{
              const element = document.querySelector({json.dumps(selector)});
              if (!element) return JSON.stringify({{missing: true}});
              const rect = element.getBoundingClientRect();
              return JSON.stringify({{x: rect.x + rect.width / 2, y: rect.y + rect.height / 2}});
            }})()
        """))
        if box.get("missing"):
            raise RuntimeError(f"no element for {selector}")
        for kind in ("mousePressed", "mouseReleased"):
            await self.send("Input.dispatchMouseEvent", type=kind, x=box["x"], y=box["y"],
                            button="left", clickCount=1)
        await asyncio.sleep(0.1)

    async def set_cookie(self, name, value):
        result = await self.send("Network.setCookie", name=name, value=value,
                                 domain="127.0.0.1", path="/", httpOnly=False)
        if not result.get("success", True):
            raise RuntimeError(f"could not set cookie {name}")

    async def screenshot(self, path, width=1180, height=900):
        await self.send("Emulation.setDeviceMetricsOverride", width=width, height=height,
                        deviceScaleFactor=1, mobile=False)
        data = (await self.send("Page.captureScreenshot", format="png"))["data"]
        with open(path, "wb") as handle:
            handle.write(base64.b64decode(data))
        return path


class Browser:
    """Headless Chrome wrapped around one page, usable as an async context manager."""

    def __init__(self, base, port=9334, profile="/tmp/opencode/chrome-ui-check"):
        self.base = base.rstrip("/")
        self.port = port
        self.profile = profile
        self.chrome = None
        self.websocket = None

    async def __aenter__(self):
        self.chrome = subprocess.Popen(
            [CHROME, "--headless=new", f"--remote-debugging-port={self.port}",
             f"--user-data-dir={self.profile}", "--no-first-run", "--no-default-browser-check",
             "--disable-gpu", "--hide-scrollbars", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        await self._wait_for_chrome()
        target = await asyncio.to_thread(self._new_target)
        self.websocket = await websockets.connect(target["webSocketDebuggerUrl"],
                                                  max_size=40_000_000)
        page = Page(self.websocket)
        page.base = self.base
        await page.send("Page.enable")
        await page.send("Runtime.enable")
        await page.send("Network.enable")
        return page

    async def __aexit__(self, *exc_info):
        if self.websocket is not None:
            await self.websocket.close()
        if self.chrome is not None:
            self.chrome.terminate()
            try:
                self.chrome.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.chrome.kill()
        shutil.rmtree(self.profile, ignore_errors=True)

    async def _wait_for_chrome(self):
        endpoint = f"http://127.0.0.1:{self.port}/json/version"
        for _ in range(120):
            try:
                await asyncio.to_thread(urllib.request.urlopen, endpoint, timeout=1)
                return
            except Exception:
                await asyncio.sleep(0.1)
        raise RuntimeError("Chrome did not expose its debugging port")

    def _new_target(self):
        url = f"http://127.0.0.1:{self.port}/json/new?{urllib.parse.quote(self.base + '/', safe='')}"
        request = urllib.request.Request(url, method="PUT")
        return json.loads(urllib.request.urlopen(request, timeout=5).read())


def check(label, condition, detail=""):
    print(f"  {'ok  ' if condition else 'FAIL'} {label}{(' — ' + detail) if detail else ''}")
    if not condition:
        import sys
        sys.exit(1)


def chrome_available():
    return shutil.which(CHROME) is not None
