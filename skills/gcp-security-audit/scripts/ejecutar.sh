#!/usr/bin/env bash
# Ejecuta un comando de solo lectura dentro del contenedor de gcloud y lo deja documentado en la
# carpeta de un caso. Equivalente en Linux/macOS de ejecutar.ps1: misma carpeta de caso y mismo
# formato de bitácora. Se puede llamar varias veces a la vez. Funciona con bash 3.2 (macOS).
#
# Uso:
#   ejecutar.sh --caso DIR_HOST --ruta-contenedor DIR_CONT --contenedor NOMBRE \
#               --descripcion "una línea" --salida archivo.json --comando 'gcloud ...' \
#               [--titulo "..."] [--sin-guardia]
#
#   --caso             carpeta del caso en el host; debe estar dentro de un montaje del contenedor
#   --ruta-contenedor  la misma carpeta vista desde el contenedor, p. ej. /data/caso-x
#   --contenedor       contenedor daemon de gcp-cli-connect
#   --titulo           título de la bitácora; solo se usa al crear el encabezado
#   --sin-guardia      omite guard.py y lo anota en la entrada: solo para una escritura que el
#                      usuario pidió y confirmó
#
# Por cada ejecución guarda, dentro de la carpeta del caso:
#   cmds/NNN.sh                el comando exacto
#   evidencia/NNN_<salida>     la salida estándar, sin modificar (y .err con la de error)
#   bitacora/NNN.md            la entrada de bitácora (inicio/fin UTC, código, bytes, SHA-256, comando)
# y regenera bitacora_comandos.md. La primera vez crea la estructura y copia analisis/*.py.
# Antes de ejecutar, guard.py (dentro del contenedor, con el Python de gcloud) rechaza lo que no sea
# de solo lectura sobre GCP; el rechazo también queda en la bitácora (código 126, sin ejecutar nada).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
die() { echo "ejecutar.sh: ERROR: $*" >&2; exit 1; }

CASO="" CONT_DIR="" CONTAINER="" DESC="" CMD="" SALIDA="" TITULO="" SIN_GUARDIA=0
while [ $# -gt 0 ]; do
  case "$1" in
    --caso)             CASO="${2:-}"; shift 2 ;;
    --ruta-contenedor)  CONT_DIR="${2%/}"; shift 2 ;;
    --contenedor)       CONTAINER="${2:-}"; shift 2 ;;
    --descripcion)      DESC="${2:-}"; shift 2 ;;
    --comando)          CMD="${2:-}"; shift 2 ;;
    --salida)           SALIDA="${2:-}"; shift 2 ;;
    --titulo)           TITULO="${2:-}"; shift 2 ;;
    --sin-guardia)      SIN_GUARDIA=1; shift ;;
    -h|--help)          sed -n '2,24p' "$0"; exit 0 ;;
    *) die "argumento desconocido: $1" ;;
  esac
done
if [ -z "$CASO" ] || [ -z "$CONT_DIR" ] || [ -z "$CONTAINER" ] || [ -z "$DESC" ] || [ -z "$CMD" ] || [ -z "$SALIDA" ]; then
  die "faltan argumentos (ver --help)"
fi
[[ "$SALIDA" =~ ^[A-Za-z0-9._-]+$ ]] || die "--salida debe ser un nombre de archivo simple"
case "$DESC" in *$'\n'*) die "--descripcion debe ser una sola línea" ;; esac

mkdir -p "$CASO"; CASO="$(cd "$CASO" && pwd)"
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
sha256() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
bytes() { wc -c < "$1" | tr -d ' '; }

# Candado portable (mkdir es atómico; macOS no trae flock). Evita que dos ejecuciones simultáneas
# tomen el mismo número o escriban la bitácora a la vez.
LOCK="$CASO/.bitacora.lock"; HELD=0
lock() {
  local i=0
  until mkdir "$LOCK" 2>/dev/null; do
    i=$((i + 1))
    [ "$i" -le 600 ] || die "no pude tomar $LOCK en 60 s. Si no hay otra ejecución en curso, bórralo: rmdir '$LOCK'"
    sleep 0.1
  done
  HELD=1
}
unlock() { rmdir "$LOCK" 2>/dev/null || true; HELD=0; }
trap 'if [ "$HELD" -eq 1 ]; then unlock; fi' EXIT

