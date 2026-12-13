# `UNIXSocketStream.send_fds()` silently drops socket objects

`UNIXSocketStream.send_fds()` documents that `fds` may be “a collection of files (either numeric file descriptors or open file or socket objects)”.

A socket passed in is dropped from the descriptor list: the peer receives the message without the descriptor, and no error is raised.

This is silent data loss on a documented input. The failure mode is the worst kind - the message arrives, so the sender believes the descriptor was transferred, and the receiver only notices when the descriptor it expected is not there.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
