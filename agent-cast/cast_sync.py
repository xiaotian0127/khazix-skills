"""Opt-in, content-addressed source snapshots for Agent Cast's restricted SSH entry."""
from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

MAX_FILE = 256 * 1024
MAX_TOTAL = 12 * 1024 * 1024
MAX_FILES = 2000
MAX_CACHE = 128 * 1024 * 1024
DIGEST = re.compile(r"[a-f0-9]{64}")
PREFIX = "snapshot-"
EXCLUDE = set("""
node_modules vendor packages-cache target dist build out coverage __pycache__
venv env site-packages bower_components bin obj tmp temp logs backups backup
private secrets credentials data datasets uploads exports personal pii
agents.md claude.md gemini.md mcp.json settings.local.json
隐私 私密 个人信息 学生信息 通讯录 成绩单
""".split())
SOURCE = set("""
py pyi js jsx mjs cjs ts tsx vue svelte astro css scss sass less html htm
java kt kts go rs rb php swift dart c cc cpp cxx h hpp cs fs scala lua r jl
sh bash zsh ps1 bat cmd pl ex exs erl hs clj groovy gradle cmake mod sum
md mdx rst txt json jsonc toml yaml yml xml properties proto graphql gql
""".split())
SENSITIVE = re.compile(
    r"secret|credential|passw(or)?d|api[-_]?key|token|private[-_]?key|id_(rsa|ed25519)|"
    r"(^|[._-])(auth|users?|contacts?|students?|customer[s]?|confidential|production|local|private|dump)([._-]|$)|"
    r"密码|密钥|机密|个人信息|通讯录|名单|身份证|成绩|花名册|学生信息", re.I)
SECRET = re.compile(
    rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|qwen-|AIza|AKIA)[a-z0-9_-]{14,}|"
    rb"(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|authorization|private[_-]?key)"
    rb"""["']?\s*[:=]\s*["']?[^\s"']{4,}|bearer\s+[a-z0-9._-]{10,}|://[^\s/:]+:[^\s/]+@|"""
    rb"(?<!\d)(?:1[3-9]\d{9}|\d{17}[\dx])(?!\d)", re.I)


class SyncError(Exception):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(value):
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def safe_name(name):
    return (bool(name) and not name.startswith(".") and not name.endswith((" ", "."))
            and name.casefold() not in EXCLUDE and not SENSITIVE.search(name)
            and not re.search(r'[\x00-\x1f\x7f/\\:*?"<>|\ud800-\udfff]', name))


def source_name(name):
    return (name.lower() in {"makefile", "dockerfile", "license", "readme", "gemfile"}
            or name.rpartition(".")[2].lower() in SOURCE and "." in name)


def safe_text(data):
    if len(data) > MAX_FILE or b"\0" in data or SECRET.search(data):
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def ordinary(info):
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read_regular(path, root):
    info = path.lstat()
    if (not ordinary(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_size > MAX_FILE or not path.resolve(strict=True).is_relative_to(root)):
        return None
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise SyncError("扫描期间文件发生替换，请重新预览")
        data = stream.read(MAX_FILE + 1)
    return data if len(data) <= MAX_FILE else None


def git_ignored(root, names):
    # Also respect nested .gitignore in a plain directory without creating .git there.
    def git(*args, data=None):
        return subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=root, input=data,
                              capture_output=True, timeout=30)
    with tempfile.TemporaryDirectory(prefix="cast-ignore.") as tmp:
        opts = []
        if not any((parent / ".git").exists() for parent in (root, *root.parents)):
            if git("init", "--bare", "--template=", tmp).returncode:
                raise SyncError("无法初始化临时忽略规则检查")
            opts = ["--git-dir=" + tmp, "--work-tree=" + str(root)]
        result = git(*opts, "check-ignore", "--no-index", "-z", "--stdin",
                     data=b"".join(n.encode("utf-8") + b"\0" for n in names))
        if result.returncode not in (0, 1):
            raise SyncError("无法验证 Git 忽略规则，未发送文件")
        return set(result.stdout.decode("utf-8").split("\0"))


def collect(root):
    if (not root.is_dir() or root == root.parent or root == Path.home().resolve()
            or root.name.casefold() in {".ssh", ".aws", ".gnupg", ".config", ".codex", ".git"}):
        raise SyncError("请进入具体项目目录，不接受主目录或磁盘根目录")
    rules = root / ".agentcastignore"
    patterns = []
    if os.path.lexists(rules):
        raw = read_regular(rules, root)
        if raw is None:
            raise SyncError("无法安全读取 .agentcastignore")
        patterns = [line.strip().strip("/").casefold() for line in raw.decode("utf-8-sig").splitlines()
                    if line.strip() and not line.strip().startswith("#")]
    paths = []
    skipped = 0

    def walk(folder):
        nonlocal skipped
        for path in folder.iterdir():
            rel = path.relative_to(root).as_posix()
            if not safe_name(path.name) or any(
                    fnmatch.fnmatchcase(s, pat) for pat in patterns for s in (rel.casefold(), path.name.casefold())):
                skipped += 1
                continue
            info = path.lstat()
            if not ordinary(info):
                skipped += 1
            elif stat.S_ISDIR(info.st_mode) and not os.path.lexists(path / ".git"):
                walk(path)
            elif stat.S_ISREG(info.st_mode) and source_name(path.name):
                paths.append(rel)
            else:
                skipped += 1

    walk(root)
    ignored = git_ignored(root, paths) if paths else set()
    manifest, blobs = {}, {}
    total = 0
    for rel in sorted(paths):
        data = None if rel in ignored else read_regular(root / rel, root)
        if data is None or not safe_text(data):
            skipped += 1
            continue
        total += len(data)
        digest = sha(data)
        manifest[rel] = digest
        blobs[digest] = data
        if total > MAX_TOTAL or len(manifest) > MAX_FILES:
            raise SyncError("快照超出 2000 个文件或 12 MiB，请缩小目录或添加 .agentcastignore")
    validate(manifest)
    return manifest, blobs, skipped


