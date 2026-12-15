# Send socket objects as Unix stream descriptors

Allow `UNIXSocketStream.send_fds()` to send Python socket objects alongside raw descriptor integers and open file objects. The receiver should get the message and a usable descriptor for every item in the original order. Sending must not take ownership of any original descriptor.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
