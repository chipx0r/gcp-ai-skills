# gcp-ai-skills

Agent skills (Claude Code `SKILL.md` format) for working with Google Cloud
Platform. Each skill is a self-contained folder under [skills](skills) and
can be installed on its own.

## Skills

| Skill | What it does |
|---|---|
| [gcp-cli-connect](skills/gcp-cli-connect) | Runs any gcloud-family command (`gcloud`, `bq`, `gsutil`) against any GCP organization or project through one long-running Docker container |
| [gcp-asset-graph](skills/gcp-asset-graph) | Builds an offline JSON graph of the assets and IAM policies of an organization, folder or project from Cloud Asset Inventory |
| [gcp-security-audit](skills/gcp-security-audit) | Runs a read-only security-posture audit of a project, folder or organization with gcloud, and keeps a log of every command with its evidence |
| [gcp-security-audit-graph](skills/gcp-security-audit-graph) | Audits an asset graph offline, with no calls to GCP, and writes a findings report by severity |
| [gcp-abuse-review](skills/gcp-abuse-review) | Investigates a Google abuse notification (crypto mining or stolen Gemini/Vertex AI access) for a project and confirms or refutes it |
| [gcp-finops-cud](skills/gcp-finops-cud) | Reviews Committed Use Discounts over the billing export in BigQuery, read-only: FinOps score, waste, always-on resources and a commitment proposal |

