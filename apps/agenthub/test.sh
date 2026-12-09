#!/bin/bash
# Isolated package/lifecycle regression; never install into /var/apps or real data.
set -euo pipefail
FPK="${1:?usage: test.sh /absolute/path/to/agenthub-<version>-x86.fpk}"
python3 -I - "$FPK" <<'PY'
import hashlib, http.cookiejar, json, os, pathlib, socket, subprocess, sys, tarfile, tempfile, urllib.error, urllib.request

fpk = pathlib.Path(sys.argv[1]).resolve()

def safe_extract(tf, path):
    try:
        tf.extractall(path, filter='data')
    except TypeError:  # Python < 3.11.4 has no extraction filters
        tf.extractall(path)

def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]

with tempfile.TemporaryDirectory(prefix='agenthub-fpk-test.') as tmp:
    w = pathlib.Path(tmp)
    with tarfile.open(fpk) as t:
        safe_extract(t, w)
    dest = w / 'dest'
    dest.mkdir()
    with tarfile.open(w / 'app.tgz') as t:
        safe_extract(t, dest)
    manifest = dict(line.split('=', 1) for line in (w / 'manifest').read_text().splitlines() if '=' in line)
    manifest = {k.strip(): v.strip() for k, v in manifest.items()}
    assert manifest['appname'] == 'agenthub'
    assert manifest['platform'] == 'x86'
    assert manifest['service_port'] == '4700'
    assert manifest['source'] == 'thirdparty'
    assert manifest['desktop_applaunchname'] == 'agenthub.Application'
    assert manifest['checksum'] == hashlib.md5((w / 'app.tgz').read_bytes()).hexdigest()
    assert json.loads((w / 'config/privilege').read_text())['defaults']['run-as'] == 'package'
    assert not (dest / 'server/agenthub/data').exists(), 'live data accidentally bundled'
    assert not list(dest.rglob('auth.key')), 'token accidentally bundled'
    assert not list(dest.rglob('.git')), 'git directory accidentally bundled'
    for p in (w / 'cmd').iterdir():
        subprocess.run(['bash', '-n', str(p)], check=True)
        assert p.stat().st_mode & 0o111
    node = dest / 'server/bin/node'
    npm = dest / 'server/bin/npm'
    env = {**os.environ, 'TRIM_APPDEST': str(dest), 'TRIM_PKGVAR': str(w / 'var'),
           'TRIM_PKGHOME': str(w / 'home'), 'TRIM_TEMP_LOGFILE': str(w / 'install.log'),
           'launcher_port': str(free_port()), 'PATH': str(node.parent) + ':' + os.environ['PATH']}
    def run(script, *args, expected=0, overrides=None):
        result = subprocess.run(['bash', str(w / 'cmd' / script), *args], env={**env, **(overrides or {})},
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == expected, f'{script} {args}: rc={result.returncode}: {result.stderr}'
        return result
    def entry():
        return json.loads((dest / 'ui/config').read_text())['.url']['agenthub.Application']
    def request(path, opener=None, port=None):
        url = 'http://127.0.0.1:' + str(port or env['launcher_port']) + path
        try:
            with (opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))).open(url, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    try:
        # Probe the package PATH without inheriting developer-only tool paths.
        common_env = subprocess.run(['/bin/bash', '-c', 'source "$1"; printf "%s" "$PATH"', 'test', str(w / 'cmd/common')],
                                    env={**env, 'PATH': '/usr/local/bin:/usr/bin:/bin'}, capture_output=True, text=True, check=True)
        git_env = {**env, 'PATH': common_env.stdout}
        checker = dest / 'check-git.mjs'
        git_probe = subprocess.run([str(node), str(checker)], env=git_env, capture_output=True, text=True)
        print('package PATH Git probe:', git_probe.stdout.strip() or git_probe.stderr.strip())
        if (dest / 'server/agenthub/server/worktrees.mjs').exists():
            assert git_probe.returncode == 0, 'worktree package requires host Git; not verified on this host'
        empty_path = w / 'no-git'
        empty_path.mkdir()
        missing_git = subprocess.run([str(node), str(checker)], env={**env, 'PATH': str(empty_path)}, capture_output=True, text=True)
        assert missing_git.returncode == 1 and 'GIT_UNAVAILABLE' in missing_git.stderr
        assert '本 FPK 只内置 Node/npm，不含 Git' in missing_git.stderr
        # Exercise startup refusal, including on the 0.7 fixture without worktrees.
        worktrees = dest / 'server/agenthub/server/worktrees.mjs'
        had_worktrees = worktrees.exists()
        if not had_worktrees:
            worktrees.touch()
        fake_git = node.parent / 'git'
        fake_git.write_text('#!/bin/sh\nexit 127\n')
        fake_git.chmod(0o755)
        try:
            # Missing Git must not block sessions/agents; only worktree/diff degrade.
            run('main', 'start')
            run('main', 'status')
            log = (w / 'var/logs/agenthub.log').read_text()
            assert 'WARN: system Git unavailable' in log, 'missing Git must be logged as a warning'
            run('main', 'stop')
        finally:
            fake_git.unlink()
            if not had_worktrees:
                worktrees.unlink()
        run('main', 'start', expected=1, overrides={'launcher_port': '65536'})
        run('main', 'status', expected=3)
        with socket.socket() as busy:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            run('main', 'start', expected=1, overrides={'launcher_port': str(busy.getsockname()[1])})
        run('install_init')
        run('install_callback')
        run('main', 'start')
        run('main', 'status')
        health = json.loads(request('/api/health')[1])
        assert health['ok'] and health['version'] == json.loads((dest / 'server/agenthub/package.json').read_text())['version']
        key = w / 'var/data/auth.key'
        token = key.read_text().strip()
        assert len(token) >= 32 and key.stat().st_mode & 0o777 == 0o600
        assert (dest / 'ui/config').stat().st_mode & 0o777 == 0o600
        assert entry()['url'] == '/?token=' + token
        assert request('/api/tasks')[0] == 401
        jar = http.cookiejar.CookieJar()
        browser = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
        assert request(entry()['url'], browser)[0] == 200
        assert request('/api/tasks', browser)[0] == 200
        cookie = next(c for c in jar if c.name == 'agenthub_token')
        assert cookie.has_nonstandard_attr('HttpOnly')
        assert cookie.has_nonstandard_attr('SameSite')
        log = (w / 'var/logs/agenthub.log').read_text()
        assert token not in log, 'plaintext token leaked to log'
        assert 'data/auth.key' in log
        assert 'http://0.0.0.0:' + env['launcher_port'] in log
        subprocess.run([str(npm), '--version'], env=env, check=True, capture_output=True)
        subprocess.run([str(node), '--input-type=module', '-e', 'import {DatabaseSync} from "node:sqlite";new DatabaseSync(":memory:").close()'], env=env, check=True)
        marker = w / 'var/data/upgrade-preserved.txt'
        marker.write_text('preserve me')
        run('upgrade_init')
        run('main', 'status', expected=3)
        assert entry()['url'] == '/'
        run('upgrade_callback')
        run('main', 'start', overrides={'launcher_port': ''})
        assert key.read_text().strip() == token
        assert marker.read_text() == 'preserve me'
        assert request('/api/tasks', browser)[0] == 200
        old_port = env['launcher_port']
        env['launcher_port'] = str(free_port())
        run('config_init')
        run('config_callback')
        assert entry()['port'] == env['launcher_port']
        assert json.loads(request('/api/health')[1])['ok']
        with socket.socket() as s:
            assert s.connect_ex(('127.0.0.1', int(old_port))) != 0
        run('uninstall_init')
        run('uninstall_callback')
        run('main', 'status', expected=3)
        assert key.read_text().strip() == token and marker.exists()
        assert entry()['url'] == '/'
        assert token not in (w / 'var/logs/agenthub.log').read_text()
        with socket.socket() as s:
            assert s.connect_ex(('127.0.0.1', int(env['launcher_port']))) != 0
        print('PASS manifest + bash -n + sqlite/npm + login cookie + secret-safe logs + port config + upgrade/uninstall data preservation')
    finally:
        run('main', 'stop')
PY
