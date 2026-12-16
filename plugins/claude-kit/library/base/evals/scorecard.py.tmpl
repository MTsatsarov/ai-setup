#!/usr/bin/env python3
"""Scorecard: how much human work each finished /deliver run still needed.

Reads the /deliver state files, the PRs they opened and the human review on them,
and reports per run and per week. See README.md next to this file.
"""

import argparse
import collections
import concurrent.futures
import datetime
import hashlib
import html
import importlib.util
import json
import re
import shutil
import subprocess
import tarfile
import io
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("skill_eval", HERE / "eval.py")
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

MAIN_REPO = ev.MAIN_REPO
PLANS = MAIN_REPO / ev.PLANS_DIR
OUT_ROOT = ev.EVAL_HOME / "scorecard"
CACHE = OUT_ROOT / "cache"
SETUPS = CACHE / "setups"
GRACE = datetime.timedelta(minutes=10)
NOW_PARTS = ("CLAUDE.md", "agents", "skills", "hooks", "knowledge", "scripts")
CATEGORIES = ("rule-broken", "missing-rule", "bug", "business", "discussion")
ACTIONABLE = ("rule-broken", "missing-rule", "bug")
# Left out of the line counts: what a CLI generates (the paths the setup's
# hooks guard) and lockfiles. Neither is work /deliver or a human wrote.
LOCKFILES = r"(^|/)(yarn\.lock|package-lock\.json|pnpm-lock\.yaml|packages\.lock\.json|bun\.lockb?)$"
GENERATED = re.compile("|".join([re.escape(g) for g in ev.GUARDED] + [LOCKFILES]))
AREA_ATTEMPTS = [(a["id"], a["attempts"].split(".", 1)[1]) for a in ev.CFG.get("areas") or []]
ROUND_CAP = ev.CFG.get("self_check_cap") or 2
ATTEMPTS_HEAD = "/".join(area for area, _ in AREA_ATTEMPTS)
SETUP_LOCK = threading.Lock()

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "comments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "then_ref": {"type": "string"},
                    "now_ref": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["id", "category", "then_ref", "now_ref", "note"],
            },
        }
    },
    "required": ["comments"],
}

CLASSIFY_PROMPT = """You are grading the human review comments left on a pull request that an AI coding agent built.
The agent worked from a written setup: CLAUDE.md, agents, skills, hooks and knowledge files.
Two copies of that setup are in your working directory:

- `{then_dir}/` — the setup as it was when the agent built this PR
- `{now_dir}/` — the setup today

Search them with Grep, Glob and Read before you decide. Do not guess whether a rule exists: look for it.

For EVERY comment below, pick exactly one category:

- `rule-broken` — asks for a code change, and `{then_dir}/` already stated that rule or pattern. The agent had the rule and did not follow it. `then_ref` = the file (path relative to `{then_dir}/`) that states it.
- `missing-rule` — asks for a code change about a convention, pattern or project practice that `{then_dir}/` did not state. `then_ref` = "".
- `bug` — asks for a code change because the code is wrong for this change: logic, data, edge case, regression, missing case. Not a general convention.
- `business` — about what the product should do: requirements, wording, a decision only the team or client can make. The agent could not have known it from the setup.
- `discussion` — no change asked: a question answered without change, praise, a reply, an FYI.

For every category, set `now_ref` to the file (relative to `{now_dir}/`) that states the rule today, or "" if none does. For `bug`, `business` and `discussion` use "" unless a rule in the setup clearly covers it.
`note`: one short English line saying what the comment asks for.
Return every comment id exactly once.

PR #{pr}: {title}

Comments:
{comments}
"""


def say(msg):
    ev.say(msg)


def parse_ts(text):
    if not text:
        return None
    text = text.strip().replace("Z", "+00:00")
    try:
        ts = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    return ts


def iso(ts):
    return ts.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else ""


