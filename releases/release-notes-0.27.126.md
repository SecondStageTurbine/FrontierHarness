## Frontier 0.27.126

- **A conversation that listens to Slack stays on the agent you picked for it.** Messages from other sessions went to whichever agent had answered last, and a script posting through Frontier's local token could name any agent. One such message moved the conversation to another agent, and every session message after it followed. Both now go to the agent picked in the selector. Conversations that do not listen to Slack, or are set to Adaptive, work as before, and what you send from the window still uses the selector.
