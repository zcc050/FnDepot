import { spawnSync } from 'node:child_process';

const git = spawnSync('git', ['--version'], { encoding: 'utf8', timeout: 5000 });
if (git.error || git.status !== 0) {
  console.error('GIT_UNAVAILABLE: AgentHub worktree 需要 PATH 中可运行的系统 Git；本 FPK 只内置 Node/npm，不含 Git。请管理员安装 Git 并确保应用用户 PATH 可访问后重试。');
  process.exit(1);
}
console.log(git.stdout.trim());
