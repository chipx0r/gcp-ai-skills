#!/usr/bin/env python3
"""gcp-security-audit analyzer: salida de collect.sh -> findings.json + report.md (español).

Uso: analyze.py <out_dir>   (la misma carpeta que recibió collect.sh)
Procesamiento local puro: no hace llamadas a GCP. Solo biblioteca estándar.
Cada hallazgo cita entre corchetes los números de comandos.tsv que lo respaldan.
"""
import csv
import datetime as dt
import ipaddress
import json
import os
import re
import sys
from collections import Counter, defaultdict

OUT = sys.argv[1]
RAW = os.path.join(OUT, "raw")
NOW = dt.datetime.now(dt.timezone.utc)
SEVS = ["High", "Medium", "Low", "Info"]
CATS = {
    "A0": "Servicios de seguridad no habilitados o sin datos",
    "A1": "Security Command Center",
    "A2": "IAM Recommender (permisos sobrantes)",
    "B1": "IAM: roles primitivos, acceso público y suplantación",
    "B2": "Llaves de cuentas de servicio",
    "B3": "Firewall expuesto a Internet",
    "B4": "Cloud Storage: acceso público",
    "B5": "Compute Engine: identidad, metadatos y arranque",
    "B6": "Cloud SQL",
    "B7": "GKE",
    "B8": "Bitácoras de auditoría",
    "B9": "Políticas de organización",
    "B10": "Facturación y presupuestos",
    "INFO": "Información",
}
SCC_SEV = {"CRITICAL": "High", "HIGH": "High", "MEDIUM": "Medium", "LOW": "Low"}
PORTS_HIGH = {22: "SSH", 3389: "RDP", 23: "Telnet", 21: "FTP", 445: "SMB", 135: "MS-RPC", 139: "NetBIOS",
              3306: "MySQL", 5432: "PostgreSQL", 1433: "SQL Server", 1521: "Oracle", 27017: "MongoDB",
              6379: "Redis", 11211: "Memcached", 9200: "Elasticsearch", 5601: "Kibana", 2375: "Docker API",
              2379: "etcd", 10250: "Kubelet"}
PORTS_MED = {8888: "Jupyter", 8080: "HTTP-alt", 8088: "YARN RM", 9870: "WebHDFS", 4040: "Spark UI",
             18080: "Spark History", 9090: "Admin/Prometheus", 3000: "Grafana/dev", 5000: "dev", 8000: "dev"}
PRIMITIVE = ("roles/owner", "roles/editor", "roles/viewer")
IMPERSONATION = ("roles/iam.serviceAccountTokenCreator", "roles/iam.serviceAccountUser",
                 "roles/iam.serviceAccountKeyAdmin", "roles/iam.workloadIdentityUser")
PERSONAL = ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com", "proton.me")
BROAD_SCOPES = {"https://www.googleapis.com/auth/cloud-platform": "cloud-platform (todas las APIs que permita el rol)",
                "https://www.googleapis.com/auth/compute": "compute (lectura/escritura de Compute)",
                "https://www.googleapis.com/auth/devstorage.full_control": "devstorage.full_control (leer, modificar y borrar buckets)",
                "https://www.googleapis.com/auth/devstorage.read_write": "devstorage.read_write",
                "https://www.googleapis.com/auth/devstorage.read_only": "devstorage.read_only (leer buckets)"}


# ------------------------------------------------------------------ entrada
def load(rel):
    p = os.path.join(RAW, rel)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            txt = f.read()
        return json.loads(txt) if txt.strip() else []
    except ValueError:
        return None


meta = json.load(open(os.path.join(OUT, "meta.json"))) if os.path.exists(os.path.join(OUT, "meta.json")) else {}
cov, cov_detail = {}, {}
with open(os.path.join(OUT, "coverage.tsv"), encoding="utf-8") as f:
    for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
        if len(row) >= 3:
            cov[(row[0], row[1])] = row[2]
            cov_detail[(row[0], row[1])] = row[3] if len(row) > 3 else ""
ev_file, ev_check = {}, defaultdict(list)
if os.path.exists(os.path.join(OUT, "comandos.tsv")):
    with open(os.path.join(OUT, "comandos.tsv"), encoding="utf-8") as f:
        for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            if len(row) >= 6:
                ev_file[row[5]] = row[0]
                ev_check[row[4]].append(row[0])


def ev(*refs):
    """Números de comando (comandos.tsv) para archivos raw/<ref> o, si no, para el nombre de check <ref>."""
    out = []
    for r in refs:
        if "raw/" + r in ev_file:
            out.append(ev_file["raw/" + r])
        else:
            out.extend(ev_check.get(r, []))
    return sorted(set(out))


def status(check):
    sts = [v for (c, _), v in cov.items() if c == check]
    if not sts:
        return None
    for s in ("ok", "absent", "denied", "not_enabled", "unavailable", "error", "n/a"):
        if s in sts:
            return s


proj = load("project.json") or {}
P = meta.get("project") or proj.get("projectId") or "?"
PNUM = str(proj.get("projectNumber", ""))
DEFAULT_SAS = {"%s-compute@developer.gserviceaccount.com" % PNUM: "Compute Engine por defecto",
               "%s@appspot.gserviceaccount.com" % P: "App Engine por defecto"}

findings = []


