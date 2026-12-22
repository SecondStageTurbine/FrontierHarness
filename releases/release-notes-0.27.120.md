## Frontier 0.27.120

- **Adaptive can now pick DeepSeek Harness for cheap turns.** It was rated as a high-cost agent by default, so it lost to Haiku and Luna even when it covered the work. It now starts in the low cost class, which matches what DeepSeek's models cost per task.
- **A turn that never ran no longer counts against an agent's record.** A missing sign-in or broken install was recorded as a failure, which lowered every one of the agent's skills and, because the agent was then never picked, could never wear off. Only turns that ran and struggled count now.
