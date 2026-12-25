---
name: gcp-security-audit-graph
description: >
  Layer 3 skill: offline GCP security audit over an asset graph
  (`grafo_maestro_auditado.json`) built by `gcp-asset-graph`, for a whole
  organization, folder or project, without calling GCP. The bundled
  `audit_graph.py` reports by severity: firewalls and instances open to the
  Internet, public Cloud SQL, GKE and buckets, primitive roles in use and
  on which resource, external-domain members, Compute Engine identity
  (default account, cloud-platform scope), old service-account
  keys, unrestricted API keys, VPC peering and CIDR overlaps, expiring SSL
  certificates, and the changes against an earlier graph. Writes a Spanish
  Markdown report with coverage gaps and logs the run through the
  case wrapper of `gcp-security-audit`. Trigger for "audita la seguridad
  sobre el grafo", "auditoría del grafo maestro", "qué roles primitivos
  están en uso", "security audit over the asset graph", "compara el grafo
  contra el anterior". For what a graph cannot answer (key or role
  usage, audit logs, billing), use `gcp-security-audit`.
argument-hint: "[path to grafo_maestro_auditado.json] [--baseline <older graph>] [--domain <own domain>]"
license: MIT
---

# GCP Security Audit over the Asset Graph (Layer 3 — offline)

Audits an already extracted graph. It makes **no calls to GCP**: every
finding comes from `grafo_maestro_auditado.json`. One run covers every
project in the graph.

Files in this skill's directory
(`$env:USERPROFILE\.claude\skills\gcp-security-audit-graph` on Windows,
`$HOME/.claude/skills/gcp-security-audit-graph` on macOS):

- `scripts/audit_graph.py` — the audit, Python standard library only.

## Step 0 — Session inputs (ask, don't guess)

