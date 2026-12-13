# Hand off the terminal without flushing the pending view

When the program hands its terminal to a subprocess, do not draw the pending view just for the handoff. An inline view should not leave an extra copy of its content on the screen. In alternate-screen mode the program must still leave the terminal in the correct mode for the subprocess and resume rendering afterwards. Normal rendering and the final view on ordinary quit should still work.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
