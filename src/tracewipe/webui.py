import argparse
import html
import importlib.util
import ipaddress
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
import gradio as gr
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from tracewipe import clean_image, detect, pipeline, terminal

MAX_HISTORY = 200
MAX_WAITING = 20
MAX_REQUEST = 32 * 2**20
USER_NAME = "tracewipe"
FONTS = Path(__file__).resolve().parent / "fonts"
STATIC = Path(__file__).resolve().parent / "static"
FAVICON = STATIC / "favicon.svg"
CACHE_POLICY = (3600, 3600)
COLORS = {"removed": "#e5484d", "replaced": "#f5a623",
          "look-alike": "#8e4ec6"}
FORMAT_CHOICES = [("Same", "same"), ("PNG", "png"), ("JPEG", "jpeg"),
                  ("WebP", "webp")]
ABBR = {
    "ZERO WIDTH SPACE": "ZWSP", "ZERO WIDTH NON-JOINER": "ZWNJ",
    "ZERO WIDTH JOINER": "ZWJ", "WORD JOINER": "WJ",
    "ZERO WIDTH NO-BREAK SPACE": "BOM", "SOFT HYPHEN": "SHY",
    "NO-BREAK SPACE": "NBSP", "NARROW NO-BREAK SPACE": "NNBSP",
    "LEFT-TO-RIGHT MARK": "LRM", "RIGHT-TO-LEFT MARK": "RLM",
    "LINE SEPARATOR": "LS", "PARAGRAPH SEPARATOR": "PS",
    "LEFT-TO-RIGHT OVERRIDE": "LRO", "RIGHT-TO-LEFT OVERRIDE": "RLO",
    "LEFT-TO-RIGHT EMBEDDING": "LRE", "RIGHT-TO-LEFT EMBEDDING": "RLE",
    "POP DIRECTIONAL FORMATTING": "PDF", "LEFT-TO-RIGHT ISOLATE": "LRI",
    "RIGHT-TO-LEFT ISOLATE": "RLI", "FIRST STRONG ISOLATE": "FSI",
    "POP DIRECTIONAL ISOLATE": "PDI", "IDEOGRAPHIC SPACE": "IDSP",
    "EM SPACE": "EMSP", "EN SPACE": "ENSP", "THIN SPACE": "THSP",
    "HAIR SPACE": "HSP", "FIGURE SPACE": "FSP",
    "MONGOLIAN VOWEL SEPARATOR": "MVS", "COMBINING GRAPHEME JOINER": "CGJ",
}
ICONS = {"clean": "✅", "partial": "❔", "residual": "⚠️",
         "error": "❌"}
GROUPS = (("residual", "Still present"), ("partial", "Not checked"),
          ("clean", "Removed"))
EMPTY = (
    '<div class="tw-empty"><div class="tw-art" aria-hidden="true">'
    "<i></i><i></i><i></i></div><h2>Add something to clean</h2><ol>"
    "<li><b>Add</b> files in the <b>Files</b> tab (drop or browse), paste "
    "an image, or paste text in the <b>Paste text</b> tab.</li>"
    "<li><b>Clean</b>: this starts as soon as you add a file, so choose "
    "the settings first. A new file is written, and the original is never "
    "modified.</li>"
    "<li><b>Check</b> the before and after views: what was removed and "
    "what, if anything, is still there.</li></ol></div>")
NOTES = (
    '<p class="tw-sub"><b class="tw-label">Important:</b> TraceWipe does '
    "not remove watermarks embedded in an image's pixels (SynthID, "
    "Digimarc and similar) and cannot check for them. With the optional "
    "decoder it can recognize Stable Diffusion's watermark in some "
    "images; not finding it does not mean it is absent. Cleaning also "
    "removes author, copyright, C2PA and AI provenance information from "
    "the copy. Keep the original if you need it.</p>"
    '<p class="tw-sub"><b class="tw-label">Intended use:</b> privacy. Use '
    "it only on files you own or have the right to change. "
    '<a href="https://docs.redcrew.ai/tracewipe/" target="_blank" '
    'rel="noopener">Open the guide</a></p>')
LOGO = (
    '<svg class="tw-logo" viewBox="2 2 28 28" aria-hidden="true">'
    '<rect x="2.75" y="2.75" width="26.5" height="26.5" fill="#060404" '
    'stroke="#b2393c" stroke-width="1.5"/><path d="M10 17.5c0-3.6 2.7-6.5 '
    '6-6.5s6 2.9 6 6.5M13 21c0-3 1.3-5 3-5s3 2 3 5M16 21v-1.5" '
    'fill="none" stroke="#f6f2eb" stroke-width="2" '
    'stroke-linecap="square"/><path d="M8.5 9.5l15 13" stroke="#c4a44a" '
    'stroke-width="2.4" stroke-linecap="square"/></svg>')
