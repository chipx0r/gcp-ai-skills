#!/usr/bin/env python3
"""Auditoria de seguridad sobre un grafo maestro de activos de GCP (sin llamar a GCP).

Entrada: grafo_maestro_auditado.json generado por el skill gcp-asset-graph (tambien acepta
el del script anterior de PowerShell, donde los arreglos de un elemento vienen como valor suelto).
Salida: reporte en Markdown con hallazgos por severidad y los huecos de cobertura.

Solo usa la biblioteca estandar.
"""
import argparse
import ipaddress
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

T = "compute.googleapis.com/"
INSTANCE, FIREWALL, NETWORK, SUBNET = T + "Instance", T + "Firewall", T + "Network", T + "Subnetwork"
ADDRESS, SSLCERT = T + "Address", T + "SslCertificate"
TEMPLATE, COMPUTE_PROJECT = T + "InstanceTemplate", T + "Project"
BUCKET = "storage.googleapis.com/Bucket"
SQL = "sqladmin.googleapis.com/Instance"
GKE = "container.googleapis.com/Cluster"
SA = "iam.googleapis.com/ServiceAccount"
SA_KEY = "iam.googleapis.com/ServiceAccountKey"
APIKEY = "apikeys.googleapis.com/Key"
APIS_IA = {"aiplatform.googleapis.com", "generativelanguage.googleapis.com"}

SEVERIDADES = ["Alta", "Media", "Baja", "Info"]
INTERNET = {"0.0.0.0/0", "::/0"}
PUBLICOS = {"allUsers", "allAuthenticatedUsers"}
PRIMITIVOS = {"roles/owner", "roles/editor"}
PRIMITIVOS_TODOS = PRIMITIVOS | {"roles/viewer"}
SA_DEFAULT_COMPUTE = re.compile(r"^\d+-compute@developer\.gserviceaccount\.com$")
SCOPE_AMPLIO = "https://www.googleapis.com/auth/cloud-platform"
PUERTOS_SENSIBLES = {
    21: "FTP", 22: "SSH", 23: "Telnet", 445: "SMB", 1433: "SQL Server", 1521: "Oracle",
    2375: "Docker", 3306: "MySQL", 3389: "RDP", 4040: "Spark UI", 5432: "PostgreSQL",
    5900: "VNC", 6379: "Redis", 6443: "Kubernetes API", 8088: "YARN", 8888: "Jupyter",
    9200: "Elasticsearch", 9870: "WebHDFS", 10250: "Kubelet", 11211: "Memcached",
    18080: "Spark History", 27017: "MongoDB",
}


def lista(v):
    """Lista tolerante: None -> [], valor suelto -> [valor]."""
    if v is None or v == "" or v == {}:
        return []
    return v if isinstance(v, list) else [v]


def textos(v):
    return [x for x in lista(v) if isinstance(x, str) and x]


def nombre(ruta):
    return ruta.rsplit("/", 1)[-1] if ruta else ""


def reglas(v):
    """'tcp:443,8000-9000' -> (protocolo, [(ini, fin)]); sin puertos = todos."""
    out = []
    for r in textos(v):
        proto, _, puertos = r.partition(":")
        if not proto:
            continue
        rangos = []
        for p in filter(None, puertos.split(",")):
            ini, _, fin = p.partition("-")
            try:
                rangos.append((int(ini), int(fin or ini)))
            except ValueError:
                pass
        out.append((proto.lower(), rangos))
    return out


def puertos_sensibles(permitidos):
    """Texto con los puertos sensibles que permiten las reglas ('' si ninguno)."""
    hits = set()
    for proto, rangos in reglas(permitidos):
        if proto not in ("all", "tcp", "udp"):
            continue
        if not rangos:
            return "todos los puertos"
        for puerto in PUERTOS_SENSIBLES:
            if any(a <= puerto <= b for a, b in rangos):
                hits.add(puerto)
    if len(hits) > 8:
        return "rango amplio (%d puertos sensibles)" % len(hits)
    return ", ".join("%d %s" % (p, PUERTOS_SENSIBLES[p]) for p in sorted(hits))


def red(cidr):
    try:
        n = ipaddress.ip_network(cidr, strict=False)
        return n if n.version == 4 else None
    except (ValueError, TypeError):
        return None


class Reporte:
    def __init__(self):
        self.hallazgos = []  # (severidad, categoria, titulo, nota, columnas, filas)
        self.huecos = []

    def agregar(self, sev, cat, titulo, columnas, filas, nota=""):
        if filas:
            self.hallazgos.append((sev, cat, titulo, nota, columnas, filas))

    def hueco(self, texto):
        self.huecos.append(texto)


def celda(v):
    if isinstance(v, bool):
        return "sí" if v else "no"
    if v is None:
        return ""
    return str(v).replace("|", "\\|").replace("\n", " ")


def ordenar(filas):
    """Ordena filas que pueden traer None (por ejemplo, recursos sin proyecto)."""
    return sorted(filas, key=lambda f: ["" if c is None else str(c) for c in f])


def tabla(columnas, filas):
    out = ["| " + " | ".join(columnas) + " |", "|" + "---|" * len(columnas)]
    out += ["| " + " | ".join(celda(c) for c in f) + " |" for f in filas]
    return "\n".join(out)


# ---------------------------------------------------------------- revisiones

