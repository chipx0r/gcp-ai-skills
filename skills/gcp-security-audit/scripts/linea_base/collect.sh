#!/usr/bin/env bash
# gcp-security-audit collector. Runs INSIDE the gcp-cli-connect container, one project per call.
# READ-ONLY: only list/describe/get-iam-policy/read calls. No exceptions.
#
# Usage: collect.sh <out_dir> <project_id>
#   <out_dir>/raw/*.json      outputs (instance/project metadata values are removed before saving;
#                             audit-log entries keep only who/what/when fields)
#   <out_dir>/coverage.tsv    check<TAB>scope<TAB>status<TAB>detail
#                             status: ok | absent | n/a | not_enabled | denied | unavailable | error
#   <out_dir>/comandos.tsv    n<TAB>start UTC<TAB>end UTC<TAB>rc<TAB>check<TAB>file<TAB>sha256<TAB>command
#   <out_dir>/meta.json
# Tunables (env): SA_MAX (200 service accounts), BUCKET_MAX (300), LOG_DAYS (30), LOG_MAX (200), SCC_MAX (2000)
# GCPAUDIT_PY: Python to use (auditar.sh sets it to the one bundled with gcloud).
set -u
OUT="$1"; P="$2"
HERE="$(cd "$(dirname "$0")" && pwd)"
RAW="$OUT/raw"; COV="$OUT/coverage.tsv"; CMDS="$OUT/comandos.tsv"
SA_MAX="${SA_MAX:-200}" BUCKET_MAX="${BUCKET_MAX:-300}" LOG_DAYS="${LOG_DAYS:-30}" LOG_MAX="${LOG_MAX:-200}" SCC_MAX="${SCC_MAX:-2000}"
PYBIN="${GCPAUDIT_PY:-python3}"
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
mkdir -p "$RAW"; : > "$COV"; : > "$CMDS"
N=0
# Unsanitized output never touches the mounted folder: it waits here, inside the container.
SCRATCH="$(mktemp -d)"; trap 'rm -rf "$SCRATCH"' EXIT

py() { "$PYBIN" -I "$@"; }

# HTTP codes only count when they are not part of a longer number (project numbers contain them by chance).
classify() {
  case " $1 " in
    *RESOURCE_EXHAUSTED*|*"Quota exceeded"*|*"quota exceeded"*|*[!0-9]429[!0-9]*) echo error ;;
    *"has not been used in project"*|*SERVICE_DISABLED*|*"API has not been enabled"*|*"is disabled"*|*"not been enabled"*) echo not_enabled ;;
    *PERMISSION_DENIED*|*"does not have"*|*"Permission denied"*|*"permission"*"denied"*|*"not authorized"*|*[!0-9]403[!0-9]*) echo denied ;;
    *"Reauthentication"*|*invalid_grant*|*UNAUTHENTICATED*|*"refresh token"*|*"There was a problem refreshing"*|*[!0-9]401[!0-9]*) echo unavailable ;;
    *NOT_FOUND*|*"was not found"*|*[!0-9]404[!0-9]*) echo absent ;;
    *) echo error ;;
  esac
}
cov() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$(printf '%s' "${4:-}" | tr '\t\r\n' '   ' | cut -c1-300)" >> "$COV"; }

# run <check> <scope-label> <raw-relative-file> <filter: none|meta> <command...>
run() {
  local check="$1" label="$2" rel="$3" filt="$4"; shift 4
  local file="$RAW/$rel" err rc st t0 t1 sha
  mkdir -p "$(dirname "$file")"
  N=$((N + 1)); t0=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  if [ "$filt" = meta ]; then
    err=$("$@" 2>&1 >"$SCRATCH/m.json" </dev/null); rc=$?
    if [ $rc -eq 0 ]; then
      py "$HERE/sanitize.py" "$SCRATCH/m.json" > "$file" || { rc=1; err="sanitize.py failed; the output was discarded"; }
    fi
    rm -f "$SCRATCH/m.json"
  else
    err=$("$@" 2>&1 >"$file" </dev/null); rc=$?
  fi
  t1=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  if [ $rc -eq 0 ]; then st=ok; err=""; sha=$(sha256sum "$file" | cut -d' ' -f1)
  else st=$(classify "$err"); rm -f "$file"; sha="-"; fi
  printf '%03d\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$N" "$t0" "$t1" "$rc" "$check" "raw/$rel" "$sha" "$(printf '%q ' "$@")" >> "$CMDS"
  cov "$check" "$label" "$st" "$err"
  [ "$st" = ok ]
}
api_on() { grep -qx "$1" "$OUT/apis.txt" 2>/dev/null; }
na() { cov "$1" "$P" "n/a" "API $2 no habilitada en el proyecto: no hay recursos de este tipo que revisar"; }
G=(gcloud --project="$P" --quiet)

# ---------------------------------------------------------------- proyecto y APIs
run project "$P" project.json none gcloud projects describe "$P" --format=json || { echo "[collect] $P: cannot describe project; see $COV" >&2; exit 2; }
if run services "$P" services.json none "${G[@]}" services list --enabled --format='json(config.name)'; then
  py -c 'import json,sys; [print(s["config"]["name"]) for s in json.load(open(sys.argv[1]))]' "$RAW/services.json" > "$OUT/apis.txt"
else
  # sin la lista de APIs, se intentan todas las consultas y el error de cada una dice si está apagada
  printf '%s\n' compute.googleapis.com storage.googleapis.com sqladmin.googleapis.com container.googleapis.com \
    logging.googleapis.com securitycenter.googleapis.com recommender.googleapis.com cloudbilling.googleapis.com > "$OUT/apis.txt"
fi