RC_MARK = (
    '<svg class="tw-rc-mark" viewBox="8.5 -14 207.5 254" '
    'aria-hidden="true"><defs><clipPath id="tw-rc-c"><path d="M38 42 H162'
    ' V142 L100 200 L38 142 Z"/></clipPath><mask id="tw-rc-m" '
    'maskUnits="userSpaceOnUse" x="-20" y="-20" width="260" '
    'height="280"><rect x="-20" y="-20" width="260" height="280" '
    'fill="white"/><circle cx="178" cy="22" r="24" '
    'fill="black"/></mask></defs><g mask="url(#tw-rc-m)"><path '
    'class="tw-rc-line" d="M36 12 H164 L188 36 V150 L100 232 L12 150 '
    'V36 Z" stroke-width="7"/><path class="tw-rc-line" d="M42 30 H158 '
    'L170 42 V144 L100 209 L30 144 V42 Z" stroke-width="2.6"/><g '
    'clip-path="url(#tw-rc-c)"><path class="tw-rc-fill" '
    'fill-rule="evenodd" d="M38 46 H86 L98 58 V93 L92 103.5 L98 114 V215 '
    'H78 V119 L72 110 H60 V215 H38 Z M60 66 V90 H78 V66 Z"/><path '
    'class="tw-rc-fill" fill-rule="evenodd" d="M104 58 L116 46 H162 '
    'V82 H142 V66 H126 V155.7 L142 140.7 V114 H162 V215 H104 Z"/></g></g>'
    '<circle class="tw-rc-strike" cx="178" cy="22" r="13" '
    'stroke-width="3.6"/><circle class="tw-rc-dot" cx="178" cy="22" '
    'r="5.5"/><path class="tw-rc-strike" d="M191 9 L204 -4 M165 35 '
    'L159.5 40.5 M191 35 L196.5 40.5 M165 9 L159.5 3.5" '
    'stroke-width="3.6" stroke-linecap="square"/></svg>')
TOGGLE_DARK = "() => { document.body.classList.toggle('dark'); }"
DARK_FIRST = (
    "() => { if (!new URLSearchParams(location.search).has('__theme')) "
    "{ document.body.classList.add('dark'); } }")
OWN_RUNS = (r'tw-verdict|"\/(on_files|on_pasted|on_text|set_folder|'
            r'browse_folder)"')
FORGET_RUNS = (
    "() => { try { for (const key of Object.keys(localStorage)) "
    "{ if (key.startsWith('gradio:run-history:') "
    f"&& /{OWN_RUNS}/.test(localStorage.getItem(key))) "
    "{ localStorage.removeItem(key); } } } catch {} }")
ANNOUNCE = (
    "() => { const live = document.createElement('div'); "
    "live.setAttribute('role', 'status'); live.className = 'tw-live'; "
    "document.body.append(live); let last = ''; "
    "new MutationObserver(() => { "
    "const head = document.querySelector('.tw-verdict h2'); "
    "const name = document.querySelector('.tw-verdict .tw-meta b'); "
    "const batch = document.querySelector('.tw-batch'); "
    "const saved = document.querySelector('.tw-verdict .tw-path code')"
    "?.textContent.split(/[\\\\/]/).pop(); "
    "const text = head ? [batch?.textContent, name?.textContent, "
    "head.textContent.trim(), saved && 'Saved as ' + saved]"
    ".filter(Boolean).join('. ') : ''; "
    "if (text !== last) { last = text; live.textContent = text; "
    "if (head && head.getBoundingClientRect().top > innerHeight) "
    "{ head.parentElement.scrollIntoView(); } } })"
    ".observe(document.body, { childList: true, subtree: true, "
    "characterData: true }); }")
ON_LOAD = (f"() => {{ ({DARK_FIRST})(); ({FORGET_RUNS})(); "
           f"({ANNOUNCE})(); }}")
BATCH_WORDS = {"clean": "clean", "partial": "partly checked",
               "residual": "with residual data", "error": "failed"}
ONE_AT_A_TIME = {"concurrency_id": "clean", "concurrency_limit": 1}
LOCAL_NAMES = ["127.0.0.1", "localhost", "[::1]"]
HAS_TK = importlib.util.find_spec("tkinter") is not None
PICK_FOLDER = (
    "import sys, tkinter\n"
    "from tkinter import filedialog\n"
    "root = tkinter.Tk()\n"
    "root.withdraw()\n"
    "root.attributes('-topmost', True)\n"
    "print(filedialog.askdirectory(initialdir=sys.argv[1], parent=root,\n"
    "                              title='Choose the output folder'))\n")
FONT_CSS = "".join(
    f'@font-face {{ font-family: "{family}"; font-weight: {weight}; '
    f"font-display: swap; src: url(\"gradio_api/file="
    f"{quote((FONTS / name).as_posix(), safe='/:')}\") "
    'format("woff2"); }\n'
    for family, weight, name in (
        ("JetBrains Mono", 400, "JetBrainsMono-Regular.woff2"),
        ("Cormorant Garamond", 600, "CormorantGaramond-SemiBold.woff2")))