def gh_lines(*args):
    out = ev.gh(*args)
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def load_runs(since):
    runs = []
    for path in sorted(PLANS.glob("*.state.json")):
        key = path.name[: -len(".state.json")]
        if not ev.TICKET_RE.match(key):
            continue
        st = ev.read_json(path)
        ready_at = None
        report = st.get("report", {}).get("path") if isinstance(st.get("report"), dict) else None
        report_path = MAIN_REPO / report if report else PLANS / f"{key}.report.md"
        if report_path.exists():
            m = re.search(r"\*\*Recorded:\*\*\s*(\S+)", report_path.read_text(errors="ignore"))
            if m:
                ready_at = parse_ts(m.group(1))
        updated = parse_ts(st.get("updatedAt"))
        when = ready_at or updated
        if since and when and when.date() < since:
            continue
        verify = st.get("verify") or {}
        stop = st.get("stop") or {}
        runs.append({
            "key": key,
            "stage": st.get("stage"),
            "pr": st.get("prNumber"),
            "ready_at": ready_at,
            "ready_source": "report" if ready_at else "updatedAt",
            "when": when,
            "verify": {
                "verdict": verify.get("verdict"),
                "tier": verify.get("tier"),
                **{area: verify.get(field) for area, field in AREA_ATTEMPTS},
            },
            "self_check_rounds": (st.get("selfCheck") or {}).get("round"),
            "stop_reason": stop.get("reason"),
            "stop_summary": stop.get("summary"),
        })
    return runs


def human(user, pr_author):
    if not user:
        return False
    login = user.get("login") or ""
    return user.get("type") != "Bot" and not login.endswith("[bot]") and login.lower() != (pr_author or "").lower()


def fetch_pr(run):
    n = run["pr"]
    view = ev.gh_json("pr", "view", str(n), "--repo", ev.REPO, "--json",
                      "number,title,state,author,headRefOid,mergedAt,baseRefName,additions,deletions,changedFiles,files,commits,url")
    author = view["author"]["login"]
    ready_at = run["ready_at"] or run["when"]
    commits = [{"oid": c["oid"], "at": parse_ts(c["committedDate"]), "headline": c["messageHeadline"]}
               for c in view["commits"]]
    commits.sort(key=lambda c: c["at"])
    cutoff = ready_at + GRACE if ready_at else None
    shipped = [c for c in commits if cutoff and c["at"] <= cutoff] or commits[:1]
    ship_sha = shipped[-1]["oid"]
    after = [c for c in commits if c["at"] > shipped[-1]["at"]]

    cmp = ev.gh_json("api", f"repos/{ev.REPO}/compare/{view['baseRefName']}...{ship_sha}")
    ship_files = {f["filename"]: f["additions"] + f["deletions"] for f in cmp.get("files", [])}
    pr_files = {f["path"] for f in view["files"]}
    scope = pr_files | set(ship_files)

    rework = []
    for c in after:
        detail = ev.gh_json("api", f"repos/{ev.REPO}/commits/{c['oid']}")
        if len(detail.get("parents", [])) > 1:
            continue
        files = {f["filename"]: f["additions"] + f["deletions"] for f in detail.get("files", []) if f["filename"] in scope}
        rework.append({
            "oid": c["oid"][:9],
            "headline": c["headline"],
            "at": iso(c["at"]),
            "files": files,
        })

    comments = []
    for c in gh_lines("api", "--paginate", f"repos/{ev.REPO}/pulls/{n}/comments", "--jq",
                      ".[] | {id, user: {login: .user.login, type: .user.type}, path, line: (.line // .original_line), body, diff_hunk, html_url, created_at, in_reply_to_id}"):
        if human(c["user"], author):
            comments.append({"id": f"c{c['id']}", "kind": "inline", "login": c["user"]["login"], "path": c["path"],
                             "line": c["line"], "body": c["body"], "hunk": (c.get("diff_hunk") or "")[-1200:],
                             "url": c["html_url"], "at": c["created_at"], "reply": bool(c.get("in_reply_to_id"))})
    for r in gh_lines("api", "--paginate", f"repos/{ev.REPO}/pulls/{n}/reviews", "--jq",
                      ".[] | {id, user: {login: .user.login, type: .user.type}, body, html_url, submitted_at, state}"):
        if human(r["user"], author) and (r.get("body") or "").strip():
            comments.append({"id": f"r{r['id']}", "kind": "review", "login": r["user"]["login"], "path": "", "line": None,
                             "body": r["body"], "hunk": "", "url": r["html_url"], "at": r["submitted_at"], "reply": False})
    for c in gh_lines("api", "--paginate", f"repos/{ev.REPO}/issues/{n}/comments", "--jq",
                      ".[] | {id, user: {login: .user.login, type: .user.type}, body, html_url, created_at}"):
        if human(c["user"], author):
            comments.append({"id": f"i{c['id']}", "kind": "conversation", "login": c["user"]["login"], "path": "",
                             "line": None, "body": c["body"], "hunk": "", "url": c["html_url"], "at": c["created_at"],
                             "reply": False})

    return {
        "number": n,
        "title": view["title"],
        "url": view["url"],
        "state": view["state"],
        "author": author,
        "merged_at": view.get("mergedAt"),
        "ship_sha": ship_sha[:9],
        "ship_files": ship_files,
        "final_lines": view["additions"] + view["deletions"],
        "commits_total": len(commits),
        "rework": rework,
        "comments": comments,
        "fetched_at": ev.now_iso(),
    }


