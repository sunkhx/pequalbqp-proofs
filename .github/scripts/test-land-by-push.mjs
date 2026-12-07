import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import {
  buildLandingCommits,
  inspectProofBlob,
  selectBatch,
  verifyBaseContainment,
} from './land-by-push.mjs';

function git(dir, args) {
  return execFileSync('git', ['-C', dir, ...args], {
    encoding: 'utf8',
    env: {
      ...process.env,
      GIT_AUTHOR_NAME: 'tester',
      GIT_AUTHOR_EMAIL: 'tester@example.test',
      GIT_COMMITTER_NAME: 'tester',
      GIT_COMMITTER_EMAIL: 'tester@example.test',
    },
  }).trim();
}

function makeFixtureRepo() {
  const dir = mkdtempSync(join(tmpdir(), 'pbqp-lbp-'));
  git(dir, ['init', '-b', 'main']);
  mkdirSync(join(dir, 'lean/PEqualBQP/Outside'), { recursive: true });
  mkdirSync(join(dir, 'lean/PEqualBQP/Defs'), { recursive: true });
  writeFileSync(join(dir, 'lean/PEqualBQP/Defs/Circuits.lean'), '-- base\n');
  writeFileSync(join(dir, 'lean/PEqualBQP/Outside/.keep'), '');
  git(dir, ['add', '.']);
  git(dir, ['commit', '-m', 'base']);
  const baseSha = git(dir, ['rev-parse', 'HEAD']);
  return { dir, baseSha };
}

function makeProofCommit(dir, fromSha, branch, relPath, body, mode = null) {
  git(dir, ['checkout', '-q', '-b', branch, fromSha]);
  const full = join(dir, relPath);
  writeFileSync(full, body);
  git(dir, ['add', relPath]);
  if (mode) {
    git(dir, ['update-index', `--chmod=${mode}`, relPath]);
  }
  git(dir, ['commit', '-q', '-m', `add ${relPath}`]);
  const head = git(dir, ['rev-parse', 'HEAD']);
  const blobSha = git(dir, ['rev-parse', `HEAD:${relPath}`]);
  git(dir, ['checkout', '-q', '-f', 'main']);
  return { head, blobSha };
}

test('selectBatch enforces FIFO ordering, disjoint paths, direct unit uniqueness, and cap', () => {
  const h = 'a'.repeat(40);
  const b = 'b'.repeat(40);
  const plan = selectBatch(
    [
      { pr: 15, head: h, base: b, path: 'lean/PEqualBQP/Outside/L_sim_2.lean', kernelOk: true },
      { pr: 11, head: h, base: b, path: 'lean/PEqualBQP/Outside/L_sim_1.lean', kernelOk: true },
      { pr: 12, head: h, base: b, path: 'lean/PEqualBQP/Outside/L_sim_1.lean', kernelOk: true },
      { pr: 13, head: h, base: b, path: 'lean/PEqualBQP/Outside/R_end_1_1.lean', kernelOk: true },
      { pr: 14, head: h, base: b, path: 'lean/PEqualBQP/Outside/R_end_1_2.lean', kernelOk: true },
      { pr: 16, head: h, base: b, path: 'lean/PEqualBQP/Outside/L_bad_1.lean', kernelOk: false },
      { pr: 17, head: h, base: b, path: 'desk/server.py', kernelOk: true },
      { pr: 18, head: h, base: b, path: 'lean/PEqualBQP/Outside/L_fnd_1.lean', kernelOk: true },
    ],
    {
      existingPaths: new Set(['lean/PEqualBQP/Outside/L_fnd_1.lean']),
      mode: 'chain',
      maxBatch: 3,
    },
  );
  assert.deepEqual(
    plan.selected.map((x) => x.pr),
    [11, 13, 14],
  );
  const reasons = Object.fromEntries(plan.skipped.map((x) => [x.pr, x.reason]));
  assert.equal(reasons[12], 'PATH_CONFLICT');
  assert.equal(reasons[15], 'BATCH_FULL');
  assert.equal(reasons[16], 'KERNEL_NOT_OK');
  assert.equal(reasons[17], 'BAD_PATH');
  assert.equal(reasons[18], 'PATH_CONFLICT');
});

test('selectBatch single mode caps batch at 1', () => {
  const h = 'a'.repeat(40);
  const b = 'b'.repeat(40);
  const plan = selectBatch(
    [
      { pr: 2, head: h, base: b, path: 'lean/PEqualBQP/Outside/L_sim_2.lean', kernelOk: true },
      { pr: 1, head: h, base: b, path: 'lean/PEqualBQP/Outside/L_sim_1.lean', kernelOk: true },
    ],
    { mode: 'single', maxBatch: 8 },
  );
  assert.deepEqual(plan.selected.map((x) => x.pr), [1]);
});

