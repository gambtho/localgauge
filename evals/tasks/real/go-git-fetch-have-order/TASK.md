# Preserve the caller’s order during fetch negotiation

Offer the supplied have object IDs in the order given across negotiation rounds, keeping the first occurrence of each ID and omitting zero IDs. Do not reorder or mutate the caller's slices. Expose a v2 negotiation entry point that lets the caller drive rounds and then read the resulting pack separately. Round callbacks must receive independent argument slices, and unsupported filters must produce an error.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./plumbing/protocol/packp
```
