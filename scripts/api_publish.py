#!/usr/bin/env python3
"""用 GitHub REST API 发布 FnDepot（本机 github.com:443 不通，`git push` / gh CLI 都不可用）。

三个子命令，顺序执行即可完成一次发版：

    # 1) 提交代码改动（新文件、改过的 build.sh/cmd/、app.json 等）
    python3 scripts/api_publish.py commit -m "fix(t3code): ..." apps/t3code/app.json apps/t3code/src/cmd/patch-csp.py ...

    # 2) 建 Release 并上传 fpk（tag = <app>-v<version>，资产名取 dist/<arch>.json 里的 file）
    python3 scripts/api_publish.py release --app t3code

    # 3) 重建并提交索引（fnpack.json 由 build_index.py 生成，会合并历史版本）
    python3 scripts/api_publish.py index -m "chore(index): ..."

注意：
- 细粒度令牌的 Repository access 必须包含 zcc050/FnDepot，仓库权限 Contents: Read and write
  同时覆盖代码提交和 Release/资产发布；仓库公开可读或账号 admin 不代表令牌已获写权限。
- release 子命令幂等：release 存在就复用；同名资产只有状态、大小、SHA256 全部一致才跳过。
  先传资产、最后才更新索引，这样索引里不会出现下载 404 的版本。
- 上传走 uploads.github.com，单文件上限 2GB。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER, REPO = "zcc050", "FnDepot"
BRANCH = "main"
API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"


def token() -> str:
    for k in ("GH_TOKEN", "GITHUB_TOKEN", "DSH_SECRET_GITHUB_TOKEN_WRITE"):
        v = os.environ.get(k)
        if v:
            return v.strip()
    from pathlib import Path
    for p in (Path.home() / ".config/fndepot/token", Path(ROOT).parent / ".gh-token"):
        if p.is_file() and p.stat().st_mode & 0o077 == 0:
            v = p.read_text().strip()
            if v:
                return v
    raise SystemExit("缺少令牌：设置 GH_TOKEN 或配置 0600 的 ~/.config/fndepot/token")


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def call(method: str, url: str, payload=None, raw=None, ctype="application/json", size=None):
    """size 必须显式给出原始字节长度：raw 是文件对象时 urllib 不会自行设置 Content-Length，
    uploads.github.com 会直接 400 Bad Content-Length。"""
    data = raw if raw is not None else (None if payload is None else json.dumps(payload).encode())
    headers = {
        "Authorization": "Bearer " + token(),
        "Accept": "application/vnd.github+json",
        "Content-Type": ctype,
        "User-Agent": "fndepot-api-publish/1.0",
    }
    if size is not None:
        headers["Content-Length"] = str(size)
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=1800) as resp:
            if resp.status == 204:
                return None
            return json.load(resp)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        raise ApiError(e.code, f"HTTP {e.code} {method} {url}\n{body[:800]}") from e


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_asset(asset: dict, filename: str, size: int, sha: str) -> None:
    if (asset.get("name") != filename or asset.get("state") != "uploaded"
            or asset.get("size") != size or asset.get("digest") != f"sha256:{sha}"):
        raise SystemExit(f"资产 {filename} 的状态/大小/SHA256 校验失败，拒绝覆盖已发布文件或更新索引")


def head_commit(repo: str) -> tuple[str, str]:
    ref = call("GET", f"{API}/repos/{repo}/git/ref/heads/{BRANCH}")
    sha = ref["object"]["sha"]
    commit = call("GET", f"{API}/repos/{repo}/git/commits/{sha}")
    return sha, commit["tree"]["sha"]


def cmd_commit(args) -> int:
    repo = f"{OWNER}/{REPO}"
    head, base_tree = head_commit(repo)
    tree = []
    for rel in args.files:
        rel = rel.rstrip("/")
        if os.path.isfile(rel):
            raw = open(rel, "rb").read()
            blob = call("POST", f"{API}/repos/{repo}/git/blobs",
                        {"content": base64.b64encode(raw).decode(), "encoding": "base64"})
            mode = "100755" if os.access(rel, os.X_OK) else "100644"
            tree.append({"path": rel.replace(os.sep, "/"), "mode": mode,
                         "type": "blob", "sha": blob["sha"]})
            print(f"  blob {rel} ({len(raw)} B {mode})")
        else:
            # 文件不存在 -> 从仓库删除
            tree.append({"path": rel.replace(os.sep, "/"), "mode": "100644",
                         "type": "blob", "sha": None})
            print(f"  delete {rel}")
    if not tree:
        print("没有文件，跳过")
        return 0
    new_tree = call("POST", f"{API}/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": tree})
    commit = call("POST", f"{API}/repos/{repo}/git/commits",
                  {"message": args.message, "tree": new_tree["sha"], "parents": [head]})
    call("PATCH", f"{API}/repos/{repo}/git/refs/heads/{BRANCH}",
         {"sha": commit["sha"], "force": False})
    print(f"committed {commit['sha'][:10]}  https://github.com/{repo}/commit/{commit['sha']}")
    return 0


def cmd_release(args) -> int:
    repo = f"{OWNER}/{REPO}"
    arch = args.arch
    meta_path = os.path.join(ROOT, "apps", args.app, "dist", f"{arch}.json")
    if not os.path.isfile(meta_path):
        raise SystemExit(f"找不到 {meta_path}，先跑 bash apps/{args.app}/build.sh")
    meta = json.load(open(meta_path, encoding="utf-8"))
    ver = meta["version"]
    if args.version and args.version != ver:
        raise SystemExit(f"dist/{arch}.json 里是 {ver}，与 --version {args.version} 不一致")
    fpk = os.path.join(ROOT, "apps", args.app, "dist", meta["file"])
    if not os.path.isfile(fpk):
        raise SystemExit(f"找不到产物 {fpk}")
    tag = f"{args.app}-v{ver}"
    title = f"{args.app} {ver}"
    body = meta.get("changelog", "")
    size = os.path.getsize(fpk)
    want_sha = sha256_file(fpk)
    if size != meta.get("size") or want_sha != meta.get("sha256"):
        raise SystemExit("本地产物与 dist 元数据的大小/SHA256 不符，拒绝发布")
    if args.dry_run:
        print(f"[dry-run] release {tag}, asset {meta['file']} ({os.path.getsize(fpk)} B)")
        return 0

    rel = None
    try:
        rel = call("GET", f"{API}/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}")
        print(f"release {tag} 已存在 id={rel['id']}")
    except ApiError as exc:
        if exc.status != 404:
            raise
        rel = call("POST", f"{API}/repos/{repo}/releases",
                   {"tag_name": tag, "name": title, "body": body,
                    "draft": False, "prerelease": bool(getattr(args, "prerelease", False)),
                    "make_latest": "false" if getattr(args, "prerelease", False) else "legacy"})
        print(f"release {tag} 创建 id={rel['id']}")

    rel = call("GET", f"{API}/repos/{repo}/releases/{rel['id']}")
    fn = meta["file"]
    asset = next((a for a in rel.get("assets", []) if a["name"] == fn), None)
    if asset and asset.get("state") == "uploaded":
        verify_asset(asset, fn, size, want_sha)
        print(f"  资产 {fn} 已存在且大小/SHA256 一致，跳过")
    else:
        if asset:
            if asset.get("state") != "starter":
                raise SystemExit(f"资产状态异常 {asset.get('state')}，拒绝覆盖")
            print(f"  删除上次失败遗留的未完成资产 {fn} (id={asset['id']})")
            call("DELETE", f"{API}/repos/{repo}/releases/assets/{asset['id']}")
        print(f"  上传 {fn} ({size/1e6:.1f} MB) …")
        with open(fpk, "rb") as f:
            a = call("POST", f"{UPLOADS}/repos/{repo}/releases/{rel['id']}/assets"
                             f"?name={urllib.parse.quote(fn)}",
                     raw=f, ctype="application/octet-stream", size=size)
        print(f"  -> {a['name']} {a['size']} B state={a['state']} digest={a.get('digest')}")
        verify_asset(a, fn, size, want_sha)
    print(f"https://github.com/{repo}/releases/tag/{tag}")

    # 校验下载地址可达（HEAD）。本机 github.com:443 不通，失败只告警；
    # 真正的可信校验是上面 assets 的 state=uploaded + size + digest。
    url = f"https://github.com/{repo}/releases/download/{tag}/{urllib.parse.quote(fn)}"
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print(f"  下载校验 HEAD {r.status} {url}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise SystemExit(f"公开下载链接返回 404，拒绝继续：{url}") from exc
        print(f"  WARN HEAD HTTP {exc.code}，仅以已验证的 API 资产为准：{url}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"  WARN 下载直连未验证（{type(exc).__name__}: {exc}）{url}")
    return 0


def check_published_dist() -> None:
    """索引提交的硬闸门：本次所有本地产物必须已发布且 GitHub SHA256 一致。"""
    repo = f"{OWNER}/{REPO}"
    for app in sorted(os.listdir(os.path.join(ROOT, "apps"))):
        for arch in ("x86", "arm"):
            meta_path = os.path.join(ROOT, "apps", app, "dist", f"{arch}.json")
            if not os.path.isfile(meta_path):
                continue
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            fpk = os.path.join(ROOT, "apps", app, "dist", meta["file"])
            size, sha = os.path.getsize(fpk), sha256_file(fpk)
            if size != meta.get("size") or sha != meta.get("sha256"):
                raise SystemExit(f"{app}: 本地产物与元数据不符，索引不提交")
            tag = urllib.parse.quote(f"{app}-v{meta['version']}", safe="")
            rel = call("GET", f"{API}/repos/{repo}/releases/tags/{tag}")
            if rel.get("draft") or rel.get("prerelease"):
                raise SystemExit(f"{app}: Release 尚未正式发布，索引不提交")
            asset = next((a for a in rel.get("assets", []) if a["name"] == meta["file"]), {})
            verify_asset(asset, meta["file"], size, sha)
            print(f"  verified {app} {meta['version']} {arch}: SHA256 一致")


def cmd_index(args) -> int:
    if not args.no_commit:
        check_published_dist()
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_index.py")],
                       cwd=ROOT)
    if r.returncode != 0:
        raise SystemExit("build_index.py 失败")
    v = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "validate_source.py")],
                       cwd=ROOT)
    if v.returncode != 0:
        raise SystemExit("validate_source.py 失败，索引不提交")
    if args.no_commit:
        print("索引已更新（未提交）")
        return 0
    args.files = ["fnpack.json"]
    args.message = args.message or "chore(index): 重建 fnpack.json"
    return cmd_commit(args)


def main(argv) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("commit", help="提交文件到 main（不存在的文件视为删除）")
    p.add_argument("-m", "--message", required=True)
    p.add_argument("files", nargs="+")
    p.set_defaults(func=cmd_commit)

    p = sub.add_parser("release", help="建 Release 并上传 fpk")
    p.add_argument("--app", required=True)
    p.add_argument("--version")
    p.add_argument("--arch", default="x86", choices=("x86", "arm"))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--prerelease", action="store_true", help="候选包；不进入正式源索引")
    p.set_defaults(func=cmd_release)

    p = sub.add_parser("index", help="重建并提交 fnpack.json")
    p.add_argument("-m", "--message")
    p.add_argument("--no-commit", action="store_true")
    p.set_defaults(func=cmd_index)

    args = ap.parse_args(argv[1:])
    return args.func(args)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except (ApiError, urllib.error.URLError) as exc:
        raise SystemExit(str(exc)) from exc
