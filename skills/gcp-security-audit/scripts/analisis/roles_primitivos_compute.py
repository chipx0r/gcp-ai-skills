#!/usr/bin/env python3
"""Roles primitivos y su relacion con Compute Engine. No llama a GCP: lee archivos ya extraidos.

Dos formas de uso:

  Con grafo (todo el alcance de una vez; opcional, solo si el grafo ya existe):
    roles_primitivos_compute.py --graph <grafo_maestro_auditado.json>

  Sin grafo (un proyecto por corrida, con la evidencia de 2a y 2c):
    roles_primitivos_compute.py --project <id> --policy <get-iam-policy.json> --instances <instances-list.json>

Salida:
  1. Cargas de computo presentes (solo con grafo).
  2. Cada instancia con su cuenta de servicio, sus scopes y los roles de esa cuenta.
  3. Cada cuenta de servicio con rol primitivo: donde lo tiene, que instancias la usan, sus llaves.
  4. Quien puede tomar control de una VM o de su cuenta (owner/editor y roles de suplantacion).
  5. Politicas de organizacion relacionadas (solo con grafo).
"""
import argparse
import collections
import json
import re

PRIMITIVOS = ("roles/owner", "roles/editor", "roles/viewer")
SUPLANTAR = (
    "roles/iam.serviceAccountUser",
    "roles/iam.serviceAccountTokenCreator",
    "roles/iam.serviceAccountKeyAdmin",
    "roles/iam.serviceAccountAdmin",
    "roles/compute.admin",
    "roles/compute.instanceAdmin",
    "roles/compute.instanceAdmin.v1",
    "roles/compute.osAdminLogin",
    "roles/compute.osLogin",
    "roles/iap.tunnelResourceAccessor",
)
DEFAULT_SA = re.compile(r"^\d+-compute@developer\.gserviceaccount\.com$")
CONTENEDORES = (
    "cloudresourcemanager.googleapis.com/Project",
    "cloudresourcemanager.googleapis.com/Folder",
    "cloudresourcemanager.googleapis.com/Organization",
)
CARGAS = re.compile(
    r"compute\.googleapis\.com/(Instance|InstanceTemplate|InstanceGroupManager)$|run\.googleapis|cloudfunctions"
    r"|composer|dataproc|dataflow|container\.googleapis|notebooks|aiplatform|appengine|workflows|cloudscheduler|cloudbuild"
)
POLITICAS = re.compile(
    r"automaticIamGrantsForDefaultServiceAccounts|disableServiceAccountKeyCreation|requireOsLogin|vmExternalIpAccess|requireShieldedVm"
)


def corto(nombre):
    return (nombre or "").rsplit("/", 1)[-1]


ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--graph")
ap.add_argument("--project")
ap.add_argument("--policy")
ap.add_argument("--instances")
a = ap.parse_args()
if not a.graph and not (a.project and a.policy and a.instances):
    ap.error("usa --graph, o bien --project con --policy e --instances")


def leer(ruta):
    with open(ruta, encoding="utf-8") as f:
        return json.load(f)


# Estructuras comunes a los dos modos
instancias = []                          # dict(proyecto, nombre, estado, zona, tipo, ips, tags, sas=[(email, [scopes])])
bindings = []                            # (rol, tipo, recurso, proyecto, miembro, condicion)
sa_nodo, llaves, nodos = {}, collections.defaultdict(list), []
sa_defecto, meta_proyecto = {}, {}       # proyecto -> cuenta por defecto de Compute / metadatos de proyecto (solo con grafo)

if a.graph:
    nodos = [n for n in leer(a.graph) if n.get("AssetType") != "_meta/GraphHeader"]
    for n in nodos:
        t, c = n["AssetType"], n.get("Configuration") or {}
        for b in n.get("IamBindings") or []:
            for m in b.get("members") or []:
                bindings.append((b.get("role"), corto(t), corto(n["ResourceName"]), n.get("Project"), m, bool(b.get("condition"))))
        if t == "compute.googleapis.com/Instance":
            instancias.append({
                "proyecto": n.get("Project"), "nombre": corto(n["ResourceName"]), "estado": c.get("Status"),
                "zona": c.get("Zone"), "tipo": c.get("MachineType"), "tags": c.get("Tags") or [],
                "ips": [ni["ExternalIP"] for ni in c.get("NetworkInterfaces") or [] if ni.get("ExternalIP")],
                "sas": [(s.get("Email") or "", s.get("Scopes") or []) for s in c.get("ServiceAccounts") or []],
            })
        elif t == "compute.googleapis.com/InstanceTemplate":
            # con que identidad naceran las VMs de un grupo administrado
            instancias.append({
                "proyecto": n.get("Project"), "nombre": "plantilla " + corto(n["ResourceName"]), "estado": "(plantilla)",
                "zona": "-", "tipo": c.get("MachineType"), "tags": c.get("Tags") or [],
                "ips": ["si, efimera"] if c.get("ExternalIP") else [],
                "sas": [(s.get("Email") or "", s.get("Scopes") or []) for s in c.get("ServiceAccounts") or []],
            })
        elif t == "container.googleapis.com/Cluster":
            for np in c.get("NodePools") or []:
                if "ServiceAccount" not in np:
                    continue                      # grafo anterior: sin la cuenta de los nodos
                instancias.append({
                    "proyecto": n.get("Project"), "nombre": "GKE %s, nodos %s" % (corto(n["ResourceName"]), np.get("Name")),
                    "estado": "(nodos)", "zona": c.get("Location"), "tipo": np.get("MachineType"), "tags": [],
                    "ips": [] if c.get("EnablePrivateNodes") else ["nodos publicos"],
                    "sas": [(np.get("ServiceAccount") or "default", np.get("OauthScopes") or [])],
                })
        elif t == "compute.googleapis.com/Project":
            if c.get("DefaultServiceAccount"):
                sa_defecto[n.get("Project")] = c["DefaultServiceAccount"].lower()
            meta_proyecto[n.get("Project")] = c.get("Metadata")
        elif t == "iam.googleapis.com/ServiceAccount":
            if DEFAULT_SA.match((c.get("Email") or "").lower()):
                sa_defecto.setdefault(n.get("Project"), (c.get("Email") or "").lower())
            sa_nodo[(c.get("Email") or "").lower()] = n
        elif t == "iam.googleapis.com/ServiceAccountKey":
            llaves[(c.get("ServiceAccount") or "").lower()].append(c)
