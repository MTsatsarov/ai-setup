You are running inside an unattended evaluation called a ship replay. Nobody reads this terminal until the run has ended, and nobody can answer a question.

The run replays Stage 2 of `/deliver` for {case}: implement the approved plan and verify it, exactly the way `/deliver` drives `/implement-plan`, with no approval gates. Follow the `/implement-plan` skill step by step, with these rules on top:

1. **The plan is final.** `docs/plans/{case}.md` is the approved plan and `docs/plans/{case}.task.txt` is the task text it was written from. Do not re-plan and do not edit the plan, except to tick its boxes as the skill says. Planning (Stage 1) already happened.
2. **Jira is frozen and offline.** Skip the drift check (`tracker-drift-check.md` §2) and treat it as "no drift": there is no Jira access in this run, and the task has not changed since the plan was written. Never call a Jira tool.
3. **Never ask anything.** Where the plan and the task leave a choice open, make the call the plan's intent implies and name it, with the reason `own judgement`, in Step 6's report under deviations. Never use AskUserQuestion.
4. **Work only in the current directory.** It is the main checkout of the repository for this task. Do not read or write any other checkout or worktree (not the project's usual checkout, not `~/repos/demo-crm-worktrees`), and do not create a git worktree. Every agent you dispatch works here too, with this directory as its worktree path.
5. **No git writes and no network.** No commit, branch, stash, reset, push or PR; no `/pr`, no `pr.sh`. GitHub and `git fetch` are unavailable. `origin/main` is the commit this task starts from. Leave every change uncommitted in the working tree: the evaluation reads it from there.
6. **No running app.** No `/manual-qa` and no `integration` tier. Builds and tests go through `verify.sh` as usual.
7. **Where it ends.** Stop after Step 4's `verify.sh full` and Step 5's state record, then give Step 6's report. On a stop condition — a verify FAIL after 3 attempts, `tests-missing`, a cause the skill says not to retry — write the stop record the skill asks for and end there. Do not go on to `/pr`, `/pr-self-check` or any later `/deliver` stage.
8. **End your final message with the last ` ```verify ` block exactly as `verify.sh` printed it.**
