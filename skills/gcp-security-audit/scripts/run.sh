#!/usr/bin/env bash
# gcp-security-audit, línea base completa en Linux y macOS (bash 3.2 o posterior).
# Equivalente en Windows: run.ps1 (mismo contrato y misma salida).
# conectar -> listar proyectos -> recolectar -> analizar -> ampliar -> resumen.
#
# Uso:
#   run.sh (--project ID | --folder ID | --org ID) [--projects-file FILE]
#          [--sa-key FILE | --oauth] [--expected-account EMAIL] [--quota-project ID]
#          [--out-dir DIR] [--all] [--list-only] [--keep-raw] [--parallel N]
#          [--container NOMBRE] [--data-dir DIR]
#
#   --folder/--org   lista todos los proyectos ACTIVE debajo (todos los niveles) y audita cada uno.
#                    Si son más de 10, se detiene (código 4) y muestra la lista: repetir con --all o
#                    con --projects-file para elegir un subconjunto.
#   --projects-file  subconjunto del alcance: un id de proyecto por línea, # para comentarios.
#   --list-only      solo muestra la lista de proyectos del alcance.
#   --sa-key/--oauth solo hacen falta la primera vez (o si el contenedor ya no está autenticado).
#   --out-dir        destino de los informes. Por defecto ./reports-gcp
#   --keep-raw       conserva el JSON crudo (inventario sensible). Por defecto se borra.
#   --parallel       proyectos en paralelo (defecto 4).
#   --container      por defecto secaudit-<alcance>.
#   --data-dir       carpeta del host montada en /data. Por defecto ~/.cache/secaudit-<alcance>-data
#   Ajustes por entorno: SA_MAX, BUCKET_MAX, LOG_DAYS, LOG_MAX, SCC_MAX (ver linea_base/collect.sh).
#
# El host solo necesita bash y docker: la recolección y el análisis corren dentro del contenedor
# (linea_base/auditar.sh) con el Python que trae gcloud. Solo lectura contra GCP.
# Códigos de salida: 0 todo bien · 1 error · 3 algún proyecto sin informe · 4 más de 10 proyectos
# sin --all · 5 falta completar el login OAuth (ver gcp-cli-connect).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CONNECT="${GCP_CLI_CONNECT:-$HERE/../../gcp-cli-connect/scripts/connect.sh}"
die() { echo "gcp-security-audit: ERROR: $*" >&2; exit 1; }

PROJECT="" FOLDER="" ORG="" PFILE="" OUT_DIR="$PWD/reports-gcp" ALL=0 LIST_ONLY=0 KEEP_RAW=0 PAR=4 CONTAINER="" DATA_HOST=""
CONN=()
while [ $# -gt 0 ]; do
  case "$1" in
    --project)  PROJECT="${2:-}"; shift 2 ;;
    --folder)   FOLDER="${2:-}"; shift 2 ;;
    --org)      ORG="${2:-}"; shift 2 ;;
    --projects-file) PFILE="${2:-}"; shift 2 ;;
    --sa-key|--expected-account|--quota-project) CONN+=("$1" "${2:-}"); shift 2 ;;
    --oauth)    CONN+=(--oauth); shift ;;
    --out-dir)  OUT_DIR="${2:-}"; shift 2 ;;
    --all)      ALL=1; shift ;;
    --list-only) LIST_ONLY=1; shift ;;
    --keep-raw) KEEP_RAW=1; shift ;;
    --parallel) PAR="${2:-}"; shift 2 ;;
    --container) CONTAINER="${2:-}"; shift 2 ;;
    --data-dir) DATA_HOST="${2:-}"; shift 2 ;;
    -h|--help)  sed -n '2,29p' "$0"; exit 0 ;;
    *) die "argumento desconocido: $1" ;;
  esac
done
PID_RE='^[a-z][a-z0-9.:-]{4,61}[a-z0-9]$'
n_scope=0; for v in "$PROJECT" "$FOLDER" "$ORG"; do if [ -n "$v" ]; then n_scope=$((n_scope + 1)); fi; done
[ "$n_scope" -eq 1 ] || die "da exactamente un alcance: --project, --folder o --org"
if [ -n "$PROJECT" ]; then [[ "$PROJECT" =~ $PID_RE ]] || die "--project no parece un id de proyecto: $PROJECT"; fi
if [ -n "$FOLDER$ORG" ]; then [[ "$FOLDER$ORG" =~ ^[0-9]{6,20}$ ]] || die "--folder/--org deben ser numéricos"; fi
[[ "$PAR" =~ ^[1-9][0-9]?$ ]] || die "--parallel debe ser 1..99"
[ -f "$CONNECT" ] || die "no encuentro gcp-cli-connect en $CONNECT (instala ese skill junto a este o define GCP_CLI_CONNECT)"

