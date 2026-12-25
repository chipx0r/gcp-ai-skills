---
name: gcp-asset-graph
description: >
  Layer 2 skill: builds a "grafo maestro" (normalized asset graph) of any GCP
  organization, folder or project from Cloud Asset Inventory, plus a
  service-account cross-reference of the roles each SA holds. Extracts
  resources and IAM policies (read-only `gcloud asset list` to a mounted
  folder by default; `gcloud asset export` to a caller-supplied GCS bucket
  as an opt-in for very large scopes), then runs the bundled
  `build_graph.py` inside the container to produce
  `grafo_maestro_auditado.json` and `analisis_cruce_service_accounts.json`.
  Scope, asset types, auth and output folder are session inputs. Delegates
  container lifecycle to `gcp-cli-connect` and runs every command through
  the case wrapper of `gcp-security-audit`, which keeps a timestamped
  command log. Works on Windows and macOS. Trigger for "construye el grafo
  maestro de GCP", "grafo de activos de la organización/folder/proyecto X",
  "inventario de GCP con Cloud Asset Inventory", "build a GCP asset graph",
  "cruce de service accounts", or similar.
argument-hint: "[organization|folder|project] [id] [service-account-key-path OR --oauth]"
license: MIT
---

# GCP Asset Graph (Layer 2 — any organization, folder or project)

Extracts a Cloud Asset Inventory snapshot of one scope and turns it into a
single JSON graph that can be queried offline (no GCP credentials needed
once it is built) and compared between dates.

Container mechanics (create/reuse/restart, one-time auth, `docker exec`) are
handled by **`gcp-cli-connect`** — read and follow it. This skill only adds
the extraction commands and `build_graph.py`.

Files in this skill's directory
(`$env:USERPROFILE\.claude\skills\gcp-asset-graph` on Windows,
`$HOME/.claude/skills/gcp-asset-graph` on macOS):

- `scripts/build_graph.py` — normalizer, Python standard library only. Runs
  inside the container with the Python that gcloud bundles.
- `asset-types.txt` — default asset types, one per line.

## Step 0 — Session inputs (ask, don't guess)

- **Scope**: exactly one of `--organization=<id>`, `--folder=<id>` or
  `--project=<id>`. An id copied from the console URL may be a folder even
  when the user calls it an organization (`?folder=<id>` in the URL): if
  `gcloud organizations describe <id>` is denied, try
  `gcloud resource-manager folders describe <id>` before reporting a
  permission problem.
- **Auth**: service-account key path or OAuth login, exactly one, per
  `gcp-cli-connect`.
- **ContainerName**: unique per client (e.g. `assetgraph-<client>`). If the
  session already has a `gcp-cli-connect` container authenticated for this
  same client, reuse it. Never reuse a container or data folder of another
  client.
- **DataMountPoints**: one host folder mounted at `/data`. Ask where; the
  outputs describe the client's infrastructure, so keep them out of shared
  or versioned folders unless the user says otherwise.
- **Asset types**: `asset-types.txt` by default. The caller may pass another
  list. Types without a normalizer keep their full `resource.data`.

The identity needs `cloudasset.assets.listResource` and
`cloudasset.assets.listIamPolicy` on the scope (`roles/cloudasset.viewer`).
On a permission or API-not-enabled error, stop and report it; do not enable
APIs, grant roles or try broader scopes.

## Command log (mandatory)

The run folder is a **case folder**: every command of Steps 1 and 2 runs
through the wrapper bundled with **`gcp-security-audit`**
(`scripts\ejecutar.ps1`, PowerShell 7), which keeps the exact command
(`cmds\NNN.sh`), its unmodified output with SHA-256 (`evidencia\NNN_*`) and
a one-line timestamped entry in `bitacora_comandos.md`. Read the section
"Case folder and command log (mandatory)" of
`$env:USERPROFILE\.claude\skills\gcp-security-audit\SKILL.md` and follow its
rules (one line per command, parallel execution, failed commands kept,
nothing in the folder is cleaned up). This skill carries no copy of the
wrapper.

Consequences for this skill:

- The raw extraction is the wrapper's output, so it lands in
  `evidencia\NNN_cai_resources.json` and `evidencia\NNN_cai_iam_policies.json`
  (not in the root of the run folder).
- `build_graph.py` is copied into the run folder's `analisis\` and run from
  there, so the folder keeps the exact script that built the graph. No
  `docker cp` to `/tmp`.
- The graph and the cross-reference are still written to the root of the run
  folder.

If the wrapper is not there (`gcp-security-audit` not installed) or the host
has no `pwsh`, say so to the user before starting; the plain `bash` snippets
below then run without a log, and the report must state that.

## Step 1 — Extract (default: `asset list`, read-only, no bucket)

