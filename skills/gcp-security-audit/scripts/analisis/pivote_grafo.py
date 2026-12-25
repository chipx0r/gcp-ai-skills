#!/usr/bin/env python3
"""Pivote: a partir del grafo de activos dice DÓNDE mirar en vivo (bitácoras, Monitoring, llaves), en orden de prioridad.

Uso: pivote_grafo.py --graph <grafo_maestro_auditado.json> [--cruce <analisis_cruce_service_accounts.json>]
                     [--dias 90] [--apis servicio1,servicio2]
Si no se da --cruce, se busca junto al grafo. No llama a GCP.

Salida (texto):
  1. Proyectos, con las APIs de interés habilitadas y cuántas cuentas de servicio y llaves de usuario tienen.
  2. Cuentas de servicio priorizadas: por qué importan (llave de usuario, rol primitivo, rol que permite
     suplantar a otras cuentas, rol de IA) y sobre qué recurso tienen cada rol.
  3. Tabla uniqueId -> correo, para traducir la etiqueta credential_id de Cloud Monitoring.
  4. API keys sin restricción o que pueden llamar APIs de IA.
  5. Lista de proyectos a revisar en vivo, lista para usarse en un ciclo.
  6. Huecos: qué no trae el grafo.
"""
import argparse
import datetime
import json
import os
from collections import defaultdict

APIS_INTERES = [
    "aiplatform.googleapis.com", "generativelanguage.googleapis.com", "compute.googleapis.com",
    "container.googleapis.com", "run.googleapis.com", "cloudfunctions.googleapis.com", "dataflow.googleapis.com",
    "dataproc.googleapis.com", "bigquery.googleapis.com", "iamcredentials.googleapis.com",
]
APIS_IA = {"aiplatform.googleapis.com", "generativelanguage.googleapis.com"}
PRIMITIVOS = {"roles/owner", "roles/editor"}
# Roles con los que una cuenta puede actuar como otra cuenta de servicio o darse más acceso.
SUPLANTACION = {
    "roles/iam.serviceAccountTokenCreator", "roles/iam.serviceAccountUser", "roles/iam.serviceAccountKeyAdmin",
    "roles/iam.serviceAccountAdmin", "roles/iam.workloadIdentityUser", "roles/iam.securityAdmin",
    "roles/resourcemanager.projectIamAdmin", "roles/resourcemanager.folderIamAdmin",
    "roles/resourcemanager.organizationAdmin",
}
T_SA_KEY = "iam.googleapis.com/ServiceAccountKey"
T_SERVICE = "serviceusage.googleapis.com/Service"
T_APIKEY = "apikeys.googleapis.com/Key"
T_PROJECT = "cloudresourcemanager.googleapis.com/Project"
T_SA = "iam.googleapis.com/ServiceAccount"


def corto(recurso):
    """//cloudresourcemanager.googleapis.com/projects/x -> projects/x"""
    return recurso.split("googleapis.com/", 1)[-1] if recurso else ""


