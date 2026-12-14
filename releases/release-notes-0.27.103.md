## Frontier 0.27.103

- **Stopping a turn no longer throws away your queued messages.** They stay in the conversation, marked "Held", and go along with the next message you send, to whichever agent that message picks. So you can queue a few messages for Codex, stop it, switch to another agent and send one more: that agent gets all of them in one turn. Held messages never start a turn on their own; remove any you don't want with its ×. Ctrl Enter (stop and send) carries them too.
