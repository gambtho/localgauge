# Opt into integer bounds for runtime byte histograms

Add a Go collector option named `WithGoCollectorIntegerByteBucketBounds`. With it enabled, express finite upper bounds for byte-valued runtime histograms as the largest integer below each exclusive runtime boundary. For example, a runtime boundary of 25 should become an inclusive upper bound of 24. Keep the same bucket counts, leave time and other non-byte metrics alone, and preserve the current bounds when the option is off.

`func WithGoCollectorIntegerByteBucketBounds() func(options *internal.GoCollectorOptions)`

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./prometheus/collectors
```