More GCP skills will be added here over time. The AWS counterparts are in
[chipx0r/aws-ai-skills](https://github.com/chipx0r/aws-ai-skills).

## Requirements

- An agent that loads `SKILL.md` skills, such as Claude Code.
- Whatever each skill lists in its own section below.

## Install

Only the folders under [skills](skills) are skills; the rest of the
repository (this README, the license) is not installed.

With the `skills` CLI, pick one skill by name. `-g` installs it in your
personal skills folder instead of the current project:

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect -g
```

To see what the repository offers without installing anything:

```bash
npx skills add chipx0r/gcp-ai-skills --list
```

Or by hand: clone the repository anywhere and copy the skill folder you
want into your personal skills folder. Keep the folder name unchanged,
because a skill looks for its helper scripts there. If an older copy is
already installed, delete it first.

Windows (PowerShell):

```powershell
git clone https://github.com/chipx0r/gcp-ai-skills.git
Copy-Item gcp-ai-skills\skills\gcp-cli-connect "$env:USERPROFILE\.claude\skills\" -Recurse
```

macOS or Linux:

```bash
git clone https://github.com/chipx0r/gcp-ai-skills.git
cp -R gcp-ai-skills/skills/gcp-cli-connect "$HOME/.claude/skills/"
```

Start a new agent session afterwards so the skill is picked up.

## gcp-cli-connect

Runs any gcloud-family command — `gcloud`, `bq`, `gsutil` — against any GCP
organization or project through one long-running Docker container, instead
of installing the Google Cloud SDK on the host or starting a new container
per command.

It is a **base layer**: it knows the mechanics, not your clients. It does
not hard-code a project, a credential or a container name. You, or a small
"Layer 2" skill you write per client, supply those.

### What it does

- Creates or reuses a `google-cloud-cli:slim` daemon container
  (`sleep infinity`) and runs commands in it with `docker exec`.
- Authenticates once per container, with exactly one of two methods:
  - a **service-account key file**, mounted read-only (default, unattended);
  - an **interactive OAuth login** as your own Google account. The bundled
    helper scripts drive `gcloud auth login --no-launch-browser` without a
    TTY: the agent shows you a URL and you give back the verification code.
- Keeps credentials **ephemeral**: the container is created with `--rm`, so
  stopping it, or restarting Docker or the host, discards the login.
- Keeps clients **isolated**: one container name and one set of mount
  directories per client, never shared.
- Optionally caps concurrent commands with a lock-file semaphore.
- Works on Windows (PowerShell) and on macOS or Linux (bash/zsh).

### Requirements

- Docker, with its daemon running (Docker Desktop, Colima, OrbStack, …).
- A service-account JSON key file, or a Google account you can sign in with
  from a browser.

### Use

Ask the agent for what you need and say which auth method to use, for
example:

- "Set up a GCP CLI container named `acme-gcp` with the service-account key
  at `C:\keys\acme.json` and list the Cloud Run services of project
  `acme-prod`."
- "Connect to GCP with my own Google login instead of a service account and
  run this BigQuery query."

The skill needs:

| Input | Required | Meaning |
|---|---|---|
| `ServiceAccountKeyPath` **or** `UseOAuthLogin` | yes, exactly one | How to authenticate |
| `ContainerName` | yes | Daemon container name, unique per client |
| `DataMountPoints` | no | Host/container folder pairs for query files and other data |
| `LockDir`, `MaxSlots` | no | Enables the concurrency semaphore |

For a client you work with often, write a Layer 2 skill that fixes these
values (container name, mounts, default key path, default project) and
delegates everything else here. The full contract is in the last section of
[SKILL.md](skills/gcp-cli-connect/SKILL.md).

### Files

All under [skills/gcp-cli-connect](skills/gcp-cli-connect):

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-cli-connect/SKILL.md) | The skill: steps, snippets for both hosts, safety rules, contract |
| [references/concurrency-semaphore.md](skills/gcp-cli-connect/references/concurrency-semaphore.md) | Optional lock-file semaphore, read only when it is used |
| [scripts/oauth-login.ps1](skills/gcp-cli-connect/scripts/oauth-login.ps1) | OAuth login helper for Windows |
| [scripts/oauth-login.sh](skills/gcp-cli-connect/scripts/oauth-login.sh) | OAuth login helper for macOS and Linux |

### Security notes

- The skill tells the agent never to print key files, verification codes or
  access tokens.
- A service-account key file is mounted read-only. Activating it stores
  the credential in the container's gcloud config, which is deleted with
  the container.
- The skill persists nothing on the host: no gcloud config volume, no saved
  tokens. To discard a login, stop the container.
- The skill tells the agent to stay read-only unless you explicitly ask for
  a write.

## gcp-asset-graph

Takes a Cloud Asset Inventory snapshot of one organization, folder or
project and turns it into a single JSON graph. Once built, the graph can be
queried offline, with no GCP credentials, and compared between dates.

It is a **Layer 2** skill: it uses `gcp-cli-connect` for the container and
adds the extraction commands and a normalizer script.

### What it does

- Extracts resources and IAM policies with read-only `gcloud asset list`
  into a folder mounted in the container. For very large scopes it can use
  `gcloud asset export` to a bucket you name, only if you ask for it.
- Runs `build_graph.py` inside the container, with the Python that gcloud
  bundles (standard library only), to write two files:
  - `grafo_maestro_auditado.json`: one node per asset, with its normalized
    configuration and the IAM bindings set directly on it. The first
    element is a header with the generation date, the scope and the
    SHA-256 of the extraction files.
  - `analisis_cruce_service_accounts.json`: for each service account, its
    user-managed keys and every role it holds on any resource.
- Never stores secret values: instance metadata is reduced to key names and
  known security flags, and no key material is kept.
- Checks that the IAM extraction is complete and exits with code 3 when an
  active project came without a policy.

### Requirements

- The `gcp-cli-connect` skill, installed next to this one.
- An identity with `roles/cloudasset.viewer` on the scope.
- Recommended: the `gcp-security-audit` skill and PowerShell 7 (`pwsh`).
  Its wrapper keeps a timestamped log of every command. Without them the
  skill still works, with no command log, and says so.

### Install

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect --skill gcp-security-audit --skill gcp-asset-graph -g
```

### Use

Ask the agent, for example:

- "Build the GCP asset graph of folder `123456789` with the service-account
  key at `C:\keys\acme.json`, and save it under `C:\cases\acme`."
- "Construye el grafo maestro de la organización `123456789` con mi login
  de Google."

### Files

All under [skills/gcp-asset-graph](skills/gcp-asset-graph):

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-asset-graph/SKILL.md) | The skill: inputs, extraction and build steps, output format, safety rules |
| [scripts/build_graph.py](skills/gcp-asset-graph/scripts/build_graph.py) | Normalizer that builds the graph and the service-account cross-reference |
| [asset-types.txt](skills/gcp-asset-graph/asset-types.txt) | Default asset types to extract, one per line |

The script's messages and the output file names are in Spanish.

## gcp-security-audit

A repeatable, read-only security-posture audit of one GCP project, or of
every project of a folder or organization, run live with gcloud. The scope
and the auth method are asked at the start of each session; nothing is
tied to one client.

It is a **Layer 2** skill: it uses `gcp-cli-connect` for the container.

### What it checks

- **IAM**: primitive roles in use, over-broad bindings, external members,
  and user-managed service-account keys with their age.
- **Public exposure**: firewall rules open to the internet, public
  buckets, exposed Dataproc web UIs.
- **Compute Engine identity**: which service account each VM runs as, its
  roles and OAuth scopes, and who can take over a VM or its account.
- **Audit logs** (last 30 days): `SetIamPolicy`, `setMetadata` and
  `CreateServiceAccountKey` calls, including the signature of a VM's own
  token being used through the metadata server.