escribir_bitacora() {   # se llama con el candado tomado
  local enc="$CASO/bitacora/000_encabezado.md" ident ver
  if [ ! -f "$enc" ]; then
    ident=$(docker exec "$CONTAINER" gcloud config get-value account 2>/dev/null || true)
    ver=$(docker exec "$CONTAINER" gcloud version --format='value(core)' 2>/dev/null || true)
    cat > "$enc" <<EOF
# Bitácora de comandos — ${TITULO:-$(basename "$CASO")}

- **Identidad usada:** $ident
- **Herramienta:** gcloud $ver dentro del contenedor \`$CONTAINER\`
- **Regla:** todos los comandos son de solo lectura sobre GCP (guard.py rechaza los demás).
- **Cómo leerla:** cada entrada tiene su número, la hora de inicio en UTC y qué hace; debajo, la hora de fin, el
  código de salida, el archivo de salida con su SHA-256 y el comando exacto. El comando también queda en
  \`cmds/NNN.sh\` y la salida en \`evidencia/\`. Las entradas van en orden de número; cuando varios comandos
  corren al mismo tiempo, sus horas de inicio y fin se traslapan. Los comandos fallidos o rechazados se conservan.

EOF
  fi
  cat "$CASO"/bitacora/*.md > "$CASO/bitacora_comandos.md"
}

# 1) Preparar la carpeta (solo la primera vez), tomar número y dejar el comando en disco.
lock
mkdir -p "$CASO/cmds" "$CASO/evidencia" "$CASO/bitacora"
if [ ! -d "$CASO/analisis" ]; then
  mkdir -p "$CASO/analisis"; cp "$HERE"/analisis/*.py "$CASO/analisis/"
fi
ultimo=$(ls "$CASO/cmds" | grep -E '^[0-9]{3}\.sh$' | sort | tail -1 || true)
u="${ultimo%.sh}"; n=$(printf '%03d' $(( 10#${u:-0} + 1 )))
printf '%s\n' "$CMD" > "$CASO/cmds/$n.sh"
unlock

# 2) Revisar y ejecutar (fuera del candado, para que varios corran a la vez).
archivo="${n}_$SALIDA"; ruta="$CASO/evidencia/$archivo"
inicio=$(utc)
permitido=1
if [ "$SIN_GUARDIA" -eq 0 ]; then
  # guard.py viaja por stdin y corre con el Python que trae gcloud; su motivo queda en el .err de la evidencia.
  docker exec -i "$CONTAINER" sh -c 'for c in /usr/lib/google-cloud-sdk/platform/bundledpythonunix/bin/python3 $(command -v python3); do [ -x $c ] && PY=$c && break; done; [ -z $PY ] && PY=$(gcloud info --format=value\(basic.python_location\)); $PY -I - $1 2>$2' \
    guard "$CONT_DIR/cmds/$n.sh" "$CONT_DIR/evidencia/$archivo.err" < "$HERE/guard.py" || permitido=0
fi
if [ "$permitido" -eq 1 ]; then
  rc=0
  docker exec "$CONTAINER" bash -c "bash '$CONT_DIR/cmds/$n.sh' > '$CONT_DIR/evidencia/$archivo' 2> '$CONT_DIR/evidencia/$archivo.err'" || rc=$?
else
  rc=126
  : > "$ruta"
  # el .err lo creó el contenedor (root): en Linux el host puede no tener permiso de escribirlo
  [ -s "$ruta.err" ] || echo "guard: RECHAZADO: no se pudo ejecutar guard.py en el contenedor $CONTAINER" > "$ruta.err" 2>/dev/null || true
fi
fin=$(utc)

[ -f "$ruta" ] || die "no se creó $ruta. Revisa que --ruta-contenedor ($CONT_DIR) sea la carpeta $CASO vista desde el contenedor $CONTAINER."
nbytes=$(bytes "$ruta"); sha=$(sha256 "$ruta")
errb=0; [ -f "$ruta.err" ] && errb=$(bytes "$ruta.err")
nota=""
[ "$errb" -gt 0 ] && nota=" · Errores: \`evidencia/$archivo.err\` ($errb bytes)"
if [ "$permitido" -eq 0 ]; then nota="$nota · **Rechazado por guard.py, no se ejecutó**"
elif [ "$SIN_GUARDIA" -eq 1 ]; then nota="$nota · Sin guard.py (--sin-guardia)"; fi

# 3) Guardar la entrada y regenerar la bitácora completa.
lock
{
  printf '## %s — %s — %s\n\n' "$n" "$inicio" "$DESC"
  printf -- '- Fin: %s · Código de salida: %s\n' "$fin" "$rc"
  printf -- '- Salida: `evidencia/%s` (%s bytes, SHA-256 `%s`)%s\n\n' "$archivo" "$nbytes" "$sha" "$nota"
  printf '```bash\n%s\n```\n\n' "$CMD"
} > "$CASO/bitacora/$n.md"
escribir_bitacora
unlock

echo "$n rc=$rc bytes=$nbytes err=$errb $archivo"
if [ "$rc" -ne 0 ] && [ "$errb" -gt 0 ]; then echo "    $(head -2 "$ruta.err" | tr '\n' ' ')"; fi
