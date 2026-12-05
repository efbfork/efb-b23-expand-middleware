from unittest import mock

import pytest
from ehforwarderbot import Message, coordinator
from ehforwarderbot.chat import ChatMember, PrivateChat
from ehforwarderbot.message import LinkAttribute, Substitutions

import efb_b23_expand as mod

FULL = "https://www.bilibili.com/video/BV1Mt1tzoEkZ"
REDIRECT = (
    FULL + "?buvid=XX5&from_spmid=default-value&is_story_h5=false"
    "&mid=Vs9lo4H5lRZ8MXjR0%2FYw8Q%3D%3D&p=1&plat_id=116&share_from=ugc"
    "&share_medium=android&share_source=QQ&spmid=united.player.0.0"
    "&timestamp=1795795994&unique_k=72TNgRY&up_id=457444916"
)


@pytest.fixture
def master():
    m = mock.Mock()
    with mock.patch.object(coordinator, "master", m, create=True):
        yield m


@pytest.fixture
def mw():
    return mod.B23ExpandMiddleware()


def make_msg(text, deliver_to, **kw):
    msg = Message(text=text, **kw)
    msg.deliver_to = deliver_to
    return msg


def test_clean_url_drops_tracking_keeps_timestamp():
    assert mod.clean_url(REDIRECT) == FULL
    assert mod.clean_url(FULL + "?p=2&t=30&vd_source=x") == FULL + "?p=2&t=30"
    other = "https://example.com/?mid=1"
    assert mod.clean_url(other) == other


def test_resolve_follows_redirect_and_cleans():
    with mock.patch.object(mod, "_location", side_effect=[REDIRECT]):
        assert mod.resolve("https://b23.tv/72TNgRY") == FULL


def test_resolve_unknown_code_returns_none():
    with mock.patch.object(mod, "_location", return_value=None):
        assert mod.resolve("b23.tv/zzzz") is None


def test_text_links_replaced(master, mw):
    text = "[QQ小程序]标题\n\nhttps://b23.tv/72TNgRY\n\n还有 b23.tv/HOM4w4m 看看"
    with mock.patch.object(mod, "resolve", side_effect=lambda s: FULL + "#" + s[-7:]):
        msg = mw.process_message(make_msg(text, master))
    assert msg.text == (f"[QQ小程序]标题\n\n{FULL}#72TNgRY\n\n还有 {FULL}#HOM4w4m 看看")


def test_failed_expansion_leaves_text(master, mw):
    text = "see https://b23.tv/72TNgRY"
    with mock.patch.object(mod, "resolve", side_effect=OSError("timeout")):
        assert mw.process_message(make_msg(text, master)).text == text


def test_substitutions_shift_after_replacement(master, mw):
    chat = PrivateChat(module_name="c", channel_emoji="c", module_id="c", uid="u")
    member: ChatMember = chat.other
    text = "https://b23.tv/72TNgRY @someone hi"
    at = text.index("@someone")
    subs = Substitutions({(at, at + 8): member})
    with mock.patch.object(mod, "resolve", return_value=FULL):
        msg = mw.process_message(make_msg(text, master, substitutions=subs))
    ((a, b),) = msg.substitutions.keys()
    assert msg.text[a:b] == "@someone"


def test_link_attribute_url_expanded(master, mw):
    attrs = LinkAttribute(title="t", url="https://b23.tv/72TNgRY")
    with mock.patch.object(mod, "resolve", return_value=FULL):
        msg = mw.process_message(make_msg("", master, attributes=attrs))
    assert msg.attributes.url == FULL


def test_messages_to_slave_untouched(master, mw):
    text = "https://b23.tv/72TNgRY"
    with mock.patch.object(mod, "resolve") as r:
        assert mw.process_message(make_msg(text, mock.Mock())).text == text
    r.assert_not_called()


def test_cache_avoids_second_request(master, mw):
    with mock.patch.object(mod, "resolve", return_value=FULL) as r:
        mw.process_message(make_msg("https://b23.tv/72TNgRY", master))
        mw.process_message(make_msg("b23.tv/72TNgRY", master))
    assert r.call_count == 1


def test_full_links_cleaned_without_network(master, mw):
    text = (
        "[QQ小程序]世末歌者\n\n"
        "https://www.bilibili.com/video/BV1oxk4ztEbT?share_medium=android"
        "&share_source=qq&bbid=XUBE997B53B875CD5EB2F93C24795ACC11D45&ts=1796447999741\n\n"
        "https://qq.ugcimg.cn/v1/abc/e9vf\n"
        "（https://m.bilibili.com/opus/1278209948374794265?share_medium=android"
        "&share_source=qq&bbid=XUD8&ts=1796450992839）看看"
    )
    with mock.patch.object(mod, "resolve") as r:
        msg = mw.process_message(make_msg(text, master))
    r.assert_not_called()
    assert msg.text == (
        "[QQ小程序]世末歌者\n\n"
        "https://www.bilibili.com/video/BV1oxk4ztEbT\n\n"
        "https://qq.ugcimg.cn/v1/abc/e9vf\n"
        "（https://m.bilibili.com/opus/1278209948374794265）看看"
    )


def test_clean_full_link_keeps_trailing_punctuation_and_untracked_links(master, mw):
    text = "see https://www.bilibili.com/video/BV1x?t=12&spm_id_from=a. and https://www.bilibili.com/video/BV1y?t=5"
    msg = mw.process_message(make_msg(text, master))
    assert msg.text == (
        "see https://www.bilibili.com/video/BV1x?t=12. and https://www.bilibili.com/video/BV1y?t=5"
    )


def test_link_attribute_full_url_cleaned(master, mw):
    attrs = LinkAttribute(title="t", url=REDIRECT)
    msg = mw.process_message(make_msg("", master, attributes=attrs))
    assert msg.attributes.url == FULL
