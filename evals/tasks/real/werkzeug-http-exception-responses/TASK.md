# Render HTTP exceptions as response objects

Build the default HTTP exception response from the exception itself. `get_response()` should render its status, description and any status-specific headers without needing the request. A description that implements `__html__` is trusted HTML, even if it is a `str` subclass; escape ordinary text. Return the same response object when one is supplied. `Unauthorized` replaces `WWW-Authenticate` (or removes it if there are no challenges), `MethodNotAllowed` sets `Allow`, `RequestedRangeNotSatisfiable` sets `Content-Range`, and `TooManyRequests` and `ServiceUnavailable` set `Retry-After`, even on a supplied response. These last three headers are removed if no value is provided. Render `repr(NotFound("Not There"))` as `<NotFound '404 Not Found'>`. `Unauthorized(www_authenticate=...)` accepts a sequence of `WWWAuthenticate` objects, including a tuple, and writes each object's header value as its own `WWW-Authenticate` header in order. Challenges are given as a sequence; other iterables are outside this task. An `HTTPException` remains callable as a WSGI application; calling `Unauthorized` this way must send status 401 and include `401 Unauthorized` in its default HTML body. `Request.application` must catch `HTTPException` and call `get_response()` with no arguments, including on subclasses that override it with `def get_response(self)`; send the returned response as-is.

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
