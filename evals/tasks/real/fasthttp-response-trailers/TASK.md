# Carry response trailers through adapted HTTP handlers

An adapted net/http handler can announce trailers or send them through http.TrailerPrefix. For a chunked response the client should see all trailer values after the body, with prefix values before regular trailer values for the same name. A header committed before a same-name prefix trailer remains in the headers without absorbing the trailer value. Preserve these rules for buffered and flushed responses. A fixed Content-Length, a HEAD request, or an HTTP version that cannot carry trailers should not acquire a trailer section. A prefix field present at the first write can trigger chunked framing; a prefix field first added after a small buffered response is committed cannot.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./fasthttpadaptor
```
