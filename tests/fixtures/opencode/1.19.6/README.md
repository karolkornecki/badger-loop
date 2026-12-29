# OpenCode CLI 1.19.6 contract fixtures

The installed `opencode --version` and `opencode run --help` identify the supported version and invocation flags. The effective reviewer profile was also checked with an isolated, credential-free `opencode debug config --pure` invocation.

These synthetic JSONL samples follow the tagged [CLI event emitter](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/cli/cmd/run.ts) and [session processor](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/session/processor.ts). The CLI emits completed text parts with their session and message IDs. The adapter assembles the final assistant message after a normal stop and successful process exit. Intermediate tool results are retained as raw evidence. The [usage implementation](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/session/session.ts) defines separate uncached input, cache, non-reasoning output and reasoning counts per step.

The local stand-in verifies explicit model, primary agent, stdin prompt, generated permissions and working directory. The Docker probe verifies source read access, denied writes and inaccessible controller state. Actual provider identity and anonymized recordings from live sessions remain to be verified under RL-35.
