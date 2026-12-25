---
name: gcp-abuse-review
description: >
  Layer 2 skill: investigates and confirms/refutes a Google abuse notification
  (crypto-mining or Gemini/Vertex AI "LLMjacking") for a GCP project. Verifies
  the project number and billing account against real project metadata, then
  checks Compute Engine CPU usage, GKE, Cloud Run, App Engine, Dataflow, and
  Generative AI API abuse, the identity of each VM (service account,
  primitive roles and scopes: what a compromised VM could do), plus audit
  logs for suspicious instance activity and IAM privilege escalation. SCC
  findings are an optional final step. Delegates container lifecycle to
  `gcp-cli-connect`, and reuses the case wrapper and analysis scripts of
  `gcp-security-audit` so every command is kept with its output, SHA-256
  and a timestamped log entry. Trigger for "I got an abuse email about
  crypto mining", "verify this GCP abuse notice", or similar — for any
  GCP project.
argument-hint: "[project id or number] [billing account id] [detection time] [service-account-key-path OR --oauth]"
license: MIT
---

# GCP Abuse Review (Layer 2 — general-purpose, project-agnostic)

A standing, repeatable skill for handling Google's "we detected abusive
activity (crypto mining) in one of your GCP projects" notifications. It does
**not** trust the notification email itself — every claimed detail (project
number, billing account) is cross-checked against live GCP metadata pulled
through an authenticated session, and the actual abuse source is hunted down
across the project's compute-capable surfaces rather than assumed.

Container mechanics (create/reuse/restart, one-time auth) are handled by the
**`gcp-cli-connect`** base skill
(`$env:USERPROFILE\.claude\skills\gcp-cli-connect\SKILL.md`) — read and
follow it, supplying:

1. **Exactly one** auth method, asked of the caller/user up front:
   - `ServiceAccountKeyPath` — a service-account JSON key readable on disk, or
   - `UseOAuthLogin` — interactive `gcloud auth login --no-launch-browser`.
2. `ContainerName` = `abuse-review-<sanitized-project-id>` (e.g.
   `abuse-review-acme-prod`) — **one container per reviewed project**, so
   findings, auth, and mount dirs never bleed across projects/clients.
3. `DataMountPoints` = `@(@{ Host = "$env:TEMP\abuse-review-<project-id>-data"; Container = "/data" })`.

**Never reuse another skill's container name or mount dirs** (e.g. don't
point this at `acme-daemon` or a `secaudit-*` container) — each reviewed
project gets its own isolated container.

## Step 0 — Gather session inputs (ask, don't guess)

Before anything else, confirm with the caller/user, pulling directly from the
notification email text (never from a link in the email):

- **Project number** as stated in the email (required).
- **Billing account ID** as stated in the email (required).
- **Detection time** (date + time + timezone) as stated in the email
  (required) — this anchors every subsequent log/metrics query.
- **Policy violation type** (e.g. `CRYPTO_MINING`) if stated.
- **Project id** to operate against, if the caller already knows which
  project the number maps to; otherwise this skill resolves it in Step 2.
- **Auth method**: service-account key path, or OAuth login as their own
  identity. If neither is clear, ask — never default silently.

## Step 1 — Ensure the per-project container is running

Follow `gcp-cli-connect` Step 1 with:

```powershell
$ProjectId = "<caller-supplied or resolved project id>"
$ContainerName = "abuse-review-$ProjectId"
$DataMountPoints = @(@{ Host = "$env:TEMP\abuse-review-$ProjectId-data"; Container = "/data" })
# ...plus ServiceAccountKeyPath OR UseOAuthLogin, exactly one, per gcp-cli-connect Step 1.
```

## Case folder and command log (mandatory)

An abuse review is evidence that Google, the client or an outside reviewer
may ask to see. Every command of Steps 2–8, and every analysis of its
output, runs through the wrapper bundled with **`gcp-security-audit`** and
lands in a case folder. Read the section "Case folder and command log
(mandatory)" of
`$env:USERPROFILE\.claude\skills\gcp-security-audit\SKILL.md` and follow it
in full (one-line timestamped log entries, parallel execution, failed
commands kept, analysis logged too, evidence never cleaned up). This skill
does not carry its own copy of the wrapper or the scripts.

