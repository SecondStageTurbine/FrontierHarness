## Frontier 0.27.122

- **Usage shows what the turns saved.** Settings → Usage has a new Saved column and a "Saved vs Opus" total: the same tokens priced at Claude Opus 5.6 list rates ($4 in, $0.20 cached, $20 out per million), less what the turns actually cost. Subscription and local turns cost nothing, so their whole list price counts as saved.
- **Token counts now mean the same thing for every agent.** Claude Code and OpenCode report cached input apart from the rest, so their turns showed only the few uncached tokens while Codex showed everything. Input now includes cached input for all three, and the cached part is recorded on its own. Turns from before this version keep their old counts, so Saved understates older Claude turns.
