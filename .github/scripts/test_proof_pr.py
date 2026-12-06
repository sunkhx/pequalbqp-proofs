"""Exercise the PR intake with local Git objects and, optionally, the installed Lean kernel."""
import base64
from contextlib import redirect_stdout
from io import StringIO
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("proof_pr", Path(__file__).with_name("proof_pr.py"))
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)


class ProofPR(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.repo = self.work / "base"
        self.seed_fixture(pr.ROOT)

    def seed_fixture(self, source):
        # This is a proof-intake fixture, not a snapshot of the live Outside/.
        # Landing a real L_sim_1 or R_fnd_2_1 must not turn a fixture addition into a modification.
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "test@example.invalid")
        for rel in ("units/season-1.json", "tools/file-guard.py"):
            dest = self.repo / rel
            dest.parent.mkdir(parents=True)
            shutil.copyfile(source / rel, dest)
        self.git("add", "--all")
        self.git("commit", "-qm", "Isolated catalog before either fixture has landed")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.rel = pr.OUTSIDE / "L_sim_1.lean"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, *args], text=True)

    def submit(self, data, *, executable=False):
        dest = self.repo / self.rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        if executable:
            dest.chmod(0o755)
        self.git("add", "--all")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "proof")
        self.head = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", "--detach", self.base)

    def api(self, endpoint, *, diff=False):
        if diff:
            self.assertEqual(endpoint, f"compare/{self.base}...{self.head}")
            return subprocess.check_output(["git", "-C", self.repo, "diff", self.base, self.head])
        if endpoint.startswith("contents/"):
            self.assertEqual(endpoint, f"contents/{self.rel}?ref={self.head}")
            oid = self.git("rev-parse", f"{self.head}:{self.rel}").strip()
            data = subprocess.check_output(["git", "-C", self.repo, "cat-file", "blob", oid])
            return dict(type="file", encoding="base64", sha=oid, size=len(data),
                        content=base64.b64encode(data).decode())
        kind, _, key = endpoint.rpartition("/")
        if kind == "compare":
            self.assertEqual(key, f"{self.base}...{self.head}?per_page=1")
            changes = []
            for item in self.git("diff", "--name-status", self.base, self.head).splitlines():
                status, path = item.split("\t")
                changes.append(dict(status={"A": "added", "M": "modified"}[status], filename=path,
                                    sha=self.git("rev-parse", f"{self.head}:{path}").strip()))
            return {"files": changes}
        self.fail(endpoint)

    def prepare(self):
        pr.prepare(self.work, self.base, self.head, api=self.api, root=self.repo)
        return json.loads((self.work / "input.json").read_text())

    def fixture(self, name):
        mod = "PEqualBQP.Outside." + self.rel.stem
        return (pr.ROOT / f"lean/CheckerSuite/{name}.lean").read_bytes().replace(
            f"CheckerSuite.{name}".encode(), mod.encode())

    def test_fixture_is_fresh_after_sample_proofs_land_on_main(self):
        live = self.repo
        for filename in ('L_sim_1.lean', 'R_fnd_2_1.lean'):
            p = live / pr.OUTSIDE / filename
            p.parent.mkdir(exist_ok=True, parents=True)
            p.write_text('-- already merged into the source catalog checkout\n')
        self.git('add', '--all')
        self.git('commit', '-qm', 'land both samples')
        self.repo = self.work / 'fresh'
        self.seed_fixture(live)
        self.submit(self.fixture('PassSim1'))
        self.assertEqual(self.prepare()['unit'], 'L-sim-1')
        self.assertFalse((self.repo / pr.OUTSIDE / 'R_fnd_2_1.lean').exists())

    def test_valid_proof(self):
        if os.getenv('PBQP_TEST_KERNEL'):
            self.isolate_kernel()
        self.submit(self.fixture("PassSim1"))
        meta = self.prepare()
        self.assertIn("Mathlib.Tactic.Ring", meta["imports"])
        self.assertEqual(meta["modes"], ["check"])
        self.assertFalse((self.repo / self.rel).exists())
        if os.getenv("PBQP_TEST_KERNEL"):
            pr.judge(self.work, meta, root=self.repo)

    def test_reduction(self):
        if os.getenv('PBQP_TEST_KERNEL'):
            self.isolate_kernel()
        self.rel = pr.OUTSIDE / "R_fnd_2_1.lean"
        self.submit(self.fixture("PassReduceFnd2"))
        meta = self.prepare()
        self.assertEqual(meta["modes"], ["reduce"])
        if os.getenv("PBQP_TEST_KERNEL"):
            pr.judge(self.work, meta, root=self.repo)

    def test_wrong_statement(self):
        if os.getenv('PBQP_TEST_KERNEL'):
            self.isolate_kernel()
        self.submit(b"import PEqualBQP.Defs\ntheorem PEqualBQP.Outside.L_sim_1 : True := by trivial\n")
        meta = self.prepare()
        if os.getenv("PBQP_TEST_KERNEL"):
            with self.assertRaises(pr.Refused):
                pr.judge(self.work, meta, root=self.repo)

    def isolate_kernel(self):
        # Never install a test submission in the contributor's Outside/. Reuse the
        # installed verifier and locked packages; only the small Defs outputs are needed.
        for name in [*pr.frozen.CONFIG, '.gitignore']:
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pr.ROOT / name, target)
        shutil.copytree(pr.ROOT / 'lean/PEqualBQP/Defs', self.repo / 'lean/PEqualBQP/Defs')
        cache = Path('lean/.lake')
        (self.repo / cache).mkdir()
        (self.repo / cache / 'packages').symlink_to(pr.ROOT / cache / 'packages', target_is_directory=True)
        for branch in ['build/lib/lean/PEqualBQP', 'build/ir/PEqualBQP']:
            target = self.repo / cache / branch
            target.mkdir(parents=True)
            for part in (pr.ROOT / cache / branch).glob('Defs*'):
                (shutil.copytree if part.is_dir() else shutil.copyfile)(part, target / part.name)
        (self.repo / 'tools/check-lean.mjs').symlink_to(pr.ROOT / 'tools/check-lean.mjs')
        self.git('add', '--all')
        self.git('commit', '-qm', 'Frozen project definitions for kernel fixtures')
        self.base = self.git('rev-parse', 'HEAD').strip()
        self.enterContext(patch.dict(os.environ, PEQUALBQP_REPO_ROOT=str(self.repo)))

    def test_quantum_claims(self):
        if os.getenv('PBQP_TEST_KERNEL'):
            self.isolate_kernel()
        units = {u['id']: u for u in json.loads((self.repo / 'units/season-1.json').read_bytes())['units']}
        refute = '''intro h
  have m := h [.X 0]
  simp [Circuit.mat] at m
  have entry := congrArg (fun U : Op 1 => U (fun _ => 0) (fun _ => 1)) m
  norm_num [Gate.mat, onQubit, matX, Matrix.one_apply, Matrix.of_apply] at entry
  exact (by decide : (0 : Fin 2) ≠ 1) (congrFun entry 0)'''
        value = '''constructor
  · refine ⟨[.T 0], ⟨?_, ?_⟩, rfl⟩
    · simp [Gate.isT]
    · simp [Circuit.mat]
  · intro C h
    obtain ⟨allowed, mat⟩ := h
    change 1 ≤ List.countP Gate.isT C
    rw [List.countP_eq_length.mpr allowed]
    cases C with
    | cons g gs => simp
    | nil =>
      have e := congrArg (fun U : Op 1 => U (fun _ => 1) (fun _ => 1)) mat
      have hω : (1 : ℂ) = omega := by
        simpa [Circuit.mat, Gate.mat, onQubit, matT, Matrix.of_apply, Matrix.one_apply] using e
      have hroot : (Real.sqrt 2 : ℂ) ≠ 0 := by norm_num
      have v := (eq_div_iff hroot).mp hω
      have im := congrArg Complex.im v
      norm_num at im'''
        found = '''refine ⟨by decide, by decide, ?_⟩
  change some (Circuit.mat ([.X 0] : Circuit 1)) = some _
  simp [Circuit.mat]'''
        exhausted = '''intro i h
  obtain ⟨_, hi, hit⟩ := h
  have cases01 : i = 0 ∨ i = 1 := by omega
  rcases cases01 with rfl | rfl
  · change some (Circuit.mat ([] : Circuit 1)) = some _ at hit
    have e := congrArg (fun U : Op 1 => U (fun _ => 0) (fun _ => 1)) (Option.some.inj hit)
    norm_num [Circuit.mat, Gate.mat, onQubit, matX, Matrix.one_apply, Matrix.of_apply] at e
    exact (by decide : (0 : Fin 2) ≠ 1) (congrFun e 0)
  · change some (Circuit.mat ([.Z 0] : Circuit 1)) = some _ at hit
    have e := congrArg (fun U : Op 1 => U (fun _ => 0) (fun _ => 1)) (Option.some.inj hit)
    norm_num [Circuit.mat, Gate.mat, onQubit, matZ, matX, Matrix.of_apply] at e'''
        cases = [
            # Claimed unit/outcome, actual proposition proved, proof body, expected verdict.
            ('L-bar-1', '', 'L-bar-1', '', refute, True),
            ('L-bar-1', '', None, 'Circuit.mat ([] : Circuit 1) = 1', 'rfl', False),
            ('L-deq-4', 'value 1', 'L-deq-4', 'value 1', value, True),
            ('L-deq-4', 'value 0', 'L-deq-4', 'value 1', value, False),
            ('L-deq-4', 'value 2', 'L-deq-4', 'value 1', value, False),
            ('L-deq-6', 'found 2', 'L-deq-6', 'found 2', found, True),
            ('L-deq-6', 'found 3', 'L-deq-6', 'found 2', found, False),
            ('L-deq-5', 'exhausted', 'L-deq-5', 'exhausted', exhausted, True),
            ('L-deq-6', 'exhausted', 'L-deq-5', 'exhausted', exhausted, False),
            ('L-deq-5', 'exhausted', None, '(0 : ℕ) < 2', 'decide', False),
        ]
        for uid, claim, proved_uid, proved_claim, body, accepted in cases:
            with self.subTest(unit=uid, claim=claim, proved=proved_claim):
                self.rel = pr.OUTSIDE / (uid.replace('-', '_') + '.lean')
                header = f'-- PBQP {claim}\n' if claim else ''
                if not proved_uid:
                    goal = proved_claim
                elif not proved_claim:
                    goal = units[proved_uid]['statement']
                else:
                    goal = pr.proof_goal(units[proved_uid], f'-- PBQP {proved_claim}\n'.encode())
                data = (header + 'import Mathlib.Tactic.NormNum\nimport PEqualBQP.Defs\nopen PEqualBQP\n'
                        + f'theorem PEqualBQP.Outside.{self.rel.stem} : ({goal}) := by\n  {body}\n')
                self.submit(data.encode())
                meta = self.prepare()
                self.assertEqual(meta['modes'], ['check'])
                self.assertEqual((self.work / 'statement').read_text(), units[uid]['statement'])
                self.assertEqual((self.work / 'kernel-statement').read_text(), pr.proof_goal(units[uid], data.encode()))
                if os.getenv('PBQP_TEST_KERNEL'):
                    if accepted:
                        pr.judge(self.work, meta, root=self.repo)
                    else:
                        output = StringIO()
                        with redirect_stdout(output), self.assertRaises(pr.Refused):
                            pr.judge(self.work, meta, root=self.repo)
                        verdict = output.getvalue().splitlines()[-1]
                        self.assertTrue(verdict.startswith('REJECTED (statement)'), verdict)
                        print(verdict.split('. It proves:')[0], flush=True)

    @unittest.skipUnless(os.getenv('PBQP_TEST_KERNEL'), 'requires the pinned Lean environment')
    def test_ranked_quantum_statements_elaborate(self):
        units = json.loads((self.repo / 'units/season-1.json').read_bytes())['units']
        source = ['import PEqualBQP.Defs']
        for u in units:
            if u.get('practice_only') or u['kind'] not in {'refute', 'value', 'search'}:
                continue
            expected = 'Prop' if u['kind'] == 'refute' else 'ℕ → Prop'
            source.append(f"example : {expected} := ({u['statement']})")
            if u['kind'] == 'search':
                lo, hi = u['search_range']
                for claim in [f'found {lo}', f'found {hi-1}', 'exhausted']:
                    instantiated = pr.proof_goal(u, f'-- PBQP {claim}\n'.encode())
                    source.append(f'example : Prop := ({instantiated})')
        subprocess.run([pr.ROOT / 'tools/bin/lake', 'env', 'lean', '--stdin'], cwd=pr.ROOT / 'lean',
                       input='\n'.join(source) + '\n', text=True, check=True,
                       env={**os.environ, 'LAKE_ARTIFACT_CACHE': 'false'})

    def test_typed_intake_rejects_missing_ambiguous_or_out_of_range_claims(self):
        cases = {
            'L_deq_4': ['', '-- PBQP value -1', '-- PBQP value 01', '-- PBQP value 10000',
                        '-- PBQP value 1 + 1', '-- PBQP value 1\n-- PBQP value 2', '-- PBQP exhausted'],
            'L_deq_5': ['-- PBQP found 2', '-- PBQP exhausted 0', '-- PBQP found ０'],
            'L_deq_6': ['-- PBQP found 1', '-- PBQP found 4'],
        }
        for stem, headers in cases.items():
            self.rel = pr.OUTSIDE / (stem + '.lean')
            for header in headers:
                with self.subTest(stem=stem, header=header):
                    self.submit(f'{header}\nimport PEqualBQP.Defs\ntheorem PEqualBQP.Outside.{stem} : True := by trivial\n'.encode())
                    with self.assertRaises(pr.Refused):
                        self.prepare()

    def test_changed_catalog(self):
        (self.repo / "units/season-1.json").write_text("{}")
        self.submit(self.fixture("PassSim1"))
        with self.assertRaisesRegex(pr.Refused, "exactly one"):
            self.prepare()

    def test_plain_file_guard(self):
        self.submit(b"theorem PEqualBQP.Outside.L_sim_1 : True := by sorry\n")
        with self.assertRaisesRegex(pr.Refused, "REFUSED"):
            self.prepare()

    def test_executable(self):
        self.submit(b"", executable=True)
        with self.assertRaisesRegex(pr.Refused, "regular file"):
            self.prepare()

    def test_file_content_must_match_the_git_blob(self):
        self.submit(b"a")
        def inconsistent_response(endpoint, **kwargs):
            response = self.api(endpoint, **kwargs)
            if endpoint.startswith("contents/"):
                response["content"] = base64.b64encode(b"b").decode()
            return response
        with self.assertRaisesRegex(RuntimeError, "do not match the Git blob"):
            pr.prepare(self.work, self.base, self.head, api=inconsistent_response, root=self.repo)

    def test_oversize(self):
        self.submit(b" " * (pr.LIMIT + 1))
        with self.assertRaisesRegex(pr.Refused, "512 KiB"):
            self.prepare()

    def test_reduction_of_landed_unit(self):
        self.rel = pr.OUTSIDE / "R_fnd_2_2.lean"
        self.submit(b"")
        landed = self.repo / pr.OUTSIDE / "L_fnd_2.lean"
        landed.parent.mkdir(parents=True, exist_ok=True)
        landed.touch()
        with self.assertRaisesRegex(pr.Refused, "landed"):
            self.prepare()


if __name__ == "__main__":
    unittest.main(verbosity=2)
