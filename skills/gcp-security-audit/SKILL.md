---
name: gcp-security-audit
description: >
  Layer 2 skill: client-agnostic, read-only GCP security-posture audit run
  live with gcloud against one project, or every project of a folder or
  organization. Checks IAM over-privilege and service-account key hygiene,
  public exposure (open firewalls, public buckets, Dataproc web UIs),
  Compute Engine identity (default service account, primitive roles, broad
  OAuth scopes), suspicious audit-log
  patterns (metadata-token abuse, spikes of
  SetIamPolicy/SetMetadata/CreateServiceAccountKey) and billing/budget
  posture. Delegates the container to `gcp-cli-connect` (service-account
  key OR OAuth login). A bundled wrapper logs every command in a case
  folder (exact command, output with SHA-256, timestamp); bundled Python
  scripts summarize audit logs and Monitoring series. Produces a markdown
  findings report. Trigger for "run a security audit on project X", "check
  GCP security posture", "periodic GCP audit", "scan this project for
  misconfigurations". For an offline audit over an asset graph, use
  `gcp-security-audit-graph`.
argument-hint: "[project|folder|organization] [id] [service-account-key-path OR --oauth]"
license: MIT
---

# GCP Security Audit (Layer 2 — general-purpose, client-agnostic)

A standing, repeatable security-posture audit skill. Unlike a client-specific
Layer 2 skill (e.g. `acme-gcp-connect`), this one takes the **scope and auth
method as session inputs** every time it's invoked, rather than hardcoding
them — so it works against whichever GCP project, folder or organization the
caller names at the start of a session, using either a service-account key or
the user's own OAuth identity.

Container mechanics (create/reuse/restart, one-time auth) are handled by the
**`gcp-cli-connect`** base skill, in the `gcp-cli-connect` folder next to this
skill's own folder (`$env:USERPROFILE\.claude\skills\gcp-cli-connect\SKILL.md`
on Windows, `$HOME/.claude/skills/gcp-cli-connect/SKILL.md` on macOS) — read
and follow it, supplying:

1. **Exactly one** auth method, asked of the caller/user up front:
   - `ServiceAccountKeyPath` — a service-account JSON key readable on disk, or
   - `UseOAuthLogin` — interactive `gcloud auth login --no-launch-browser`.
2. `ContainerName` = `secaudit-<scope>`, where `<scope>` is the sanitized
   project id, or `folder-<id>` / `org-<id>` (e.g. `secaudit-my-project`,
   `secaudit-folder-123456789012`) — **one container per audited scope**, so
   findings, auth, and mount dirs never bleed across clients.
3. `DataMountPoints` = `@(@{ Host = "$env:TEMP\secaudit-<scope>-data"; Container = "/data" })`.

