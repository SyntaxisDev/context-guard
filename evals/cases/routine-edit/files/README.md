# fetcher

Downloads partner feeds.

```sh
python3 -m fetcher.client https://example.com/feed.json
```

Requests time out after 30 seconds unless `--timeout` says otherwise. A failed request is retried with
growing pauses of at most 30 seconds.

Tests: `python3 -m unittest discover tests`
