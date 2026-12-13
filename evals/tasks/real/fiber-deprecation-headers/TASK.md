# Advertise route deprecation and sunset dates

Provide a deprecation middleware with `func New(config ...Config) fiber.Handler` and `type Config`. Its options are `Config.Deprecation time.Time`, `Config.Sunset time.Time`, `Config.Next func(c fiber.Ctx) bool`, `Config.Link string`, and `Config.SunsetLink string`. Set the Deprecation header to a Structured Field Date with an @ prefix and the Sunset header to an HTTP date in GMT; omit either when unset. Allow either link to be supplied independently of its date, with the corresponding deprecation or sunset relation. Preserve other Link values, and do not add a relation and target pair that is already present. Set these headers before the route runs and skip them when the predicate returns true. Reject empty configurations, invalid dates or URI references, and a sunset earlier than the deprecation at whole-second precision.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./middleware/deprecation
```
