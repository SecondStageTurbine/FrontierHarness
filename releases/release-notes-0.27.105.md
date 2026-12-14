## Frontier 0.27.105

- **Updating no longer fails with "frontier-backend.exe is open and cannot be replaced" when Frontier was busy.** The installer closes Frontier and then checks that its files can be replaced. It checked once, half a second after closing it, but a backend with agent turns running, or one being scanned by antivirus as it closes, can hold its file for several seconds longer. The installer now keeps checking for up to 30 seconds before it gives up.
