## Frontier 0.27.100

- **Codex turns are read from Codex's structured output instead of its on-screen text.** Frontier now takes Codex's session id, token counts and error messages from Codex's own JSON events. A future change to how Codex formats its terminal output can no longer quietly stop Frontier continuing Codex's session, which is what happened with Codex 0.175.
- **Codex turns now show token counts**, and a failed Codex turn says why in Codex's own words instead of only giving an exit code.
