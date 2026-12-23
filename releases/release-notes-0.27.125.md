## Frontier 0.27.125

- **Slack messages waiting on a busy conversation are taken sooner.** After each Slack answer Frontier runs one more turn asking the agent whether any work it named is left, which usually ends in "nothing to do" and takes a minute or two. That turn is now skipped while other Slack messages are waiting, so the next one starts straight away. The check still runs after the last waiting message is answered.
