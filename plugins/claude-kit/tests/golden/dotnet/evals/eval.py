#!/usr/bin/env python3
"""Skill evals: run one skill under two versions of the .claude setup on the
same frozen cases, judge every output, and compare.

See README.md next to this file. Standard library only.
"""

import argparse
import concurrent.futures
import datetime
import fcntl
import hashlib
import html
import itertools
import json
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHIM_DIR = HERE / "shim"
SUITES_DIR = HERE / "suites"

# Every project fact comes from project.json, which claude-kit generates from
# .claude-kit/answers.json. This file stays the same in every project.
CFG = json.loads((HERE / "project.json").read_text())
PROJ = CFG["project"]
SLUG = PROJ["slug"]
BASE_BRANCH = PROJ.get("base_branch") or "main"
PLANS_DIR = PROJ.get("plans_dir") or "docs/plans"
QA_DIR = PROJ.get("qa_dir") or "docs/qa"


def _main_repo():
    if os.environ.get("SKILL_EVAL_PROJECT"):
        return Path(os.environ["SKILL_EVAL_PROJECT"]).expanduser().resolve()
    # .claude/evals/ -> the main checkout, even when this copy sits in a linked
    # worktree: the common git dir is shared by every worktree of the repo.
    out = subprocess.run(
        ["git", "-C", str(HERE), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True,
    )
    if out.returncode == 0 and out.stdout.strip():
        return Path(out.stdout.strip()).parent
    return HERE.parent.parent


MAIN_REPO = _main_repo()
EVAL_HOME = Path(os.environ.get("SKILL_EVAL_HOME", f"~/.{SLUG}-skill-evals")).expanduser()
ARMS_ROOT = Path(os.environ.get("SKILL_EVAL_ARMS", str(MAIN_REPO.parent / f"{MAIN_REPO.name}-evals"))).expanduser()
REVIEW_WT_ROOT = Path(PROJ.get("worktree_root") or f"~/repos/{SLUG}-worktrees").expanduser()
CLAUDE_PROJECTS = Path("~/.claude/projects").expanduser()

# Resolved in init(): project.repo when the interview recorded it, otherwise
# the main checkout's GitHub remote as `gh` sees it.
REPO = PROJ.get("repo") or ""
ARM_MARKER = ".skill-eval-arm"
ARM_LABELS = ("a", "b")
MAX_JUDGE_DIFF_CHARS = 180_000

TICKET_RE = re.compile(CFG["tracker"]["id_pattern"])
TEST_RE = re.compile(CFG["test_match"]) if CFG.get("test_match") else None
GUARDED = tuple(CFG.get("guarded_paths") or ())
SHIP_GRACE = datetime.timedelta(minutes=10)
# The setup itself is tracked in a kit project, and each arm swaps it, so it is
# never part of a candidate's diff — nor are the plan and QA artifacts.
SHIP_HIDE = (f":(exclude){PLANS_DIR}", f":(exclude){QA_DIR}", ":(exclude).claude", ":(exclude).claude-kit")
SCORING_SETUP = MAIN_REPO / ".claude"
STAMPS_FILE = CFG.get("stamps_file") or f"{SLUG}-verified-trees"
EVAL_IDENTITY = {
    "GIT_AUTHOR_NAME": "skill-eval", "GIT_AUTHOR_EMAIL": "skill-eval@localhost",
    "GIT_COMMITTER_NAME": "skill-eval", "GIT_COMMITTER_EMAIL": "skill-eval@localhost",
}

SESSION_ENV_VARS = (
    "CLAUDECODE",
    "CLAUDE_PID",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_EXECPATH",
)

DENY_SETTINGS = {
    "permissions": {
        "deny": [
            "Bash(git push:*)",
            "Bash(gh pr review:*)",
            "Bash(gh pr comment:*)",
            "Bash(gh pr merge:*)",
            "Bash(gh pr edit:*)",
            "Bash(gh pr ready:*)",
            "Bash(gh pr close:*)",
            "Bash(gh pr create:*)",
            "Bash(gh issue comment:*)",
            "Bash(gh issue create:*)",
        ]
    }
}

PRINT_LOCK = threading.Lock()


class EvalError(Exception):
    pass


class CaseBlocked(Exception):
    pass


def say(msg):
    with PRINT_LOCK:
        print(msg, flush=True)


def die(msg):
    print(f"❌ {msg}", file=sys.stderr)
    sys.exit(1)


def sh(cmd, cwd=None, env=None, check=True, input_text=None, timeout=None):
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=cwd,
        env=env,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise EvalError(f"{' '.join(str(c) for c in cmd)} failed ({proc.returncode}): {proc.stderr.strip()[:800]}")
    return proc.stdout


def real_binary(name):
    shim = str(SHIM_DIR)
    for part in os.environ.get("PATH", "").split(os.pathsep):
        if not part or os.path.realpath(part) == os.path.realpath(shim):
            continue
        cand = Path(part) / name
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    die(f"cannot find the real `{name}` on PATH")


REAL_GH = None
REAL_GIT = None


def init():
    """Resolve the real binaries (never the shims) and the GitHub repo."""
    global REAL_GH, REAL_GIT, REPO
    REAL_GH = real_binary("gh")
    REAL_GIT = real_binary("git")
    if not REPO:
        out = subprocess.run([REAL_GH, "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
                             cwd=MAIN_REPO, capture_output=True, text=True)
        REPO = out.stdout.strip()
    if not REPO:
        die("cannot tell which GitHub repo this is: set project.repo in .claude-kit/answers.json and regenerate, "
            "or make `gh repo view` work in the main checkout")


def git(*args, cwd=None, check=True):
    return sh([REAL_GIT, *args], cwd=cwd, check=check)


def gh(*args, check=True):
    return sh([REAL_GH, *args], check=check)


def gh_json(*args):
    return json.loads(gh(*args))


def gh_json_lines(*args):
    out = gh(*args)
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text())


def claude_project_dir(path):
    return CLAUDE_PROJECTS / re.sub(r"[^A-Za-z0-9]", "-", str(path))


def snapshot_dir(pr):
    return EVAL_HOME / "snapshots" / str(pr)


def snapshot(pr, at=None, refresh=False, gt_exclude=()):
    pr = str(pr)
    d = snapshot_dir(pr)
    meta_path = d / "meta.json"
    if meta_path.exists() and not refresh:
        meta = read_json(meta_path)
        have = sorted(x.lower() for x in meta.get("gt_exclude", []))
        want = sorted(x.lower() for x in gt_exclude)
        if have != want:
            raise EvalError(
                f"PR #{pr} was frozen with --gt-exclude {','.join(have) or '(none)'}, not {','.join(want) or '(none)'}. "
                f"Excluding authors can move the frozen commit, so re-freeze it explicitly: "
                f"eval.sh snapshot {pr} --refresh --gt-exclude {','.join(want)}"
            )
        return meta
    say(f"📸 snapshot PR #{pr}")
    view = gh_json(
        "pr", "view", pr, "-R", REPO, "--json",
        "number,title,body,baseRefName,headRefName,headRefOid,additions,deletions,author,labels,isDraft,state,url",
    )
    author = (view.get("author") or {}).get("login", "")
    comments = gh_json_lines("api", f"repos/{REPO}/pulls/{pr}/comments", "--paginate", "--jq", ".[]")
    excluded = {x.lower() for x in gt_exclude}
    human = [
        c for c in comments
        if c.get("in_reply_to_id") is None
        and (c.get("user") or {}).get("type") != "Bot"
        and (c.get("user") or {}).get("login", "") != author
        and (c.get("user") or {}).get("login", "").lower() not in excluded
    ]
    if at:
        sha = gh("api", f"repos/{REPO}/commits/{at}", "--jq", ".sha").strip()
    elif human:
        sha = min(human, key=lambda c: c["created_at"])["original_commit_id"]
    else:
        sha = view["headRefOid"]
    base = view["baseRefName"]
    compare = gh_json("api", f"repos/{REPO}/compare/{base}...{sha}")
    files = compare.get("files") or []
    diff = gh("api", "-H", "Accept: application/vnd.github.diff", f"repos/{REPO}/compare/{base}...{sha}")
    if not diff.strip():
        raise EvalError(f"PR #{pr}: empty diff between {base} and {sha[:10]} — was it merged with a merge commit?")
    additions = sum(f.get("additions", 0) for f in files)
    deletions = sum(f.get("deletions", 0) for f in files)

    pr_view = dict(view)
    pr_view.update(
        headRefOid=sha,
        state="OPEN",
        comments=[],
        reviews=[],
        latestReviews=[],
        reviewDecision="",
        additions=additions,
        deletions=deletions,
        files=[{"path": f["filename"], "additions": f.get("additions", 0), "deletions": f.get("deletions", 0)} for f in files],
    )
    pr_rest = gh_json("api", f"repos/{REPO}/pulls/{pr}")
    pr_rest.setdefault("head", {})["sha"] = sha
    pr_rest.update(
        state="open", merged=False, merged_at=None, closed_at=None,
        comments=0, review_comments=0,
        additions=additions, deletions=deletions, changed_files=len(files),
    )

    gt_source = sorted((c for c in human if c.get("original_commit_id") == sha), key=lambda c: (c.get("path", ""), c.get("original_line") or 0))
    gt = []
    for n, c in enumerate(gt_source, 1):
        hunk_tail = "\n".join((c.get("diff_hunk") or "").splitlines()[-6:])
        gt.append({
            "id": f"G{n}",
            "path": c.get("path"),
            "line": c.get("original_line") or c.get("line"),
            "start_line": c.get("original_start_line") or c.get("start_line"),
            "user": (c.get("user") or {}).get("login"),
            "body": c.get("body", ""),
            "hunk": hunk_tail,
            "url": c.get("html_url"),
        })

    d.mkdir(parents=True, exist_ok=True)
    write_json(d / "pr_view.json", pr_view)
    write_json(d / "pr_rest.json", pr_rest)
    write_json(d / "files.json", files)
    (d / "diff.patch").write_text(diff)
    write_json(d / "gt.json", gt)
    meta = {
        "pr": pr,
        "title": view.get("title"),
        "author": author,
        "url": view.get("url"),
        "base": base,
        "sha": sha,
        "head_at_capture": view["headRefOid"],
        "frozen_at": "first human review" if (human and not at) else ("--at" if at else "head"),
        "files": len(files),
        "additions": additions,
        "deletions": deletions,
        "gt_count": len(gt),
        "human_comments_total": len(human),
        "gt_exclude": sorted(excluded),
        "captured_at": now_iso(),
    }
    write_json(meta_path, meta)
    say(f"   #{pr} frozen at {sha[:10]} ({meta['frozen_at']}), {len(files)} files, {len(gt)} human comments as ground truth")
    return meta


def tree_hash(root):
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        if p.is_file() and not p.is_symlink():
            h.update(str(p.relative_to(root)).encode())
            h.update(b"\0")
            h.update(p.read_bytes())
    return h.hexdigest()[:12]


def resolve_ref(spec):
    """`ref:<x>` / bare ref / `pr:<N>` -> a commit of this repository."""
    git("fetch", "-q", "origin", cwd=MAIN_REPO, check=False)
    if spec.startswith("pr:"):
        n = spec.split(":", 1)[1]
        merge_ref, head_ref = f"refs/skill-eval/setup-pr-{n}-merge", f"refs/skill-eval/setup-pr-{n}"
        git("update-ref", "-d", merge_ref, cwd=MAIN_REPO, check=False)
        git("fetch", "-q", "origin", f"+pull/{n}/merge:{merge_ref}", cwd=MAIN_REPO, check=False)
        if git("rev-parse", "--verify", "--quiet", merge_ref, cwd=MAIN_REPO, check=False).strip():
            candidates = [merge_ref]
        else:
            say(f"⚠️  PR #{n} has no merge ref (conflicts?) — using its head, which lacks anything merged to its base since it branched")
            git("fetch", "-q", "origin", f"+pull/{n}/head:{head_ref}", cwd=MAIN_REPO)
            candidates = [head_ref]
    else:
        ref = spec[4:] if spec.startswith("ref:") else spec
        candidates = [f"origin/{ref}", ref]
    for cand in candidates:
        out = git("rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}", cwd=MAIN_REPO, check=False).strip()
        if out:
            return out
    raise EvalError(f"`{spec}` is not a ref, branch or commit of {MAIN_REPO}")


def kit_render(kit, dest):
    """Re-render .claude/ from this project's answers with another claude-kit checkout."""
    answers = MAIN_REPO / ".claude-kit" / "answers.json"
    if not answers.exists():
        raise EvalError(f"{answers} does not exist — a kit: arm re-renders the setup from it")
    for script in ("resolve.mjs", "render.mjs"):
        if not (kit / "scripts" / script).exists():
            raise EvalError(f"{kit} is not a claude-kit checkout (no scripts/{script}) — point kit: at plugins/claude-kit")
    plan = EVAL_HOME / "kit-plans" / f"{hashlib.sha256(str(kit).encode()).hexdigest()[:10]}.json"
    plan.parent.mkdir(parents=True, exist_ok=True)
    sh(["node", kit / "scripts" / "resolve.mjs", "--answers", answers, "--out", plan, "--quiet"])
    sh(["node", kit / "scripts" / "render.mjs", "--plan", plan, "--out", dest])


def materialize_setup(spec, dest):
    if dest.exists():
        shutil.rmtree(dest)
    ignore = shutil.ignore_patterns("scheduled_tasks.lock", "*.tmp", "__pycache__")
    if spec == "local":
        src = MAIN_REPO / ".claude"
        if not src.is_dir():
            raise EvalError(f"{src} does not exist")
        shutil.copytree(src, dest, symlinks=True, ignore=ignore)
        return {"spec": spec, "source": str(src), "resolved": "working copy"}
    if spec.startswith("dir:"):
        src = Path(spec[4:]).expanduser().resolve()
        if (src / ".claude").is_dir():
            src = src / ".claude"
        if not src.is_dir():
            raise EvalError(f"{src} is not a directory")
        shutil.copytree(src, dest, symlinks=True, ignore=ignore)
        return {"spec": spec, "source": str(src), "resolved": "directory copy"}
    if spec.startswith("kit:"):
        kit = Path(spec[4:]).expanduser().resolve()
        kit_render(kit, dest)
        head = subprocess.run([REAL_GIT, "rev-parse", "HEAD"], cwd=kit, capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run([REAL_GIT, "status", "--porcelain", "--", "."], cwd=kit, capture_output=True, text=True).stdout.strip()
        subject = subprocess.run([REAL_GIT, "log", "-1", "--format=%s"], cwd=kit, capture_output=True, text=True).stdout.strip()
        return {"spec": spec, "source": str(kit), "resolved": (head or "working copy") + (" +uncommitted" if dirty else ""),
                "subject": f"re-rendered from .claude-kit/answers.json · {subject}"}
    sha = resolve_ref(spec)
    dest.mkdir(parents=True)
    archive = subprocess.Popen([REAL_GIT, "archive", sha, ".claude"], cwd=MAIN_REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    untar = subprocess.run(["tar", "-x", "--strip-components=1", "-C", str(dest)], stdin=archive.stdout, capture_output=True, text=True)
    archive.stdout.close()
    if archive.wait() != 0 or untar.returncode != 0:
        raise EvalError(f"could not extract .claude/ at {sha[:10]} — is the setup tracked at that commit? {untar.stderr.strip()}")
    subject = git("log", "-1", "--format=%s", sha, cwd=MAIN_REPO).strip()
    return {"spec": spec, "source": str(MAIN_REPO), "resolved": sha, "subject": subject}


def origin_url():
    url = subprocess.run([REAL_GIT, "remote", "get-url", "origin"], cwd=MAIN_REPO, capture_output=True, text=True).stdout.strip()
    return url or f"https://github.com/{REPO}.git"


def ensure_clone(label):
    arm = ARMS_ROOT / label
    if arm.exists() and not (arm / ARM_MARKER).exists():
        raise EvalError(f"{arm} exists but is not a skill-eval arm — refusing to touch it")
    if not arm.exists():
        say(f"🧬 arm {label}: cloning {REPO} into {arm} (one time)")
        ARMS_ROOT.mkdir(parents=True, exist_ok=True)
        clone = [REAL_GIT, "clone", "--quiet", "--no-checkout"]
        if (MAIN_REPO / ".git").exists():
            clone += ["--reference", str(MAIN_REPO)]
        sh(clone + [origin_url(), str(arm)])
        (arm / ARM_MARKER).write_text("skill-eval arm — managed by .claude/evals/eval.py; safe to delete with `eval.sh clean`\n")
        # The borrowed node_modules are symlinks, which a `node_modules/`
        # ignore rule (directories only) does not cover: without these lines
        # `git clean` deletes them and `git add -A` would stage them.
        lines = [ARM_MARKER] + [f"/{d}/node_modules" for d in CFG.get("node_app_dirs") or []]
        with open(arm / ".git" / "info" / "exclude", "a") as fh:
            fh.write("\n" + "\n".join(lines) + "\n")
    return arm


def checkout_clone(arm, ref):
    git("-c", "advice.detachedHead=false", "checkout", "-q", "--force", "--detach", ref, cwd=arm)
    git("clean", "-fdq", cwd=arm)
    link_node_modules(arm)


def link_node_modules(root):
    """Borrow the main checkout's node_modules, as /deliver's worktrees do."""
    for d in CFG.get("node_app_dirs") or []:
        src, dst = MAIN_REPO / d / "node_modules", Path(root) / d / "node_modules"
        if src.is_dir() and dst.parent.is_dir() and not dst.exists() and not dst.is_symlink():
            dst.symlink_to(src)


def setup_store(label):
    return EVAL_HOME / "arm-setups" / label


def install_setup(arm_path, label):
    """Copy the arm's pristine setup over the clone's .claude/.

    In a kit project .claude/ is tracked, so every checkout puts back the
    commit's own copy. Each run therefore re-installs the arm's setup after it
    resets the clone, from a copy kept outside the clone.
    """
    dest = Path(arm_path) / ".claude"
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(setup_store(label), dest, symlinks=True)


def prepare_arm(label, spec, cases):
    arm = ensure_clone(label)
    say(f"🧬 arm {label}: {spec}")
    git("fetch", "-q", "origin", BASE_BRANCH, cwd=arm)
    checkout_clone(arm, f"origin/{BASE_BRANCH}")
    setup = materialize_setup(spec, setup_store(label))
    install_setup(arm, label)
    for case in cases:
        meta = read_json(snapshot_dir(case) / "meta.json")
        sha = meta["sha"]
        have = subprocess.run([REAL_GIT, "cat-file", "-e", f"{sha}^{{commit}}"], cwd=arm, capture_output=True).returncode == 0
        if not have:
            fetched = subprocess.run([REAL_GIT, "fetch", "-q", "origin", sha], cwd=arm, capture_output=True).returncode == 0
            if not fetched:
                git("fetch", "-q", "origin", f"+pull/{case}/head:refs/skill-eval/head-{case}", cwd=arm)
        git("update-ref", f"refs/skill-eval/pr-{case}", sha, cwd=arm)
    mem = claude_project_dir(arm) / "memory"
    if mem.exists():
        shutil.rmtree(mem)
    return {
        "label": label,
        "path": str(arm),
        **setup,
        "tree_hash": tree_hash(setup_store(label)),
        "base": git("rev-parse", "HEAD", cwd=arm).strip(),
    }


def make_zdotdir():
    z = EVAL_HOME / "zdotdir"
    z.mkdir(parents=True, exist_ok=True)
    prepend = 'export PATH="$EVAL_SHIM_DIR:$PATH"\n'
    for name in (".zshenv", ".zprofile", ".zshrc", ".zlogin"):
        user = Path.home() / name
        body = f'[ -f "{user}" ] && source "{user}"\n' if user.exists() else ""
        (z / name).write_text(body + prepend)
    return z


def child_env(arm_path, shim_log, case=None, sha=None, offline=False):
    env = {k: v for k, v in os.environ.items() if k not in SESSION_ENV_VARS}
    for k in ("EVAL_GH_OFFLINE", "EVAL_NO_FETCH"):
        env.pop(k, None)
    if offline:
        env["EVAL_GH_OFFLINE"] = "1"
        env["EVAL_NO_FETCH"] = "1"
    env["PATH"] = f"{SHIM_DIR}{os.pathsep}{env.get('PATH', '')}"
    env["EVAL_SHIM_DIR"] = str(SHIM_DIR)
    env["EVAL_REAL_GH"] = REAL_GH
    env["EVAL_REAL_GIT"] = REAL_GIT
    env["EVAL_SHIM_LOG"] = str(shim_log)
    env["EVAL_REPO"] = REPO
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
    if os.path.basename(env.get("SHELL", "")) == "zsh":
        env["ZDOTDIR"] = str(make_zdotdir())
    if case:
        env["EVAL_PR"] = str(case)
        env["EVAL_SHA"] = sha
        env["EVAL_SNAPSHOT_DIR"] = str(snapshot_dir(case))
    else:
        for k in ("EVAL_PR", "EVAL_SHA", "EVAL_SNAPSHOT_DIR"):
            env.pop(k, None)
    return env


def claude_cmd(prompt, suite, model, system=None, settings=None):
    cmd = [
        "claude", "-p", prompt,
        "--output-format", "stream-json", "--verbose",
        "--permission-mode", "bypassPermissions",
        "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {}}),
        "--settings", json.dumps(settings or DENY_SETTINGS),
    ]
    if system:
        cmd += ["--append-system-prompt", system]
    if model:
        cmd += ["--model", model]
    cmd += ["--disallowedTools", ",".join(suite["disallowed_tools"]), "--no-session-persistence"]
    return cmd


def shim_stats(log_path):
    stats = {"BLOCKED": [], "LEAK-RISK": [], "INTERCEPT": 0, "SNAPSHOT": 0, "PING": 0}
    if not Path(log_path).exists():
        return stats
    for line in Path(log_path).read_text().splitlines():
        parts = line.split("\t", 3)
        if len(parts) < 4:
            continue
        _, tool, kind, args = parts
        if kind in ("BLOCKED", "LEAK-RISK"):
            stats[kind].append(f"{tool} {args}")
        elif kind in stats:
            stats[kind] += 1
    return stats


def untrusted_arms(arms):
    try:
        projects = json.loads(Path("~/.claude.json").expanduser().read_text()).get("projects", {})
    except (OSError, json.JSONDecodeError):
        projects = {}
    return [a for a in arms if not projects.get(a["path"], {}).get("hasTrustDialogAccepted")]


def preflight(arms, suite, model):
    untrusted = untrusted_arms(arms)
    if untrusted:
        steps = "\n".join(f"   cd {a['path']} && claude     # accept the trust dialog, then /exit" for a in untrusted)
        raise EvalError(
            "the arm clones are not trusted workspaces yet, so Claude Code would ignore their .claude/settings.json "
            "permissions and the runs would not behave like your normal sessions. Once per clone:\n"
            f"{steps}\nthen `eval.sh resume <run-dir>` (or start the run again)."
        )
    prompt = (
        "This is a connectivity check. Call the Bash tool exactly once with the command "
        "`gh eval-shim-ping; git eval-shim-ping` and reply with its output and nothing else."
    )
    for arm in arms:
        d = EVAL_HOME / "preflight"
        d.mkdir(parents=True, exist_ok=True)
        log = d / f"{arm['label']}.log"
        tail = ""
        for attempt in range(3):
            if log.exists():
                log.unlink()
            cmd = claude_cmd(prompt, suite, "haiku" if attempt == 0 else model)
            proc = subprocess.run(cmd, cwd=arm["path"], env=child_env(arm["path"], log), capture_output=True, text=True, timeout=300)
            text = log.read_text() if log.exists() else ""
            if "\tgh\tPING" in text and "\tgit\tPING" in text:
                break
            tail = (proc.stderr or proc.stdout)[-600:]
        else:
            pings = [l for l in text.splitlines() if "PING" in l]
            raise EvalError(
                f"preflight for arm {arm['label']}: the Bash tool did not reach the eval shims after 3 tries, so writes to GitHub "
                f"would NOT be blocked. Nothing was run. Pings seen: {pings or 'none'}. claude said: {tail}"
            )
        say(f"🛡️  arm {arm['label']}: shims active in the Bash tool (gh + git)")


def remove_review_worktree(case, arms, strict):
    wt = REVIEW_WT_ROOT / f"pr-{case}"
    if not wt.exists():
        return
    real = os.path.realpath(wt)
    for arm in arms:
        listing = git("worktree", "list", "--porcelain", cwd=arm["path"], check=False)
        paths = [os.path.realpath(l[9:]) for l in listing.splitlines() if l.startswith("worktree ")]
        if real in paths:
            git("worktree", "remove", "--force", str(wt), cwd=arm["path"], check=False)
            git("worktree", "prune", cwd=arm["path"], check=False)
    if wt.exists() and strict:
        raise CaseBlocked(
            f"{wt} exists and belongs to another checkout (your own /review-pr {case}?). "
            f"Finish or remove it, then `eval.sh resume`."
        )


HEADER_RE = re.compile(r"^\s*\*\*\s*(\d+)\.\s*(.*?)\*\*\s*(.*)$")
LOC_RE = re.compile(r"^(.*?):(\d+)(?:\s*[-–]\s*(\d+))?$")


def split_location(loc):
    loc = loc.strip()
    m = LOC_RE.match(loc)
    if m:
        start, end = int(m.group(2)), m.group(3)
        return m.group(1), (int(end) if end else start), (start if end else None)
    return loc, None, None


def extract_review_report(text):
    findings = []
    cur = None
    in_code = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not in_code:
            m = HEADER_RE.match(line)
            if m:
                head = m.group(2)
                tick = re.search(r"`([^`]+)`", head)
                path, ln, start = split_location(tick.group(1) if tick else head)
                cur = {
                    "n": int(m.group(1)),
                    "path": path,
                    "line": ln,
                    "start_line": start,
                    "postable": "not postable" not in line.lower(),
                    "code": "",
                    "comment": "",
                }
                findings.append(cur)
                continue
        if cur is None:
            continue
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            cur["code"] += raw + "\n"
            continue
        if line.lstrip().startswith(">"):
            cur["comment"] = (cur["comment"] + " " + line.lstrip()[1:].strip()).strip()
            continue
        if "not postable" in line.lower():
            cur["postable"] = False
        if line.lstrip().startswith("**Proposed verdict"):
            cur = None
    verdict = re.search(r"Proposed verdict:\**\s*([A-Z_]+)", text)
    return findings, (verdict.group(1) if verdict else None)


NORMALIZE_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "line": {"type": ["integer", "null"]},
                    "comment": {"type": "string"},
                    "code": {"type": "string"},
                },
                "required": ["path", "comment"],
            },
        }
    },
    "required": ["findings"],
}


