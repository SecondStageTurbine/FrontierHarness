## Frontier 0.27.97

- **Long conversations no longer slow Frontier down.** Every turn kept a full copy of each file it changed, so a conversation whose agent edits a large file every turn could grow past 100 MB. Frontier then took minutes to answer, and agents' messages to other sessions and their task board updates timed out. Only a conversation's last 20 turns now keep that text. Older turns still list their changed files, and in a git project they still revert exactly.
- **Slack conversations no longer get stuck "mid-turn".** The Slack relay could save an old copy of a conversation over newer turns. A turn that had finished then looked as if it was still running, so every new Slack message was told it was queued and never got an answer.