def revisar_red(g, rep):
    por_tipo = g["por_tipo"]
    entrada = [
        n for n in por_tipo[FIREWALL]
        if n["Configuration"].get("Direction") == "INGRESS"
        and not n["Configuration"].get("Disabled")
        and reglas(n["Configuration"].get("Allowed"))
    ]
    abiertas = [n for n in entrada if INTERNET & set(textos(n["Configuration"].get("SourceRanges")))]

    cols = ["Proyecto", "Regla", "VPC", "Tags destino", "Permite", "Puertos sensibles"]
    sens, resto = [], []
    for n in abiertas:
        c = n["Configuration"]
        ps = puertos_sensibles(c.get("Allowed"))
        fila = [n["Project"], nombre(n["ResourceName"]), c.get("Network"),
                ", ".join(textos(c.get("TargetTags"))) or "(toda la VPC)", "; ".join(textos(c.get("Allowed"))), ps]
        (sens if ps else resto).append(fila)
    rep.agregar("Alta", "Exposición de red", "Firewalls abiertos a Internet en puertos sensibles", cols, ordenar(sens),
                "Reglas de entrada activas con origen 0.0.0.0/0. «(toda la VPC)» también aparece cuando la regla "
                "apunta a cuentas de servicio, porque el grafo no guarda ese dato.")
    rep.agregar("Baja", "Exposición de red", "Otros firewalls abiertos a Internet", cols[:5], ordenar(f[:5] for f in resto),
                "Abiertos a 0.0.0.0/0 solo en puertos no sensibles (por ejemplo 80/443 o ICMP). Confirmar que sean servicios públicos.")

    # Instancias con IP publica y las reglas abiertas que las alcanzan (misma VPC y proyecto, por tags).
    alta, media = [], []
    for n in por_tipo[INSTANCE]:
        c = n["Configuration"]
        tags = set(textos(c.get("Tags")))
        for ni in lista(c.get("NetworkInterfaces")):
            if not ni.get("ExternalIP"):
                continue
            alcanzan = [
                f for f in abiertas
                if f["Project"] == n["Project"] and f["Configuration"].get("Network") == ni.get("Network")
                and (not textos(f["Configuration"].get("TargetTags")) or tags & set(textos(f["Configuration"].get("TargetTags"))))
            ]
            ps = puertos_sensibles([a for f in alcanzan for a in textos(f["Configuration"].get("Allowed"))])
            fila = [n["Project"], nombre(n["ResourceName"]), c.get("Status"), ni.get("ExternalIP"), ni.get("Network"),
                    ", ".join(sorted(nombre(f["ResourceName"]) for f in alcanzan)) or "(ninguna)", ps]
            (alta if ps else media).append(fila)
    cols = ["Proyecto", "Instancia", "Estado", "IP pública", "VPC", "Reglas abiertas que la alcanzan", "Puertos sensibles"]
    nota = ("El cruce es por proyecto y nombre de VPC: no ve reglas de una Shared VPC definidas en el proyecto anfitrión "
            "ni políticas de firewall jerárquicas.")
    rep.agregar("Alta", "Exposición de red", "Instancias con IP pública alcanzables desde Internet por puertos sensibles", cols, ordenar(alta), nota)
    rep.agregar("Media", "Exposición de red", "Otras instancias con IP pública", cols[:6], ordenar(f[:6] for f in media), nota)

    # Cloud SQL
    alta, media = [], []
    for n in por_tipo[SQL]:
        c = n["Configuration"]
        if not c.get("Ipv4Enabled"):
            continue
        redes = textos(c.get("AuthorizedNetworks"))
        fila = [n["Project"], nombre(n["ResourceName"]), c.get("DatabaseVersion"), ", ".join(redes) or "(ninguna)", c.get("RequireSsl")]
        (alta if INTERNET & set(redes) else media).append(fila)
    cols = ["Proyecto", "Instancia", "Versión", "Redes autorizadas", "Exige SSL"]
    rep.agregar("Alta", "Exposición de red", "Cloud SQL con IP pública abierta a 0.0.0.0/0", cols, ordenar(alta))
    rep.agregar("Media", "Exposición de red", "Cloud SQL con IP pública habilitada", cols, ordenar(media),
                "Preferir IP privada o Cloud SQL Auth Proxy; si la IP pública es necesaria, exigir SSL.")

    # GKE
    alta, media = [], []
    for n in por_tipo[GKE]:
        c = n["Configuration"]
        cidrs = textos(c.get("MasterAuthorizedCidrs"))
        fila = [n["Project"], nombre(n["ResourceName"]), c.get("Location"), bool(c.get("EnablePrivateEndpoint")),
                bool(c.get("EnablePrivateNodes")), ", ".join(cidrs) or "(sin restricción)"]
        if not c.get("EnablePrivateEndpoint") and (not c.get("MasterAuthorizedNetworksEnabled") or INTERNET & set(cidrs)):
            alta.append(fila)
        elif not c.get("EnablePrivateNodes"):
            media.append(fila)
    cols = ["Proyecto", "Clúster", "Ubicación", "Endpoint privado", "Nodos privados", "Redes autorizadas al plano de control"]
    rep.agregar("Alta", "Exposición de red", "GKE con plano de control público sin redes autorizadas", cols, ordenar(alta))
    rep.agregar("Media", "Exposición de red", "GKE con nodos públicos", cols, ordenar(media))
    return entrada


def revisar_buckets(g, rep):
    alta, baja = [], []
    for n in g["por_tipo"][BUCKET]:
        c = n["Configuration"]
        for b in lista(n.get("IamBindings")):
            pub = PUBLICOS & set(textos(b.get("members")))
            if pub:
                alta.append([n["Project"], nombre(n["ResourceName"]), b.get("role"), ", ".join(sorted(pub))])
        if c.get("PublicAccessPrevention") != "enforced" or not c.get("UniformBucketLevelAccess"):
            baja.append([n["Project"], nombre(n["ResourceName"]), c.get("PublicAccessPrevention") or "(sin valor)",
                         bool(c.get("UniformBucketLevelAccess"))])
    buckets = g["por_tipo"][BUCKET]
    sin_iam = sum(1 for n in buckets if not lista(n.get("IamBindings")))
    if sin_iam:
        rep.hueco("Buckets públicos por IAM: %d de %d buckets no traen política de IAM en el grafo (sin bindings o no visibles "
                  "para la identidad que lo extrajo), así que esa revisión no los cubre." % (sin_iam, len(buckets)))
    rep.agregar("Alta", "Buckets", "Buckets con acceso público por IAM", ["Proyecto", "Bucket", "Rol", "Miembro"], ordenar(alta))
    rep.agregar("Baja", "Buckets", "Buckets sin prevención de acceso público forzada o sin acceso uniforme",
                ["Proyecto", "Bucket", "Prevención de acceso público", "Acceso uniforme"], ordenar(baja),
                "«inherited» puede estar cubierto por una política de organización; el grafo no lo confirma por bucket.")