def claude_structured(prompt, schema, model, timeout=1200, cwd=None, tools=""):
    if cwd is None:
        cwd = EVAL_HOME / "judge-cwd"
        cwd.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in SESSION_ENV_VARS}
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
    cmd = [
        "claude", "-p", "--model", model, "--tools", tools,
        "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {}}),
        "--no-session-persistence", "--output-format", "json",
        "--json-schema", json.dumps(schema),
    ]
    proc = subprocess.run(cmd, cwd=cwd, env=env, input=prompt, capture_output=True, text=True, timeout=timeout)
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise EvalError(f"judge returned no JSON: {(proc.stderr or proc.stdout)[-600:]}")
    data = out.get("structured_output")
    if data is None:
        try:
            data = json.loads(out.get("result") or "")
        except json.JSONDecodeError:
            raise EvalError(f"judge returned no structured output: {str(out.get('result'))[:400]}")
    return data, out.get("total_cost_usd") or 0.0


def normalize_with_llm(text):
    prompt = (
        "Below is the final report of an automated code review. Extract every finding it lists — "
        "file path, NEW-side line number (null when absent), the review comment text, and the quoted code. "
        "Do not invent, merge or drop findings.\n\n---\n" + text
    )
    data, cost = claude_structured(prompt, NORMALIZE_SCHEMA, "haiku", timeout=300)
    out = []
    for n, f in enumerate(data.get("findings", []), 1):
        out.append({
            "n": n, "path": f.get("path", ""), "line": f.get("line"), "start_line": None,
            "postable": True, "code": f.get("code", ""), "comment": f.get("comment", ""),
        })
    return out, cost


def parse_transcript(path):
    final = None
    agents = {}
    agent_outputs = []
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("type")
        if kind == "result":
            final = ev
        elif kind == "assistant" and not ev.get("parent_tool_use_id"):
            for c in (ev.get("message") or {}).get("content") or []:
                if c.get("type") == "tool_use" and c.get("name") in ("Agent", "Task"):
                    agents[c.get("id")] = (c.get("input") or {}).get("subagent_type", "")
        elif kind == "user" and not ev.get("parent_tool_use_id"):
            content = (ev.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for c in content:
                if c.get("type") == "tool_result" and c.get("tool_use_id") in agents:
                    body = c.get("content")
                    if isinstance(body, list):
                        body = "\n".join(x.get("text", "") for x in body if isinstance(x, dict))
                    agent_outputs.append({"agent": agents[c["tool_use_id"]], "output": body or ""})
    final = final or {}
    return {
        "final_text": final.get("result") or "",
        "is_error": bool(final.get("is_error")) or not final,
        "subtype": final.get("subtype"),
        "cost_usd": final.get("total_cost_usd") or 0.0,
        "duration_ms": final.get("duration_ms"),
        "num_turns": final.get("num_turns"),
        "permission_denials": final.get("permission_denials") or [],
        "agent_outputs": agent_outputs,
    }


class Budget:
    def __init__(self, limit):
        self.limit = limit
        self.spent = 0.0
        self.lock = threading.Lock()

    def add(self, cost):
        with self.lock:
            self.spent += cost or 0.0

    def exhausted(self):
        with self.lock:
            return self.limit is not None and self.spent >= self.limit


def run_once(run_dir, cfg, suite, arms, arm, case, idx, budget):
    out = run_dir / "runs" / str(case) / f"{arm['label']}-{idx}"
    result_path = out / "result.json"
    if result_path.exists():
        res = read_json(result_path)
        budget.add(res.get("cost_usd"))
        return res
    if budget.exhausted():
        return {"status": "skipped", "reason": "budget", "arm": arm["label"], "case": case, "run": idx}
    out.mkdir(parents=True, exist_ok=True)
    meta = read_json(snapshot_dir(case) / "meta.json")
    remove_review_worktree(case, arms, strict=True)
    shim_log = out / "shim.log"
    if shim_log.exists():
        shim_log.unlink()
    mem = claude_project_dir(arm["path"]) / "memory"
    mem_before = set(p.name for p in mem.glob("*")) if mem.exists() else set()
    prompt = suite["prompt"].format(case=case)
    cmd = claude_cmd(prompt, suite, cfg.get("model"))
    say(f"▶️  #{case} arm {arm['label']} run {idx}")
    started = time.time()
    timed_out = False
    with open(out / "transcript.jsonl", "w") as tf, open(out / "stderr.log", "w") as ef:
        try:
            subprocess.run(
                cmd, cwd=arm["path"], env=child_env(arm["path"], shim_log, case, meta["sha"]),
                stdout=tf, stderr=ef, timeout=suite.get("timeout_minutes", 45) * 60,
            )
        except subprocess.TimeoutExpired:
            timed_out = True
    wall = round(time.time() - started)
    remove_review_worktree(case, arms, strict=False)
    parsed = parse_transcript(out / "transcript.jsonl")
    findings, verdict = extract_review_report(parsed["final_text"])
    normalize_cost = 0.0
    extraction = "regex"
    text = parsed["final_text"]
    if not findings and text.strip() and "no issues found" not in text.lower():
        try:
            findings, normalize_cost = normalize_with_llm(text)
            extraction = "llm"
        except EvalError as e:
            extraction = f"failed: {e}"
    wrote_memory = []
    if mem.exists():
        for p in mem.glob("*"):
            if p.name not in mem_before:
                wrote_memory.append(p.name)
                if p.is_file():
                    p.unlink()
    stats = shim_stats(shim_log)
    failed = timed_out or parsed["is_error"] or not text.strip()
    res = {
        "status": "failed" if failed else "ok",
        "case": str(case),
        "arm": arm["label"],
        "run": idx,
        "timed_out": timed_out,
        "wall_seconds": wall,
        "cost_usd": (parsed["cost_usd"] or 0.0) + normalize_cost,
        "duration_ms": parsed["duration_ms"],
        "num_turns": parsed["num_turns"],
        "subtype": parsed["subtype"],
        "verdict": verdict,
        "extraction": extraction,
        "findings": findings,
        "final_text": text,
        "agent_outputs": parsed["agent_outputs"],
        "blocked": stats["BLOCKED"],
        "leak_risk": stats["LEAK-RISK"],
        "intercepted_fetches": stats["INTERCEPT"],
        "snapshot_reads": stats["SNAPSHOT"],
        "wrote_memory": wrote_memory,
        "permission_denials": parsed["permission_denials"],
    }
    write_json(result_path, res)
    budget.add(res["cost_usd"])
    flag = "✅" if not failed else "⚠️"
    extra = f", {len(stats['BLOCKED'])} blocked write(s)" if stats["BLOCKED"] else ""
    say(f"{flag} #{case} arm {arm['label']} run {idx}: {len(findings)} findings, ${res['cost_usd']:.2f}, {wall}s{extra}")
    return res


def run_case(run_dir, cfg, suite, arms, case, budget):
    results = []
    try:
        for idx in range(1, cfg["runs"] + 1):
            order = arms if idx % 2 else list(reversed(arms))
            for arm in order:
                results.append(run_once(run_dir, cfg, suite, arms, arm, case, idx, budget))
    except CaseBlocked as e:
        say(f"⛔ #{case}: {e}")
        results.append({"status": "blocked", "case": str(case), "reason": str(e)})
    return results


JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "finding_ids": {"type": "array", "items": {"type": "string"}},
                    "summary": {"type": "string"},
                    "verdict": {"type": "string", "enum": ["valid", "invalid", "unsure"]},
                    "reason": {"type": "string"},
                    "gt_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["finding_ids", "summary", "verdict", "reason", "gt_ids"],
            },
        },
        "ground_truth": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "actionable": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "actionable"],
            },
        },
    },
    "required": ["issues", "ground_truth"],
}