Each run goes to its own folder `<scope-kind>-<id>-<yyyyMMdd-HHmm>` under the
data mount, so earlier runs stay available for comparison.

**Windows (PowerShell 7)** — also macOS with `pwsh`, using
`$HOME/.claude/skills/...` paths:

```powershell
$SkillDir = "$env:USERPROFILE\.claude\skills\gcp-asset-graph"
$E        = "$env:USERPROFILE\.claude\skills\gcp-security-audit\scripts\ejecutar.ps1"
$ScopeFlag = "--folder=<id>"            # or --organization=<id> / --project=<id>
$Run   = "folder-<id>-$(Get-Date -Format 'yyyyMMdd-HHmm')"
$Caso  = "<host folder mounted at /data>\$Run"      # host path of the run folder
$RunDir = "/data/$Run"                               # same folder, inside the container
$types = (Get-Content "$SkillDir\asset-types.txt" | Where-Object { $_.Trim() }) -join ','

# The two extractions are independent: run them at the same time.
$jobs = @(
  @{ d = "Inventario de recursos de $ScopeFlag (Cloud Asset Inventory)"; s = "cai_resources.json";    c = "gcloud asset list $ScopeFlag --content-type=resource --asset-types=$types --page-size=1000 --format=json" },
  @{ d = "Políticas IAM de todos los recursos de $ScopeFlag (Cloud Asset Inventory)"; s = "cai_iam_policies.json"; c = "gcloud asset list $ScopeFlag --content-type=iam-policy --page-size=1000 --format=json" }
)
$jobs | ForEach-Object -Parallel {
    & $using:E -Caso $using:Caso -RutaContenedor $using:RunDir -Contenedor $using:ContainerName -Titulo "grafo de activos, $using:ScopeFlag" -Descripcion $_.d -Salida $_.s -Comando $_.c
} -ThrottleLimit 2 | Sort-Object
```

Each line printed is `NNN rc=<exit code> bytes=<n> err=<n> <file>`.

**macOS (bash/zsh) without `pwsh`** — no command log:

```bash
SKILL_DIR="$HOME/.claude/skills/gcp-asset-graph"
SCOPE_FLAG="--folder=<id>"              # or --organization=<id> / --project=<id>
RUN_DIR="/data/folder-<id>-$(date +%Y%m%d-%H%M)"
TYPES="$(grep -v '^[[:space:]]*$' "$SKILL_DIR/asset-types.txt" | paste -sd, -)"

docker exec "$CONTAINER_NAME" bash -c "mkdir -p $RUN_DIR && gcloud asset list $SCOPE_FLAG --content-type=resource --asset-types=$TYPES --page-size=1000 --format=json > $RUN_DIR/cai_resources.json 2> $RUN_DIR/cai_resources.err; echo rc_resources=\$?; gcloud asset list $SCOPE_FLAG --content-type=iam-policy --page-size=1000 --format=json > $RUN_DIR/cai_iam_policies.json 2> $RUN_DIR/cai_iam_policies.err; echo rc_iam=\$?; cat $RUN_DIR/*.err"
```

Both exit codes (`rc=` with the wrapper, `rc_` without it) must be 0. The
IAM extraction is deliberately **not** filtered by asset type: the
service-account cross-reference needs the policies of every resource
(BigQuery datasets, etc.), not only of the types in the graph.

**Keep `--page-size=1000` on both commands.** With the default page size
`gcloud asset list --content-type=iam-policy` silently returns an incomplete
result when it has to page: on a 21-project folder it returned 217 policies
(9 of 21 project policies) instead of 618, with exit code 0 and no warning.
With more than 1000 policies paging is needed again, so check the result:
`build_graph.py` exits with code 3 and names the active projects that came
without a policy. When that happens, extract the IAM policies per asset type
(`--asset-types=<type> --page-size=1000`, one call per type, in parallel)
and concatenate, or use the `asset export` opt-in below.

If gcloud reports that the Cloud Asset API is not enabled for the quota
project, ask the user which project to bill the calls to and add
`--billing-project=<project>`; do not enable the API yourself.

### Opt-in: `asset export` to a bucket (very large scopes)

Use only when the user asks for it or `asset list` is too slow. **It writes
objects to GCS**, so the user must name the bucket and prefix and confirm
before it runs; never create a bucket or change its IAM.

```bash
gcloud asset export $ScopeFlag --content-type=resource --asset-types=$types \
  --output-path=gs://<bucket>/<prefix>/cai_resources.json
gcloud asset export $ScopeFlag --content-type=iam-policy \
  --output-path=gs://<bucket>/<prefix>/cai_iam_policies.json
# each prints an operation name; wait until it reports done: true
gcloud asset operations describe <operation-name>
gcloud storage cp gs://<bucket>/<prefix>/cai_resources.json gs://<bucket>/<prefix>/cai_iam_policies.json $RunDir/
```

