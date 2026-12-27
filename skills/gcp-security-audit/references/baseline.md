# Scripted baseline

Reference for `scripts/run.ps1` (Windows) and `scripts/run.sh` (macOS and
Linux) of the `gcp-security-audit` skill. Read it before explaining a
finding or a coverage gap, changing a tunable, or testing the scripts.

## How it runs

The host script is thin: it validates the arguments, calls the connect
script of `gcp-cli-connect`, copies `scripts/linea_base/` into the container
(`/opt/gcpaudit`), and starts `auditar.sh` there. Everything else happens
inside the container with the Python bundled with gcloud, so both hosts
produce the same result.

| File in `scripts/linea_base/` | Purpose |
|---|---|
| `auditar.sh` | Lists the ACTIVE projects of a folder or organization; runs the projects in parallel; writes the status file and the summary |
| `collect.sh` | Every GCP call for ONE project (read-only). Writes `raw/*.json`, `coverage.tsv`, `comandos.tsv`, `meta.json` |
| `sanitize.py` | Removes instance and project metadata values before they are saved; keeps key names, security flags and SSH user names |
| `analyze.py` | Offline: findings and `report.md` (Spanish); every finding cites the `comandos.tsv` numbers that support it |
| `enrich.py` | Enriched copy: prioritized action plan, section C (what it means, risk, steps, read-only check and example fix per finding type), section D (role needed per coverage gap) |
| `summarize.py` | `RESUMEN-gcp-security-audit-<stamp>.md` across projects: severities, recurring findings with an at-scale strategy, common gaps |

The data mount holds the run folder (`run-<stamp>/`) while it runs. The
host copies `run-<stamp>/salida/` to the output folder and then deletes the
run folder from inside the container, unless "keep raw" was given.

## What is collected, per project

| Area | Calls | Report section |
|---|---|---|
| Security Command Center | `scc findings list projects/<id>` (ACTIVE; CRITICAL, HIGH, MEDIUM; retried with `--location=global` for SCC v2) | A1 |
| IAM Recommender | `recommender recommendations list --recommender=google.iam.policy.Recommender` | A2 |
| IAM | `projects get-iam-policy`, `projects get-ancestors-iam-policy` (inherited from folders and the organization) | B1, primitive-roles inventory |
| Service accounts | `iam service-accounts list`, `keys list --managed-by=user` per account | B2 |
| Network | `compute firewall-rules list`, `compute networks list` | B3 |
| Storage | `storage buckets list`, `buckets get-iam-policy` per bucket | B4 |
| Compute | `compute instances list`, `compute project-info describe` (both sanitized) | B5, Compute identity table |
| Cloud SQL, GKE | `sql instances list`, `container clusters list` (only if the API is on) | B6, B7 |
| Audit logs | `logging read` for SetIamPolicy, setMetadata, CreateServiceAccountKey, CreateServiceAccount, GenerateAccessToken, storage.setIamPermissions (who/what/when fields only), plus `auditConfigs` from the IAM policy | B8 |
| Org policies | `org-policies describe <constraint> --effective` for 8 baseline constraints | B9 |
| Billing | `billing projects describe`, `billing budgets list` | B10 |

Not collected (do these by hand through the case folder when needed):
Dataproc clusters (the report only notes clusters it can infer from VM
labels), instance templates, Dataflow, Composer and Workbench workloads,
what a service account actually did, and IAM Recommender insights.

## Coverage status

Each call ends in one status, shown in the coverage matrix of the report:

| Status | Meaning |
|---|---|
| `ok` | the call worked |
| `absent` | the resource does not exist (for example an org policy that is not set) |
| `n/a` | the API is off in the project, so there are no resources of that kind; not a gap |
| `not_enabled` | the service that would answer is off (for example Recommender); a gap |
| `denied` | the identity lacks the permission; a gap |
| `unavailable` | the credential stopped working during the run; the project gets **no report** (`credencial_invalida` in the status file) |
| `error` | anything else, including rate limits |

A gap is never a clean result, and never something to fix by enabling an
API or asking for a broader role in the middle of the audit.

## Severity

Security Command Center CRITICAL and HIGH become High. The rules for the
CLI checks are in `analyze.py`; the ones that produce High are: SSH, RDP or
database ports open to `0.0.0.0/0`; a public bucket; Cloud SQL with
`0.0.0.0/0` authorized; a VM on the default service account, or on one with
owner/editor, with the `cloud-platform` scope; a service account with
owner/editor; a user-managed key older than one year; `allUsers` in a
project, folder or organization policy; GKE with legacy ABAC; and a
sensitive change made with a VM's token (metadata server). When a CLI
finding duplicates a Security Command Center category it is marked and not
counted twice.

## Tunables

Environment variables on the host, read when the run starts:

| Variable | Default | Limits |
|---|---|---|
| `SA_MAX` | 200 | service accounts whose keys are listed |
| `BUCKET_MAX` | 300 | buckets whose IAM policy is read |
| `LOG_DAYS` | 30 | audit-log window, in days |
| `LOG_MAX` | 200 | audit-log entries read |
| `SCC_MAX` | 2000 | Security Command Center findings read |

A project that goes over a limit is audited up to the limit; say so in the
summary to the user when the report shows a count equal to the limit.

## Read-only roles for the audit identity

Ideally granted at organization or folder level:
`roles/iam.securityReviewer`, `roles/viewer` (or `roles/browser` plus the
service viewers), `roles/cloudasset.viewer`,
`roles/securitycenter.findingsViewer`, `roles/logging.viewer`
(`roles/logging.privateLogViewer` for Data Access logs),
`roles/orgpolicy.policyViewer`, `roles/recommender.iamViewer`,
`roles/cloudsql.viewer`, `roles/container.clusterViewer`, and
`roles/billing.viewer` on the billing account. With OAuth, the quota
project needs `roles/serviceusage.serviceUsageConsumer` and the
`cloudasset`, `securitycenter`, `recommender` and `cloudresourcemanager`
APIs enabled. Section D of each enriched report names the role behind each
gap it found.

## Testing without GCP

`scripts/pruebas/probar.sh` runs the whole baseline against a simulated
gcloud (`gcloud_simulado.py`, fictitious data with a known result), and
checks the read-only guard and the error classification. It needs Docker
and the gcloud image, no network and no credentials. From the skill's
`scripts` folder:

```bash
# macOS / Linux
docker run --rm --network none --entrypoint bash -v "$PWD:/s:ro" \
  gcr.io/google.com/cloudsdktool/google-cloud-cli:slim /s/pruebas/probar.sh
```

```powershell
# Windows
docker run --rm --network none --entrypoint bash -v "${PWD}:/s:ro" `
  gcr.io/google.com/cloudsdktool/google-cloud-cli:slim /s/pruebas/probar.sh
```

It prints one line per check and exits 0 when all of them pass. Run it
after changing any script in `linea_base/` or `guard.py`.