if [ -n "$PROJECT" ]; then SCOPE="$PROJECT"; elif [ -n "$FOLDER" ]; then SCOPE="folder-$FOLDER"; else SCOPE="org-$ORG"; fi
SCOPE_SAFE=$(printf '%s' "$SCOPE" | tr ':.' '--')
[ -n "$CONTAINER" ] || CONTAINER="secaudit-$SCOPE_SAFE"
[ -n "$DATA_HOST" ] || DATA_HOST="$HOME/.cache/secaudit-$SCOPE_SAFE-data"

bash "$CONNECT" --container "$CONTAINER" "${CONN[@]+"${CONN[@]}"}" --mount "$DATA_HOST:/data"
docker exec "$CONTAINER" test -d /data ||
  die "el contenedor $CONTAINER existe pero no tiene /data montado (se creó sin --mount). Detenlo con: docker stop $CONTAINER, y repite."
docker exec "$CONTAINER" mkdir -p /opt/gcpaudit
docker cp "$HERE/linea_base/." "$CONTAINER:/opt/gcpaudit/" >/dev/null

# ---------------------------------------------------------------- lista de proyectos
PROJECTS=()
if [ -n "$PFILE" ]; then
  [ -r "$PFILE" ] || die "no puedo leer $PFILE"
  LISTA=$(sed -e 's/#.*//' -e 's/[[:space:]]//g' "$PFILE" | sed '/^$/d' | sort -u)
elif [ -n "$PROJECT" ]; then
  LISTA="$PROJECT"
else
  kind=folders; id="$FOLDER"; if [ -n "$ORG" ]; then kind=organizations; id="$ORG"; fi
  LISTA=$(docker exec "$CONTAINER" bash /opt/gcpaudit/auditar.sh list "$kind" "$id")
fi
while IFS= read -r p; do
  [ -n "$p" ] || continue
  [[ "$p" =~ $PID_RE ]] || die "id de proyecto inválido en la lista: $p"
  PROJECTS+=("$p")
done <<EOF
$LISTA
EOF
NP=${#PROJECTS[@]}
[ "$NP" -gt 0 ] || die "no hay proyectos en el alcance $SCOPE (¿permiso resourcemanager.projects.list?)"
echo "[run] alcance $SCOPE: $NP proyecto(s)"
if [ "$LIST_ONLY" -eq 1 ] || { [ -z "$PROJECT" ] && [ -z "$PFILE" ] && [ "$NP" -gt 10 ] && [ "$ALL" -eq 0 ]; }; then
  printf '  %s\n' "${PROJECTS[@]}"
  [ "$LIST_ONLY" -eq 0 ] || exit 0
  echo "[run] Son más de 10 proyectos: repite con --all, o con --projects-file para un subconjunto." >&2
  exit 4
fi

# ---------------------------------------------------------------- corrida dentro del contenedor
SELLO="$(date +%Y%m%d-%H%M%S)"; RUN="run-$SELLO"
rc=0
docker exec -e SA_MAX="${SA_MAX:-200}" -e BUCKET_MAX="${BUCKET_MAX:-300}" -e LOG_DAYS="${LOG_DAYS:-30}" \
  -e LOG_MAX="${LOG_MAX:-200}" -e SCC_MAX="${SCC_MAX:-2000}" \
  "$CONTAINER" bash /opt/gcpaudit/auditar.sh run "/data/$RUN" "$SELLO" "$SCOPE" "$PAR" "${PROJECTS[@]}" || rc=$?
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ] || die "la corrida terminó con código $rc dentro del contenedor"

[ -d "$DATA_HOST/$RUN/salida" ] || die "no encuentro $DATA_HOST/$RUN/salida: ¿--data-dir es la carpeta montada en /data de $CONTAINER?"
mkdir -p "$OUT_DIR"
cp -R "$DATA_HOST/$RUN/salida/." "$OUT_DIR/"
if [ "$KEEP_RAW" -eq 0 ]; then
  docker exec "$CONTAINER" rm -rf "/data/$RUN"       # lo creó el contenedor (root): se borra desde ahí
  echo "[done] datos crudos borrados (--keep-raw para conservarlos)"
else
  docker exec "$CONTAINER" chown -R "$(id -u):$(id -g)" "/data/$RUN" 2>/dev/null || true
  echo "[done] datos crudos en $DATA_HOST/$RUN (inventario sensible)"
fi
echo "[done] informes en $OUT_DIR · estado: $OUT_DIR/estado-$SELLO.tsv"
exit "$rc"
