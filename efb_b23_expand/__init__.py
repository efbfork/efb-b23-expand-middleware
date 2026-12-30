"""EFB middleware that expands Bilibili short links (b23.tv).

b23.tv links stop working after a while (a month to a year), so links in
chat history turn into 404s. This middleware resolves each short link when
the message arrives and puts the full bilibili.com URL in its place. The
sharer's tracking parameters are removed from every bilibili.com link,
whether it came from a short link or was shared in full.
"""

from __future__ import annotations

import logging
import re
import threading
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Mapping
from typing import override
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ehforwarderbot import Message, coordinator
from ehforwarderbot.chat import Chat, ChatMember
from ehforwarderbot.message import LinkAttribute, Substitutions
from ehforwarderbot.middleware import Middleware
from ehforwarderbot.types import InstanceID, ModuleID

__version__ = "0.2.0"

log = logging.getLogger(__name__)

SHORT_LINK_RE = re.compile(
    r"(?:https?://)?(?:b23\.tv|bili2233\.cn)/[0-9A-Za-z]+(?![0-9A-Za-z/])"
)

# One pass finds both kinds; the named group says which one matched.
# Trailing sentence punctuation is trimmed off full links afterwards.
LINK_RE = re.compile(
    rf"(?P<short>{SHORT_LINK_RE.pattern})"
    r"|(?P<full>https?://(?:[\w-]+\.)*bilibili\.com(?:/[!-~]*)?)"
)
TRAILING_PUNCT = ".,;:!?)]}>'\""
# Cheap substring test so messages without any Bilibili link skip the regex.
LINK_HOSTS = ("bilibili.com", "b23.tv", "bili2233.cn")


def _may_have_link(text: str) -> bool:
    return any(host in text for host in LINK_HOSTS)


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
    @override
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def clean_url(url: str) -> str:
    """Drop tracking query parameters from a bilibili.com URL."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not (host == "bilibili.com" or host.endswith(".bilibili.com")):
        return url
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    query = [
        (k, v)
        for k, v in pairs
        if k not in TRACKING_PARAMS
        and not k.startswith(TRACKING_PREFIXES)
        and not (k == "p" and v == "1")
    ]
    if len(query) == len(pairs):
        return url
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
    middleware_id = ModuleID("b23.expand")
    middleware_name = "Bilibili Short Link Expander"
    __version__ = __version__

    def __init__(self, instance_id: InstanceID | None = None) -> None:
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

    def _rewrite_link(self, link: str, short: bool) -> str | None:
        """Return the replacement for one link, or None to leave it alone."""
        if short:
            return self._expand(link)
        cleaned = clean_url(link)
        return cleaned if cleaned != link else None

    @override
    def process_message(self, message: Message) -> Message | None:
        if message.deliver_to is not coordinator.master:
            return message
        try:
            if message.text and _may_have_link(message.text):
                self._rewrite_text(message)
            attrs = message.attributes
            if (
                isinstance(attrs, LinkAttribute)
                and attrs.url
                and _may_have_link(attrs.url)
            ):
                m = LINK_RE.fullmatch(attrs.url)
                if m:
                    new = self._rewrite_link(
                        attrs.url, short=m.group("short") is not None
                    )
                    attrs.url = new or attrs.url
        except Exception:
            log.exception("Failed to expand short links in message %s", message.uid)
        return message

    def _rewrite_text(self, message: Message) -> None:
        text = message.text
        subs: Mapping[tuple[int, int], Chat | ChatMember] = message.substitutions or {}
        # Never touch a link that overlaps an @-mention range.
        replacements: list[tuple[int, int, str]] = []
        for m in LINK_RE.finditer(text):
            short = m.group("short") is not None
            link = m.group(0) if short else m.group(0).rstrip(TRAILING_PUNCT)
            start, end = m.start(), m.start() + len(link)
            if any(a < end and start < b for a, b in subs):
                continue
            new = self._rewrite_link(link, short)
            if new:
                replacements.append((start, end, new))
        if not replacements:
            return

        out: list[str] = []
        pos = 0
        shifts: list[tuple[int, int]] = []
        for start, end, full in replacements:
            out.append(text[pos:start])
            out.append(full)
            shifts.append((end, len(full) - (end - start)))
            pos = end
        out.append(text[pos:])
        message.text = "".join(out)

        if subs:
            moved: dict[tuple[int, int], Chat | ChatMember] = {}
            for (a, b), chat in subs.items():
                d = sum(delta for end, delta in shifts if end <= a)
                moved[(a + d, b + d)] = chat
            message.substitutions = Substitutions(moved)