def add(cat, sev, title, resources=(), fix="", control="", evidence=(), scc=()):
    findings.append(dict(cat=cat, severity=sev, title=title, resources=list(resources), count=max(1, len(resources)),
                         fix=fix, control=control, evidence=list(evidence), scc=list(scc), dup_of=None))


def age_days(s):
    try:
        return (NOW - dt.datetime.fromisoformat(s.replace("Z", "+00:00"))).days
    except (AttributeError, ValueError):
        return None


def short(url):
    return (url or "").rstrip("/").split("/")[-1]


# ------------------------------------------------------------------ IAM (proyecto + heredado)
policies = []   # (tipo, id, policy)
iam = load("iam.json")
if isinstance(iam, dict):
    policies.append(("project", P, iam))
anc = load("ancestors_iam.json")
if isinstance(anc, list):
    for a in anc:
        rid = a.get("id") or ""
        rtype = (a.get("type") or "").lower()
        if rtype == "project":
            continue
        policies.append((rtype, rid, a.get("policy") or {}))

bindings = []   # (role, rtype, rid, member)
for rtype, rid, pol in policies:
    for b in pol.get("bindings", []) or []:
        for m in b.get("members", []) or []:
            bindings.append((b.get("role", ""), rtype, rid, m))


def member_class(m):
    return m.split(":", 1)[0] if ":" in m else m


def roles_of_sa(email):
    return sorted({r for r, _, _, m in bindings if m == "serviceAccount:" + email})


prim_rows = [(r, t, i, member_class(m), m) for r, t, i, m in bindings if r in PRIMITIVE]
iam_ev = ev("iam.json", "ancestors_iam.json")

u = [x for x in prim_rows if x[0] in ("roles/owner", "roles/editor") and x[3] == "user"]
if u:
    add("B1", "Medium", "Roles primitivos (owner/editor) asignados directamente a usuarios",
        ["%s → %s (%s %s)" % (x[4].split(":", 1)[1], x[0].split("/")[1], x[1], x[2]) for x in u],
        "Asignar roles predefinidos mínimos a grupos; quitar owner/editor directos.", "", iam_ev,
        scc=("PRIMITIVE_ROLES_USED", "OWNER_NOT_MONITORED"))
s_ = [x for x in prim_rows if x[0] in ("roles/owner", "roles/editor") and x[3] == "serviceAccount"]
if s_:
    add("B1", "High", "Cuentas de servicio con roles primitivos (owner/editor)",
        ["%s → %s (%s %s)" % (x[4].split(":", 1)[1], x[0].split("/")[1], x[1], x[2]) for x in s_],
        "Quien obtenga el token de esa cuenta actúa sobre todo el recurso: reemplazar por roles mínimos.", "CIS GCP 1.5", iam_ev,
        scc=("ADMIN_SERVICE_ACCOUNT", "PRIMITIVE_ROLES_USED"))
pub = [(r, t, i, m) for r, t, i, m in bindings if m in ("allUsers", "allAuthenticatedUsers")]
if pub:
    add("B1", "High", "Política IAM con allUsers/allAuthenticatedUsers a nivel proyecto/carpeta/organización",
        ["%s → %s (%s %s)" % (m, r, t, i) for r, t, i, m in pub], "Quitar los miembros públicos de la política.", "", iam_ev)
imp = [(r, t, i, m) for r, t, i, m in bindings if r in IMPERSONATION]
if imp:
    add("B1", "Medium", "Roles que permiten suplantar cualquier cuenta de servicio, asignados a nivel proyecto o superior",
        ["%s → %s (%s %s)" % (m.split(":", 1)[-1], r.split("/")[1], t, i) for r, t, i, m in imp],
        "Asignarlos sobre la cuenta de servicio concreta, no sobre el proyecto.", "CIS GCP 1.6", iam_ev,
        scc=("OVER_PRIVILEGED_SERVICE_ACCOUNT_USER",))
pers = sorted({m.split(":", 1)[1] for _, _, _, m in bindings
               if member_class(m) == "user" and m.rsplit("@", 1)[-1].lower() in PERSONAL})
if pers:
    add("B1", "Medium", "Cuentas personales (no corporativas) con acceso", pers,
        "Usar identidades del dominio corporativo; restringir con iam.allowedPolicyMemberDomains.", "CIS GCP 1.1", iam_ev,
        scc=("NON_ORG_IAM_MEMBER",))
dflt = [(e, d) for e, d in DEFAULT_SAS.items() if "roles/editor" in roles_of_sa(e) or "roles/owner" in roles_of_sa(e)]
if dflt:
    add("B1", "Medium", "Cuenta de servicio por defecto con rol primitivo",
        ["%s (%s): %s" % (e, d, ", ".join(roles_of_sa(e))) for e, d in dflt],
        "Toda VM/GKE/Dataproc nueva hereda ese rol: quitar editor y usar cuentas dedicadas.", "CIS GCP 4.1", iam_ev,
        scc=("DEFAULT_SERVICE_ACCOUNT_USED",))
doms = Counter(m.rsplit("@", 1)[-1].lower() for _, _, _, m in bindings if member_class(m) in ("user", "group") and "@" in m)
if doms:
    add("INFO", "Info", "Dominios con acceso en la política IAM", ["%s (%d)" % (d, n) for d, n in doms.most_common()],
        "Confirmar que todos son dominios propios o de terceros autorizados.", "", iam_ev)

