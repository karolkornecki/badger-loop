# AGENTS.md

## Think before coding

- State assumptions that affect the outcome. Surface conflicting requirements and explain tradeoffs when several interpretations are plausible.
- Ask a focused question if unresolved ambiguity would materially change the solution. Point out a simpler approach when it meets the same goal.

## Simplicity first

- Implement the smallest straightforward solution that meets the request. Add abstractions or configuration only when the current problem calls for them.
- Handle failures that can occur in practice. Simplify the implementation when a shorter design is equally clear and correct.

## Surgical changes

- Keep each edit tied to the request. Follow the surrounding style and preserve unrelated code, comments, and formatting.
- Remove imports, variables, and functions made unused by your changes. Leave pre-existing cleanup for separate work.

## Goal-driven execution

- Define observable success criteria before editing. For a bug, reproduce the failure and verify the same case passes after the fix. For a refactor, verify behavior before and after the change.
- For multi-step work, pair each step with a check. Iterate against those checks and report any criterion you could not verify. Keep the process proportionate to the task.

Adapted from the [Karpathy-inspired coding guidelines](https://github.com/multica-ai/andrej-karpathy-skills).
