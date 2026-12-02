# pi-frontier profile

`pi-frontier` keeps the GitHub Copilot credential in the host Pi process and routes every model-enabled tool (`read`, `edit`, `write`, and `bash`) through the existing bwrap evaluation boundary. Pi sees the normal agent directory only to perform provider authentication. The model cannot invoke host tools: the checked-in extension replaces all four active tools, and no extensions, skills, MCP servers, prompt templates, or sessions are loaded.

The wrapper requires a fresh host-owned `PI_FRONTIER_STATE_DIR`. It mounts the current task directory read-write at `/workspace` and that state directory at `/sandbox`. Tool processes receive a cleared environment and a network-isolated namespace. The host Pi process alone retains the provider network route.

```bash
PI_FRONTIER_STATE_DIR=/path/to/fresh/state \
  PI_FRONTIER_MODEL=github-copilot/mai-code-2 \
  profiles/pi-frontier/pi-frontier -p "..."
```

Do not run a hosted request until the credential design is approved. The wrapper is usable for inspection and negative tests without invoking Pi. Negative tests live in `tests/test_frontier_profile.py` and exercise the same sandbox helper used by all extension tools.
