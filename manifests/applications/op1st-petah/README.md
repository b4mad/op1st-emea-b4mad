# op1st-petah

The ServiceAccount of Petah, the platform engineer agent (pronouns: it/they), on nostromo. Petah reads
the alerts in the Matrix alert room and investigates each: what the alert's rule says, what changed in
the cluster, what the cause is. For that it reads the cluster, and changes nothing.

| Object | What |
| --- | --- |
| Namespace `op1st-petah` | holds the ServiceAccount |
| ServiceAccount `petah` | Petah's identity |
| ClusterRole `petah-reader` | `get`, `list`, `watch` on every resource the cluster serves, except the deny list and every subresource |
| ClusterRoleBinding `petah-reader` | binds the role to `petah`, in all namespaces |
| ClusterRoleBinding `petah-cluster-monitoring-view` | OpenShift's `cluster-monitoring-view`: Petah may query the Thanos querier for metrics and firing alerts |

## What Petah cannot read

- **Pod logs**, and every other subresource: no `exec`, no port-forward, no proxy. The role lists
  top-level resources only.
- **Secrets**, OAuth tokens and clients, MachineConfigs and ControllerConfigs (they carry the pull secret
  and keys), users, identities and groups.

What Petah reads, it sends to its model gateway (opper.ai). ConfigMaps and the spec of every workload of
every tenant are in reach: a value that should have been a Secret and sits in a ConfigMap leaves the
cluster that way.

## `rbac.yaml` is generated

RBAC has no "everything except": a rule can only add. `generate-rbac.sh` asks the cluster which
resources can be listed and writes each one by name, minus the deny list at its top.

```sh
./generate-rbac.sh     # logged in to nostromo
```

Run it again after a new operator or CRD arrives; a resource that is not in the list is invisible to
Petah. Change the deny list in the script, never `rbac.yaml`.

The Application is in the AppProject `op1st`, not `b4mad`: only `op1st` may create a ClusterRole and
a ClusterRoleBinding.

There is no Deployment yet. Petah's code is in the `petah` repo.

## Run Petah outside the cluster

Use a short-lived token for the ServiceAccount, not your own login:

```sh
export PETAH_KUBE_API=https://api.nostromo.erdgeschoss.b4mad.emea.operate-first.cloud:6443
export PETAH_KUBE_TOKEN=$(oc create token petah -n op1st-petah --duration=8h)
```

## Check the permission

Petah checks it itself: `fnox exec -- node main.ts selftest` in the `petah` repo. By hand:

```sh
sa=system:serviceaccount:op1st-petah:petah
oc auth can-i list pods -A --as=$sa                          # yes
oc auth can-i list deployments.apps -A --as=$sa              # yes
oc auth can-i get pods --subresource=log -A --as=$sa         # no
oc auth can-i list secrets -A --as=$sa                       # no
oc auth can-i delete pods -A --as=$sa                        # no
```