If the session already has a `gcp-cli-connect` container authenticated for
this same client and scope, reuse it instead of creating another one.
**Never reuse a container name or mount dirs that belong to another client**
(e.g. don't point this at `acme-daemon`).

## Step 0 — Gather session inputs (ask, don't guess)

Before anything else, confirm with the caller/user:

- **Scope** to audit (required): one project id, one folder id or one
  organization id. An id copied from the console URL may be a folder even
  when the user calls it an organization (`?folder=<id>` in the URL): if
  `gcloud organizations describe <id>` is denied, try
  `gcloud resource-manager folders describe <id>` before reporting a
  permission problem.
- **Auth method**: service-account key path, or OAuth login as their own
  identity. If neither is clear, ask — never default silently.
- Confirm the identity being used (SA or OAuth user) is expected to have at
  least read-only visibility into the scope (Viewer, Security Reviewer,
  Logs Viewer roles or equivalent). If a check below fails with a permission
  error, report that plainly as a finding gap — do not attempt to escalate
  or request broader access.

## Step 1 — Ensure the per-scope container is running

Follow `gcp-cli-connect` Step 1 with:

```powershell
$Scope = "<project id, or folder-<id>, or org-<id>>"
$ContainerName = "secaudit-$Scope"
$DataMountPoints = @(@{ Host = "$env:TEMP\secaudit-$Scope-data"; Container = "/data" })
# ...plus ServiceAccountKeyPath OR UseOAuthLogin, exactly one, per gcp-cli-connect Step 1.
```

### Folder or organization scope — resolve the project list first

The checks in Step 2 are per project. For a folder or organization, list
every ACTIVE project under it (all levels, not only direct children) and run
Step 2 once per project, with `$ProjectId` set to each one:

```bash
gcloud asset search-all-resources --scope=folders/<id> \
  --asset-types=cloudresourcemanager.googleapis.com/Project \
  --format='value(additionalAttributes.projectId,state)'
# use --scope=organizations/<id> for an organization
```

Show the list to the user before starting. If it has more than about ten
projects, ask whether to audit all of them or a subset: the per-bucket and
per-service-account calls of 2a/2b multiply by project. A project that fails
with a permission error is a coverage gap in the report, not a reason to
stop. Also read the IAM policy of the folder/organization itself
(`gcloud resource-manager folders get-iam-policy <id>` or
`gcloud organizations get-iam-policy <id>`) and apply the 2a flags to it,
since those bindings are inherited by every project.

### Optional — pivot on an existing asset graph

**Optional, and only when a graph of this same scope already exists** (a
`grafo_maestro_auditado.json` built by `gcp-asset-graph` in this session or
one the user points to). If there is no graph, skip this step and run
Step 2 over the project list as usual: do not build a graph just to pivot,
and do not ask the user for one — building it is their call, through
`gcp-asset-graph`. When the graph exists, the pivot lets it choose where the
live checks go instead of sweeping every project:

```powershell
# $Grafo = container path of the gcp-asset-graph run folder, e.g. /data/folder-<id>-<yyyyMMdd-HHmm>
& $E ... -Descripcion "Pivote sobre el grafo: dónde mirar en vivo" -Salida "pivote.txt" `
     -Comando ($PY + "$C/analisis/pivote_grafo.py --graph $Grafo/grafo_maestro_auditado.json")
```

If you run it, read its output before Step 2 and use it this way:

- **Section 2 (ranked service accounts)** replaces the per-account
  `keys list` of 2a: user-managed keys with their age, primitive roles,
  roles that let an account act as others (`serviceAccountTokenCreator`,
  `serviceAccountUser`, any `*.serviceAgent` role on a user-managed
  account), and AI roles, each with the resource it is set on.
- **Section 5 (where to look live)** is the project list for the log and
  Monitoring checks (2d and any investigation), instead of all projects.
- **Section 3 (`uniqueId` → email)** translates Monitoring's `credential_id`.
- **Section 6 (gaps)** comes first: if it says the IAM of some projects is
  missing from the graph, those projects are not ranked — fix the extraction
  or read their policies live before trusting the ranking.

The pivot ranks what is configured, not what happened: a project absent
from section 5 is lower priority, not clean. Say in the report whether the
pivot was used and, if so, which projects were checked live and which were
only covered by the graph.

When the IAM, firewall, bucket and network questions matter more than logs,
keys and billing, `gcp-asset-graph` + `gcp-security-audit-graph` answer them
for the whole scope from one extraction, and keep a baseline to compare
against later. This skill covers what a graph cannot see: service-account
keys, audit logs, Dataproc and billing.

## Case folder and command log (mandatory)

Every audit or investigation run with this skill leaves a **case folder**
that an outside reviewer can use to reconstruct what was run, when, and with
what result. This is a rule, not an option: from the first command against
GCP, nothing runs through a bare `docker exec`.

The case folder lives inside the scope's data mount, so the container sees
it too (if the user names another host folder for the mount, use that one):

```powershell
$Skill = "$env:USERPROFILE\.claude\skills\gcp-security-audit"
$E     = "$Skill\scripts\ejecutar.ps1"       # the analysis scripts are in scripts\analisis
$Caso  = "$env:TEMP\secaudit-$Scope-data\caso-<short-name>-<yyyyMMdd>"   # host path
$C     = "/data/caso-<short-name>-<yyyyMMdd>"                            # same folder, inside the container
```

`ejecutar.ps1` (PowerShell 7) is the only way commands are run. Per call it:

| File in the case folder | Content |
|---|---|
| `cmds\NNN.sh` | the exact command that ran |
| `evidencia\NNN_<Salida>` and `.err` | stdout and stderr, unmodified |
| `bitacora\NNN.md` | the log entry of that command |
| `bitacora_comandos.md` | header + every entry in number order, regenerated on each call |
| `analisis\*.py` | copy of the bundled analysis scripts, made on the first call |

Each entry's title is `NNN — <start time, UTC> — <one-line description>`,
followed by end time, exit code, output size, SHA-256 and the command.

```powershell
& $E -Caso $Caso -RutaContenedor $C -Contenedor $ContainerName `
     -Titulo "<case title, used once for the log header>" `
     -Descripcion "Política IAM del proyecto <id>" `
     -Salida "iam_<id>.json" `
     -Comando "gcloud projects get-iam-policy <id> --format=json"
```

Rules:

- **One line per command, in the user's language**, saying what it does and
  on what — not why. Keep the time in the title; never edit an entry by hand.
- **Run independent commands in parallel.** Several `docker exec` against
  the same daemon container are fine; the script numbers entries under a
  named mutex. Build a list and fan out:

  ```powershell
  $jobs = foreach ($p in $proyectos) { @{ d = "Política IAM de $p"; s = "iam_$p.json"; c = "gcloud projects get-iam-policy $p --format=json" } }
  $jobs | ForEach-Object -Parallel {
      & $using:E -Caso $using:Caso -RutaContenedor $using:C -Contenedor $using:ContainerName -Descripcion $_.d -Salida $_.s -Comando $_.c
  } -ThrottleLimit 10 | Sort-Object
  ```

  Use `-ThrottleLimit 4` for Cloud Monitoring calls: they share the gcloud
  client's quota and answer 429 when pushed harder.
- **Local analysis is logged too.** Summaries and timelines are produced by
  running a script from `analisis\` through `ejecutar.ps1`, so the derived
  file also gets a number and a hash. Do not analyze evidence with ad-hoc
  host-side one-liners that leave no trace.
- **Failed commands stay in the log** (permission denied, 429, wrong
  filter). They document coverage gaps. Never renumber or delete entries.
- **Evidence is never cleaned up.** The "clean up temp files" rule below
  applies to scratch files outside the case folder only.
- Never route a secret through the log: no key material, no
  `print-access-token` in a `-Comando`. `series_monitoring.py` asks gcloud
  for the token inside its own process and never prints it.
- In PowerShell, variable names are case-insensitive (`$C` and `$c` are the
  same variable): keep `$C` for the container path and do not reuse `$c`
  outside the `$jobs` hashtable keys.

### Bundled analysis scripts

They run inside the container with gcloud's bundled Python (the image has no
`jq`). Call them as a `-Comando`:

```powershell
$PY = 'PY=$(gcloud info --format="value(basic.python_location)"); "$PY" '
& $E ... -Descripcion "Análisis local: línea de tiempo de Admin Activity de <id>" -Salida "tl_activity_<id>.txt" `
     -Comando ($PY + "$C/analisis/linea_tiempo_activity.py $C/evidencia/NNN_log_activity_<id>.json")
```

| Script | Use it for |
|---|---|
| `linea_tiempo_activity.py` | timeline of an Admin Activity log |
| `detalle_entradas.py` | one line per audit-log entry, with key id and delegation chain |
| `resumen_busquedas.py` | summary of CSV log searches per IP, principal and agent |
| `series_monitoring.py` | downloading Cloud Monitoring time series (read-only) |
| `resumen_series.py` | totals and time tables of those series |
| `pivote_grafo.py` | the optional pivot on an asset graph (Step 1) |
| `roles_primitivos_compute.py` | check 2c, with or without a graph |
| `metadatos_vm.py` | VM and project metadata without their values (check 2c) |
| `access_transparency.py` | accesses by Google staff (Access Transparency log) |

The arguments, input and output of each script, the CSV format
`resumen_busquedas.py` expects, and two Cloud Monitoring facts that help
when the audit turns into an investigation are in
[references/analysis-scripts.md](references/analysis-scripts.md). Read it
before running a script whose arguments are not shown in this file.

If a script needs a change for the case at hand, edit the copy in the case
folder, not the one in the skill, and say so in the report.

## Step 2 — Run the standard read-only audit checks

All checks are **read-only** (`list`/`get`/`read`/`describe` only). Never run
a mutating command in this skill. Run each category **through
`ejecutar.ps1`**, capturing JSON for parsing; note and continue past any
single check that errors (e.g. missing permission, API not enabled) rather
than aborting the whole audit. The commands below are what goes in
`-Comando`.

### 2a. IAM over-privilege & service-account key hygiene

```bash
gcloud projects get-iam-policy $ProjectId --format=json
gcloud iam service-accounts list --project=$ProjectId --format=json
# for each service account email found:
gcloud iam service-accounts keys list --iam-account=<sa-email> --project=$ProjectId --format=json
```

**Primitive roles in use — always report, even when nothing is flagged.**
From the policy of each project (and of the folder/organization, when that
is the scope), list every binding whose role is `roles/owner`,
`roles/editor` or `roles/viewer`: role, resource it is set on (project,
folder or organization id), member class (user, group, serviceAccount,
domain) and member. This inventory goes in the report as its own table; if
there are none, say so explicitly. "In use" means assigned — the policy does
not show whether the permission is exercised. When the user asks whether a
role is really used, that is a separate read-only query to IAM Recommender
per project (`gcloud recommender insights list
--insight-type=google.iam.policy.Insight --location=global`); report it as
not checked unless it was run.

Flag:
- Primitive roles (`roles/owner`, `roles/editor`) bound directly to
  individual user accounts (not groups) — over-broad and hard to audit.
- Primitive roles (`roles/owner`, `roles/editor`) bound to service accounts —
  whoever obtains that account's token acts on the whole resource.
- Bindings granting external/non-organization domains access.
- `USER_MANAGED` service-account keys, especially ones with `validAfterTime`
  older than ~90 days (long-lived keys are a standing credential-theft risk).

### 2b. Public exposure — firewalls, buckets, exposed cluster web UIs

```bash
gcloud compute firewall-rules list --project=$ProjectId --format=json
gcloud storage buckets list --project=$ProjectId --format=json
# for each bucket:
gcloud storage buckets get-iam-policy gs://<bucket> --format=json
gcloud dataproc clusters list --project=$ProjectId --format=json --region=<region or - for all>
```

Flag:
- Firewall rules with `sourceRanges` containing `0.0.0.0/0` allowing
  sensitive ports — especially Hadoop/Dataproc/dev ports (8088 YARN RM, 9870
  WebHDFS, 8888 Jupyter, 4040 Spark UI, 18080 History Server) as well as
  standard risk ports (22, 3389).
- Buckets with `allUsers` or `allAuthenticatedUsers` IAM bindings.
- Dataproc clusters with component gateway / web UIs reachable without a
  firewall restriction to trusted ranges only.

### 2c. Compute Engine identity: primitive roles reachable from a VM

A VM is a common way in: whoever runs code on it can ask the metadata
server for the token of the instance's service account. This check answers,
for every instance, **which account it runs as, what that account's roles
are (primitive ones first) and what the scopes let the token reach**. Always
run it and always report it, even when nothing is flagged.

**Choose the source — do not ask the user:**

- **A graph of this same scope already exists** (same rule as the optional
  pivot above: built by `gcp-asset-graph` in this session, or one the user
  pointed to): take it from the graph, one run for the whole scope.

  ```powershell
  & $E ... -Descripcion "Roles primitivos contra Compute Engine sobre el grafo" -Salida "roles_primitivos_compute.txt" `
       -Comando ($PY + "$C/analisis/roles_primitivos_compute.py --graph $Grafo/grafo_maestro_auditado.json")
  ```

  The graph is a snapshot: confirm live only the projects where it shows
  instances (`gcloud compute instances list`), and say the graph's date.
  A current graph also covers instance templates and GKE node pools, but
  **not SSH keys or project metadata** (Cloud Asset Inventory omits them;
  the script prints "no visible"): the metadata commands below stay
  mandatory even with a graph.
- **No graph**: query directly, per project, reusing the policy JSON of 2a.
  Do not build a graph just for this.

  ```powershell
  & $E ... -Descripcion "Instancias de <id>" -Salida "instancias_<id>.json" -Comando "gcloud compute instances list --project=<id> --format=json"
  & $E ... -Descripcion "Roles primitivos contra Compute Engine en <id>" -Salida "roles_primitivos_compute_<id>.txt" `
       -Comando ($PY + "$C/analisis/roles_primitivos_compute.py --project <id> --policy $C/evidencia/NNN_iam_<id>.json --instances $C/evidencia/NNN_instancias_<id>.json")
  ```

Then, live and only for projects that have instances or a default Compute
SA with a primitive role (the graph cannot answer these):

```bash
# instance metadata, values hidden (startup scripts can hold secrets):
gcloud compute instances list --project=<id> --format=json > $C/evidencia/... ; metadatos_vm.py <that file>
# project metadata (OS Login, project-wide SSH keys); needs compute.projects.get:
gcloud compute project-info describe --project=<id> --format=json | metadatos_vm.py
# other workloads that run as the default Compute SA with no scope limit:
gcloud compute instance-templates list / container clusters list / dataproc clusters list --region=<r> /
gcloud dataflow jobs list --status=active / composer environments list --locations=<r> / workbench instances list --location=-
# what the VM's account actually did (30 days), grouped by log, service, method and caller IP:
gcloud logging read 'protoPayload.authenticationInfo.principalEmail="<sa-email>"' --project=<id> --freshness=30d --limit=5000 \
  --format='value(logName.basename(),protoPayload.serviceName,protoPayload.methodName,protoPayload.requestMetadata.callerIp)' | sort | uniq -c | sort -rn
```

Never print metadata values with `--format=json` straight to the evidence
summary or to chat; pass them through `metadatos_vm.py`. Build the
`logging read` command in a single-quoted here-string so the inner double
quotes reach bash unescaped — a mis-quoted filter returns zero rows with
exit code 0.

Flag:
- **High** — an instance on the **default** Compute SA
  (`<number>-compute@developer.gserviceaccount.com`) or any SA with
  `roles/owner`/`roles/editor`, **and** the `cloud-platform` scope: any
  process that reaches the metadata server acts on the whole project.
- **High/Medium** — same account with a primitive role but narrower scopes:
  state exactly what the scopes still reach (e.g. `devstorage.full_control`
  = read, modify and delete every bucket the role covers;
  `devstorage.read_only` = read them) and name the buckets. Raise it when
  the instance has a public IP and a firewall rule open to `0.0.0.0/0`
  (cross with 2b).
- **Medium** — a default Compute SA holding `roles/editor` in a project
  with no instances: latent, every new VM, and any GKE/Dataproc/Dataflow/
  Composer/Workbench workload, inherits it without scope limits.
- **Low** — SSH keys in instance or project metadata instead of OS Login,
  Secure Boot off, serial port enabled.
- Calls of the VM's account from an IP that is not the instance's own, or to
  services outside its scopes' purpose, are a lead for 2d, not a finding by
  themselves.

Coverage gaps to state as gaps: project metadata not readable, regions not
queried for Dataproc/Composer, projects whose logs were not read, and
whether the role is exercised (IAM Recommender, see 2a).

### 2d. Suspicious audit-log patterns (last 30 days)

```bash
gcloud logging read 'protoPayload.methodName="SetIamPolicy" OR protoPayload.methodName="v1.compute.instances.setMetadata" OR protoPayload.methodName="google.iam.admin.v1.CreateServiceAccountKey"' --project=$ProjectId --freshness=30d --format=json --limit=200
```

Flag:
- Any `SetIamPolicy`/`setMetadata`/`CreateServiceAccountKey` call where
  `protoPayload.metadata.firstPartyPrincipal` matches Google's
  `service-<project-number>@compute-system.iam.gserviceaccount.com`
  delegation pattern — this is the specific signature of a caller
  authenticating via the **instance metadata server**, i.e. a VM's own
  stolen token being used, not a human or an external key.
- Unusual spikes or off-hours clustering of these methods.

### 2e. Billing/budget posture

```bash
gcloud billing projects describe $ProjectId --format=json
# if a billing account is linked and accessible:
gcloud billing budgets list --billing-account=<billing-account-id> --format=json
```

Flag:
- No budget/alert configured for the linked billing account.
- (Note: true spend-spike detection needs a BigQuery billing export, which is
  outside a pure read-only `gcloud`-only audit — if absent, note it as a gap
  and recommend enabling it rather than attempting to infer spend directly.)

## Step 3 — Synthesize findings into a report

Produce a markdown report with one section per check category (2a–2e), each
listing concrete findings (with the project each one belongs to, when the
scope is a folder or organization) with severity
(`High`/`Medium`/`Low`/`Info`) and a one-line remediation recommendation.
Include a short executive summary at the top (finding counts by severity),
the "primitive roles in use" table from 2a (role, resource, member class,
member), the "Compute Engine identity" table from 2c (instance, public IP,
service account, its primitive roles, scopes and what they reach, and
whether it came from the graph or a direct query), and note any check that
failed due to permissions/API-not-enabled as an explicit **coverage gap**,
not a clean bill of health. Save the report as a file in the case folder (next to
`bitacora_comandos.md`) rather than only printing it inline. Every finding
cites the log entry numbers that support it, in brackets (`[023, 037]`), and
the report states how many commands the log holds. Separate what the
evidence shows from what is inferred, and do not state as fact anything no
entry supports.

## Re-running periodically

This skill has no built-in scheduler. To actually run it periodically, either:
- The caller/user re-invokes it manually each time, naming the scope and
  auth method fresh each session, or
- A separate scheduled Workflow (outside this skill's scope) can be set up
  to invoke it automatically — only do this if the caller explicitly asks for
  it, since it means unattended, recurring access to the target scope.

## Safety rules

- **Read-only only.** Never run a mutating `gcloud`/`gsutil`/`bq` command
  (create/update/delete/set-iam-policy/etc.) as part of this audit.
- Never print the contents of a service-account key file, OAuth tokens, or
  `gcloud auth print-access-token` output to chat or command output.
- One container per audited scope (`secaudit-<scope>`) — never share a
  container, mount dir, or lock dir across two different clients.
- If a check fails from missing permissions or a disabled API, report that
  plainly as a coverage gap in the findings — do not attempt to self-escalate
  privileges or enable APIs to "fix" the gap.
- If the caller hasn't specified a scope or auth method, stop and ask —
  never assume or reuse a previous session's scope by default.
- Every command against GCP, and every analysis of its output, runs through
  `scripts\ejecutar.ps1` so it lands in the case folder's log. No exceptions
  for "quick checks".
- Clean up scratch files in the scope's data mount dir, but never anything
  inside a case folder: commands, evidence and log entries are kept as is.
- Never `docker stop`/`docker rm` a per-scope container as part of a
  routine audit run — only recreate it if `docker inspect` shows it's
  genuinely gone.

## Contract for higher layers / callers

Any invocation of this skill must supply:
1. The scope — one GCP project, folder or organization id (required, no
   default).
2. **Exactly one** auth method — `ServiceAccountKeyPath` or `UseOAuthLogin`.
3. Optionally, a narrower subset of check categories (2a–2e) if the caller
   only wants part of the baseline — default is all five.
