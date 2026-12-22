## Frontier 0.27.121

- **A short bad streak no longer lowers an agent's scores.** Adaptive docked every skill of an agent whose first few tasks went badly, up to two points, and an agent docked that way was never picked again, so the dock could not wear off. A record now needs 10 tasks before it moves anything, is weighed against an assumed 70% first-time rate (so a handful of bad turns cannot swing it), and fades by half each week, so an old streak is forgotten even if the agent has not run since.
