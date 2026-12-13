# Let adapted handlers control connection deadlines

An adapted net/http handler should be able to set, change, and clear read and write deadlines through http.ResponseController. Use the deadlines for the underlying connection; a zero time should clear a previous deadline. An explicit handler deadline should govern a streaming response rather than being overwritten by the server's default write timeout. Deadlines set by a handler must not leak to a later request on the same keep-alive connection.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./fasthttpadaptor
```