audit_cfg = any(pol.get("auditConfigs") for _, _, pol in policies)
if policies and not audit_cfg:
    add("B8", "Low", "Data Access audit logs no configurados (ni en el proyecto ni heredados)", [P],
        "Habilitar DATA_READ/DATA_WRITE al menos para servicios con datos sensibles (costo de logging).", "CIS GCP 2.1", iam_ev)

# ------------------------------------------------------------------ llaves de cuentas de servicio
sas = load("service_accounts.json") or []
old_keys, all_keys = [], []
for sa in sas if isinstance(sas, list) else []:
    email = sa.get("email", "")
    keys = load("sa_keys/%s.json" % email)
    for k in keys or []:
        if k.get("keyType", "USER_MANAGED") != "USER_MANAGED" or k.get("disabled"):
            continue
        d = age_days(k.get("validAfterTime"))
        item = "%s · llave …%s · %s días" % (email, short(k.get("name"))[-8:], d if d is not None else "?")
        all_keys.append(item)
        if d is not None and d > 90:
            old_keys.append((d, item))
if old_keys:
    add("B2", "High" if any(d > 365 for d, _ in old_keys) else "Medium",
        "Llaves de cuenta de servicio gestionadas por el usuario con más de 90 días",
        [i for _, i in sorted(old_keys, reverse=True)],
        "Rotar o eliminar; preferir Workload Identity / suplantación de corta duración.", "CIS GCP 1.7", ev("sa_keys"),
        scc=("SERVICE_ACCOUNT_KEY_NOT_ROTATED",))
if all_keys and len(all_keys) > len(old_keys):
    add("B2", "Low", "Llaves de cuenta de servicio gestionadas por el usuario (recientes)",
        [i for i in all_keys if i not in {x for _, x in old_keys}],
        "Cada llave es una credencial permanente fuera de GCP: justificar su uso o eliminarla.", "CIS GCP 1.4", ev("sa_keys"),
        scc=("USER_MANAGED_SERVICE_ACCOUNT_KEY",))
disabled_sas = [sa.get("email") for sa in sas if isinstance(sa, dict) and sa.get("disabled")]

# ------------------------------------------------------------------ firewall
instances = load("instances.json") or []
fw = load("firewall.json") or []
expo_by_tag = defaultdict(set)   # (network, tag|*|sa:email) -> puertos sensibles


def port_set(allowed):
    """[(proto, lo, hi)]"""
    out = []
    for a in allowed or []:
        proto = a.get("IPProtocol", "")
        ports = a.get("ports")
        if proto == "all" or not ports and proto in ("tcp", "udp", "sctp"):
            out.append((proto, 0, 65535))
        for p in ports or []:
            lo, _, hi = str(p).partition("-")
            out.append((proto, int(lo), int(hi or lo)))
    return out


def is_open(ranges):
    for r in ranges or []:
        try:
            if ipaddress.ip_network(r, strict=False).prefixlen == 0:
                return True
        except ValueError:
            pass
    return False


def matches(rule, inst):
    nets = {short(n.get("network")) for n in inst.get("networkInterfaces", [])}
    if short(rule.get("network")) not in nets:
        return False
    tags = set((inst.get("tags") or {}).get("items") or [])
    sas_ = {s.get("email") for s in inst.get("serviceAccounts") or []}
    tt, ts = rule.get("targetTags"), rule.get("targetServiceAccounts")
    if not tt and not ts:
        return True
    return bool(tags & set(tt or [])) or bool(sas_ & set(ts or []))


fw_hits = {"High": [], "Medium": []}
exposed_inst = defaultdict(set)
for rule in fw if isinstance(fw, list) else []:
    if rule.get("disabled") or rule.get("direction", "INGRESS") != "INGRESS" or not is_open(rule.get("sourceRanges")):
        continue
    ps = port_set(rule.get("allowed"))
    hi = sorted({"%s/%d" % (n, p) for p, n in PORTS_HIGH.items() for pr, lo, h in ps if pr in ("tcp", "all") and lo <= p <= h})
    me = sorted({"%s/%d" % (n, p) for p, n in PORTS_MED.items() for pr, lo, h in ps if pr in ("tcp", "all") and lo <= p <= h})
    allp = any(lo == 0 and h == 65535 for _, lo, h in ps)
    if not (hi or me or allp):
        continue
    targets = [i for i in instances if matches(rule, i)]
    for i in targets:
        exposed_inst[i.get("name")].update(hi or me or ["todos los puertos"])
    tgt = "aplica a %d instancia(s)" % len(targets) if instances else "sin instancias visibles"
    desc = "%s (%s): %s · %s" % (rule.get("name"), short(rule.get("network")),
                                 "todos los puertos" if allp else ", ".join(hi + me), tgt)
    fw_hits["High" if (hi or allp) else "Medium"].append(desc)
if fw_hits["High"]:
    add("B3", "High", "Reglas de firewall abiertas a 0.0.0.0/0 en puertos de administración o bases de datos", fw_hits["High"],
        "Restringir sourceRanges a rangos de confianza; usar IAP TCP forwarding (35.235.240.0/20) para SSH/RDP.",
        "CIS GCP 3.6/3.7", ev("firewall.json", "instances.json"), scc=("OPEN_SSH_PORT", "OPEN_RDP_PORT", "OPEN_FIREWALL"))