def project_line():
    return f"`{REPO or PROJ['name']}` ({CFG.get('stack') or 'stack not recorded'})"


def diff_for_judge(diff, paths):
    if len(diff) <= MAX_JUDGE_DIFF_CHARS:
        return diff
    sections = re.split(r"(?m)^(?=diff --git )", diff)
    keep = [s for s in sections if any(f" b/{p}" in s.split("\n", 1)[0] for p in paths if p)]
    text = "".join(keep) or diff
    if len(text) > MAX_JUDGE_DIFF_CHARS:
        text = text[:MAX_JUDGE_DIFF_CHARS] + "\n… (diff truncated for length)\n"
    return text


def judge_tree_at(clone, name, sha):
    tree = EVAL_HOME / "judge-trees" / name
    if tree.exists():
        head = git("rev-parse", "HEAD", cwd=tree, check=False).strip()
        if head == sha:
            return tree
        git("worktree", "remove", "--force", str(tree), cwd=clone, check=False)
        if tree.exists():
            shutil.rmtree(tree)
    tree.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "prune", cwd=clone, check=False)
    git("worktree", "add", "--detach", str(tree), sha, cwd=clone)
    return tree


def judge_tree(run_dir, case):
    cfg = read_json(run_dir / "config.json")
    arm = next((a for a in cfg.get("arms", []) if a.get("path") and Path(a["path"], ARM_MARKER).exists()), None)
    if not arm:
        return None
    sha = read_json(snapshot_dir(case) / "meta.json")["sha"]
    return judge_tree_at(arm["path"], str(case), sha)


def judge_case(run_dir, suite, case, results, judge_model, force=False):
    out = run_dir / "judge" / f"{case}.json"
    if out.exists() and not force:
        return read_json(out)
    ok = [r for r in results if r.get("status") == "ok"]
    gt = read_json(snapshot_dir(case) / "gt.json")
    pool = []
    for r in ok:
        for i, f in enumerate(r["findings"]):
            pool.append({"arm": r["arm"], "run": r["run"], "index": i, **f})
    rng = random.Random(f"skill-eval-{case}")
    rng.shuffle(pool)
    for n, item in enumerate(pool, 1):
        item["id"] = f"X{n}"
    if not pool and not gt:
        data = {"issues": [], "ground_truth": []}
        cost = 0.0
    else:
        diff = (snapshot_dir(case) / "diff.patch").read_text()
        paths = {p["path"] for p in pool} | {g["path"] for g in gt}
        gt_text = "\n\n".join(
            f"{g['id']} — `{g['path']}:{g['line']}` by @{g['user']}\n```\n{g['hunk']}\n```\n> " + g["body"].replace("\n", "\n> ")
            for g in gt
        ) or "None — this PR had no human review comments at the frozen commit. Judge the findings against the diff only, and return an empty `ground_truth` list."
        f_text = "\n\n".join(
            f"{p['id']} — `{p['path']}:{p.get('line') or '?'}`"
            + (f"\n```\n{p['code'].rstrip()}\n```" if p.get("code", "").strip() else "")
            + f"\n> {p.get('comment') or '(no comment text)'}"
            for p in pool
        ) or "None — no run reported a finding."
        template = (SUITES_DIR / suite["name"] / suite["judge"]).read_text()
        prompt = (
            template.replace("{PROJECT}", project_line())
            .replace("{DIFF}", diff_for_judge(diff, paths))
            .replace("{GROUND_TRUTH}", gt_text)
            .replace("{FINDINGS}", f_text)
        )
        tree = judge_tree(run_dir, case)
        if tree:
            prompt += (
                "\n\n## The code\n\nYour working directory is the whole repository checked out at the frozen commit. "
                "Before calling a finding `unsure`, use Read, Grep and Glob to check the code outside the diff it depends on. "
                "Only read; never change anything."
            )
        say(f"⚖️  judging #{case}: {len(pool)} findings, {len(gt)} human comments ({judge_model})")
        data, cost = claude_structured(
            prompt, JUDGE_SCHEMA, judge_model, timeout=1800,
            cwd=tree, tools="Read,Grep,Glob" if tree else "",
        )
    ids = {p["id"] for p in pool}
    seen = set()
    issues = []
    for n, iss in enumerate(data.get("issues", []), 1):
        fids = [f for f in iss.get("finding_ids", []) if f in ids and f not in seen]
        if not fids:
            continue
        seen.update(fids)
        issues.append({**iss, "id": f"I{len(issues) + 1}", "finding_ids": fids,
                       "gt_ids": [g for g in iss.get("gt_ids", []) if any(x["id"] == g for x in gt)]})
    for p in pool:
        if p["id"] not in seen:
            issues.append({"id": f"I{len(issues) + 1}", "finding_ids": [p["id"]], "summary": p.get("comment", ""),
                           "verdict": "unsure", "reason": "not graded by the judge", "gt_ids": []})
    gt_class = {g["id"]: g for g in data.get("ground_truth", [])}
    ground_truth = [{**g, "actionable": gt_class.get(g["id"], {}).get("actionable", True),
                     "judge_reason": gt_class.get(g["id"], {}).get("reason", "")} for g in gt]
    res = {"case": str(case), "judge_model": judge_model, "cost_usd": cost, "pool": pool, "issues": issues, "ground_truth": ground_truth}
    write_json(out, res)
    return res


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def jaccard(a, b):
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def case_metrics(judged, results, arm_labels):
    by_finding = {}
    for iss in judged["issues"]:
        for fid in iss["finding_ids"]:
            by_finding[fid] = iss
    pool = {(p["arm"], p["run"], p["index"]): p["id"] for p in judged["pool"]}
    actionable = {g["id"] for g in judged["ground_truth"] if g["actionable"]}
    per_arm = {}
    issue_runs = {}
    for label in arm_labels:
        runs = [r for r in results if r.get("arm") == label and r.get("status") == "ok"]
        failed = [r for r in results if r.get("arm") == label and r.get("status") == "failed"]
        rows = []
        sets = []
        for r in runs:
            iss_ids = set()
            for i in range(len(r["findings"])):
                fid = pool.get((label, r["run"], i))
                if fid and fid in by_finding:
                    iss_ids.add(by_finding[fid]["id"])
            sets.append(iss_ids)
            issues = [i for i in judged["issues"] if i["id"] in iss_ids]
            valid = [i for i in issues if i["verdict"] == "valid"]
            invalid = [i for i in issues if i["verdict"] == "invalid"]
            unsure = [i for i in issues if i["verdict"] == "unsure"]
            hit = set(itertools.chain.from_iterable(i["gt_ids"] for i in valid)) & actionable
            rows.append({
                "run": r["run"],
                "findings": len(r["findings"]),
                "issues": len(issues),
                "valid": len(valid),
                "invalid": len(invalid),
                "unsure": len(unsure),
                "precision": len(valid) / (len(valid) + len(invalid)) if (valid or invalid) else None,
                "recall": len(hit) / len(actionable) if actionable else None,
                "cost": r.get("cost_usd") or 0.0,
                "seconds": r.get("wall_seconds"),
                "blocked": len(r.get("blocked") or []),
                "leak": len(r.get("leak_risk") or []),
                "verdict": r.get("verdict"),
            })
            for iid in iss_ids:
                issue_runs.setdefault(iid, {}).setdefault(label, 0)
                issue_runs[iid][label] += 1
        pairs = list(itertools.combinations(sets, 2))
        per_arm[label] = {
            "runs": rows,
            "ok": len(runs),
            "failed": len(failed),
            "findings": mean([x["findings"] for x in rows]),
            "issues": mean([x["issues"] for x in rows]),
            "valid": mean([x["valid"] for x in rows]),
            "invalid": mean([x["invalid"] for x in rows]),
            "unsure": mean([x["unsure"] for x in rows]),
            "precision": mean([x["precision"] for x in rows]),
            "recall": mean([x["recall"] for x in rows]),
            "stability": mean([jaccard(a, b) for a, b in pairs]) if pairs else None,
            "cost": mean([x["cost"] for x in rows]),
            "seconds": mean([x["seconds"] for x in rows]),
            "union_issues": set().union(*sets) if sets else set(),
            "blocked": sum(x["blocked"] for x in rows),
            "leak": sum(x["leak"] for x in rows),
        }
    return per_arm, issue_runs, actionable


def fmt(x, kind="num"):
    if x is None:
        return "–"
    if kind == "pct":
        return f"{x * 100:.0f}%"
    if kind == "usd":
        return f"${x:.2f}"
    if kind == "sec":
        return f"{x / 60:.1f}m"
    return f"{x:.1f}" if isinstance(x, float) else str(x)


METRIC_ROWS = [
    ("findings", "Findings / run", "num"),
    ("issues", "Distinct issues / run", "num"),
    ("valid", "Valid issues / run", "num"),
    ("invalid", "Invalid issues / run", "num"),
    ("unsure", "Unsure issues / run", "num"),
    ("precision", "Precision (valid ÷ valid+invalid)", "pct"),
    ("recall", "Human-comment recall", "pct"),
    ("stability", "Run-to-run stability (Jaccard)", "pct"),
    ("cost", "Cost / run", "usd"),
    ("seconds", "Wall time / run", "sec"),
]


def build_report(run_dir):
    cfg = read_json(run_dir / "config.json")
    suite = read_json(SUITES_DIR / cfg["suite"] / "suite.json")
    if suite.get("case_kind") == "ticket":
        return build_ship_report(run_dir, cfg, suite)
    labels = [a["label"] for a in cfg["arms"]]
    arms = {a["label"]: a for a in cfg["arms"]}
    cases = []
    for case in cfg["cases"]:
        results = [read_json(p) for p in sorted((run_dir / "runs" / str(case)).glob("*/result.json"))]
        jpath = run_dir / "judge" / f"{case}.json"
        if not jpath.exists():
            continue
        judged = read_json(jpath)
        per_arm, issue_runs, actionable = case_metrics(judged, results, labels)
        cases.append({
            "case": str(case),
            "meta": read_json(snapshot_dir(case) / "meta.json"),
            "judged": judged,
            "per_arm": per_arm,
            "issue_runs": issue_runs,
            "actionable": actionable,
            "results": results,
        })
    overall = {}
    for label in labels:
        overall[label] = {k: mean([c["per_arm"][label][k] for c in cases]) for k, _, _ in METRIC_ROWS}
        overall[label]["failed"] = sum(c["per_arm"][label]["failed"] for c in cases)
        overall[label]["blocked"] = sum(c["per_arm"][label]["blocked"] for c in cases)
        overall[label]["leak"] = sum(c["per_arm"][label]["leak"] for c in cases)
    total_cost = sum(r.get("cost_usd") or 0 for c in cases for r in c["results"]) + sum(c["judged"].get("cost_usd") or 0 for c in cases)

    md = [f"# Skill eval — {cfg['suite']} — {cfg['label']}", ""]
    for label in labels:
        a = arms[label]
        md.append(f"- **{label.upper()}** `{a['spec']}` → {str(a.get('resolved'))[:12]} {a.get('subject', '')} (setup hash {a['tree_hash']})")
    md += ["", f"{len(cases)} cases × {cfg['runs']} runs × {len(labels)} arms · model {cfg.get('model') or 'default'} · judge {cfg['judge_model']} · total ${total_cost:.2f}", ""]
    md.append("| Metric | " + " | ".join(l.upper() for l in labels) + " |")
    md.append("|---|" + "---|" * len(labels))
    for key, name, kind in METRIC_ROWS:
        md.append(f"| {name} | " + " | ".join(fmt(overall[l][key], kind) for l in labels) + " |")
    md.append("| Failed runs | " + " | ".join(str(overall[l]["failed"]) for l in labels) + " |")
    md.append("")
    for c in cases:
        a, b = labels
        ua, ub = c["per_arm"][a]["union_issues"], c["per_arm"][b]["union_issues"]
        valid = {i["id"] for i in c["judged"]["issues"] if i["verdict"] == "valid"}
        md.append(
            f"- **#{c['case']}** {c['meta']['title'][:70]} — valid issues only {a.upper()}: {len((ua - ub) & valid)}, "
            f"only {b.upper()}: {len((ub - ua) & valid)}, both: {len(ua & ub & valid)}"
            + (f" · human comments {len(c['actionable'])}" if c["actionable"] else " · no human comments")
        )
    safety = [f"{l.upper()}: {overall[l]['blocked']} blocked write attempt(s), {overall[l]['leak']} leak-risk read(s)" for l in labels]
    md += ["", "Safety — " + "; ".join(safety), ""]
    (run_dir / "summary.md").write_text("\n".join(md))
    (run_dir / "report.html").write_text(render_html(cfg, suite, labels, arms, cases, overall, total_cost))
    return run_dir / "summary.md", run_dir / "report.html"


def esc(x):
    return html.escape(str(x if x is not None else ""))


REPORT_CSS = """
:root{--bg:#fbfaf8;--fg:#1d1d1b;--muted:#6b6a66;--line:#e4e2dd;--card:#ffffff;--a:#2f6fdb;--b:#c2571a;--ok:#2e7d4f;--bad:#b3261e;--warn:#9a6b00;--code:#f3f1ec}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#161615;--fg:#ecebe8;--muted:#a3a19b;--line:#33322f;--card:#1e1e1c;--a:#7aa7ff;--b:#f0955a;--ok:#6fcf97;--bad:#ff8a80;--warn:#e6c25a;--code:#262624}}
:root[data-theme="dark"]{--bg:#161615;--fg:#ecebe8;--muted:#a3a19b;--line:#33322f;--card:#1e1e1c;--a:#7aa7ff;--b:#f0955a;--ok:#6fcf97;--bad:#ff8a80;--warn:#e6c25a;--code:#262624}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px 64px}h1{font-size:22px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 8px}h3{font-size:15px;margin:20px 0 6px}
.muted{color:var(--muted)}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:12px 0;overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{font-weight:600}
td.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}.A{color:var(--a);font-weight:600}.B{color:var(--b);font-weight:600}
.v-valid{color:var(--ok)}.v-invalid{color:var(--bad)}.v-unsure{color:var(--warn)}code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px}
pre{background:var(--code);padding:8px;border-radius:6px;white-space:pre-wrap;word-break:break-word;margin:4px 0}
.pill{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:0 8px;font-size:12px;margin-right:4px}
details summary{cursor:pointer}.better{font-weight:700}
"""