The export is NDJSON with snake_case keys; `build_graph.py` detects it, so
Step 2 is the same. Leave the objects in the bucket unless the user asks to
delete them.

## Step 2 — Build the graph

**Windows (PowerShell 7)** — also macOS with `pwsh`:

```powershell
Copy-Item "$SkillDir\scripts\build_graph.py" "$Caso\analisis\"     # analisis\ exists after Step 1
$res = (Get-ChildItem "$Caso\evidencia" -Filter '*_cai_resources.json').Name
$iam = (Get-ChildItem "$Caso\evidencia" -Filter '*_cai_iam_policies.json').Name
& $E -Caso $Caso -RutaContenedor $RunDir -Contenedor $ContainerName `
     -Descripcion "Construcción del grafo maestro y del cruce de cuentas de servicio a partir de $res y $iam" `
     -Salida "build_graph.txt" `
     -Comando ('PY=$(gcloud info --format="value(basic.python_location)"); "$PY" ' + "$RunDir/analisis/build_graph.py --resources $RunDir/evidencia/$res --iam $RunDir/evidencia/$iam --out-dir $RunDir --scope <scope, e.g. folders/123>")
Get-Content (Get-ChildItem "$Caso\evidencia" -Filter '*_build_graph.txt').FullName
```

**macOS (bash/zsh) without `pwsh`** — no command log:

```bash
docker cp "$SKILL_DIR/scripts/build_graph.py" "$CONTAINER_NAME:/tmp/build_graph.py"
docker exec "$CONTAINER_NAME" bash -c "PY=\$(gcloud info --format='value(basic.python_location)'); \"\$PY\" /tmp/build_graph.py --resources $RUN_DIR/cai_resources.json --iam $RUN_DIR/cai_iam_policies.json --out-dir $RUN_DIR --scope <scope, e.g. folders/123>"
```

Exit code 0 = ok; 2 = outputs written but some input lines were not valid
JSON (the count is printed; report it); 3 = outputs written but the IAM
extraction is incomplete (active projects without a policy, listed in the
output — fix the extraction before auditing IAM on this graph); anything
else = failure. When both problems occur the exit code is 2, so read the
output too. The script prints the asset count per type, marking the types
left un-normalized.

## Outputs (in the run folder on the host)

- `bitacora_comandos.md`, `cmds\`, `evidencia\`, `analisis\` — the command
  log and its files (see "Command log").
- `evidencia\NNN_cai_resources.json`, `evidencia\NNN_cai_iam_policies.json` —
  raw extraction (`cai_resources.json` / `cai_iam_policies.json` in the root
  of the folder for runs made without the wrapper).
- `grafo_maestro_auditado.json` — array whose **first element is the
  header**, followed by the asset nodes. The header is not an asset; it
  records when the graph was generated, inside the file, so the date does
  not depend on the file's modification time (which changes when the file
  is copied or edited):

  ```json
  {
    "AssetType": "_meta/GraphHeader",
    "ResourceName": "_meta/graph-header",
    "Configuration": {
      "Comment": "ENCABEZADO, no es un activo. ...",
      "GeneratedAtUtc": "2026-12-04T20:47:02Z",
      "Scope": "folders/<n>",
      "Generator": "gcp-asset-graph/build_graph.py",
      "AssetCount": 1227,
      "AssetTypes": { "<asset type>": 0 },
      "IamPolicyCount": 618,
      "LatestAssetUpdateTime": "<newest updateTime among the assets>",
      "ActiveProjectsWithoutIamPolicy": [],
      "Inputs": [ { "File": "...", "Bytes": 0, "Sha256": "..." } ]
    }
  }
  ```

  `GeneratedAtUtc` is the clock of the machine that ran `build_graph.py`
  (UTC), taken when the graph is built, right after the extraction. Never
  edit it, and never rebuild an old extraction to "refresh" a graph: the
  header would then carry a date later than the data. `Scope` comes from
  `--scope`; always pass it. `Inputs` ties the graph to the exact extraction
  files (same SHA-256 as in `bitacora_comandos.md`). Read the date with
  `(Get-Content grafo_maestro_auditado.json -Raw | ConvertFrom-Json)[0].Configuration.GeneratedAtUtc`.
  Anything that iterates the graph filters by `AssetType`, so the header is
  skipped naturally; code that counts all elements must drop
  `_meta/GraphHeader` first (`audit_graph.py` and `pivote_grafo.py` do).
  Graphs built before the header existed have none; consumers report the
  date as unknown. The cross-reference file has no header.

  Asset nodes:

  ```json
  {
    "AssetType": "compute.googleapis.com/Instance",
    "ResourceName": "//compute.googleapis.com/projects/<p>/zones/<z>/instances/<n>",
    "Project": "<project id>",
    "Ancestors": ["projects/<n>", "folders/<n>", "organizations/<n>"],
    "Configuration": { "...": "fields per type, see build_graph.py" },
    "IamBindings": [ { "role": "...", "members": ["..."] } ]
  }
  ```

  `Project` is the project **id** for every node, buckets and `Project`
  nodes included: the project number in `Ancestors` is translated with the
  `Project` nodes of the extraction. Keep
  `cloudresourcemanager.googleapis.com/Project` in the asset types; without
  it (or for a project outside the scope) the value falls back to whatever
  the resource name carries, id or number. `Folder` nodes have `null`.

  `IamBindings` holds only bindings set **directly** on that resource
  (`null` when none or not visible); inherited access is found by walking
  `Ancestors`.
- `analisis_cruce_service_accounts.json` — one entry per service account in
  the inventory, with `UniqueId` (Cloud Monitoring's `credential_id` label is
  `serviceaccount:<UniqueId>`), `Disabled`, `UserManagedKeys` (key id and
  dates of every key created by a user; never key material) and
  `EffectivePermissions` = every direct binding that names it on any
  resource of the IAM extraction (`TargetResource`, `TargetType`, `Role`).

**Identity of Compute Engine workloads.** The graph carries what is needed
to relate IAM (primitive roles in particular) to what runs on Compute
Engine; `gcp-security-audit-graph` and `roles_primitivos_compute.py`
(bundled with `gcp-security-audit`) read it:

- `compute.googleapis.com/Instance` — `ServiceAccounts` (email and scopes),
  `Shielded` (Secure Boot, vTPM, integrity monitoring) and `Metadata`.
- `compute.googleapis.com/InstanceTemplate` — the account, scopes and
  metadata the VMs of a managed instance group will be born with.
- `container.googleapis.com/Cluster` — `NodePools[].ServiceAccount` and
  `OauthScopes` (`default` = the project's default Compute account).
- `compute.googleapis.com/Project` — `DefaultServiceAccount` of each project
  with Compute Engine in use.
- `cloudresourcemanager.googleapis.com/Organization` — the node that holds
  organization-level bindings; only returned when the scope is an
  organization. With a folder or project scope, roles granted above the
  scope are not in the graph.

`Metadata` never holds values (startup scripts can carry secrets): only key
names, known security flags and, for SSH keys, how many and for which users.
**Cloud Asset Inventory does not deliver everything**: verified on
2026-12-04, it omits the `ssh-keys` item of instances (present in
`gcloud compute instances list`) and has no `commonInstanceMetadata` on
`compute.googleapis.com/Project`. `SshKeyCount` is therefore `null`, not 0,
when the key is absent, and the project node's `Metadata` is `null`: never
report from the graph that an instance has no SSH keys or that OS Login is
on. That question is answered live (check 2c of `gcp-security-audit`).

Three asset types exist to tell a later live audit where to look, so keep
them in the list: `iam.googleapis.com/ServiceAccountKey` (all keys of the
scope in one call, instead of one `keys list` per account),
`serviceusage.googleapis.com/Service` (which APIs are enabled in which
project) and `apikeys.googleapis.com/Key` (restrictions only; the key
string is not in Cloud Asset Inventory). `pivote_grafo.py`, bundled with
`gcp-security-audit`, turns them into a prioritized list.

Multi-valued fields are always arrays (`NetworkInterfaces`, `Tags`,
`Allowed`, `Peerings`, `Backends`, ...), also when they hold one element.

## Reporting

Report to the user: scope, identity used, the graph's `GeneratedAtUtc`, run
folder, the path of `bitacora_comandos.md` and how many commands it holds
(or that the run had no command log), asset count per type,
how many nodes got IAM bindings, and any type or policy that came back
empty when it was expected (usually missing visibility — say so, don't
guess). The graph is an inventory, not an audit: findings such as public
IPs, open firewalls or overlapping CIDRs are separate queries over the
graph (or `gcp-security-audit`), run only when asked.

## Safety rules

- Read-only against GCP. The only write this skill may perform is the
  opt-in `asset export` to a bucket the user named and confirmed.
- One client per container and per data folder; never mix scopes of
  different clients in one run folder.
- The outputs contain IPs, IAM members and topology: don't paste raw values
  into chat beyond what the question needs, and never copy them into another
  client's folders.
- Never delete earlier run folders; they are the baseline for comparisons.
- Every command against GCP and the graph build run through
  `gcp-security-audit`'s `scripts\ejecutar.ps1`; never edit, renumber or delete
  log entries, commands or evidence.
- Follow every `gcp-cli-connect` safety rule (keys, OAuth codes, no
  `docker stop`/`rm` of the daemon container).