if fw_hits["Medium"]:
    add("B3", "Medium", "Reglas de firewall abiertas a 0.0.0.0/0 en puertos de interfaces web/desarrollo (Jupyter, YARN, Spark…)",
        fw_hits["Medium"], "Restringir a rangos de confianza o publicar detrás de IAP/Load Balancer con autenticación.",
        "", ev("firewall.json", "instances.json"), scc=("OPEN_FIREWALL",))
nets = load("networks.json") or []
if any(n.get("name") == "default" for n in nets if isinstance(n, dict)):
    add("B3", "Low", "Existe la red VPC 'default' (reglas permisivas precreadas)", [P],
        "Eliminarla si no se usa, o revisar sus reglas default-allow-*.", "CIS GCP 3.1", ev("networks.json"),
        scc=("DEFAULT_NETWORK",))

# ------------------------------------------------------------------ Cloud Storage
buckets = load("buckets.json") or []
pub_b, no_pap, no_ubla = [], [], []
for b in buckets if isinstance(buckets, list) else []:
    name = b.get("name")
    pol = load("bucket_iam/%s.json" % name) or {}
    mem = sorted({"%s (%s)" % (m, x.get("role", "").split("/")[-1]) for x in pol.get("bindings", []) or []
                  for m in x.get("members", []) if m in ("allUsers", "allAuthenticatedUsers")})
    if mem:
        pub_b.append("gs://%s: %s" % (name, ", ".join(mem)))
    pap = b.get("public_access_prevention") or (b.get("iamConfiguration") or {}).get("publicAccessPrevention")
    if pap not in ("enforced",):
        no_pap.append("gs://" + name)
    ubla = b.get("uniform_bucket_level_access")
    if ubla is None:
        ubla = ((b.get("iamConfiguration") or {}).get("uniformBucketLevelAccess") or {}).get("enabled")
    if ubla is False:
        no_ubla.append("gs://" + name)
if pub_b:
    add("B4", "High", "Buckets con acceso público (allUsers/allAuthenticatedUsers)", pub_b,
        "Quitar los miembros públicos y activar Public Access Prevention, salvo sitio público justificado.",
        "CIS GCP 5.1", ev("bucket_iam"), scc=("PUBLIC_BUCKET_ACL",))
if no_pap:
    add("B4", "Low", "Buckets sin Public Access Prevention forzado", no_pap,
        "Activar public access prevention (o la política storage.publicAccessPrevention).", "", ev("buckets.json"))
if no_ubla:
    add("B4", "Low", "Buckets sin uniform bucket-level access (ACL por objeto)", no_ubla,
        "Activar uniform bucket-level access para que solo IAM controle el acceso.", "CIS GCP 5.2", ev("buckets.json"),
        scc=("BUCKET_POLICY_ONLY_DISABLED",))

# ------------------------------------------------------------------ Compute Engine
pinfo = load("projectinfo.json") or {}


def meta_flags(md):
    d = {}
    for it in (md or {}).get("items") or []:
        d[it.get("key")] = it
    return d


pflags = meta_flags(pinfo.get("commonInstanceMetadata"))
p_oslogin = (pflags.get("enable-oslogin") or {}).get("value", "").lower() == "true"
p_ssh = (pflags.get("ssh-keys") or pflags.get("sshKeys") or {}).get("ssh_keys", 0)
if p_ssh and not p_oslogin:
    add("B5", "Low", "Llaves SSH a nivel proyecto sin OS Login", ["%d llaves; usuarios: %s" % (
        p_ssh, ", ".join((pflags.get("ssh-keys") or pflags.get("sshKeys")).get("ssh_users", [])))],
        "Activar enable-oslogin=TRUE y retirar las llaves de los metadatos.", "CIS GCP 4.4", ev("projectinfo.json"),
        scc=("OS_LOGIN_DISABLED",))
id_rows, hi_id, med_id, low_vm, serial, noboot, dataproc = [], [], [], [], [], [], defaultdict(set)
for inst in instances if isinstance(instances, list) else []:
    name, zone = inst.get("name"), short(inst.get("zone"))
    sa = (inst.get("serviceAccounts") or [{}])[0]
    email, scopes = sa.get("email", ""), sa.get("scopes", []) or []
    roles = roles_of_sa(email) if email else []
    prim = [r for r in roles if r in ("roles/owner", "roles/editor")]
    pubip = any(ac.get("natIP") for ni in inst.get("networkInterfaces", []) for ac in ni.get("accessConfigs", []) or [])
    broad = [BROAD_SCOPES[s] for s in scopes if s in BROAD_SCOPES]
    cp = "https://www.googleapis.com/auth/cloud-platform" in scopes
    is_default = email in DEFAULT_SAS
    id_rows.append((name, zone, "sí" if pubip else "no", email or "(ninguna)",
                    ", ".join(r.split("/")[1] for r in prim) or "—", "; ".join(broad) or ("%d scopes acotados" % len(scopes) if scopes else "—"),
                    ", ".join(sorted(exposed_inst.get(name, []))) or "—"))
    tag = "%s (%s)%s" % (name, zone, " · IP pública" if pubip else "")
    if email and (prim or is_default) and cp:
        hi_id.append("%s · %s · %s" % (tag, email, ", ".join(prim) or "cuenta por defecto"))
    elif email and prim and broad:
        sev_hi = pubip and name in exposed_inst
        (hi_id if sev_hi else med_id).append("%s · %s · %s · alcance: %s" % (tag, email, ", ".join(prim), "; ".join(broad)))
    fl = meta_flags(inst.get("metadata"))
    i_os = (fl.get("enable-oslogin") or {}).get("value")
    oslogin = (i_os or "").lower() == "true" if i_os is not None else p_oslogin
    if (fl.get("ssh-keys") or fl.get("sshKeys") or {}).get("ssh_keys") and not oslogin:
        low_vm.append(tag)
    if (fl.get("serial-port-enable") or {}).get("value", "").lower() in ("true", "1"):
        serial.append(tag)
    if (inst.get("shieldedInstanceConfig") or {}).get("enableSecureBoot") is False:
        noboot.append(tag)
    dp = (inst.get("labels") or {}).get("goog-dataproc-cluster-name")
    if dp:
        dataproc[dp].add(name)