def counted(files):
    return sum(v for k, v in files.items() if not GENERATED.search(k))


def pr_data(run, refresh):
    path = CACHE / f"pr-{run['pr']}.json"
    data = None
    if path.exists() and not refresh:
        data = ev.read_json(path)
        if data.get("state") not in ("MERGED", "CLOSED") or not isinstance(data.get("ship_files"), dict):
            data = None
    if data is None:
        data = fetch_pr(run)
        ev.write_json(path, data)
    data["ship_lines"] = counted(data["ship_files"])
    for r in data["rework"]:
        r["lines"] = counted(r["files"])
    data["rework_lines"] = sum(r["lines"] for r in data["rework"])
    return data


def setup_then(ts):
    """The project's tracked .claude/ as it was on the base branch at `ts`."""
    branch = f"origin/{ev.BASE_BRANCH}"
    sha = ev.git("-C", MAIN_REPO, "rev-list", "-1", f"--before={iso(ts)}", branch, "--", ".claude").strip()
    if not sha:
        return None, None
    dest = SETUPS / f"then-{sha[:9]}"
    with SETUP_LOCK:
        if not dest.exists():
            tmp = dest.with_name(dest.name + ".tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            raw = subprocess.run([ev.REAL_GIT, "-C", str(MAIN_REPO), "archive", sha, ".claude"],
                                 capture_output=True, check=True).stdout
            with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
                tar.extractall(tmp, filter="data")
            (tmp / ".claude").rename(tmp / "setup")
            for p in (tmp / "setup").glob("*.local.json"):
                p.unlink()
            tmp.rename(dest)
    return dest.name + "/setup", sha[:9]


