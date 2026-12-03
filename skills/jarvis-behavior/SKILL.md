---
name: jarvis-behavior
description: Judge Jarvis in Slack and fix the code when a job crashes or a reply stalls a ticket. Use when a Jarvis issue is a scheduled-job traceback, an engineering-channel thread, or a DM that asks Jonathan to sign in again.
---

# Jarvis behavior

Read the issue, then read the Render log and the Slack thread before editing. The goal is a finished ticket or a fixed job, not another message.

## Engineering review channel

The channel is `C0CGPR02SAF`. A reply in a thread Jarvis started must:

- Synthesize the thread into the decision or the next action.
- Tag the person who can finish it. Paul is `<@U03JSEG3NG0>` for an engineering decision. Kurt investigates code. Jason owns QA.
- Stay in the thread. Do not introduce Jarvis. Do not ask "what's up?"

A reply that introduces Jarvis, asks another agent what to do, or bounces the same ticket back and forth is the bug. Change the prompt or the thread handler so the next reply tags the decision-maker and states the action.

## Direct messages

A DM that asks Jonathan to re-authenticate, or says no access token is available, is a stuck job. Find the caller that stopped, and make it finish or report the real blocker. Do not add another message that asks him to sign in.

## Job failures

A scheduled job traceback is a code bug. The worker is the Render service stored as `JARVIS_RENDER_SERVICE`. Remove the stale argument or fix the call so the job runs. Deploy only after QA passes. Never commit on master.
