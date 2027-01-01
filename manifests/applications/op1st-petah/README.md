# op1st-petah

The ServiceAccount of Petah, the platform engineer agent, on nostromo. Petah reads the alerts in the
Matrix alert room and comments on each; to do that he reads the cluster's events.

| Object | What |
| --- | --- |
| Namespace `op1st-petah` | holds the ServiceAccount |
| ServiceAccount `petah` | Petah's identity |
| ClusterRole `petah-events-reader` | `get`, `list`, `watch` on core `events`, nothing else |
| ClusterRoleBinding `petah-events-reader` | binds the role to `petah`, in all namespaces |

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

```sh
oc auth can-i list events -A --as=system:serviceaccount:op1st-petah:petah            # yes
oc auth can-i list pods -A --as=system:serviceaccount:op1st-petah:petah              # no
oc auth can-i create events -n default --as=system:serviceaccount:op1st-petah:petah  # no
```
