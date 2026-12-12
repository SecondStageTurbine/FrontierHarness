## Frontier 0.27.99

- **Codex continues its own session again.** Codex 0.175 changed how it prints its session id, so Frontier stopped recognising it. Every Codex turn, queued ones included, started a new Codex session and was sent the whole conversation again. Now each turn after the first continues Codex's own session and is sent only what was said since its last turn, the way Claude and OpenCode already work.