CSS = FONT_CSS + """
.tw-bar { border-bottom: 1px solid var(--border-color-primary);
  padding-bottom: 16px; gap: 10px !important; }
.html-container { padding: 0 !important; }
.tw-head { position: relative; }
.tw-top { display: flex; align-items: flex-end;
  justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.tw-name { display: flex; align-items: center; gap: 12px; }
.tw-logo { width: 35px; height: 35px; flex: none; }
.tw-brand h1 { margin: 0; font-size: 1.9rem; font-weight: 600;
  font-family: "Cormorant Garamond", Cormorant, Georgia, serif; }
.tw-rc { --rc-red: #b2393c; --rc-gold: #86702d;
  display: inline-flex; align-items: center; gap: .6em;
  padding-left: 0 !important; margin-bottom: 4px;
  font-family: var(--font-mono); font-size: .875rem;
  font-weight: 500; letter-spacing: .3em; text-transform: uppercase;
  color: var(--body-text-color) !important; text-decoration: none; }
.tw-rc-mark { width: auto; height: 26px; flex: none; }
.dark .tw-rc { --rc-red: #c8474a; --rc-gold: #c4a44a; }
.tw-rc-red { color: var(--rc-red); }
.dark .tw-rc-red { color: #d9605f; }
.tw-rc-line { fill: none; stroke: var(--rc-red); }
.tw-rc-fill { fill: var(--rc-red); }
.tw-rc-strike { fill: none; stroke: var(--rc-gold); }
.tw-rc-dot { fill: var(--rc-gold); }
.tw-brand p { margin: 2px 0 0; opacity: .8; }
.tw-status { display: flex; flex-wrap: wrap; gap: 6px;
  align-items: center; }
.tw-sub { margin: 8px 0 0; color: var(--body-text-color-subdued); }
.tw-mode { position: absolute; top: 0; right: 0; z-index: 1;
  min-width: max-content !important; height: 32px;
  min-height: 32px !important; padding: 0 10px !important; }
.tw-mode, .tw-card button.secondary {
  border: 1px solid #8a8079 !important; }
.tw-card button[role=tab].selected {
  color: var(--body-text-color) !important; font-weight: 600; }
.dark .tw-marks .legend-item, .dark .tw-marks .text {
  color: var(--body-text-color) !important; }
@media (max-width: 794px) { .tw-side { flex-grow: 1 !important; } }
.tw-live { position: absolute; width: 1px; height: 1px; overflow: hidden;
  clip-path: inset(50%); white-space: nowrap; }
.tw-label { color: #665523; font-family: var(--font-mono); font-size: .9em;
  font-weight: 500; letter-spacing: .06em; text-transform: uppercase; }
.dark .tw-label { color: #c4a44a; }
.tw-card { border: 1px solid var(--border-color-primary) !important;
  border-radius: 0 !important; padding: 14px !important;
  background: var(--block-background-fill); }
.tw-seg .wrap { display: grid !important;
  grid-template-columns: repeat(4, 1fr); gap: 0 !important;
  border: 1px solid var(--border-color-primary); border-radius: 0;
  overflow: hidden; }
@media (max-width: 400px) {
  .tw-seg .wrap { grid-template-columns: repeat(2, 1fr); } }
.tw-seg label { justify-content: center; margin: 0 !important;
  border: none !important; border-radius: 0 !important;
  box-shadow: none !important; }
.tw-seg label.selected {
  background: var(--button-primary-background-fill) !important;
  color: var(--button-primary-text-color) !important;
  box-shadow: inset 0 -4px 0 var(--button-primary-text-color) !important; }
@media (forced-colors: active) {
  .tw-seg label.selected, .tw-history label.selected {
    forced-color-adjust: none; background: Highlight !important;
    color: HighlightText !important; } }
.tw-card input[type=range]::-webkit-slider-thumb {
  border: 1px solid #6b625c; }
.tw-card input[type=range]::-moz-range-thumb {
  border: 1px solid #6b625c; }
@media (forced-colors: active) {
  .tw-card button[role=tab].selected { text-decoration: underline; }
  .tw-card input[type=range] { border: 1px solid ButtonText; }
  .tw-card input[type=range]::-webkit-slider-thumb {
    forced-color-adjust: none; background: ButtonText !important; }
  .tw-card input[type=range]::-moz-range-thumb {
    forced-color-adjust: none; background: ButtonText !important; } }
.tw-seg input[type=radio], .tw-history input[type=radio] {
  position: absolute; opacity: 0; width: 1px; height: 1px; }
.tw-seg label:has(input:focus-visible),
.tw-history label:has(input:focus-visible) {
  outline: 3px solid var(--body-text-color); outline-offset: -3px; }
.tw-card button:focus-visible, .tw-card textarea:focus-visible,
.tw-card input:not([type=radio]):focus-visible,
.tw-mode:focus-visible, .tw-bar a:focus-visible {
  outline: 3px solid var(--body-text-color) !important;
  outline-offset: -3px; }
.tw-card input[type=range]:focus-visible { outline-offset: 3px; }
.tw-batch { margin: 0 0 10px; font-weight: 600; }
.tw-help { font-size: .875rem; }
.tw-caveat { opacity: .85; }
.tw-history label { width: 100%; justify-content: flex-start;
  border: none !important; background: transparent !important;
  box-shadow: none !important; border-radius: 0 !important;
  padding: 7px 10px !important; overflow-wrap: anywhere; }
.tw-history label:hover { background: var(--background-fill-secondary)
  !important; }
.tw-history label.selected { background: var(--background-fill-secondary)
  !important; font-weight: 600; }
.tw-history .wrap { flex-direction: column; gap: 2px; }
.tw-chip { display: inline-flex; align-items: center; min-height: 30px;
  box-sizing: border-box; padding: 0 10px;
  border: 1px solid var(--border-color-primary);
  font-family: var(--font-mono); font-size: .875rem; }
.tw-chip::before { content: ""; display: inline-block; width: 7px;
  height: 7px; flex: none; border-radius: 50%; margin-right: 6px;
  background: #30a46c; }
.tw-chip.off::before { background: #f5a623; }
.tw-chip.opt::before { background: #8a8079; }
.tw-path code { overflow-wrap: anywhere; }
.tw-verdict { --tw-c: #30a46c; border-left: 5px solid var(--tw-c);
  background: color-mix(in srgb, var(--tw-c) 13%, transparent);
  padding: 14px 18px; }
.tw-verdict h2 { margin: 0 0 4px; font-size: 1.3rem; }
.tw-verdict p { margin: 4px 0 0; }
.tw-clean { --tw-c: #30a46c; }
.tw-partial { --tw-c: #3e63dd; }
.tw-residual { --tw-c: #f5a623; }
.tw-error { --tw-c: #e5484d; }
.tw-meta { opacity: .85; overflow-wrap: anywhere; }
.tw-findings h3 { margin: 16px 0 6px; font-family: var(--font-mono);
  font-size: .875rem; letter-spacing: .1em; text-transform: uppercase; }
.tw-findings .tw-note { opacity: .8; font-size: .9em; margin: 0; }
.tw-group ul { list-style: none; margin: 0; padding: 0; }
.tw-group li { margin: 4px 0; padding: 6px 10px;
  border-left: 3px solid var(--tw-c); overflow-wrap: anywhere;
  background: color-mix(in srgb, var(--tw-c) 9%, transparent);
  font-family: var(--font-mono); font-size: .88em; }
.tw-count { font-weight: normal; }
.tw-empty { display: flex; flex-direction: column; align-items: center;
  justify-content: center; min-height: 64vh; padding: 24px;
  border: 1px dashed var(--border-color-primary); }
.tw-empty h2 { margin: 0 0 10px; font-size: 1.3rem; }
.tw-empty ol { max-width: 28rem; margin: 0; }
.tw-art { position: relative; width: 130px; height: 96px;
  margin-bottom: 18px; }
.tw-art i { position: absolute; width: 74px; height: 74px;
  border: 1px solid var(--border-color-primary);
  background: var(--background-fill-secondary); }
.tw-art i:nth-child(1) { left: 2px; top: 14px; transform: rotate(-6deg); }
.tw-art i:nth-child(2) { left: 26px; top: 2px; }
.tw-art i:nth-child(3) { left: 50px; top: 12px; transform: rotate(5deg);
  border-color: var(--color-accent);
  background: color-mix(in srgb, var(--color-accent) 22%,
    var(--background-fill-secondary)); }
"""
GOLD = gr.themes.Color(
    c50="#faf6e8", c100="#f3ead0", c200="#e8d6a0", c300="#dcc277",
    c400="#cfb05c", c500="#c4a44a", c600="#a68a38", c700="#86702d",
    c800="#665523", c900="#4a3e1a", c950="#2e2711", name="redcrew-gold")
