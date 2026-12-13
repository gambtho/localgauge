# Distinguish a truncated fetch response from a complete one

Decode Git v2 fetch responses without accepting truncated packet headers, payloads, or sections as a complete response. Distinguish an early end before a pack was promised from an early end after the server committed to one; the latter must also be reported as a missing pack. Preserve valid empty responses and live pack streams, clear fields when a decoder is reused, and encode fetch arguments in Git’s order without reordering caller-supplied want or have IDs.

In `packp`, expose `var ErrNoPackfile error` and make the error for a promised but missing pack match it through `errors.Is`.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./plumbing/protocol/packp
```
