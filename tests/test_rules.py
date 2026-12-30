import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import archive
import build
import publish
import upstream


class BuildTests(unittest.TestCase):
    def test_cn_ipv6_uses_final_cn_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            upstream_dir = root / "upstream"
            (upstream_dir / "geoip").mkdir(parents=True)
            (root / "remove/geoip").mkdir(parents=True)
            (root / "add/geoip").mkdir(parents=True)
            (root / "sources.yaml").write_text(
                "geoip:\n  cn: {fallback: true}\n  cn-ipv6: {fallback: true, ipv6-from: cn}\n"
            )
            (upstream_dir / "geoip/cn.list").write_text("192.0.2.0/24\n2001:db8:1::/48\n2001:db8:2::/48\n")
            (root / "remove/geoip/cn.yaml").write_text("payload:\n  - 2001:db8:1::/48\n")
            (root / "add/geoip/cn.yaml").write_text("payload:\n  - 2001:db8:3::/48\n")
            output = root / "out"
            args = ["build.py", "--root", str(root), "--upstream", str(upstream_dir), "--out", str(output)]
            with patch.object(sys, "argv", args), patch.object(build, "LSRULES", {}):
                build.main()
            cn = yaml.safe_load((output / "geo/geoip/cn.yaml").read_text())["payload"]
            ipv6 = yaml.safe_load((output / "geo/geoip/cn-ipv6.yaml").read_text())["payload"]
            self.assertEqual(cn, ["192.0.2.0/24", "2001:db8:2::/48", "2001:db8:3::/48"])
            self.assertEqual(ipv6, ["2001:db8:2::/48", "2001:db8:3::/48"])


class ReleaseTests(unittest.TestCase):
    def test_retention(self):
        releases = []
        for n in range(125):
            day = date(2026, 12, 23) - timedelta(days=n)
            tag = f"rules-{day:%Y%m%d}-42-1"
            releases.append(dict(tag_name=tag, name=tag, draft=False, prerelease=True,
                                 author={"login": "github-actions[bot]"},
                                 body=archive.MARK + " digest", published_at=day.isoformat()))
        releases[-1]["name"] = "keep"
        releases[-2]["author"]["login"] = "other"
        releases[-3]["body"] = "manual"
        gone = set(archive.expired(releases))
        self.assertTrue(gone)
        for i in [0, 6, 10, 17, 23, 53, -3, -2, -1]:
            self.assertNotIn(releases[i]["tag_name"], gone)
        self.assertIn(releases[85]["tag_name"], gone)

    def test_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            (source / "geo").mkdir(parents=True)
            (source / "geo/test").write_text("payload")
            file = root / archive.ASSET
            archive.pack(source, file, {"rules": 1})
            checksum = archive.digest(file)
            archive.unpack(file, checksum, root / "restored")
            self.assertEqual(archive.files(source), archive.files(root / "restored"))
            file.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                archive.unpack(file, checksum, root / "bad")
            self.assertFalse((root / "bad").exists())

    def test_missing_required(self):
        cfg = {"rule-providers": {"one": {"url": publish.BASE + "geo/geosite/a.mrs"}}}
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            publish.validate(Path(tmp), cfg, "missing")

    def test_upstream_ignores_local_commits(self):
        with patch.object(upstream, "run", side_effect=["head", "0"]):
            self.assertEqual(upstream.report(), "")
        with patch.object(upstream, "run", side_effect=["head", "1", "base", "2 1 add/test"]):
            self.assertIn("base...head", upstream.report())

    def test_restore_resume_in_disposable_repo(self):
        git = publish.git
        original = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            try:
                os.chdir(tmp)
                git("init", "-q", "-b", "main")
                git("init", "-q", "--bare", "remote.git")
                git("remote", "add", "origin", str(tmp / "remote.git"))
                base = tmp / "base"
                for sub in ("geo", "lsrules"):
                    (base / sub).mkdir(parents=True)
                    (base / sub / "sample").write_text("original")
                publish.publish(base, "", "initial")

                def restore(tag, folder, dest):
                    for sub in ("geo", "lsrules"):
                        (dest / sub).mkdir(parents=True)
                        (dest / sub / "sample").write_text("restored")
                    return {"rules": 1}

                def run(action):
                    with tempfile.TemporaryDirectory() as work:
                        publish.execute(action, "release", True, Path(work))

                def head():
                    return git("ls-remote", "origin", "refs/heads/meta").split()[0]

                with patch.object(archive, "gh", return_value="{}"), \
                        patch.object(archive, "restore", side_effect=restore), \
                        patch.object(publish, "validate", return_value=1):
                    before = head()
                    run("verify")
                    self.assertEqual(head(), before)
                    run("restore")
                    restored = head()
                    self.assertNotEqual(restored, before)
                    self.assertEqual(git("show", restored + ":geo/sample"), "restored")
                    self.assertEqual(git("show", restored + ":.paused"), "release")
                    with patch("builtins.print") as notice:
                        run("build")
                        notice.assert_called_once()
                    self.assertEqual(head(), restored)
                    run("resume")
                    self.assertNotIn(".paused", git("ls-tree", "--name-only", head()))
                    self.assertEqual(git("show", head() + ":geo/sample"), "restored")
            finally:
                os.chdir(original)