# ---------------------------------------------------------------- IAM y cuentas de servicio
run iam "$P" iam.json none gcloud projects get-iam-policy "$P" --format=json
run ancestors_iam "$P" ancestors_iam.json none gcloud projects get-ancestors-iam-policy "$P" --format=json
for c in iam.disableServiceAccountKeyCreation iam.managed.disableServiceAccountKeyCreation iam.allowedPolicyMemberDomains \
         storage.publicAccessPrevention compute.vmExternalIpAccess compute.requireOsLogin sql.restrictPublicIp \
         iam.automaticIamGrantsForDefaultServiceAccounts; do
  run orgpolicy "$c" "orgpolicy/$c.json" none "${G[@]}" org-policies describe "$c" --effective --format=json
done
if run service_accounts "$P" service_accounts.json none "${G[@]}" iam service-accounts list --format=json; then
  py -c 'import json,sys; [print(a["email"]) for a in json.load(open(sys.argv[1]))[:int(sys.argv[2])]]' \
    "$RAW/service_accounts.json" "$SA_MAX" > "$OUT/sa.txt"
  while read -r sa; do
    run sa_keys "$sa" "sa_keys/$sa.json" none "${G[@]}" iam service-accounts keys list --iam-account="$sa" --managed-by=user --format=json
  done < "$OUT/sa.txt"
fi

# ---------------------------------------------------------------- exposición y Compute
if api_on compute.googleapis.com; then
  run firewall "$P" firewall.json none "${G[@]}" compute firewall-rules list --format=json
  run networks "$P" networks.json none "${G[@]}" compute networks list --format=json
  run instances "$P" instances.json meta "${G[@]}" compute instances list --format=json
  run projectinfo "$P" projectinfo.json meta "${G[@]}" compute project-info describe --format=json
else
  for c in firewall networks instances projectinfo; do na "$c" compute; done
fi
if api_on storage.googleapis.com || api_on storage-api.googleapis.com || api_on storage-component.googleapis.com; then
  if run buckets "$P" buckets.json none "${G[@]}" storage buckets list --format=json; then
    py -c 'import json,sys; [print(b["name"]) for b in json.load(open(sys.argv[1]))[:int(sys.argv[2])]]' \
      "$RAW/buckets.json" "$BUCKET_MAX" > "$OUT/buckets.txt"
    while read -r b; do
      run bucket_iam "$b" "bucket_iam/$b.json" none "${G[@]}" storage buckets get-iam-policy "gs://$b" --format=json
    done < "$OUT/buckets.txt"
  fi
else
  na buckets storage
fi
if api_on sqladmin.googleapis.com; then
  run sql "$P" sql.json none "${G[@]}" sql instances list --format=json
else
  na sql sqladmin
fi
if api_on container.googleapis.com; then
  run gke "$P" gke.json none "${G[@]}" container clusters list --format=json
else
  na gke container
fi

# ---------------------------------------------------------------- bitácoras de auditoría
LOGF='protoPayload.methodName=("SetIamPolicy" OR "v1.compute.instances.setMetadata" OR "v1.compute.projects.setCommonInstanceMetadata" OR "google.iam.admin.v1.CreateServiceAccountKey" OR "google.iam.admin.v1.CreateServiceAccount" OR "GenerateAccessToken" OR "storage.setIamPermissions")'
run logging "$P" logging.json none "${G[@]}" logging read "$LOGF" --freshness="${LOG_DAYS}d" --limit="$LOG_MAX" \
  --format='json(timestamp,logName,protoPayload.methodName,protoPayload.serviceName,protoPayload.resourceName,protoPayload.authenticationInfo,protoPayload.requestMetadata.callerIp,protoPayload.requestMetadata.callerSuppliedUserAgent,protoPayload.status)'

# ---------------------------------------------------------------- servicios nativos
SCCF='state="ACTIVE" AND (severity="CRITICAL" OR severity="HIGH" OR severity="MEDIUM")'
if ! run scc "$P" scc.json none gcloud scc findings list "projects/$P" --filter="$SCCF" --limit="$SCC_MAX" --format=json; then
  # SCC v2 exige --location en versiones recientes de gcloud: un reintento con global
  if grep -q $'^scc\t'"$P"$'\t\\(error\\|absent\\)\t.*[Ll]ocation' "$COV"; then
    sed -i "/^scc\t$P\t/d" "$COV"
    run scc "$P" scc.json none gcloud scc findings list "projects/$P" --location=global --filter="$SCCF" --limit="$SCC_MAX" --format=json
  fi
fi
run recommender_iam "$P" recommender_iam.json none "${G[@]}" recommender recommendations list \
  --recommender=google.iam.policy.Recommender --location=global --format=json

# ---------------------------------------------------------------- facturación
if run billing "$P" billing.json none gcloud billing projects describe "$P" --format=json; then
  BA=$(py -c 'import json,sys; print((json.load(open(sys.argv[1])).get("billingAccountName") or "").split("/")[-1])' "$RAW/billing.json")
  if [ -n "$BA" ]; then
    run budgets "$BA" budgets.json none gcloud billing budgets list --billing-account="$BA" --format=json
  fi
fi

ACCT=$(gcloud config get-value account 2>/dev/null </dev/null); GVER=$(gcloud version --format='value(core)' 2>/dev/null </dev/null)
py -c '
import json, sys, datetime
print(json.dumps({"project": sys.argv[1], "collected_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                  "log_days": int(sys.argv[2]), "calls": int(sys.argv[3]), "account": sys.argv[4], "gcloud": sys.argv[5]}))' \
  "$P" "$LOG_DAYS" "$N" "$ACCT" "$GVER" > "$OUT/meta.json"
echo "[collect] $P: $N calls, $(cut -f3 "$COV" | sort | uniq -c | tr '\n' ' ')"
