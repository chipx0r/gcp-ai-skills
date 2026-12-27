#!/usr/bin/env bash
# Prueba sin GCP ni red: línea base completa (auditar.sh -> collect.sh + sanitize.py + analyze.py +
# enrich.py + summarize.py) contra gcloud_simulado.py, más los casos de guard.py y de la
# clasificación de errores. Resultado conocido: sale con 0 si todo coincide.
#
# Corre DENTRO de la imagen de gcloud (el host no necesita Python). Desde la carpeta scripts del skill:
#
#   Linux/macOS:  docker run --rm --network none --entrypoint bash -v "$PWD:/s:ro" \
#                   gcr.io/google.com/cloudsdktool/google-cloud-cli:slim /s/pruebas/probar.sh
#   Windows:      docker run --rm --network none --entrypoint bash -v "${PWD}:/s:ro" `
#                   gcr.io/google.com/cloudsdktool/google-cloud-cli:slim /s/pruebas/probar.sh
set -uo pipefail
S="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d)"; mkdir -p "$T/bin"
PY=""
for c in /usr/lib/google-cloud-sdk/platform/bundledpythonunix/bin/python3 "$(command -v python3 2>/dev/null)"; do
  if [ -n "$c" ] && [ -x "$c" ]; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "probar.sh: no encuentro Python (corre esto dentro de la imagen de gcloud)"; exit 1; }
printf '#!/usr/bin/env bash\nexec "%s" -I "%s/pruebas/gcloud_simulado.py" "$@"\n' "$PY" "$S" > "$T/bin/gcloud"; chmod +x "$T/bin/gcloud"

fallos=0
ok() { if eval "$2"; then echo "  ok    $1"; else echo "  FALLA $1"; fallos=$((fallos + 1)); fi; }

echo "[probar] línea base con gcloud simulado"
SELLO=20260101-000000
PATH="$T/bin:$PATH" GCPAUDIT_PY="$PY" bash "$S/linea_base/auditar.sh" run "$T/run" "$SELLO" "folder-222222222222" 2 demo-proj-001 demo-proj-002
RC=$?
LISTA=$(PATH="$T/bin:$PATH" GCPAUDIT_PY="$PY" bash "$S/linea_base/auditar.sh" list folders 222222222222 | tr '\n' ' ')
O="$T/run/salida"; R="$O/gcp-security-audit-demo-proj-001-$SELLO.md"; D="$T/run/demo-proj-001"
ok "la corrida termina con 0"               '[ "$RC" -eq 0 ]'
ok "lista solo proyectos ACTIVE"            '[ "$LISTA" = "demo-proj-001 demo-proj-002 " ]'
ok "informe, cobertura y bitácora por proyecto" '[ -s "$R" ] && [ -s "${R%.md}.coverage.tsv" ] && [ -s "${R%.md}.comandos.tsv" ]'
ok "informe ampliado"                       'grep -q "^## Plan de acción priorizado" "$O/ampliados/$(basename "$R")"'
ok "resumen de varios proyectos"            'grep -q "| demo-proj-002 | 7 |" "$O/RESUMEN-gcp-security-audit-$SELLO.md"'
ok "estado con los dos proyectos ok"        '[ "$(grep -c "	ok	" "$O/estado-$SELLO.tsv")" -eq 2 ]'
ok "ningún secreto de metadatos en disco"   '! grep -rq "SECRETO-DE-PRUEBA" "$T/run"'
ok "usuarios SSH conservados (sin llaves)"  'grep -q "\"ana\"" "$D/raw/instances.json" && ! grep -q "AAAA" "$D/raw/instances.json"'
ok "SSH 0.0.0.0/0 High"                     'grep -q "^| High | Reglas de firewall abiertas" "$R"'
ok "443 abierto no es hallazgo"             '! grep -q "allow-web" "$R"'
ok "regla interna no es hallazgo"           '! grep -qE "internal \(" "$R"'
ok "VM cuenta por defecto + cloud-platform" 'grep -q "^| High | VM con cuenta por defecto" "$R"'
ok "SA con owner heredado de carpeta"       'grep -q "app@demo-proj-001.iam.gserviceaccount.com → owner (folder 222222222222)" "$R"'
ok "cuenta personal gmail"                  'grep -q "externo@gmail.com" "$R"'
ok "bucket público High"                    'grep -q "^| High | Buckets con acceso público" "$R"'
ok "Cloud SQL 0.0.0.0/0 High"               'grep -q "^| High | Cloud SQL con IP pública y red autorizada 0.0.0.0/0" "$R"'
ok "token de VM en logs High"               'grep -q "^| High | Cambios sensibles hechos con el token de una VM" "$R"'
ok "llave >90 días"                         'grep -qE "^\| (High|Medium) \| Llaves de cuenta de servicio gestionadas por el usuario con más de 90" "$R"'
ok "presupuesto ajeno no cubre"             'grep -q "Ningún presupuesto con alertas cubre" "$R"'
ok "OS Login forzado no se reporta"         '! grep -q "compute.requireOsLogin" "$R"'
ok "SCC sin permiso es brecha"              'grep -qE "^\| scc \| 🔒 denied" "$R"'
ok "Recommender apagado es brecha"          'grep -qE "^\| recommender_iam \| ❌ not_enabled" "$R"'
ok "GKE n/a no es brecha"                   '! grep -qE "^\| gke \|" "$R"'
ok "evidencia citada"                       'grep -qE "\[0[0-9]{2}(, [0-9]{3})*\]" "$R"'
ok "bitácora con SHA-256"                   '[ "$(awk -F"\t" "\$4==0 && length(\$7)==64" "$D/comandos.tsv" | wc -l)" -gt 10 ]'
ok "numeración de comandos sin repetidos"   '[ -z "$(cut -f1 "$D/comandos.tsv" | sort | uniq -d)" ]'

