#!/usr/bin/env python3
"""Analyse a CloudNativePG cluster, conclude a next action, optionally apply it.

    cnpg-repair.py CLUSTER [-n NAMESPACE]            # analyse only (default)
    cnpg-repair.py CLUSTER [-n NAMESPACE] --apply    # delete a diverged replica

Conclusions:
  none         all instances are ready
  rebuild      one replica has diverged: delete its pod and volumes, CNPG
               clones a new one
  investigate  anything else; this script will not touch the cluster

--apply is PERMANENT: writes that exist only on the replica's diverged
timeline are lost. It asks for the instance name on a terminal first.

Exit code: 0 nothing to do or rebuilt, 1 error or aborted,
2 action needed (analysis only).
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

CLUSTER = "clusters.postgresql.cnpg.io"
BACKUP = "backups.postgresql.cnpg.io"
FENCE = "cnpg.io/fencedInstances"
DIVERGED = "Instances diverged from the current primary's timeline:"
MAX_BACKUP_AGE = timedelta(hours=26)


class Oc:
    def __init__(self, namespace, context=None):
        self.base = ["oc", "-n", namespace]
        if context:
            self.base += ["--context", context]

    def run(self, *args):
        return subprocess.run(
            [*self.base, *args], check=True, capture_output=True, text=True, timeout=120
        ).stdout

    def json(self, *args):
        return json.loads(self.run("get", *args, "-o", "json"))


def is_ready(pod):
    conditions = pod.get("status", {}).get("conditions", [])
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)


def condition(cluster, kind):
    for c in cluster.get("status", {}).get("conditions", []):
        if c["type"] == kind:
            return c
    return {}


def gather(oc, name):
    cluster = oc.json(CLUSTER, name)
    status = cluster.get("status", {})
    pods = oc.json("pods", "-l", f"cnpg.io/cluster={name},cnpg.io/instanceName")["items"]
    primary = status.get("currentPrimary")

    streaming = None  # None: the primary could not be asked
    try:
        out = oc.run(
            "exec", primary, "-c", "postgres", "--",
            "psql", "-U", "postgres", "-Atc",
            "select application_name from pg_stat_replication where state = 'streaming'",
        )
        streaming = out.split()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as err:
        print(f"warning: cannot query primary {primary}: {err}", file=sys.stderr)

    backups = [
        b["status"]["stoppedAt"]
        for b in oc.json(BACKUP)["items"]
        if b["spec"]["cluster"]["name"] == name
        and b.get("status", {}).get("phase") == "completed"
        and b["status"].get("stoppedAt")
    ]
    return {
        "cluster": cluster,
        "ready": {p["metadata"]["name"]: is_ready(p) for p in pods},
        "streaming": streaming,
        "last_backup": max(backups, default=None),
    }


def diverged_instances(cluster):
    c = condition(cluster, "ReplicasHealthy")
    message = c.get("message", "")
    if c.get("status") != "False" or DIVERGED not in message:
        return []
    return [n.strip() for n in message.split(DIVERGED, 1)[1].split(",") if n.strip()]


def fenced_instances(cluster):
    raw = cluster["metadata"].get("annotations", {}).get(FENCE)
    return json.loads(raw) if raw else []


def backup_is_fresh(facts, now):
    archiving = condition(facts["cluster"], "ContinuousArchiving").get("status") == "True"
    last = facts["last_backup"]
    if not (archiving and last):
        return False
    return now - datetime.fromisoformat(last.replace("Z", "+00:00")) <= MAX_BACKUP_AGE


def conclude(facts, now):
    """Pure decision: return (action, instance, reasons)."""
    cluster = facts["cluster"]
    status = cluster.get("status", {})
    wanted = cluster["spec"]["instances"]
    primary = status.get("currentPrimary")
    ready = facts["ready"]
    unready = sorted(n for n, ok in ready.items() if not ok)
    diverged = diverged_instances(cluster)
    fenced = fenced_instances(cluster)

    def investigate(*why):
        return "investigate", None, list(why)

    if not primary or primary != status.get("targetPrimary"):
        return investigate("no settled primary (failover or switchover in progress?)")
    if not ready.get(primary):
        return investigate(f"primary {primary} is not ready")
    if facts["streaming"] is None:
        return investigate(f"primary {primary} does not answer queries")
    if not unready and not diverged and not fenced:
        if len(ready) == wanted:
            return "none", None, [f"{wanted}/{wanted} instances ready"]
        return investigate(f"only {len(ready)} of {wanted} instance pods exist")
    if len(diverged) > 1:
        return investigate(f"several instances diverged: {', '.join(diverged)}")
    if not diverged:
        return investigate(
            f"not ready: {', '.join(unready) or '-'}; fenced: {', '.join(fenced) or '-'}",
            "no timeline divergence reported, so the data may be fine: read the logs",
        )

    victim = diverged[0]
    if victim == primary:
        return investigate(f"{victim} is the primary")
    others = sorted((set(unready) | set(fenced)) - {victim})
    if others:
        return investigate(f"other instances are unhealthy or fenced too: {', '.join(others)}")

    standbys = sorted(n for n in facts["streaming"] if n != victim and ready.get(n))
    if standbys:
        safety = f"streaming standby: {', '.join(standbys)}"
    elif backup_is_fresh(facts, now):
        safety = f"no standby, but archiving works and last backup is {facts['last_backup']}"
    else:
        return investigate(
            f"{victim} diverged, but there is no streaming standby and no fresh backup"
        )
    return "rebuild", victim, [f"{victim} diverged from {primary}'s timeline", safety]


def instance_pvcs(oc, instance):
    items = oc.json("pvc", "-l", f"cnpg.io/instanceName={instance}")["items"]
    return sorted(p["metadata"]["name"] for p in items)


def rebuild(oc, name, instance, pvcs):
    # Same order as `kubectl cnpg destroy`; unfence last, so the diverged
    # instance is never started again.
    oc.run("delete", "pvc", *pvcs, "--wait=false")
    oc.run("delete", "pod", instance, "--ignore-not-found", "--timeout=90s")
    fenced = fenced_instances(oc.json(CLUSTER, name))
    if instance in fenced:
        rest = [n for n in fenced if n != instance]
        value = f"{FENCE}={json.dumps(rest)}" if rest else f"{FENCE}-"
        oc.run("annotate", CLUSTER, name, value, "--overwrite")


def wait_healthy(oc, name, timeout=900):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cluster = oc.json(CLUSTER, name)
        status = cluster.get("status", {})
        ready, wanted = status.get("readyInstances", 0), cluster["spec"]["instances"]
        print(f"  {ready}/{wanted} ready: {status.get('phase')}", flush=True)
        if ready == wanted:
            return True
        time.sleep(20)
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("cluster")
    parser.add_argument(
        "-n", "--namespace", default="default", help="namespace of the cluster (default: %(default)s)"
    )
    parser.add_argument("--context", help="kubeconfig context (default: current)")
    parser.add_argument("--apply", action="store_true", help="carry out a 'rebuild'")
    args = parser.parse_args(argv)
    oc = Oc(args.namespace, args.context)

    facts = gather(oc, args.cluster)
    action, instance, reasons = conclude(facts, datetime.now(timezone.utc))
    status = facts["cluster"].get("status", {})
    print(f"cluster   {args.namespace}/{args.cluster}")
    print(f"phase     {status.get('phase')} {status.get('phaseReason', '')}".rstrip())
    print(f"primary   {status.get('currentPrimary')}")
    for pod, ok in sorted(facts["ready"].items()):
        print(f"instance  {pod} {'ready' if ok else 'NOT ready'}")
    print(f"backup    {facts['last_backup'] or 'none completed'}")
    print(f"action    {action}" + (f" {instance}" if instance else ""))
    for reason in reasons:
        print(f"          - {reason}")

    if action == "none":
        return 0
    if action != "rebuild":
        return 2

    pvcs = instance_pvcs(oc, instance)
    if not pvcs:
        print(f"no PVC labelled for {instance}; not touching anything", file=sys.stderr)
        return 1
    print(f"would delete pod {instance} and PVC {', '.join(pvcs)}")
    if not args.apply:
        print("dry run; repeat with --apply")
        return 2
    if not sys.stdin.isatty():
        print("--apply needs a terminal to confirm", file=sys.stderr)
        return 1
    if input(f"PERMANENT. Type '{instance}' to delete it: ").strip() != instance:
        print("aborted")
        return 1

    # The cluster may have changed while we waited for the confirmation.
    if conclude(gather(oc, args.cluster), datetime.now(timezone.utc))[:2] != (action, instance):
        print("cluster state changed; nothing deleted", file=sys.stderr)
        return 1
    rebuild(oc, args.cluster, instance, pvcs)
    if wait_healthy(oc, args.cluster):
        print("healthy")
        return 0
    print("not healthy after 15 minutes; look at the operator log", file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as err:
        sys.exit(f"{' '.join(err.cmd)}\n{err.stderr.strip()}")