ASH = gr.themes.Color(
    c50="#f6f2eb", c100="#ece6dc", c200="#d9d0c4", c300="#b3a89c",
    c400="#8a8079", c500="#6b625c", c600="#4a4240", c700="#2a2222",
    c800="#1a1313", c900="#0c0808", c950="#060404", name="redcrew-ash")
TEXT_SIZE = gr.themes.Size(
    name="text_tracewipe", xxs="14px", xs="14px", sm="14px", md="16px",
    lg="20px", xl="24px", xxl="28px")
THEME = gr.themes.Base(
    primary_hue=GOLD, secondary_hue=GOLD, neutral_hue=ASH,
    text_size=TEXT_SIZE,
    radius_size=gr.themes.sizes.radius_none,
    font=["system-ui", "Segoe UI", "Helvetica", "Arial", "sans-serif"],
    font_mono=["JetBrains Mono", "Cascadia Mono", "Consolas",
               "ui-monospace", "monospace"],
).set(
    body_background_fill="*neutral_50",
    background_fill_primary="#fbf9f5",
    background_fill_secondary="*neutral_100",
    block_background_fill="#fbf9f5",
    border_color_primary="*neutral_200",
    body_text_color="*neutral_950",
    body_text_color_subdued="*neutral_500",
    color_accent="*primary_500",
    link_text_color="*primary_800",
    link_text_color_hover="*primary_900",
    link_text_color_visited="*primary_800",
    link_text_color_active="*primary_800",
    body_background_fill_dark="*neutral_950",
    background_fill_primary_dark="*neutral_950",
    background_fill_secondary_dark="*neutral_900",
    block_background_fill_dark="*neutral_900",
    border_color_primary_dark="rgba(246, 242, 235, .12)",
    body_text_color_dark="*neutral_50",
    body_text_color_subdued_dark="*neutral_300",
    input_placeholder_color="*body_text_color_subdued",
    input_placeholder_color_dark="*body_text_color_subdued",
    button_primary_background_fill="*primary_500",
    button_primary_background_fill_hover="*primary_400",
    button_primary_text_color="*neutral_950",
    button_primary_background_fill_dark="*primary_500",
    button_primary_background_fill_hover_dark="*primary_400",
    button_primary_text_color_dark="*neutral_950",
)

log = logging.getLogger("tracewipe")


class SameOrigin:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive,
                       send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        opened = (scope["path"] == "/"
                  and headers.get("sec-fetch-mode") == "navigate"
                  and headers.get("sec-fetch-dest") == "document")
        outside = (headers.get("sec-fetch-site", "none")
                   not in ("same-origin", "none") and not opened)
        remote = re.search("/file=https?:", scope["path"], re.I)
        if outside or remote or (
                origin is not None and urlsplit(origin).netloc.lower()
                != headers.get("host", "").lower()):
            refused = PlainTextResponse("Cross-site request refused", 403)
            await refused(scope, receive, send)
            return

        async def send_unframed(message: Message) -> None:
            if message["type"] == "http.response.start":
                added = MutableHeaders(scope=message)
                added["X-Frame-Options"] = "DENY"
                added["Content-Security-Policy"] = "frame-ancestors 'none'"
            await send(message)

        await self.app(scope, receive, send_unframed)


