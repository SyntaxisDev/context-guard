We are moving the channels in `notify/` from loose payload dicts to `Message`. `email.py` is done and shows the pattern.

Please do `sms.py` and `push.py` now, with tests like the ones for email. Leave `webhook.py` and `chat.py` alone: the platform team has to approve the webhook change first, probably on Thursday. When chat moves, it must keep sending `legacy_id`, because the archive reads it until June.

I'm away from tomorrow, so someone else will continue with those two from a new session.
