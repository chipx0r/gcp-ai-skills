# Bundled analysis scripts

Reference for the scripts in `scripts\analisis` of the `gcp-security-audit`
skill. `ejecutar.ps1` (or `ejecutar.sh` on macOS/Linux) copies them into the
case folder's `analisis\` on its first call. They run inside the container
with gcloud's bundled Python, always as a `-Comando` of `ejecutar.ps1` or a
`--comando` of `ejecutar.sh` (see "Bundled analysis scripts" in `SKILL.md`
for the call pattern). None of them writes to GCP;
`series_monitoring.py` is the only one that calls it.

## Arguments, input and output

| Script | Input | Output |
|---|---|---|
| `linea_tiempo_activity.py <log.json> [--todo]` | Admin Activity log (`gcloud logging read --format=json`) | one line per event: time, principal, method, IP, agent, detail (IAM deltas, key ids, enabled APIs) |
| `detalle_entradas.py <log.json>... [--max N]` | any audit-log JSON | one line per entry, with the service-account key id used, delegation chain, status and a request excerpt |
| `resumen_busquedas.py <evidencia dir> <name pattern> [--detalle]` | CSV searches with columns time, log, principal, IP, agent, service, method | per file: count, first and last time per IP / principal / agent |
| `series_monitoring.py <project> <start> <end> <filter> [align seconds] [aligner, default ALIGN_SUM]` | — (calls Cloud Monitoring `timeSeries.list`, read-only, retries on 429) | JSON with every series and all its labels |
| `resumen_series.py <series.json> [label=value...] [--por l1,l2] [--hora\|--minuto\|--dia]` | output of `series_monitoring.py` | totals per label and a time table per label combination |
| `pivote_grafo.py --graph <grafo.json> [--cruce <file>] [--dias 90] [--apis a,b]` | optional; only when a graph and service-account cross-reference built by `gcp-asset-graph` already exist | where to look live: projects with their enabled APIs, service accounts ranked by risk, `uniqueId` → email table, API keys, coverage gaps |
| `roles_primitivos_compute.py --graph <grafo.json>` or `--project <id> --policy <iam.json> --instances <instances.json>` | check 2c: the graph when one exists, otherwise the project's IAM policy and instance list | per instance: service account, scopes and that account's roles (primitive ones marked); service accounts with a primitive role and who runs as them; who can take over a VM or its account |
| `metadatos_vm.py [<file.json>]` (or stdin) | `gcloud compute instances list --format=json` or `gcloud compute project-info describe --format=json` | metadata key names only, security flags (OS Login, serial port, block-project-ssh-keys), SSH key user names, Shielded VM settings; never the values |
| `access_transparency.py <log.json>...` | Access Transparency log | one line per access by Google staff: reason, location, resource |

## CSV format for `resumen_busquedas.py`

The CSV format `resumen_busquedas.py` expects:

```bash
gcloud logging read '<filter>' --project=<id> --order=asc \
  --format='csv[no-heading](timestamp,logName.basename(),protoPayload.authenticationInfo.principalEmail,protoPayload.requestMetadata.callerIp,protoPayload.requestMetadata.callerSuppliedUserAgent,protoPayload.serviceName,protoPayload.methodName)'
```

## Monitoring facts for an investigation

Two facts worth knowing when the audit turns into an investigation:

- `serviceruntime.googleapis.com/api/request_count` carries a
  `credential_id` label (`serviceaccount:<uniqueId>`) on calls that arrive
  over `protocol=https`. It identifies which credential called an API even
  when that API has no Data Access logs. Series with an empty
  `credential_id` and `protocol=internal` are the service's own fan-out.
- The same metric filtered to `iamcredentials.googleapis.com` shows token
  generation on behalf of other service accounts (impersonation) in
  projects where that service is not audit-logged.
