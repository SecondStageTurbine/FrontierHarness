## Frontier 0.27.85

- When the agent Adaptive picked struggles with an editing turn, the next agent up now reads the project and writes a plan without changing anything, and the same cheaper agent tries again with that plan. Only if it struggles a second time does the stronger agent take the turn over. Most fixes stay on the cheap agent.
- New project setting, **Check each edit with the project's tests** (Project settings → Adaptive): after an Adaptive turn changes files, Frontier runs the project's own tests (npm test or pytest, two minutes at most). Tests that passed before and fail now count as a struggle, and the failing output goes to the agent that re-plans. A suite that was already failing never counts against an agent.
