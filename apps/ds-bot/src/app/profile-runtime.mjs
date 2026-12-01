// Package-managed plugin refresh. Never replace the user's profile or overlay.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
const [serverArg, profileArg] = process.argv.slice(2);
if (!serverArg || !profileArg) throw new Error('usage: profile-runtime.mjs <server> <profile>');
const server = path.resolve(serverArg), profile = path.resolve(profileArg);
const require = createRequire(path.join(server, 'package.json'));
const yaml = require('js-yaml');
const template = path.join(server, 'dsh-template/profiles/web');
const managed = path.join(template, 'node_modules/ds-bot');
const tgz = path.join(server, 'ds-bot/ds-bot.tgz');
const read = p => fs.readFileSync(p, 'utf8');
const exists = p => { try { fs.lstatSync(p); return true; } catch (e) { if(e.code==='ENOENT') return false; throw e; } };
const version = JSON.parse(read(path.join(managed, 'package.json'))).version;
if (!fs.statSync(tgz).isFile()) throw new Error('bundled plugin tarball missing');
// Align pnpm's store with a directory we own under DSH_HOME. The shipped template
// was built against the packaging host's pnpm store; on the target that path is
// absent/unreadable, so pnpm refuses every operation (ERR_PNPM_UNEXPECTED_STORE),
// which broke the in-app plugin manager. pnpm's effective store is <store-dir>/v10
// (it appends the store layout version) and .modules.yaml records that FINAL path,
// so point .npmrc store-dir at the base but the recorded storeDir at the versioned path.
const dshHome = path.dirname(path.dirname(profile));
const pnpmStoreBase = path.join(dshHome, '.pnpm-store');
const pnpmStoreDir = path.join(pnpmStoreBase, 'v10');
fs.mkdirSync(pnpmStoreDir, { recursive: true, mode: 0o700 });
const npmrcFile = path.join(profile, '.npmrc');
const npmrcText = `store-dir=${pnpmStoreBase}\n`;
if (!exists(npmrcFile) || read(npmrcFile) !== npmrcText) fs.writeFileSync(npmrcFile, npmrcText);
const modulesYaml = path.join(profile, 'node_modules', '.modules.yaml');
if (exists(modulesYaml)) {
  const y = read(modulesYaml);
  const y2 = y.replace(/^storeDir: .*$/m, 'storeDir: ' + pnpmStoreDir);
  if (y2 !== y) fs.writeFileSync(modulesYaml, y2);
}
const pkgFile = path.join(profile, 'package.json'), lockFile = path.join(profile, 'pnpm-lock.yaml');
const pkg = JSON.parse(read(pkgFile));
const oldLock = exists(lockFile) ? yaml.load(read(lockFile)) : {};
const newLock = yaml.load(read(path.join(template, 'pnpm-lock.yaml')));
if (!newLock.importers?.['.']?.dependencies?.['ds-bot']) throw new Error('invalid managed lock');
// Preserve all user dependencies, dsh settings and top-level fields. Overlay only
// the managed dependency graph, so a later pnpm reinstall resolves the same code.
pkg.dependencies ??= {};
pkg.dependencies['ds-bot'] = 'file:.fndepot/ds-bot.tgz';
oldLock.lockfileVersion = newLock.lockfileVersion;
oldLock.settings ??= newLock.settings;
oldLock.importers ??= {};
oldLock.importers['.'] ??= {};
oldLock.importers['.'].dependencies ??= {};
oldLock.importers['.'].dependencies['ds-bot'] = newLock.importers['.'].dependencies['ds-bot'];
for (const key of ['packages', 'snapshots']) {
  oldLock[key] ??= {};
  // Discard stale ds-bot tarball identities, but keep unrelated user packages.
  for (const name of Object.keys(oldLock[key])) if (name.startsWith('ds-bot@file:')) delete oldLock[key][name];
  Object.assign(oldLock[key], newLock[key] ?? {});
}
const target = path.join(profile, 'node_modules/ds-bot');
const archiveLink = path.join(profile, '.fndepot/ds-bot.tgz');
const pkgText = JSON.stringify(pkg, null, 2) + '\n';
const lockText = yaml.dump(oldLock, { lineWidth: -1, noRefs: true });
const correctLink = (p, dest) => { try { return fs.lstatSync(p).isSymbolicLink() && fs.readlinkSync(p) === dest; } catch { return false; } };
if (read(pkgFile) === pkgText && exists(lockFile) && read(lockFile) === lockText && correctLink(target, managed) && correctLink(archiveLink, tgz)) {
  console.log(`managed DS Bot ${version}: current`);
  process.exit(0);
}
const backupRoot = path.join(profile, '.fndepot/backups');
fs.mkdirSync(backupRoot, { recursive: true, mode: 0o700 });
const backup = fs.mkdtempSync(path.join(backupRoot, new Date().toISOString().replace(/[:.]/g, '-') + '-'));
const existedLock = exists(lockFile);
fs.copyFileSync(pkgFile, path.join(backup, 'package.json'));
if (existedLock) fs.copyFileSync(lockFile, path.join(backup, 'pnpm-lock.yaml'));
const oldTarget = exists(target), oldArchive = exists(archiveLink);
fs.mkdirSync(path.dirname(target), { recursive: true });
if (oldTarget) fs.renameSync(target, path.join(backup, 'ds-bot'));
if (oldArchive) fs.renameSync(archiveLink, path.join(backup, 'ds-bot.tgz'));
try {
  fs.symlinkSync(managed, target, 'dir');
  fs.symlinkSync(tgz, archiveLink);
  fs.writeFileSync(pkgFile + '.fndepot-new', pkgText);
  fs.writeFileSync(lockFile + '.fndepot-new', lockText);
  fs.renameSync(pkgFile + '.fndepot-new', pkgFile);
  fs.renameSync(lockFile + '.fndepot-new', lockFile);
  console.log(`managed DS Bot ${version}: refreshed; rollback backup ${backup}`);
} catch (error) {
  fs.rmSync(target, { force: true });
  fs.rmSync(archiveLink, { force: true });
  if (oldTarget) fs.renameSync(path.join(backup, 'ds-bot'), target);
  if (oldArchive) fs.renameSync(path.join(backup, 'ds-bot.tgz'), archiveLink);
  fs.copyFileSync(path.join(backup, 'package.json'), pkgFile);
  if (existedLock) fs.copyFileSync(path.join(backup, 'pnpm-lock.yaml'), lockFile);
  else fs.rmSync(lockFile, { force: true });
  throw error;
}
