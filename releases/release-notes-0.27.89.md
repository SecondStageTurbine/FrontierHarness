## Frontier 0.27.89

- **Reconcile fan-out.** After you fan one message out to several agents, right-click any of those sessions and choose **Reconcile fan-out**. The agent selected in the composer gets every attempt's final reply and diff, in a new session on a new branch from the same starting commit. It lists what the attempts agree on, checks where they differ against the code, and builds one combined change, running the tests if the project has them. Sessions fanned out before this version can't be reconciled; fan out again to use it.
