# efb-b23-expand-middleware

EFB middleware that expands Bilibili short links (`b23.tv/…`, `bili2233.cn/…`)
in messages arriving from slave channels.

Short links expire after a month to a year, so links in old chat history turn
into 404s. When a message arrives, this middleware asks b23.tv where each short
link points and swaps in the full `bilibili.com` URL, with sharer tracking
parameters (`mid`, `buvid`, `share_*`, `spm*`, …) removed. Parameters such as
`t` (start time) and a page number other than 1 are kept.

Full `bilibili.com` links shared directly (for example from QQ mini-program
cards) get the same tracking parameters removed, without any network request.

- Works for every slave channel (QQ, WeChat, …).
- Only messages going to the master channel are changed.
- If a link cannot be resolved (timeout, unknown code), it is left as is.
- No configuration. Results are cached in memory.

## Install

```bash
pip install git+https://github.com/efbfork/efb-b23-expand-middleware
```

Then add it to `middlewares` in your profile's `config.yaml`:

```yaml
middlewares:
  - b23.expand
```

## Development

```bash
uv sync
uv run pytest
uv run pyrefly check
```
