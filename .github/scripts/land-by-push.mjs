// Batch proof landing engine supporting `single`, `chain`, and `octopus` modes.
// Inspired by open-goat/pequalnp-proofs (.github/scripts/land-by-push.mjs, Apache 2.0).
//
// Zero third-party dependencies (Node built-ins only). Operates exclusively on verified
// single-file plain additions under `lean/PEqualBQP/Outside/{L,R}_*.lean` (mode 100644).
// Always verifies exact blob-SHA containment before creating commits or pushing refs.

import { execFileSync } from 'node:child_process';
import { realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export const OUTSIDE_FILE_RE =
  /^lean\/PEqualBQP\/Outside\/(?:L_[a-z0-9]+(?:_[a-z0-9]+)+|R_[a-z0-9]+(?:_[a-z0-9]+)+_[1-9][0-9]{0,2})\.lean$/;
export const HEX40_RE = /^[0-9a-f]{40}$/;
export const VALID_MODES = new Set(['single', 'chain', 'octopus']);
export const MAX_BATCH_DEFAULT = 8;

export class LandError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'LandError';
    this.code = code;
  }
}

export function unitKeyForPath(relPath) {
  if (!OUTSIDE_FILE_RE.test(relPath || '')) return null;
  const stem = relPath.split('/').pop().replace(/\.lean$/, '');
  if (stem.startsWith('L_')) {
    return { kind: 'direct', key: 'L-' + stem.slice(2).replaceAll('_', '-') };
  }
  // Reduction cuts (R_<slug>_<n>) may coexist across distinct numbers on the same parent.
  return { kind: 'reduction', key: relPath };
}

export function validateCandidate(cand) {
  if (!cand || typeof cand !== 'object') {
    throw new LandError('BAD_CANDIDATE', 'candidate must be an object');
  }
  const { pr, head, base, path, blobSha, kernelOk, mode } = cand;
  if (!Number.isInteger(pr) || pr < 1) {
    throw new LandError('BAD_PR', `invalid PR number: ${pr}`);
  }
  if (!HEX40_RE.test(head || '') || !HEX40_RE.test(base || '')) {
    throw new LandError('BAD_SHA', `PR #${pr}: invalid head or base SHA`);
  }
  if (!OUTSIDE_FILE_RE.test(path || '')) {
    throw new LandError('BAD_PATH', `PR #${pr}: disallowed path ${path}`);
  }
  if (blobSha !== undefined && !HEX40_RE.test(blobSha || '')) {
    throw new LandError('BAD_BLOB', `PR #${pr}: invalid blob SHA`);
  }
  if (mode !== undefined && mode !== '100644') {
    throw new LandError('BAD_MODE', `PR #${pr}: expected mode 100644, got ${mode}`);
  }
  if (kernelOk !== true) {
    throw new LandError('KERNEL_NOT_OK', `PR #${pr}: authoritative kernel check is not passing`);
  }
  return true;
}

/**
 * Select a maximal conflict-free FIFO batch of eligible single-file proof PRs.
 * Disjointness enforces: unique file paths, unique direct L_ unit targets,
 * unique PR numbers, and paths not already present on the current main tree.
 */
export function selectBatch(candidates, {
  existingPaths = new Set(),
  mode = 'chain',
  maxBatch = MAX_BATCH_DEFAULT,
} = {}) {
  if (!VALID_MODES.has(mode)) {
    throw new LandError('BAD_MODE', `unsupported land mode: ${mode}`);
  }
  const cap = mode === 'single' ? 1 : Math.max(1, Math.min(32, Number(maxBatch) || MAX_BATCH_DEFAULT));
  const sorted = [...candidates].sort((a, b) => (a.pr || 0) - (b.pr || 0));
  const selected = [];
  const skipped = [];
  const seenPrs = new Set();
  const seenPaths = new Set(existingPaths);
  const seenUnits = new Set();

  for (const cand of sorted) {
    try {
      validateCandidate(cand);
    } catch (err) {
      skipped.push({ pr: cand?.pr ?? null, reason: err.code || 'INVALID', detail: err.message });
      continue;
    }
    if (seenPrs.has(cand.pr)) {
      skipped.push({ pr: cand.pr, reason: 'DUPLICATE_PR' });
      continue;
    }
    if (seenPaths.has(cand.path)) {
      skipped.push({ pr: cand.pr, reason: 'PATH_CONFLICT', path: cand.path });
      continue;
    }
    const uk = unitKeyForPath(cand.path);
    if (uk.kind === 'direct' && seenUnits.has(uk.key)) {
      skipped.push({ pr: cand.pr, reason: 'UNIT_CONFLICT', unit: uk.key });
      continue;
    }
    if (cand.baseContained === false) {
      skipped.push({ pr: cand.pr, reason: 'BASE_NOT_CONTAINED' });
      continue;
    }
    if (selected.length >= cap) {
      skipped.push({ pr: cand.pr, reason: 'BATCH_FULL' });
      continue;
    }
    seenPrs.add(cand.pr);
    seenPaths.add(cand.path);
    if (uk.kind === 'direct') seenUnits.add(uk.key);
    selected.push(cand);
  }
  return { mode, cap, selected, skipped };
}