class UploadLimit:
    def __init__(self, app: ASGIApp, engine: pipeline.Engine) -> None:
        self.app = app
        self.engine = engine
        self.incoming = 0

    async def __call__(self, scope: Scope, receive: Receive,
                       send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        chunked = "transfer-encoding" in headers
        if (scope["method"] != "POST"
                or not scope["path"].rstrip("/").endswith("/upload")):
            length = "" if chunked else headers.get("content-length", "0")
            if not length.isdecimal():
                refused = PlainTextResponse("Request size missing", 411)
                await refused(scope, receive, send)
            elif int(length) > MAX_REQUEST:
                refused = PlainTextResponse("Request is too large", 413)
                await refused(scope, receive, send)
            else:
                await self.app(scope, receive, send)
            return
        length = "" if chunked else headers.get("content-length", "")
        if not length.isdecimal():
            refused = PlainTextResponse("Upload size missing", 411)
            await refused(scope, receive, send)
            return
        size = int(length)
        if not pipeline.make_room(self.engine, self.incoming + size):
            refused = PlainTextResponse(pipeline.storage_full(), 413)
            await refused(scope, receive, send)
            return
        self.incoming += size
        try:
            await self.app(scope, receive, send)
        finally:
            self.incoming -= size


def md_escape(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()<>#+!|~$])", r"\\\1", text)


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def fmt_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    size = n / 1024
    for unit in ("KB", "MB"):
        if size < 1024:
            return f"{size:,.1f} {unit}"
        size /= 1024
    return f"{size:,.1f} GB"


def header_html(engine: pipeline.Engine) -> str:
    optional = ("opt", "optional, not installed: see Getting started",
                "not installed")
    extras = [("watermarks-remover", engine.repo is not None,
               ("off", "not loaded: provenance checks are off",
                "not loaded")),
              ("SD watermark decoder", detect.HAS_IMWATERMARK, optional),
              ("exiftool", shutil.which("exiftool") is not None, optional)]
    chips = "".join(
        f'<span class="tw-chip {cls}" title="{title}">{name}: '
        f"{state}</span>"
        for name, ok, missing in extras
        for cls, title, state in [
            ("on", "installed", "ready") if ok else missing])
    return (
        '<div class="tw-top"><div class="tw-brand">'
        '<a class="tw-rc" href="https://redcrew.ai" target="_blank" '
        f'rel="noopener">{RC_MARK}<span><span class="tw-rc-red">Red</span>'
        "Crew</span></a>"
        f'<div class="tw-name">{LOGO}<h1>TraceWipe</h1></div>'
        "<p>Strip metadata, provenance marks and hidden characters, "
        "then check the result</p></div>"
        f'<div class="tw-status">{chips}</div></div>')


def banner(tone: str, head: str, body: str, extra: str = "") -> str:
    return (f'<div class="tw-verdict tw-{tone}"><h2>{ICONS[tone]} '
            f"{esc(head)}</h2>"
            f"<p>{esc(body)}</p>{extra}</div>")


def verdict(r: pipeline.Result) -> tuple[str, str]:
    removed = terminal.count_lines(r.removed)
    lost = clean_image.split_notes(r.unchecked)[1]
    if r.status == "partial" and lost:
        others = ("" if len(r.unchecked) == len(lost) else
                  " Also open the other parts listed under Not checked and "
                  "check them yourself.")
        first = lost[0].partition(".")[0]
        return (f"Partly checked: {first[0].lower()}{first[1:]}",
                f"{removed} item(s) removed. Keep the original, because the "
                f"other pages or frames are not in the copy.{others}")
    if r.status == "partial":
        return (f"Partly checked: {terminal.count_lines(r.unchecked)} item(s) "
                f"could not be inspected",
                f"{removed} item(s) removed. Open the parts listed under Not "
                f"checked and check them yourself before you share the file.")
    if r.status == "residual":
        return (f"Residual data: {terminal.count_lines(r.after)} item(s) "
                f"still detectable",
                f"{removed} item(s) removed. The items under Still present "
                f"are in the copy. If you do not want to share them, remove "
                f"them in the program that made the file, then clean it "
                f"again." + "".join(f" {line}." for line in lost))
    head = ("Clean: no metadata or provenance records found"
            if r.kind == "image" else "Clean: nothing detectable remains")
    return head, (f"{removed} item(s) removed and the saved file was "
                  f"checked again." if removed else
                  "TraceWipe found nothing to remove in the original.")


def summary_html(r: pipeline.Result) -> str:
    head, body = verdict(r)
    delta = (round((r.output_bytes / r.input_bytes - 1) * 100)
             if r.input_bytes else 0)
    unchanged = "" if r.changed else " \u00b7 file unchanged"
    meta = (f'<p class="tw-meta"><b>{esc(r.name)}</b> \u00b7 '
            f"{esc(r.label)} \u00b7 {fmt_bytes(r.input_bytes)} "
            f"\u2192 {fmt_bytes(r.output_bytes)} ({delta:+d}%) \u00b7 "
            f"{r.elapsed_ms / 1000:.2f} s{unchanged}</p>"
            f'<p class="tw-meta tw-path">Saved to '
            f"<code>{esc(str(r.saved))}</code></p>"
            + "".join(f'<p class="tw-meta">Note: {esc(n)}</p>'
                      for n in r.notes) +
            f'<p class="tw-caveat">{esc(r.limits)}</p>')
    return banner(r.status, head, body, meta)


def findings_html(r: pipeline.Result) -> str:
    items = {"residual": r.after, "partial": r.unchecked,
             "clean": r.removed}
    parts = ['<div class="tw-findings"><p class="tw-note">Checked again on '
             "the saved file.</p>"]
    for tone, title in GROUPS:
        if items[tone]:
            rows = "".join(f"<li>{esc(line)}</li>"
                           for line in items[tone])
            parts.append(
                f'<section class="tw-group tw-{tone}"><h3>{ICONS[tone]} '
                f'{title} <span class="tw-count">'
                f'({terminal.count_lines(items[tone])})'
                f"</span></h3><ul>{rows}</ul></section>")
    if not any(items.values()):
        parts.append("<p>TraceWipe found nothing to remove in the "
                     "original.</p>")
    return "".join(parts) + "</div>"


def layers_md(r: pipeline.Result) -> str:
    ran = [name for name, ok in r.layers if ok]
    skipped = [name for name, ok in r.layers if not ok]
    parts = ["**Ran:** " + " \u00b7 ".join(ran)]
    if skipped:
        parts.append("**Not run:** " + " \u00b7 ".join(skipped) + ". "
                     "Optional components missing from this setup are "
                     "marked in the header; a check that failed is listed "
                     "under Not checked.")
    if r.notes:
        parts.append("\n".join(f"- {md_escape(n)}" for n in r.notes))
    return "\n\n".join(parts)


def highlighted(segments: Iterable[dict[str, str]]
                ) -> list[tuple[str, str | None]]:
    out: list[tuple[str, str | None]] = []
    for s in segments:
        if "text" in s:
            out.append((s["text"], None))
        elif re.match(r"(CYRILLIC|GREEK)", s["name"]):
            out.append((s["char"], "look-alike"))
        else:
            label = ABBR.get(s["name"], s["code"].replace("U+", ""))
            out.append((f"\u27e8{label}\u27e9", s["action"]))
            if s["to"] == "\n":
                out.append(("\n", None))
    return out


def _details(r: pipeline.Result) -> list[Any]:
    return [gr.update(value=findings_html(r), visible=True),
            gr.update(visible=True),
            gr.update(value=[list(f) for f in r.facts]),
            gr.update(value=layers_md(r))]


def render(entry: dict[str, Any] | None) -> list[Any]:
    hide = gr.update(visible=False)
    blank = [hide, hide, hide, gr.update(), gr.update(), hide, hide,
             gr.update(), gr.update()]
    if entry is None:
        return [gr.update(value=EMPTY), *blank]
    r: pipeline.Result | None = entry["result"]
    if r is None:
        msg = banner("error", f"Failed: could not clean {entry['name']}",
                     entry["error"])
        return [gr.update(value=msg), *blank]
    if not r.download.is_file():
        msg = (summary_html(r) + "<p>The preview and download copies for "
               "this result have expired. The cleaned file is still in the "
               "output folder.</p>")
        return [gr.update(value=msg), hide, hide, hide, gr.update(),
                gr.update(), *_details(r)]
    image = r.preview is not None and all(p.is_file() for p in r.preview)
    text = r.segments is not None
    return [
        gr.update(value=summary_html(r)),
        gr.update(value=str(r.download), visible=True),
        gr.update(value=tuple(str(p) for p in r.preview) if image else None,
                  visible=image),
        gr.update(visible=text),
        gr.update(value=highlighted(r.segments) if text else None),
        gr.update(value=r.cleaned_text if text else ""),
        *_details(r),
    ]


def _state(entry: dict[str, Any]) -> str:
    return entry["result"].status if entry["result"] else "error"


def batch_html(entries: list[dict[str, Any]]) -> str:
    counts = Counter(map(_state, entries))
    parts = ", ".join(f"{counts[state]} {word}"
                      for state, word in BATCH_WORDS.items() if counts[state])
    return f'<p class="tw-batch">{len(entries)} files: {parts}</p>'


def show(history: list[dict[str, Any]], index: int) -> list[Any]:
    choices = [(e["title"], i) for i, e in enumerate(history)]
    picker = gr.update(choices=choices, value=index,
                       label=f"Queue ({len(history)})")
    return [history, picker, *render(history[index])]


def _entry(name: str, result: pipeline.Result | None,
           error: str | None) -> dict[str, Any]:
    if result is None:
        title = f"\u274c Failed: {name}"
    elif result.status == "partial":
        lost = clean_image.split_notes(result.unchecked)[1]
        what = ("pages missing" if lost
                else f"{terminal.count_lines(result.unchecked)} not checked")
        title = f"\u2754 Partly checked: {name} ({what})"
    elif result.clean:
        title = f"\u2705 Clean: {name}"
    else:
        title = (f"\u26a0 Residual data: {name} "
                 f"({terminal.count_lines(result.after)} left)")
    return {"name": name, "title": title, "result": result, "error": error}


def warn(message: str) -> None:
    gr.Warning(html.escape(message))


def _attempt(name: str,
             clean: Callable[[], pipeline.Result]) -> dict[str, Any]:
    try:
        return _entry(name, clean(), None)
    except pipeline.InputError as e:
        warn(f"{name}: {e}")
        return _entry(name, None, str(e))
    except Exception:
        log.exception("failed processing %s", name)
        warn(f"{name}: unexpected error, see the server log")
        return _entry(name, None, "Unexpected error; see the server log.")


def _clean_one(engine: pipeline.Engine, path: Path, name: str, fmt: str,
               quality: int) -> dict[str, Any]:
    return _attempt(name, lambda: pipeline.clean_file(engine, path, name, fmt,
                                                      quality))


def run_files(engine: pipeline.Engine, files: list[str] | None,
              pasted: str | None, fmt: str, quality: float,
              history: list[dict[str, Any]],
              progress: gr.Progress) -> list[Any]:
    items = [(Path(f), Path(f).name) for f in files or []]
    if pasted:
        items.append((Path(pasted), "pasted-image.png"))
    if not items:
        raise gr.Error("Add a file first: drop it, browse, or paste an "
                       "image.")
    for path, name in progress.tqdm(items, desc="Cleaning"):
        history = history + [_clean_one(engine, path, name, fmt,
                                        int(quality))]
    history = history[-max(MAX_HISTORY, len(items)):]
    new = history[-len(items):]
    worst = max(new, key=lambda e: list(BATCH_WORDS).index(_state(e)))
    out = show(history, len(history) - len(new) + new.index(worst))
    if len(items) > 1:
        out[2]["value"] = batch_html(new) + out[2]["value"]
    return out


def run_text(engine: pipeline.Engine, text: str,
             history: list[dict[str, Any]]) -> list[Any]:
    entry = _attempt("Pasted text",
                     lambda: pipeline.clean_text(engine, text))
    history = (history + [entry])[-MAX_HISTORY:]
    return show(history, len(history) - 1)


def set_folder(engine: pipeline.Engine, value: str) -> str:
    if value.strip() == str(engine.output_dir):
        return value.strip()
    try:
        return str(pipeline.set_output_dir(engine, value))
    except pipeline.InputError as e:
        warn(str(e))
        return str(engine.output_dir)


def pick_folder(start: Path) -> str | None:
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-c", PICK_FOLDER,
             str(start)],
            capture_output=True, text=True, encoding="utf-8", check=False)
    except OSError as e:
        done = subprocess.CompletedProcess([], 1, "", str(e))
    if done.returncode != 0:
        log.warning("folder dialog failed: %s", done.stderr.strip())
        warn("Could not open a folder dialog here. Type the folder path "
             "instead.")
        return None
    return done.stdout.strip() or None