cev = ev("instances.json", "iam.json", "ancestors_iam.json")
if hi_id:
    add("B5", "High", "VM con cuenta por defecto o rol primitivo y scope cloud-platform", hi_id,
        "Cualquier proceso que llegue al servidor de metadatos actúa sobre todo el proyecto: cuenta dedicada con roles mínimos.",
        "CIS GCP 4.1/4.2", cev, scc=("FULL_API_ACCESS", "DEFAULT_SERVICE_ACCOUNT_USED"))
if med_id:
    add("B5", "Medium", "VM con rol primitivo y scopes amplios pero no cloud-platform", med_id,
        "Revisar qué alcanzan los scopes (columna 'alcance'); usar cuenta dedicada.", "CIS GCP 4.1", cev)
if low_vm:
    add("B5", "Low", "VM con llaves SSH en metadatos sin OS Login", low_vm,
        "Activar OS Login y quitar ssh-keys de los metadatos de la instancia.", "CIS GCP 4.4", ev("instances.json"),
        scc=("OS_LOGIN_DISABLED",))
if serial:
    add("B5", "Low", "VM con puerto serie interactivo habilitado", serial,
        "Desactivar serial-port-enable.", "CIS GCP 4.5", ev("instances.json"), scc=("SERIAL_PORT_ENABLED",))
if noboot:
    add("B5", "Low", "VM sin Secure Boot (Shielded VM)", noboot,
        "Activar Secure Boot en la próxima ventana (requiere detener la VM).", "CIS GCP 4.8", ev("instances.json"),
        scc=("SHIELDED_VM_DISABLED",))
if dataproc:
    add("INFO", "Info", "Clústeres Dataproc detectados por las etiquetas de sus VMs",
        ["%s (%d VMs)" % (c, len(v)) for c, v in sorted(dataproc.items())],
        "Comprobar que el component gateway / interfaces web no estén abiertos a Internet (ver B3).", "", ev("instances.json"))

# ------------------------------------------------------------------ Cloud SQL
sql = load("sql.json") or []
sql_open, sql_pub, sql_ssl, sql_bk = [], [], [], []
for s in sql if isinstance(sql, list) else []:
    st = s.get("settings") or {}
    ipc = st.get("ipConfiguration") or {}
    nm = "%s (%s)" % (s.get("name"), s.get("databaseVersion", ""))
    nets_ = [n.get("value") for n in ipc.get("authorizedNetworks") or []]
    if ipc.get("ipv4Enabled"):
        if any(is_open([n]) for n in nets_):
            sql_open.append(nm + " · " + ", ".join(nets_))
        else:
            sql_pub.append(nm + (" · redes: " + ", ".join(nets_) if nets_ else " · sin redes autorizadas"))
    mode = ipc.get("sslMode")
    if not ipc.get("requireSsl") and mode not in ("ENCRYPTED_ONLY", "TRUSTED_CLIENT_CERTIFICATE_REQUIRED"):
        sql_ssl.append(nm)
    if not (st.get("backupConfiguration") or {}).get("enabled"):
        sql_bk.append(nm)
if sql_open:
    add("B6", "High", "Cloud SQL con IP pública y red autorizada 0.0.0.0/0", sql_open,
        "Quitar 0.0.0.0/0; usar IP privada o Cloud SQL Auth Proxy.", "CIS GCP 6.5", ev("sql.json"),
        scc=("PUBLIC_SQL_INSTANCE", "SQL_PUBLIC_IP"))
if sql_pub:
    add("B6", "Low", "Cloud SQL con IP pública (sin 0.0.0.0/0)", sql_pub,
        "Preferir IP privada; si se mantiene, limitar redes autorizadas.", "CIS GCP 6.6", ev("sql.json"), scc=("SQL_PUBLIC_IP",))
if sql_ssl:
    add("B6", "Medium", "Cloud SQL sin exigir conexiones cifradas (SSL/TLS)", sql_ssl,
        "Configurar sslMode=ENCRYPTED_ONLY (o certificados de cliente).", "CIS GCP 6.4", ev("sql.json"),
        scc=("SSL_NOT_ENFORCED",))
if sql_bk:
    add("B6", "Low", "Cloud SQL sin respaldos automáticos", sql_bk, "Activar backups automáticos y PITR.", "CIS GCP 6.7",
        ev("sql.json"), scc=("AUTO_BACKUP_DISABLED",))

