# 3. Each curator runs the agent under their own Claude login

**Date:** 2026-12-09. **Status:** accepted.

**Context.** Claude subscriptions include Claude Code, which can run the skill interactively or
non-interactively (`claude -p`, or a token from `claude setup-token`). Anthropic's terms do not
allow a third-party app to offer Claude subscription login or to share one subscription's limits
among users without approval.

**Decision.** The app never asks for or stores Claude credentials. Each curator installs Claude
Code on their own machine and signs in. The headless runner calls the local `claude` command.
The same harness can run on an API key or on DeepSeek's or Z.ai's Anthropic-compatible
endpoints (open-access text only).

**Consequences.** Before a wider community pilot, ask Anthropic to confirm this use in writing.
Usage limits differ per curator, so runs are resumable and log cost and tokens per paper.
