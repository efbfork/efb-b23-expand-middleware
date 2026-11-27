"""EFB middleware that expands Bilibili short links (b23.tv).

b23.tv links stop working after a while (a month to a year), so links in
chat history turn into 404s. This middleware resolves each short link when
the message arrives and puts the full bilibili.com URL in its place, with
the sharer's tracking parameters removed.
"""

from __future__ import annotations

import logging
import re
import threading
import urllib.error
import urllib.request
from collections import OrderedDict
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ehforwarderbot import Message, coordinator
from ehforwarderbot.message import LinkAttribute, Substitutions
from ehforwarderbot.middleware import Middleware
from ehforwarderbot.types import InstanceID

__version__ = "0.1.0"

log = logging.getLogger(__name__)

SHORT_LINK_RE = re.compile(
    r"(?:https?://)?(?:b23\.tv|bili2233\.cn)/[0-9A-Za-z]+(?![0-9A-Za-z/])"
)

TIMEOUT_SECONDS = 5.0
MAX_HOPS = 3
CACHE_SIZE = 2048

# Query parameters on bilibili.com share links that only identify the
# sharer, their device or the share session.
TRACKING_PARAMS = frozenset(
    {
        "buvid",
        "mid",
        "up_id",
        "plat_id",
        "timestamp",
        "unique_k",
        "spmid",
        "is_story_h5",
        "vd_source",
        "bbid",
        "ts",
        "seid",
        "msource",
        "launch_id",
        "session_id",
        "visit_id",
        "-Arouter",
        "bsource",
    }
)
TRACKING_PREFIXES = ("share_", "spm_", "from_")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def clean_url(url: str) -> str:
    """Drop tracking query parameters from a bilibili.com URL."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not (host == "bilibili.com" or host.endswith(".bilibili.com")):
        return url
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k not in TRACKING_PARAMS
        and not k.startswith(TRACKING_PREFIXES)
        and not (k == "p" and v == "1")
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _location(url: str) -> str | None:
    """Return the redirect target of ``url``, or None if it does not redirect."""
    req = urllib.request.Request(url, method="GET")
    try:
        with _opener.open(req, timeout=TIMEOUT_SECONDS):
            return None
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            return e.headers.get("Location")
        return None


def resolve(short: str) -> str | None:
    """Resolve a b23.tv short link to its cleaned target URL."""
    url = short if short.startswith(("http://", "https://")) else "https://" + short
    for _ in range(MAX_HOPS):
        target = _location(url)
        if not target:
            return None
        url = target
        if not SHORT_LINK_RE.fullmatch(url):
            return clean_url(url)
    return None


class B23ExpandMiddleware(Middleware):
    middleware_id = "b23.expand"
    middleware_name = "Bilibili Short Link Expander"
    __version__ = __version__

    def __init__(self, instance_id: InstanceID | None = None):
        super().__init__(instance_id)
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    def _expand(self, short: str) -> str | None:
        key = short.split("://", 1)[-1]
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        try:
            full = resolve(short)
        except Exception as e:  # noqa: BLE001 - network trouble must never block delivery
            log.warning("Could not expand %s: %r", short, e)
            return None
        if full:
            with self._lock:
                self._cache[key] = full
                while len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)
        return full

    def process_message(self, message: Message) -> Message | None:
        if message.deliver_to is not coordinator.master:
            return message
        try:
            if message.text:
                self._rewrite_text(message)
            attrs = message.attributes
            if (
                isinstance(attrs, LinkAttribute)
                and attrs.url
                and SHORT_LINK_RE.fullmatch(attrs.url)
            ):
                attrs.url = self._expand(attrs.url) or attrs.url
        except Exception:
            log.exception("Failed to expand short links in message %s", message.uid)
        return message

    def _rewrite_text(self, message: Message) -> None:
        text = message.text
        subs = message.substitutions or {}
        # Never touch a link that overlaps an @-mention range.
        spans = [
            m
            for m in SHORT_LINK_RE.finditer(text)
            if not any(a < m.end() and m.start() < b for a, b in subs)
        ]
        if not spans:
            return
        replacements: list[tuple[int, int, str]] = []
        for m in spans:
            full = self._expand(m.group(0))
            if full:
                replacements.append((m.start(), m.end(), full))
        if not replacements:
            return

        out, pos, shifts = [], 0, []
        for start, end, full in replacements:
            out.append(text[pos:start])
            out.append(full)
            shifts.append((end, len(full) - (end - start)))
            pos = end
        out.append(text[pos:])
        message.text = "".join(out)

        if subs:
            moved: dict[tuple[int, int], object] = {}
            for (a, b), chat in subs.items():
                d = sum(delta for end, delta in shifts if end <= a)
                moved[(a + d, b + d)] = chat
            message.substitutions = Substitutions(moved)