def validate(manifest):
    if not isinstance(manifest, dict) or not 1 <= len(manifest) <= MAX_FILES:
        raise SyncError("快照为空或文件过多，请检查过滤规则")
    if len(json.dumps(manifest)) > 480 * 1024:
        raise SyncError("快照清单过大，请缩小范围")
    for rel, digest in manifest.items():
        parts = rel.split("/")
        if (not all(map(safe_name, parts)) or not source_name(parts[-1]) or len(parts) > 64
                or len(rel.encode()) > 2048 or not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
            raise SyncError("快照包含不支持的文件名或无效哈希")


def upload(manifest, blobs, send):
    digest = fingerprint(manifest)
    check = {"action": "sync-check", "files": manifest}
    reply = send(check)
    missing = reply.get("missing")
    if not isinstance(missing, list) or not all(isinstance(h, str) and h in blobs for h in missing):
        raise SyncError("远端缺失文件列表无效")
    missing = sorted(set(missing))
    batch, size = {}, 0

    def flush():
        if send({"action": "sync-put", "blobs": batch}).get("stored") != len(batch):
            raise SyncError("远端未确认写入，请重试")

    for key in missing:
        value = base64.b64encode(blobs[key]).decode("ascii")
        if size + len(value) + 80 > 480 * 1024:
            flush()
            batch, size = {}, 0
        batch[key] = value
        size += len(value) + 80
    if batch:
        flush()
        reply = send(check)
    if reply.get("snapshot") != digest or reply.get("missing") != []:
        raise SyncError("远端快照未通过校验，未派发任务")
    return PREFIX + digest, len(missing), sum(len(blobs[k]) for k in missing)


def cache_root(config_file):
    parent = Path(config_file).resolve().parent
    if not (parent / "ssh-sync.enabled").is_file():
        raise SyncError("远端未启用本机项目快照")
    cache = parent / "ssh-snapshots"
    cache.mkdir(mode=0o700, exist_ok=True)
    if cache.is_symlink() or cache.resolve() != cache:
        raise SyncError("无效的远端缓存目录")
    return cache


def store(cache, name, data):
    target = cache / name
    fd, name = tempfile.mkstemp(dir=cache)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def receive(cache, action, request):
    # Called under the server state lock. No client-supplied filesystem paths.
    usage = 0
    count = 0
    cutoff = time.time() - 86400
    for entry in cache.iterdir():
        info = entry.lstat()
        if not re.fullmatch(r"[0-9a-f]{64}\.(blob|json)", entry.name) or not stat.S_ISREG(info.st_mode):
            continue
        if info.st_mtime < cutoff:
            entry.unlink()
        else:
            usage += info.st_size
            count += 1

    def reserve(data):
        nonlocal usage, count
        usage += len(data)
        count += 1
        if usage > MAX_CACHE or count > 20000:
            raise SyncError("远端快照缓存已满，请稍后重试")

    if action == "sync-put" and set(request) == {"blobs"}:
        blobs = request["blobs"]
        if not isinstance(blobs, dict) or not 1 <= len(blobs) <= MAX_FILES:
            raise SyncError("文件批次无效")
        for key, text in blobs.items():
            if not DIGEST.fullmatch(key) or not isinstance(text, str):
                raise SyncError("文件哈希无效")
            data = base64.b64decode(text, validate=True)
            if sha(data) != key or not safe_text(data):
                raise SyncError("文件内容或哈希无效")
            reserve(data)
            store(cache, key + ".blob", data)
        return {"stored": len(blobs)}
    if action != "sync-check" or set(request) != {"files"}:
        raise SyncError("快照请求无效")
    manifest = request["files"]
    validate(manifest)
    missing = []
    total = 0
    for key in manifest.values():
        blob = cache / (key + ".blob")
        if not blob.is_file() or blob.is_symlink() or blob.stat().st_size > MAX_FILE or sha(blob.read_bytes()) != key:
            missing.append(key)
            continue
        total += blob.stat().st_size
        if total > MAX_TOTAL:
            raise SyncError("快照过大")
        os.utime(blob, None)
    if missing:
        return {"missing": sorted(set(missing))}
    digest = fingerprint(manifest)
    body = json.dumps(manifest).encode()
    reserve(body)
    store(cache, digest + ".json", body)
    return {"snapshot": digest, "missing": []}


def lookup(cache, project):
    digest = project[len(PREFIX):]
    if not DIGEST.fullmatch(digest):
        raise SyncError("无效的快照编号")
    path = cache / (digest + ".json")
    if not path.is_file() or path.is_symlink() or path.stat().st_mtime < time.time() - 86400:
        raise SyncError("远端快照已过期或不存在，请重新同步")
    return digest


def checkout(cache, digest, folder):
    manifest = json.loads((cache / (digest + ".json")).read_bytes())
    validate(manifest)
    if fingerprint(manifest) != digest:
        raise SyncError("远端快照清单校验失败")
    total = 0
    for rel, key in manifest.items():
        data = read_regular(cache / (key + ".blob"), cache)
        if data is None or sha(data) != key or not safe_text(data):
            raise SyncError("远端快照文件校验失败")
        total += len(data)
        if total > MAX_TOTAL:
            raise SyncError("快照过大")
        dest = Path(folder) / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as out:
            out.write(data)
