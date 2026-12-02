## Frontier 0.27.88

- When Frontier passes a Claude token to its agents (`CLAUDE_CODE_OAUTH_TOKEN` in `FRONTIER_PASS_ENV`), Set up your agents now offers the Claude models that token can use, not the ones of your normal Claude sign-in. Before, it could offer Mythos to a token whose account has no access, and every turn on it failed with "There's an issue with the selected model".
