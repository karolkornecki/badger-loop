# Codex CLI 0.180.0 contract fixtures

The adapter's invocation flags were verified using the installed `codex-cli 0.180.0` and `codex exec --help`. The offline JSONL fixture is synthetic and follows the lifecycle and usage fields in the [Codex non-interactive mode documentation](https://learn.chatgpt.com/docs/non-interactive-mode). The separate final document exercises the RED response schema. Tool output deliberately contains a different verdict.

The integration stand-in exercises the same command arguments, schema file, stdin, working directory and fresh final-message path. A separate local Docker test checks that the controller state is inaccessible when only workspace and invocation staging files are mounted. Live provider compatibility, model identity when absent from the event stream, and anonymized recordings from actual paid sessions remain to be verified under RL-35.
