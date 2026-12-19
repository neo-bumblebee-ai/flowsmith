# Changelog

## 0.1.0

First public release.

- Six-agent harness (Riya, Ava, Dev, Tess, Dex, Leo) with a bounded review loop, guardrails on writes, commands and PRs, and hidden reference tests per spec.
- Providers: mock (offline default), `claude-code` (signed-in login, no key), `anthropic`, `openai`, `ollama`.
- Live eval on Claude Opus 5.5: 7/7 specs, $7.33 at list price. Record in `docs/live/`.
- Harness fixes found by the first 3/7 live run: budget checked before a model call instead of after, a locked-column parser fix, and a launch gate that follows harness evidence. See `docs/FAILURE_ANALYSIS.md`.
- Plan-review ablation (`--plan-review-provider`, `--plan-review-model`): objections must cite the spec to block, and block once. See `docs/ABLATIONS.md`.
- Run Explorer: an interactive replay of the live runs at `docs/explorer/`.
- The repository does not accept pull requests. Issues and forks are welcome.
