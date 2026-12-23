"""Build, check and atomically replace the rules branch, or restore a release."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

import archive

CONFIG = "yzzhaophys/clash-config-public"
REPO = "yzzhaophys/mihomo-rules"
BASE = f"https://raw.githubusercontent.com/{REPO}/meta/"
KINDS = {"geosite": "domain", "geoip": "ipcidr"}


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], text=True, **kwargs).strip()


def revision(repo, branch):
    return archive.gh("api", f"repos/{repo}/commits/{branch}", "--jq", ".sha")


def validate(root, config, mihomo):
    rules = {path.relative_to(root).as_posix(): path for path in root.glob("geo/*/*.mrs")}
    needed = 0
    for provider in config["rule-providers"].values():
        url = provider["url"]
        if url.startswith(BASE):
            name = url[len(BASE):]
            if (name not in rules or provider["format"] != "mrs"
                    or KINDS[name.split("/")[1]] != provider["behavior"]):
                raise ValueError(f"Missing or incompatible rule: {name}")
            needed += 1
    if not needed:
        raise ValueError("No matching providers in home.yaml")
    with tempfile.TemporaryDirectory() as tmp:
        for name, path in sorted(rules.items()):
            target = Path(tmp, "decoded")
            subprocess.run([mihomo, "convert-ruleset", KINDS[path.parent.name], "mrs", path, target],
                           check=True, timeout=30)
            if not target.is_file():
                raise ValueError(f"Unreadable rule: {name}")
            target.unlink()
    print(f"Decoded {len(rules)} rules, {needed} required by home.yaml")
    return len(rules)


def publish(out, previous, message):
    # Import a parentless commit without putting the checkout or credentials in it.
    git("init", "-q", "-b", "meta", cwd=out)
    git("add", "-f", ".", cwd=out)
    git("-c", "user.name=github-actions[bot]", "-c",
        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit", "-qm", message, cwd=out)
    sha = git("rev-parse", "HEAD", cwd=out)
    git("fetch", "--no-tags", str(out), "HEAD")
    git("push", f"--force-with-lease=refs/heads/meta:{previous}", "origin", f"{sha}:refs/heads/meta")
    if git("ls-remote", "origin", "refs/heads/meta").split()[0] != sha:
        raise ValueError("Published branch verification failed")
    print("Published", sha)


def execute(action, tag, pause, tmp):
    git("fetch", "--depth=1", "--no-tags", "origin", "refs/heads/meta")
    previous = git("rev-parse", "FETCH_HEAD")
    prev, out = tmp / "prev", tmp / "out"
    prev.mkdir()
    git("checkout", previous, "--", "geo", "lsrules",
        env=dict(os.environ, GIT_WORK_TREE=str(prev), GIT_INDEX_FILE=str(tmp / "prev.index")))
    paused = ".paused" in git("ls-tree", "--name-only", previous).splitlines()
    if action == "build" and paused:
        print("::warning::Publication paused. Run rollback.yml with resume first.")
        return
    config_sha = revision(CONFIG, "main")
    config = yaml.safe_load(archive.gh("api", f"repos/{CONFIG}/contents/home.yaml?ref={config_sha}",
                                      "-H", "Accept: application/vnd.github.raw+json"))
    mihomo = str(Path("mihomo").resolve())
    if action == "build":
        upstream = revision("MetaCubeX/meta-rules-dat", "meta")
        subprocess.run([sys.executable, "scripts/build.py", "--out", out, "--prev", prev / "geo",
                        "--mihomo", mihomo, "--allow-shrink", os.environ.get("ALLOW_SHRINK", "")],
                       env=dict(os.environ, UPSTREAM_REV=upstream), check=True)
        count = validate(out, config, mihomo)
        tag = archive.backup(out, tmp, dict(config=config_sha, upstream=upstream, rules=count))
    elif action == "resume":
        if not paused:
            raise ValueError("Publication is not paused")
        shutil.copytree(prev, out)
        validate(out, config, mihomo)
        tag = previous
    else:
        manifest = archive.restore(tag, tmp, out)
        if validate(out, config, mihomo) != manifest["rules"]:
            raise ValueError("Archive rule count mismatch")
        if action == "verify":
            print("Dry run complete. No branch changed.")
            return
        if pause:
            (out / ".paused").write_text(tag + "\n")
    publish(out, previous, f"{action} {tag}")
    if action == "build":
        archive.prune()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["build", "verify", "restore", "resume"])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        execute(args.action, os.environ.get("RELEASE_TAG", ""), os.environ.get("PAUSE", "true") == "true",
                Path(directory))
