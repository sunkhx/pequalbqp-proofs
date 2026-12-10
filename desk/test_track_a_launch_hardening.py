"""Offline checks for the boundaries between CI, the contributor CLI and the deploy host."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / '.github/scripts'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client = load('desk_client', ROOT / 'tools/desk_client.py')
producer = load('proof_pr', SCRIPTS / 'proof_pr.py')
receipts = load('desk_receipt', SCRIPTS / 'desk_receipt.py')


class AcceptanceTests(unittest.TestCase):
    def test_kernel_direction_reaches_accepted_receipt(self):
        pr = dict(base=dict(ref='main', sha='b' * 40), head=dict(sha='c' * 40),
                  user=dict(login='fixture', id=1), updated_at='2026-01-01T00:00:00Z')
        event = dict(number=1, action='opened', pull_request=pr,
                     repository=dict(default_branch='main', full_name='example/proofs'))
        for kernel_mode, verdict in [('check', 'prove'), ('refute', 'refute'), ('reduce', 'reduce')]:
            with self.subTest(mode=kernel_mode), TemporaryDirectory() as tmp:
                work = Path(tmp)
                source = b'fixture'
                (work / 'proof.lean').write_bytes(source)
                (work / 'kernel-statement').write_text('True')
                meta = dict(path='target.lean', modes=[kernel_mode], sha256=hashlib.sha256(source).hexdigest(),
                            allowed_imports=[], practice_only=False)
                answers = [({}, [])]
                if kernel_mode == 'refute':
                    meta['modes'] = ['check', 'refute']
                    answers.insert(0, producer.Refused('REJECTED (statement)'))
                with patch.object(producer, 'kernel', side_effect=answers), patch.object(
                        producer.frozen, 'environment', return_value='a' * 64), patch.object(
                        producer.reductions, 'check_evidence', return_value=True):
                    producer.judge(work, meta, work)
                vm = (work / 'verdict-mode').read_text()
                env = dict(GITHUB_RUN_ID='3', UNIT='L-test-1', PROOF_PATH='target.lean', PROOF_SHA256=meta['sha256'],
                           STATEMENT_SHA256='b' * 64, VERDICT_MODE=vm)
                with patch.object(receipts, 'verify_intake', return_value=None):
                    self.assertEqual(receipts.receipt('accepted', event, env)['verdict_mode'], verdict)
                    with self.assertRaisesRegex(ValueError, 'VERDICT_MODE'):
                        receipts.receipt('accepted', event, env | {'VERDICT_MODE': 'invalid'})
                    self.assertNotIn('verdict_mode', receipts.receipt('accepted', event, env | {'VERDICT_MODE': ''}))

    def test_workflow_publishes_the_same_digest_as_the_lander(self):
        text = (ROOT / '.github/workflows/authoritative.yml').read_text()
        report = text.split('  report:\n', 1)[1].split('  verdict-comment:\n', 1)[0]
        prepare = text.split('id: prepare\n', 1)[1].split('      - name:', 1)[0]
        self.assertNotIn('DESK_ENABLED', prepare)
        for field in ('unit', 'path', 'sha256', 'statement_sha256'):
            self.assertIn(field + '=', prepare)
        for wire in ("steps.kernel.outputs.verdict_mode", "needs.judge.outputs.verdict_mode", "intake/verdict-mode"):
            self.assertIn(wire, text)
        script = report.split('run: |\n', 1)[1]
        env = dict(os.environ, GITHUB_REPOSITORY='Example/Proofs', GITHUB_RUN_ID='5', GITHUB_RUN_ATTEMPT='2',
                   GITHUB_SERVER_URL='https://github.com', PR='31', BASE='b' * 40, HEAD='c' * 40,
                   TARGET='main', RESULT='success', ACCEPTED='true', DESK_ENABLED='true', DELIVERY='success',
                   PROOF_PATH='lean/PEqualBQP/Outside/L_t_1.lean', PROOF_SHA256='d' * 64,
                   GITHUB_STEP_SUMMARY=os.devnull, STATUS_CONTEXT='PEqualBQP / Lean kernel')
        env['LIVE'] = json.dumps(dict(state='open', base=dict(ref='main', sha=env['BASE']), head=dict(sha=env['HEAD'])))
        stub = 'gh() { if [[ "$2" == */pulls/* ]]; then echo "$LIVE"; else printf "%s\\n" "$@"; fi; }\n'
        output = subprocess.check_output(['bash', '-e', '-c', stub + script], env=env, text=True)
        digest = hashlib.sha256('\n'.join(['example/proofs', '31', env['BASE'], env['HEAD'], env['PROOF_PATH'],
                                           env['PROOF_SHA256'], '5', '2']).encode()).hexdigest()[:32]
        witness = subprocess.check_output([sys.executable, '-I', SCRIPTS / 'land_proof.py', 'bind'], env=env, text=True)
        self.assertEqual(witness.strip(), digest)
        self.assertIn('name: Proof ticket ${{ needs.judge.outputs.bind }}', report)
        self.assertIn(f'description=ACCEPTED · pr=#31 · a=2 · bind={digest}\n', output)
        self.assertIn('/actions/runs/5/attempts/2\n', output)
        self.assertIn('state=success', output)


class ForkPreflightTests(unittest.TestCase):
    def test_remote_ownership_and_ancestry(self):
        info = dict(full_name='alice/proofs', fork=True, owner={'login': 'alice'}, parent={'full_name': 'example/proofs'})
        with patch.dict(os.environ, {'PBQP_REPO': 'example/proofs'}), patch.object(client, '_github') as api:
            api.side_effect = lambda endpoint: {'login': 'Alice'} if endpoint == 'user' else info
            with patch.object(client, '_remote_repos', return_value={'example/proofs', 'alice/proofs'}):
                client.check_fork()
                with self.assertRaisesRegex(client.DeskError, 'another account'):
                    client.check_fork('other')
                info['parent']['full_name'] = 'other/proofs'
                with self.assertRaisesRegex(client.DeskError, 'tracking remote'):
                    client.check_fork()
            with patch.object(client, '_remote_repos', return_value={'example/proofs'}):
                with self.assertRaisesRegex(client.DeskError, 'git remote add fork https://github.com/Alice/proofs.git'):
                    client.check_fork()

    def test_next_and_take_before_lease_and_explicit_overrides(self):
        env = dict(PBQP_DESK_URL='https://desk.onemorebench.com', PBQP_REPO='example/proofs')
        with patch.dict(os.environ, env), patch.object(client, 'check_fork', side_effect=client.DeskError('fork')), patch.object(
                client, 'take') as take:
            for argv in (['next'], ['take', 'L-end-8']):
                with self.assertRaisesRegex(client.DeskError, 'fork'):
                    client.main(argv)
                for flag in ('--same-repo', '--allow-no-fork'):
                    client.main([*argv, flag])
            self.assertEqual(take.call_count, 4)
            self.assertLess((ROOT / 'tools/install-pbqp.sh').read_text().index('pbqp.sh" login --check-fork'),
                            (ROOT / 'tools/install-pbqp.sh').read_text().index('Next steps:'))


class DeployTests(unittest.TestCase):
    sha = 'a' * 40

    def invoke(self, directory, *extra, env=None):
        return subprocess.run(['bash', ROOT / 'deploy/update-desk.sh', self.sha, '--deploy-dir', directory,
                               '--proofs-root', directory, '--backup-dir', directory, *extra],
                              capture_output=True, text=True, env=env)

    def test_revision_refusal_and_dry_run_leave_files_untouched(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            envfile = root / '.proof-desk.env'
            envfile.write_bytes(b'PBQP_CHECKOUT=previous\n')
            wrapper = root / 'proof_desk_service.py'
            wrapper.write_text(f'REVISION = "{"b" * 40}"\n')
            result = self.invoke(tmp)
            self.assertEqual(result.returncode, 1)
            self.assertIn('REVISION', result.stderr)
            wrapper.write_text(f'REVISION = "{self.sha}"\n')
            result = self.invoke(tmp, '--dry-run')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('[dry-run]', result.stdout)
            self.assertEqual(set(root.iterdir()), {wrapper, envfile})
            self.assertEqual(envfile.read_bytes(), b'PBQP_CHECKOUT=previous\n')

    def test_pinned_host_restores_the_running_wrapper_with_its_checkout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / 'proofs-old'
            new = root / ('proofs-' + self.sha[:7])
            for checkout in (old, new):
                (checkout / '.git').mkdir(parents=True)
            pin = root / 'proof_desk_service.py'
            pin.write_text(f'REVISION = "{self.sha}"\n')
            previous_pin = f'REVISION = "{"b" * 40}"\n'
            (root / 'active.py').write_text(previous_pin)
            original_env = f'PBQP_CHECKOUT={old}\n'
            (root / '.proof-desk.env').write_text(original_env)
            state_dir = root / 'state-vol'
            state_dir.mkdir()
            mounts = [
                dict(Source=str(pin), Destination='/service.py'),
                dict(Source=str(old), Destination='/repo'),
                dict(Source=str(state_dir), Destination='/var/lib/pequalbqp'),
            ]
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'], STATE=tmp,
                       STATE_VOL=str(state_dir), MOUNTS=json.dumps(mounts), NEW=self.sha, OLD='b' * 40)
            scripts = {
                'git': 'case "$2" in */proofs-old) echo "$OLD" ;; *) echo "$NEW" ;; esac',
                'docker': '''case "$*" in
  *" ps -q "*) echo cid ;;
  inspect*) echo "$MOUNTS" ;;
  *" cat /service.py") cat "$STATE/active.py" ;;
  *" backup /var/lib/pequalbqp/"*)
    for arg in "$@"; do b="$arg"; done
    printf 'sqlite-backup' > "$STATE_VOL/${b##*/}" ;;
  *" up "*) grep -q "$OLD" "$STATE/proof_desk_service.py" || exit 1 ;;
esac''',
                'curl': 'grep -q proofs-old "$STATE/.proof-desk.env"',
            }
            for name, body in scripts.items():
                exe = root / name
                exe.write_text('#!/bin/sh\n' + body + '\n')
                exe.chmod(0o700)
            result = self.invoke(tmp, env=env)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('restored and /desk/stats verified', result.stderr)
            self.assertEqual(pin.read_text(), previous_pin)
            self.assertEqual((root / '.proof-desk.env').read_text(), original_env)

    def test_config_restart_and_health_failure_restore_the_previous_service(self):
        for stage in ('config', 'up', 'health'):
            with self.subTest(stage=stage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                target = root / ('proofs-' + self.sha[:7])
                (target / '.git').mkdir(parents=True)
                original = b'PBQP_CHECKOUT=previous\nOTHER="unchanged"\n'
                (root / '.proof-desk.env').write_bytes(original)
                (root / 'state').mkdir()
                for name, script in {
                    'git': 'echo "$COMMIT_FIXTURE"',
                    'docker': '''case " $* " in
  *" backup /var/lib/pequalbqp/"*)
    for arg in "$@"; do b="$arg"; done
    printf 'sqlite-backup' > "$STATE/state/${b##*/}"
    exit 0 ;;
  *" config "*) op=config ;; *" up "*) op=up ;; *) exit 0 ;; esac
echo "$op $(head -1 "$STATE/.proof-desk.env")" >> "$STATE/log"
if grep -q proofs- "$STATE/.proof-desk.env" && [ "$FAIL_AT" = "$op" ]; then exit 1; fi''',
                    'curl': '''echo "curl ${*##* } $(head -1 "$STATE/.proof-desk.env")" >> "$STATE/log"
if grep -q proofs- "$STATE/.proof-desk.env" && [ "$FAIL_AT" = health ]; then exit 1; fi''',
                }.items():
                    executable = root / name
                    executable.write_text('#!/bin/sh\n' + script + '\n')
                    executable.chmod(0o700)
                env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'], COMMIT_FIXTURE=self.sha,
                           STATE=tmp, FAIL_AT=stage)
                result = self.invoke(tmp, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('restored and /desk/stats verified', result.stderr)
                self.assertEqual((root / '.proof-desk.env').read_bytes(), original)
                log = (root / 'log').read_text()
                self.assertIn('up PBQP_CHECKOUT=previous', log)
                self.assertIn('/desk/stats PBQP_CHECKOUT=previous', log)
                self.assertFalse(list(root.glob('.proof-desk-rollout.*')))


if __name__ == '__main__':
    unittest.main()
