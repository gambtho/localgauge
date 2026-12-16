# Deprecate passing the WSGI environment to the cookie parser

Passing a WSGI environment to the public cookie parser should keep returning the cookies from its HTTP_COOKIE value while emitting one `DeprecationWarning` at the caller. Passing a cookie string or `None` should not warn for the form of input; `None` returns an empty result. Preserve repeated keys, quoted octal escapes in values, and Unicode encoded as UTF-8 then Latin-1. Reading cookies through a request should remain warning-free and decode exactly as the public parser does. Today it leaves keys and values encoded as UTF-8 then Latin-1 undecoded; after this change it decodes them.

The public signature in `werkzeug.http` is `def parse_cookie(value: wt.WSGIEnvironment | str | None, **kwargs: t.Any) -> ds.ImmutableMultiDict[str, str]`.

Change only `src/werkzeug/debug/__init__.py`, `src/werkzeug/http.py`, `src/werkzeug/sansio/http.py`, and `src/werkzeug/sansio/request.py`.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