# ------------------------------------------------------------------ GKE
gke = load("gke.json") or []
for c in gke if isinstance(gke, list) else []:
    nm = "%s (%s)" % (c.get("name"), c.get("location"))
    if (c.get("legacyAbac") or {}).get("enabled"):
        add("B7", "High", "GKE con Legacy ABAC habilitado", [nm], "Desactivar legacy ABAC; usar RBAC.", "CIS GKE 5.8.3",
            ev("gke.json"), scc=("LEGACY_AUTHORIZATION_ENABLED",))
    priv = (c.get("privateClusterConfig") or {}).get("enablePrivateEndpoint")
    if not priv and not (c.get("masterAuthorizedNetworksConfig") or {}).get("enabled"):
        add("B7", "Medium", "GKE con endpoint del plano de control público y sin redes autorizadas", [nm],
            "Activar master authorized networks o endpoint privado.", "CIS GKE 5.6.3", ev("gke.json"),
            scc=("MASTER_AUTHORIZED_NETWORKS_DISABLED",))
    if not c.get("workloadIdentityConfig"):
        add("B7", "Low", "GKE sin Workload Identity", [nm], "Activar Workload Identity para que los pods no usen la cuenta del nodo.",
            "CIS GKE 5.2.2", ev("gke.json"), scc=("WORKLOAD_IDENTITY_DISABLED",))
    ncfgs = [c.get("nodeConfig") or {}] + [(np.get("config") or {}) for np in c.get("nodePools") or []]
    if any(n.get("serviceAccount") in (None, "default")
           and "https://www.googleapis.com/auth/cloud-platform" in (n.get("oauthScopes") or []) for n in ncfgs if n):
        add("B7", "Medium", "Nodos GKE con la cuenta de Compute por defecto y scope cloud-platform", [nm],
            "Usar una cuenta de servicio de nodo con roles mínimos.", "CIS GKE 5.2.1", ev("gke.json"),
            scc=("OVER_PRIVILEGED_ACCOUNT",))

# ------------------------------------------------------------------ bitácoras de auditoría
logs = load("logging.json")
if isinstance(logs, list):
    by_m = Counter((e.get("protoPayload") or {}).get("methodName", "?") for e in logs)
    vm_tok, keys_c = [], []
    for e in logs:
        pp = e.get("protoPayload") or {}
        ai = pp.get("authenticationInfo") or {}
        chain = [(d.get("firstPartyPrincipal") or {}).get("principalEmail", "") for d in ai.get("serviceAccountDelegationInfo") or []]
        line = "%s · %s · %s · IP %s" % (e.get("timestamp", "")[:19], pp.get("methodName"), ai.get("principalEmail"),
                                          (pp.get("requestMetadata") or {}).get("callerIp"))
        if any(re.match(r"service-\d+@compute-system\.iam\.gserviceaccount\.com", c) for c in chain):
            vm_tok.append(line)
        if pp.get("methodName", "").endswith("CreateServiceAccountKey"):
            keys_c.append(line)
    if vm_tok:
        add("B8", "High", "Cambios sensibles hechos con el token de una VM (servidor de metadatos)", vm_tok,
            "Firma típica de token robado desde una VM: investigar la instancia y su cuenta en una carpeta de caso (ejecutar + analisis/).",
            "", ev("logging.json"))
    if keys_c:
        add("B8", "Medium", "Creación de llaves de cuenta de servicio en los últimos %s días" % meta.get("log_days", 30), keys_c,
            "Confirmar que cada creación fue autorizada; preferir no crear llaves.", "", ev("logging.json"))
    if by_m:
        add("INFO", "Info", "Métodos sensibles en Admin Activity (%s días, máx. %d entradas)" % (meta.get("log_days", 30), len(logs)),
            ["%s: %d" % (m, n) for m, n in by_m.most_common()], "Revisar picos o actividad fuera de horario.", "", ev("logging.json"))

# ------------------------------------------------------------------ políticas de organización
def enforced(pol):
    spec = (pol or {}).get("spec") or {}
    rules = spec.get("rules") or []
    for r in rules:
        if r.get("enforce") is True or r.get("denyAll") or (r.get("values") or {}).get("allowedValues") \
                or (r.get("values") or {}).get("deniedValues"):
            return True
    return False


OP = {"iam.disableServiceAccountKeyCreation": ("Medium" if all_keys else "Low", "Creación de llaves de cuenta de servicio no bloqueada"),
      "iam.allowedPolicyMemberDomains": ("Low", "Sin restricción de dominios permitidos en IAM (Domain Restricted Sharing)"),
      "storage.publicAccessPrevention": ("Low", "Public Access Prevention no forzado por política"),
      "compute.vmExternalIpAccess": ("Low", "Sin restricción de IP externas en VMs"),
      "compute.requireOsLogin": ("Low", "OS Login no exigido por política"),
      "sql.restrictPublicIp": ("Low", "IP pública de Cloud SQL no restringida por política"),
      "iam.automaticIamGrantsForDefaultServiceAccounts": ("Low", "Las cuentas por defecto reciben editor automáticamente")}
op_not = defaultdict(list)
for c, (sev, title) in OP.items():
    pol = load("orgpolicy/%s.json" % c)
    if c == "iam.disableServiceAccountKeyCreation":
        alt = load("orgpolicy/iam.managed.disableServiceAccountKeyCreation.json")
        if (pol is not None or alt is not None) and not (enforced(pol) or enforced(alt)):
            op_not[sev].append("%s — %s" % (c, title))
    elif pol is not None and not enforced(pol):
        op_not[sev].append("%s — %s" % (c, title))