function git(repoDir, args, { env = process.env, input = undefined } = {}) {
  return execFileSync('git', ['-C', repoDir, ...args], {
    env,
    input,
    encoding: 'utf8',
    stdio: ['pipe', 'pipe', 'pipe'],
  }).trim();
}

/**
 * Verify that `mainTip` differs from `judgedBase` solely by unrelated `Outside/` additions
 * (and does not touch `targetPath` or any frozen Defs/catalog/workflow files).
 */
export function verifyBaseContainment(repoDir, judgedBase, mainTip, targetPath) {
  if (judgedBase === mainTip) return true;
  // Ensure judgedBase is an ancestor of mainTip
  try {
    execFileSync('git', ['-C', repoDir, 'merge-base', '--is-ancestor', judgedBase, mainTip], {
      stdio: 'ignore',
    });
  } catch {
    return false;
  }
  const diff = git(repoDir, ['diff-tree', '-r', '--no-commit-id', '--name-status', judgedBase, mainTip]);
  if (!diff) return true;
  for (const line of diff.split('\n')) {
    const [status, filePath] = line.split('\t');
    if (status !== 'A') return false;
    if (!OUTSIDE_FILE_RE.test(filePath || '')) return false;
    if (filePath === targetPath) return false;
  }
  return true;
}

/**
 * Inspect a candidate commit relative to its judged base and verify it adds exactly one
 * plain 100644 file matching `expectedPath` and optional `expectedBlobSha`.
 */
export function inspectProofBlob(repoDir, judgedBase, headSha, expectedPath, expectedBlobSha) {
  const raw = git(repoDir, ['diff-tree', '-r', '--no-commit-id', '--raw', judgedBase, headSha]);
  const lines = raw ? raw.split('\n') : [];
  if (lines.length !== 1) {
    throw new LandError('NOT_SINGLE_FILE', `expected 1 changed path, got ${lines.length}`);
  }
  // Format: :000000 100644 0000000... <blobsha> A\t<path>
  const [meta, relPath] = lines[0].split('\t');
  const parts = meta.slice(1).split(' ');
  const [oldMode, newMode, , newBlob, status] = parts;
  if (oldMode !== '000000' || status !== 'A') {
    throw new LandError('NOT_ADDITION', `expected new file addition, got ${status} (${oldMode})`);
  }
  if (newMode !== '100644') {
    throw new LandError('BAD_MODE', `expected regular file 100644, got ${newMode}`);
  }
  if (relPath !== expectedPath || !OUTSIDE_FILE_RE.test(relPath)) {
    throw new LandError('BAD_PATH', `path mismatch: ${relPath} != ${expectedPath}`);
  }
  if (expectedBlobSha && newBlob !== expectedBlobSha) {
    throw new LandError('BLOB_MISMATCH', `blob SHA mismatch: ${newBlob} != ${expectedBlobSha}`);
  }
  return { path: relPath, blobSha: newBlob, mode: newMode };
}

/**
 * Build the resulting git commit(s) directly in the object database (zero working-tree
 * checkout of untrusted contributor files!) using temporary index manipulation.
 *
 * Modes:
 *   - single:  1 two-parent merge commit [mainTip, pr.head] with verified tree
 *   - chain:   linear sequence of two-parent merge commits, one per PR in order
 *   - octopus: single (1 + k)-parent merge commit [mainTip, ...prs.head] with exact union tree
 */