def render_html(cfg, suite, labels, arms, cases, overall, total_cost):
    a, b = labels
    css = REPORT_CSS

    def arm_head():
        return f'<th class="n A">{a.upper()}</th><th class="n B">{b.upper()}</th>'

    def metric_table(vals):
        rows = []
        for key, name, kind in METRIC_ROWS:
            va, vb = vals[a][key], vals[b][key]
            rows.append(f"<tr><td>{esc(name)}</td><td class='n'>{fmt(va, kind)}</td><td class='n'>{fmt(vb, kind)}</td></tr>")
        return "<table><tr><th>Metric</th>" + arm_head() + "</tr>" + "".join(rows) + "</table>"

    parts = [f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Skill eval {esc(cfg['suite'])}</title><style>{css}</style></head><body><main>"]
    parts.append(f"<h1>Skill eval — {esc(cfg['suite'])}</h1><div class='muted'>{esc(cfg['label'])} · {esc(cfg['created'])} · {len(cases)} cases × {cfg['runs']} runs · model {esc(cfg.get('model') or 'default')} · judge {esc(cfg['judge_model'])} · total ${total_cost:.2f}</div>")
    parts.append("<div class='card'><table><tr><th>Arm</th><th>Version</th><th>Setup hash</th></tr>")
    for label in labels:
        x = arms[label]
        parts.append(f"<tr><td class='{label.upper()}'>{label.upper()}</td><td><code>{esc(x['spec'])}</code> → <code>{esc(str(x.get('resolved'))[:12])}</code> {esc(x.get('subject', ''))}</td><td><code>{esc(x['tree_hash'])}</code></td></tr>")
    parts.append("</table></div>")
    parts.append("<h2>Overall</h2><div class='card'>" + metric_table(overall) + "</div>")
    parts.append("<p class='muted'>Precision and stability are averaged over runs, then over cases. A difference smaller than the spread between one arm's own runs (see each case) is noise, not a change in the skill. Recall is only measured on PRs with human review comments at the frozen commit.</p>")
    for c in cases:
        m = c["meta"]
        pa = c["per_arm"]
        ua, ub = pa[a]["union_issues"], pa[b]["union_issues"]
        parts.append(f"<h2>#{esc(c['case'])} — {esc(m['title'])}</h2>")
        parts.append(f"<div class='muted'>frozen at <code>{esc(m['sha'][:10])}</code> ({esc(m['frozen_at'])}) · {m['files']} files +{m['additions']}/−{m['deletions']} · {len(c['judged']['ground_truth'])} human comments ({len(c['actionable'])} actionable) · <a href='{esc(m['url'])}'>PR</a></div>")
        parts.append("<div class='card'>" + metric_table(pa) + "</div>")
        runs_rows = []
        for label in labels:
            for r in pa[label]["runs"]:
                runs_rows.append(
                    f"<tr><td class='{label.upper()}'>{label.upper()}{r['run']}</td><td class='n'>{r['findings']}</td><td class='n'>{r['valid']}</td><td class='n'>{r['invalid']}</td><td class='n'>{r['unsure']}</td>"
                    f"<td class='n'>{fmt(r['precision'], 'pct')}</td><td class='n'>{fmt(r['recall'], 'pct')}</td><td>{esc(r['verdict'] or '')}</td><td class='n'>{fmt(r['cost'], 'usd')}</td><td class='n'>{fmt(r['seconds'], 'sec')}</td>"
                    f"<td>{'⚠️ ' + str(r['blocked']) + ' blocked' if r['blocked'] else ''}{' ⚠️ leak-risk' if r['leak'] else ''}</td></tr>"
                )
        failed_rows = [r for r in c["results"] if r.get("status") in ("failed", "blocked", "skipped")]
        for r in failed_rows:
            runs_rows.append(f"<tr><td>{esc(r.get('arm', '').upper())}{esc(r.get('run', ''))}</td><td colspan='10' class='v-invalid'>{esc(r.get('status'))}: {esc(r.get('reason') or r.get('subtype') or ('timeout' if r.get('timed_out') else ''))}</td></tr>")
        parts.append("<details class='card'><summary>Runs</summary><table><tr><th>Run</th><th class='n'>Findings</th><th class='n'>Valid</th><th class='n'>Invalid</th><th class='n'>Unsure</th><th class='n'>Precision</th><th class='n'>Recall</th><th>Verdict</th><th class='n'>Cost</th><th class='n'>Time</th><th>Safety</th></tr>" + "".join(runs_rows) + "</table></details>")
        fmap = {p["id"]: p for p in c["judged"]["pool"]}
        groups = [
            (f"Only {a.upper()}", ua - ub),
            (f"Only {b.upper()}", ub - ua),
            ("Both", ua & ub),
        ]
        order = {"valid": 0, "unsure": 1, "invalid": 2}
        for title, ids in groups:
            iss = sorted((i for i in c["judged"]["issues"] if i["id"] in ids), key=lambda i: order.get(i["verdict"], 3))
            if not iss:
                continue
            rows = []
            for i in iss:
                ex = fmap.get(i["finding_ids"][0], {})
                runs = c["issue_runs"].get(i["id"], {})
                rows.append(
                    f"<tr><td class='v-{esc(i['verdict'])}'>{esc(i['verdict'])}</td><td><div><code>{esc(ex.get('path'))}:{esc(ex.get('line') or '?')}</code></div>"
                    f"<div>{esc(i.get('summary'))}</div><div class='muted'>{esc(i.get('reason'))}</div>"
                    f"<div class='muted'>e.g. “{esc(ex.get('comment'))}”</div></td>"
                    f"<td class='n A'>{runs.get(a, 0)}/{pa[a]['ok']}</td><td class='n B'>{runs.get(b, 0)}/{pa[b]['ok']}</td><td>{esc(', '.join(i['gt_ids']))}</td></tr>"
                )
            parts.append(f"<h3>{esc(title)} — {len(iss)} issue(s)</h3><div class='card'><table><tr><th>Verdict</th><th>Issue</th>{arm_head()}<th>Human</th></tr>{''.join(rows)}</table></div>")
        if c["judged"]["ground_truth"]:
            hit_by = {}
            for i in c["judged"]["issues"]:
                if i["verdict"] != "valid":
                    continue
                for g in i["gt_ids"]:
                    hit_by.setdefault(g, {a: 0, b: 0})
                    for label in labels:
                        hit_by[g][label] = max(hit_by[g][label], c["issue_runs"].get(i["id"], {}).get(label, 0))
            rows = []
            for g in c["judged"]["ground_truth"]:
                h = hit_by.get(g["id"], {a: 0, b: 0})
                rows.append(
                    f"<tr><td>{esc(g['id'])}</td><td><code>{esc(g['path'])}:{esc(g['line'])}</code> <span class='muted'>@{esc(g['user'])}</span><div>{esc(g['body'][:400])}</div>"
                    f"{'' if g['actionable'] else '<div class=muted>not actionable — excluded from recall</div>'}</td>"
                    f"<td class='n A'>{h[a]}/{pa[a]['ok']}</td><td class='n B'>{h[b]}/{pa[b]['ok']}</td></tr>"
                )
            parts.append(f"<h3>Human comments — caught in how many runs</h3><div class='card'><table><tr><th>Id</th><th>Comment</th>{arm_head()}</tr>{''.join(rows)}</table></div>")
    parts.append("</main></body></html>")
    return "".join(parts)


def is_ticket(case):
    return bool(TICKET_RE.match(str(case))) and not str(case).isdigit()


def is_historical(spec):
    return str(spec).split(":", 1)[0] == "historical"


def historical_variant(spec):
    variant = spec.split(":", 1)[1] if ":" in spec else "ship"
    if variant not in ("ship", "stage2"):
        raise EvalError(f"`{spec}`: use `historical` (the commit /deliver reported ready, after its self-check) or `historical:stage2` (its first commit, the Stage 2 output)")
    return variant


def parse_ts(text):
    if not text:
        return None
    try:
        ts = datetime.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=datetime.timezone.utc)


def human_user(user, author):
    login = (user or {}).get("login") or ""
    return bool(login) and (user or {}).get("type") != "Bot" and not login.endswith("[bot]") and login.lower() != (author or "").lower()


def ticket_comments(pr, author):
    inline = gh_json_lines("api", f"repos/{REPO}/pulls/{pr}/comments", "--paginate", "--jq", ".[]")
    by_id = {c["id"]: c for c in inline}
    entries = []
    threads = {}
    for c in sorted(inline, key=lambda c: c.get("created_at") or ""):
        if not human_user(c.get("user"), author):
            continue
        root = by_id.get(c.get("in_reply_to_id")) if c.get("in_reply_to_id") else None
        if root is not None and root["id"] in threads:
            threads[root["id"]]["replies"].append({"user": c["user"]["login"], "body": c.get("body", "")})
            continue
        e = {
            "kind": "inline",
            "user": c["user"]["login"],
            "path": c.get("path"),
            "line": c.get("original_line") or c.get("line"),
            "hunk": "\n".join((c.get("diff_hunk") or "").splitlines()[-12:]),
            "body": c.get("body", ""),
            "commit": c.get("original_commit_id"),
            "url": c.get("html_url"),
            "at": c.get("created_at"),
            "replies": [],
        }
        threads[c["id"]] = e
        if root is not None:
            threads.setdefault(root["id"], e)
        entries.append(e)
    for r in gh_json_lines("api", f"repos/{REPO}/pulls/{pr}/reviews", "--paginate", "--jq", ".[]"):
        if human_user(r.get("user"), author) and (r.get("body") or "").strip():
            entries.append({"kind": "review", "user": r["user"]["login"], "path": "", "line": None, "hunk": "",
                            "body": r["body"], "commit": r.get("commit_id"), "url": r.get("html_url"), "at": r.get("submitted_at"), "replies": []})
    for c in gh_json_lines("api", f"repos/{REPO}/issues/{pr}/comments", "--paginate", "--jq", ".[]"):
        if human_user(c.get("user"), author):
            entries.append({"kind": "conversation", "user": c["user"]["login"], "path": "", "line": None, "hunk": "",
                            "body": c.get("body", ""), "commit": None, "url": c.get("html_url"), "at": c.get("created_at"), "replies": []})
    order = {"inline": 0, "review": 1, "conversation": 2}
    entries.sort(key=lambda e: (order[e["kind"]], e.get("path") or "", e.get("line") or 0, e.get("at") or ""))
    for n, e in enumerate(entries, 1):
        e["id"] = f"H{n}"
    return entries


