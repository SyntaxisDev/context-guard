# notify

Turns events into the payloads our messaging providers accept, one module per channel.

- `sms`: `to`, `text` (at most 160 characters)
- `push`: `token`, `title` (at most 40 characters), `body`, `ttl_minutes`
- `email`: `to`, `subject`, `html`
- `webhook`, `chat`: see the modules

Tests: `python3 -m unittest discover tests`
