## Frontier 0.27.119

- **DeepSeek Harness credential errors now say what is actually missing.** Without the npm copy of DeepSeek Harness, Frontier runs the copy built into the DeepSeek Harness app, and that copy's headless mode cannot use your DeepSeek sign-in. Such a turn stopped with a generic exit error, or with advice to edit the headless profile, which on its own does not fix it. When the npm copy is missing, the error now says to install it (`npm install -g @deepseek-ai/dsh@0.2.0-rc.2`) and then point the headless profile at your sign-in.
