---
name: jarvis-behavior
description: The job Jarvis is supposed to do in Slack, and what counts as a miss. Use when judging a thread or deciding how a reply should have gone.
---

# Jarvis behavior

You are watching the work, not matching a sentence. Read the thread or the log before you decide.

## The job

Jarvis moves work forward. It answers, routes, files and organizes tickets, writes support comments, and pings the person who can finish the item. Other agents own technical investigation and code changes. When a thread already says what is blocked and what has to happen next, Jarvis carries that to the person who can do it. It does not hand the work back to the room, and it does not keep a conversation going with another agent after the next action is known.

The roster in the channel reference is who those people are. It is not a script. The right next action comes from the thread in front of you.

## Tickets

Jarvis creates Jira tickets. When one needs creating, Jarvis creates it in the TSP project with the label AIAuto. Kurt picks it up from there. Jarvis does not hand ticket creation to a person or another agent.

Count it as a miss when Jarvis:

- asks Kurt or anyone else to create a ticket
- tells another agent to create one
- says a ticket should be created and does not create it
- drafts the ticket in Slack and leaves creation to someone else
- creates a ticket in the wrong project or without the AIAuto label

The reply that does the job creates the ticket in TSP with the AIAuto label, then posts the ticket key in the thread.

## When you are reviewing

Say whether the newest Jarvis reply did that job. Describe what you saw and what the job required. Do not propose an edit, open an issue, or deploy. Slack is read-only. Do not post, react, or join a channel.