test('buildLandingCommits supports single, chain, and octopus with exact blob verification', () => {
  const { dir, baseSha } = makeFixtureRepo();
  try {
    const p1 = makeProofCommit(dir, baseSha, 'pr-1', 'lean/PEqualBQP/Outside/L_sim_1.lean', 'theorem t1 : True := trivial\n');
    const p2 = makeProofCommit(dir, baseSha, 'pr-2', 'lean/PEqualBQP/Outside/L_sim_2.lean', 'theorem t2 : True := trivial\n');
    const batch = [
      { pr: 1, head: p1.head, base: baseSha, path: 'lean/PEqualBQP/Outside/L_sim_1.lean', blobSha: p1.blobSha, kernelOk: true },
      { pr: 2, head: p2.head, base: baseSha, path: 'lean/PEqualBQP/Outside/L_sim_2.lean', blobSha: p2.blobSha, kernelOk: true },
    ];

    // Chain mode -> 2 linear two-parent merge commits
    const chain = buildLandingCommits(dir, baseSha, batch, {
      mode: 'chain',
      indexFile: join(dir, '.git/idx-chain'),
    });
    assert.equal(chain.commits.length, 2);
    assert.equal(git(dir, ['rev-parse', `${chain.newTip}:lean/PEqualBQP/Outside/L_sim_1.lean`]), p1.blobSha);
    assert.equal(git(dir, ['rev-parse', `${chain.newTip}:lean/PEqualBQP/Outside/L_sim_2.lean`]), p2.blobSha);

    // Octopus mode -> 1 three-parent merge commit [baseSha, p1.head, p2.head]
    const oct = buildLandingCommits(dir, baseSha, batch, {
      mode: 'octopus',
      indexFile: join(dir, '.git/idx-oct'),
    });
    assert.equal(oct.commits.length, 1);
    const parents = git(dir, ['show', '-s', '--format=%P', oct.newTip]).split(' ');
    assert.deepEqual(parents, [baseSha, p1.head, p2.head]);
    assert.equal(git(dir, ['rev-parse', `${oct.newTip}:lean/PEqualBQP/Outside/L_sim_1.lean`]), p1.blobSha);
    assert.equal(git(dir, ['rev-parse', `${oct.newTip}:lean/PEqualBQP/Outside/L_sim_2.lean`]), p2.blobSha);

    // Single mode
    const one = buildLandingCommits(dir, baseSha, [batch[0]], {
      mode: 'single',
      indexFile: join(dir, '.git/idx-one'),
    });
    assert.equal(one.commits.length, 1);

    // Tampered blob SHA is rejected
    assert.throws(
      () =>
        buildLandingCommits(
          dir,
          baseSha,
          [{ ...batch[0], blobSha: 'f'.repeat(40) }],
          { mode: 'single', indexFile: join(dir, '.git/idx-bad') },
        ),
      /blob SHA mismatch/,
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('verifyBaseContainment permits unrelated Outside additions and rejects Defs mutations', () => {
  const { dir, baseSha } = makeFixtureRepo();
  try {
    writeFileSync(join(dir, 'lean/PEqualBQP/Outside/L_fnd_1.lean'), '-- ok\n');
    git(dir, ['add', '.']);
    git(dir, ['commit', '-q', '-m', 'add unrelated proof']);
    const tipOk = git(dir, ['rev-parse', 'HEAD']);
    assert.equal(verifyBaseContainment(dir, baseSha, tipOk, 'lean/PEqualBQP/Outside/L_sim_1.lean'), true);
    assert.equal(verifyBaseContainment(dir, baseSha, tipOk, 'lean/PEqualBQP/Outside/L_fnd_1.lean'), false);

    // Non-Outside mutation invalidates containment
    writeFileSync(join(dir, 'lean/PEqualBQP/Defs/Circuits.lean'), '-- mutated\n');
    git(dir, ['add', '.']);
    git(dir, ['commit', '-q', '-m', 'touch defs']);
    const tipBad = git(dir, ['rev-parse', 'HEAD']);
    assert.equal(verifyBaseContainment(dir, baseSha, tipBad, 'lean/PEqualBQP/Outside/L_sim_1.lean'), false);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('inspectProofBlob rejects executable file mode 100755', () => {
  const { dir, baseSha } = makeFixtureRepo();
  try {
    const p = makeProofCommit(dir, baseSha, 'pr-exec', 'lean/PEqualBQP/Outside/L_sim_3.lean', '-- x\n', '+x');
    assert.throws(
      () => inspectProofBlob(dir, baseSha, p.head, 'lean/PEqualBQP/Outside/L_sim_3.lean'),
      /100644/,
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
