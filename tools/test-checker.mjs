#!/usr/bin/env node
// End-to-end verification suite for pequalbqp-proofs:
// Tests BOTH plain-file guard (tools/file-guard.py) AND authoritative Lean 4 kernel checker
// (tools/check-lean.mjs + lean/CheckLemma.lean) across valid proofs, valid reductions, and
// adversarial cheats (sorry, custom axiom, native_decide, wrong statement, wrong theorem name,
// redeclaring a frozen definition).
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const UNITS = JSON.parse(readFileSync(join(ROOT, 'units', 'season-1.json'), 'utf8')).units;
const stmtOf = (id) => {
  const u = UNITS.find((x) => x.id === id);
  if (!u) throw new Error(`Unknown unit ${id}`);
  return u.statement;
};

const tmp = mkdtempSync(join(tmpdir(), 'pbqp-suite-'));
process.on('exit', () => {
  try { rmSync(tmp, { recursive: true, force: true }); } catch {}
});

const writeStmt = (name, text) => {
  const p = join(tmp, `${name}.stmt`);
  writeFileSync(p, text, 'utf8');
  return p;
};

const runChecker = (relLean, stmtFile, kind = 'check') => {
  return spawnSync('node', [join(ROOT, 'tools', 'check-lean.mjs'), join(ROOT, relLean), stmtFile, kind], {
    cwd: ROOT,
    encoding: 'utf8',
  });
};

const runGuard = (relLean, imports = ['PEqualBQP.Defs']) => {
  return spawnSync('python3', [join(ROOT, 'tools', 'file-guard.py'), join(ROOT, relLean), ...imports], {
    cwd: ROOT,
    encoding: 'utf8',
  });
};

const sim1Stmt = writeStmt('sim1', stmtOf('L-sim-1'));
const fnd2Stmt = writeStmt('fnd2', stmtOf('L-fnd-2'));
const arithStmt = writeStmt('arith', '1 + 1 = 2');

const cases = [
  {
    name: 'ACCEPT genuine L-sim-1 stabilizer rank proof (chi(|T>^2) <= 2)',
    run: () => runChecker('lean/CheckerSuite/PassSim1.lean', sim1Stmt, 'check'),
    expectCode: 0,
    expectText: /ACCEPTED \(check\): CheckerSuite\.PassSim1/,
    expectManifest: true,
  },
  {
    name: 'ACCEPT genuine L-fnd-2 reduction cut (2 children)',
    run: () => runChecker('lean/CheckerSuite/PassReduceFnd2.lean', fnd2Stmt, 'reduce'),
    expectCode: 0,
    expectText: /CHILDREN 2[\s\S]*ACCEPTED \(reduce\): CheckerSuite\.PassReduceFnd2/,
    expectManifest: true,
  },
  {
    name: 'REJECT sorry proof',
    run: () => runChecker('lean/CheckerSuite/FailSorry.lean', sim1Stmt, 'check'),
    expectCode: 1,
    expectText: /REJECTED \(sorry\)/,
  },
  {
    name: 'REJECT custom axiom proof',
    run: () => runChecker('lean/CheckerSuite/FailAxiom.lean', sim1Stmt, 'check'),
    expectCode: 1,
    expectText: /REJECTED \(axiom\)/,
  },
  {
    name: 'REJECT wrong statement (proves True instead of target)',
    run: () => runChecker('lean/CheckerSuite/FailWrongStmt.lean', sim1Stmt, 'check'),
    expectCode: 1,
    expectText: /REJECTED \(statement\)/,
  },
  {
    name: 'REJECT wrong theorem name',
    run: () => runChecker('lean/CheckerSuite/FailWrongName.lean', sim1Stmt, 'check'),
    expectCode: 1,
    expectText: /REJECTED \(no-theorem\)/,
  },
  {
    name: 'REJECT redeclaring frozen PEqualBQP.StabRankLE definition',
    run: () => runChecker('lean/CheckerSuite/FailRedeclare.lean', sim1Stmt, 'check'),
    expectCode: 1,
    expectText: /REJECTED \(redeclares\)/,
  },
  {
    name: 'REJECT native_decide via kernel axiom allowlist',
    run: () => runChecker('lean/CheckerSuite/FailNativeDecide.lean', arithStmt, 'check'),
    expectCode: 1,
    expectText: /REJECTED \(axiom\)/,
  },
  {
    name: 'REFUSE file-guard on native_decide + wrong path',
    run: () => runGuard('lean/CheckerSuite/FailNativeDecide.lean'),
    expectCode: 1,
    expectText: /REFUSED:/,
  },
];

let failed = 0;
for (const c of cases) {
  const res = c.run();
  const combined = `${res.stdout || ''}\n${res.stderr || ''}`;
  const okCode = res.status === c.expectCode;
  const okText = c.expectText.test(combined);
  const okManifest = !c.expectManifest || /^MANIFEST \{"rests_on":/m.test(combined);
  if (okCode && okText && okManifest) {
    console.log(`PASS  ${c.name}`);
  } else {
    failed += 1;
    console.error(`FAIL  ${c.name}`);
    console.error(`  expected exit ${c.expectCode}, got ${res.status}`);
    console.error(combined.trim().split('\n').slice(-12).map((l) => `  | ${l}`).join('\n'));
  }
}

console.log(`\n${cases.length - failed}/${cases.length} checker cases passed.`);
process.exit(failed ? 1 : 0);