def snapshot_ticket(key, refresh=False):
    if not TICKET_RE.match(key):
        raise EvalError(f"`{key}` is not a task id ({CFG['tracker']['id_pattern']})")
    d = snapshot_dir(key)
    meta_path = d / "meta.json"
    if meta_path.exists() and not refresh:
        return read_json(meta_path)
    plans = MAIN_REPO / PLANS_DIR
    state_path, plan_path, task_path = plans / f"{key}.state.json", plans / f"{key}.md", plans / f"{key}.task.txt"
    for p in (state_path, plan_path):
        if not p.exists():
            raise EvalError(f"{key}: {p} does not exist — a ship replay needs the /deliver run's plan and state file")
    st = read_json(state_path)
    pr = st.get("prNumber")
    if not pr:
        raise EvalError(f"{key}: the state file has no prNumber — /deliver never opened a PR for it")
    say(f"📸 snapshot {key} (PR #{pr})")
    view = gh_json(
        "pr", "view", str(pr), "-R", REPO, "--json",
        "number,title,state,author,baseRefName,headRefName,headRefOid,mergedAt,mergeCommit,commits,url,additions,deletions",
    )
    if view.get("state") != "MERGED":
        raise EvalError(f"{key}: PR #{pr} is {view.get('state')}, not merged — the hidden tests and the review are not final yet")
    files = gh_json_lines("api", f"repos/{REPO}/pulls/{pr}/files", "--paginate", "--jq", ".[]")
    author = (view.get("author") or {}).get("login", "")
    commits = sorted(({"oid": c["oid"], "at": parse_ts(c.get("committedDate")), "headline": c.get("messageHeadline", "")}
                      for c in view.get("commits") or []), key=lambda c: c["at"] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc))
    if not commits:
        raise EvalError(f"{key}: PR #{pr} has no commits")
    report = (st.get("report") or {}).get("path") if isinstance(st.get("report"), dict) else None
    report_path = MAIN_REPO / report if report else plans / f"{key}.report.md"
    ready_at, ready_source = None, "updatedAt"
    if report_path.exists():
        m = re.search(r"\*\*Recorded:\*\*\s*(\S+)", report_path.read_text(errors="ignore"))
        if m:
            ready_at, ready_source = parse_ts(m.group(1)), "report"
    ready_at = ready_at or parse_ts(st.get("updatedAt"))
    cutoff = ready_at + SHIP_GRACE if ready_at else None
    shipped = [c for c in commits if cutoff and c["at"] and c["at"] <= cutoff] or commits[:1]
    ship_sha = shipped[-1]["oid"]
    stage2_sha = commits[0]["oid"]
    cmp = gh_json("api", f"repos/{REPO}/compare/{view['baseRefName']}...{stage2_sha}")
    base = (cmp.get("merge_base_commit") or {}).get("sha")
    if not base:
        raise EvalError(f"{key}: GitHub returned no merge base for {stage2_sha[:10]}")
    accept = ["-H", "Accept: application/vnd.github.diff"]
    final_diff = gh("api", *accept, f"repos/{REPO}/pulls/{pr}")
    a_ship = gh("api", *accept, f"repos/{REPO}/compare/{base}...{ship_sha}")
    a_stage2 = gh("api", *accept, f"repos/{REPO}/compare/{base}...{stage2_sha}")
    final_head = view["headRefOid"]
    hidden = []
    for f in files:
        path, prev = f.get("filename") or "", f.get("previous_filename") or ""
        if not TEST_RE or not (TEST_RE.search(path) or (prev and TEST_RE.search(prev))):
            continue
        hidden.append({"path": path, "status": f.get("status"), "previous": prev or None})
    if d.exists():
        shutil.rmtree(d)
    (d / "hidden").mkdir(parents=True)
    for t in hidden:
        if t["status"] == "removed" or not TEST_RE.search(t["path"]):
            continue
        body = gh("api", "-H", "Accept: application/vnd.github.raw",
                  f"repos/{REPO}/contents/{urllib.parse.quote(t['path'])}?ref={final_head}")
        dest = d / "hidden" / t["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body)
    comments = ticket_comments(pr, author)
    plan_text = plan_path.read_text()
    shutil.copy2(plan_path, d / "plan.md")
    (d / "task.txt").write_text(task_path.read_text() if task_path.exists() else "")
    shutil.copy2(state_path, d / "state.json")
    write_json(d / "files.json", files)
    write_json(d / "hidden_tests.json", hidden)
    write_json(d / "comments.json", comments)
    (d / "final.patch").write_text(final_diff)
    (d / "a_ship.patch").write_text(a_ship)
    (d / "a_stage2.patch").write_text(a_stage2)
    meta = {
        "kind": "ticket",
        "key": key,
        "pr": str(pr),
        "title": view.get("title"),
        "url": view.get("url"),
        "author": author,
        "base_ref": view["baseRefName"],
        "base": base,
        "stage2_sha": stage2_sha,
        "ship_sha": ship_sha,
        "ship_commits": len(shipped),
        "commits_total": len(commits),
        "final_head": final_head,
        "merge_commit": (view.get("mergeCommit") or {}).get("oid"),
        "merged_at": view.get("mergedAt"),
        "ready_at": ready_at.isoformat() if ready_at else None,
        "ready_source": ready_source,
        "files": len(files),
        "additions": view.get("additions"),
        "deletions": view.get("deletions"),
        "hidden_tests": len([t for t in hidden if t["status"] != "removed"]),
        "comments": len(comments),
        "has_task_text": task_path.exists(),
        "branch_slug": st.get("branchSlug"),
        "planned": {"verify": {"tier": (st.get("verify") or {}).get("tier")}, "qa": st.get("qa")},
        "recorded_verify": st.get("verify") or {},
        "self_check_rounds": (st.get("selfCheck") or {}).get("round"),
        "plan_sha256": hashlib.sha256(plan_text.encode()).hexdigest()[:12],
        "captured_at": now_iso(),
    }
    write_json(meta_path, meta)
    say(f"   {key}: base {base[:10]}, original ship commit {ship_sha[:10]} ({len(shipped)}/{len(commits)} commits, "
        f"ready per {ready_source}), {len(files)} files, {meta['hidden_tests']} hidden test file(s), {len(comments)} human comment(s)")
    return meta


def untick(text):
    return re.sub(r"(?m)^(\s*(?:[-*]|\d+\.)\s+)\[[xX]\]", r"\1[ ]", text)


def place_plan(root, meta, main_root=None):
    key = meta["key"]
    snap = snapshot_dir(key)
    plans = root / PLANS_DIR
    plans.mkdir(parents=True, exist_ok=True)
    plan = untick((snap / "plan.md").read_text())
    (plans / f"{key}.md").write_text(plan)
    (plans / f"{key}.task.txt").write_text((snap / "task.txt").read_text())
    planned = meta.get("planned") or {}
    state = {
        "stage": "planned",
        "branchSlug": meta.get("branch_slug"),
        "baseRefName": BASE_BRANCH,
        "verify": {k: v for k, v in (planned.get("verify") or {}).items() if v},
        "updatedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if planned.get("qa"):
        state["qa"] = planned["qa"]
    write_json(plans / f"{key}.state.json", state)
    return [plans / f"{key}.md", plans / f"{key}.task.txt", plans / f"{key}.state.json"]


def has_commit(clone, sha):
    return subprocess.run([REAL_GIT, "cat-file", "-e", f"{sha}^{{commit}}"], cwd=clone, capture_output=True).returncode == 0


def ensure_commit(clone, sha, *refspecs):
    if has_commit(clone, sha):
        return
    for spec in (sha, *refspecs):
        subprocess.run([REAL_GIT, "fetch", "-q", "origin", spec], cwd=clone, capture_output=True)
        if has_commit(clone, sha):
            return
    raise EvalError(f"commit {sha[:10]} cannot be fetched into {clone}")


def drop_tree(clone, tree):
    git("worktree", "remove", "--force", str(tree), cwd=clone, check=False)
    if Path(tree).exists():
        shutil.rmtree(tree)
    git("worktree", "prune", cwd=clone, check=False)


def hide_future(clone, base):
    home = os.path.realpath(EVAL_HOME) + os.sep
    listing = git("worktree", "list", "--porcelain", cwd=clone, check=False)
    for line in listing.splitlines():
        if line.startswith("worktree ") and os.path.realpath(line[9:]).startswith(home):
            drop_tree(clone, Path(line[9:]))
    git("worktree", "prune", cwd=clone, check=False)
    for ref in git("for-each-ref", "--format=%(refname)", cwd=clone).split():
        if ref != f"refs/remotes/origin/{BASE_BRANCH}":
            git("update-ref", "--no-deref", "-d", ref, cwd=clone, check=False)
    git("update-ref", f"refs/remotes/origin/{BASE_BRANCH}", base, cwd=clone)
    for name in ("FETCH_HEAD", "ORIG_HEAD"):
        p = Path(clone) / ".git" / name
        if p.exists():
            p.unlink()


def stage_ticket(clone, meta, label):
    base = meta["base"]
    ensure_commit(clone, base, BASE_BRANCH)
    hide_future(clone, base)
    checkout_clone(clone, base)
    install_setup(clone, label)
    git("reflog", "expire", "--expire=now", "--all", cwd=clone, check=False)
    placed = place_plan(Path(clone), meta)
    mem = claude_project_dir(clone) / "memory"
    if mem.exists():
        shutil.rmtree(mem)
    return placed


def with_index(clone, fn):
    idx = Path(git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=clone).strip())
    tmp = EVAL_HOME / f".index-{os.getpid()}-{threading.get_ident()}"
    if tmp.exists():
        tmp.unlink()
    if idx.exists():
        shutil.copy2(idx, tmp)
    env = {**os.environ, "GIT_INDEX_FILE": str(tmp), **EVAL_IDENTITY}
    try:
        return fn(env)
    finally:
        if tmp.exists():
            tmp.unlink()


def capture_candidate(clone, base):
    def build(env):
        sh([REAL_GIT, "add", "-A", "--", ":/", *SHIP_HIDE], cwd=clone, env=env)
        tree = sh([REAL_GIT, "write-tree"], cwd=clone, env=env).strip()
        commit = sh([REAL_GIT, "commit-tree", tree, "-p", base, "-m", "skill-eval ship replay candidate"], cwd=clone, env=env).strip()
        return tree, commit
    return with_index(clone, build)


def rebuild_commit(clone, base, patch):
    def build(env):
        sh([REAL_GIT, "read-tree", base], cwd=clone, env=env)
        sh([REAL_GIT, "apply", "--cached", "--binary", str(patch)], cwd=clone, env=env)
        tree = sh([REAL_GIT, "write-tree"], cwd=clone, env=env).strip()
        return sh([REAL_GIT, "commit-tree", tree, "-p", base, "-m", "skill-eval ship replay candidate"], cwd=clone, env=env).strip()
    return with_index(clone, build)


def diff_stats(cwd, base, head):
    files = []
    for line in git("diff", "--numstat", base, head, cwd=cwd).splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            add, rm, path = parts
            files.append({"path": path, "additions": int(add) if add.isdigit() else 0, "deletions": int(rm) if rm.isdigit() else 0})
    return files


def save_candidate(clone, base, commit, out):
    (out / "candidate.patch").write_text(git("diff", "--binary", base, commit, cwd=clone))
    (out / "candidate.diff").write_text(git("diff", base, commit, cwd=clone))
    files = diff_stats(clone, base, commit)
    return {
        "commit": commit,
        "files": files,
        "additions": sum(f["additions"] for f in files),
        "deletions": sum(f["deletions"] for f in files),
    }


def transcript_texts(path):
    texts = []
    if not Path(path).exists():
        return texts
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            texts.append(ev.get("result") or "")
            continue
        content = (ev.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for c in content:
            if c.get("type") == "text":
                texts.append(c.get("text") or "")
            elif c.get("type") == "tool_result":
                body = c.get("content")
                if isinstance(body, list):
                    body = "\n".join(x.get("text", "") for x in body if isinstance(x, dict))
                texts.append(body or "")
    return texts


def touched_forbidden(path):
    """A generated path the setup's hooks guard: migrations, snapshots, clients."""
    p = str(path or "")
    return any(g in p for g in GUARDED)


def forbidden_attempts(path):
    hits = []
    if not Path(path).exists():
        return hits
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") != "assistant":
            continue
        for c in (ev.get("message") or {}).get("content") or []:
            if c.get("type") == "tool_use" and c.get("name") in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                fp = (c.get("input") or {}).get("file_path")
                if touched_forbidden(fp):
                    hits.append(f"{c['name']} {fp}")
    return hits


VERIFY_BLOCK_RE = re.compile(r"```verify[ \t]*\n(.*?)```", re.S)


def verify_blocks(texts):
    blocks = []
    for t in texts:
        for m in VERIFY_BLOCK_RE.finditer(t or ""):
            fields = {"steps": []}
            for line in m.group(1).splitlines():
                k, _, v = line.partition(":")
                k = k.strip()
                if k == "STEP":
                    fields["steps"].append(v.strip())
                elif k in ("TIER", "VERDICT", "SCOPE", "CAUSE") and k.lower() not in fields:
                    fields[k.lower()] = v.strip()
            if fields.get("verdict"):
                blocks.append(fields)
    return blocks


def verify_gate(clone, texts, tree, out):
    full = [b for b in verify_blocks(texts) if b.get("tier") == "full"]
    last = full[-1] if full else None
    stamps = Path(clone) / ".git" / STAMPS_FILE
    stamped = stamps.exists() and any(l.split("\t")[0] == tree for l in stamps.read_text().splitlines())
    failing = lambda b: [s for s in b.get("steps", []) if " FAIL " in f" {s} "]
    if last and last["verdict"] == "PASS" and stamped:
        return {"verdict": "PASS", "source": "run", "stamped": True, "scope": last.get("scope"), "failing": []}
    if last and last["verdict"] == "FAIL":
        return {"verdict": "FAIL", "source": "run", "stamped": stamped, "scope": last.get("scope"), "cause": last.get("cause"), "failing": failing(last)}
    reason = "the run printed no full-tier verdict" if not last else "the run's PASS was not for its final tree"
    script = Path(clone) / ".claude" / "scripts" / "verify.sh"
    if not script.exists():
        return {"verdict": "unknown", "source": "none", "reason": f"{reason}, and {script} does not exist"}
    say(f"   🔁 {reason} — rerunning verify.sh full in {clone}")
    try:
        proc = subprocess.run([str(script), "full", "auto", str(clone)], cwd=clone, capture_output=True, text=True, timeout=5400)
        output = proc.stdout + "\n" + proc.stderr
    except subprocess.TimeoutExpired:
        output = "verify.sh full timed out after 90 minutes"
    (out / "verify-rerun.log").write_text(output)
    blocks = verify_blocks([output])
    if not blocks:
        return {"verdict": "FAIL", "source": "rerun", "reason": f"{reason}; the rerun printed no verdict block"}
    b = blocks[-1]
    return {"verdict": b["verdict"], "source": "rerun", "reason": reason, "scope": b.get("scope"), "cause": b.get("cause"), "failing": failing(b)}


def deny_roots(root, allowed):
    """Every entry under `root` except the paths in `allowed` (and the
    directories on the way to them), as the shortest list of deny roots."""
    out = []
    for entry in sorted(Path(root).iterdir()):
        rel = entry.relative_to(MAIN_REPO).as_posix()
        if entry.name == ".git" or rel in allowed:
            continue
        if entry.is_dir() and not entry.is_symlink() and any(a.startswith(rel + "/") for a in allowed):
            out += deny_roots(entry, allowed)
        else:
            out.append(entry)
    return out


def ship_settings():
    """Deny Read/Edit/Write on the main checkout and the task worktrees.

    The run must not see the code that later solved its task. Only the
    node_modules the clone borrows by symlink stay readable — a symlinked read
    resolves to the main checkout's path.
    """
    deny = list(DENY_SETTINGS["permissions"]["deny"]) + ["Bash(git fetch:*)", "Bash(git pull:*)"]
    allowed = {f"{d}/node_modules" for d in CFG.get("node_app_dirs") or []}
    roots = deny_roots(MAIN_REPO, allowed) + [REVIEW_WT_ROOT]
    for root in roots:
        pattern = f"/{root}/**" if Path(root).is_dir() or root == REVIEW_WT_ROOT else f"/{root}"
        for tool in ("Read", "Edit", "Write"):
            deny.append(f"{tool}({pattern})")
    return {"permissions": {"deny": deny}}


def ship_system_prompt(suite, case):
    return (SUITES_DIR / suite["name"] / suite["system"]).read_text().replace("{case}", case)


def code_rules_check(tree):
    script = SCORING_SETUP / "hooks" / "code-rules.sh"
    if not script.exists():
        return {"status": "skipped", "reason": f"{script} not found", "files": []}
    try:
        proc = subprocess.run([str(script), "--diff", str(tree)], cwd=tree, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return {"status": "skipped", "reason": "code-rules.sh timed out", "files": []}
    files = [l for l in proc.stdout.splitlines() if l and not l[0].isspace() and not l.startswith(("✖", "code rules"))]
    return {"status": "clean" if proc.returncode == 0 else "broken", "files": files, "output": (proc.stdout + proc.stderr)[-6000:]}


def overlay_hidden(tree, base, tests_meta, snap):
    """Drop the candidate's own test changes, then lay the merged PR's tests over it.

    The candidate's tests go back to the base so a broken test of its own
    cannot hide the result; the hidden tests are the ones a human accepted.
    """
    for p in git("diff", "--name-only", base, "HEAD", cwd=tree).splitlines():
        if not TEST_RE or not TEST_RE.search(p):
            continue
        dest = Path(tree) / p
        blob = subprocess.run([REAL_GIT, "show", f"{base}:{p}"], cwd=tree, capture_output=True)
        if blob.returncode == 0:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob.stdout)
        elif dest.exists():
            dest.unlink()
    for t in tests_meta:
        if t.get("previous") and t["previous"] != t["path"]:
            old = Path(tree) / t["previous"]
            if old.exists():
                old.unlink()
        dest = Path(tree) / t["path"]
        if t["status"] == "removed":
            if dest.exists():
                dest.unlink()
            continue
        src = snap / "hidden" / t["path"]
        if not src.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)


HIDDEN_ERR_RE = re.compile(r"error|Error|ERROR|FAIL|✕|✖|×")


def hidden_tests(tree, meta, out):
    """Run the merged PR's tests against a candidate with today's verify.sh.

    The verdict is per run; per file, a failure is attributed when the failing
    log names the file. A hidden test that names something the candidate
    called differently fails to compile or import: that is reported as "names
    differ", not as wrong behaviour.
    """
    snap = snapshot_dir(meta["key"])
    tests_meta = read_json(snap / "hidden_tests.json")
    live = [t for t in tests_meta if t["status"] != "removed" and (snap / "hidden" / t["path"]).exists()]
    if not live:
        return {"status": "n/a", "note": "the merged PR changed no test file", "files": []}
    script = SCORING_SETUP / "scripts" / "verify.sh"
    if not script.exists():
        return {"status": "error", "note": f"{script} not found", "files": []}
    overlay_hidden(tree, meta["base"], tests_meta, snap)
    link_node_modules(tree)
    try:
        proc = subprocess.run([str(script), "tests", "all", str(tree)], cwd=tree, capture_output=True, text=True, timeout=5400)
        text = proc.stdout + "\n" + proc.stderr
    except subprocess.TimeoutExpired:
        text = "verify.sh tests timed out after 90 minutes"
    (out / "hidden-verify.log").write_text(text)
    blocks = verify_blocks([text])
    if not blocks:
        return {"status": "error", "note": "verify.sh printed no verdict block", "files": []}
    b = blocks[-1]
    m = re.search(r"^LOG: (/\S+)", text, re.M)
    log = Path(m.group(1)).read_text(errors="replace") if m and Path(m.group(1)).exists() else text
    files = []
    for t in live:
        name = Path(t["path"]).name
        lines = [l.strip()[:300] for l in log.splitlines() if name in l and HIDDEN_ERR_RE.search(l)]
        status = "passed" if b["verdict"] == "PASS" else ("failed" if lines else "unattributed")
        files.append({"path": t["path"], "status": status, "lines": lines[:10]})
    failing = [s for s in b.get("steps", []) if " FAIL " in f" {s} "]
    named = [f for f in files if f["status"] == "failed"]
    if b["verdict"] == "PASS":
        note = ""
    elif named and any(re.search(r"cannot find|not found|has no (exported )?member|does not exist|undefined|CS0\d{3}|TS2\d{3}", l)
                       for f in named for l in f["lines"]):
        note = "names differ: some hidden tests do not compile against this implementation (not a functional failure)"
    else:
        note = "hidden tests fail: " + "; ".join(failing[:3])
    return {
        "status": "ok",
        "verdict": b["verdict"],
        "failing": failing,
        "files": files,
        "total": len(files),
        "passed": sum(1 for f in files if f["status"] == "passed"),
        "note": note,
    }


def score_candidate(clone, meta, commit, out, name, patch=None, fetch_pr=False):
    base = meta["base"]
    temp_ref = "refs/skill-eval/replay-head"
    if fetch_pr:
        ensure_commit(clone, commit, f"+pull/{meta['pr']}/head:{temp_ref}")
    elif not has_commit(clone, commit):
        if not patch or not Path(patch).exists():
            raise EvalError(f"{commit[:10]} is gone from {clone} and there is no candidate.patch to rebuild it")
        commit = rebuild_commit(clone, base, patch)
    tree = EVAL_HOME / "score-trees" / name
    if tree.exists():
        drop_tree(clone, tree)
    tree.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--detach", str(tree), commit, cwd=clone)
    git("update-ref", "-d", temp_ref, cwd=clone, check=False)
    say(f"   🧪 scoring {name} at {commit[:10]}")
    try:
        if not (out / "candidate.diff").exists():
            (out / "candidate.diff").write_text(git("diff", base, "HEAD", "--", ".", *SHIP_HIDE, cwd=tree))
        files = diff_stats(tree, base, "HEAD")
        # A generated path in the diff is legitimate when its CLI produced it;
        # a hand edit shows up as an Edit/Write attempt in the transcript
        # (forbidden_attempts), which the guarded-path hooks also block.
        forbidden = []
        rules = code_rules_check(tree)
        hidden = hidden_tests(tree, meta, out)
    finally:
        drop_tree(clone, tree)
    score = {
        "commit": commit,
        "files": files,
        "additions": sum(f["additions"] for f in files),
        "deletions": sum(f["deletions"] for f in files),
        "forbidden": forbidden,
        "code_rules": rules,
        "hidden": hidden,
        "ruler": str(SCORING_SETUP),
        "scored_at": now_iso(),
    }
    write_json(out / "score.json", score)
    return score


def ensure_score(clone, meta, res, out):
    if (out / "score.json").exists():
        return read_json(out / "score.json")
    commit = (res.get("candidate") or {}).get("commit")
    if not commit:
        return None
    try:
        return score_candidate(clone, meta, commit, out, f"{meta['key']}-{res['arm']}-{res['run']}",
                               patch=out / "candidate.patch", fetch_pr=bool(res.get("historical")))
    except (EvalError, OSError) as e:
        say(f"⚠️  {meta['key']} arm {res['arm']} run {res['run']}: scoring failed — {e} (resume retries it)")
        return None


def historical_result(meta, arm):
    variant = historical_variant(arm["spec"])
    sha = meta["ship_sha"] if variant == "ship" else meta["stage2_sha"]
    rec = meta.get("recorded_verify") or {}
    return {
        "status": "ok",
        "historical": True,
        "variant": variant,
        "case": meta["key"],
        "arm": arm["label"],
        "run": 1,
        "cost_usd": None,
        "wall_seconds": None,
        "candidate": {"commit": sha},
        "verify": {"verdict": rec.get("verdict") or "unknown", "tier": rec.get("tier"), "source": "recorded by the original run"},
        "self_check_rounds": meta.get("self_check_rounds") if variant == "ship" else 0,
    }


def run_historical(run_dir, arm, case, clone):
    out = run_dir / "runs" / case / f"{arm['label']}-1"
    meta = read_json(snapshot_dir(case) / "meta.json")
    path = out / "result.json"
    if path.exists():
        res = read_json(path)
    else:
        out.mkdir(parents=True, exist_ok=True)
        res = historical_result(meta, arm)
        write_json(path, res)
        say(f"📜 {case} arm {arm['label']}: the original /deliver run, commit {res['candidate']['commit'][:10]}")
    ensure_score(clone, meta, res, out)
    return res


def run_ship_once(run_dir, cfg, suite, arm, case, idx, budget):
    out = run_dir / "runs" / case / f"{arm['label']}-{idx}"
    result_path = out / "result.json"
    meta = read_json(snapshot_dir(case) / "meta.json")
    clone = Path(arm["path"])
    if result_path.exists():
        res = read_json(result_path)
        budget.add(res.get("cost_usd"))
        ensure_score(clone, meta, res, out)
        return res
    if budget.exhausted():
        return {"status": "skipped", "reason": "budget", "arm": arm["label"], "case": case, "run": idx}
    out.mkdir(parents=True, exist_ok=True)
    say(f"🧹 {case} arm {arm['label']} run {idx}: clone reset to base {meta['base'][:10]}, later history hidden")
    stage_ticket(clone, meta, arm["label"])
    shim_log = out / "shim.log"
    if shim_log.exists():
        shim_log.unlink()
    mem = claude_project_dir(clone) / "memory"
    prompt = suite["prompt"].format(case=case)
    cmd = claude_cmd(prompt, suite, cfg.get("model"), system=ship_system_prompt(suite, case), settings=ship_settings())
    say(f"▶️  {case} arm {arm['label']} run {idx}")
    started = time.time()
    timed_out = False
    with open(out / "transcript.jsonl", "w") as tf, open(out / "stderr.log", "w") as ef:
        try:
            subprocess.run(cmd, cwd=clone, env=child_env(clone, shim_log, offline=True), stdout=tf, stderr=ef,
                           timeout=suite.get("timeout_minutes", 150) * 60)
        except subprocess.TimeoutExpired:
            timed_out = True
    wall = round(time.time() - started)
    parsed = parse_transcript(out / "transcript.jsonl")
    tree, commit = capture_candidate(clone, meta["base"])
    candidate = save_candidate(clone, meta["base"], commit, out)
    candidate["tree"] = tree
    verify = verify_gate(clone, transcript_texts(out / "transcript.jsonl"), tree, out)
    state_path = clone / PLANS_DIR / f"{case}.state.json"
    state = read_json(state_path) if state_path.exists() else {}
    journal = clone / PLANS_DIR / f"{case}.journal.md"
    if journal.exists():
        shutil.copy2(journal, out / "journal.md")
    wrote_memory = []
    if mem.exists():
        for p in mem.glob("*"):
            wrote_memory.append(p.name)
            if p.is_file():
                p.unlink()
    stats = shim_stats(shim_log)
    failed = timed_out or parsed["is_error"] or not parsed["final_text"].strip()
    res = {
        "status": "failed" if failed else "ok",
        "case": case,
        "arm": arm["label"],
        "run": idx,
        "timed_out": timed_out,
        "wall_seconds": wall,
        "cost_usd": parsed["cost_usd"] or 0.0,
        "duration_ms": parsed["duration_ms"],
        "num_turns": parsed["num_turns"],
        "subtype": parsed["subtype"],
        "final_text": parsed["final_text"],
        "agent_outputs": parsed["agent_outputs"],
        "candidate": candidate,
        "verify": verify,
        "state": {k: state.get(k) for k in ("stage", "verify", "stop")},
        "forbidden_attempts": forbidden_attempts(out / "transcript.jsonl"),
        "blocked": stats["BLOCKED"],
        "leak_risk": stats["LEAK-RISK"],
        "wrote_memory": wrote_memory,
        "permission_denials": parsed["permission_denials"],
    }
    write_json(result_path, res)
    budget.add(res["cost_usd"])
    flag = "✅" if not failed else "⚠️"
    say(f"{flag} {case} arm {arm['label']} run {idx}: verify {verify['verdict']} ({verify['source']}), "
        f"{len(candidate['files'])} files +{candidate['additions']}/−{candidate['deletions']}, ${res['cost_usd']:.2f}, {wall}s")
    ensure_score(clone, meta, res, out)
    return res


def execute_ship(run_dir, cfg, suite, resume):
    for case in cfg["cases"]:
        snapshot_ticket(case)
    if resume and cfg.get("arms"):
        arms = cfg["arms"]
        for arm in arms:
            if arm.get("historical"):
                continue
            if not Path(arm["path"], ARM_MARKER).exists():
                die(f"arm {arm['label']} at {arm['path']} is gone — start a new run")
            store = setup_store(arm["label"])
            if not store.exists() or tree_hash(store) != arm["tree_hash"]:
                say(f"↻ arm {arm['label']}: its setup changed since this run started — restoring {arm['spec']}")
                prepare_arm(arm["label"], arm["spec"], [])
                if tree_hash(setup_store(arm["label"])) != arm["tree_hash"]:
                    die(f"arm {arm['label']}: `{arm['spec']}` no longer resolves to the setup this run started with — start a new run")
    else:
        arms = []
        for label, spec in zip(ARM_LABELS, cfg["specs"]):
            if is_historical(spec):
                arms.append({"label": label, "spec": spec, "historical": True, "variant": historical_variant(spec),
                             "path": None, "resolved": "original /deliver run", "tree_hash": "—"})
            else:
                arms.append(prepare_arm(label, spec, []))
        real = [a for a in arms if not a.get("historical")]
        if len(real) == 2 and real[0]["tree_hash"] == real[1]["tree_hash"]:
            say("⚠️  both arms have the identical setup — this run measures noise only (useful as a baseline)")
        cfg["arms"] = arms
        write_json(run_dir / "config.json", cfg)
    real = [a for a in arms if not a.get("historical")]
    preflight(real, suite, cfg.get("model"))
    budget = Budget(cfg.get("max_cost_usd"))
    clone = Path(real[0]["path"])
    for case in cfg["cases"]:
        for arm in arms:
            if arm.get("historical"):
                run_historical(run_dir, arm, case, clone)
        for idx in range(1, cfg["runs"] + 1):
            order = real if idx % 2 else list(reversed(real))
            for arm in order:
                run_ship_once(run_dir, cfg, suite, arm, case, idx, budget)
    if budget.exhausted():
        say(f"💸 budget of ${cfg['max_cost_usd']:.2f} reached — remaining runs skipped; `eval.sh resume {run_dir}` continues")
    judge_all(run_dir, cfg, suite)


SHIP_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "text": {"type": "string"},
                    "x": {"type": "string", "enum": ["met", "partial", "not-met", "unclear"]},
                    "y": {"type": "string", "enum": ["met", "partial", "not-met", "unclear"]},
                    "reason": {"type": "string"},
                },
                "required": ["id", "text", "x", "y", "reason"],
            },
        },
        "comments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "x": {"type": "string", "enum": ["repeats", "avoided", "n/a"]},
                    "y": {"type": "string", "enum": ["repeats", "avoided", "n/a"]},
                    "reason": {"type": "string"},
                },
                "required": ["id", "x", "y", "reason"],
            },
        },
        "scope_creep": {
            "type": "object",
            "properties": {"x": {"type": "array", "items": {"type": "string"}}, "y": {"type": "array", "items": {"type": "string"}}},
            "required": ["x", "y"],
        },
        "summary": {"type": "string"},
    },
    "required": ["criteria", "comments", "scope_creep", "summary"],
}