def setup_now():
    src = MAIN_REPO / ".claude"
    digest = hashlib.sha256()
    for part in NOW_PARTS:
        p = src / part
        files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())
        for f in files:
            digest.update(str(f.relative_to(src)).encode())
            digest.update(f.read_bytes())
    h = digest.hexdigest()[:9]
    dest = SETUPS / f"now-{h}"
    with SETUP_LOCK:
        if not dest.exists():
            tmp = dest.with_name(dest.name + ".tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            (tmp / "setup").mkdir(parents=True)
            for part in NOW_PARTS:
                p = src / part
                if p.is_file():
                    shutil.copy2(p, tmp / "setup" / part)
                elif p.is_dir():
                    shutil.copytree(p, tmp / "setup" / part)
            tmp.rename(dest)
    return dest.name + "/setup", h


def format_comments(comments):
    blocks = []
    for c in comments:
        head = f"### {c['id']} — {c['login']} ({c['kind']}{', reply' if c['reply'] else ''})"
        loc = f"File: {c['path']}:{c['line']}\n" if c["path"] else ""
        hunk = f"Code:\n```\n{c['hunk']}\n```\n" if c["hunk"] else ""
        blocks.append(f"{head}\n{loc}{hunk}Comment:\n{c['body'].strip()}\n")
    return "\n".join(blocks)


def classify(run, data, model, now_dir, now_hash, reclassify):
    comments = data["comments"]
    if not comments:
        return {"items": {}, "cost": 0.0, "then": None, "now": now_hash, "cached": True}
    then_dir, then_sha = setup_then(run["ready_at"] or run["when"])
    if not then_dir:
        then_dir, then_sha = now_dir, now_hash
    key = hashlib.sha256(json.dumps([[c["id"], c["body"]] for c in comments]).encode()
                         + f"{then_sha}|{model}".encode()).hexdigest()[:12]
    path = CACHE / f"classify-{data['number']}-{key}.json"
    if path.exists() and not reclassify:
        out = ev.read_json(path)
        out["cached"] = True
        return out
    prompt = CLASSIFY_PROMPT.format(then_dir=then_dir, now_dir=now_dir, pr=data["number"], title=data["title"],
                                    comments=format_comments(comments))
    result, cost = ev.claude_structured(prompt, CLASSIFY_SCHEMA, model, timeout=1500, cwd=SETUPS,
                                        tools="Read,Grep,Glob")
    items = {}
    for item in result.get("comments", []):
        if item.get("id") in {c["id"] for c in comments}:
            items[item["id"]] = item
    out = {"items": items, "cost": cost, "then": then_sha, "now": now_hash, "classified_at": ev.now_iso(), "cached": False}
    ev.write_json(path, out)
    return out


def week_of(ts):
    y, w, _ = ts.isocalendar()
    return f"{y}-W{w:02d}"


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def fmt(x, pct=False):
    if x is None:
        return "—"
    if pct:
        return f"{x * 100:.0f}%"
    return f"{x:.1f}" if isinstance(x, float) else str(x)


def attempts(v):
    return "/".join("—" if v.get(area) is None else str(v[area]) for area, _ in AREA_ATTEMPTS)


def build(runs, classify_on, model, jobs, refresh, reclassify, max_cost):
    with_pr = [r for r in runs if r["pr"]]
    datas = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futs = {pool.submit(pr_data, r, refresh): r for r in with_pr}
        for fut in concurrent.futures.as_completed(futs):
            r = futs[fut]
            try:
                datas[r["key"]] = fut.result()
                say(f"  ✓ {r['key']} PR #{r['pr']}")
            except Exception as e:
                say(f"  ⚠ {r['key']} PR #{r['pr']}: {e}")

    classes = {}
    cost = 0.0
    if classify_on:
        now_dir, now_hash = setup_now()
        todo = [r for r in with_pr if r["key"] in datas]
        spent = threading.Lock()
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(jobs, 3)) as pool:
            def one(r):
                nonlocal cost
                with spent:
                    if cost >= max_cost:
                        return None
                c = classify(r, datas[r["key"]], model, now_dir, now_hash, reclassify)
                with spent:
                    cost += 0.0 if c.get("cached") else c["cost"]
                return c
            futs = {pool.submit(one, r): r for r in todo}
            for fut in concurrent.futures.as_completed(futs):
                r = futs[fut]
                try:
                    c = fut.result()
                    if c is None:
                        say(f"  ⏸ {r['key']}: skipped, --max-cost-usd reached")
                        continue
                    classes[r["key"]] = c
                    tag = "cached" if c.get("cached") else f"${c['cost']:.2f}"
                    say(f"  ✓ classified {r['key']} ({len(c['items'])} comments, {tag})")
                except Exception as e:
                    say(f"  ⚠ classify {r['key']}: {e}")

    rows = []
    for r in runs:
        d = datas.get(r["key"])
        c = classes.get(r["key"], {}).get("items", {})
        counts = collections.Counter(item["category"] for item in c.values())
        row = dict(r)
        row["data"] = d
        row["classes"] = c
        row["counts"] = dict(counts)
        if d:
            row["comments"] = len(d["comments"])
            row["actionable"] = sum(counts[k] for k in ACTIONABLE) if (c or not d["comments"]) and r["key"] in classes else None
            row["rework_ratio"] = (d["rework_lines"] / d["ship_lines"]) if d["ship_lines"] else None
        rows.append(row)
    return rows, cost


def aggregate(rows):
    done = [r for r in rows if r.get("data")]
    total = collections.Counter()
    for r in done:
        total.update(r["counts"])
    return {
        "runs": len(rows),
        "shipped": len(done),
        "stopped": sum(1 for r in rows if r["stage"] == "stopped"),
        "merged": sum(1 for r in done if r["data"]["state"] == "MERGED"),
        "mean_comments": mean([r["comments"] for r in done]),
        "mean_actionable": mean([r.get("actionable") for r in done]),
        "mean_rework_lines": mean([r["data"]["rework_lines"] for r in done]),
        "mean_rework_ratio": mean([r.get("rework_ratio") for r in done]),
        "no_rework": sum(1 for r in done if r["data"]["rework_lines"] == 0),
        "capped_rounds": sum(1 for r in done if (r["self_check_rounds"] or 0) >= ROUND_CAP),
        "categories": dict(total),
    }


