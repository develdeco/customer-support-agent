# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright>=1.50", "imageio-ffmpeg>=0.6"]
# ///
"""Record the README demo GIF by driving the running app in a headless browser.

Start the stack and seed it first (reseed for fresh dates, and clear old conversations so the
review screen shows only this run):

    docker compose up --build -d
    docker compose run --rm api support-agent seed
    docker compose run --rm api support-agent reset-conversations
    uv run scripts/record_demo.py            # writes docs/demo.gif

It records whatever model the server runs: the demo banner shows when it is the rule-based
stand-in. The first run may need `uv run --with playwright playwright install chromium`.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import Locator, Page, ViewportSize, sync_playwright

REPO = Path(__file__).resolve().parent.parent
VIEWPORT: ViewportSize = {"width": 1120, "height": 720}
TYPE_DELAY_MS = 28

# Headless recordings have no pointer, so draw one that follows the mouse and pulses on click.
CURSOR_JS = """
(() => {
  const install = () => {
    if (document.getElementById("__demo_cursor")) return;
    const c = document.createElement("div");
    c.id = "__demo_cursor";
    c.innerHTML = '<svg width="24" height="24" viewBox="0 0 24 24">'
      + '<path d="M4 2 L4 19 L8.5 14.5 L11.5 21.5 L14.5 20.2 L11.5 13.2 L18 13.2 Z"'
      + ' fill="#111" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    Object.assign(c.style, {position: "fixed", left: "0", top: "0", zIndex: "2147483647",
      pointerEvents: "none", transform: "translate(-100px, -100px)"});
    document.body.appendChild(c);
    addEventListener("mousemove", (e) => {
      c.style.transform = `translate(${e.clientX - 4}px, ${e.clientY - 2}px)`;
    }, true);
    addEventListener("mousedown", (e) => {
      const r = document.createElement("div");
      Object.assign(r.style, {position: "fixed", left: `${e.clientX - 16}px`,
        top: `${e.clientY - 16}px`, width: "32px", height: "32px", borderRadius: "50%",
        background: "rgba(47, 111, 235, 0.35)", zIndex: "2147483646", pointerEvents: "none",
        transition: "transform 0.45s ease-out, opacity 0.45s ease-out"});
      document.body.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = "scale(1.9)"; r.style.opacity = "0"; });
      setTimeout(() => r.remove(), 500);
    }, true);
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();
"""

REPLY_DONE_JS = """
(n) => document.querySelectorAll(".bubble.assistant").length > n
  && !document.querySelector(".bubble.streaming")
  && !document.querySelector(".activity")
"""


class Demo:
    def __init__(self, page: Page) -> None:
        self.page = page

    def hold(self, ms: int) -> None:
        self.page.wait_for_timeout(ms)

    def click(self, target: Locator) -> None:
        """Glide the pointer to the element, pause, click."""
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        assert box, "element is not visible"
        self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=18)
        self.hold(250)
        target.click()

    def type_into(self, field: Locator, text: str) -> None:
        self.click(field)
        field.fill("")  # fields can hold a default, such as the agent name
        field.press_sequentially(text, delay=TYPE_DELAY_MS)
        self.hold(300)

    def say(self, text: str, read_ms: int = 2600) -> None:
        """Send a chat message and wait for the assistant's full reply."""
        before = self.page.locator(".bubble.assistant").count()
        self.type_into(self.page.locator("#draft"), text)
        self.page.keyboard.press("Enter")
        self.page.wait_for_function(REPLY_DONE_JS, arg=before, timeout=60_000)
        self.hold(read_ms)

    def pick_customer(self, name: str) -> None:
        self.click(self.page.get_by_role("button", name=name))
        self.page.locator("#draft").wait_for()
        self.hold(600)

    def scroll(self, pixels: int, steps: int = 12) -> None:
        for _ in range(steps):
            self.page.mouse.wheel(0, pixels / steps)
            self.hold(45)


