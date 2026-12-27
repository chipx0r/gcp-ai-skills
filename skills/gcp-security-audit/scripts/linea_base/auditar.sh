#!/usr/bin/env bash
# gcp-security-audit, línea base. Corre DENTRO del contenedor de gcp-cli-connect; lo llaman run.ps1
# (Windows) y run.sh (Linux/macOS), que solo conectan, copian esta carpeta al contenedor y recogen la
# salida. Así el host no necesita Python ni herramientas GNU. Solo lectura contra GCP.
#
# Uso:
#   auditar.sh list <folders|organizations> <id>
#       imprime los proyectos ACTIVE debajo (todos los niveles), uno por línea.
#   auditar.sh run <dir_corrida> <sello> <alcance> <paralelo> <proyecto>...
#       por proyecto: collect.sh -> analyze.py -> enrich.py; al final summarize.py si hay más de uno.
#       <dir_corrida>/salida/   informes (.md, .coverage.tsv, .comandos.tsv), ampliados/, RESUMEN-*.md,
#                               estado-<sello>.tsv y, de los proyectos que fallaron, fallo-<proyecto>.log
#       <dir_corrida>/<proyecto>/   datos crudos (inventario sensible; el host los borra salvo --keep-raw)
#       Sale con 3 si algún proyecto no produjo informe.
# Ajustes por entorno: SA_MAX, BUCKET_MAX, LOG_DAYS, LOG_MAX, SCC_MAX (ver collect.sh).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"

# Python: el que trae gcloud (la imagen :slim no tiene python3 en el PATH).
PYBIN="${GCPAUDIT_PY:-}"
if [ -z "$PYBIN" ]; then
  for c in /usr/lib/google-cloud-sdk/platform/bundledpythonunix/bin/python3 "$(command -v python3 2>/dev/null)"; do
    if [ -n "$c" ] && [ -x "$c" ]; then PYBIN="$c"; break; fi
  done
fi
[ -n "$PYBIN" ] || PYBIN="$(gcloud info --format='value(basic.python_location)' 2>/dev/null)"
[ -n "$PYBIN" ] && [ -x "$PYBIN" ] || { echo "auditar.sh: ERROR: no encuentro Python en el contenedor" >&2; exit 1; }
export GCPAUDIT_PY="$PYBIN"
py() { "$PYBIN" -I "$@"; }
G() { gcloud --quiet "$@"; }