def revisar_iam(g, rep, dominios):
    publicos, usuarios, cuentas, borrados, externos, primitivos = [], [], [], [], [], []
    conteo_dominios = Counter()
    con_bindings = 0
    for n in g["nodos"]:
        bindings = lista(n.get("IamBindings"))
        con_bindings += bool(bindings)
        tipo, recurso = nombre(n["AssetType"]), nombre(n["ResourceName"])
        for b in bindings:
            rol = b.get("role")
            for m in textos(b.get("members")):
                if m in PUBLICOS and n["AssetType"] != BUCKET:
                    publicos.append([n["Project"], tipo, recurso, rol, m])
                if m.startswith("deleted:"):
                    borrados.append([n["Project"], tipo, recurso, rol, m.split("?", 1)[0]])
                    continue
                clase, _, ident = m.partition(":")
                if rol in PRIMITIVOS_TODOS:
                    primitivos.append([rol, tipo, recurso, n["Project"], clase, ident or m])
                if rol in PRIMITIVOS and clase == "user":
                    usuarios.append([n["Project"], tipo, recurso, rol, ident])
                if rol in PRIMITIVOS and clase == "serviceAccount":
                    cuentas.append([n["Project"], tipo, recurso, rol, ident])
                if clase in ("user", "group", "domain"):
                    dom = ident.rsplit("@", 1)[-1].lower()
                    conteo_dominios[dom] += 1
                    if dominios and dom not in dominios:
                        externos.append([n["Project"], tipo, recurso, rol, m])
    cols = ["Proyecto", "Tipo", "Recurso", "Rol", "Miembro"]
    rep.agregar("Alta", "IAM", "Recursos con acceso público (allUsers / allAuthenticatedUsers)", cols, ordenar(publicos))
    rep.agregar("Alta", "IAM", "Cuentas de servicio con roles primitivos (owner/editor)", cols, ordenar(cuentas),
                "Quien obtenga el token de la cuenta (por ejemplo desde el servidor de metadatos de una VM) actúa sobre todo el recurso.")
    rep.agregar("Media", "IAM", "Roles primitivos (owner/editor) asignados a usuarios individuales", cols, ordenar(usuarios),
                "Preferir grupos y roles predefinidos de menor alcance.")
    if dominios:
        rep.agregar("Media", "IAM", "Miembros de dominios fuera de los declarados como propios", cols, ordenar(externos),
                    "Dominios propios declarados: " + ", ".join(sorted(dominios)) + ".")
    else:
        rep.agregar("Info", "IAM", "Dominios de los usuarios y grupos con acceso", ["Dominio", "Bindings"],
                    [[d, c] for d, c in conteo_dominios.most_common()],
                    "No se declararon dominios propios (--domain), así que no se marcan externos; revisar la lista a mano.")
    orden_rol = {"roles/owner": 0, "roles/editor": 1, "roles/viewer": 2}
    primitivos.sort(key=lambda f: (orden_rol[f[0]], f[1], f[2], f[4], f[5]))
    por_rol = Counter(f[0] for f in primitivos)
    rep.agregar("Info", "IAM", "Roles primitivos en uso, por recurso (%s)" % (
                    ", ".join("%s: %d" % (nombre(r), por_rol[r]) for r in orden_rol if por_rol[r]) or "ninguno"),
                ["Rol", "Tipo de recurso", "Recurso", "Proyecto", "Clase de miembro", "Miembro"], primitivos,
                "Inventario completo de bindings directos con owner, editor o viewer, sea cual sea el miembro. "
                "«En uso» significa asignado: el grafo no dice si el permiso se ejerce (eso lo da IAM Recommender).")
    if con_bindings and not primitivos:
        rep.hueco("Roles primitivos: ningún binding directo con owner, editor o viewer en los %d nodos con políticas de IAM visibles." % con_bindings)
    rep.agregar("Baja", "IAM", "Bindings a principales eliminados", cols, ordenar(borrados),
                "Entradas huérfanas; conviene limpiarlas para que no las herede una identidad recreada.")
    if not con_bindings:
        rep.hueco("Ningún nodo del grafo trae `IamBindings`: las revisiones de IAM no se pudieron hacer "
                  "(grafo construido sin la extracción de políticas, o identidad sin visibilidad).")

    # Cuenta de servicio por defecto de Compute con scope cloud-platform.
    instancias = g["por_tipo"][INSTANCE]
    if instancias and not any("ServiceAccounts" in n["Configuration"] for n in instancias):
        rep.hueco("Las instancias del grafo no traen `ServiceAccounts` (grafo de una versión anterior): no se revisó "
                  "el uso de la cuenta de servicio por defecto con scope `cloud-platform`. Reconstruir el grafo con `gcp-asset-graph`.")
    # Roles de cada cuenta de servicio, en cualquier nodo del grafo.
    roles_sa = defaultdict(set)
    for n in g["nodos"]:
        for b in lista(n.get("IamBindings")):
            for m in textos(b.get("members")):
                if m.startswith("serviceAccount:"):
                    roles_sa[m.split(":", 1)[1].lower()].add(
                        (b.get("role"), "%s %s" % (nombre(n["AssetType"]), n["Project"] or nombre(n["ResourceName"]))))

    def alcance(scopes):
        s = {nombre(x) for x in scopes}
        if "cloud-platform" in s:
            return "todo lo que permitan los roles"
        partes = []
        for scope, texto in (("devstorage.full_control", "Storage: control total"), ("devstorage.read_write", "Storage: lectura y escritura"),
                             ("devstorage.read_only", "Storage: solo lectura"), ("bigquery", "BigQuery"),
                             ("compute", "Compute Engine: lectura y escritura"), ("compute.readonly", "Compute Engine: solo lectura"),
                             ("sqlservice.admin", "Cloud SQL: administración"), ("datastore", "Datastore"), ("pubsub", "Pub/Sub")):
            if scope in s:
                partes.append(texto)
        return "; ".join(partes) or "solo logs, métricas y trazas"

    # Cuenta por defecto de Compute de cada proyecto ("default" en los nodos de GKE).
    sa_defecto = {}
    for n in g["por_tipo"][SA]:
        email = (n["Configuration"].get("Email") or "").lower()
        if SA_DEFAULT_COMPUTE.match(email):
            sa_defecto[n["Project"]] = email
    for n in g["por_tipo"][COMPUTE_PROJECT]:
        if n["Configuration"].get("DefaultServiceAccount"):
            sa_defecto[n["Project"]] = n["Configuration"]["DefaultServiceAccount"].lower()

    # Cargas de Compute Engine con identidad: instancias, plantillas (las VMs que crearan los grupos
    # administrados) y nodos de GKE. (proyecto, nombre, estado, IP publica, cuentas, trae el campo)
    cargas = []
    for n in instancias:
        c = n["Configuration"]
        ips = ", ".join(ni.get("ExternalIP") for ni in lista(c.get("NetworkInterfaces")) if ni.get("ExternalIP"))
        cargas.append((n["Project"], nombre(n["ResourceName"]), c.get("Status"), ips, lista(c.get("ServiceAccounts")), "ServiceAccounts" in c))
    for n in g["por_tipo"][TEMPLATE]:
        c = n["Configuration"]
        cargas.append((n["Project"], "plantilla " + nombre(n["ResourceName"]), "(plantilla)",
                       "sí, efímera" if c.get("ExternalIP") else "", lista(c.get("ServiceAccounts")), True))
    gke_sin_dato = 0
    for n in g["por_tipo"][GKE]:
        for np in lista(n["Configuration"].get("NodePools")):
            if "ServiceAccount" not in np:
                gke_sin_dato += 1
                continue
            email = np.get("ServiceAccount") or "default"
            if email == "default":
                email = sa_defecto.get(n["Project"], "default")
            cargas.append((n["Project"], "GKE %s, nodos %s" % (nombre(n["ResourceName"]), np.get("Name")), "(nodos)",
                           "" if n["Configuration"].get("EnablePrivateNodes") else "nodos públicos",
                           [{"Email": email, "Scopes": np.get("OauthScopes")}], True))
    if gke_sin_dato:
        rep.hueco("%d grupos de nodos de GKE no traen su cuenta de servicio (grafo de una versión anterior): no entran en la "
                  "revisión de identidad de Compute Engine. Reconstruir el grafo con `gcp-asset-graph`." % gke_sin_dato)

    filas, alta, media, inventario, usadas = [], [], [], [], set()
    for proyecto, carga, estado, ips, cuentas_vm, con_campo in cargas:
        n = {"Project": proyecto, "ResourceName": carga}
        c = {"Status": estado}
        if not cuentas_vm and con_campo:
            inventario.append([n["Project"], nombre(n["ResourceName"]), c.get("Status"), ips or "no", "(sin cuenta de servicio)", "", "", ""])
        for sa in cuentas_vm:
            email = (sa.get("Email") or "").lower()
            usadas.add(email)
            if email == "default":
                usadas.update(e for e in roles_sa if SA_DEFAULT_COMPUTE.match(e))
            scopes = textos(sa.get("Scopes"))
            por_defecto = bool(SA_DEFAULT_COMPUTE.match(email)) or email == "default"
            amplio = SCOPE_AMPLIO in scopes
            prim = sorted("%s en %s" % (r, donde) for r, donde in roles_sa.get(email, ()) if r in PRIMITIVOS)
            otros = sum(1 for r, _ in roles_sa.get(email, ()) if r not in PRIMITIVOS)
            inventario.append([n["Project"], nombre(n["ResourceName"]), c.get("Status"), ips or "no",
                               email + (" (por defecto)" if por_defecto else ""), "; ".join(prim) or "ninguno", otros,
                               ", ".join(sorted(nombre(x) for x in scopes))])
            if por_defecto and amplio:
                filas.append([n["Project"], nombre(n["ResourceName"]), c.get("Status"), sa.get("Email"), ips or "(sin IP pública)"])
            elif prim:
                fila = [n["Project"], nombre(n["ResourceName"]), c.get("Status"), ips or "no", email, "; ".join(prim), alcance(scopes)]
                (alta if amplio or ips else media).append(fila)
    rep.agregar("Alta", "IAM", "Instancias con la cuenta de servicio por defecto y scope cloud-platform",
                ["Proyecto", "Instancia", "Estado", "Cuenta de servicio", "IP pública"], ordenar(filas),
                "Cualquier proceso de la VM puede pedir al servidor de metadatos un token con todos los permisos de esa cuenta.")
    cols = ["Proyecto", "Instancia", "Estado", "IP pública", "Cuenta de servicio", "Roles primitivos", "Alcance del token (scopes)"]
    nota = ("La cuenta con la que corre la VM tiene owner o editor. Los scopes limitan lo que el token puede hacer desde la VM: "
            "la columna de alcance dice hasta dónde llega quien lo obtenga del servidor de metadatos. Cambiar los scopes exige "
            "detener la instancia, así que el límite se sostiene mientras nadie con permisos de Compute la modifique.")
    rep.agregar("Alta", "IAM", "Instancias expuestas cuya cuenta de servicio tiene rol primitivo", cols, ordenar(alta),
                nota + " Aquí están las que tienen IP pública o scope cloud-platform; cruzar con los firewalls abiertos.")
    rep.agregar("Media", "IAM", "Instancias sin IP pública cuya cuenta de servicio tiene rol primitivo", cols, ordenar(media), nota)
    latentes = []
    for email in sorted(roles_sa):
        if SA_DEFAULT_COMPUTE.match(email) and email not in usadas:
            for r, donde in sorted(roles_sa[email]):
                if r in PRIMITIVOS:
                    latentes.append([donde, email, r])
    if instancias and not any("ServiceAccounts" in n["Configuration"] for n in instancias):
        latentes = []
    rep.agregar("Media", "IAM", "Cuentas de servicio por defecto de Compute con rol primitivo y sin instancias que las usen",
                ["Recurso", "Cuenta de servicio", "Rol"], latentes,
                "Riesgo latente: toda VM nueva del proyecto la toma por omisión, igual que GKE, Dataproc, Dataflow, Composer y "
                "Workbench (sin límite de scopes). El grafo solo ve instancias; esas otras cargas se confirman en vivo.")
    rep.agregar("Info", "IAM", "Identidad de las cargas de Compute Engine (%d)" % len(cargas),
                ["Proyecto", "Instancia", "Estado", "IP pública", "Cuenta de servicio", "Roles primitivos", "Otros roles", "Scopes"],
                ordenar(inventario),
                "Inventario completo: con qué cuenta corre cada instancia, plantilla de instancia y grupo de nodos de GKE, qué "
                "roles primitivos tiene esa cuenta y con qué scopes. El uso real del token y otras cargas (Cloud Run, Functions, "
                "Dataproc, Composer, Workbench) no están en el grafo: eso lo cubre el chequeo 2c de `gcp-security-audit`.")

    # Metadatos: llaves SSH y banderas, de la instancia y del proyecto. El grafo solo guarda nombres y banderas.
    meta_proy = {n["Project"]: n["Configuration"].get("Metadata") for n in g["por_tipo"][COMPUTE_PROJECT]}
    con_meta = [n for n in instancias if n["Configuration"].get("Metadata") is not None]
    if instancias and not con_meta:
        rep.hueco("Las instancias del grafo no traen `Metadata` (grafo de una versión anterior, o Cloud Asset Inventory no los "
                  "entregó): no se revisaron llaves SSH en metadatos, OS Login ni puerto serie.")
    if instancias:
        rep.hueco("Llaves SSH y OS Login: Cloud Asset Inventory no entrega la llave `ssh-keys` de los metadatos de las instancias "
                  "ni los metadatos comunes del proyecto, así que el grafo no puede afirmar que una instancia no tenga llaves SSH "
                  "ni que OS Login esté activo a nivel proyecto. Confirmarlo en vivo (chequeo 2c de `gcp-security-audit`, "
                  "`metadatos_vm.py`).")

    def bandera(mi, mp, clave):
        v = (mi.get("Flags") or {}).get(clave)
        if v is None:
            v = ((mp or {}).get("Flags") or {}).get(clave)
        return (v or "").lower() == "true"

    filas = []
    for n in con_meta:
        mi, mp = n["Configuration"]["Metadata"], meta_proy.get(n["Project"])
        oslogin = bandera(mi, mp, "enable-oslogin")
        bloquea = bandera(mi, {}, "block-project-ssh-keys")
        del_proy = 0 if (bloquea or not mp) else mp.get("SshKeyCount") or 0
        usuarios = sorted(set(mi.get("SshKeyUsers") or []) | set((mp or {}).get("SshKeyUsers") or [] if del_proy else []))
        serie = bandera(mi, mp, "serial-port-enable")
        otras = [k for k in mi.get("Keys") or [] if k in ("startup-script", "startup-script-url", "windows-startup-script-ps1",
                                                          "windows-startup-script-url", "sysprep-specialize-script-ps1", "user-data")]
        sb = (n["Configuration"].get("Shielded") or {}).get("SecureBoot")
        visible = lambda v: "no visible" if v is None else v
        if (mi.get("SshKeyCount") or del_proy) and not oslogin or serie or otras or sb is False:
            filas.append([n["Project"], nombre(n["ResourceName"]), "" if sb is None else sb, visible(mi.get("SshKeyCount")),
                          visible(mp.get("SshKeyCount") if mp else None), ", ".join(usuarios),
                          oslogin if (oslogin or mp or "enable-oslogin" in (mi.get("Flags") or {})) else "no visible",
                          serie, ", ".join(otras)])
    rep.agregar("Baja", "Higiene", "Instancias sin Secure Boot, con llaves SSH en metadatos, puerto serie o scripts de arranque",
                ["Proyecto", "Instancia", "Secure Boot", "Llaves SSH propias", "Llaves SSH del proyecto", "Usuarios", "OS Login",
                 "Puerto serie", "Scripts en metadatos"], ordenar(filas),
                "«no visible» = el inventario no entregó ese dato; no significa cero (ver Cobertura). Las llaves SSH en metadatos "
                "no caducan ni pasan por IAM; quien pueda editar metadatos (`setMetadata`) puede agregarse una. Los scripts de "
                "arranque corren como root en cada inicio y suelen llevar credenciales: el grafo solo guarda el nombre de la "
                "llave, nunca su contenido.")


