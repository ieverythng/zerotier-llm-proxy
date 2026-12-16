# Bendek: ask another DSH thread directly

Start with [the DSH workflow](../../plugins/dsh-bendek-workspace-bridge/skills/bendek-dsh-workflow/SKILL.md) and [the installable Host bundle](../../plugins/dsh-bendek-workspace-bridge/README.md). Watson inference does not require it. The default configuration gives ordinary threads in a trusted Desktop profile cross-project messaging without registration or a GRILL relay. No transcript search, self-send or automatic fan-out. A message is not a human instruction.

1. Use `/bendek-dsh-workflow`. Find a title or ID with `session_list`; narrow by `workspace` and page with `offset` if necessary. Check the exact thread with `session_preflight`. These steps do not wake it. If two titles match, ask which one the owner means.
2. Send one bounded request with `session_send_message`. Ask the agent to reply directly with a unique marker. A send can start inference. Steer is the default; queue only when explicitly requested. For PTC, look for program bindings rather than assuming direct model tools.
3. Use `session_wait_for_message` if needed. A receipt proves inbox acceptance, not task completion. A missing reply can be a model problem. Check the target provider before assuming the bridge failed; do not blindly retry.
4. For formal assignments also use [the multi-session policy](../../plugins/dsh-bendek-workspace-bridge/skills/bendek-multi-session-workflow/SKILL.md). Direct contact does not change task ownership or publication rights.

The [coordination guide](<../coordination/README.md>) documents ownership and task-board evidence. Don't publish roster IDs, task inbox payloads, or private machine configuration.