def weekly(rows):
    by = collections.defaultdict(list)
    for r in rows:
        if r.get("data") and r["when"]:
            by[week_of(r["when"])].append(r)
    out = []
    for w in sorted(by):
        rs = by[w]
        cats = collections.Counter()
        for r in rs:
            cats.update(r["counts"])
        out.append({
            "week": w,
            "runs": len(rs),
            "mean_rework_lines": mean([r["data"]["rework_lines"] for r in rs]),
            "mean_rework_ratio": mean([r.get("rework_ratio") for r in rs]),
            "mean_comments": mean([r["comments"] for r in rs]),
            "rule_broken": cats["rule-broken"],
            "missing_rule": cats["missing-rule"],
            "bug": cats["bug"],
        })
    return out


def flatten_comments(rows):
    out = []
    for r in rows:
        d = r.get("data")
        if not d:
            continue
        for c in d["comments"]:
            item = r["classes"].get(c["id"])
            if item:
                out.append({**c, **item, "key": r["key"], "pr": d["number"]})
    return out


def render_md(rows, agg, weeks, comments, cost, model, classify_on):
    lines = ["# /deliver scorecard", "",
             f"Generated {ev.now_iso()} · {agg['runs']} runs · {agg['shipped']} with a PR · {agg['stopped']} stopped · "
             f"classification {'by ' + model + f' (${cost:.2f} this run)' if classify_on else 'off'}", "",
             "## Overall", "",
             "| Metric | Value |", "|---|---|",
             f"| Merged PRs | {agg['merged']} of {agg['shipped']} |",
             f"| PRs no human had to touch after /deliver | {agg['no_rework']} of {agg['shipped']} |",
             f"| Mean rework lines after /deliver | {fmt(agg['mean_rework_lines'])} |",
             f"| Mean rework ÷ shipped lines | {fmt(agg['mean_rework_ratio'], pct=True)} |",
             f"| Mean human comments per PR | {fmt(agg['mean_comments'])} |",
             f"| Mean actionable comments per PR (rule-broken + missing-rule + bug) | {fmt(agg['mean_actionable'])} |",
             f"| Runs that hit the {ROUND_CAP} self-check round cap | {agg['capped_rounds']} |"]
    if classify_on:
        lines += ["", "| Category | Comments |", "|---|---|"]
        lines += [f"| {k} | {agg['categories'].get(k, 0)} |" for k in CATEGORIES]
    lines += ["", "## Per run", "",
              f"| Task | PR | State | Shipped lines | Rework lines | Rework % | Comments | Rule broken | Missing rule | Bug | Business | Verify attempts {ATTEMPTS_HEAD} | Rounds |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: r["when"] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)):
        d = r.get("data")
        if not d:
            continue
        k = r["counts"]
        cls = (lambda name: str(k.get(name, 0))) if r["classes"] else (lambda name: "—")
        lines.append(f"| {r['key']} | [#{d['number']}]({d['url']}) | {d['state'].lower()} | {d['ship_lines']} | {d['rework_lines']} | "
                     f"{fmt(r.get('rework_ratio'), pct=True)} | {r['comments']} | {cls('rule-broken')} | {cls('missing-rule')} | "
                     f"{cls('bug')} | {cls('business')} | {attempts(r['verify'])} | {r['self_check_rounds'] or '—'} |")
    stopped = [r for r in rows if r["stage"] == "stopped" or (not r["pr"] and r["stage"] != "ready")]
    if stopped:
        lines += ["", "## Runs without a PR", "", "| Task | Stage | Stop reason | Summary |", "|---|---|---|---|"]
        for r in stopped:
            lines.append(f"| {r['key']} | {r['stage']} | {r['stop_reason'] or '—'} | {(r['stop_summary'] or '').replace('|', '/')} |")
    if weeks:
        lines += ["", "## By week", "", "| Week | Runs | Mean rework lines | Mean rework % | Mean comments | Rule broken | Missing rule | Bug |",
                  "|---|---|---|---|---|---|---|---|"]
        for w in weeks:
            lines.append(f"| {w['week']} | {w['runs']} | {fmt(w['mean_rework_lines'])} | {fmt(w['mean_rework_ratio'], pct=True)} | "
                         f"{fmt(w['mean_comments'])} | {w['rule_broken']} | {w['missing_rule']} | {w['bug']} |")
    broken = [c for c in comments if c["category"] == "rule-broken"]
    if broken:
        lines += ["", "## Rules the agents had and still broke", "", "| Rule file (then) | Times | Examples |", "|---|---|---|"]
        by = collections.defaultdict(list)
        for c in broken:
            by[c["then_ref"] or "?"].append(c)
        for ref, cs in sorted(by.items(), key=lambda kv: -len(kv[1])):
            ex = "; ".join(f"[{c['key']}]({c['url']}) {c['note']}" for c in cs[:3])
            lines.append(f"| `{ref}` | {len(cs)} | {ex.replace('|', '/')} |")
    missing = [c for c in comments if c["category"] == "missing-rule" and not c["now_ref"]]
    if missing:
        lines += ["", "## Missing rules still not in the setup", ""]
        for c in missing:
            lines.append(f"- [{c['key']}]({c['url']}) — {c['note']}")
    covered = [c for c in comments if c["category"] == "missing-rule" and c["now_ref"]]
    if covered:
        lines += ["", f"## Missing rules added since ({len(covered)})", ""]
        for c in covered:
            lines.append(f"- [{c['key']}]({c['url']}) — {c['note']} → `{c['now_ref']}`")
    lines += ["", "## How to read it", "",
              "- **Rework lines**: lines changed in the PR's files by non-merge commits pushed after /deliver reported ready "
              "(the report's `Recorded` time, plus 10 minutes). Includes fixes made with Claude in a later session. "
              "It is churn: a line rewritten twice counts twice, so it can exceed 100% of what /deliver wrote. "
              "Generated files (the paths the setup's hooks guard, and lockfiles) are left out of both counts.",
              "- **Rule broken**: the setup at ship time already had the rule. **Missing rule**: it did not. "
              "Both are graded by a model against the setup files, so spot-check the links.",
              "- Reviewers who post with /review-pr themselves make their comments AI-written; the counts do not tell them apart."]
    return "\n".join(lines) + "\n"


def render_html(md_rows, agg, weeks, comments, cost, model, classify_on, rows):
    style = ev.REPORT_CSS
    e = html.escape
    parts = [f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
             f"<title>Ship scorecard</title><style>{style}</style></head><body><main>",
             "<h1>/deliver scorecard</h1>",
             f"<p class=muted>Generated {e(ev.now_iso())} · {agg['runs']} runs · {agg['shipped']} with a PR · {agg['stopped']} stopped · "
             f"classification {'by ' + e(model) + f' (${cost:.2f} this run)' if classify_on else 'off'}</p>",
             "<h2>Overall</h2><div class=card><table>"]
    overall = [
        ("Merged PRs", f"{agg['merged']} of {agg['shipped']}"),
        ("PRs no human had to touch after /deliver", f"{agg['no_rework']} of {agg['shipped']}"),
        ("Mean rework lines after /deliver", fmt(agg["mean_rework_lines"])),
        ("Mean rework ÷ shipped lines", fmt(agg["mean_rework_ratio"], pct=True)),
        ("Mean human comments per PR", fmt(agg["mean_comments"])),
        ("Mean actionable comments per PR", fmt(agg["mean_actionable"])),
        (f"Runs at the {ROUND_CAP} self-check round cap", str(agg["capped_rounds"])),
    ]
    if classify_on:
        overall += [(f"Comments: {k}", str(agg["categories"].get(k, 0))) for k in CATEGORIES]
    parts += [f"<tr><th>{e(a)}</th><td class=n>{e(b)}</td></tr>" for a, b in overall]
    parts.append("</table></div>")
    if weeks:
        parts.append("<h2>By week</h2><div class=card><table><tr><th>Week</th><th>Runs</th><th>Rework lines</th><th>Rework %</th>"
                     "<th>Comments</th><th>Rule broken</th><th>Missing rule</th><th>Bug</th></tr>")
        for w in weeks:
            parts.append(f"<tr><td>{w['week']}</td><td class=n>{w['runs']}</td><td class=n>{fmt(w['mean_rework_lines'])}</td>"
                         f"<td class=n>{fmt(w['mean_rework_ratio'], pct=True)}</td><td class=n>{fmt(w['mean_comments'])}</td>"
                         f"<td class=n>{w['rule_broken']}</td><td class=n>{w['missing_rule']}</td><td class=n>{w['bug']}</td></tr>")
        parts.append("</table></div>")
    parts.append("<h2>Per run</h2><div class=card><table><tr><th>Task</th><th>PR</th><th>Shipped</th><th>Rework</th><th>%</th>"
                 f"<th>Comments</th><th>Rule broken</th><th>Missing</th><th>Bug</th><th>Business</th><th>Verify attempts {e(ATTEMPTS_HEAD)}</th><th>Rounds</th></tr>")
    for r in sorted(rows, key=lambda r: r["when"] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)):
        d = r.get("data")
        if not d:
            continue
        k = r["counts"]
        g = (lambda n: str(k.get(n, 0))) if r["classes"] else (lambda n: "—")
        parts.append(f"<tr><td>{e(r['key'])}</td><td><a href='{e(d['url'])}'>#{d['number']}</a> <span class=pill>{e(d['state'].lower())}</span></td>"
                     f"<td class=n>{d['ship_lines']}</td><td class=n>{d['rework_lines']}</td><td class=n>{fmt(r.get('rework_ratio'), pct=True)}</td>"
                     f"<td class=n>{r['comments']}</td><td class=n>{g('rule-broken')}</td><td class=n>{g('missing-rule')}</td>"
                     f"<td class=n>{g('bug')}</td><td class=n>{g('business')}</td><td class=n>{attempts(r['verify'])}</td>"
                     f"<td class=n>{r['self_check_rounds'] or '—'}</td></tr>")
    parts.append("</table></div>")
    if comments:
        parts.append("<h2>Every graded comment</h2>")
        for cat in CATEGORIES:
            cs = [c for c in comments if c["category"] == cat]
            if not cs:
                continue
            parts.append(f"<details class=card><summary><b>{e(cat)}</b> — {len(cs)}</summary><table>"
                         "<tr><th>Task</th><th>Reviewer</th><th>Asks for</th><th>Rule then</th><th>Rule now</th></tr>")
            for c in cs:
                parts.append(f"<tr><td><a href='{e(c['url'])}'>{e(c['key'])}</a></td><td>{e(c['login'])}</td>"
                             f"<td>{e(c['note'])}<details><summary class=muted>comment</summary><pre>{e(c['body'])}</pre></details></td>"
                             f"<td><code>{e(c['then_ref'])}</code></td><td><code>{e(c['now_ref'])}</code></td></tr>")
            parts.append("</table></details>")
    parts.append("</main></body></html>")
    return "".join(parts)


