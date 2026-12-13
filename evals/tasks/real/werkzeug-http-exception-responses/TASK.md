# Render HTTP exceptions as response objects

Build the default HTTP exception response from the exception itself. `get_response()` should render its status, description and any status-specific headers without needing the request. Do not escape descriptions already marked as trusted HTML; escape ordinary text. An explicitly provided response should be returned unchanged. Render `repr(NotFound("Not There"))` as `<NotFound '404 Not Found'>`. In an unauthorized response, accept a sequence of authentication challenges and preserve each challenge as its own header in order. WSGI apps decorated by `Request.application` should catch an HTTP exception and call its response method without supplying the request, including for subclasses that override it.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