- **Graph**: path to a `grafo_maestro_auditado.json`. If there is none, or
  the user wants current data, build one first with `gcp-asset-graph` (its
  SKILL.md is in the `gcp-asset-graph` folder next to this skill's folder).
  A graph from an older generator, where one-element arrays come as a bare
  value, also works, but it has no instance service accounts, so that check
  is reported as a coverage gap.
- **Own domains** (optional, `--domain`, repeatable): the client's own
  Google Workspace / Cloud Identity domains. With them, members of any other
  domain are flagged; without them the report only lists the domains found.
  Ask the user; never infer them from the data.
- **Environments** (optional, `--env-src` / `--env-dst`, always together):
  regular expressions over project ids, e.g. `dev` and `prod`, to list the
  rules of the destination that accept ranges of the source. Ask for the
  client's real naming; if a pattern matches nothing the report says so.
- **Baseline** (optional, `--baseline`): an earlier graph of the same scope,
  built by the same generator, to report new, removed and modified assets.
- **Scope label** (optional, `--scope`): text for the report header.

## Step 1 — Run the audit

The script needs Python 3.9+ and nothing else. It runs wherever the graph
is readable.

**Command log (mandatory).** The audit run is logged in the graph's run
folder with the wrapper bundled with **`gcp-security-audit`**
(`scripts\ejecutar.ps1`, PowerShell 7): exact command, output with SHA-256 and
a one-line timestamped entry in `bitacora_comandos.md`. Rules are in the
section "Case folder and command log (mandatory)" of
`$env:USERPROFILE\.claude\skills\gcp-security-audit\SKILL.md`. If the run
folder already has a log (a graph built by `gcp-asset-graph` with the
wrapper), the audit continues its numbering; if not, the wrapper starts one
there. `audit_graph.py` is copied into the folder's `analisis\` so the
folder keeps the exact script that produced the report. With `--baseline`,
also log the SHA-256 of the baseline graph, since it lives in another folder.

**Inside the `gcp-cli-connect` container** that built the graph (the run
folder is already under `/data`); this is the default, since the host may
have no Python:

Windows (PowerShell 7) — also macOS with `pwsh`, using
`$HOME/.claude/skills/...` paths:

```powershell
$SkillDir = "$env:USERPROFILE\.claude\skills\gcp-security-audit-graph"
$E      = "$env:USERPROFILE\.claude\skills\gcp-security-audit\scripts\ejecutar.ps1"
$Caso   = "<host folder mounted at /data>\<run folder>"   # host path of the graph's run folder
$RunDir = "/data/<run folder>"                             # same folder, inside the container
$log = @{ Caso = $Caso; RutaContenedor = $RunDir; Contenedor = $ContainerName; Titulo = "auditoría sobre el grafo, <scope label>" }

& $E @log -Descripcion "Huella SHA-256 del grafo que se audita" -Salida "sha_grafo.txt" -Comando "sha256sum $RunDir/grafo_maestro_auditado.json"
Copy-Item "$SkillDir\scripts\audit_graph.py" "$Caso\analisis\"     # analisis\ exists after the first call
& $E @log -Descripcion "Auditoría de seguridad sobre el grafo (sin llamadas a GCP); genera auditoria_grafo.md" -Salida "audit_graph.txt" `
     -Comando ('PY=$(gcloud info --format="value(basic.python_location)"); "$PY" ' + "$RunDir/analisis/audit_graph.py --graph $RunDir/grafo_maestro_auditado.json --scope '<scope label>'")
& $E @log -Descripcion "Huella SHA-256 del reporte generado" -Salida "sha_reporte.txt" -Comando "sha256sum $RunDir/auditoria_grafo.md"
```

macOS (bash/zsh) without `pwsh` — no command log; say so in the answer:

```bash
SKILL_DIR="$HOME/.claude/skills/gcp-security-audit-graph"
RUN_DIR="/data/<run folder>"
docker cp "$SKILL_DIR/scripts/audit_graph.py" "$CONTAINER_NAME:/tmp/audit_graph.py"
docker exec "$CONTAINER_NAME" bash -c "PY=\$(gcloud info --format='value(basic.python_location)'); \"\$PY\" /tmp/audit_graph.py --graph $RUN_DIR/grafo_maestro_auditado.json --scope '<scope label>'"
```

Append the optional arguments as needed:
`--domain example.com --env-src dev --env-dst prod --key-days 90 --baseline /data/<older run>/grafo_maestro_auditado.json --out <path>.md`.

**With a host Python**, when there is no container for this client:
`python scripts/audit_graph.py --graph <path> ...`. Do not start a container of
another client just to get a Python. The wrapper needs a container, so this
path leaves no command log: tell the user, and give the SHA-256 of the graph
and of the report in the answer instead (`Get-FileHash`).

The report is written next to the graph as `auditoria_grafo.md` unless
`--out` says otherwise. The script prints the finding count per severity.

The report header shows **Grafo generado** (the `GeneratedAtUtc` that
`gcp-asset-graph` writes in the graph's first element, `_meta/GraphHeader`),
**Reporte generado** (when the audit ran) and, with `--baseline`, **Línea
base generada**. The header element is not an asset and is not counted. A
graph built before the header existed shows "sin dato": take the date from
its `bitacora_comandos.md` instead, never from the file's modification time.

## What the report contains

| Category | Findings |
|---|---|
| Exposición de red | Firewalls open to `0.0.0.0/0` (sensitive ports vs. the rest); instances with public IP and the open rules that reach them; Cloud SQL with public IP; GKE with public control plane or public nodes |
| Buckets | Public by IAM (`allUsers` / `allAuthenticatedUsers`); public access prevention not enforced or uniform access off |
| IAM | **Primitive roles in use, per resource** (full inventory of owner/editor/viewer bindings with resource, project and member); service accounts and individual users with owner/editor; public members; external-domain members; bindings to deleted principals; default Compute service account with `cloud-platform` scope; **Compute Engine identity** — instances whose service account holds owner/editor, with what the scopes let the token reach (High when the instance has a public IP or `cloud-platform`, Medium otherwise); default Compute service accounts with a primitive role and no instance using them (latent); and a full inventory of every instance with its account, primitive roles and scopes |
| Topología | Inactive peerings; peerings without a return peering; peers outside the graph; cross-environment rules; CIDR overlaps between VPCs; instances with IP forwarding |
| Higiene | Instances without Secure Boot, with SSH keys in metadata and no OS Login, serial port enabled or startup scripts in metadata ("no visible" where the inventory did not deliver the datum); Instances without network tags; SSL certificates expired or expiring in 30 days; reserved public IPs not in use |
| Llaves | User-managed service-account keys older than `--key-days` (default 90) and the newer ones, with creation date, age, expiry and whether the account is disabled; API keys with no API restriction, or able to call AI APIs (Vertex AI, Generative Language) with no client restriction; API keys restricted by API but not by client |
| Cambios contra la línea base | New, removed and modified assets by type (only with `--baseline`) |
| Cobertura y límites | Asset types absent from the graph, checks skipped, and what a graph cannot see |

The key checks need a graph built with the current `gcp-asset-graph` type
list (`iam.googleapis.com/ServiceAccountKey`, `apikeys.googleapis.com/Key`).
On an older graph they are reported as coverage gaps, not as "no keys". The
report shows key ids truncated and never any key material or API key
string — the graph does not hold them. A key in the report is a key that
**exists**: whether it was used, and from where, is a live question for
`gcp-security-audit`.

The Compute Engine identity findings are the graph side of check 2c of
`gcp-security-audit`: the graph shows the account, its roles and the scopes
of each instance, instance template and GKE node pool, for the whole scope
at once (templates and node pools need a graph built with the current
`gcp-asset-graph`; on an older one the report states the gap). It does not
show SSH keys or project metadata — Cloud Asset Inventory omits them, so
the report says "no visible" and lists it under coverage, never "none" —
other workloads that run as the default Compute account (Cloud Run,
Functions, Dataproc, Dataflow, Composer, Workbench), or what the account
actually did. When those findings appear, say that the live half is
pending and that `gcp-security-audit` 2c covers it, only for the projects
the graph points to. "Alcance del token" is derived from the
scopes: it is the ceiling for a token taken from the metadata server, not
proof of use.

"Primitive roles in use" means **assigned**: the graph shows the binding and
the resource it is set on, not whether the permission was exercised. Whether
a role is actually used needs IAM Recommender / Policy Intelligence, which
is a live query outside this skill — say so if the user asks.

## Step 2 — Report to the user

Read the generated report before answering. Give the path, the path of
`bitacora_comandos.md` with the entry numbers of this run, the finding
count per severity and the findings that matter most, in the user's
language (the report itself is in Spanish). State the
coverage gaps as gaps, never as a clean result: an empty category can mean
"nothing wrong" or "not visible to the identity that extracted the graph".
A finding is a lead from a snapshot — the resource may have changed since
the graph was generated; say that date (**Grafo generado** in the report).

## Safety rules

- Read-only and offline: this skill never calls GCP and never changes the
  graph. Remediation is the user's decision and happens elsewhere.
- The report contains IPs, IAM members and topology of the client: keep it
  in that client's folder, don't paste whole tables into chat when a count
  and the top rows answer the question, and never mix graphs of different
  clients in one run or as each other's baseline.
- Never delete earlier graphs or reports; they are the baseline for the
  next comparison.
- When a container is available, the audit runs through
  `gcp-security-audit`'s `scripts\ejecutar.ps1`; never edit, renumber or delete
  log entries, commands or evidence in the run folder.