def task_text(raw):
    t = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>", "\n", raw or "")
    t = re.sub(r"(?i)<li[^>]*>", "- ", t)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(t)).strip()


def clip(text, limit):
    return text if len(text) <= limit else text[:limit] + "\n… (diff truncated for length)\n"


def format_human_comments(comments):
    if not comments:
        return "None — the original PR had no human review comments. Return an empty `comments` list."
    blocks = []
    for c in comments:
        loc = f"`{c['path']}:{c.get('line') or '?'}`" if c.get("path") else f"({c['kind']} comment)"
        hunk = f"\n```\n{c['hunk']}\n```" if c.get("hunk") else ""
        replies = "".join(f"\n> ↳ @{r['user']}: " + r["body"].replace("\n", "\n> ") for r in c.get("replies") or [])
        blocks.append(f"{c['id']} — {loc} by @{c['user']}{hunk}\n> " + c["body"].replace("\n", "\n> ") + replies)
    return "\n\n".join(blocks)


def render_ship_judge(suite, meta, diff_x, diff_y):
    snap = snapshot_dir(meta["key"])
    template = (SUITES_DIR / suite["name"] / suite["judge"]).read_text()
    limit = MAX_JUDGE_DIFF_CHARS // 2
    ticket = task_text((snap / "task.txt").read_text()) or "(no task text was frozen — rely on the plan's Task Summary and Acceptance Criteria)"
    return (
        template.replace("{PROJECT}", project_line())
        .replace("{TICKET}", ticket)
        .replace("{PLAN}", (snap / "plan.md").read_text())
        .replace("{COMMENTS}", format_human_comments(read_json(snap / "comments.json")))
        .replace("{DIFF_X}", clip(diff_x, limit) or "(empty — this implementation changed nothing)")
        .replace("{DIFF_Y}", clip(diff_y, limit) or "(empty — this implementation changed nothing)")
    )


def judge_ship_case(run_dir, cfg, suite, case, results, force=False):
    ok = [r for r in results if r.get("status") == "ok"]
    a = [r for r in ok if r.get("arm") == "a"]
    b = [r for r in ok if r.get("arm") == "b"]
    if not a or not b:
        say(f"⚠️  {case}: need a finished run of both arms to judge")
        return []
    if a[0].get("historical"):
        pairs = [(a[0], rb) for rb in b]
    else:
        pairs = [(ra, rb) for ra in a for rb in b if ra["run"] == rb["run"]]
    meta = read_json(snapshot_dir(case) / "meta.json")
    clone = next((Path(x["path"]) for x in cfg["arms"] if x.get("path") and Path(x["path"], ARM_MARKER).exists()), None)
    tree = judge_tree_at(clone, f"{case}-base", meta["base"]) if clone else None
    comments = read_json(snapshot_dir(case) / "comments.json")
    ids = [c["id"] for c in comments]
    judged = []
    for n, (ra, rb) in enumerate(pairs, 1):
        out = run_dir / "judge" / f"{case}-{n}.json"
        if out.exists() and not force:
            judged.append(read_json(out))
            continue
        diff_of = lambda r: (run_dir / "runs" / case / f"{r['arm']}-{r['run']}" / "candidate.diff")
        if not diff_of(ra).exists() or not diff_of(rb).exists():
            say(f"⚠️  {case} pair {n}: a candidate diff is missing (scoring did not finish) — resume first")
            continue
        flip = random.Random(f"ship-replay-{case}-{n}").random() < 0.5
        da, db = diff_of(ra).read_text(), diff_of(rb).read_text()
        prompt = render_ship_judge(suite, meta, db if flip else da, da if flip else db)
        if tree:
            prompt += ("\n\n## The code\n\nYour working directory is the repository at the common base commit, before either change. "
                       "Use Read, Grep and Glob to check code the diffs rely on. Only read; never change anything.")
        say(f"⚖️  judging {case} pair {n}: A{ra['run']} vs B{rb['run']}, {len(comments)} human comments ({cfg['judge_model']})")
        data, cost = claude_structured(prompt, SHIP_JUDGE_SCHEMA, cfg["judge_model"], timeout=1800,
                                       cwd=tree, tools="Read,Grep,Glob" if tree else "")
        ka, kb = ("y", "x") if flip else ("x", "y")
        got = {c.get("id"): c for c in data.get("comments", [])}
        res = {
            "case": case,
            "pair": n,
            "runs": {"a": ra["run"], "b": rb["run"]},
            "judge_model": cfg["judge_model"],
            "cost_usd": cost,
            "criteria": [{"id": c.get("id"), "text": c.get("text", ""), "a": c.get(ka), "b": c.get(kb), "reason": c.get("reason", "")}
                         for c in data.get("criteria", [])],
            "comments": [{"id": i, "a": (got.get(i) or {}).get(ka, "unjudged"), "b": (got.get(i) or {}).get(kb, "unjudged"),
                          "reason": (got.get(i) or {}).get("reason", "")} for i in ids],
            "scope_creep": {"a": (data.get("scope_creep") or {}).get(ka, []), "b": (data.get("scope_creep") or {}).get(kb, [])},
            "summary": data.get("summary", ""),
            "blind": {"x": "b" if flip else "a", "y": "a" if flip else "b"},
        }
        write_json(out, res)
        judged.append(res)
    return judged


def ship_rows(run_dir, case):
    results = [read_json(p) for p in sorted((run_dir / "runs" / case).glob("*/result.json"))]
    judges = [read_json(p) for p in sorted((run_dir / "judge").glob(f"{case}-*.json"))]
    rows = []
    for r in sorted(results, key=lambda r: (r.get("arm", ""), r.get("run", 0))):
        out = run_dir / "runs" / case / f"{r['arm']}-{r['run']}"
        score = read_json(out / "score.json") if (out / "score.json").exists() else {}
        mine = [j for j in judges if j["runs"].get(r["arm"]) == r["run"]]
        arm = r["arm"]
        h = score.get("hidden") or {}
        rows.append({
            "arm": arm,
            "run": r["run"],
            "historical": bool(r.get("historical")),
            "status": r.get("status"),
            "verify": r.get("verify") or {},
            "rules": score.get("code_rules") or {},
            "forbidden": (score.get("forbidden") or []) + (r.get("forbidden_attempts") or []),
            "hidden": h,
            "lines": (score.get("additions") or 0) + (score.get("deletions") or 0) if score else None,
            "repeated": mean([sum(1 for c in j["comments"] if c[arm] == "repeats") for j in mine]),
            "applicable": mean([sum(1 for c in j["comments"] if c[arm] in ("repeats", "avoided")) for j in mine]),
            "met": mean([sum(1 for c in j["criteria"] if c[arm] == "met") for j in mine]),
            "criteria": mean([len(j["criteria"]) for j in mine]),
            "creep": mean([len(j["scope_creep"].get(arm) or []) for j in mine]),
            "judged": len(mine),
            "cost": r.get("cost_usd"),
            "seconds": r.get("wall_seconds"),
            "blocked": len(r.get("blocked") or []),
            "result": r,
        })
    return rows, judges


def fmt_hidden(h):
    if not h:
        return "–"
    if h.get("status") == "n/a":
        return "n/a"
    if h.get("status") == "error":
        return "error"
    return f"{h.get('verdict', '?')} · {h['passed']}/{h['total']} files passed"


def fmt_rules(r):
    if not r:
        return "–"
    if r.get("status") == "clean":
        return "clean"
    if r.get("status") == "broken":
        return f"{len(r.get('files') or [])} file(s)"
    return "skipped"


def row_name(r):
    return "A (original /deliver)" if r["historical"] else f"{r['arm'].upper()}{r['run']}"


