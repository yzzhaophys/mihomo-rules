"""Report only commits not reachable from our main, never run upstream code."""
import json
import subprocess

TITLE = "上游规则源码有更新"
MARK = "<!-- upstream-watch-v1 -->"


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def report():
    ref = "FETCH_HEAD"
    head = run("git", "rev-parse", ref)
    count = int(run("git", "rev-list", "--count", ref, "^HEAD"))
    if not count:
        return ""
    base = run("git", "merge-base", "HEAD", ref)
    changes = run("git", "diff", "--numstat", base, ref).replace("`", "'")
    return (f"{MARK}\n上游有 {count} 个未合并提交。请审核规则及工作流后再合并。\n\n"
            f"[查看上游差异](https://github.com/uhovohu/mihomo-rules/compare/{base}...{head})"
            f"\n\n新增行、删除行及文件名（最多显示 12000 字符）\n\n    "
            + changes[:12000].replace("\n", "\n    "))


def main():
    body = report()
    pages = json.loads(run("gh", "api", "--paginate", "--slurp",
                           "repos/{owner}/{repo}/issues?state=all&per_page=100"))
    issue = next((i for page in pages for i in page if (i.get("body") or "").startswith(MARK)
                  and i["user"]["login"] == "github-actions[bot]"), None)
    if issue:
        if not body and issue["state"] == "open":
            run("gh", "issue", "close", str(issue["number"]))
        elif body and body != issue["body"].strip():
            if issue["state"] == "closed":
                run("gh", "issue", "reopen", str(issue["number"]))
            run("gh", "api", "-X", "PATCH", "repos/{owner}/{repo}/issues/" + str(issue["number"]),
                "-f", "body=" + body)
    elif body:
        run("gh", "issue", "create", "--title", TITLE, "--body", body)
    print(body or "No upstream commits pending.")


if __name__ == "__main__":
    main()
