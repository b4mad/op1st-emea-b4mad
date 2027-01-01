"""Tests for the decision in scripts/cnpg-repair.py."""

import importlib.util
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "cnpg-repair.py"
spec = importlib.util.spec_from_file_location("cnpg_repair", SCRIPT)
cnpg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cnpg)

NOW = datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)


def facts(diverged=(), fenced=(), unready=(), streaming=("pg-1",), backup="2027-01-01T02:00:00Z"):
    conditions = [{"type": "ContinuousArchiving", "status": "True"}]
    if diverged:
        conditions.append({
            "type": "ReplicasHealthy",
            "status": "False",
            "message": f"{cnpg.DIVERGED} {', '.join(diverged)}",
        })
    annotations = {cnpg.FENCE: json.dumps(list(fenced))} if fenced else {}
    return {
        "cluster": {
            "metadata": {"annotations": annotations},
            "spec": {"instances": 3},
            "status": {"currentPrimary": "pg-2", "targetPrimary": "pg-2", "conditions": conditions},
        },
        "ready": {n: n not in unready for n in ("pg-1", "pg-2", "pg-3")},
        "streaming": None if streaming is None else list(streaming),
        "last_backup": backup,
    }


class ConcludeTest(unittest.TestCase):
    def action(self, **kwargs):
        return cnpg.conclude(facts(**kwargs), NOW)[:2]

    def test_healthy(self):
        self.assertEqual(self.action(streaming=("pg-1", "pg-3")), ("none", None))

    def test_diverged_fenced_replica_is_rebuilt(self):
        got = self.action(diverged=("pg-3",), fenced=("pg-3",), unready=("pg-3",))
        self.assertEqual(got, ("rebuild", "pg-3"))

    def test_unready_without_divergence_is_not_deleted(self):
        self.assertEqual(self.action(unready=("pg-3",))[0], "investigate")

    def test_diverged_primary_is_not_deleted(self):
        self.assertEqual(self.action(diverged=("pg-2",))[0], "investigate")

    def test_second_unhealthy_instance_blocks(self):
        got = self.action(diverged=("pg-3",), unready=("pg-3", "pg-1"))
        self.assertEqual(got[0], "investigate")

    def test_fence_on_all_blocks(self):
        self.assertEqual(self.action(diverged=("pg-3",), fenced=("*",))[0], "investigate")

    def test_silent_primary_blocks(self):
        self.assertEqual(self.action(diverged=("pg-3",), streaming=None)[0], "investigate")

    def test_no_standby_needs_fresh_backup(self):
        kwargs = {"diverged": ("pg-3",), "unready": ("pg-3",), "streaming": ()}
        self.assertEqual(self.action(**kwargs)[0], "rebuild")
        self.assertEqual(
            self.action(backup="2026-12-01T02:00:00Z", **kwargs)[0], "investigate"
        )


class RebuildTest(unittest.TestCase):
    def test_deletes_then_unfences_only_the_victim(self):
        calls = []

        class FakeOc:
            def run(self, *args):
                calls.append(args)

            def json(self, *args):
                return {"metadata": {"annotations": {cnpg.FENCE: '["pg-1", "pg-3"]'}}}

        cnpg.rebuild(FakeOc(), "pg", "pg-3", ["pg-3", "pg-3-wal"])
        self.assertEqual(
            [c[:2] for c in calls],
            [("delete", "pvc"), ("delete", "pod"), ("annotate", cnpg.CLUSTER)],
        )
        self.assertIn(f'{cnpg.FENCE}=["pg-1"]', calls[-1])


if __name__ == "__main__":
    unittest.main()
