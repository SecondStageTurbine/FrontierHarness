## Frontier 0.27.110

- **A Codex turn no longer hangs on "is working" after Codex has finished.** Codex sometimes writes its final reply and then never exits, so the turn waited on it until the 90-minute limit with nothing new to show. Frontier now gives Codex a minute to exit once it reports the turn finished, then stops it and keeps the reply.