listar() {
  local kind="$1" id="$2" out cur ptype sub f
  out=$(G asset search-all-resources --scope="$kind/$id" --asset-types=cloudresourcemanager.googleapis.com/Project \
          --format='value(additionalAttributes.projectId,state)' 2>/dev/null | awk '$2=="ACTIVE"{print $1}')
  if [ -z "$out" ]; then
    echo "[run] Cloud Asset Inventory no disponible; recorro carpetas con Resource Manager" >&2
    local queue=("$kind/$id")
    while [ ${#queue[@]} -gt 0 ]; do
      cur="${queue[0]}"; queue=("${queue[@]:1}")
      ptype=folder; [ "${cur%%/*}" = organizations ] && ptype=organization
      out="$out"$'\n'"$(G projects list --filter="parent.type=$ptype AND parent.id=${cur#*/} AND lifecycleState=ACTIVE" --format='value(projectId)' 2>/dev/null)" ||
        echo "[run] WARN: no se pudieron listar proyectos de $cur" >&2
      if [ "$ptype" = organization ]; then sub=$(G resource-manager folders list --organization="${cur#*/}" --format='value(name)' 2>/dev/null || true)
      else sub=$(G resource-manager folders list --folder="${cur#*/}" --format='value(name)' 2>/dev/null || true); fi
      for f in $sub; do queue+=("$f"); done
    done
  fi
  printf '%s\n' "$out" | sed '/^[[:space:]]*$/d' | sort -u
}

uno() {
  # Cada proyecto escribe su propio archivo de estado: varios procesos agregando líneas al mismo archivo
  # pierden renglones en los montajes de Docker Desktop (Windows y macOS).
  local p="$1" d="$RUN/$1" log="$RUN/$1.log" dest
  if ! bash "$HERE/collect.sh" "$d" "$p" > "$log" 2>&1; then
    printf '%s\tfallo_recoleccion\t%s\n' "$p" "$(tail -1 "$log" | tr '\t' ' ')" > "$RUN/$p.estado"; cp "$log" "$OUT/fallo-$p.log"; return
  fi
  if awk -F'\t' '$3=="unavailable"{f=1} END{exit !f}' "$d/coverage.tsv"; then
    printf '%s\tcredencial_invalida\tla sesión o la llave dejó de servir durante la recolección; no se guardó informe\n' "$p" > "$RUN/$p.estado"
    cp "$log" "$OUT/fallo-$p.log"; return
  fi
  if ! py "$HERE/analyze.py" "$d" >> "$log" 2>&1; then
    printf '%s\tfallo_analisis\tver fallo-%s.log\n' "$p" "$p" > "$RUN/$p.estado"; cp "$log" "$OUT/fallo-$p.log"; return
  fi
  dest="$OUT/gcp-security-audit-$p-$SELLO.md"
  cp "$d/report.md" "$dest"; cp "$d/coverage.tsv" "${dest%.md}.coverage.tsv"; cp "$d/comandos.tsv" "${dest%.md}.comandos.tsv"
  py "$HERE/enrich.py" --out-dir "$OUT/ampliados" "$dest" >/dev/null 2>>"$log" ||
    echo "[run] WARN: enrich.py falló para $p; queda el informe simple" >&2
  printf '%s\tok\t%s\n' "$p" "$(basename "$dest")" > "$RUN/$p.estado"
  echo "[run] $p: $(tail -1 "$log")"
}

case "${1:-}" in
  list)
    [ $# -eq 3 ] || { echo "uso: auditar.sh list <folders|organizations> <id>" >&2; exit 1; }
    listar "$2" "$3" ;;
  run)
    [ $# -ge 6 ] || { echo "uso: auditar.sh run <dir_corrida> <sello> <alcance> <paralelo> <proyecto>..." >&2; exit 1; }
    RUN="$2"; SELLO="$3"; ALCANCE="$4"; PAR="$5"; shift 5
    OUT="$RUN/salida"; STATUS="$OUT/estado-$SELLO.tsv"
    mkdir -p "$OUT"
    echo "[run] $SELLO: recolectando $# proyecto(s), $PAR en paralelo"
    for p in "$@"; do
      while [ "$(jobs -rp | wc -l)" -ge "$PAR" ]; do wait -n || true; done
      uno "$p" &
    done
    wait
    for p in "$@"; do cat "$RUN/$p.estado" 2>/dev/null || printf '%s\tsin_estado\tel proceso del proyecto no terminó\n' "$p"; done > "$STATUS"
    OK=$(awk -F'\t' '$2=="ok"' "$STATUS" | wc -l)
    if [ "$OK" -gt 1 ]; then
      if R=$(py "$HERE/summarize.py" "$OUT" "$OUT/RESUMEN-gcp-security-audit-$SELLO.md" --alcance "$ALCANCE"); then
        mkdir -p "$OUT/ampliados"; cp "$R" "$OUT/ampliados/"; echo "[run] resumen: $(basename "$R")"
      else
        echo "[run] WARN: summarize.py falló; quedan los informes por proyecto" >&2
      fi
    fi
    echo "[run] $OK/$# proyecto(s) con informe"
    awk -F'\t' '$2!="ok"{print "  - " $1 ": " $2 " — " $3}' "$STATUS"
    [ "$OK" -eq "$#" ] || exit 3 ;;
  *)
    sed -n '2,15p' "$0"; exit 1 ;;
esac
