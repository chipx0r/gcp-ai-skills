#!/usr/bin/env python3
"""Resumen consolidado de varios informes de gcp-security-audit (un proyecto cada uno).

Uso: python3 -I summarize.py <dir_informes> [salida.md] [--alcance "folder 123"]
Lee gcp-security-audit-<proyecto>-<fecha>.md (el más reciente por proyecto; no los ampliados)
y escribe RESUMEN-gcp-security-audit-<fecha>.md con: severidades por proyecto, hallazgos que se
repiten (con estrategia a escala), brechas de cobertura comunes y la lista de informes.
"""
import datetime as dt
import glob
import importlib.util
import os
import re
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("gcp_enrich", os.path.join(HERE, "enrich.py"))
E = importlib.util.module_from_spec(spec)
spec.loader.exec_module(E)

args = [a for a in sys.argv[1:]]
alcance = ""
if "--alcance" in args:
    i = args.index("--alcance"); alcance = args[i + 1]; del args[i:i + 2]
if not args:
    sys.exit(__doc__)
RDIR = args[0]
NOW = dt.datetime.now()
OUT = args[1] if len(args) > 1 else os.path.join(RDIR, "RESUMEN-gcp-security-audit-%s.md" % NOW.strftime("%Y%m%d-%H%M"))
NAME = re.compile(r"gcp-security-audit-(.+)-(\d{8}-\d{6})\.md$")

latest = {}
for p in glob.glob(os.path.join(RDIR, "gcp-security-audit-*.md")):
    m = NAME.search(os.path.basename(p))
    if m and (m.group(1) not in latest or m.group(2) > latest[m.group(1)][0]):
        latest[m.group(1)] = (m.group(2), p)
if not latest:
    sys.exit("summarize.py: no hay informes gcp-security-audit-*.md en %s" % RDIR)

ESCALA = {
    "sa_prim": "Aplicar iam.automaticIamGrantsForDefaultServiceAccounts en la organización y revisar con Policy Analyzer "
               "quién tiene owner/editor heredado de carpetas.",
    "key_old": "Forzar iam.disableServiceAccountKeyCreation en la organización (con excepciones documentadas) y migrar a "
               "Workload Identity Federation.",
    "fw_admin": "Política jerárquica de firewall a nivel organización que deniegue 22/3389 desde 0.0.0.0/0 salvo IAP.",
    "bucket_pub": "storage.publicAccessPrevention a nivel organización; excepciones por proyecto solo para sitios públicos.",
    "vm_identity": "Cuentas de servicio dedicadas por carga y retirar editor de la cuenta de Compute por defecto en todos los proyectos.",
    "personal": "iam.allowedPolicyMemberDomains con el ID de cliente de la organización.",
    "data_access": "Configurar auditConfigs a nivel organización (se heredan a todos los proyectos).",
    "orgpol": "Un solo paquete de políticas de organización a nivel raíz, primero en dry-run.",
    "budget": "Presupuesto por proyecto creado automáticamente en la fábrica de proyectos.",
    "vm_ssh": "compute.requireOsLogin a nivel organización.",
    "sql_open": "sql.restrictPublicIp y sql.restrictAuthorizedNetworks a nivel organización.",
    "scc_off": "Activar SCC a nivel organización (una sola acción cubre todos los proyectos).",
}

sev_rows, groups, gaps = [], defaultdict(lambda: dict(sev="Info", projects=set(), entry=None)), defaultdict(set)
for proj, (ts, p) in sorted(latest.items()):
    md = open(p, encoding="utf-8").read()
    rows = E.parse_findings(md)
    # conteos tal como los da el resumen ejecutivo del informe (los Info van en lista, no en tabla)
    cnt = Counter({m.group(1): int(m.group(2)) for m in re.finditer(r"^\| (High|Medium|Low|Info) \| (\d+) \| \d+ \|$", md, re.M)})
    sev_rows.append((proj, cnt, os.path.basename(p)))
    for g in E.ordered_groups(rows):
        key = g["entry"]["id"] if g["entry"]["id"] != "generic" else g["entry"]["nombre"]
        G = groups[key]
        G["entry"] = g["entry"]
        G["projects"].add(proj)
        if E.SEV_ORDER[g["sev"]] < E.SEV_ORDER[G["sev"]]:
            G["sev"] = g["sev"]
    for gp in E.parse_gaps(md):
        gaps[(gp["check"], re.sub(r"^\W+\s*", "", gp["status"]))].add(proj)

n = len(latest)
L = ["# Resumen de auditoría de seguridad GCP — %d proyectos\n" % n,
     "- **Generado:** %s" % NOW.strftime("%Y-%m-%d %H:%M"),
     "- **Alcance:** %s" % (alcance or "proyectos de la carpeta de informes"),
     "- **Fuente:** el informe más reciente de cada proyecto de esta corrida\n",
     "## Hallazgos por proyecto\n", "| Proyecto | High | Medium | Low | Info |", "|---|---|---|---|---|"]
for proj, c, _ in sorted(sev_rows, key=lambda x: (-x[1]["High"], -x[1]["Medium"], x[0])):
    L.append("| %s | %d | %d | %d | %d |" % (proj, c["High"], c["Medium"], c["Low"], c["Info"]))
tot = Counter()
for _, c, _ in sev_rows:
    tot.update(c)
L.append("| **Total** | **%d** | **%d** | **%d** | **%d** |" % (tot["High"], tot["Medium"], tot["Low"], tot["Info"]))

L += ["\n## Recomendaciones generales (programa multi-proyecto)\n",
      "| Hallazgo | Severidad máx. | Proyectos afectados | Acción |", "|---|---|---|---|"]
order = sorted(groups.values(), key=lambda g: (E.SEV_ORDER[g["sev"]], -len(g["projects"])))
for g in order:
    e = g["entry"]
    L.append("| %s | %s | %d/%d | %s |" % (e["nombre"], g["sev"], len(g["projects"]), n, e.get("accion") or "Ver informe del proyecto"))
for k, g in enumerate([g for g in order if g["sev"] in ("High", "Medium")], 1):
    e = g["entry"]
    L += ["\n### R%d %s\n" % (k, e["nombre"]),
          "**Proyectos:** %s\n" % ", ".join(sorted(g["projects"]))]
    if e.get("riesgo"):
        L.append("**Por qué importa:** %s\n" % e["riesgo"])
    if ESCALA.get(e["id"]):
        L.append("**Estrategia a escala:** %s\n" % ESCALA[e["id"]])

L.append("\n## Brechas de cobertura comunes\n")
if gaps:
    L += ["| Comprobación | Estado | Proyectos | Rol o acción necesaria |", "|---|---|---|---|"]
    for (check, st), ps in sorted(gaps.items(), key=lambda kv: -len(kv[1])):
        L.append("| %s | %s | %d/%d | %s |" % (check, st, len(ps), n, E.PERMISOS.get(check, "Ver detalle en el informe")))
    L.append("\n_Conceder los roles a nivel organización o carpeta cubre todos los proyectos de una vez._")
else:
    L.append("_Ninguna._")

L += ["\n## Proyectos\n", "| Proyecto | Informe |", "|---|---|"]
for proj, _, f in sorted(sev_rows):
    L.append("| %s | %s |" % (proj, f))
with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(L) + "\n")
print(OUT)
