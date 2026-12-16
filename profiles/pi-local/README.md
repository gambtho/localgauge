# pi-local profile

`pi-local` generates `~/.pi-local/agent` from the checked-in `templates/` directory, then starts Pi with that directory as `PI_CODING_AGENT_DIR`.

Defaults:

- Base URL: `http://127.0.0.1:8080/v1`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`
- Agent directory: `~/.pi-local/agent`
- Context window: live `n_ctx` from `/props`
- API: Chat Completions; `PI_LOCAL_API=openai-responses` switches to Responses

The installer writes only `models.json` and `settings.json`. Pi may add its own empty `auth.json` and `models-store.json` state on first use; repeated generation preserves those files. The wrapper refuses unrelated files and symlinks. It does not copy `auth.json`, `mcp-auth.json`, extensions, skills, or any file from the user's normal Pi directory.

The wrapper intentionally omits `--no-context-files`: Pi 1.6.1 treats that flag as disabling both global and repository context discovery. The isolated agent directory removes global instructions while current-directory `AGENTS.md` and `CLAUDE.md` discovery remains available.
