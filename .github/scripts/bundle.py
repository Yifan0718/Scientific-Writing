"""Package pinned public Git trees. The other repository is read only as data."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from zipfile import ZipFile, ZipInfo, ZIP_STORED

REPOS = ("Yifan0718/Scientific-Writing", "Yifan0718/Scientific-Plotting")
TAG = "bundle"
NAME = "Research-Toolkit.zip"
ROOT = "Research-Toolkit"
GH = ["gh", "api", "--hostname", "github.com"]


def command(*args, data=None):
    env = os.environ.copy()
    if args[0] == "git":
        env.update(GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1")
        for key in ("GH_TOKEN", "GITHUB_TOKEN"):
            env.pop(key, None)
    return subprocess.check_output(list(map(str, args)), input=data, env=env,
                                   stderr=subprocess.PIPE).decode("utf-8").strip()


def heads():
    refs = []
    for repo in REPOS:
        try:
            result = command("git", "-c", "credential.helper=", "ls-remote",
                             "https://github.com/" + repo + ".git", "refs/heads/main")
        except subprocess.CalledProcessError as error:
            if b"not found" in error.stderr.lower() or b"terminal prompts disabled" in error.stderr:
                result = ""
            else:
                raise
        if not result:
            if os.environ.get("GITHUB_ACTIONS") == "true":
                print(repo + " has no public main branch yet. Waiting for the next run.")
                raise SystemExit(0)
            raise RuntimeError("No public main branch found for " + repo)
        sha, ref = result.split()
        if not re.fullmatch("[a-f0-9]{40}", sha) or ref != "refs/heads/main":
            raise ValueError("Unexpected remote reference")
        refs.append(sha)
    return refs


def description(refs, *, local=False):
    rows = [f"- [{repo.split('/')[1]}](https://github.com/{repo}/tree/{sha}) · {sha}"
            for repo, sha in zip(REPOS, refs)]
    writing, plotting = (f"{repo.split('/')[1]}/README.md" if local
                          else f"https://github.com/{repo}" for repo in REPOS)
    return ("# 科研论文写作与绘图\n\n"
            "两个模块可独立接入自动化科研 Agent 工作流，也可以配合使用。\n\n"
            f"- [Scientific-Writing]({writing}) 将研究材料组织成论文，向绘图 Agent 交付图表清单和证据。\n"
            f"- [Scientific-Plotting]({plotting}) 根据论文与数据制作可编辑图件，向写作 Agent 返回成图、图注和正文引用。\n\n"
            "## 本包对应的两个版本\n\n" + "\n".join(rows) +
            "\n\n除另有标注外，原创内容采用 MITNC-1.0（No Claude）许可。除 Anthropic 及第 2 条列明的其他排除方外，用户可按协议使用、修改和分发原创内容，包括用于商业目的。再分发时须保留版权及许可声明，并延续第 2 条的限制。"
            "第三方内容适用其上游条款，"
            "具体范围见各项目的许可和来源说明。\n")


def entry(name, mode=0o644):
    item = ZipInfo(ROOT + "/" + name, (1980, 1, 1, 0, 0, 0))
    item.create_system = 3
    item.compress_type = ZIP_STORED
    item.external_attr = (0o100000 | mode) << 16
    return item


def pack(folders, refs, output):
    """Normalize order, modes and timestamps without interpreting archived code."""
    count = 1
    with tempfile.TemporaryDirectory() as tmp, ZipFile(output, "x") as bundle:
        bundle.writestr(entry("README.md"), description(refs, local=True).encode("utf-8"))
        for repo, folder, sha in zip(REPOS, folders, refs):
            prefix = repo.split("/")[1] + "/"
            archive = Path(tmp) / "source.tar"
            command("git", "-C", folder, "-c", "tar.umask=0002", "archive",
                    "--format=tar", "--output=" + str(archive.resolve()), sha)
            with tarfile.open(archive, "r:") as source:
                for member in sorted(source.getmembers(), key=lambda obj: obj.name):
                    if member.isdir():
                        continue
                    name = member.name
                    if (not member.isfile() or "\\" in name or ":" in name or
                            set(name.split("/")) & {"", ".", "..", ".git"}):
                        raise ValueError("Unexpected archive member " + name)
                    info = entry(prefix + name, 0o755 if member.mode & 0o111 else 0o644)
                    with source.extractfile(member) as src, bundle.open(info, "w") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    count += 1
            archive.unlink()
    with ZipFile(output) as bundle:
        names = set(bundle.namelist())
        if (len(names) != count or bundle.testzip() or
                any(ROOT + "/" + r.split("/")[1] + "/README.md" not in names for r in REPOS)):
            raise ValueError("ZIP content verification failed")
    digest = hashlib.sha256()
    with output.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    print(NAME, count, "files, SHA-256", digest.hexdigest(), flush=True)
    return "sha256:" + digest.hexdigest()


def api(repo, path, method="GET", **values):
    args = [*GH, "--method", method, "repos/" + repo + "/releases" + path]
    body = None
    if values:
        args += ["--input", "-"]
        body = json.dumps(values).encode()
    response = command(*args, data=body)
    return json.loads(response) if response else None


def release(repo):
    try:
        return api(repo, "/tags/" + TAG)
    except subprocess.CalledProcessError as error:
        if b"HTTP 404" in error.stderr:
            return None
        raise


def lookup(record, name=NAME):
    return next((a for a in (record or {}).get("assets", []) if a["name"] == name), None)


def matches(record, refs):
    item = lookup(record)
    return (item and item["state"] == "uploaded" and item.get("digest")
            and item["label"] == " + ".join(refs)
            and all(ref in (record.get("body") or "") for ref in refs))


def upload(repo, refs, output, digest):
    current = release(repo)
    if matches(current, refs):
        return
    if not current:
        current = api(repo, "", "POST", tag_name=TAG, name="Research Toolkit",
                      target_commitish=refs[REPOS.index(repo)], make_latest="false",
                      body=description(refs))
    old = lookup(current)
    stamp = uuid.uuid4().hex
    path = output.with_name(f"Research-Toolkit-{stamp}.zip")
    output.rename(path)
    try:
        command("gh", "release", "upload", TAG, path, "--repo", repo)
    finally:
        path.rename(output)
    latest = release(repo)
    new = lookup(latest, path.name)
    if not new:
        raise RuntimeError("Uploaded candidate not found")
    dest = "/assets/" + str(new["id"])
    if (new["state"] != "uploaded" or new["size"] != output.stat().st_size
            or new.get("digest") != digest):
        api(repo, dest, "DELETE")
        raise RuntimeError("Uploaded candidate failed SHA-256 or size validation")
    if refs != heads() or (lookup(latest) or {}).get("id") != (old or {}).get("id"):
        api(repo, dest, "DELETE")
        raise RuntimeError("Source or release changed. The next run will refresh it.")
    if old:
        previous = "/assets/" + str(old["id"])
        api(repo, previous, "PATCH", name=f"backup-{stamp}.zip")
    try:
        api(repo, dest, "PATCH", name=NAME, label=" + ".join(refs))
        if (lookup(release(repo)) or {}).get("digest") != digest:
            raise RuntimeError("Published asset digest mismatch")
    except Exception:
        if old and not lookup(release(repo)):
            api(repo, previous, "PATCH", name=NAME, label=old.get("label") or "")
        raise
    api(repo, "/" + str(current["id"]), "PATCH", body=description(refs))
    if old:
        api(repo, previous, "DELETE")
    print("https://github.com/" + repo + "/releases/download/" + TAG + "/" + NAME)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    local = subs.add_parser("pack")
    local.add_argument("writing", type=Path)
    local.add_argument("plotting", type=Path)
    local.add_argument("output", type=Path)
    remote = subs.add_parser("publish")
    remote.add_argument("repo", choices=(*REPOS, "both"))
    remote.add_argument("--writing", type=Path)
    remote.add_argument("--plotting", type=Path)
    args = parser.parse_args()
    folders = [args.writing, args.plotting]
    if args.command == "pack":
        refs = [command("git", "-C", path, "rev-parse", "HEAD") for path in folders]
        pack(folders, refs, args.output)
        return
    if os.environ.get("GITHUB_ACTIONS") == "true" and args.repo != os.environ.get("GITHUB_REPOSITORY"):
        raise ValueError("Each workflow publishes only to its own repository")
    refs = heads()
    repos = REPOS if args.repo == "both" else [args.repo]
    pending = [repo for repo in repos if not matches(release(repo), refs)]
    if not pending:
        print("Bundle already current:", *refs)
        return
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for i, repo in enumerate(REPOS):
            if not folders[i]:
                folders[i] = root / str(i)
                command("git", "init", "--quiet", folders[i])
                command("git", "-C", folders[i], "-c", "credential.helper=", "fetch",
                        "--quiet", "--depth=1", "--no-tags",
                        "https://github.com/" + repo + ".git", "refs/heads/main")
                if command("git", "-C", folders[i], "rev-parse", "FETCH_HEAD") != refs[i]:
                    raise RuntimeError("The source changed during fetch. Retry the run.")
        output = root / NAME
        digest = pack(folders, refs, output)
        if heads() != refs:
            raise RuntimeError("The source changed while packaging. Retry the run.")
        for repo in pending:
            upload(repo, refs, output, digest)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.stderr.decode("utf-8", errors="replace")[-1200:]) from None
