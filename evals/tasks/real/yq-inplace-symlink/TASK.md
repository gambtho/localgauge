# Replace an in-place symlink without changing its target

For `eval -i` and `eval-all -i`, replace a symlink path with the edited YAML as a regular file. Keep the target contents and permissions intact, even when its permissions are read-only, and preserve appropriate permissions on the replacement. Still reject a read-only regular input. Report an error, rather than using an invalid file descriptor, when an output descriptor has been closed.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./cmd
```
