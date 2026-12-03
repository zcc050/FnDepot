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
- 令牌必须是**细粒度令牌且对 zcc050/FnDepot 勾了 Contents: Read and write + Releases: Read and write**
  （只有 Contents 能提交代码但不能发 Release，只有读权限则两者皆 403）。
- release 子命令幂等：release 存在就复用，同名资产已存在则跳过；先传资产、最后才更新索引，
  这样索引里不会出现下载 404 的版本。
- 上传走 uploads.github.com，单文件上限 2GB。
"""
from __future__ import annotations

import argparse
import base64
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
    raise SystemExit("缺少令牌：设置 GH_TOKEN / GITHUB_TOKEN / DSH_SECRET_GITHUB_TOKEN_WRITE")


def call(method: str, url: str, payload=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (None if payload is None else json.dumps(payload).encode())
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + token(),
        "Accept": "application/vnd.github+json",
        "Content-Type": ctype,
        "User-Agent": "fndepot-api-publish/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=1800) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        raise SystemExit(f"HTTP {e.code} {method} {url}\n{body[:800]}")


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
    if args.dry_run:
        print(f"[dry-run] release {tag}, asset {meta['file']} ({os.path.getsize(fpk)} B)")
        return 0

    rel = None
    try:
        rel = call("GET", f"{API}/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}")
        print(f"release {tag} 已存在 id={rel['id']}")
    except SystemExit:
        rel = call("POST", f"{API}/repos/{repo}/releases",
                   {"tag_name": tag, "name": title, "body": body,
                    "draft": False, "prerelease": False})
        print(f"release {tag} 创建 id={rel['id']}")

    have = {a["name"] for a in rel.get("assets", [])}
    fn = meta["file"]
    if fn in have:
        print(f"  资产 {fn} 已存在，跳过")
    else:
        size = os.path.getsize(fpk)
        print(f"  上传 {fn} ({size/1e6:.1f} MB) …")
        with open(fpk, "rb") as f:
            a = call("POST", f"{UPLOADS}/repos/{repo}/releases/{rel['id']}/assets"
                             f"?name={urllib.parse.quote(fn)}", raw=f, ctype="application/octet-stream")
        print(f"  -> {a['name']} {a['size']} B state={a['state']}")
    print(f"https://github.com/{repo}/releases/tag/{tag}")

    # 校验下载地址可达（HEAD）
    url = f"https://github.com/{repo}/releases/download/{tag}/{urllib.parse.quote(fn)}"
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            print(f"  下载校验 HEAD {r.status} {url}")
    except urllib.error.HTTPError as e:
        print(f"  WARN 下载校验失败 {e.code} {url}")
    return 0


def cmd_index(args) -> int:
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
    p.set_defaults(func=cmd_release)

    p = sub.add_parser("index", help="重建并提交 fnpack.json")
    p.add_argument("-m", "--message")
    p.add_argument("--no-commit", action="store_true")
    p.set_defaults(func=cmd_index)

    args = ap.parse_args(argv[1:])
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