export function buildLandingCommits(repoDir, mainTip, batch, {
  mode = 'chain',
  committerName = 'pequalbqp-lander[bot]',
  committerEmail = 'pequalbqp-lander[bot]@users.noreply.github.com',
  indexFile,
} = {}) {
  if (!VALID_MODES.has(mode)) {
    throw new LandError('BAD_MODE', `unsupported mode: ${mode}`);
  }
  if (!batch.length) {
    return { newTip: mainTip, commits: [], landed: [] };
  }
  if (mode === 'single' && batch.length > 1) {
    throw new LandError('BATCH_TOO_LARGE', 'single mode accepts at most 1 PR');
  }
  if (!indexFile) {
    throw new LandError('MISSING_INDEX', 'explicit temporary indexFile path is required');
  }

  const baseEnv = {
    ...process.env,
    GIT_INDEX_FILE: indexFile,
    GIT_AUTHOR_NAME: committerName,
    GIT_AUTHOR_EMAIL: committerEmail,
    GIT_COMMITTER_NAME: committerName,
    GIT_COMMITTER_EMAIL: committerEmail,
  };

  // Pre-verify every candidate's containment and exact blob before writing any commit.
  const verified = [];
  for (const item of batch) {
    validateCandidate(item);
    if (!verifyBaseContainment(repoDir, item.base, mainTip, item.path)) {
      throw new LandError('BASE_NOT_CONTAINED', `PR #${item.pr}: base ${item.base} not safely contained in ${mainTip}`);
    }
    const blob = inspectProofBlob(repoDir, item.base, item.head, item.path, item.blobSha);
    verified.push({ ...item, blobSha: blob.blobSha });
  }

  git(repoDir, ['read-tree', mainTip], { env: baseEnv });
  const commits = [];
  let tip = mainTip;

  const verifyFinalTree = (expectedItems, treeSha) => {
    const raw = git(repoDir, ['diff-tree', '-r', '--no-commit-id', '--raw', mainTip, treeSha]);
    const got = new Map();
    for (const line of raw ? raw.split('\n') : []) {
      const [meta, p] = line.split('\t');
      const [, newMode, , newBlob, status] = meta.slice(1).split(' ');
      if (status !== 'A' || newMode !== '100644') {
        throw new LandError('TREE_VERIFY_FAILED', `unexpected diff entry for ${p}: ${status} ${newMode}`);
      }
      got.set(p, newBlob);
    }
    if (got.size !== expectedItems.length) {
      throw new LandError('TREE_VERIFY_FAILED', `expected ${expectedItems.length} added blobs, got ${got.size}`);
    }
    for (const it of expectedItems) {
      if (got.get(it.path) !== it.blobSha) {
        throw new LandError('TREE_VERIFY_FAILED', `blob mismatch in final tree for ${it.path}`);
      }
    }
  };

  if (mode === 'octopus') {
    for (const it of verified) {
      git(repoDir, ['update-index', '--add', '--cacheinfo', `100644,${it.blobSha},${it.path}`], { env: baseEnv });
    }
    const tree = git(repoDir, ['write-tree'], { env: baseEnv });
    verifyFinalTree(verified, tree);
    const parentArgs = ['-p', mainTip];
    for (const it of verified) {
      parentArgs.push('-p', it.head);
    }
    const prList = verified.map((it) => `#${it.pr}`).join(', ');
    const msg = `Merge verified proofs ${prList} (octopus)\n\n` +
      verified.map((it) => `- PR #${it.pr}: ${it.path} (${it.blobSha})`).join('\n') + '\n';
    tip = git(repoDir, ['commit-tree', tree, ...parentArgs], { env: baseEnv, input: msg });
    commits.push({ sha: tip, prs: verified.map((it) => it.pr), tree });
  } else {
    const addedSoFar = [];
    for (const it of verified) {
      git(repoDir, ['update-index', '--add', '--cacheinfo', `100644,${it.blobSha},${it.path}`], { env: baseEnv });
      addedSoFar.push(it);
      const tree = git(repoDir, ['write-tree'], { env: baseEnv });
      verifyFinalTree(addedSoFar, tree);
      const msg = `Merge pull request #${it.pr} (${it.path})\n\nVerified-Blob: ${it.blobSha}\n`;
      tip = git(repoDir, ['commit-tree', tree, '-p', tip, '-p', it.head], { env: baseEnv, input: msg });
      commits.push({ sha: tip, prs: [it.pr], tree });
    }
  }

  return {
    mode,
    baseTip: mainTip,
    newTip: tip,
    commits,
    landed: verified.map((it) => ({
      pr: it.pr,
      path: it.path,
      head: it.head,
      base: it.base,
      blobSha: it.blobSha,
    })),
  };
}

function main() {
  const [cmd, ...rest] = process.argv.slice(2);
  if (cmd === 'check-policy') {
    if (rest.length !== 2 || rest[0] !== 'single' || rest[1] !== '1') {
      throw new LandError('UNSUPPORTED_BATCH', 'Scored landing requires mode=single and max_batch=1');
    }
    return;
  }
  if (cmd === 'plan-stdin') {
    const mode = rest[0] || 'chain';
    const maxBatch = Number(rest[1] || MAX_BATCH_DEFAULT);
    const chunks = [];
    process.stdin.on('data', (c) => chunks.push(c));
    process.stdin.on('end', () => {
      const payload = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
      const existing = new Set(payload.existingPaths || []);
      const plan = selectBatch(payload.candidates || [], { existingPaths: existing, mode, maxBatch });
      process.stdout.write(JSON.stringify(plan, null, 2) + '\n');
    });
    return;
  }
  if (cmd === 'help' || !cmd) {
    process.stdout.write('Usage: node land-by-push.mjs plan-stdin [single|chain|octopus] [maxBatch]\n');
    return;
  }
  process.stderr.write(`Unknown subcommand: ${cmd}\n`);
  process.exit(2);
}

const isMain = process.argv[1] && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url));
if (isMain) main();