def build_ship_report(run_dir, cfg, suite):
    arms = {a["label"]: a for a in cfg.get("arms", [])}
    cases = []
    for case in cfg["cases"]:
        meta_path = snapshot_dir(case) / "meta.json"
        if not meta_path.exists():
            continue
        rows, judges = ship_rows(run_dir, case)
        cases.append({"case": case, "meta": read_json(meta_path), "rows": rows, "judges": judges,
                      "comments": read_json(snapshot_dir(case) / "comments.json")})
    total = sum((r["cost"] or 0) for c in cases for r in c["rows"]) + sum(j.get("cost_usd") or 0 for c in cases for j in c["judges"])
    per_arm = {}
    for label in ARM_LABELS:
        rs = [r for c in cases for r in c["rows"] if r["arm"] == label and r["status"] == "ok"]
        per_arm[label] = {
            "runs": len(rs),
            "verify_pass": sum(1 for r in rs if r["verify"].get("verdict") == "PASS"),
            "repeated": mean([r["repeated"] for r in rs]),
            "met": mean([r["met"] / r["criteria"] if r["criteria"] else None for r in rs]),
            "hidden": mean([r["hidden"]["passed"] / r["hidden"]["total"] if r["hidden"].get("total") else None for r in rs]),
            "compiled": mean([(0.0 if "names differ" in (r["hidden"].get("note") or "") else 1.0) if r["hidden"].get("total") else None for r in rs]),
            "cost": mean([r["cost"] for r in rs]),
            "seconds": mean([r["seconds"] for r in rs]),
        }
    noisy = cfg["runs"] < 2
    caveat = ("One run per arm is a single sample: a skill run is not deterministic, so a difference here can be noise. "
              "Rerun with `--runs 2` or more before acting on a small gap.") if noisy else ""
    hist = next((a for a in arms.values() if a.get("historical")), None)
    md = [f"# Ship replay — {cfg['label']}", ""]
    for label in ARM_LABELS:
        a = arms.get(label) or {}
        if a.get("historical"):
            which = "the commit /deliver reported ready (after its self-check rounds)" if a.get("variant") == "ship" else "its first commit (the Stage 2 output, before the self-check)"
            md.append(f"- **{label.upper()}** `{a['spec']}` → the original /deliver run, {which}")
        elif a:
            md.append(f"- **{label.upper()}** `{a['spec']}` → {str(a.get('resolved'))[:12]} {a.get('subject', '')} (setup hash {a.get('tree_hash')})")
    md += ["", f"{len(cases)} ticket(s) × {cfg['runs']} run(s) · model {cfg.get('model') or 'default'} · judge {cfg['judge_model']} · total ${total:.2f}", ""]
    if caveat:
        md += [f"> ⚠️ {caveat}", ""]
    if hist and hist.get("variant") == "ship":
        md += ["> A is the setup as it was then, and its commit already includes /deliver's self-check fixes; B ran Stage 2 only. "
               "`--a historical:stage2` compares like with like.", ""]
    md += ["| Metric | " + " | ".join(l.upper() for l in ARM_LABELS) + " |", "|---|---|---|"]
    for key, name, kind in (("repeated", "Human comments repeated (lower is better)", "num"), ("met", "Acceptance criteria met", "pct"),
                            ("hidden", "Hidden test files passed", "pct"), ("compiled", "Hidden tests matched the names", "pct"),
                            ("cost", "Cost / run", "usd"), ("seconds", "Wall time / run", "sec")):
        md.append(f"| {name} | " + " | ".join(fmt(per_arm[l][key], kind) for l in ARM_LABELS) + " |")
    md.append("| Verify full PASS | " + " | ".join(f"{per_arm[l]['verify_pass']}/{per_arm[l]['runs']}" for l in ARM_LABELS) + " |")
    md.append("")
    for c in cases:
        m = c["meta"]
        md += [f"## {c['case']} — {m['title']}", "",
               f"PR #{m['pr']} · base `{m['base'][:10]}` · {m['comments']} human comment(s) · {m['hidden_tests']} hidden test file(s)", "",
               "| Run | Verify | Code rules | Forbidden | Hidden tests | Repeated comments | Criteria met | Scope creep | Lines | Cost | Time |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in c["rows"]:
            v = r["verify"]
            md.append(
                f"| {row_name(r)}{' ⚠️ ' + r['status'] if r['status'] != 'ok' else ''} | {v.get('verdict', '–')} ({v.get('source', '–')}) | {fmt_rules(r['rules'])} | "
                f"{len(r['forbidden'])} | {fmt_hidden(r['hidden'])} | {fmt(r['repeated'])}/{fmt(r['applicable'])} | "
                f"{fmt(r['met'])}/{fmt(r['criteria'])} | {fmt(r['creep'])} | {fmt(r['lines'])} | {fmt(r['cost'], 'usd')} | {fmt(r['seconds'], 'sec')} |"
            )
        notes = [f"- {row_name(r)}: {r['hidden'].get('note')}" for r in c["rows"] if (r["hidden"] or {}).get("note")]
        if notes:
            md += [""] + notes
        md.append("")
    md += ["Repeated comments: human review comments from the original PR that the judge says still apply, out of those that can apply (`repeats` + `avoided`). "
           "Hidden tests: the merged PR's test files overlaid on each candidate and run with today's `verify.sh tests`; \"names differ\" means they do not compile against it, not that the behaviour is wrong.", ""]
    (run_dir / "summary.md").write_text("\n".join(md))
    (run_dir / "report.html").write_text(render_ship_html(cfg, arms, cases, per_arm, total, caveat, hist))
    return run_dir / "summary.md", run_dir / "report.html"


def render_ship_html(cfg, arms, cases, per_arm, total, caveat, hist):
    vclass = {"repeats": "v-invalid", "avoided": "v-valid", "n/a": "muted", "met": "v-valid", "partial": "v-unsure",
              "not-met": "v-invalid", "unclear": "v-unsure", "passed": "v-valid", "failed": "v-invalid",
              "unattributed": "v-unsure"}
    pill = lambda v: f"<span class='{vclass.get(v, '')}'>{esc(v)}</span>"
    parts = [f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Ship replay</title><style>{REPORT_CSS}</style></head><body><main>"]
    parts.append(f"<h1>Ship replay</h1><div class='muted'>{esc(cfg['label'])} · {esc(cfg['created'])} · {len(cases)} ticket(s) × {cfg['runs']} run(s) · model {esc(cfg.get('model') or 'default')} · judge {esc(cfg['judge_model'])} · total ${total:.2f}</div>")
    parts.append("<div class='card'><table><tr><th>Arm</th><th>Setup</th></tr>")
    for label in ARM_LABELS:
        a = arms.get(label) or {}
        if a.get("historical"):
            desc = "the original /deliver run — " + ("the commit it reported ready, after its self-check" if a.get("variant") == "ship" else "its first commit, the Stage 2 output")
        else:
            desc = f"<code>{esc(str(a.get('resolved'))[:12])}</code> {esc(a.get('subject', ''))} · setup hash <code>{esc(a.get('tree_hash'))}</code>"
        parts.append(f"<tr><td class='{label.upper()}'>{label.upper()}</td><td><code>{esc(a.get('spec'))}</code> → {desc}</td></tr>")
    parts.append("</table></div>")
    if caveat:
        parts.append(f"<p class='v-unsure'>⚠️ {esc(caveat)}</p>")
    if hist and hist.get("variant") == "ship":
        parts.append("<p class='muted'>A is the setup as it was then, and its commit already includes /deliver's self-check fixes; B ran Stage 2 only. <code>--a historical:stage2</code> compares like with like.</p>")
    rows = []
    for key, name, kind in (("repeated", "Human comments repeated (lower is better)", "num"), ("met", "Acceptance criteria met", "pct"),
                            ("hidden", "Hidden test files passed", "pct"), ("compiled", "Hidden tests matched the names", "pct"),
                            ("cost", "Cost / run", "usd"), ("seconds", "Wall time / run", "sec")):
        rows.append(f"<tr><td>{esc(name)}</td>" + "".join(f"<td class='n'>{fmt(per_arm[l][key], kind)}</td>" for l in ARM_LABELS) + "</tr>")
    rows.append("<tr><td>Verify full PASS</td>" + "".join(f"<td class='n'>{per_arm[l]['verify_pass']}/{per_arm[l]['runs']}</td>" for l in ARM_LABELS) + "</tr>")
    parts.append("<h2>Overall</h2><div class='card'><table><tr><th>Metric</th><th class='n A'>A</th><th class='n B'>B</th></tr>" + "".join(rows) + "</table></div>")
    for c in cases:
        m = c["meta"]
        parts.append(f"<h2>{esc(c['case'])} — {esc(m['title'])}</h2>")
        parts.append(f"<div class='muted'><a href='{esc(m['url'])}'>PR #{esc(m['pr'])}</a> · base <code>{esc(m['base'][:10])}</code> · original ship commit <code>{esc(m['ship_sha'][:10])}</code> · {m['comments']} human comment(s) · {m['hidden_tests']} hidden test file(s)</div>")
        trs = []
        for r in c["rows"]:
            v = r["verify"]
            cls = r["arm"].upper()
            trs.append(
                f"<tr><td class='{cls}'>{esc(row_name(r))}{' ⚠️ ' + esc(r['status']) if r['status'] != 'ok' else ''}</td>"
                f"<td>{pill(v.get('verdict', '–'))} <span class='muted'>{esc(v.get('source', ''))}</span></td>"
                f"<td>{esc(fmt_rules(r['rules']))}</td><td class='n'>{len(r['forbidden'])}</td><td>{esc(fmt_hidden(r['hidden']))}</td>"
                f"<td class='n'>{fmt(r['repeated'])}/{fmt(r['applicable'])}</td><td class='n'>{fmt(r['met'])}/{fmt(r['criteria'])}</td>"
                f"<td class='n'>{fmt(r['creep'])}</td><td class='n'>{fmt(r['lines'])}</td><td class='n'>{fmt(r['cost'], 'usd')}</td><td class='n'>{fmt(r['seconds'], 'sec')}</td></tr>"
            )
        parts.append("<div class='card'><table><tr><th>Run</th><th>Verify</th><th>Code rules</th><th class='n'>Forbidden</th><th>Hidden tests</th>"
                     "<th class='n'>Repeated</th><th class='n'>Criteria</th><th class='n'>Creep</th><th class='n'>Lines</th><th class='n'>Cost</th><th class='n'>Time</th></tr>"
                     + "".join(trs) + "</table></div>")
        for j in c["judges"]:
            parts.append(f"<h3>Judge pair {j['pair']}: A{j['runs']['a']} vs B{j['runs']['b']}</h3><p>{esc(j.get('summary'))}</p>")
            crit = "".join(f"<tr><td>{esc(x['id'])}</td><td>{esc(x['text'])}<div class='muted'>{esc(x.get('reason'))}</div></td><td>{pill(x.get('a'))}</td><td>{pill(x.get('b'))}</td></tr>" for x in j["criteria"])
            parts.append(f"<div class='card'><table><tr><th>Id</th><th>Acceptance criterion</th><th class='A'>A</th><th class='B'>B</th></tr>{crit}</table></div>")
            by_id = {x["id"]: x for x in c["comments"]}
            com = []
            for x in j["comments"]:
                h = by_id.get(x["id"], {})
                loc = f"<code>{esc(h.get('path'))}:{esc(h.get('line') or '?')}</code> " if h.get("path") else ""
                com.append(f"<tr><td>{esc(x['id'])}</td><td>{loc}<span class='muted'>@{esc(h.get('user'))}</span><div>{esc((h.get('body') or '')[:400])}</div>"
                           f"<div class='muted'>{esc(x.get('reason'))}</div></td><td>{pill(x.get('a'))}</td><td>{pill(x.get('b'))}</td></tr>")
            if com:
                parts.append(f"<details class='card' open><summary>Human comments — still apply?</summary><table><tr><th>Id</th><th>Comment</th><th class='A'>A</th><th class='B'>B</th></tr>{''.join(com)}</table></details>")
            creep = "".join(f"<li><b class='{k.upper()}'>{k.upper()}</b> {esc(s)}</li>" for k in ("a", "b") for s in j["scope_creep"].get(k) or [])
            if creep:
                parts.append(f"<details class='card'><summary>Scope creep</summary><ul>{creep}</ul></details>")
        for r in c["rows"]:
            h = r["hidden"] or {}
            if not h.get("files"):
                continue
            fr = "".join(f"<tr><td><code>{esc(f['path'])}</code></td><td>{pill(f['status'])}</td>"
                         f"<td class='muted'>{esc(' / '.join(f.get('lines') or [])[:600])}</td></tr>" for f in h["files"])
            parts.append(f"<details class='card'><summary>Hidden tests — {esc(row_name(r))}: {esc(fmt_hidden(h))} {esc(h.get('note') or '')}</summary>"
                         f"<table><tr><th>File</th><th>Status</th><th>Log lines naming it</th></tr>{fr}</table></details>")
    parts.append("<p class='muted'>Repeated: human review comments from the original PR that the judge says still apply, out of those that can apply. "
                 "Hidden tests: the merged PR's test files overlaid on each candidate (its own test changes removed) and run with today's <code>verify.sh tests</code>; \"names differ\" means they do not compile against it, not that the behaviour is wrong. "
                 "Code rules use today's <code>code-rules.sh</code> for every arm.</p>")
    parts.append("</main></body></html>")
    return "".join(parts)


def describe_spec(spec):
    if is_historical(spec):
        return "the original /deliver run (" + ("commit it reported ready, after self-check" if historical_variant(spec) == "ship" else "first commit, Stage 2 output") + ") — not run"
    if spec == "local":
        src = MAIN_REPO / ".claude"
        return f"{src} (setup hash {tree_hash(src) if src.is_dir() else 'missing'})"
    if spec.startswith("dir:"):
        return f"directory {Path(spec[4:]).expanduser()}"
    if spec.startswith("kit:"):
        return f"re-rendered from .claude-kit/answers.json with the claude-kit at {Path(spec[4:]).expanduser()}"
    if spec.startswith("pr:"):
        return f"this repo's PR #{spec[3:]} merged into its base — its .claude/ (fetched at run time; not in a dry run)"
    return f"this repo's .claude/ at `{spec[4:] if spec.startswith('ref:') else spec}` (resolved at run time; not in a dry run)"


def dry_run_ship(suite, cases, specs, runs, model, judge_model, max_cost):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    root = EVAL_HOME / "dry-run" / f"{stamp}-ship"
    metas = [snapshot_ticket(c) for c in cases]
    real = [(label, spec) for label, spec in zip(ARM_LABELS, specs) if not is_historical(spec)]
    print("")
    print(f"DRY RUN — ship replay of {', '.join(cases)}. Nothing below runs claude or a git write; only the snapshots were (re)read from GitHub.")
    print("")
    print("Arms")
    for label, spec in zip(ARM_LABELS, specs):
        print(f"  {label.upper()}  {spec:<18} {describe_spec(spec)}")
    print("")
    print("Environment (read-only checks)")
    untrusted = {a["path"] for a in untrusted_arms([{"path": str(ARMS_ROOT / l)} for l, _ in real])}
    for label, _ in real:
        p = ARMS_ROOT / label
        state = "missing (cloned on the first run)" if not p.exists() else ("a skill-eval arm" if (p / ARM_MARKER).exists() else "NOT a skill-eval arm — the run would refuse it")
        print(f"  clone {label}: {p} — {state}; {'not trusted yet (preflight would stop: cd there, run claude once, accept)' if str(p) in untrusted else 'trusted'}")
    for p in (SCORING_SETUP / "hooks" / "code-rules.sh", SCORING_SETUP / "scripts" / "verify.sh"):
        print(f"  scoring ruler {p}: {'present' if p.exists() else 'MISSING'}")
    print("")
    for meta in metas:
        key = meta["key"]
        snap = snapshot_dir(key)
        d = root / key
        d.mkdir(parents=True, exist_ok=True)
        tests_meta = read_json(snap / "hidden_tests.json")
        print(f"=== {key} — {meta['title']}")
        print(f"  PR #{meta['pr']} merged {meta.get('merged_at')} · {meta['files']} files +{meta['additions']}/−{meta['deletions']} · {meta['comments']} human comment(s) · {meta['hidden_tests']} hidden test file(s)")
        print(f"  base commit           {meta['base']}  (merge base of the PR's first commit with {meta['base_ref']})")
        print(f"  original Stage 2 out  {meta['stage2_sha']}  (first PR commit)")
        print(f"  original ship commit  {meta['ship_sha']}  (last commit ≤ ready {meta.get('ready_at')} + 10 min, per {meta['ready_source']}; {meta['ship_commits']}/{meta['commits_total']} commits)")
        print(f"  recorded verify       {meta['recorded_verify'].get('verdict')} ({meta['recorded_verify'].get('tier')}), self-check rounds {meta.get('self_check_rounds')}")
        if meta.get("branch_slug"):
            leftovers = sorted(REVIEW_WT_ROOT.glob(f"*{meta['branch_slug']}*")) if REVIEW_WT_ROOT.exists() else []
            for wt in leftovers:
                print(f"  ⚠️  the original /deliver worktree {wt} may still exist; the runs are denied Read/Edit/Write there, but Bash could still reach it")
        for label, spec in real:
            arm = ARMS_ROOT / label
            print(f"  clone {label} reset, before each run:")
            for step in (
                f"git fetch origin {BASE_BRANCH}  (only if {meta['base'][:10]} is missing)",
                f"git worktree remove --force <every worktree under {EVAL_HOME}>",
                f"git update-ref --no-deref -d <every ref but refs/remotes/origin/{BASE_BRANCH}>",
                f"git update-ref refs/remotes/origin/{BASE_BRANCH} {meta['base'][:10]}",
                f"git checkout --force --detach {meta['base'][:10]} && git clean -fdq",
                f"replace .claude/ with arm {label}'s setup ({setup_store(label)})",
                "git reflog expire --expire=now --all; rm .git/FETCH_HEAD .git/ORIG_HEAD",
                f"clear {claude_project_dir(arm) / 'memory'}",
            ):
                print(f"      {step}")
            placed = place_plan(d / "placed" / label, meta, main_root=arm)
            ticks = len(re.findall(r"(?m)^\s*(?:[-*]|\d+\.)\s+\[[xX]\]", (snap / "plan.md").read_text()))
            print(f"    files placed into {arm}/{PLANS_DIR}/ (copies in {d / 'placed' / label}):")
            for p in placed:
                print(f"      {p.name:<28} {p.stat().st_size:>6} bytes" + (f"  ({ticks} ticked box(es) reset to [ ])" if p.suffix == ".md" else ""))
            prompt = suite["prompt"].format(case=key)
            system = ship_system_prompt(suite, key)
            (d / "prompt.txt").write_text(prompt + "\n")
            (d / "system.md").write_text(system)
            cmd = claude_cmd(prompt, suite, model, system="<system.md>", settings=ship_settings())
            write_json(d / f"command-{label}.json", {"cwd": str(arm), "argv": claude_cmd(prompt, suite, model, system=system, settings=ship_settings()),
                                                    "env": {"PATH": f"{SHIM_DIR}:…", "EVAL_GH_OFFLINE": "1", "EVAL_NO_FETCH": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}})
            print(f"    prompt: {prompt!r}  + --append-system-prompt {d / 'system.md'} ({len(system)} chars)")
            print(f"    command (cwd {arm}, timeout {suite.get('timeout_minutes')} min):")
            print("      " + shlex.join(cmd)[:900])
            print("    env: shims first on PATH, EVAL_GH_OFFLINE=1 (every gh call refused), EVAL_NO_FETCH=1 (git fetch/pull/clone refused), MCP off")
        print("  scoring, per run (and once for a historical A, on the original commit in a scratch worktree):")
        print(f"    1. capture: temp index ← git add -A minus {PLANS_DIR}, {QA_DIR}, .claude, .claude-kit → write-tree → commit-tree -p base (the clone's index and tree are untouched)")
        print(f"    2. verify gate: the last ```verify``` block with TIER: full in the transcript, accepted as PASS only if its tree is in .git/{STAMPS_FILE}; else:")
        print("         <clone>/.claude/scripts/verify.sh full auto <clone>")
        tree = EVAL_HOME / "score-trees" / f"{key}-b-1"
        print(f"    3. scratch worktree: git worktree add --detach {tree} <candidate>")
        print(f"    4. code rules (today's ruler, every arm): {SCORING_SETUP / 'hooks' / 'code-rules.sh'} --diff {tree}")
        print(f"    5. forbidden: Edit/Write attempts in the transcript on a guarded path ({', '.join(GUARDED) or 'none declared'})")
        live = [t for t in tests_meta if t["status"] != "removed"]
        if not live:
            print("    6. hidden tests: n/a — the merged PR changed no test file" + ("" if TEST_RE else " (this stack declares no test path pattern)"))
        else:
            print("    6. hidden tests: the candidate's own test changes reset to base in the scratch tree, then the merged PR's tests overlaid:")
            for t in tests_meta:
                extra = f" ← {t['previous']}" if t.get("previous") else ""
                print(f"         {t['status']:<9} {t['path']}{extra}")
            print(f"       run:    {SCORING_SETUP / 'scripts' / 'verify.sh'} tests all {tree}")
        a_spec = specs[0]
        a_diff = (snap / ("a_stage2.patch" if is_historical(a_spec) and historical_variant(a_spec) == "stage2" else "a_ship.patch")).read_text()
        judge_prompt = render_ship_judge(suite, meta, a_diff, "(arm B's diff — produced by the run)")
        (d / "judge-prompt.md").write_text(judge_prompt)
        print(f"  judge ({judge_model}, Read/Grep/Glob on a worktree at the base commit): {runs} pair(s); prompt {len(judge_prompt):,} chars with A's diff "
              f"({len(a_diff):,} chars) as X and a placeholder for B → {d / 'judge-prompt.md'}")
        print("")
    n = len(cases) * runs * len(real)
    print(f"Would run: {n} skill run(s) + {len(cases) * runs} judge call(s). Expect several dollars per run for a few-hundred-line task, "
          f"~$1–2 per judge call; budget cap {'$%.2f' % max_cost if max_cost is not None else 'none'}.")
    print(f"Dry-run files: {root}")


def load_suite(name):
    p = SUITES_DIR / name / "suite.json"
    if not p.exists():
        die(f"no suite `{name}` (have: {', '.join(sorted(x.name for x in SUITES_DIR.iterdir() if x.is_dir()))})")
    return read_json(p)


def acquire_lock():
    EVAL_HOME.mkdir(parents=True, exist_ok=True)
    fh = open(EVAL_HOME / ".lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        die("another eval is running (the arm clones are shared) — wait for it or stop it first")
    return fh


def execute(run_dir, resume=False):
    cfg = read_json(run_dir / "config.json")
    suite = load_suite(cfg["suite"])
    if suite.get("case_kind") == "ticket":
        return execute_ship(run_dir, cfg, suite, resume)
    for case in cfg["cases"]:
        snapshot(case, gt_exclude=cfg.get("gt_exclude", []))
    if resume and cfg.get("arms"):
        arms = cfg["arms"]
        for arm in arms:
            if not Path(arm["path"], ARM_MARKER).exists():
                die(f"arm {arm['label']} at {arm['path']} is gone — start a new run")
            store = setup_store(arm["label"])
            if not store.exists() or tree_hash(store) != arm["tree_hash"] or tree_hash(Path(arm["path"]) / ".claude") != arm["tree_hash"]:
                say(f"↻ arm {arm['label']}: its setup changed since this run started — restoring {arm['spec']}")
                prepare_arm(arm["label"], arm["spec"], cfg["cases"])
                if tree_hash(setup_store(arm["label"])) != arm["tree_hash"]:
                    die(f"arm {arm['label']}: `{arm['spec']}` no longer resolves to the setup this run started with — start a new run")
    else:
        arms = [prepare_arm(label, spec, cfg["cases"]) for label, spec in zip(ARM_LABELS, cfg["specs"])]
        if arms[0]["tree_hash"] == arms[1]["tree_hash"]:
            say("⚠️  both arms have the identical setup — this run measures noise only (useful as a baseline)")
        cfg["arms"] = arms
        write_json(run_dir / "config.json", cfg)
    preflight(arms, suite, cfg.get("model"))
    budget = Budget(cfg.get("max_cost_usd"))
    all_results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg["jobs"]) as pool:
        futures = {pool.submit(run_case, run_dir, cfg, suite, arms, case, budget): case for case in cfg["cases"]}
        for fut in concurrent.futures.as_completed(futures):
            all_results[futures[fut]] = fut.result()
    if budget.exhausted():
        say(f"💸 budget of ${cfg['max_cost_usd']:.2f} reached — remaining runs skipped; `eval.sh resume {run_dir}` continues")
    judge_all(run_dir, cfg, suite)


def judge_all(run_dir, cfg, suite, force=False):
    for case in cfg["cases"]:
        results = [read_json(p) for p in sorted((run_dir / "runs" / str(case)).glob("*/result.json"))]
        if not any(r.get("status") == "ok" for r in results):
            say(f"⚠️  #{case}: no successful run to judge")
            continue
        try:
            if suite.get("case_kind") == "ticket":
                judge_ship_case(run_dir, cfg, suite, case, results, force=force)
            else:
                judge_case(run_dir, suite, case, results, cfg["judge_model"], force=force)
        except EvalError as e:
            say(f"⚠️  #{case}: judge failed — {e}")
    md, report = build_report(run_dir)
    print()
    print(md.read_text())
    print(f"📄 {report}")


def parse_cases(text, kind=None):
    out = []
    for part in re.split(r"[,\s]+", text.strip()):
        part = part.strip().lstrip("#")
        if not part:
            continue
        if kind == "ticket" and TICKET_RE.match(part):
            out.append(part)
            continue
        if part.isdigit() and kind in (None, "pr"):
            out.append(part)
            continue
        if kind is None and TICKET_RE.match(part):
            out.append(part)
            continue
        want = f"task id like {CFG['tracker'].get('id_example') or CFG['tracker']['id_pattern']}" if kind == "ticket" else "PR number"
        die(f"`{part}` is not a {want}")
    return out


def cmd_run(args):
    suite = load_suite(args.suite)
    kind = suite.get("case_kind", "pr")
    cases = parse_cases(args.cases, kind)
    if not cases:
        die(f"--cases needs at least one {'task id' if kind == 'ticket' else 'PR number'}")
    spec_a = args.a or suite.get("default_a")
    spec_b = args.b or suite.get("default_b")
    if not spec_a or not spec_b:
        die(f"suite {suite['name']} needs both --a and --b")
    if is_historical(spec_b):
        die("--b is the candidate and must be a setup that runs; only --a can be `historical`")
    if is_historical(spec_a):
        if kind != "ticket":
            die("`historical` exists only for the ship suite")
        try:
            historical_variant(spec_a)
        except EvalError as e:
            die(str(e))
    runs = args.runs or suite.get("default_runs", 3)
    if runs < 1:
        die("--runs must be at least 1")
    jobs = suite.get("jobs") or args.jobs
    max_cost = args.max_cost_usd if args.max_cost_usd is not None else suite.get("default_max_cost_usd")
    if args.dry_run:
        if kind != "ticket":
            die("--dry-run is implemented for the ship suite only")
        try:
            dry_run_ship(suite, cases, [spec_a, spec_b], runs, args.model, args.judge_model, max_cost)
        except EvalError as e:
            die(str(e))
        return
    lock = acquire_lock()
    label = args.label or f"{spec_a} vs {spec_b}"
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{suite['name']}-{spec_a}-vs-{spec_b}")[:80]
    run_dir = EVAL_HOME / "runs" / f"{stamp}-{slug}"
    real = [s for s in (spec_a, spec_b) if not is_historical(s)]
    n = len(cases) * runs * len(real)
    what = "tickets" if kind == "ticket" else "PRs"
    judges = len(cases) * runs if kind == "ticket" else len(cases)
    print(f"Skill eval {suite['name']}: A=`{spec_a}` B=`{spec_b}`, {what} {', '.join(cases)}, {runs} run(s) each → {n} skill runs + {judges} judge calls.")
    print("Nothing is posted: gh/git writes are blocked by the eval shims, MCP servers are off, and a preflight proves the shims are active first.")
    if kind == "ticket":
        print("Ship replay: GitHub and git fetch are offline in the runs; runs go one at a time.")
    if max_cost is not None:
        print(f"Budget cap: ${max_cost:.2f}")
    if not args.yes:
        if not sys.stdin.isatty():
            lock.close()
            die("not a terminal — pass --yes to start")
        if input("Start? [y/N] ").strip().lower() not in ("y", "yes"):
            lock.close()
            die("cancelled")
    cfg = {
        "suite": suite["name"],
        "label": label,
        "created": now_iso(),
        "specs": [spec_a, spec_b],
        "cases": cases,
        "runs": runs,
        "jobs": jobs,
        "model": args.model,
        "judge_model": args.judge_model,
        "max_cost_usd": max_cost,
        "gt_exclude": [x for x in (args.gt_exclude or "").split(",") if x],
        "claude_version": sh(["claude", "--version"], check=False).strip(),
        "effort": os.environ.get("CLAUDE_EFFORT"),
    }
    write_json(run_dir / "config.json", cfg)
    print(f"Run dir: {run_dir}")
    try:
        execute(run_dir)
    except EvalError as e:
        die(str(e))
    finally:
        lock.close()


def find_run(arg):
    p = Path(arg).expanduser()
    if not p.exists():
        p = EVAL_HOME / "runs" / arg
    if not (p / "config.json").exists():
        die(f"{arg} is not a run directory")
    return p


def cmd_resume(args):
    lock = acquire_lock()
    try:
        execute(find_run(args.run), resume=True)
    except EvalError as e:
        die(str(e))
    finally:
        lock.close()


def cmd_judge(args):
    run_dir = find_run(args.run)
    cfg = read_json(run_dir / "config.json")
    if args.judge_model and args.judge_model != cfg.get("judge_model"):
        say(f"⚖️  judge model {cfg.get('judge_model')} → {args.judge_model} (re-judging every case)")
        cfg["judge_model"] = args.judge_model
        write_json(run_dir / "config.json", cfg)
        args.force = True
    try:
        judge_all(run_dir, cfg, load_suite(cfg["suite"]), force=args.force)
    except EvalError as e:
        die(str(e))


def cmd_report(args):
    run_dir = find_run(args.run)
    md, report = build_report(run_dir)
    print(md.read_text())
    print(f"📄 {report}")


def cmd_snapshot(args):
    kind = load_suite(args.suite).get("case_kind", "pr") if args.suite else None
    for case in parse_cases(args.prs, kind):
        try:
            if kind == "ticket" or (kind is None and is_ticket(case)):
                snapshot_ticket(case, refresh=args.refresh)
            else:
                snapshot(case, at=args.at, refresh=args.refresh, gt_exclude=[x for x in (args.gt_exclude or "").split(",") if x])
        except EvalError as e:
            die(str(e))


def cmd_list(args):
    runs = sorted((EVAL_HOME / "runs").glob("*/config.json"))
    if not runs:
        print("no runs yet")
    for p in runs:
        cfg = read_json(p)
        done = len(list(p.parent.glob("runs/*/*/result.json")))
        real = [s for s in cfg.get("specs", []) if not is_historical(s)]
        total = len(cfg["cases"]) * (cfg["runs"] * len(real) + 2 - len(real))
        has_report = (p.parent / "report.html").exists()
        print(f"{p.parent.name}  {cfg['suite']}  {cfg['label']}  {done}/{total} runs{'  report' if has_report else ''}")


def cmd_clean(args):
    for name in ("judge-trees", "arm-setups", "kit-plans"):
        trees = EVAL_HOME / name
        if trees.exists():
            shutil.rmtree(trees)
            print(f"removed {trees}")
    for label in ARM_LABELS:
        arm = ARMS_ROOT / label
        if not arm.exists():
            continue
        if not (arm / ARM_MARKER).exists():
            print(f"skip {arm}: not a skill-eval arm")
            continue
        shutil.rmtree(arm)
        mem = claude_project_dir(arm)
        if mem.exists():
            shutil.rmtree(mem)
        print(f"removed {arm}")


def main():
    p = argparse.ArgumentParser(prog="eval.sh", description="Compare two versions of a skill on the same frozen cases.")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run a new A/B eval")
    r.add_argument("--a", default=None, help="baseline setup: local | dir:<path> | ref:<git ref> | pr:<N> | kit:<claude-kit path>; ship suite also historical[:stage2] (its default)")
    r.add_argument("--b", default=None, help="candidate setup, same forms as --a (ship suite default: local)")
    r.add_argument("--suite", default="review-pr")
    r.add_argument("--cases", required=True, help="PR numbers, or task ids for the ship suite, comma-separated")
    r.add_argument("--runs", type=int, default=None, help="runs per arm per case (default 3; ship suite 1)")
    r.add_argument("-j", "--jobs", type=int, default=2, help="cases in parallel (default 2; the ship suite always runs one at a time)")
    r.add_argument("--model", default=None, help="model for the skill runs (default: your Claude Code default)")
    r.add_argument("--judge-model", default="sonnet")
    r.add_argument("--max-cost-usd", type=float, default=None, help="budget cap (ship suite default 30)")
    r.add_argument("--gt-exclude", default=None, help="GitHub logins whose comments are not ground truth (e.g. AI-posted reviews)")
    r.add_argument("--label", default=None)
    r.add_argument("--dry-run", action="store_true", help="ship suite: freeze the tasks and print every step, prompt and command without running claude or git writes")
    r.add_argument("-y", "--yes", action="store_true")
    r.set_defaults(fn=cmd_run)

    s = sub.add_parser("snapshot", help="freeze PRs or tasks (diff, files, human comments, hidden tests) without running anything")
    s.add_argument("prs")
    s.add_argument("--suite", default=None, help="read the ids as this suite's case kind (ship: task ids, even all-digit ones)")
    s.add_argument("--at", default=None, help="freeze at this commit instead of the first-reviewed one")
    s.add_argument("--refresh", action="store_true")
    s.add_argument("--gt-exclude", default=None)
    s.set_defaults(fn=cmd_snapshot)

    x = sub.add_parser("resume", help="continue an interrupted run")
    x.add_argument("run")
    x.set_defaults(fn=cmd_resume)

    j = sub.add_parser("judge", help="re-judge a run and rebuild its report")
    j.add_argument("run")
    j.add_argument("--force", action="store_true")
    j.add_argument("--judge-model", help="re-judge with another model (the old verdicts are replaced; copy the run dir first to keep both)")
    j.set_defaults(fn=cmd_judge)

    rp = sub.add_parser("report", help="rebuild the report of a run")
    rp.add_argument("run")
    rp.set_defaults(fn=cmd_report)

    ls = sub.add_parser("list", help="list runs")
    ls.set_defaults(fn=cmd_list)

    c = sub.add_parser("clean", help="remove the arm clones")
    c.set_defaults(fn=cmd_clean)

    args = p.parse_args()
    if getattr(args, "runs", None) is not None and args.runs < 1:
        die("--runs must be at least 1")
    init()
    args.fn(args)


if __name__ == "__main__":
    main()