for sev, items in op_not.items():
    add("B9", sev, "Restricciones de organización no aplicadas al proyecto", items,
        "Definir la política a nivel organización/carpeta (se hereda); probar primero en modo dry-run.", "", ev("orgpolicy"))

# ------------------------------------------------------------------ facturación
bill = load("billing.json")
if isinstance(bill, dict):
    if not bill.get("billingEnabled"):
        add("INFO", "Info", "Proyecto sin facturación habilitada", [P], "Sin facturación la mayoría de recursos no pueden existir.", "",
            ev("billing.json"))
    else:
        budgets = load("budgets.json")
        if isinstance(budgets, list):
            covers = [b for b in budgets
                      if not ((b.get("budgetFilter") or {}).get("projects"))
                      or "projects/%s" % PNUM in (b.get("budgetFilter") or {}).get("projects", [])]
            if not covers:
                add("B10", "Medium", "Ningún presupuesto con alertas cubre este proyecto",
                    [short(bill.get("billingAccountName"))], "Crear un presupuesto con umbrales y destinatarios de alerta.",
                    "", ev("billing.json", "budgets.json"))

# ------------------------------------------------------------------ servicios nativos
scc = load("scc.json")
scc_cats = set()
if isinstance(scc, list):
    grp = defaultdict(list)
    for x in scc:
        f = x.get("finding") or x
        sev = SCC_SEV.get(f.get("severity", ""), "Info")
        cat = f.get("category", "?")
        scc_cats.add(cat)
        grp[(sev, cat, (f.get("nextSteps") or f.get("description") or "")[:220])].append(short(f.get("resourceName")) or "?")
    for (sev, cat, fix), res in sorted(grp.items(), key=lambda kv: (SEVS.index(kv[0][0]), -len(kv[1]))):
        add("A1", sev, cat, sorted(set(res)), fix or "Ver el detalle del hallazgo en Security Command Center.", "SCC", ev("scc.json"))
st = status("scc")
if st == "not_enabled":
    add("A0", "Medium", "Security Command Center no habilitado o API apagada", [P],
        "Activar SCC (nivel Standard sin costo) a nivel organización.", "", ev("scc"))
rec = load("recommender_iam.json")
if isinstance(rec, list) and rec:
    add("A2", "Low", "IAM Recommender sugiere quitar o reducir permisos no usados",
        [(r.get("description") or short(r.get("name")))[:160] for r in rec], "Aplicar las recomendaciones tras revisarlas.",
        "", ev("recommender_iam.json"))

for m in findings:
    if m["cat"].startswith("B") and m["scc"] and scc_cats & set(m["scc"]):
        m["dup_of"] = "SCC " + ", ".join(sorted(scc_cats & set(m["scc"])))

ORDER = {k: i for i, k in enumerate(CATS)}
result = sorted(findings, key=lambda m: (ORDER[m["cat"]], SEVS.index(m["severity"]), -m["count"]))
with open(os.path.join(OUT, "findings.json"), "w", encoding="utf-8") as f:
    json.dump(dict(project=P, generated=NOW.isoformat(), findings=result), f, ensure_ascii=False, indent=1)


