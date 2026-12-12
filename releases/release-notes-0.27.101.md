## Frontier 0.27.101

- **Codex token counts are per turn again.** Codex reports the running total for its whole session, so in a long Codex conversation each turn showed every earlier turn's tokens added together (tens of millions), which made it look as if Codex re-read the whole chat every time. Each turn now shows only what it used. The first Codex turn in a conversation already running before this update shows no count, and the turns after it are counted correctly.