- **Billing**: whether the linked billing account has a budget.

The result is a markdown report with findings by severity, where every
finding cites the commands that support it. A check that fails for lack of
permission is reported as a coverage gap, not as a clean result.

### Case folder and command log

Every command runs through `scripts/ejecutar.ps1`, which leaves a case
folder an outside reviewer can use to reconstruct what was run:

| In the case folder | Content |
|---|---|
| `cmds/NNN.sh` | The exact command |
| `evidencia/NNN_<name>` | Its unmodified output, and `.err` for stderr |
| `bitacora_comandos.md` | One entry per command: start and end time (UTC), exit code, output size and SHA-256 |
| `analisis/*.py` | Copy of the analysis scripts used |

Commands can run in parallel; failed commands stay in the log.
`gcp-asset-graph` uses this same wrapper.

### Requirements

- The `gcp-cli-connect` skill, installed next to this one.
- PowerShell 7 (`pwsh`) on the host, for the wrapper. It was tested on
  Windows only.
- An identity with read-only visibility of the scope (for example Viewer,
  Security Reviewer and Logs Viewer).

### Install

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect --skill gcp-security-audit -g
```

### Use

Ask the agent, for example:

- "Run a security audit on project `acme-prod` with the service-account
  key at `C:\keys\acme.json`."
- "Check the GCP security posture of folder `123456789` with my own Google
  login."

### Files

All under [skills/gcp-security-audit](skills/gcp-security-audit):

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-security-audit/SKILL.md) | The skill: inputs, checks, case-folder rules, report format, safety rules |
| [references/analysis-scripts.md](skills/gcp-security-audit/references/analysis-scripts.md) | Arguments, input and output of each analysis script, read only when needed |
| [scripts/ejecutar.ps1](skills/gcp-security-audit/scripts/ejecutar.ps1) | Wrapper that runs a command in the container and logs it in the case folder |
| [scripts/analisis/](skills/gcp-security-audit/scripts/analisis) | Nine Python scripts (standard library only) that summarize audit logs, Cloud Monitoring series, VM metadata and asset graphs |

The scripts' messages, the wrapper's parameters and the case-folder names
are in Spanish.

## gcp-security-audit-graph

Audits a graph already built by `gcp-asset-graph`. It makes no calls to
GCP: every finding comes from `grafo_maestro_auditado.json`, and one run
covers every project in the graph.

It is a **Layer 3** skill: it works on the output of `gcp-asset-graph`.

### What it reports

- **Network exposure**: firewalls open to the internet and the sensitive
  ports they expose, instances with a public IP and the rules that reach
  them, public Cloud SQL, GKE with a public control plane.
- **Buckets**: public by IAM, or without public access prevention.
- **IAM**: every primitive role in use and on which resource, service
  accounts and users with owner or editor, members of external domains,
  and which account each VM, instance template and GKE node pool runs as.
- **Keys**: user-managed service-account keys by age, and API keys with no
  restriction.
- **Topology and hygiene**: inactive or one-way VPC peerings, rules of one
  environment that accept ranges of another, CIDR overlaps, expiring SSL
  certificates, unused reserved IPs.
- **Changes** against an earlier graph of the same scope.

The report is a Markdown file in Spanish, `auditoria_grafo.md`, written
next to the graph. It lists what the graph could not show as coverage
gaps. A finding describes the moment the graph was built; whether a key or
a role was actually used is a question for `gcp-security-audit`.

### Requirements

- A graph built by `gcp-asset-graph`.
- Python 3.9 or later. The container of `gcp-cli-connect` already has it,
  so the host needs none.
- Recommended: the `gcp-security-audit` skill and PowerShell 7 (`pwsh`),
  to log the run in the graph's folder.

### Install

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect --skill gcp-security-audit --skill gcp-asset-graph --skill gcp-security-audit-graph -g
```

### Use

Ask the agent, for example:

- "Run the security audit over the asset graph in
  `C:\cases\acme\folder-123456789-20260105-1030`. Our own domain is
  `acme.com`."
- "Compara el grafo de hoy contra el del mes pasado."

### Files

All under [skills/gcp-security-audit-graph](skills/gcp-security-audit-graph):

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-security-audit-graph/SKILL.md) | The skill: inputs, how to run the audit, what the report contains, safety rules |
| [scripts/audit_graph.py](skills/gcp-security-audit-graph/scripts/audit_graph.py) | The audit, Python standard library only |

## gcp-abuse-review

Handles Google's "we detected abusive activity in one of your projects"
notifications. It does not trust the email: it checks the project number
and billing account against live project data, and then looks for the
actual source instead of assuming one.

