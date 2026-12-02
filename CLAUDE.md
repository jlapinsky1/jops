# JOPS

The architecture contract for this repository is [AGENTS.md](AGENTS.md). Read it before changing a session, a turn, a tool, a skill, a reference file, or a webhook.

Match AI QRT on the first implementation. Open the QRT source for that mechanism. A summary of QRT is not enough to write the JOPS version.

A chat turn continues the stored transcript. The model receives the earlier user messages, assistant replies, tool calls, and tool results, then the new line. A request built from only the newest user message forgets the thread and drops the tool calls. That shape is a broken turn. Do not ship it and plan to repair it later.

Skills are tools named `skill_{name}`. The system prompt lists each skill's frontmatter description. The model loads `SKILL.md` by calling that tool, and loads `references/*.md`, scripts, and other files with `skill_resource`. Engine tools come from `fleet/tools.py` and are sent only when the agent has them checked. A webhook renders its template and posts that message onto the same transcript.

App facts live on the app record. A product name, a phrase, or a sender is data. New behavior is a tool or a skill file.
