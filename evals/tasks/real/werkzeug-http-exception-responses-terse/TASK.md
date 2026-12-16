# Render HTTP exceptions without request state

`HTTPException.get_response()` builds the status, HTML description and status-specific headers without a request or environment. Honor a description's `__html__` method, even on a `str` subclass, and escape plain text. Return the same response object when one is supplied. `Unauthorized` replaces `WWW-Authenticate` (or removes it if there are no challenges), `MethodNotAllowed` sets `Allow`, `RequestedRangeNotSatisfiable` sets `Content-Range`, and `TooManyRequests` and `ServiceUnavailable` set `Retry-After`, even on a supplied response. These last three headers are removed if no value is provided. `repr(NotFound("Not There"))` is `<NotFound '404 Not Found'>`.

`Unauthorized(www_authenticate=...)` accepts a sequence of `WWWAuthenticate` objects, including a tuple, and sends each serialized challenge as a separate `WWW-Authenticate` header in order. Challenges are given as a sequence; other iterables are outside this task. HTTP exceptions remain WSGI-callable; calling `Unauthorized` this way sends status 401 and a default HTML body containing `401 Unauthorized`. `Request.application` catches `HTTPException` and calls `get_response()` with no arguments, including on subclasses with `def get_response(self)` overrides, then sends the returned response as-is.

Public interfaces in `werkzeug.exceptions`:

```python
class HTTPException(Exception):
    def __init__(self, description: str | None=None, response: WSGIResponse | None=None)

class Unauthorized(HTTPException):
    def __init__(self, description: str | None=None, response: WSGIResponse | None=None, www_authenticate: WWWAuthenticate | t.Iterable[WWWAuthenticate] | None=None)
```

The base method contract is `def HTTPException.get_response(self, environ: None=None, scope: None=None) -> WSGIResponse`. The optional arguments are no longer used.

Change only `src/werkzeug/exceptions.py`, `src/werkzeug/sansio/response.py`, and `src/werkzeug/wrappers/request.py`.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
