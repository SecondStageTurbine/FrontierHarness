## Frontier 0.27.102

- **Adaptive no longer stops a turn by trying models that share a spent quota.** When an OpenCode model on GitHub Copilot ran out of usage, Adaptive handed the turn to another Copilot model, which draws on the same quota and was out too. After two such hand-offs the turn stopped. Now a spent quota rests every model on it, and the turn goes to an agent that still has usage (Codex, Claude, or another provider). Only when every connected agent is out does the turn stop.
- **Escalation skips agents that have just run out.** An agent whose re-plan failed for lack of usage is no longer picked to take over the same turn moments later.