def revisar_topologia(g, rep, entrada, patron_origen, patron_destino):
    redes = g["por_tipo"][NETWORK]
    clave = lambda n: "%s/%s" % (n["Project"], nombre(n["ResourceName"]))
    en_grafo = {clave(n) for n in redes}
    peerings = []
    for n in redes:
        for p in lista(n["Configuration"].get("Peerings")):
            if not isinstance(p, dict) or not p.get("PeeringName"):
                continue
            m = re.search(r"projects/([^/]+)/global/networks/([^/]+)", p.get("PeerNetwork") or "")
            hacia = "%s/%s" % (m.group(1), m.group(2)) if m else p.get("PeerNetwork")
            peerings.append((clave(n), p["PeeringName"], hacia, p.get("State")))
    pares = {(d, h) for d, _, h, _ in peerings}
    inactivos = [list(p) for p in peerings if p[3] != "ACTIVE"]
    sin_regreso = [list(p) for p in peerings if p[2] in en_grafo and (p[2], p[0]) not in pares]
    fuera = [list(p) for p in peerings if p[2] not in en_grafo]
    cols = ["Desde", "Peering", "Hacia", "Estado"]
    rep.agregar("Media", "Topología", "Peerings que no están activos", cols, ordenar(inactivos))
    rep.agregar("Baja", "Topología", "Peerings sin peering de regreso", cols, ordenar(sin_regreso))
    rep.agregar("Info", "Topología", "Peerings hacia VPCs fuera del grafo", cols, ordenar(fuera),
                "La VPC par pertenece a un proyecto que no está en la extracción (servicios administrados de Google u otra organización).")

    if patron_origen and patron_destino:
        subredes = g["por_tipo"][SUBNET]
        rangos = set()
        for n in subredes:
            if re.search(patron_origen, n["Project"] or ""):
                c = n["Configuration"]
                for cidr in [c.get("IPCidrRange")] + [s.get("ipCidrRange") for s in lista(c.get("SecondaryIpRanges")) if isinstance(s, dict)]:
                    r = red(cidr)
                    if r:
                        rangos.add(r)
        destino = [n for n in entrada if re.search(patron_destino, n["Project"] or "")]
        if not rangos or not destino:
            rep.hueco("Cruce entre entornos sin datos: subredes que coinciden con «%s» = %d, reglas de entrada que coinciden con «%s» = %d. "
                      "Revisar los patrones." % (patron_origen, len(rangos), patron_destino, len(destino)))
        filas = []
        for n in destino:
            c = n["Configuration"]
            coinciden = [s for s in textos(c.get("SourceRanges")) if s not in INTERNET and red(s) and any(red(s).overlaps(r) for r in rangos)]
            if coinciden:
                filas.append([n["Project"], nombre(n["ResourceName"]), ", ".join(coinciden),
                              ", ".join(textos(c.get("TargetTags"))) or "(toda la VPC)", "; ".join(textos(c.get("Allowed")))])
        rep.agregar("Media", "Topología", "Reglas de «%s» que aceptan rangos de «%s»" % (patron_destino, patron_origen),
                    ["Proyecto", "Regla", "Rangos de origen", "Tags destino", "Permite"], ordenar(filas),
                    "Solo implica acceso real si existe ruta entre las VPCs (peering, VPN o Shared VPC).")

    # Traslapes de CIDR entre subredes de VPCs distintas (bloquean un peering futuro).
    subs = []
    for n in g["por_tipo"][SUBNET]:
        c = n["Configuration"]
        r = red(c.get("IPCidrRange"))
        if r and c.get("Network") != "default":
            subs.append((r, "%s/%s" % (n["Project"], c.get("Network")), nombre(n["ResourceName"])))
    subs.sort(key=lambda s: (int(s[0].network_address), s[0].prefixlen))
    filas = []
    for i, (r1, vpc1, s1) in enumerate(subs):
        fin = int(r1.broadcast_address)
        for r2, vpc2, s2 in subs[i + 1:]:
            if int(r2.network_address) > fin:
                break
            if vpc1 != vpc2:
                filas.append([str(r1), vpc1, s1, str(r2), vpc2, s2])
    total = len(filas)
    rep.agregar("Info", "Topología", "Traslapes de CIDR entre subredes de VPCs distintas (%d)" % total,
                ["CIDR A", "VPC A", "Subred A", "CIDR B", "VPC B", "Subred B"], filas[:50],
                "No es un riesgo por sí mismo: impide conectar esas VPCs por peering o VPN sin NAT. "
                "Se excluyen las redes `default`." + (" Se muestran los primeros 50." if total > 50 else ""))

    reenvio = [[n["Project"], nombre(n["ResourceName"]), n["Configuration"].get("Status")]
               for n in g["por_tipo"][INSTANCE] if n["Configuration"].get("CanIpForward")]
    rep.agregar("Info", "Topología", "Instancias con reenvío de IP (canIpForward)", ["Proyecto", "Instancia", "Estado"], ordenar(reenvio),
                "Esperado en appliances de red y NAT; inesperado en servidores de aplicación.")


