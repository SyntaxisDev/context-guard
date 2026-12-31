# settlement

Every night the job downloads the partner's batches into `data/<date>/`, removes payments delivered
twice and reports the total to finance.

```sh
python3 -m settle.report 2026-03-04
```

Downloaded batches are kept, so a night can be reported again at any time. Code is released with a
version number (see `CHANGELOG.md`). `config/settle.json` is edited in production by the operations team
and is not part of a release or a rollback.

Tests: `python3 -m unittest discover tests`
