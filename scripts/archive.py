"""Release archives. Only prune unmodified automation-owned releases."""
import hashlib
import json
import os
import re
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path

TAG = re.compile(r"rules-\d{8}-\d+-\d+")
MARK = "rules-backup-v1"
ASSET = "rules.tar.gz"


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True).strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files(root):
    return {p.relative_to(root).as_posix(): digest(p)
            for p in sorted(root.rglob("*")) if p.is_file()}


def pack(root, archive, metadata):
    hashes = files(root)
    if not hashes or any(not k.startswith(("geo/", "lsrules/")) for k in hashes):
        raise ValueError("Unexpected backup contents")
    manifest = archive.parent / "manifest.json"
    checks = archive.parent / "SHA256SUMS"
    manifest.write_text(json.dumps(dict(metadata, files=hashes), indent=2) + "\n")
    checks.write_text("".join(f"{value}  {key}\n" for key, value in hashes.items()))
    with tarfile.open(archive, "w:gz") as tar:
        for key in hashes:
            tar.add(root / key, arcname=key, recursive=False)
        for path in (manifest, checks):
            tar.add(path, arcname=path.name)


def unpack(archive, expected, dest):
    if digest(archive) != expected:
        raise ValueError("Release digest mismatch")
    dest.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        manifest = json.load(tar.extractfile("manifest.json"))
        for member in tar:
            name = member.name
            if not member.isfile() or ".." in Path(name).parts:
                raise ValueError("Unsafe archive entry")
            if name in ("manifest.json", "SHA256SUMS"):
                continue
            if not name.startswith(("geo/", "lsrules/")):
                raise ValueError("Unexpected archive path")
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                out.write(tar.extractfile(member).read())
    if not manifest["files"] or files(dest) != manifest["files"]:
        raise ValueError("Restored file mismatch")
    return manifest


def managed(release):
    return (TAG.fullmatch(release["tag_name"]) and not release["draft"]
            and release["author"]["login"] == "github-actions[bot]"
            and (release.get("body") or "").startswith(MARK + " "))


def expired(releases):
    # A single release may represent a day, an ISO week and a month.
    candidates = sorted((r for r in releases if managed(r)
                         and r["name"] == r["tag_name"] and r["prerelease"]),
                        key=lambda r: r["published_at"], reverse=True)
    keep = set()
    for fmt, limit in [("%Y-%m-%d", 7), ("%G-%V", 4), ("%Y-%m", 3)]:
        buckets = set()
        for release in candidates:
            key = datetime.fromisoformat(release["published_at"].replace("Z", "+00:00")).strftime(fmt)
            if key not in buckets:
                keep.add(release["tag_name"])
                buckets.add(key)
            if len(buckets) >= limit:
                break
    return [r["tag_name"] for r in candidates if r["tag_name"] not in keep]


def release_info(tag):
    if not TAG.fullmatch(tag):
        raise ValueError("Expected an exact rules release tag")
    info = json.loads(gh("api", "repos/{owner}/{repo}/releases/tags/" + tag))
    if not managed(info):
        raise ValueError("Not a managed release")
    return info


def restore(tag, folder, dest):
    info = release_info(tag)
    expected = info["body"].split()[1]
    gh("release", "download", tag, "-p", ASSET, "-D", str(folder))
    return unpack(folder / ASSET, expected, dest)


def backup(root, folder, metadata):
    now = datetime.now(timezone.utc)
    tag = f"rules-{now:%Y%m%d}-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    archive = folder / ASSET
    pack(root, archive, dict(metadata, created=now.isoformat(), source=os.environ["GITHUB_SHA"]))
    sha = digest(archive)
    gh("release", "create", tag, str(archive), "--prerelease", "--target", os.environ["GITHUB_SHA"],
       "--title", tag, "--notes", f"{MARK} {sha}")
    check = folder / "check"
    check.mkdir()
    restore(tag, check, check / "out")
    if files(check / "out") != files(root):
        raise ValueError("Backup round trip failed")
    print("Verified backup", tag)
    return tag


def prune():
    pages = json.loads(gh("api", "--paginate", "--slurp", "repos/{owner}/{repo}/releases?per_page=100"))
    for tag in expired([r for page in pages for r in page]):
        current = release_info(tag)
        if current["name"] == tag and current["prerelease"]:
            gh("release", "delete", tag, "--cleanup-tag", "--yes")
