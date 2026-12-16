# Preserve the caller’s order during fetch negotiation

Offer the supplied have object IDs in the order given across negotiation rounds. When encoding a legacy upload-haves message, keep only the first occurrence of each ID in that message and omit zero IDs. Legacy upload-request encoding may sort the caller's wants in place, which can also reorder an overlapping haves slice. This must not change which haves are offered or their original order. Expose a v2 negotiation entry point that lets the caller drive rounds and then read the resulting pack separately. V2 negotiation must leave the caller's wants and haves unchanged. Round callbacks must receive independent argument slices, and unsupported filters must produce an error. Keep the existing round pacing and ACK handling in both legacy and v2 negotiation.

The entry point in `x/plumbing/transport` is `func NegotiateV2(ctx context.Context, st storage.Storer, req *transport.FetchRequest, round FetchRound) (shallowInfo *packp.ShallowUpdate, packReader io.Reader, err error)`. The callback has the form `func(args *packp.FetchArgs) (out *packp.FetchOutput, packReader io.Reader, err error)`. Each round starts with fresh arguments: a change such as setting `ThinPack` applies only to that round. Propagate callback errors. On success, return the shallow update and the original pack reader without reading or closing it or changing storage. If a callback changes `FetchArgs.Filter` from the requested value (including from empty), return an error containing `changed the filter` and a nil pack reader; close any returned `io.Closer` without reading from it.

Change only `internal/transport/transport.go`, `internal/transport/v2.go`, `plumbing/protocol/packp/uphav.go`, `plumbing/transport/negotiate.go`, and `x/plumbing/transport/negotiate.go`.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./plumbing/protocol/packp
```
