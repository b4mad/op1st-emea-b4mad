# Runbook: a CloudNativePG cluster is broken

For every CNPG Postgres cluster on nostromo. Written 2027-01-01, after several clusters had a replica that
could not rejoin after a failover (operator v1.31.0). Each step says whether it was tried or not.

Three rules:

1. **Find the healthy copy before you delete anything.** The storage class `lvms-vg1` has the reclaim policy
   `Delete`: a deleted volume is gone.
2. **Never delete the primary**, its pod volume or the `Cluster` object to "start clean".
3. One broken replica is not an outage. The database works on the primary, but nothing is left to fail over to.

Replace `NS` (namespace), `CL` (cluster), `PRIMARY` and `REPLICA` (instance pods) in the commands.

## 1. What is broken?

All clusters that are not healthy:

```sh
oc get clusters.postgresql.cnpg.io -A | grep -v 'Cluster in healthy state'
```

The repair script analyses one cluster and changes nothing without `--apply`:

```sh
scripts/cnpg-repair.py CL -n NS
```

| It says | Go to |
| --- | --- |
| `none` | nothing to do |
| `rebuild REPLICA` | [step 3](#3-save-the-data), then [step 4](#4-rebuild-the-replica) |
| `investigate` | [step 2](#2-find-the-cause) |

## 2. Find the cause

Which instance is the primary, and which one is not ready:

```sh
oc get pods -n NS -l cnpg.io/cluster=CL,cnpg.io/instanceName -L cnpg.io/instanceRole
```

Ask the primary. `f` in the first line means that it accepts writes. Each streaming replica is one line; no
line means that no replica follows.

```sh
oc exec -n NS PRIMARY -c postgres -- psql -U postgres -Atc "select pg_is_in_recovery()" \
  -c "select application_name, state from pg_stat_replication"
```

Look for known causes in the log of the instance that is not ready:

```sh
oc logs -n NS REPLICA -c postgres --tail=3000 \
  | grep -o -E 'could not find common ancestor|No space left on device|has already been removed|password authentication failed' \
  | sort | uniq -c
```

| Log | Meaning | What to do |
| --- | --- | --- |
| `could not find common ancestor` | The replica was primary once and has a history of its own. `pg_rewind` cannot bring it back; waiting does not help. | steps 3 and 4 |
| `has already been removed` | The replica is too far behind, the primary no longer has the WAL. | wait if the WAL archive works, else steps 3 and 4 |
| `No space left on device` | The volume is full. | do not delete anything; enlarge `spec.storage.size` in git |
| `password authentication failed` | Usually a secret that changed. | compare the secrets; no rebuild |
| nothing of this | unknown | read the whole log and the operator's (`oc logs -n cnpg-system deploy/cnpg-controller-manager`) |

**Stop and get a second person** when the primary is not ready, when two instances claim to be primary, when
more than one replica is broken, or when a failover is running (`currentPrimary` differs from `targetPrimary`).
This runbook does not cover those cases.

### Do not trust these status lines

Seen on a cluster whose replica had diverged hours before:

- The phase said `Instance Status Extraction Error: HTTP communication issue` and blamed a NetworkPolicy. The
  network was fine.
- `ReplicasHealthy=True`, "No replica has diverged". The operator could not ask the replica, so it did not know.
  `cnpg-repair.py` relies on this condition and therefore says `investigate`, not `rebuild`.
- `ContinuousArchiving=True`, "Continuous archiving is working", on a cluster **without any backup**. Look at
  the configuration instead (step 3).

The log of the replica decides.

## 3. Save the data

Is there a backup, and how old is the newest one?

```sh
oc get clusters.postgresql.cnpg.io CL -n NS -o jsonpath='{.spec.backup}{.spec.plugins}{"\n"}'
oc get backups.postgresql.cnpg.io -n NS --sort-by=.metadata.creationTimestamp | tail -3
```

Without a streaming replica and without a completed backup of the last 26 hours, the primary is the only copy.
**Then make a dump first**, for each database of the application:

```sh
oc exec -n NS PRIMARY -c postgres -- psql -U postgres -Atc \
  "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database where not datistemplate"
umask 077
oc exec -n NS PRIMARY -c postgres -- pg_dump -U postgres -d DATABASE -Fc > CL-DATABASE.dump
```

Check that the dump can be read. It must list the tables, and the number must not be 0:

```sh
oc exec -i -n NS PRIMARY -c postgres -- pg_restore --list < CL-DATABASE.dump | grep -c 'TABLE DATA'
```

It can end with `broken pipe`: `--list` stops reading after the table of contents. That is harmless when the number
is right. To read the whole dump once, and count the rows it holds:

```sh
oc exec -i -n NS PRIMARY -c postgres -- pg_restore --file=- < CL-DATABASE.dump \
  | awk '/^COPY /{t++; c=1; next} /^\\\.$/{c=0; next} c{r++} END{print t " tables, " r " rows"}'
```

With PostGIS the dump has fewer rows than the database: the 8500 rows of `spatial_ref_sys` come with the extension
and are not dumped.

The dump holds all data of the application: keep it off shared disks, and delete it when the cluster is healthy
and has a backup. It does not hold roles and their passwords; `pg_dumpall --globals-only` does.

## 4. Rebuild the replica

> ⚠️ This deletes the volume of the replica. Writes that exist only there are lost for good.

Before you go on, all of this must be true:

- [ ] `PRIMARY` is ready and `pg_is_in_recovery()` is `f`
- [ ] `REPLICA` is not the primary, and it is the only broken instance
- [ ] the log of `REPLICA` shows the cause
- [ ] another replica streams, or there is a fresh backup, or you have a dump that you have checked

**When the script says `rebuild`**, let it do the work. It asks for the name of the instance, checks the cluster
again and waits up to 15 minutes:

```sh
scripts/cnpg-repair.py CL -n NS --apply
```

**When the script says `investigate`, but the log shows `could not find common ancestor`**, do by hand what the
script does, in the same order:

```sh
oc get pvc -n NS -l cnpg.io/instanceName=REPLICA      # only volumes of REPLICA, also a WAL volume
oc delete pvc -n NS -l cnpg.io/instanceName=REPLICA --wait=false
oc delete pod -n NS REPLICA
```

CNPG then clones a new replica from the primary. It gets the next number, so `CL-1` comes back as `CL-3`.
Not tried by hand yet; the script uses the same calls.

## 5. Check

```sh
oc get clusters.postgresql.cnpg.io CL -n NS
scripts/cnpg-repair.py CL -n NS
```

Done when the phase is `Cluster in healthy state`, the script says `none`, and the query of step 2 shows the
replica as `streaming`. If it is not healthy after 15 minutes, read the operator's log.

## 6. So that it is noticed next time

- **Alerts.** The fleet rule `manifests/environments/nostromo/alerting/cnpg-fleet.yaml` covers every cluster, but
  only when it is deployed. The Argo CD Application `environment-nostromo` has no auto-sync: after a merge,
  somebody has to sync it. Check:

  ```sh
  oc get prometheusrule cnpg-fleet -n b4mad-alerting
  ```

- **Metrics.** The rule reads `cnpg_*` metrics, and those need `spec.monitoring.enablePodMonitor: true` or a
  PodMonitor of your own.
- **Backup.** A cluster whose data matters has a `backup` or a backup plugin in its spec, and a
  `ScheduledBackup`.

List what each cluster lacks:

```sh
oc get clusters.postgresql.cnpg.io -A -o json | jq -r '.items[]
  | [.metadata.namespace, .metadata.name,
     "backup=\(.spec.backup != null or ((.spec.plugins // []) | length > 0))",
     "podMonitor=\(.spec.monitoring.enablePodMonitor // false)"] | @tsv'
```
