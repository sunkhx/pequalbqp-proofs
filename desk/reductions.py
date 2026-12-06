"""Derive the bounded research graph from matched Git and kernel observations in merge order."""

from collections import defaultdict
from pathlib import PurePosixPath

from . import frozen

SCHEMA = """CREATE TABLE IF NOT EXISTS compositions (
 plan TEXT NOT NULL, revision TEXT NOT NULL, run_id INTEGER NOT NULL, proof_sha256 TEXT NOT NULL,
 PRIMARY KEY(plan,revision,run_id,proof_sha256)
);"""


def check_evidence(evidence):
    if not isinstance(evidence, dict) or set(evidence) != {
        "environment",
        "imports",
        "children",
        "statement",
        "practice_only",
    }:
        return False
    kids = evidence["children"]
    return (
        isinstance(evidence["statement"], str)
        and bool(evidence["statement"])
        and type(evidence["practice_only"]) is bool
        and isinstance(evidence["environment"], str)
        and frozen.HEX.fullmatch(evidence["environment"])
        and isinstance(evidence["imports"], list)
        and all(isinstance(i, str) for i in evidence["imports"])
        and isinstance(kids, list)
        and 2 <= len(kids) <= 4
        and all(map(frozen.valid_text, kids))
        and len(set(kids)) == len(kids)
    )


def input_ref(a, m):
    return {k: a[k] for k in ("pr", "head", "base", "path", "sha256", "unit")} | {"merge_sha": m["merge_sha"]}


def module(path):
    return ".".join(PurePosixPath(path).with_suffix("").parts[1:])


def composition(plan, statement):
    name = "C_" + frozen.fingerprint(plan)
    modules = [module(row["path"]) for row in plan["inputs"]]
    imports = "".join(f"import {m}\n" for m in modules)
    source = f"{imports}\ntheorem PEqualBQP.Outside.{name} : ({statement}) :=\n  @{' '.join(modules)}\n"
    return frozen.OUTSIDE + name + ".lean", source.encode()


class Study:
    def __init__(self, pairs, units, env, certificates):
        self.children, self.origins, self.ready, self.closed = {}, defaultdict(list), {}, {}
        self.surplus, self.retired = set(), set()
        self.earned, self.admitted, self.archived = set(), {}, {}
        direct, paths, cuts, current = {}, set(), defaultdict(dict), set()
        support, finished_versions = defaultdict(set), {}
        for a, m, _ in pairs:
            uid, path = a["unit"], a["path"]
            if path in paths:
                continue
            paths.add(path)
            if not path.startswith(frozen.OUTSIDE + "R_"):
                direct[uid] = (a, m)
                continue
            evidence = a.get("reduction")
            if not evidence or a["statement_sha256"] != frozen.sha(evidence["statement"].encode()):
                continue
            version = (
                uid,
                a["statement_sha256"],
                evidence["environment"],
                tuple(sorted(set(evidence['imports']))),
                evidence["practice_only"],
            )
            parent = units.get(uid)
            if (
                parent
                and parent.get("reductions")
                and parent["kind"] == "prove"
                and parent["statement"] == evidence["statement"]
                and set(parent['imports']) == set(evidence['imports'])
                and env == evidence["environment"]
                and bool(parent.get("practice_only")) == evidence["practice_only"]
            ):
                current.add(version)
            kids = [
                frozen.child(s, evidence["imports"], evidence["environment"], evidence["practice_only"])
                for s in evidence["children"]
            ]
            signature = tuple(sorted(k["id"] for k in kids))
            same_author = any(
                previous["actor_id"] == m["actor_id"] for _, previous, _ in cuts[version].values()
            )
            if uid in direct or same_author or signature in cuts[version] or len(cuts[version]) >= 3:
                self.surplus.add(a["pr"])
                continue
            cuts[version][signature] = (a, m, kids)
            for k in kids:
                self.admitted[k["id"]] = k
                support[k['id']].add(version)
                if version not in current:
                    continue
                self.children[k["id"]] = k
                self.origins[k["id"]].append(
                    dict(parent=uid, path=path, sha256=a["sha256"], goal=a["statement_sha256"])
                )

        self.completion = {}
        for version, alternatives in cuts.items():
            uid, goal, epoch, _, _ = version
            if uid in direct:
                landed = direct[uid][1]
                finished_versions[version] = (landed['merged_at'], landed['pr'])
            candidates = []
            for cut, merge, kids in alternatives.values():
                inputs = [(cut, merge)]
                for k in kids:
                    proof = direct.get(k["id"])
                    if (
                        not proof
                        or proof[0].get("environment") != k["environment"]
                        or proof[0]["statement_sha256"] != frozen.sha(k["statement"].encode())
                    ):
                        break
                    inputs.append(proof)
                else:
                    plan = dict(
                        parent=uid,
                        goal=cut["statement_sha256"],
                        environment=epoch,
                        inputs=[input_ref(a, m) for a, m in inputs],
                    )
                    key = frozen.fingerprint(plan)
                    last = max((m["merged_at"], m["pr"]) for _, m in inputs)
                    order = (last, merge["merged_at"], merge["pr"])
                    if uid in direct and (direct[uid][1]["merged_at"], direct[uid][1]["pr"]) <= last:
                        continue
                    candidates.append((order, key, plan, inputs))
            for order, key, plan, inputs in sorted(candidates):
                cut = inputs[0][0]
                proof_hash = frozen.sha(composition(plan, cut["reduction"]["statement"])[1])
                cert = certificates.get((key, proof_hash))
                if cert:
                    self.earned.add(cut["pr"])
                    finished_versions[version] = order[0]
                    self.completion[(uid, goal, epoch)] = order[0]
                    record = dict(
                        plan=key,
                        revision=cert["revision"],
                        run_id=cert["run_id"],
                        proof_sha256=proof_hash,
                        **plan,
                        authors=[
                            dict(pr=m["pr"], actor_id=m["actor_id"], login=m["login"]) for _, m in inputs
                        ],
                    )
                    if version in current:
                        self.closed[uid] = record
                    else:
                        self.archived[key] = record
                    break
                if version in current:
                    self.ready[key] = plan
        self.unneeded_after = {
            uid: max(finished_versions[v] for v in versions)
            for uid, versions in support.items() if versions <= finished_versions.keys()
        }
        for uid, origins in self.origins.items():
            if uid not in direct and all(
                o["parent"] in direct or o["parent"] in self.closed for o in origins
            ):
                self.retired.add(uid)
