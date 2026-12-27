#!/usr/bin/env python3
"""Guard de solo lectura para los comandos que van a GCP. Lo usan ejecutar.ps1 y ejecutar.sh.

Uso: guard.py <archivo_con_el_comando>      (dentro del contenedor, con el Python de gcloud)
Sale 0 si el comando es aceptable; 1 con el motivo en stderr si no.
Este archivo es ASCII puro a proposito: se envia al contenedor por stdin desde PowerShell o bash.

Regla (lista blanca): cada invocacion de gcloud, gsutil o bq debe terminar en un verbo de lectura
conocido. Lo que no se reconoce se rechaza.

  gcloud  despues de las banderas iniciales vienen las palabras del comando (grupos y verbo) hasta la
          siguiente bandera. La ultima palabra de grupo debe llevar a un verbo de READ_VERBS o con un
          prefijo de READ_PREFIXES. Ejemplo: `gcloud compute instances list --project=p`.
          Escribe las banderas con valor como --bandera=valor y despues del verbo.
  gsutil  ls, du, version, stat; `<config> get` (iam, lifecycle, versioning...); `notification list`.
  bq      ls, show, version.

Tambien se rechazan: kubectl; eval/source/exec e interpretes de shell (bash, sh...) que ejecutan
texto o archivos que este guard no ve; un comando tomado de una variable (salvo "$PY", el Python de
gcloud); imprimir tokens, --impersonate-service-account y --access-token-file; curl/wget con un
metodo distinto de GET.

No es el control: el control es una identidad de solo lectura. Esto es una red de seguridad contra
errores, no contra alguien que quiera saltarla (un script de Python puede hacer cualquier cosa).
"""
import re
import shlex
import sys

TOOLS = {"gcloud", "gsutil", "bq"}
READ_VERBS = {
    "list", "describe", "read", "ls", "info", "version", "help", "get-value", "lookup",
    "get-iam-policy", "get-ancestors-iam-policy", "get-ancestors", "get-effective-iam-policy",
    "get-effective-firewalls", "get-history", "get-shielded-identity",
    "search-all-resources", "search-all-iam-policies", "analyze-iam-policy", "analyze-org-policies",
    "analyze-org-policy-governed-assets", "analyze-org-policy-governed-containers",
}
READ_PREFIXES = ("list-", "describe-")
# Verbos que cambian algo o leen datos de negocio. Solo cuentan como palabra del comando a partir de la
# segunda (la primera es un grupo: `gcloud deploy ...` es Cloud Deploy). Evitan que un recurso llamado
# "list" o "describe" haga pasar un comando como `gcloud compute instances delete list`.
WRITE_VERBS = {
    "create", "delete", "update", "patch", "insert", "apply", "deploy", "undelete", "restore", "set", "unset",
    "enable", "disable", "import", "export", "move", "attach", "detach", "add", "remove", "reset", "stop", "start",
    "resize", "suspend", "resume", "cancel", "submit", "execute", "rotate", "upload", "write", "promote", "failover",
    "ssh", "scp", "cat", "cp", "mv", "rm", "rsync", "access", "destroy", "decrypt", "encrypt", "pull", "publish",
    "call", "invoke", "clone", "restart", "login", "revoke", "activate-service-account",
}
WRITE_PREFIXES = ("set-", "add-", "remove-", "delete-", "reset-", "create-", "update-", "clear-", "sign-",
                  "generate-", "print-")
GROUP_WORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
GSUTIL_READ = {"ls", "du", "version", "stat"}
GSUTIL_GET = {"iam", "acl", "defacl", "lifecycle", "versioning", "logging", "pap", "ubla", "bucketpolicyonly",
              "cors", "label", "retention", "web", "encryption", "requesterpays", "autoclass", "rpo"}
BQ_READ = {"ls", "show", "version"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "eval", "source", "exec", ".", "kubectl"}
PUNCT = set("();<>|&")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PY_IDIOM = re.compile(r"\bPY=(?!\"?\$\(gcloud info --format=[\"']value\(basic\.python_location\)[\"']\)\"?)")