It is a **Layer 2** skill: it uses `gcp-cli-connect` for the container and
the wrapper and analysis scripts of `gcp-security-audit`.

### What it does

- **Confirms the notice**: the project number and billing account in the
  email must match the real project. If they do not, it stops.
- **Looks for a miner** on every surface that can run one: Compute Engine
  (CPU usage around the detection time, coarse first and finer only if
  needed), GKE, Cloud Run, App Engine and Dataflow.
- **Looks for stolen AI access** ("LLMjacking"): whether the Gemini and
  Vertex AI APIs are enabled, request volume and which credential made the
  calls, and API keys with no restriction.
- **Checks what a compromised VM could do**: the service account, roles
  and scopes of each instance, and what that account did in the window.
- **Reviews the audit logs**: instances created or deleted at the
  detection time, and the history of IAM grants.
- **Reports** each surface as ruled out or flagged, citing the commands
  that support it. Security Command Center is an optional last step.

All checks are read-only. Remediation is left to you.

### Requirements

- The `gcp-cli-connect` and `gcp-security-audit` skills, installed next to
  this one. Without the wrapper of `gcp-security-audit` the skill stops.
- PowerShell 7 (`pwsh`) on the host. It was tested on Windows only.
- From the notification email: project number, billing account ID and
  detection time.

### Install

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect --skill gcp-security-audit --skill gcp-abuse-review -g
```

### Use

Ask the agent, for example:

- "I got an abuse email about crypto mining for project number
  `123456789012`, billing account `000000-AAAAAA-000000`, detected on
  2026-01-15 03:45 PST. Verify it with my own Google login."

### Files

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-abuse-review/SKILL.md) | The whole skill: inputs, checks per surface, report format, safety rules |

## gcp-finops-cud

Reviews Committed Use Discounts (CUD) for a GCP reseller or organization,
from the detailed billing export and the pricing export in BigQuery. The
queries are already written; you choose the period and the client.

It is a **Layer 2** skill: it runs `bq` in a container started with
`gcp-cli-connect`. Each client adds a small configuration file with its
own tables and container.

The scripts, their parameters, the SQL comments and the CSV columns are in
Spanish.

### What it does

- **FinOps score** per customer: CUD coverage times commitment utilization.
- **Waste**: commitments, reservations and static IPs paid for and not
  used, plus charges worth a review (snapshots, fixed network charges).
- **Always-on resources**: one row per VM, Cloud SQL instance or network
  appliance, with the savings a CUD would give. A local step groups
  customers into large accounts and campaign tiers.
- **Machine family against region**: whether each family has a CUD where
  it runs.
- **CUD by SKU** for one customer, with the stable base worth committing.
- **Serverless potential**: which VMs could be evaluated for Cloud Run, and
  the hourly profile of each Cloud Run service.
- **Commitment proposal** from the minimum hourly usage, net of the
  sustained use discount that is lost.

Everything is read-only: each query must be a single `SELECT`, runs as a
dry run first, and then with a cap on bytes billed. Results are local CSV
files, with the exact query saved next to each one.

### Requirements

- The `gcp-cli-connect` skill and a running container with a session that
  can read the billing and pricing tables.
- The detailed billing export and `cloud_pricing_export` in BigQuery.
- PowerShell 7 (`pwsh`) on the host. It was tested on Windows only.
- Queries read tens of GiB each on a mid-size reseller; BigQuery bills
  them to the working project.

### Install

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect --skill gcp-finops-cud -g
```

### Use

Copy `config_ejemplo.json`, fill in your container, working project and
tables, and then ask the agent, for example:

- "Run the always-on CUD review for 2026-11 with `C:\finops\acme.json`
  and save the CSV files in `C:\finops\2026-11`."
- "FinOps score and waste for last month."

### Files

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-finops-cud/SKILL.md) | The skill: rules, configuration, period parameters, templates, flow |
| [scripts/consultar.ps1](skills/gcp-finops-cud/scripts/consultar.ps1) | Builds a query from a template and runs it with `bq` in the container (dry run, or run to CSV) |
| [scripts/analizar.ps1](skills/gcp-finops-cud/scripts/analizar.ps1) | Runs the local steps over downloaded CSV files in a single-use container with no network |
| [scripts/finops_cud.py](skills/gcp-finops-cud/scripts/finops_cud.py) | Query rendering and the local analysis, Python standard library only |
| [sql/](skills/gcp-finops-cud/sql) | Ten query templates and an empty billing-account map |
| [config_ejemplo.json](skills/gcp-finops-cud/config_ejemplo.json) | Template of a client configuration |

## License

MIT — see [LICENSE.md](LICENSE.md).
