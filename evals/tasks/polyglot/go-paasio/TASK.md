# Instructions

Report network IO statistics.

You are writing a [PaaS][paas], and you need a way to bill customers based on network and filesystem usage.

Create a wrapper for network connections and files that can report IO statistics.
The wrapper must report:

- The total number of bytes read/written.
- The total number of read/write operations.

[paas]: https://en.wikipedia.org/wiki/Platform_as_a_service


## Evaluation constraints

Modify only the supplied implementation file(s):
- `paasio.go`

Do not modify tests or support files. Only use the standard library; do not install packages or download anything. Run the real test command in acceptance.json before finishing.
