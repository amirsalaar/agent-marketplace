---
description: Deliver one software goal through the evidence-driven SDLC workflow
argument-hint: "[goal]"
allowed-tools: Skill, Read, Grep, Glob, Bash, AskUserQuestion
---

Use the `sdlc-delivery` skill for the raw request below. The skill owns phase order, state validation, council routing, and authorization gates. Do not reimplement its workflow in this command.

Raw delivery goal:

$ARGUMENTS

If no goal was supplied, ask for the measurable outcome, constraints, and definition of done before invoking the skill.
