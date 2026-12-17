## Frontier 0.27.111

- **A finished Codex turn no longer waits on a program Codex left running.** When Codex started something that keeps going in the background (a Gradle daemon, a test server) and then finished, that program kept Codex's output open and the turn stayed on "is working" with no new activity. Once Codex reports the turn finished, Frontier now stops waiting on it within about a minute and keeps the reply. The background program itself is left alone.