def revisar_higiene(g, rep):
    sin_tags = [[n["Project"], nombre(n["ResourceName"]), n["Configuration"].get("Status")]
                for n in g["por_tipo"][INSTANCE] if not textos(n["Configuration"].get("Tags"))]
    rep.agregar("Baja", "Higiene", "Instancias sin tags de red", ["Proyecto", "Instancia", "Estado"], ordenar(sin_tags),
                "Sin tags solo les aplican las reglas dirigidas a toda la VPC.")

    limite = datetime.now(timezone.utc) + timedelta(days=30)
    filas = []
    for n in g["por_tipo"][SSLCERT]:
        exp = n["Configuration"].get("ExpireTime")
        try:
            fecha = datetime.fromisoformat(exp.replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            continue
        if fecha <= limite:
            filas.append([n["Project"], nombre(n["ResourceName"]), n["Configuration"].get("Type"), exp,
                          ", ".join(textos(n["Configuration"].get("Domains")))])
    rep.agregar("Media", "Higiene", "Certificados SSL vencidos o que vencen en 30 días",
                ["Proyecto", "Certificado", "Tipo", "Vence", "Dominios"], ordenar(filas))

    libres = [[n["Project"], nombre(n["ResourceName"]), n["Configuration"].get("Address"), n["Configuration"].get("Region")]
              for n in g["por_tipo"][ADDRESS]
              if n["Configuration"].get("AddressType") == "EXTERNAL" and n["Configuration"].get("Status") == "RESERVED"]
    rep.agregar("Baja", "Higiene", "IPs públicas reservadas sin uso", ["Proyecto", "Dirección", "IP", "Región"], ordenar(libres))


def revisar_llaves(g, rep, dias):
    """Llaves de cuentas de servicio creadas por usuarios y API keys sin restricción."""
    llaves = g["por_tipo"][SA_KEY]
    if not llaves:
        rep.hueco("El grafo no trae llaves de cuentas de servicio (`%s`): no se revisó su antigüedad. Reconstruir el grafo "
                  "con `gcp-asset-graph` (lista de tipos actual) o listarlas en vivo con `gcp-security-audit`." % SA_KEY)
    deshabilitada = {(n["Configuration"].get("Email") or "").lower(): bool(n["Configuration"].get("Disabled"))
                     for n in g["por_tipo"][SA]}
    ahora = datetime.now(timezone.utc)
    viejas, recientes = [], []
    for n in llaves:
        c = n["Configuration"]
        if c.get("KeyType") != "USER_MANAGED" or c.get("Disabled"):
            continue
        try:
            edad = (ahora - datetime.fromisoformat((c.get("ValidAfter") or "").replace("Z", "+00:00"))).days
        except ValueError:
            edad = None
        cuenta = c.get("ServiceAccount") or ""
        vence = c.get("ValidBefore") or ""
        fila = [n["Project"], cuenta, (c.get("KeyId") or "")[:12] + "…", (c.get("ValidAfter") or "")[:10], edad,
                "sin vencimiento" if vence.startswith("9999") else vence[:10], deshabilitada.get(cuenta.lower(), False)]
        (viejas if edad is None or edad > dias else recientes).append(fila)
    cols = ["Proyecto", "Cuenta de servicio", "Llave", "Creada", "Días", "Vence", "Cuenta deshabilitada"]
    por_edad = lambda f: (-(f[4] if f[4] is not None else 10 ** 6), str(f[0]), f[1])
    nota = ("Una llave de usuario es un archivo descargable que vale fuera de GCP hasta que alguien la borra. "
            "El grafo no dice si se usa ni desde dónde: eso sale de las bitácoras. Una cuenta deshabilitada no puede "
            "usar su llave, pero la llave revive si la cuenta se rehabilita.")
    rep.agregar("Media", "Llaves", "Llaves de cuentas de servicio creadas por usuarios con más de %d días" % dias,
                cols, sorted(viejas, key=por_edad), nota)
    rep.agregar("Baja", "Llaves", "Otras llaves de cuentas de servicio creadas por usuarios (hasta %d días)" % dias,
                cols, sorted(recientes, key=por_edad), nota)

    claves = g["por_tipo"][APIKEY]
    if not claves:
        rep.hueco("El grafo no trae API keys (`%s`): no existen, no se extrajeron o no son visibles; no se revisaron "
                  "sus restricciones." % APIKEY)
    alta, media = [], []
    for n in claves:
        c = n["Configuration"]
        apis = textos(c.get("ApiTargets"))
        cliente = textos(c.get("ClientRestrictions"))
        ia = sorted(APIS_IA & set(apis))
        fila = [n["Project"], c.get("DisplayName") or nombre(n["ResourceName"]), c.get("Uid"), (c.get("CreateTime") or "")[:10],
                ", ".join(apis) or "(todas las habilitadas)",
                ", ".join(x.replace("KeyRestrictions", "") for x in cliente) or "(ninguna)"]
        if not apis:
            alta.append(fila + ["sin restricción de API"])
        elif ia and not cliente:
            alta.append(fila + ["puede llamar APIs de IA sin restricción de cliente"])
        elif not cliente:
            media.append(fila + ["sin restricción de cliente"])
    cols = ["Proyecto", "API key", "UID", "Creada", "APIs permitidas", "Restricción de cliente", "Motivo"]
    rep.agregar("Alta", "Llaves", "API keys sin restricción de API o que alcanzan APIs de IA sin restricción de cliente",
                cols, ordenar(alta),
                "Quien obtenga la cadena de la key (de código de cliente o de un repositorio) puede llamar esas APIs con "
                "cargo al proyecto. El grafo solo guarda las restricciones, nunca la cadena de la key.")
    rep.agregar("Media", "Llaves", "API keys limitadas por API pero sin restricción de cliente", cols, ordenar(media),
                "Agregar restricción por referrer, IP o aplicación.")


def revisar_cambios(g, anterior, rep):
    huella = lambda n: json.dumps([n.get("Configuration"), n.get("IamBindings")], sort_keys=True)
    antes = {n["ResourceName"]: n for n in anterior}
    ahora = {n["ResourceName"]: n for n in g["nodos"]}
    grupos = {
        "Nuevo": [n for k, n in ahora.items() if k not in antes],
        "Eliminado": [n for k, n in antes.items() if k not in ahora],
        "Modificado": [n for k, n in ahora.items() if k in antes and huella(n) != huella(antes[k])],
    }
    resumen = []
    for cambio, nodos in grupos.items():
        for tipo, cant in sorted(Counter(n["AssetType"] for n in nodos).items()):
            resumen.append([cambio, tipo, cant])
    rep.agregar("Info", "Cambios contra la línea base", "Resumen de cambios por tipo", ["Cambio", "Tipo", "Cantidad"], resumen)
    for cambio, nodos in grupos.items():
        filas = ordenar([n["AssetType"], n.get("Project"), n["ResourceName"]] for n in nodos)
        rep.agregar("Info", "Cambios contra la línea base", "%s (%d)" % (cambio, len(filas)),
                    ["Tipo", "Proyecto", "Recurso"], filas[:100], "Se muestran los primeros 100." if len(filas) > 100 else "")
    if not any(grupos.values()):
        rep.hueco("Comparación contra la línea base: sin diferencias.")


# ---------------------------------------------------------------- principal

ENCABEZADO = "_meta/GraphHeader"


def cargar(ruta):
    """Regresa (nodos, encabezado). El encabezado es el primer elemento que escribe gcp-asset-graph; no es un activo."""
    with open(ruta, encoding="utf-8-sig") as f:
        nodos = json.load(f)
    for n in nodos:
        if not isinstance(n.get("Configuration"), dict):
            n["Configuration"] = {}
    encabezado = next((n["Configuration"] for n in nodos if n.get("AssetType") == ENCABEZADO), {})
    return [n for n in nodos if n.get("AssetType") != ENCABEZADO], encabezado


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graph", required=True, help="grafo_maestro_auditado.json")
    ap.add_argument("--out", help="reporte Markdown (por omisión, auditoria_grafo.md junto al grafo)")
    ap.add_argument("--baseline", help="grafo anterior para reportar cambios")
    ap.add_argument("--domain", action="append", default=[], help="dominio propio; repetible. Marca como externos los demás")
    ap.add_argument("--env-src", help="regex de proyectos del entorno origen (p. ej. dev)")
    ap.add_argument("--env-dst", help="regex de proyectos del entorno destino (p. ej. prod)")
    ap.add_argument("--scope", default="", help="texto del alcance para el encabezado del reporte")
    ap.add_argument("--key-days", type=int, default=90,
                    help="días a partir de los cuales una llave de cuenta de servicio creada por un usuario se reporta como vieja")
    args = ap.parse_args()
    if bool(args.env_src) != bool(args.env_dst):
        ap.error("--env-src y --env-dst van juntos")

    nodos, encabezado = cargar(args.graph)
    por_tipo = defaultdict(list)
    for n in nodos:
        por_tipo[n.get("AssetType")].append(n)
    g = {"nodos": nodos, "por_tipo": por_tipo}

    rep = Reporte()
    entrada = revisar_red(g, rep)
    revisar_buckets(g, rep)
    revisar_iam(g, rep, {d.lower() for d in args.domain})
    revisar_topologia(g, rep, entrada, args.env_src, args.env_dst)
    revisar_higiene(g, rep)
    revisar_llaves(g, rep, args.key_days)
    if args.baseline:
        anterior, enc_anterior = cargar(args.baseline)
        revisar_cambios(g, anterior, rep)

    revisados = [INSTANCE, FIREWALL, NETWORK, SUBNET, BUCKET, SQL, GKE, SSLCERT, ADDRESS]
    ausentes = [t for t in revisados if not por_tipo[t]]
    if ausentes:
        rep.hueco("Tipos sin ningún activo en el grafo (no existen, no se extrajeron o no son visibles): " + ", ".join("`%s`" % t for t in ausentes) + ".")
    rep.hueco("Fuera del alcance de un grafo de activos: si una llave o un rol se usó y desde dónde (bitácoras de auditoría "
              "y Monitoring), Dataproc, facturación y presupuestos. Para eso, usar `gcp-security-audit`.")
    rep.hueco("`IamBindings` solo contiene los bindings directos de cada recurso; el acceso heredado se evalúa en el nodo ancestro.")

    conteo = Counter(h[0] for h in rep.hallazgos)
    filas_conteo = Counter()
    for h in rep.hallazgos:
        filas_conteo[h[0]] += len(h[5])
    md = ["# Auditoría de seguridad sobre el grafo de activos de GCP", ""]
    if args.scope:
        md.append("- **Alcance:** %s" % args.scope)
    md += ["- **Grafo:** `%s` (%d activos, %d tipos)" % (os.path.basename(os.path.dirname(os.path.abspath(args.graph))) + "/" + os.path.basename(args.graph), len(nodos), len(por_tipo)),
           "- **Grafo generado:** %s" % (encabezado.get("GeneratedAtUtc") or "sin dato (grafo sin encabezado, de una versión anterior)"),
           "- **Reporte generado:** %s UTC" % datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")]
    if args.baseline:
        md.append("- **Línea base generada:** %s" % (enc_anterior.get("GeneratedAtUtc") or "sin dato (grafo sin encabezado)"))
    md += ["- **Método:** análisis fuera de línea del grafo; no se consultó GCP.", "",
           "## Resumen", "", tabla(["Severidad", "Hallazgos", "Recursos afectados"], [[s, conteo[s], filas_conteo[s]] for s in SEVERIDADES]), ""]
    orden = sorted(rep.hallazgos, key=lambda h: SEVERIDADES.index(h[0]))
    md += [tabla(["Severidad", "Categoría", "Hallazgo", "Recursos"], [[h[0], h[1], h[2], len(h[5])] for h in orden]), ""]
    for sev in SEVERIDADES:
        grupo = [h for h in orden if h[0] == sev]
        if not grupo:
            continue
        md += ["## Severidad %s" % sev, ""]
        for _, cat, titulo, nota, columnas, filas in grupo:
            md += ["### %s — %s" % (cat, titulo), ""]
            if nota:
                md += [nota, ""]
            md += [tabla(columnas, filas), ""]
    md += ["## Cobertura y límites", ""] + ["- " + h for h in rep.huecos] + [""]

    salida = args.out or os.path.join(os.path.dirname(os.path.abspath(args.graph)), "auditoria_grafo.md")
    with open(salida, "w", encoding="utf-8") as f:
        f.write("\n".join(md))

    print("Grafo generado: %s" % (encabezado.get("GeneratedAtUtc") or "sin dato"))
    print("Activos analizados: %d" % len(nodos))
    for s in SEVERIDADES:
        print("  %-5s hallazgos=%d recursos=%d" % (s, conteo[s], filas_conteo[s]))
    print("Huecos de cobertura: %d" % len(rep.huecos))
    print("Reporte: %s" % salida)


if __name__ == "__main__":
    sys.exit(main())
