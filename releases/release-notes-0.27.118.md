## Frontier 0.27.118

- **Codex agents on gpt-6.3-astra no longer fail when Daybreak is on.** Astra models refuse Daybreak before they start. Frontier already turned Daybreak off for gpt-6-astra's turns, but not for newer Astra versions, so a gpt-6.3-astra agent stopped with "Daybreak is unavailable for model gpt-6.3-astra". Every Astra version now runs with Daybreak off for its own turns; other Codex models keep your Daybreak setting.