def subshells(cmd):
    """Contenido de cada $(...) y <(...), con parentesis balanceados."""
    out, i = [], 0
    while True:
        m = re.compile(r"[$<]\(").search(cmd, i)
        if not m:
            return out
        depth, j = 1, m.end()
        while j < len(cmd) and depth:
            depth += {"(": 1, ")": -1}.get(cmd[j], 0)
            j += 1
        out.append(cmd[m.end():j - 1])
        i = m.end()


def segments(cmd):
    """Lista de comandos simples (listas de palabras), partidos en ; | & ( ) < > y saltos de linea."""
    out = []
    for line in cmd.splitlines():
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = "#"
        cur = []
        for tok in lex:
            if tok and set(tok) <= PUNCT:
                if cur:
                    out.append(cur)
                cur = []
            else:
                cur.append(tok)
        if cur:
            out.append(cur)
    return out


def check_gcloud(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 1
    path = []
    while i < len(args) and not args[i].startswith("-"):
        path.append(args[i])
        i += 1
    for n, w in enumerate(path):
        lw = w.lower()
        if n and (lw in WRITE_VERBS or lw.startswith(WRITE_PREFIXES)):
            return "verbo no permitido en gcloud: %s" % w
        if lw in READ_VERBS or lw.startswith(READ_PREFIXES):
            if lw.endswith("longrunning"):
                break
            return None
        if not GROUP_WORD.match(w):
            break
    return "gcloud sin un verbo de lectura reconocido: %s" % (" ".join(path) or "(ninguno)")


def check_gsutil(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 1
    pos = [a for a in args[i:] if not a.startswith("-")]
    if pos and (pos[0] in GSUTIL_READ or (pos[0] in GSUTIL_GET and pos[1:2] == ["get"])
                or pos[:2] == ["notification", "list"]):
        return None
    return "gsutil sin un verbo de lectura reconocido: %s" % " ".join(pos[:2])


def check_bq(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 1
    if i < len(args) and args[i] in BQ_READ:
        return None
    return "bq solo se permite con ls, show o version"


CHECKS = {"gcloud": check_gcloud, "gsutil": check_gsutil, "bq": check_bq}


def check(cmd):
    for inner in subshells(cmd) + re.findall(r"`([^`]*)`", cmd):
        m = check(inner)
        if m:
            return m
    if re.search(r"print-(access|identity)-token|impersonate-service-account|access-token-file|application-default\s+print", cmd):
        return "el comando imprime o usa tokens, o suplanta una cuenta"
    if PY_IDIOM.search(cmd):
        return "PY solo puede asignarse con $(gcloud info --format=\"value(basic.python_location)\")"
    try:
        segs = segments(cmd)
    except ValueError:
        return "no se pudo interpretar el comando (comillas sin cerrar)"
    for toks in segs:
        while toks and ASSIGN.match(toks[0]):
            toks = toks[1:]
        if not toks:
            continue
        head = toks[0]
        if head.startswith("$") and head not in ("$PY", "${PY}"):
            return "el comando sale de una variable o de una sustitucion (%s): no se puede revisar" % head[:30]
        for i, t in enumerate(toks):
            base = t.rsplit("/", 1)[-1]
            if base in SHELLS and (i == 0 or toks[i - 1].rsplit("/", 1)[-1] in ("xargs", "env", "time", "nohup", "sudo", "timeout")):
                return "%s no se permite: ejecuta algo que el guard no puede revisar" % base
            if base in ("curl", "wget"):
                rest = " ".join(toks[i + 1:])
                if re.search(r"(^|\s)(-X|--request)\s*(?!GET\b)[A-Za-z]+|--data|(^|\s)-d\b|--post|--upload|(^|\s)-T\b|--form|(^|\s)-F\b", rest):
                    return "curl/wget con un metodo distinto de GET"
            if base in TOOLS:
                m = CHECKS[base](toks[i + 1:])
                if m:
                    return m
                break
    return None


if __name__ == "__main__":
    motivo = check(open(sys.argv[1], encoding="utf-8").read())
    if motivo:
        print("guard: RECHAZADO (solo lectura): " + motivo, file=sys.stderr)
        sys.exit(1)
