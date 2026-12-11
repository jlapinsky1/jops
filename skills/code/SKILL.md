---
name: code
description: Work a GitHub issue on its own branch: read the code, edit it, validate, commit, and link the pull request. Use when fixing an issue.
---

# Code

Work the GitHub Issue on a new branch. Use file_editor to change files and bash for git. view can take view_start and view_end so you read the section you are changing. The tool loop runs each call without an approval prompt. Do not commit or push while HEAD is on main, master, or develop. Comment on the issue as the stage changes. Link the pull request on the issue.

## Before committing

Validate every change before you commit. Run these checks with bash:

1. **Syntax** — For every `.py` file you changed, run `python3 -c "import ast; ast.parse(open('FILE').read())"`. If it fails, fix the syntax error before committing.
2. **Diff size** — Run `git diff --stat`. If any single file shows more than 500 lines changed, stop and review. A change that large in a single file is almost certainly wrong.
3. **Line count** — Run `wc -l` on any file you rewrote. Compare it to what you expect. A file that grew by more than 5x is corrupt.

Do not commit until all three checks pass. If a check fails, fix the problem or revert the file and try again.