def browse_folder(engine: pipeline.Engine) -> str:
    chosen = pick_folder(engine.output_dir)
    if chosen is None:
        return str(engine.output_dir)
    return set_folder(engine, chosen)


def clear_queue() -> list[Any]:
    picker = gr.update(choices=[], value=None, label="Queue (0)")
    return [[], picker, *render(None)]


def pick(history: list[dict[str, Any]], index: int | None) -> list[Any]:
    if index is None or not 0 <= index < len(history):
        return render(None)
    return render(history[index])


def build_app(engine: pipeline.Engine,
              allow_folder: bool = False) -> gr.Blocks:
    with gr.Blocks(title="TraceWipe", analytics_enabled=False,
                   fill_width=True, delete_cache=CACHE_POLICY) as demo:
        history = gr.State([])
        with gr.Column(elem_classes="tw-bar"):
            with gr.Row(elem_classes="tw-head"):
                gr.HTML(header_html(engine))
                mode = gr.Button("Light or dark", scale=0, size="sm",
                                 elem_classes="tw-mode")
            gr.HTML(NOTES)
        with gr.Row(equal_height=False):
            with gr.Column(scale=0, min_width=380,
                           elem_classes="tw-side"):
                with gr.Column(elem_classes="tw-card"):
                    with gr.Tabs():
                        with gr.Tab("Files"):
                            files = gr.File(
                                file_count="multiple", type="filepath",
                                label="Images, PDF, DOCX/XLSX/PPTX or text "
                                      "files")
                            with gr.Accordion("Paste an image (Ctrl+V)",
                                              open=False):
                                pasted = gr.Image(sources=["clipboard"],
                                                  type="filepath",
                                                  format="png",
                                                  label="Pasted image")
                        with gr.Tab("Paste text"):
                            text = gr.Textbox(
                                lines=10, label="Text to clean",
                                placeholder="Paste text here. Zero-width "
                                            "characters, direction marks, "
                                            "odd spaces and look-alike "
                                            "letters are found and "
                                            "removed.")
                            go_text = gr.Button("Clean text",
                                                variant="primary")
                    fmt = gr.Radio(FORMAT_CHOICES, value="same",
                                   label="Image output",
                                   elem_classes="tw-seg")
                    quality = gr.Slider(40, 100, value=95, step=1,
                                        label="Quality")
                    gr.Markdown("PNG output is lossless. JPEG and WebP are "
                                "compressed once, at the quality set here.",
                                elem_classes="tw-help")
                    folder = gr.Textbox(
                        value=str(engine.output_dir), label="Output folder",
                        max_lines=1, interactive=allow_folder,
                        info=("Press Enter or Tab to apply, or choose with "
                              "Browse."
                              if allow_folder else
                              "Set with --output-dir when the server "
                              "starts."))
                    with gr.Row(visible=allow_folder and HAS_TK):
                        browse = gr.Button("Browse…", size="sm",
                                           variant="secondary", scale=0,
                                           min_width=90)
                with gr.Column(elem_classes="tw-card"):
                    picker = gr.Radio(
                        label="Queue (0)", choices=[], interactive=True,
                        info="Items are processed one at a time.",
                        elem_classes="tw-history")
                    with gr.Row():
                        clear = gr.Button("Clear", size="sm",
                                          variant="secondary", scale=0,
                                          min_width=90)
            with gr.Column(scale=1):
                summary = gr.HTML(EMPTY)
                download = gr.File(label="Cleaned file", interactive=False,
                                   visible=False)
                slider = gr.ImageSlider(
                    label="Before \u27f7 After (drag the handle)",
                    type="filepath", interactive=False, visible=False,
                    buttons=["fullscreen"])
                with gr.Row(visible=False) as text_row:
                    before_text = gr.HighlightedText(
                        label="Before: hidden and replaced characters",
                        color_map=COLORS, combine_adjacent=False,
                        show_legend=True, interactive=False,
                        elem_classes="tw-marks")
                    after_text = gr.Textbox(label="After", lines=4,
                                            max_lines=20, interactive=False,
                                            buttons=["copy"])
                findings = gr.HTML(visible=False)
                with gr.Accordion("Technical details", open=False,
                                  visible=False) as details:
                    facts = gr.Dataframe(
                        headers=["Property", "Before", "After"],
                        interactive=False, wrap=True, label="Properties")
                    layers = gr.Markdown()
        view = [summary, download, slider, text_row, before_text,
                after_text, findings, details, facts, layers]

        outputs = [history, picker, *view]

        def on_files(f: list[str] | None, fm: str, q: float,
                     h: list[dict[str, Any]],
                     progress: gr.Progress = gr.Progress()) -> list[Any]:
            return run_files(engine, f, None, fm, q, h, progress)

        def on_pasted(p: str | None, fm: str, q: float,
                      h: list[dict[str, Any]],
                      progress: gr.Progress = gr.Progress()) -> list[Any]:
            if not p:
                return [h] + [gr.update()] * (len(outputs) - 1)
            return run_files(engine, None, p, fm, q, h, progress)

        def on_text(t: str, h: list[dict[str, Any]]) -> list[Any]:
            return run_text(engine, t, h)

        def lock_files() -> dict[str, Any]:
            return gr.update(interactive=False)

        def unlock_files() -> dict[str, Any]:
            return gr.update(value=None, interactive=True)

        def on_format(f: str) -> dict[str, Any]:
            return gr.update(visible=f != "png")

        fmt.change(on_format, fmt, quality)
        files.upload(lock_files, None, files, queue=False).then(
            on_files, [files, fmt, quality, history], outputs,
            **ONE_AT_A_TIME).then(unlock_files, None, files)
        pasted.change(on_pasted, [pasted, fmt, quality, history], outputs,
                      **ONE_AT_A_TIME)
        go_text.click(on_text, [text, history], outputs, **ONE_AT_A_TIME)
        clear.click(clear_queue, None, outputs)
        mode.click(None, js=TOGGLE_DARK)
        if allow_folder:
            def on_folder(v: str) -> str:
                return set_folder(engine, v)

            def on_browse() -> str:
                return browse_folder(engine)

            gr.on([folder.submit, folder.blur], on_folder, folder, folder,
                  api_name="set_folder", concurrency_limit=None)
            browse.click(on_browse, None, folder, api_name="browse_folder",
                         concurrency_limit=None)
        picker.input(pick, [history, picker], view)
    return demo