def dias_desde(fecha, hoy):
    try:
        return (hoy - datetime.datetime.strptime(fecha[:19], "%Y-%m-%dT%H:%M:%S")).days
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graph", required=True)
    ap.add_argument("--cruce")
    ap.add_argument("--dias", type=int, default=90, help="antigüedad a partir de la cual una llave se marca como vieja")
    ap.add_argument("--apis", help="APIs de interés separadas por coma (sustituye la lista por omisión)")
    args = ap.parse_args()
    apis = [a.strip() for a in args.apis.split(",")] if args.apis else APIS_INTERES
    cruce_ruta = args.cruce or os.path.join(os.path.dirname(args.graph), "analisis_cruce_service_accounts.json")
    with open(args.graph, encoding="utf-8") as f:
        grafo = json.load(f)
    # El primer elemento que escribe gcp-asset-graph es el encabezado con la fecha de generación; no es un activo.
    encabezado = next((n.get("Configuration") or {} for n in grafo if n.get("AssetType") == "_meta/GraphHeader"), {})
    grafo = [n for n in grafo if n.get("AssetType") != "_meta/GraphHeader"]
    with open(cruce_ruta, encoding="utf-8") as f:
        cruce = json.load(f)
    hoy = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    tipos = {n["AssetType"] for n in grafo}
    huecos = []

    # --- APIs habilitadas por proyecto (el nodo Service trae el número de proyecto; Project ya viene traducido).
    apis_proy = defaultdict(set)
    for n in grafo:
        if n["AssetType"] == T_SERVICE and (n["Configuration"] or {}).get("State") == "ENABLED":
            apis_proy[n["Project"]].add(n["Configuration"]["Service"])
    if T_SERVICE not in tipos:
        huecos.append("El grafo no trae APIs habilitadas (%s): no se sabe en qué proyectos está activa cada API." % T_SERVICE)
    if T_SA_KEY not in tipos:
        huecos.append("El grafo no trae llaves de cuentas de servicio (%s): las llaves de usuario no aparecen aquí; "
                      "hay que listarlas en vivo." % T_SA_KEY)
    if cruce and "UniqueId" not in cruce[0]:
        huecos.append("El cruce de cuentas de servicio es de una versión anterior: no trae UniqueId ni llaves.")

    sin_politica = sorted(n["Project"] or n["ResourceName"] for n in grafo if n["AssetType"] == T_PROJECT
                          and not n.get("IamBindings") and (n["Configuration"] or {}).get("lifecycleState", "ACTIVE") == "ACTIVE")
    if sin_politica:
        huecos.append("IAM INCOMPLETO: %d proyecto(s) activos sin política en el grafo (%s). Las cuentas con roles ahí NO "
                      "salen priorizadas: repite la extracción de IAM con --page-size=1000 o lee esas políticas en vivo."
                      % (len(sin_politica), ", ".join(sin_politica)))
    # --- Cuentas de servicio: motivos y puntaje.
    cuentas = []
    for s in cruce:
        roles = s.get("EffectivePermissions") or []
        llaves = [k for k in s.get("UserManagedKeys") or [] if not k.get("Disabled")]
        motivos, puntos = [], 0
        if llaves:
            edades = [dias_desde(k.get("ValidAfter"), hoy) for k in llaves]
            viejas = [e for e in edades if e is not None and e > args.dias]
            motivos.append("%d llave(s) de usuario%s" % (len(llaves), ", %d con más de %d días" % (len(viejas), args.dias) if viejas else ""))
            puntos += 4
        prim = sorted({r["Role"] for r in roles if r["Role"] in PRIMITIVOS})
        if prim:
            motivos.append("rol primitivo: " + ", ".join(prim))
            puntos += 3
        supl = sorted({r["Role"] for r in roles if r["Role"] in SUPLANTACION or (r["Role"] or "").endswith("serviceAgent")})
        if supl:
            motivos.append("puede actuar como otras cuentas: " + ", ".join(supl))
            puntos += 3
        ia = sorted({r["Role"] for r in roles if "aiplatform" in (r["Role"] or "") or "generativelanguage" in (r["Role"] or "")})
        if ia:
            motivos.append("rol de IA: " + ", ".join(ia))
            puntos += 2
        if s.get("Disabled"):
            motivos.append("DESHABILITADA")
            puntos = 1 if puntos else 0  # sigue en la lista, pero al final
        cuentas.append((puntos, s, llaves, motivos, roles))
    cuentas.sort(key=lambda c: (-c[0], c[1].get("Project") or "", c[1].get("ServiceAccountEmail") or ""))

    sas_proy, llaves_proy = defaultdict(int), defaultdict(int)
    for _, s, llaves, _, _ in cuentas:
        sas_proy[s.get("Project")] += 1
        llaves_proy[s.get("Project")] += len(llaves)

    proyectos = sorted({n["Project"] for n in grafo if n["AssetType"] == T_PROJECT and n["Project"]} | set(sas_proy) - {None})
    estado = {n["Project"]: (n["Configuration"] or {}).get("lifecycleState") for n in grafo if n["AssetType"] == T_PROJECT}

    print("# Pivote sobre %s" % os.path.basename(os.path.dirname(os.path.abspath(args.graph))))
    print("grafo generado: %s" % (encabezado.get("GeneratedAtUtc") or "sin dato (grafo sin encabezado)"))
    print("fecha de referencia: %s UTC | activos: %d | proyectos: %d | cuentas de servicio: %d"
          % (hoy.strftime("%Y-%m-%d %H:%M"), len(grafo), len(proyectos), len(cruce)))

    print("\n## 1. Proyectos")
    print("proyecto | estado | cuentas de servicio | llaves de usuario activas | APIs de interés habilitadas")
    for p in proyectos:
        hab = [a.split(".")[0] for a in apis if a in apis_proy.get(p, ())]
        print("%s | %s | %d | %d | %s" % (p, estado.get(p) or "-", sas_proy.get(p, 0), llaves_proy.get(p, 0),
                                          ", ".join(hab) if hab else ("(sin dato)" if T_SERVICE not in tipos else "-")))

    print("\n## 2. Cuentas de servicio priorizadas (las que no tienen ningún motivo se omiten)")
    for puntos, s, llaves, motivos, roles in cuentas:
        if not puntos:
            continue
        print("\n[%d] %s  (proyecto %s, uniqueId %s)" % (puntos, s["ServiceAccountEmail"], s.get("Project"), s.get("UniqueId") or "?"))
        print("    motivos: " + "; ".join(motivos))
        for k in llaves:
            print("    llave %s creada %s (%s días)" % (k["KeyId"][:12] + "…", (k.get("ValidAfter") or "?")[:10], dias_desde(k.get("ValidAfter"), hoy)))
        por_recurso = defaultdict(list)
        for r in roles:
            por_recurso[corto(r["TargetResource"])].append(r["Role"])
        for recurso in sorted(por_recurso):
            print("    %s: %s" % (recurso, ", ".join(sorted(set(por_recurso[recurso])))))

    print("\n## 3. uniqueId -> correo (credential_id de Monitoring = serviceaccount:<uniqueId>)")
    for s in sorted(cruce, key=lambda x: x.get("ServiceAccountEmail") or ""):
        print("%s | %s%s" % (s.get("UniqueId") or "?", s["ServiceAccountEmail"], " | deshabilitada" if s.get("Disabled") else ""))

    print("\n## 4. API keys")
    if T_APIKEY not in tipos:
        print("(el grafo no trae API keys)")
        huecos.append("El grafo no trae API keys (%s)." % T_APIKEY)
    for n in grafo:
        if n["AssetType"] != T_APIKEY:
            continue
        c = n["Configuration"] or {}
        notas = []
        if not c.get("ApiTargets"):
            notas.append("SIN restricción de API")
        elif APIS_IA & set(c["ApiTargets"]):
            notas.append("puede llamar APIs de IA")
        if not c.get("ClientRestrictions"):
            notas.append("SIN restricción de cliente (referrer, IP o app)")
        print("%s | %s | uid %s | creada %s | APIs: %s | %s" % (
            n["Project"], c.get("DisplayName"), c.get("Uid"), (c.get("CreateTime") or "?")[:10],
            ", ".join(c.get("ApiTargets") or []) or "todas", "; ".join(notas) or "restringida"))

    print("\n## 5. Dónde mirar en vivo")
    con_cuenta = sorted({s.get("Project") for p, s, _, _, _ in cuentas if p and s.get("Project") and not s.get("Disabled")})
    con_ia = sorted(p for p in proyectos if APIS_IA & apis_proy.get(p, set()))
    print("proyectos con cuentas priorizadas activas (%d): %s" % (len(con_cuenta), " ".join(con_cuenta)))
    print("proyectos con API de IA habilitada (%d): %s" % (len(con_ia), " ".join(con_ia) or ("(sin dato)" if T_SERVICE not in tipos else "-")))
    ambos = sorted(set(con_cuenta) & set(con_ia))
    print("primero estos, que cumplen ambas (%d): %s" % (len(ambos), " ".join(ambos) or "-"))
    print("en cada uno: bitácoras de las cuentas de la sección 2 por IP y agente; request_count de Monitoring por")
    print("credential_id para las APIs habilitadas; y request_count de iamcredentials (suplantación).")

    print("\n## 6. Huecos")
    for h in huecos or ["Ninguno del lado del grafo."]:
        print("- " + h)
    print("- El grafo es una foto: no dice si una llave o un rol se usó. Eso sale de bitácoras y Monitoring.")
    print("- Las cuentas eliminadas antes de la extracción no aparecen; sus bindings huérfanos sí quedan en las políticas.")


if __name__ == "__main__":
    main()
