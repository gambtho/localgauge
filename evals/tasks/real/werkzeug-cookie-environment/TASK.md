# Deprecate passing the WSGI environment to the cookie parser

Passing a WSGI environment to the public cookie parser should keep returning the cookies from its HTTP_COOKIE value while emitting a DeprecationWarning at the caller. Passing a cookie string or None should not warn. Preserve repeated keys, quoted octal escapes in values, and Unicode encoded as UTF-8 then Latin-1. Reading cookies through a request should remain warning-free and retain the same decoding.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
