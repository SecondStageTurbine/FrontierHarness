## Frontier 0.27.109

- **Codex turns no longer fail in projects whose MCP server you also set up in Codex.** When a project gave Codex a server (for example bounty-library over HTTP) that your own `~/.codex/config.toml` already defines by the same name as a local command, Codex merged the two into one entry and refused to start ("url is not supported for stdio"), and Frontier blamed the sign-in. Your Codex config's own entry now runs as it is.
- **A Codex config error is shown as it is.** When Codex cannot load its config, the turn now says so, with Codex's own message, instead of asking you to check the subscription sign-in.