def listen_address(host: str) -> tuple[str, bool]:
    name = host.strip("[]").lower() or "127.0.0.1"
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return name, name == "localhost"
    return f"[{ip}]" if ip.version == 6 else str(ip), ip.is_loopback


def options() -> argparse.Namespace:
    ap = terminal.Parser(
        prog="tracewipe-web",
        description="Web interface for cleaning images, documents and "
                    "text.")
    ap.add_argument("--host", default="127.0.0.1", metavar="ADDR",
                    help="address to listen on (default: 127.0.0.1, this "
                         "computer only). Any other address asks for the "
                         "password printed when the server starts.")
    ap.add_argument("--port", default=8765, metavar="N",
                    type=terminal.whole_number(1, 65535),
                    help="port to listen on (default: 8765)")
    ap.add_argument("-o", "--output-dir", type=Path, metavar="FOLDER",
                    default=Path.cwd() / "output",
                    help="folder for cleaned copies (default: output in the "
                         "current folder)")
    ap.add_argument("--no-browser", action="store_true",
                    help="do not open the interface in a browser")
    ap.add_common()
    args = ap.parse_args()
    if listen_address(args.host)[0] == "[::]":
        ap.error("--host :: is not supported. Use 0.0.0.0 to listen on "
                 "every IPv4 address of this computer.")
    if args.output_dir.exists() and not args.output_dir.is_dir():
        ap.error(f"--output-dir is not a folder: {args.output_dir}")
    return args


