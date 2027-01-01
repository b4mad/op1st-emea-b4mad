# op1st-petah

The ServiceAccount of Petah, the platform engineer agent (pronouns: it/they), on nostromo. Petah reads
the alerts in the Matrix alert room and comments on each. To do that it reads the cluster's events, the
alert rules and the alert routing.

| Object | What |
| --- | --- |
| Namespace `op1st-petah` | holds the ServiceAccount |
| ServiceAccount `petah` | Petah's identity |
| ClusterRole `petah-reader` | `get`, `list`, `watch` on core `events` and on `prometheusrules` and `alertmanagerconfigs` (`monitoring.coreos.com`), nothing else |
| ClusterRoleBinding `petah-reader` | binds the role to `petah`, in all namespaces |

The Application is in the AppProject `op1st`, not `b4mad`: only `op1st` may create a ClusterRole and
a ClusterRoleBinding.

The role does not let Petah ask Alertmanager or Prometheus which alerts fire. That is their own HTTP
API, behind its own permission.

There is no Deployment yet. Petah's code is in the `petah` repo.

## Run Petah outside the cluster

Use a short-lived token for the ServiceAccount, not your own login:

```sh
export PETAH_KUBE_API=https://api.nostromo.erdgeschoss.b4mad.emea.operate-first.cloud:6443
export PETAH_KUBE_TOKEN=$(oc create token petah -n op1st-petah --duration=8h)
```

## Check the permission

```sh
sa=system:serviceaccount:op1st-petah:petah
oc auth can-i list events -A --as=$sa                                        # yes
oc auth can-i list prometheusrules.monitoring.coreos.com -A --as=$sa         # yes
oc auth can-i list alertmanagerconfigs.monitoring.coreos.com -A --as=$sa     # yes
oc auth can-i list pods -A --as=$sa                                          # no
oc auth can-i list secrets -A --as=$sa                                       # no
oc auth can-i create events -n default --as=$sa                              # no
```