else:
    for b in leer(a.policy).get("bindings") or []:
        for m in b.get("members") or []:
            bindings.append((b.get("role"), "Project", a.project, a.project, m, bool(b.get("condition"))))
    for i in leer(a.instances) or []:
        instancias.append({
            "proyecto": a.project, "nombre": i.get("name"), "estado": i.get("status"),
            "zona": corto(i.get("zone")), "tipo": corto(i.get("machineType")), "tags": (i.get("tags") or {}).get("items") or [],
            "ips": [ac["natIP"] for ni in i.get("networkInterfaces") or [] for ac in ni.get("accessConfigs") or [] if ac.get("natIP")],
            "sas": [(s.get("email") or "", s.get("scopes") or []) for s in i.get("serviceAccounts") or []],
        })

# "default" en los nodos de GKE = la cuenta por defecto de Compute del proyecto.
for i in instancias:
    i["sas"] = [(sa_defecto.get(i["proyecto"], e) if e == "default" else e, s) for e, s in i["sas"]]

roles = collections.defaultdict(list)    # miembro en minusculas -> [(rol, tipo, recurso, proyecto)]
for r, t, rec, p, m, _ in bindings:
    roles[m.lower()].append((r, t, rec, p))

print("== 1. Cargas de computo y servicios que por defecto corren con la SA default de Compute ==")
if a.graph:
    cuenta = collections.Counter((n.get("Project"), n["AssetType"]) for n in nodos if CARGAS.search(n["AssetType"]))
    for (p, t), c in sorted(cuenta.items(), key=lambda x: (str(x[0][0]), x[0][1])):
        print("  %-22s %-55s %d" % (p, t, c))
    print("  Tipos presentes en el grafo (lo que no esta aqui no se extrajo o no existe): "
          + ", ".join(sorted({n["AssetType"] for n in nodos})))
else:
    print("  (sin grafo: revisar en vivo GKE, Dataproc, Dataflow, Composer, Workbench, Cloud Run y Functions; ver 2c del skill)")

print("\n== 2. Instancias de Compute Engine: identidad, scopes y roles de esa identidad ==")
usadas = collections.defaultdict(list)
if not instancias:
    print("  ninguna instancia")
for i in sorted(instancias, key=lambda x: (str(x["proyecto"]), str(x["nombre"]))):
    print("  %s / %s  estado=%s  zona=%s  tipo=%s  IP publica=%s  tags=%s" % (
        i["proyecto"], i["nombre"], i["estado"], i["zona"], i["tipo"],
        ", ".join(i["ips"]) or "no", ",".join(i["tags"]) or "(ninguno)"))
    if not i["sas"]:
        print("      sin cuenta de servicio asociada")
    for email, scopes in i["sas"]:
        email = email.lower()
        usadas[email].append("%s/%s" % (i["proyecto"], i["nombre"]))
        sc = [corto(s) for s in scopes]
        marca = "  [DEFAULT de Compute]" if DEFAULT_SA.match(email) else ""
        print("      SA: %s%s" % (email, marca))
        print("      scopes: %s%s" % (", ".join(sc), "  <-- cloud-platform: el token alcanza todo lo que permitan los roles" if "cloud-platform" in sc else ""))
        rs = sorted(set(roles.get("serviceaccount:" + email, [])))
        if not rs:
            print("      roles: ninguno en los datos leidos")
        for r, t, rec, p in rs:
            print("      rol: %-45s en %s %s (%s)%s" % (r, t, rec, p, "  <-- PRIMITIVO" if r in PRIMITIVOS else ""))