```powershell
$E    = "$env:USERPROFILE\.claude\skills\gcp-security-audit\scripts\ejecutar.ps1"
$Caso = "$env:TEMP\abuse-review-$ProjectId-data\caso-abuso-<yyyyMMdd>"   # host path, inside the data mount
$C    = "/data/caso-abuso-<yyyyMMdd>"                                    # same folder, inside the container
$PY   = 'PY=$(gcloud info --format="value(basic.python_location)"); "$PY" '

& $E -Caso $Caso -RutaContenedor $C -Contenedor $ContainerName `
     -Titulo "aviso de abuso de Google, proyecto $ProjectId" `
     -Descripcion "Datos del proyecto para compararlos con el aviso" -Salida "proyecto.txt" `
     -Comando "gcloud projects describe $ProjectId --format='value(name,projectId,projectNumber,lifecycleState)'"
```

If the wrapper is not there (`gcp-security-audit` is not installed), stop
and tell the caller rather than falling back to bare `docker exec`.

The `bash` blocks in the steps below are what goes in `-Comando`. The
surfaces of Step 4 and the log queries of Step 5 are independent of each
other: launch them together with `ForEach-Object -Parallel`.

## Step 2 — Confirm the notification is genuine (never trust the email alone)

Cross-check the email's claimed project number and billing account against
live data:

```bash
gcloud projects describe $ProjectId --format="value(name,projectId,projectNumber,lifecycleState)"
gcloud billing projects describe $ProjectId --format="value(billingAccountName,billingEnabled)"
```

- The `projectNumber` returned **must exactly match** the number in the
  email.
- The `billingAccountName` returned **must exactly match** the billing
  account ID in the email.
- If either mismatches, stop — report to the caller that the notification
  does not correspond to the named project, and do not proceed with the rest
  of this skill (it may be a phishing attempt referencing an unrelated
  project, or the caller supplied the wrong project).
- If both match, the notification is confirmed genuine and tied to this
  project's real billing account — proceed to hunt for the actual source.

## Step 3 — Establish the detection-time window

Convert the email's detection time to UTC and define a review window
spanning at least 2 hours before to 2 hours after (wider if the first pass
finds nothing), e.g. detection `2026-01-15 03:45:18 PST` → UTC
`2026-01-15T11:45:18Z` → window `2026-01-15T09:45:00Z` to
`2026-01-15T13:45:00Z`.

## Step 4 — Hunt across compute-capable surfaces

Check every surface that could run a miner; don't stop at the first clean
result — rule each one in or out explicitly.

### 4a. Compute Engine instances + CPU utilization (coarse-to-fine)

```bash
gcloud compute instances list --project=$ProjectId --format=json
```

For each instance, pull its `id` and query CPU utilization through the
Monitoring **REST API** (there is no `gcloud monitoring time-series list`
command). Use the bundled `series_monitoring.py`: it asks gcloud for the
token inside its own process, so the token never reaches the host, a
command line or the log, and it retries on 429. Do not build a `curl` call
with a bearer token by hand.

```powershell
& $E -Caso $Caso -RutaContenedor $C -Contenedor $ContainerName `
     -Descripcion "Monitoring: uso de CPU de la instancia <name> en ventanas de 30 min" -Salida "mon_cpu_<name>.json" `
     -Comando ($PY + "$C/analisis/series_monitoring.py $ProjectId <window-start> <window-end> 'metric.type=`"compute.googleapis.com/instance/cpu/utilization`" AND resource.labels.instance_id=`"<instance-id>`"' 1800 ALIGN_MEAN")
# then read it per bucket (one value per bucket, so the "sum" is the mean of that bucket):
& $E ... -Descripcion "Análisis local: uso de CPU por ventana de <name>" -Salida "res_cpu_<name>.txt" `
     -Comando ($PY + "$C/analisis/resumen_series.py $C/evidencia/NNN_mon_cpu_<name>.json --por instance_name --minuto")
```

Several instances: one job per instance, in parallel with
`-ThrottleLimit 4` (Monitoring shares the gcloud client's quota).

Run this **coarse-to-fine** to keep the first pass cheap and only pay for
finer resolution when it's actually needed:

1. **First pass — 30-minute buckets** (`aggregation.alignmentPeriod=1800s`)
   across the full window from Step 3. This is enough to catch a sustained
   mining load (which by nature runs for a long time, not a single short
   burst).
2. **Only if the first pass shows no elevated/sustained CPU** on any
   instance, narrow to **5-minute buckets**
   (`aggregation.alignmentPeriod=300s`) over a tighter window centered on the
   exact detection timestamp (e.g. ±1.5–2 hours) to catch shorter or
   partially-averaged-out spikes the coarser pass could have masked.
3. Do not go finer than 5-minute buckets by default — if still nothing at
   that resolution, treat the instance as ruled out and move on rather than
   drilling to 1-minute granularity, which rarely adds signal for a
   resource-abuse pattern and multiplies query volume across instances.

Flag:
- Sustained CPU at or near 90–100% through (or overlapping) the detection
  window (the classic mining signature) — a single-bucket blip well outside
  the window, or an isolated spike not repeated in the finer pass, is not
  significant.
- If flat/normal utilization across all known instances at both
  granularities, this rules out those VMs as the source — say so explicitly
  rather than leaving it ambiguous.

### 4b. GKE, Cloud Run, App Engine

```bash
gcloud container clusters list --project=$ProjectId --format=json
gcloud run services list --project=$ProjectId --platform=managed --format=json
gcloud app services list --project=$ProjectId --format=json
```

An "API not enabled" / "Apps instance not found" response for any of these
means that surface isn't in use — rule it out. If enabled, check for
workloads/revisions/services created at or shortly before the detection
window.

### 4c. Dataflow jobs

```bash
gcloud dataflow jobs list --project=$ProjectId --region=<region> --format="table(id,name,createTime,state)"
```

Check every region the project uses. Recurring jobs with the same
name/schedule pattern across many prior days (e.g. daily ETL) are normal
business activity — flag only jobs that are new, one-off, unusually
long-running, or launched by a principal other than the expected
Google-managed Dataflow service agent
(`service-<project-number>@dataflow-service-producer-prod.iam.gserviceaccount.com`).

### 4d. Gemini / Generative AI API abuse ("LLMjacking")

Stolen API keys or over-permissioned service-account credentials used to run
large-volume, unauthorized Gemini/Vertex AI requests (reselling stolen model
access, running bulk jobs, or brute-forcing exposed keys) is one of the most
common current abuse patterns against GCP projects, alongside crypto mining —
check for it even though the notification named crypto mining specifically,
since the same compromised credential can be used for both.

**First, confirm whether the relevant APIs are even enabled** — don't assume:

```bash
gcloud services list --project=$ProjectId --filter="name:generativelanguage.googleapis.com OR name:aiplatform.googleapis.com" --format="table(config.name,state)"
```

If neither API is enabled, rule this surface out immediately and move on.

**If enabled, check for suspicious usage** around the detection window:

```bash
# API keys and their restrictions — an unrestricted key (no API/HTTP-referrer/IP
# restriction) is a standing risk, doubly so if it can call Gemini.
gcloud services api-keys list --project=$ProjectId --format=json

# Audit-log trail of who/what actually called the API (often empty: Data
# Access logs for these services are off unless someone enabled them):
gcloud logging read 'protoPayload.serviceName="generativelanguage.googleapis.com" OR protoPayload.serviceName="aiplatform.googleapis.com"' --project=$ProjectId --freshness=7d --limit=200 --format=json
```

Request volume, error rate **and the calling credential** come from Cloud
Monitoring, which has them even when there are no Data Access logs. Download
the series with every label and summarize them (same wrapper as 4a):

```powershell
# download (default aligner ALIGN_SUM = calls per bucket)
-Comando ($PY + "$C/analisis/series_monitoring.py $ProjectId <window-start> <window-end> 'metric.type=`"serviceruntime.googleapis.com/api/request_count`" AND resource.labels.service=`"aiplatform.googleapis.com`"' 1800")
# summarize: who called, from which location, with which result
-Comando ($PY + "$C/analisis/resumen_series.py $C/evidencia/NNN_<file>.json --por credential_id,location,method,response_code --hora")
```

- `credential_id` is `serviceaccount:<uniqueId>` (match it against
  `gcloud iam service-accounts list --format=json`) or `apikey:<uid>` on
  calls with `protocol=https`. Series with an empty `credential_id` and
  `protocol=internal` are the service's own fan-out of each external call,
  not a second actor — do not report the credential as "unknown" because of
  them, and do not add them to the external call count.
- Token volume and model: `aiplatform.googleapis.com/publisher/online_serving/token_count`
  and `.../model_invocation_count` (labels `model_user_id`, `type`).
- Monitoring never has the source IP. To find it, look for the same
  credential in services that are logged by default (BigQuery Data Access),
  in **every** project where it has roles, in the days before the spike:
  stolen keys are usually tested with a trivial query before being used.
  `resumen_busquedas.py` summarizes those searches per IP, principal and
  user agent.
- A user-managed service account holding `roles/aiplatform.serviceAgent` can
  generate tokens for other service accounts of the project. Check
  `request_count` for `iamcredentials.googleapis.com` in the same window.

Flag:
- A request-volume spike (via the Monitoring metric above) that starts at or
  before the detection time and is well above the project's historical
  baseline — the AI-abuse equivalent of a CPU spike in 4a. Use the same
  coarse-to-fine approach as 4a: 30-minute buckets first, then 5-minute only
  if nothing shows.
- Calls from an unfamiliar principal/API key, an unfamiliar source IP/region,
  or at a volume inconsistent with normal application usage.
- API keys with **no** restrictions (no allowed-API list, no HTTP referrer or
  IP-range restriction) that are able to call the Generative Language or
  Vertex AI API — these are the easiest to steal and abuse from client-side
  code/repos, and are a finding worth reporting even absent confirmed abuse.
- A high proportion of `429`/quota-exceeded responses in the window, which
  can indicate automated key-testing or resale scripts hammering the API.
- If usage is flat/normal and both APIs show no anomalous callers, rule this
  surface out explicitly, same as the other 4x checks.

### 4e. Compute Engine identity: what a compromised VM could do

A VM is a common entry point for both miners and LLMjacking: code running
on it can ask the metadata server for the token of the instance's service
account and use it to create more instances or call Vertex AI. This check
is the same as **check 2c of `gcp-security-audit`** — read that section and
follow its flags and coverage gaps — narrowed to this project and to the
detection window. Run it even when 4a shows flat CPU: the VM may be the way
in while the load runs elsewhere.

**Choose the source — do not ask the user:** if a graph of a scope that
contains this project already exists (built by `gcp-asset-graph` in this
session, or one the user pointed to), take the identity table from it with
`--graph`; otherwise query directly, which is the normal case here. Do not
build a graph just for this.

```powershell
# direct query: reuses the instance list of 4a and the IAM policy of 5b
& $E ... -Descripcion "Política IAM actual de $ProjectId" -Salida "iam_$ProjectId.json" -Comando "gcloud projects get-iam-policy $ProjectId --format=json"
& $E ... -Descripcion "Análisis local: cuenta, roles y scopes de cada instancia" -Salida "roles_primitivos_compute.txt" `
     -Comando ($PY + "$C/analisis/roles_primitivos_compute.py --project $ProjectId --policy $C/evidencia/NNN_iam_$ProjectId.json --instances $C/evidencia/NNN_instancias.json")
# metadata of the instances, values hidden (startup scripts can hold secrets):
& $E ... -Descripcion "Análisis local: metadatos de las instancias (solo nombres de llaves y banderas)" -Salida "metadatos_vm.txt" `
     -Comando ($PY + "$C/analisis/metadatos_vm.py $C/evidencia/NNN_instancias.json")
# with a graph instead of the two analysis inputs above:
#    -Comando ($PY + "$C/analisis/roles_primitivos_compute.py --graph $Grafo/grafo_maestro_auditado.json")
```

Then, for each service account an instance runs as, what that account did
around the detection window (build the command in a single-quoted
here-string: a mis-quoted filter returns zero rows with exit code 0):

```bash
gcloud logging read 'protoPayload.authenticationInfo.principalEmail="<sa-email>" AND timestamp>="<window-start>" AND timestamp<="<window-end>"' --project=$ProjectId --limit=5000 \
  --format='value(logName.basename(),protoPayload.serviceName,protoPayload.methodName,protoPayload.requestMetadata.callerIp)' | sort | uniq -c | sort -rn
# changes to the instances themselves (new SSH keys, startup script, service account swap):
gcloud logging read 'resource.type="gce_instance" AND (protoPayload.methodName:"setMetadata" OR protoPayload.methodName:"setServiceAccount" OR protoPayload.methodName:"setCommonInstanceMetadata")' --project=$ProjectId --freshness=30d --limit=500 \
  --format='value(timestamp,protoPayload.methodName,protoPayload.authenticationInfo.principalEmail,protoPayload.requestMetadata.callerIp,protoPayload.resourceName.basename())'
```

Flag:
- An instance whose account has `roles/owner`/`roles/editor` **and** the
  `cloud-platform` scope: its token can create instances and call Vertex AI,
  so this VM can be the source of either kind of abuse. With narrower
  scopes, state what they still reach (Storage, BigQuery, Compute) and
  whether that includes the abused service — a token limited to Storage and
  logging cannot launch a miner or call Gemini.
- Calls of the VM's account from a `callerIp` that is **not** one of the
  instance's own addresses: the token left the VM.
- Calls of the VM's account to `compute.instances.insert`,
  `aiplatform`/`generativelanguage`, `iam` or `SetIamPolicy` in the window,
  when the workload has no reason to make them. Cross with 4d
  (`credential_id` = `serviceaccount:<uniqueId>` of this account) and 5a.
- `setMetadata`/`setServiceAccount` shortly before the detection time by an
  unfamiliar principal or IP (an SSH key or startup script planted on the
  VM).
- If the account's roles and scopes cannot reach the abused service and its
  activity in the window is only its own routine calls, rule the VMs out as
  the path explicitly.

Coverage gaps: project metadata not readable (`compute.projects.get`), Data
Access logs off for the service involved (no calls logged is then not
"no calls"), and a detection time older than the log retention.

## Step 5 — Audit log review around the detection window

### 5a. Instance/resource create-delete activity

```bash
gcloud logging read 'protoPayload.methodName="v1.compute.instances.insert" OR protoPayload.methodName="beta.compute.instances.insert" OR protoPayload.methodName="v1.compute.instances.delete" OR protoPayload.methodName="beta.compute.instances.delete"' --project=$ProjectId --freshness=7d --limit=200 --format=json
```

Cross-reference each event's timestamp against the detection window and its
`protoPayload.resourceName`/`protoPayload.authenticationInfo.principalEmail`.
Known-benign patterns to recognize and rule out:
- Backup-tool temp instances (e.g. names containing `tmp-backup`) created by
  a backup service account.
- Dataflow `launcher-*`/`*-harness-*` ephemeral worker VMs created/deleted by
  the Dataflow service agent.

Anything else creating/deleting compute resources at the detection time,
especially from an unfamiliar principal, is a strong lead.

### 5b. IAM privilege-escalation history

```bash
gcloud logging read 'protoPayload.methodName="SetIamPolicy"' --project=$ProjectId --freshness=400d --limit=500 --format=json
```

Parse `protoPayload.serviceData.policyDelta.bindingDeltas` for each event and
flag:
- Grants of `roles/owner` or `roles/editor` (or other broad roles) to
  **personal/non-organization email addresses** (e.g. `gmail.com`,
  `outlook.com`) — especially ones not granted by an org-domain admin.
- A grant to a **new** personal account performed by **another** personal
  account that itself recently had access revoked or re-escalated — this
  "revoked then immediately re-escalates and creates a second foothold
  account" pattern is a known compromise signature.
- Compare the current IAM policy (`gcloud projects get-iam-policy $ProjectId
  --format=json`) against this history to confirm which flagged grants are
  still active today.

Note: this step can reveal a real security issue (privilege escalation) that
is worth reporting even if it turns out to be unrelated to the specific
crypto-mining alert — report it as a separate finding, don't conflate the two
unless the evidence directly connects them (e.g. the escalated account
launched the resource identified in Step 4).

## Step 6 — If compute surfaces are clean, broaden the search

If Steps 4–5 show no sustained CPU spike, no new/unfamiliar resource, and no
directly-connected IAM escalation, say so plainly and suggest these
generally-available follow-up checks (run them if the caller wants to
continue rather than assuming the investigation is complete):

- **Service-account key hygiene**: `gcloud iam service-accounts list` +
  `gcloud iam service-accounts keys list` — a leaked long-lived key can be
  used to run mining infrastructure **outside** GCP while still being
  attributed to this project/billing account.
- **VPC Flow Logs** for outbound connections to known mining-pool ports
  (3333, 4444, 5555, 7777, 8080, 14444) or unusual destination ASNs during the
  detection window.
- Confirm whether Google's Trust & Safety may have already
  auto-remediated (terminated) a short-lived resource before it could appear
  in the audit-log freshness window queried.

## Step 7 — Synthesize findings

Report, per surface checked, whether it is **Ruled out** (clean, with the
supporting evidence) or **Flagged** (with timestamp, principal, and resource
detail). Include:
- A one-line legitimacy confirmation (project number + billing account
  match/mismatch, from Step 2).
- The Compute Engine identity table from 4e (instance, public IP, service
  account, its primitive roles, scopes and what they reach), with the
  verdict on whether a VM could have been the path, and whether it came
  from a graph or a direct query.
- Any IAM privilege-escalation finding as a distinct, clearly-labeled section
  even if not proven to be the root cause.
- Concrete next steps for whichever surfaces remain unresolved, including
  whether Step 8 (Security Command Center) is worth running.

Save the report as a file in the case folder, next to
`bitacora_comandos.md`. Every finding and every "ruled out" cites the log
entry numbers that support it, in brackets (`[012, 015]`). Keep what the
evidence shows apart from what is inferred, and list as coverage gaps the
checks that failed or could not be run.

## Step 8 — Security Command Center findings (optional, only if enabled)

**Not every client has Security Command Center (SCC) enabled or licensed**
(the Premium/Enterprise tier required for most threat-detection findings is
an org-level, paid add-on), so treat this as an optional extension rather
than a default part of the review:

- First confirm SCC is actually active for the organization/project before
  relying on it — e.g. `gcloud scc settings describe
  organizations/<org-id>` or attempt `gcloud scc findings list
  <organization-or-source> --filter="..."` and treat a permission/"API not
  enabled"/not-configured error as "SCC not available here", not a check
  failure.
- If SCC **is** available, review findings around the detection window for
  category matches (e.g. `Execution: Crypto Mining`, malware, or anomalous
  IAM findings) and correlate timestamps/resources against Steps 4–5.
- If SCC is **not** available, say so plainly and skip this step — do not
  suggest enabling it as a prerequisite for finishing the review (that's a
  standing recommendation for the caller to consider separately, not a
  blocker here).

## Safety rules

- **Read-only only.** Never run a mutating `gcloud`/`gsutil`/`bq` command
  (create/update/delete/set-iam-policy/revoke/etc.) as part of this review —
  remediation actions (revoking access, deleting resources) require explicit,
  separate caller confirmation and are out of scope for this skill.
- Never print the contents of a service-account key file, OAuth tokens, or
  `gcloud auth print-access-token` output to chat or command output, and
  never put a token in a `-Comando` or a host variable: Monitoring calls go
  through `series_monitoring.py`, which keeps the token inside its process.
- Every command against GCP, and every analysis of its output, runs through
  `gcp-security-audit`'s `scripts\ejecutar.ps1` so it lands in the case
  folder's log. No exceptions for "quick checks".
- One container per reviewed project (`abuse-review-<project-id>`) — never
  share a container, mount dir, or lock dir across two different
  projects/clients.
- If a check fails from missing permissions or a disabled API, report that
  plainly as a coverage gap — do not attempt to self-escalate privileges or
  enable APIs to "fix" the gap.
- Never treat a mismatch found in Step 2 as resolved by proceeding anyway —
  stop and surface it to the caller.
- Clean up scratch files in the project's data mount dir, but never
  anything inside a case folder: commands, evidence and log entries are
  kept as is.
- Never `docker stop`/`docker rm` a per-project container as part of a
  routine review — only recreate it if `docker inspect` shows it's genuinely
  gone.

## Contract for higher layers / callers

Any invocation of this skill must supply:
1. `ProjectId` (or enough info to resolve it) — the GCP project named in the
   abuse notification.
2. The notification's claimed **project number**, **billing account ID**,
   and **detection time** (for Step 0/2/3).
3. **Exactly one** auth method — `ServiceAccountKeyPath` or `UseOAuthLogin`.
4. Optionally, a narrower subset of surfaces (Step 4a–4e) if the caller
   already knows where to look — default is all of them.
