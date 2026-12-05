"""Exercise the PR intake with local Git objects and, optionally, the installed Lean kernel."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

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
        self.git('add', '--all'); self.git('commit', '-qm', 'land both samples')
        self.repo = self.work / 'fresh'
        self.seed_fixture(live)
        self.submit(self.fixture('PassSim1'))
        self.assertEqual(self.prepare()['unit'], 'L-sim-1')
        self.assertFalse((self.repo / pr.OUTSIDE / 'R_fnd_2_1.lean').exists())

    def test_valid_proof(self):
        self.submit(self.fixture("PassSim1"))
        meta = self.prepare()
        self.assertIn("Mathlib.Tactic.Ring", meta["imports"])
        self.assertEqual(meta["modes"], ["check"])
        self.assertFalse((self.repo / self.rel).exists())
        if os.getenv("PBQP_TEST_KERNEL"):
            pr.judge(self.work, meta)

    def test_reduction(self):
        self.rel = pr.OUTSIDE / "R_fnd_2_1.lean"
        self.submit(self.fixture("PassReduceFnd2"))
        meta = self.prepare()
        self.assertEqual(meta["modes"], ["reduce"])
        if os.getenv("PBQP_TEST_KERNEL"):
            pr.judge(self.work, meta)

    def test_wrong_statement(self):
        self.submit(b"import PEqualBQP.Defs\ntheorem PEqualBQP.Outside.L_sim_1 : True := by trivial\n")
        meta = self.prepare()
        if os.getenv("PBQP_TEST_KERNEL"):
            with self.assertRaises(pr.Refused):
                pr.judge(self.work, meta)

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
