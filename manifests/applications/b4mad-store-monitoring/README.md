# b4mad-store-monitoring

SNMP monitoring for **store-1**, the Synology NAS (`10.144.8.24`, VLAN 8 basement) that
holds the forge's off-site borg repo (`b4mad-forgejo/offsite-cronjob.yaml`). It was the one
system in the backup chain with no metrics; free space on it was only visible by logging in.

```
store-1 :161/udp  <--SNMPv3--  snmp-exporter (pinned to bridge)  <--/snmp?target=...--  user-workload Prometheus
```

Alerts (`monitoring.yaml`): unreachable, volume < 20% / < 10% free, predicted full in
14 days, RAID / disk / system / power not normal.

## Before this app can work (manual, in this order)

1. **DSM: enable SNMP.** Control Panel -> Terminal & SNMP -> SNMP -> enable **SNMPv3**
   only (leave v1/v2c off). Create a dedicated read-only user, e.g. `prometheus`, with
   SHA authentication and AES privacy, and two **different** passwords of at least 8
   characters.
2. **Firewall: allow UDP/161.** `docs/network/inventory.yaml` (Systems repo) records the
   only custom rule as `192.168.0.148 -> 10.144.8.24:22`. Add `192.168.0.148 -> 10.144.8.24
   udp/161` in UniFi. This is why the exporter has a `nodeSelector` on `bridge`.
3. **Create `Secret/snmp-store-1`** in namespace `b4mad-store-monitoring`, SOPS + SealedSecret
   like the other apps (see `b4mad-forgejo/offsite-borg-secret.enc.yaml`):

   ```yaml
   apiVersion: v1
   kind: Secret
   metadata: {name: snmp-store-1, namespace: b4mad-store-monitoring}
   type: Opaque
   stringData:
     username: prometheus
     auth-password: <SHA password>
     priv-password: <AES password>
   ```

   Then add its sealed file to `kustomization.yaml` `resources:`.
4. **Register the Argo CD Application**
   (`op1st-gitops/applications/b4mad-store-monitoring.yaml`, listed in
   `op1st-gitops/kustomization.yaml`). Merge this *after* steps 1-3, or Argo will show the
   app Degraded (the pod cannot start without the Secret).

## Verify

```bash
oc -n b4mad-store-monitoring port-forward svc/snmp-exporter 9116 &
curl -s 'localhost:9116/snmp?module=synology&auth=synology_v3&target=10.144.8.24' | grep -E 'hrstorage|synology_'
```

You should see `hrstorage_size_units{hrStorageDescr="/volume1",...}`. `snmp.yml` is
hand-written (not generator output); the Synology OIDs (`1.3.6.1.4.1.6574`) have not yet been
checked against the live device. If a metric is missing, `snmpwalk` the device and adjust.
Then confirm the alert rules fire by temporarily lowering a threshold, as the
forgejo-pvc-alerts runbook suggests.

## Pitfalls

- `snmp_exporter` expands `${VAR}` in `snmp.yml` only with `--config.expand-environment-variables`
  (set in the Deployment). Never put real credentials in `snmp.yml`.
- `raidFreeSize` / `raidTotalSize` are Counter64 in the MIB; the config declares them as
  `gauge` because they are levels. `hrstorage_*_units` are in allocation units: multiply by
  `hrstorage_allocation_unit_bytes` for bytes.
