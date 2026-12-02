## Frontier 0.27.91

- **Always allow.** Under Edit files, a permission card for a shell command now offers **Always allow** with the command family it covers (for example `npm test`). After that, the same family runs in that project without a card. Compound commands, `npx`/`xargs`/`ssh`/`docker`, inline `python -c` and similar are never covered and always ask. See and remove saved rules under **Always allowed** in Project settings.
- **Team workers can't push or publish.** Claude team workers can no longer run `git push`, `gh pr create`/`merge`, `gh release`, `npm`/`cargo publish` or `twine upload`, or post to Slack or other sessions, in any mode including Full auto. The lead still folds their changes back as before. Nothing new asks you anything.