def wait(demo: gr.Blocks) -> None:
    try:
        while demo.is_running:
            time.sleep(0.1)
    except KeyboardInterrupt:
        demo.close(verbose=False)


def serve(demo: gr.Blocks, engine: pipeline.Engine, address: str, port: int,
          login: tuple[str, str] | None, settings: dict[str, Any]) -> None:
    screen = terminal.open_screen()
    if screen is None:
        if login:
            print(f"Sign in as {login[0]} with the password {login[1]}")
        print("Press Ctrl+C to stop the server.", flush=True)
        demo.launch(**settings)
        return
    screen.title("web")
    with screen.busy("Starting the server"):
        demo.launch(quiet=True, prevent_thread_lock=True, **settings)
    facts = [("Address", [f"http://{address}:{port}/"]),
             ("Output folder", [str(engine.output_dir)])]
    if login:
        facts += [("User name", [login[0]]), ("Password", [login[1]])]
    screen.facts(facts)
    screen.line()
    screen.line("Press Ctrl+C to stop the server.", "dim")
    wait(demo)
    screen.line("Stopped.", "dim")


@terminal.interruptible
def main() -> int:
    detect.use_utf8_stdout()
    args = options()
    address, local = listen_address(args.host)
    logging.basicConfig(level=logging.WARNING)
    engine = pipeline.load_engine(args.output_dir, args.repo)
    pipeline.start_pruning(engine)
    if engine.repo is None:
        log.warning("%s; continuing without the provenance layer",
                    engine.repo_info)
    os.environ["GRADIO_TEMP_DIR"] = str(engine.uploads)
    gr.set_static_paths([FONTS])
    guard = [Middleware(SameOrigin), Middleware(UploadLimit, engine=engine)]
    login = None
    if local:
        guard.insert(0, Middleware(TrustedHostMiddleware,
                                   allowed_hosts=[*LOCAL_NAMES, address]))
    else:
        login = (USER_NAME, secrets.token_urlsafe(18))
    demo = build_app(engine, allow_folder=local)
    demo.queue(default_concurrency_limit=1, max_size=MAX_WAITING)
    settings = {
        "server_name": address, "server_port": args.port,
        "inbrowser": not args.no_browser,
        "max_file_size": pipeline.MAX_UPLOAD, "show_error": False,
        "footer_links": [], "run_history": False, "theme": THEME,
        "css": CSS, "js": ON_LOAD,
        "favicon_path": str(FAVICON), "auth": login,
        "app_kwargs": {"middleware": guard}}
    try:
        serve(demo, engine, address, args.port, login, settings)
    except OSError as e:
        if not str(e).startswith("Cannot find empty port"):
            raise
        return terminal.fail(
            f"cannot listen on {address} port {args.port}. The port may be "
            f"in use, or the address may not belong to this computer. Try "
            f"another --port or --host.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
