"""Local snapshots and the restricted receiver, without network or real assistants."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent-cast"))
import cast
import cast_sync as sync


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.home = home
        self.root = home / "演示 project"
        self.root.mkdir()
        self.file = self.root / "main.py"
        self.file.write_bytes(b"print(123)")
        self.cfg = home / "config.json"
        self.cache = home / "ssh-snapshots"
        self.cache.mkdir()
        profile = home / "profile"
        profile.write_bytes(b"ssh")
        self.member = {"kind": "ssh", "cmd": ["demo", "fixed"], "remote_member": "pi", "ssh_config": str(profile)}
        self.cfg.write_text(json.dumps({"members": {"a": self.member, "b": dict(self.member, remote_member="codex"),
                                                   "other": dict(self.member, cmd=["other", "fixed"]),
                                                   "pi": {"kind": "pi", "cmd": ["pi"]}},
                                        "tested": {}, "scenes": {}}))
        self.enterContext(mock.patch.object(cast, "config_path", return_value=str(self.cfg)))
        self.enterContext(contextlib.chdir(self.root))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def preview(self):
        self.output.seek(0)
        self.output.truncate()
        cast.sync([".", "--to", "a"])
        return re.search("预览码 ([a-f0-9]+)", self.output.getvalue())[1]

    def approve(self):
        cast.sync([".", "--to", "a", "--approve", self.preview()])

    def test_no_network_without_consent_and_scope_change(self):
        with mock.patch.object(cast, "ssh_request") as send:
            code = self.preview()
            self.file.write_bytes(b"changed")
            with self.assertRaises(cast.Fail):
                cast.sync([".", "--to", "a", "--approve", code])
            with self.assertRaises(cast.Fail):
                cast.run(["ask", ".", "hello", "--to", "a"])
            self.approve()
            for scene, targets in [("work", "a"), ("ask", "other"), ("ask", "a,other")]:
                with self.assertRaises(cast.Fail):
                    cast.submit([scene, ".", "hello", "--to", targets])
            with contextlib.chdir(self.home), self.assertRaises(cast.Fail):
                cast.submit(["ask", ".", "hello", "--to", "a"])
            cast.sync([".", "--to", "a", "--revoke"])
            with self.assertRaises(cast.Fail):
                cast.submit(["ask", ".", "hello", "--to", "a"])
            self.approve()
            Path(self.member["ssh_config"]).write_bytes(b"changed")
            with self.assertRaises(cast.Fail):
                cast.submit(["ask", ".", "hello", "--to", "a"])
            send.assert_not_called()

    def test_filters_plain_and_git(self):
        for rel, data in {
            "ignored.py": b"one", ".gitignore": b"ignored.py\nnested/skip.py\n", "nested/skip.py": b"two",
            ".agentcastignore": b"manual/\n*.extra.py\n", "manual/a.py": b"manual", "a.extra.py": b"test",
            "node_modules/example.py": b"deps", ".ssh/config.py": b"config", ".env.dev": b"env",
            "学生名单.txt": b"personal", "db.json": b'{"password":"example-password"}',
            "bad.py": b"api_key = 'sensitive-key'", "key.pem": b"test", "binary.txt": b"hi\0",
            "big.txt": b"!" * (sync.MAX_FILE + 1), "nested/说明.md": "内容".encode(),
        }.items():
            path = self.root / rel
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        with contextlib.suppress(OSError):
            (self.root / "link.py").symlink_to(self.file)
        expected = {"main.py", "nested/说明.md"}
        self.assertEqual(set(sync.collect(self.root)[0]), expected)
        subprocess.run(["git", "init", "-q"], check=True)
        subprocess.run(["git", "add", "-f", "ignored.py"], check=True)
        self.assertEqual(set(sync.collect(self.root)[0]), expected)

    def send(self, payload):
        body = dict(payload)
        return sync.receive(self.cache, body.pop("action"), body)

    def upload(self):
        return sync.upload(*sync.collect(self.root)[:2], self.send)

    def test_batch_and_immutable_incremental_checkout(self):
        a = self.root / "a.txt"
        a.write_bytes(b"a" * sync.MAX_FILE)
        (self.root / "b.txt").write_bytes(b"b" * sync.MAX_FILE)
        first, count, _ = self.upload()
        self.assertEqual(count, 3)
        self.assertEqual(self.upload(), (first, 0, 0))
        self.file.write_bytes(b"update")
        a.unlink()
        second, count, size = self.upload()
        self.assertNotEqual(first, second)
        self.assertEqual((count, size), (1, 6))
        for version, expected in [(first, b"print(123)"), (second, b"update")]:
            folder = self.home / version
            sync.checkout(self.cache, sync.lookup(self.cache, version), folder)
            self.assertEqual((folder / "main.py").read_bytes(), expected)
            self.assertEqual((folder / "a.txt").exists(), version == first)

    def test_bad_messages_cache_limits_and_expiry(self):
        with self.assertRaises(sync.SyncError):
            sync.cache_root(self.cfg)
        for path in ("../x.py", "/abs.py", "c:\\x.py", "a/.git/x.py", ".env", "a//x.py", "a/../x.py"):
            with self.assertRaises(sync.SyncError):
                self.send({"action": "sync-check", "files": {path: "0" * 64}})
        with self.assertRaises(sync.SyncError):
            self.send({"action": "sync-put", "blobs": {"0" * 64: "YWJj"}})
        with mock.patch.object(sync, "MAX_CACHE", 1), self.assertRaises(sync.SyncError):
            self.upload()
        version = self.upload()[0]
        digest = sync.lookup(self.cache, version)
        next(self.cache.glob("*.blob")).write_bytes(b"wrong")
        with self.assertRaises(sync.SyncError):
            sync.checkout(self.cache, digest, self.home / "bad")
        past = time.time() - 86401
        for path in self.cache.iterdir():
            os.utime(path, (past, past))
        with self.assertRaises(sync.SyncError):
            sync.lookup(self.cache, version)
        self.assertEqual(self.upload()[1], 1)

    def test_batch_submit_shares_snapshot_and_literal_task(self):
        self.approve()
        jobs = []

        def send(name, member, payload, timeout):
            if payload["action"] == "submit":
                jobs.append(payload)
                self.file.write_bytes(b"later")
                return dict(id=payload["id"], state="queued")
            return self.send(payload)

        with mock.patch.object(cast, "ssh_request", side_effect=send) as ssh:
            cast.submit(["ask", ".", "main.py", "--to", "a,b"])
        self.assertEqual(ssh.call_count, 5)
        self.assertEqual(jobs[0]["project"], jobs[1]["project"])
        self.assertNotEqual(jobs[0]["id"], jobs[1]["id"])
        self.assertEqual(jobs[0]["task"], "main.py")

    def test_receiver_isolated_and_read_only(self):
        (self.home / "ssh-sync.enabled").touch()
        projects = self.home / "projects.json"
        projects.write_text("{}")

        def transport(name, member, payload, timeout):
            data = json.dumps(dict(payload, member="pi")).encode()
            out = io.StringIO()
            with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))), contextlib.redirect_stdout(out):
                cast.serve_ssh([str(projects)])
            return json.loads(out.getvalue())

        def answer(config, name, scene, folder, *args, **kwargs):
            self.assertFalse(scene["exec"])
            self.assertTrue(config["members"][name]["remote_readonly"])
            path = Path(folder) / "main.py"
            self.assertEqual(path.read_bytes(), b"print(123)")
            if mutate:
                path.write_bytes(b"changed")
            return {"answer": "123", "problems": []}

        self.approve()
        with mock.patch.object(cast, "ssh_request", side_effect=transport), mock.patch.object(cast, "call", side_effect=answer):
            mutate = False
            cast.run(["ask", ".", "read", "--to", "a"])
            mutate = True
            with self.assertRaises(cast.Fail):
                cast.run(["ask", ".", "read", "--to", "a"])
        self.assertEqual(self.file.read_bytes(), b"print(123)")