def run_script(demo: Demo, base_url: str) -> None:
    page = demo.page
    page.goto(base_url)
    page.get_by_role("heading", name="How can we help?").wait_for()
    page.mouse.move(640, 420)
    demo.hold(1800)

    # A verified customer: a cited policy answer, an order lookup, a refund confirmed in chat.
    demo.pick_customer("Maya Okafor")
    demo.say("How long do I have to return something?", read_ms=3600)
    demo.say("Where is my order QM-100001?")
    demo.say("I'd like a refund for QM-100001", read_ms=1800)
    before = page.locator(".bubble.assistant").count()
    demo.click(page.get_by_role("button", name="Yes, go ahead"))
    page.wait_for_function(REPLY_DONE_JS, arg=before, timeout=60_000)
    demo.hold(2600)

    # A refund above the auto-approval limit: the code refuses it and the agent hands off.
    demo.click(page.get_by_role("button", name="Sign out"))
    page.get_by_role("heading", name="How can we help?").wait_for()
    demo.hold(500)
    demo.pick_customer("Grace Liu")
    demo.say("Please refund my order QM-100005, the rug wasn't what I expected", read_ms=1200)
    page.get_by_text("Waiting for a human agent").wait_for()
    demo.hold(2800)

    # The human side: the inbox shows the summary; claim and reply in the same thread.
    demo.click(page.get_by_role("link", name="Handoff inbox"))
    demo.type_into(page.locator("#agent-name"), "Alex Rivera")
    demo.click(page.get_by_role("button", name="Sign in as agent"))
    card = page.locator("a.card", has_text="Grace Liu")
    card.wait_for()
    demo.hold(2600)
    demo.click(card)
    demo.click(page.get_by_role("button", name="Claim conversation"))
    page.get_by_text("Claimed by you").first.wait_for()
    demo.hold(900)
    before = page.locator(".bubble").count()
    demo.type_into(
        page.locator("#reply"),
        "Hi Grace, I'm Alex from the support team. I'm reviewing the refund for QM-100005 now.",
    )
    demo.click(page.get_by_role("button", name="Send reply"))
    page.wait_for_function("n => document.querySelectorAll('.bubble').length > n", arg=before)
    demo.hold(2400)

    # Review: outcome, tool calls, sources, cost and latency per conversation, then turn by turn.
    demo.click(page.get_by_role("link", name="Conversation review"))
    page.locator("table tbody tr").first.wait_for()
    demo.hold(3200)
    demo.click(page.locator("table").get_by_role("link", name="Maya Okafor"))
    page.get_by_role("heading", name="Turn timeline").wait_for()
    page.mouse.move(VIEWPORT["width"] - 40, VIEWPORT["height"] / 2, steps=12)
    demo.hold(2200)
    demo.scroll(520)
    demo.hold(2600)
    demo.scroll(520)
    demo.hold(2600)


def to_gif(video: Path, out: Path, width: int, fps: int) -> None:
    """A flat UI needs few colors; no dithering keeps text crisp and unchanged pixels identical
    between frames, which is most of the file size."""
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    graph = (
        f"fps={fps},scale={width}:-1:flags=lanczos,split[a][b];"
        "[a]palettegen=max_colors=64:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=none:diff_mode=rectangle"
    )
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(video)]
    cmd += ["-vf", graph, "-loop", "0", str(out)]
    # The bundled ffmpeg binary with an argument list (no shell); the paths are this script's own.
    subprocess.run(cmd, check=True)  # noqa: S603


def main() -> None:
    parser = argparse.ArgumentParser(description="Record the README demo GIF.")
    parser.add_argument("--url", default="http://localhost:8000/")
    parser.add_argument("--out", type=Path, default=REPO / "docs" / "demo.gif")
    parser.add_argument("--width", type=int, default=960, help="GIF width in pixels")
    parser.add_argument("--fps", type=int, default=8)
    parser.add_argument("--keep-video", action="store_true", help="also save the .webm next to it")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport=VIEWPORT, record_video_dir=tmp, record_video_size=VIEWPORT
        )
        context.add_init_script(CURSOR_JS)
        page = context.new_page()
        try:
            run_script(Demo(page), args.url)
        finally:
            context.close()  # finishes writing the video
            browser.close()
        assert page.video
        video = Path(page.video.path())
        args.out.parent.mkdir(parents=True, exist_ok=True)
        to_gif(video, args.out, args.width, args.fps)
        if args.keep_video:
            shutil.copy(video, args.out.with_suffix(".webm"))
    print(f"wrote {args.out} ({args.out.stat().st_size / 1_000_000:.1f} MB)")


if __name__ == "__main__":
    main()