print("\n== 3. Cuentas de servicio con rol primitivo: donde, quien las usa y sus llaves ==")
alguna = False
for m in sorted(roles):
    if not m.startswith("serviceaccount:"):
        continue
    prim = sorted({x for x in roles[m] if x[0] in PRIMITIVOS})
    if not prim:
        continue
    alguna = True
    email = m.split(":", 1)[1]
    if a.graph:
        nodo = sa_nodo.get(email)
        estado = "no esta en el grafo (agente de Google u otra organizacion)" if nodo is None else (
            "DESHABILITADA" if nodo["Configuration"].get("Disabled") else "habilitada")
    else:
        nodo, estado = None, "estado y llaves: ver 2a"
    print("  %s  [%s]%s" % (email, estado, "  [DEFAULT de Compute]" if DEFAULT_SA.match(email) else ""))
    for r, t, rec, p in prim:
        print("      %s en %s %s (%s)" % (r, t, rec, p))
    print("      instancias que corren con ella: %s" % (", ".join(usadas.get(email, [])) or "ninguna en los datos leidos"))
    if a.graph:
        um = [k for k in llaves.get(email, []) if k.get("KeyType") == "USER_MANAGED"]
        print("      llaves administradas por el usuario: %d%s" % (len(um), "".join(
            "  [creada %s%s]" % ((k.get("ValidAfter") or "?")[:10], ", deshabilitada" if k.get("Disabled") else "") for k in um)))
        refs = set()
        for n in nodos:
            if n["AssetType"] in ("iam.googleapis.com/ServiceAccount", "iam.googleapis.com/ServiceAccountKey", "compute.googleapis.com/Instance"):
                continue
            if email in json.dumps(n.get("Configuration") or {}).lower():
                refs.add("%s %s (%s)" % (corto(n["AssetType"]), corto(n["ResourceName"]), n.get("Project")))
        print("      otros activos que la referencian: %s" % ("; ".join(sorted(refs)) or "ninguno en el grafo"))
        for b in (nodo or {}).get("IamBindings") or []:
            print("      binding sobre la SA: %s -> %s" % (b.get("role"), ", ".join(b.get("members") or [])))
if not alguna:
    print("  ninguna")

print("\n== 4. Quien puede tomar control de una VM o de su cuenta (owner/editor y roles de suplantacion) ==")
con_vm = {i["proyecto"] for i in instancias}
por_recurso = collections.defaultdict(list)
for r, t, rec, p, m, cond in bindings:
    if t not in ("Project", "Folder", "Organization") or (t == "Project" and p not in con_vm):
        continue
    por_recurso[(t, rec, p)]
    if r in ("roles/owner", "roles/editor") or r in SUPLANTAR:
        por_recurso[(t, rec, p)].append((r, m, " [condicion]" if cond else ""))
if not por_recurso:
    print("  (ningun proyecto con instancias en los datos leidos)")
for (t, rec, p), filas in sorted(por_recurso.items(), key=str):
    print("  %s %s (%s)" % (t, rec, p or "-"))
    if not filas:
        print("      (sin bindings directos de owner/editor ni de suplantacion)")
    for r, m, c in sorted(set(filas)):
        print("      %-42s %s%s" % (r, m, c))

print("\n== 5. Metadatos y politicas de organizacion relacionadas ==")
if a.graph:
    for n in nodos:
        m = (n.get("Configuration") or {}).get("Metadata") if n["AssetType"] in (
            "compute.googleapis.com/Instance", "compute.googleapis.com/Project") else None
        if m is not None:
            print("  %s %s (%s): llaves=%s banderas=%s llaves SSH=%s usuarios=%s" % (
                "proyecto" if n["AssetType"].endswith("/Project") else "instancia", corto(n["ResourceName"]), n.get("Project"),
                ",".join(m.get("Keys") or []) or "ninguna", m.get("Flags") or {},
                "no visible" if m.get("SshKeyCount") is None else m.get("SshKeyCount"),
                ",".join(m.get("SshKeyUsers") or []) or "-"))
    print("  OJO: Cloud Asset Inventory omite `ssh-keys` y los metadatos de proyecto; «no visible» no es cero. "
          "Confirmar en vivo con metadatos_vm.py.")
    if not any((n.get("Configuration") or {}).get("Metadata") is not None for n in nodos
               if n["AssetType"] in ("compute.googleapis.com/Instance", "compute.googleapis.com/Project")):
        print("  metadatos: el grafo no los trae (version anterior); consultarlos en vivo con metadatos_vm.py")
    hay = False
    for n in nodos:
        if n["AssetType"] == "orgpolicy.googleapis.com/Policy":
            txt = json.dumps(n.get("Configuration") or {})
            if POLITICAS.search(txt):
                hay = True
                print("  %s (%s): %s" % (n["ResourceName"], n.get("Project"), txt[:400]))
    if not hay:
        print("  ninguna en el grafo de: automaticIamGrantsForDefaultServiceAccounts, disableServiceAccountKeyCreation, "
              "requireOsLogin, vmExternalIpAccess, requireShieldedVm (puede que no se hayan extraido)")
else:
    print("  (sin grafo: no revisado)")