# ------------------------------------------------------------------ reporte
def esc(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def fmt_res(rs, n=3):
    return esc("; ".join(rs[:n]) + (" (+%d)" % (len(rs) - n) if len(rs) > n else ""))


def fmt_ev(e):
    return "[%s]" % ", ".join(e[:6]) + ("…" if len(e) > 6 else "") if e else "—"


ICON = {"ok": "✅", "absent": "✅", "n/a": "—", "not_enabled": "❌", "denied": "🔒", "unavailable": "⚠️", "error": "⚠️"}
counted = [m for m in result if not m["dup_of"]]
parent = proj.get("parent") or {}
L = ["# Auditoría de seguridad GCP — proyecto %s\n" % P,
     "- **Generado:** %s" % NOW.strftime("%Y-%m-%d %H:%M UTC"),
     "- **Identidad:** `%s`" % meta.get("account", "?"),
     "- **Proyecto:** %s · número %s · padre: %s %s" % (proj.get("name", "?"), PNUM or "?", parent.get("type", "?"), parent.get("id", "")),
     "- **Comandos ejecutados:** %s (detalle con SHA-256 en `comandos.tsv`; los números entre corchetes remiten ahí)" % meta.get("calls", len(ev_file)),
     "- **Ventana de bitácoras:** %s días\n" % meta.get("log_days", 30),
     "## Resumen ejecutivo\n", "| Severidad | Hallazgos | Instancias |", "|---|---|---|"]
for s in SEVS:
    ms = [m for m in counted if m["severity"] == s]
    L.append("| %s | %d | %d |" % (s, len(ms), sum(m["count"] for m in ms)))
dups = len(result) - len(counted)
if dups:
    L.append("\n_%d hallazgo(s) de checks CLI ya reportados por Security Command Center se listan marcados y no se cuentan._" % dups)
top = [m for m in counted if m["severity"] == "High"][:8]
if top:
    L.append("\n**Principales riesgos (High):**\n")
    for m in top:
        L.append("- %s — %s %s" % (esc(m["title"]), fmt_res(m["resources"], 2), fmt_ev(m["evidence"])))

L += ["\n## Matriz de cobertura\n", "✅ ok · ❌ no habilitado · 🔒 sin permiso · ⚠️ no disponible/error · — no aplica (API apagada) o no ejecutado\n",
      "| Fuente | Estado |", "|---|---|"]
for check, label in (("scc", "Security Command Center"), ("recommender_iam", "IAM Recommender"),
                     ("logging", "Cloud Audit Logs (Admin Activity)"), ("services", "APIs habilitadas"),
                     ("iam", "Política IAM del proyecto"), ("ancestors_iam", "Políticas IAM heredadas"),
                     ("orgpolicy", "Políticas de organización"), ("service_accounts", "Cuentas de servicio"),
                     ("sa_keys", "Llaves de cuentas de servicio"), ("firewall", "Firewall"), ("networks", "Redes VPC"),
                     ("instances", "Instancias de Compute"), ("projectinfo", "Metadatos de proyecto"),
                     ("buckets", "Buckets"), ("bucket_iam", "IAM de buckets"), ("sql", "Cloud SQL"), ("gke", "GKE"),
                     ("billing", "Facturación"), ("budgets", "Presupuestos")):
    L.append("| %s | %s |" % (label, ICON.get(status(check), "—")))

for head, cats in (("A. Servicios nativos de GCP (fuente principal)", ("A0", "A1", "A2")),
                   ("B. Checks directos por CLI (complemento)", ("B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B9", "B10"))):
    L.append("\n## %s\n" % head)
    for c in cats:
        ms = [m for m in result if m["cat"] == c]
        L.append("### %s %s\n" % (c, CATS[c]))
        if not ms:
            L.append("_Sin hallazgos (revisar la matriz de cobertura: sin datos ≠ limpio)._\n")
            continue
        L += ["| Sev | Hallazgo | Control | Recursos (n) | Remediación | Evidencia |", "|---|---|---|---|---|---|"]
        for m in ms:
            t = esc(m["title"]) + (" _(también en %s)_" % m["dup_of"] if m["dup_of"] else "")
            L.append("| %s | %s | %s | %s (%d) | %s | %s |" % (m["severity"], t, m["control"], fmt_res(m["resources"]), m["count"],
                                                         esc(m["fix"]), fmt_ev(m["evidence"])))
        L.append("")

L += ["\n## Inventario de roles primitivos\n",
      "_Asignado ≠ usado: la política no muestra si el permiso se ejerce (eso lo dice IAM Recommender)._\n"]
if prim_rows:
    L += ["| Rol | Recurso | Clase | Miembro |", "|---|---|---|---|"]
    for r, t, i, c, m in sorted(prim_rows):
        L.append("| %s | %s %s | %s | %s |" % (r, t, i, c, esc(m.split(":", 1)[-1])))
    L.append("\nEvidencia: %s" % fmt_ev(iam_ev))
else:
    L.append("Ninguna asignación de owner/editor/viewer en el proyecto ni heredada%s." % ("" if policies else " (política no leída: ver brechas)"))

L.append("\n## Identidad de Compute Engine\n")
if id_rows:
    L += ["| Instancia | Zona | IP pública | Cuenta de servicio | Roles primitivos | Scopes amplios | Expuesta (firewall) |",
          "|---|---|---|---|---|---|---|"]
    for r in sorted(id_rows):
        L.append("| " + " | ".join(esc(x) for x in r) + " |")
    L.append("\nFuente: consulta directa %s." % fmt_ev(cev))
else:
    L.append("Sin instancias visibles (%s)." % {"n/a": "API de Compute apagada", "ok": "ninguna en el proyecto"}.get(status("instances"), "no se pudieron listar: ver brechas"))

L.append("\n## Información\n")
info = [m for m in result if m["cat"] == "INFO"]
if not info:
    L.append("_Sin datos informativos._")
for m in info:
    L.append("- **%s:** %s %s" % (esc(m["title"]), fmt_res(m["resources"], 12), fmt_ev(m["evidence"])))
apis = open(os.path.join(OUT, "apis.txt")).read().split() if os.path.exists(os.path.join(OUT, "apis.txt")) else []
if apis:
    L.append("- **APIs habilitadas:** %d" % len(apis))
if disabled_sas:
    L.append("- **Cuentas de servicio deshabilitadas:** %d" % len(disabled_sas))

L.append("\n## Brechas de cobertura\n")
gaps = defaultdict(list)
for (check, scope), st in sorted(cov.items()):
    if st not in ("ok", "absent", "n/a"):
        gaps[(check, st)].append(scope)
if not gaps:
    L.append("_Ninguna._")
else:
    L += ["| Check | Estado | Alcance | Detalle (ejemplo) |", "|---|---|---|---|"]
    for (check, st), sc in sorted(gaps.items()):
        L.append("| %s | %s %s | %s | %s |" % (check, ICON[st], st, fmt_res(sc, 2), esc(cov_detail.get((check, sc[0]), ""))[:160]))
    L.append("\n_Brecha = el check no pudo evaluarse; no equivale a “sin hallazgos”. No se habilitó ni escaló nada._")

with open(os.path.join(OUT, "report.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(L) + "\n")
print("[analyze] %s: %d hallazgos (%s) -> %s" % (
    P, len(counted), ", ".join("%s=%d" % (s, len([m for m in counted if m["severity"] == s])) for s in SEVS),
    os.path.join(OUT, "report.md")))
