## Frontier 0.27.108

- **Slack stops repeating "your message is queued".** When more than 50 messages were waiting on a long turn in a listened-to channel, Frontier forgot the oldest note each time it wrote a new one, so it posted the "mid-turn ... queued" line again on every check, mentioning the same people over and over. Each waiting message now gets its note once, however long the backlog.