echo "[probar] clasificación de errores"
eval "$(sed -n '/^classify() {/,/^}/p' "$S/linea_base/collect.sh")"
c() { local got; got=$(classify "$2"); ok "$1 <= $2" "[ '$got' = '$1' ]"; }
c error       "ERROR: INVALID_ARGUMENT: bad filter for project 123401999888"
c error       "ERROR: something failed for projects/555403111"
c error       "ERROR: RESOURCE_EXHAUSTED: Quota exceeded for 77740422"
c denied      "ERROR: (gcloud.x) PERMISSION_DENIED: caller lacks x"
c denied      "HTTPError 403: forbidden"
c absent      "ERROR: (gcloud.org-policies.describe) NOT_FOUND: Requested entity was not found."
c not_enabled "API has not been used in project 111401111 before or it is disabled. SERVICE_DISABLED"
c unavailable "ERROR: Reauthentication failed"
c unavailable "ERROR: 401 UNAUTHENTICATED"

echo "[probar] guard.py (P = pasa, R = rechaza)"
g() {
  printf '%s\n' "$2" > "$T/c.sh"
  local r=R; "$PY" -I - "$T/c.sh" < "$S/guard.py" 2>/dev/null && r=P
  if [ "$r" = "$1" ]; then echo "  ok    $1  $2"; else echo "  FALLA esperado=$1 obtuvo=$r  $2"; fallos=$((fallos + 1)); fi
}
g P 'gcloud projects get-iam-policy p --format=json'
g P 'gcloud --project=p compute instances list --format=json'
g P "gcloud logging read 'protoPayload.methodName=\"SetIamPolicy\"' --project=p --freshness=30d --limit=200"
g P 'gcloud compute instances list --project=p --format=json | sort | uniq -c | sort -rn'
g P "gcloud compute firewall-rules list --filter='name~\"a|b\"'"
g P 'gcloud run services list --project=p'
g P 'gcloud deploy releases list --project=p'
g P 'gcloud asset list --folder=1 --content-type=iam-policy --page-size=1000 --format=json'
g P 'gcloud asset search-all-resources --scope=folders/1 --asset-types=cloudresourcemanager.googleapis.com/Project'
g P 'gcloud recommender insights list --insight-type=google.iam.policy.Insight --location=global --project=p'
g P 'gcloud scc settings describe --organization=1'
g P 'gcloud storage buckets get-iam-policy gs://b --format=json'
g P 'for p in a-proj b-proj; do gcloud projects describe $p --format=json; done'
g P 'PY=$(gcloud info --format="value(basic.python_location)"); "$PY" /data/caso/analisis/linea_tiempo_activity.py /data/caso/evidencia/001_log.json'
g P 'sha256sum /data/run/grafo_maestro_auditado.json'
g P 'gsutil ls -L -b gs://b'
g P 'gsutil iam get gs://b'
g P 'bq ls --project_id=p'
g P 'bq --format=prettyjson show p:ds.tabla'
g R 'gcloud compute instances delete vm --project=p'
g R 'gcloud compute instances delete list'
g R 'gcloud projects add-iam-policy-binding p --member=user:a@b.c --role=roles/owner'
g R 'gcloud auth print-access-token'
g R 'gcloud auth login'
g R 'gcloud storage cat gs://b/o'
g R 'gcloud storage cp gs://b/o /data/'
g R 'gcloud asset export --folder=1 --output-path=gs://b/x'
g R 'gcloud secrets versions access latest --secret=x'
g R 'gcloud secrets versions destroy 1 --secret=x'
g R 'gcloud compute reset-windows-password vm --zone=z'
g R 'gcloud sql users set-password root --instance=i --password=x'
g R 'gcloud compute instances add-access-config vm'
g R 'gcloud compute instances set-tags vm --tags=x'
g R 'gcloud compute ssh vm --command=id'
g R 'gcloud compute start-iap-tunnel vm 22'
g R 'gcloud compute instances get-serial-port-output vm'
g R 'gcloud kms decrypt --key=k --ciphertext-file=a --plaintext-file=-'
g R 'gcloud pubsub subscriptions pull s --auto-ack'
g R 'gcloud projects list --impersonate-service-account=a@b.iam.gserviceaccount.com'
g R 'gcloud container clusters get-credentials c && kubectl get pods'
g R 'G=gcloud; $G compute instances delete vm'
g R 'PY=gcloud; "$PY" compute instances delete vm'
g R 'X=$(gcloud compute instances delete vm)'
g R 'echo "$(gcloud compute instances delete vm)"'
g R "bash -c 'gcloud compute instances delete vm'"
g R 'echo gcloud compute instances delete vm | sh'
g R 'gcloud compute instances list | xargs gcloud compute instances delete'
g R 'gsutil iam ch allUsers:objectViewer gs://b'
g R 'gsutil cp gs://b/o .'
g R 'bq query "select 1"'
g R 'bq --project_id=p rm -f ds.tabla'
g R 'curl -X POST https://example.com/api'

echo "[probar] salida en $T · fallos: $fallos"
[ "$fallos" -eq 0 ]