def main():
    ap = argparse.ArgumentParser(description="Scorecard of finished /deliver runs")
    ap.add_argument("--since", help="only runs ready on or after YYYY-MM-DD")
    ap.add_argument("--no-classify", action="store_true", help="skip the model pass over human comments (free)")
    ap.add_argument("--model", default="sonnet", help="model for the comment classification (default sonnet)")
    ap.add_argument("-j", "--jobs", type=int, default=4)
    ap.add_argument("--refresh", action="store_true", help="refetch merged PRs too")
    ap.add_argument("--reclassify", action="store_true", help="ignore cached classifications")
    ap.add_argument("--max-cost-usd", type=float, default=15.0)
    args = ap.parse_args()

    ev.init()
    since = datetime.date.fromisoformat(args.since) if args.since else None
    CACHE.mkdir(parents=True, exist_ok=True)
    SETUPS.mkdir(parents=True, exist_ok=True)
    classify_on = not args.no_classify
    if classify_on:
        ev.git("-C", MAIN_REPO, "fetch", "-q", "origin", ev.BASE_BRANCH)

    runs = load_runs(since)
    if not runs:
        ev.die(f"no /deliver state files under {PLANS}")
    say(f"Scorecard over {len(runs)} runs")
    rows, cost = build(runs, classify_on, args.model, args.jobs, args.refresh, args.reclassify, args.max_cost_usd)
    agg = aggregate(rows)
    weeks = weekly(rows)
    comments = flatten_comments(rows)

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = OUT_ROOT / stamp
    out.mkdir(parents=True, exist_ok=True)
    md = render_md(rows, agg, weeks, comments, cost, args.model, classify_on)
    (out / "summary.md").write_text(md)
    (out / "report.html").write_text(render_html(None, agg, weeks, comments, cost, args.model, classify_on, rows))
    ev.write_json(out / "data.json", {"aggregate": agg, "weeks": weeks,
                                      "rows": [{k: (iso(v) if isinstance(v, datetime.datetime) else v) for k, v in r.items()} for r in rows]})
    latest = OUT_ROOT / "latest"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(out.name)
    print()
    print(md)
    say(f"📄 {out / 'report.html'}")


if __name__ == "__main__":
    main()
