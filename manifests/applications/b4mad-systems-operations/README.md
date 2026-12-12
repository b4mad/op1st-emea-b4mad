# b4mad-systems-operations

Cluster-side jobs for the `systems-operations` repository (Pulumi IaC for
erd/G/eschoss, the #B4mad Industries site in Bonn).

## agent-pool-reaper

Short-lived Hetzner Cloud VMs for agents and outside-in testing live in a
dedicated Hetzner project, `agent-pool`. The `agent-pool-reaper` CronJob sweeps
that project every 10 minutes and deletes servers that outlived their lease.

> ⚠️ The reaper treats **every** server in the project as disposable. Its token
> must belong to the `agent-pool` project and nothing else.

### Lease contract

Whoever creates a server sets the label `expires-at=<unix seconds>` at creation
time. Recommended extra labels: `owner=<agent or person>`, `purpose=<short slug>`.

A server is deleted when:

| Reason            | Condition                                                        |
|-------------------|------------------------------------------------------------------|
| `expired`         | `expires-at` is in the past                                      |
| `max-ttl`         | older than `MAX_TTL_HOURS` (24), whatever the label says          |
| `no-expiry-label` | no valid `expires-at` and older than `UNLABELED_GRACE_MINUTES` (15) |

Powered-off servers are reaped too: Hetzner bills them until they are deleted.

### Output

One JSON line per server (`action`: `keep`, `would-delete`, `delete`,
`delete-failed`) plus a summary line with `hourlyBurnGross`, the summed gross
hourly price of all servers in the project.

A failed delete (for example a server with delete protection) makes the Job
fail; `CronJobLastSuccessLagging` alerts after 3 hours of failures.

### Token

Secret `hcloud-agent-pool`, key `token`: a read/write API token named
`reaper-nostromo` in the Hetzner project `agent-pool` (ID 17102023).
`hcloud-agent-pool.yaml` is the SealedSecret, `hcloud-agent-pool.enc.yaml` its
SOPS backup. The source of truth is fnox in the `systems-operations` repository
(`HCLOUD_AGENT_POOL_REAPER_TOKEN`).

Rotate: generate a new token in the Hetzner console, update fnox, then from the
`systems-operations` checkout:

```bash
fnox exec -- sh -c 'printf %s "$HCLOUD_AGENT_POOL_REAPER_TOKEN" \
  | oc create secret generic hcloud-agent-pool -n b4mad-systems-operations \
      --dry-run=client -o yaml --from-file=token=/dev/stdin' \
| kubeseal --context nostromo --namespace b4mad-systems-operations \
    --controller-namespace sealed-secrets --format yaml \
  > <op1st-checkout>/manifests/applications/b4mad-systems-operations/hcloud-agent-pool.yaml
```

and refresh the SOPS backup the same way with `sops --encrypt`. Delete the old
token in the console afterwards.

### Going live

The reaper starts in dry-run mode (`DRY_RUN: "true"`). Watch a few runs:
`oc -n b4mad-systems-operations logs job/<latest>`. When the decisions look
right, set `DRY_RUN` to `"false"` in `cronjob-agent-pool-reaper.yaml`.

### Testing locally

`HCLOUD_ENDPOINT` overrides the API base URL, so the script can run against a
mock: `HCLOUD_ENDPOINT=http://127.0.0.1:18080 HCLOUD_TOKEN=t node reaper.mjs`.
