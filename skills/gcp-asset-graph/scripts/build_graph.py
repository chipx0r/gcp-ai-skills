#!/usr/bin/env python3
"""Construye el grafo maestro de activos de GCP a partir de Cloud Asset Inventory.

Entradas (cualquiera de los dos formatos, se detecta solo):
  - `gcloud asset list --format=json`  -> arreglo JSON, claves camelCase.
  - `gcloud asset export`              -> NDJSON (un activo por linea), claves snake_case.

Salidas en --out-dir:
  - grafo_maestro_auditado.json           nodos normalizados con sus bindings de IAM.
  - analisis_cruce_service_accounts.json  roles de cada service account del inventario.

Solo usa la biblioteca estandar. No llama a GCP: trabaja sobre archivos ya extraidos.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict

PROJECT_RE = re.compile(r"/projects/([^/]+)")


def load_assets(path):
    """Regresa (activos, lineas_invalidas). Acepta arreglo JSON o NDJSON."""
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    if not text.strip():
        return [], 0
    if text.lstrip().startswith("["):
        return json.loads(text), 0
    assets, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            assets.append(json.loads(line))
        except json.JSONDecodeError:
            bad += 1
    return assets, bad


def last(value):
    """Ultimo segmento de una URL o ruta de recurso ('' si viene vacio)."""
    return value.rsplit("/", 1)[-1] if value else ""


def lasts(values):
    return [last(v) for v in values or []]


def get(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def proto_ports(rules):
    return ["%s:%s" % (r.get("IPProtocol", ""), ",".join(r.get("ports") or [])) for r in rules or []]


SECURITY_FLAGS = ("enable-oslogin", "enable-oslogin-2fa", "block-project-ssh-keys", "serial-port-enable", "enable-guest-attributes")


def metadata_summary(md):
    """Resumen de metadatos de instancia o de proyecto SIN valores: los scripts de arranque y otras
    llaves pueden traer secretos. Solo nombres de llaves, banderas de seguridad conocidas y, de las
    llaves SSH, cuantas hay y de que usuarios. None si la extraccion no trae metadatos.

    OJO: Cloud Asset Inventory no entrega todo. Comprobado el 2026-12-04: omite la llave `ssh-keys` de
    las instancias (que si aparece con `gcloud compute instances list`) y no trae
    `commonInstanceMetadata` en compute.googleapis.com/Project. Por eso SshKeyCount es None, y no 0,
    cuando la llave no viene: su ausencia aqui NO prueba que la instancia no tenga llaves SSH."""
    if not isinstance(md, dict):
        return None
    keys, flags, users, count = [], {}, set(), None
    for it in md.get("items") or []:
        k, v = it.get("key"), it.get("value") or ""
        keys.append(k)
        if k in SECURITY_FLAGS:
            flags[k] = v
        elif k in ("ssh-keys", "sshKeys"):
            lines = [x for x in v.splitlines() if x.strip()]
            count = (count or 0) + len(lines)
            users.update(x.split(":", 1)[0] for x in lines if ":" in x)
    return {"Keys": sorted(k for k in keys if k), "Flags": flags, "SshKeyCount": count, "SshKeyUsers": sorted(users)}


def service_accounts(items):
    return [{"Email": sa.get("email"), "Scopes": sa.get("scopes") or []} for sa in items or []]


def shielded(d):
    s = d.get("shieldedInstanceConfig")
    if not isinstance(s, dict):
        return None
    return {
        "SecureBoot": bool(s.get("enableSecureBoot")),
        "Vtpm": bool(s.get("enableVtpm")),
        "IntegrityMonitoring": bool(s.get("enableIntegrityMonitoring")),
    }


def instance(d):
    return {
        "MachineType": last(d.get("machineType")),
        "Status": d.get("status"),
        "Zone": last(d.get("zone")),
        "CanIpForward": bool(d.get("canIpForward")),
        "Tags": get(d, "tags", "items") or [],
        "ServiceAccounts": service_accounts(d.get("serviceAccounts")),
        "Metadata": metadata_summary(d.get("metadata")),
        "Shielded": shielded(d),
        "NetworkInterfaces": [
            {
                "Network": last(ni.get("network")),
                "Subnetwork": last(ni.get("subnetwork")),
                "InternalIP": ni.get("networkIP"),
                "ExternalIP": ", ".join(
                    ac["natIP"] for ac in ni.get("accessConfigs") or [] if ac.get("natIP")
                ),
                "AliasIpRanges": ni.get("aliasIpRanges"),
            }
            for ni in d.get("networkInterfaces") or []
        ],
    }


def instance_template(d):
    # Con que identidad naceran las VMs de un grupo administrado.
    p = d.get("properties") or {}
    return {
        "MachineType": p.get("machineType"),
        "Tags": get(p, "tags", "items") or [],
        "ServiceAccounts": service_accounts(p.get("serviceAccounts")),
        "ExternalIP": any(ni.get("accessConfigs") for ni in p.get("networkInterfaces") or []),
        "Networks": [last(ni.get("network")) for ni in p.get("networkInterfaces") or []],
        "Metadata": metadata_summary(p.get("metadata")),
        "Shielded": shielded(p),
        "CreationTimestamp": d.get("creationTimestamp"),
    }


def compute_project(d):
    # Ajustes de Compute Engine a nivel proyecto: metadatos comunes a todas sus instancias.
    return {
        "DefaultServiceAccount": d.get("defaultServiceAccount"),
        "Metadata": metadata_summary(d.get("commonInstanceMetadata")),
        "XpnProjectStatus": d.get("xpnProjectStatus"),
    }


def network(d):
    return {
        "RoutingMode": get(d, "routingConfig", "routingMode"),
        "GatewayIPv4": d.get("gatewayIPv4"),
        "Peerings": [
            {
                "PeeringName": p.get("name"),
                "PeerNetwork": p.get("network"),
                "State": p.get("state"),
                "ExchangeSubnetRoutes": p.get("exchangeSubnetRoutes"),
                "ExportCustomRoutes": p.get("exportCustomRoutes"),
                "ImportCustomRoutes": p.get("importCustomRoutes"),
            }
            for p in d.get("peerings") or []
        ],
    }


def firewall(d):
    return {
        "Network": last(d.get("network")),
        "Direction": d.get("direction"),
        "Priority": d.get("priority"),
        "Disabled": d.get("disabled"),
        "TargetTags": d.get("targetTags"),
        "SourceTags": d.get("sourceTags"),
        "SourceRanges": d.get("sourceRanges"),
        "DestinationRanges": d.get("destinationRanges"),
        "Allowed": proto_ports(d.get("allowed")),
        "Denied": proto_ports(d.get("denied")),
    }


def route(d):
    return {
        "Network": last(d.get("network")),
        "DestRange": d.get("destRange"),
        "Priority": d.get("priority"),
        "NextHopGateway": last(d.get("nextHopGateway")),
        "NextHopInstance": last(d.get("nextHopInstance")),
        "NextHopIp": d.get("nextHopIp"),
        "NextHopNetwork": last(d.get("nextHopNetwork")),
    }


def router(d):
    return {
        "Network": last(d.get("network")),
        "Region": last(d.get("region")),
        "Nats": [n.get("name") for n in d.get("nats") or []],
    }


def forwarding_rule(d):
    return {
        "IPAddress": d.get("IPAddress"),
        "IPProtocol": d.get("IPProtocol"),
        "LoadBalancingScheme": d.get("loadBalancingScheme"),
        "BackendService": last(d.get("backendService")),
        "Target": last(d.get("target")),
    }


def backend_service(d):
    return {
        "Protocol": d.get("protocol"),
        "LoadBalancing": d.get("loadBalancingScheme"),
        "Backends": [last(b.get("group")) for b in d.get("backends") or []],
        "SecurityPolicy": last(d.get("securityPolicy")),
        "HealthChecks": lasts(d.get("healthChecks")),
    }


def subnetwork(d):
    return {
        "Region": last(d.get("region")),
        "IPCidrRange": d.get("ipCidrRange"),
        "Network": last(d.get("network")),
        "PrivateIpGoogleAccess": d.get("privateIpGoogleAccess"),
        # El script original leia "secondaryIpRange" (singular), que no existe en la API.
        "SecondaryIpRanges": d.get("secondaryIpRanges"),
    }


def sql_instance(d):
    ip = get(d, "settings", "ipConfiguration") or {}
    return {
        "DatabaseVersion": d.get("databaseVersion"),
        "Tier": get(d, "settings", "tier"),
        "Region": d.get("region"),
        "State": d.get("state"),
        "RequireSsl": ip.get("requireSsl"),
        "Ipv4Enabled": ip.get("ipv4Enabled"),
        "AuthorizedNetworks": [n.get("value") for n in ip.get("authorizedNetworks") or []],
        "PrivateNetwork": last(ip.get("privateNetwork")),
    }


def bucket(d):
    return {
        "Location": d.get("location"),
        "StorageClass": d.get("storageClass"),
        "UniformBucketLevelAccess": get(d, "iamConfiguration", "uniformBucketLevelAccess", "enabled"),
        "PublicAccessPrevention": get(d, "iamConfiguration", "publicAccessPrevention"),
    }


def service_account(d):
    return {
        "Email": d.get("email"),
        "DisplayName": d.get("displayName"),
        "Disabled": bool(d.get("disabled")),
        # Cloud Monitoring identifica al llamador como "serviceaccount:<UniqueId>" (etiqueta credential_id).
        "UniqueId": d.get("uniqueId"),
    }


def service_account_key(d):
    # Solo metadatos: Cloud Asset Inventory no entrega el material de la llave y aqui no se conserva
    # ningun campo de datos de llave aunque llegara a venir.
    name = d.get("name") or ""
    m = re.search(r"/serviceAccounts/([^/]+)/keys/([^/]+)", name)
    return {
        "ServiceAccount": m.group(1) if m else None,
        "KeyId": m.group(2) if m else last(name),
        "KeyType": d.get("keyType"),
        "KeyOrigin": d.get("keyOrigin"),
        "ValidAfter": d.get("validAfterTime"),
        "ValidBefore": d.get("validBeforeTime"),
        "Disabled": bool(d.get("disabled")),
    }


def enabled_service(d):
    return {"Service": d.get("name"), "State": d.get("state")}


def api_key(d):
    # Nunca se guarda la cadena de la llave (CAI no la entrega); solo sus restricciones.
    r = d.get("restrictions") or {}
    kinds = [k for k in ("browserKeyRestrictions", "serverKeyRestrictions", "androidKeyRestrictions", "iosKeyRestrictions")
             if r.get(k)]
    return {
        "DisplayName": d.get("displayName"),
        "Uid": d.get("uid"),
        "CreateTime": d.get("createTime"),
        "ApiTargets": [t.get("service") for t in r.get("apiTargets") or []],
        "ClientRestrictions": kinds,
        "AllowedReferrers": get(r, "browserKeyRestrictions", "allowedReferrers") or [],
        "AllowedIps": get(r, "serverKeyRestrictions", "allowedIps") or [],
    }


def cluster(d):
    return {
        "Location": d.get("location"),
        "Network": last(d.get("network")),
        "Subnetwork": last(d.get("subnetwork")),
        "EnablePrivateNodes": get(d, "privateClusterConfig", "enablePrivateNodes"),
        "EnablePrivateEndpoint": get(d, "privateClusterConfig", "enablePrivateEndpoint"),
        "MasterAuthorizedNetworksEnabled": get(d, "masterAuthorizedNetworksConfig", "enabled"),
        "MasterAuthorizedCidrs": [
            c.get("cidrBlock") for c in get(d, "masterAuthorizedNetworksConfig", "cidrBlocks") or []
        ],
        "CurrentMasterVersion": d.get("currentMasterVersion"),
        "CurrentNodeVersion": d.get("currentNodeVersion"),
        "NodePools": [
            {
                "Name": np.get("name"),
                "MachineType": get(np, "config", "machineType"),
                "NodeCount": np.get("initialNodeCount"),
                # "default" = la cuenta por defecto de Compute del proyecto.
                "ServiceAccount": get(np, "config", "serviceAccount"),
                "OauthScopes": get(np, "config", "oauthScopes") or [],
            }
            for np in d.get("nodePools") or []
        ],
    }


def security_policy(d):
    return {
        "Type": d.get("type"),
        "Rules": [
            {"Priority": r.get("priority"), "Action": r.get("action"), "Description": r.get("description")}
            for r in d.get("rules") or []
        ],
    }


def address(d):
    return {
        "Address": d.get("address"),
        "AddressType": d.get("addressType"),
        "Status": d.get("status"),
        "Region": last(d.get("region")),
        "Users": lasts(d.get("users")),
    }


def target_https_proxy(d):
    return {"UrlMap": last(d.get("urlMap")), "SslCertificates": lasts(d.get("sslCertificates"))}


def url_map(d):
    return {
        "DefaultService": last(d.get("defaultService")),
        "HostRules": [",".join(h.get("hosts") or []) for h in d.get("hostRules") or []],
    }


def ssl_certificate(d):
    return {
        "Type": d.get("type"),
        "ManagedStatus": get(d, "managed", "status"),
        "Domains": get(d, "managed", "domains"),
        "ExpireTime": d.get("expireTime"),
    }


def org_policy(d):
    # La forma de "spec" cambia segun el constraint; se conserva tal cual.
    return {"Name": d.get("name"), "Spec": d.get("spec")}


def firewall_policy(d):
    return {
        "DisplayName": d.get("displayName"),
        "RuleTupleCount": d.get("ruleTupleCount"),
        "Parent": d.get("parent"),
    }


def instance_group_manager(d):
    return {
        "TargetSize": d.get("targetSize"),
        "InstanceTemplate": last(d.get("instanceTemplate")),
        "BaseInstanceName": d.get("baseInstanceName"),
        "Zone": last(d.get("zone")),
        "Region": last(d.get("region")),
    }


def vpn_gateway(d):
    # asset list entrega "vpnInterfaces"; asset export puede entregar "vpnInterface".
    return {
        "Network": last(d.get("network")),
        "Region": last(d.get("region")),
        "StackType": d.get("stackType"),
        "GatewayIpVersion": d.get("gatewayIpVersion"),
        "Description": d.get("description"),
        "Interfaces": [
            {"Id": i.get("id"), "IpAddress": i.get("ipAddress")}
            for i in d.get("vpnInterfaces") or d.get("vpnInterface") or []
        ],
    }


# Los tipos que no estan aqui conservan resource.data completo en Configuration.
NORMALIZERS = {
    "compute.googleapis.com/Instance": instance,
    "compute.googleapis.com/InstanceTemplate": instance_template,
    "compute.googleapis.com/Project": compute_project,
    "compute.googleapis.com/Network": network,
    "compute.googleapis.com/Firewall": firewall,
    "compute.googleapis.com/Route": route,
    "compute.googleapis.com/Router": router,
    "compute.googleapis.com/ForwardingRule": forwarding_rule,
    "compute.googleapis.com/BackendService": backend_service,
    "compute.googleapis.com/Subnetwork": subnetwork,
    "sqladmin.googleapis.com/Instance": sql_instance,
    "storage.googleapis.com/Bucket": bucket,
    "iam.googleapis.com/ServiceAccount": service_account,
    "iam.googleapis.com/ServiceAccountKey": service_account_key,
    "serviceusage.googleapis.com/Service": enabled_service,
    "apikeys.googleapis.com/Key": api_key,
    "container.googleapis.com/Cluster": cluster,
    "compute.googleapis.com/SecurityPolicy": security_policy,
    "compute.googleapis.com/Address": address,
    "compute.googleapis.com/TargetHttpsProxy": target_https_proxy,
    "compute.googleapis.com/UrlMap": url_map,
    "compute.googleapis.com/SslCertificate": ssl_certificate,
    "orgpolicy.googleapis.com/Policy": org_policy,
    "compute.googleapis.com/FirewallPolicy": firewall_policy,
    "compute.googleapis.com/InstanceGroupManager": instance_group_manager,
    "compute.googleapis.com/VpnGateway": vpn_gateway,
}

PROJECT_TYPE = "cloudresourcemanager.googleapis.com/Project"
# Primer elemento del grafo: no es un activo, es el encabezado con la fecha de generacion.
HEADER_TYPE = "_meta/GraphHeader"


def file_info(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return {"File": os.path.basename(path), "Bytes": os.path.getsize(path), "Sha256": h.hexdigest()}


def project_of(name, ancestors, project_ids):
    """ID del proyecto dueno del recurso.

    Toma el numero de proyecto de los ancestros y lo traduce con los nodos Project de la
    extraccion. Si el proyecto no viene en la extraccion, regresa lo que traiga el nombre
    del recurso (ID o numero) o, en su defecto, el numero del ancestro.
    """
    number = next((a.split("/", 1)[1] for a in ancestors if a.startswith("projects/")), None)
    if number in project_ids:
        return project_ids[number]
    m = PROJECT_RE.search(name)
    if m:
        return project_ids.get(m.group(1), m.group(1))
    return number


def asset_type_of(asset):
    return asset.get("asset_type") or asset.get("assetType")


def sa_email(member):
    """Correo de un miembro serviceAccount (tambien 'deleted:serviceAccount:x?uid=1'); None si no lo es."""
    if member.startswith("deleted:"):
        member = member[len("deleted:"):]
    if not member.startswith("serviceAccount:"):
        return None
    return member[len("serviceAccount:"):].split("?", 1)[0].lower()


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--resources", required=True, help="extraccion con --content-type=resource")
    ap.add_argument("--iam", help="extraccion con --content-type=iam-policy (opcional)")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--scope", default="", help="alcance extraido, para el encabezado (p. ej. folders/123)")
    args = ap.parse_args()

    resources, bad = load_assets(args.resources)
    if not resources:
        sys.exit("ERROR: %s no contiene activos (lineas invalidas: %d)." % (args.resources, bad))

    # name -> bindings directos; ademas un indice correo de SA -> roles sobre cualquier recurso.
    policies = {}
    sa_roles = defaultdict(list)
    iam_bad = iam_count = 0
    if args.iam:
        iam_assets, iam_bad = load_assets(args.iam)
        iam_count = len(iam_assets)
        for p in iam_assets:
            bindings = get(p, "iam_policy", "bindings") or get(p, "iamPolicy", "bindings") or []
            name = p.get("name")
            if not name:
                continue
            policies[name] = bindings
            for b in bindings:
                for member in b.get("members") or []:
                    email = sa_email(member)
                    if email:
                        sa_roles[email].append(
                            {"TargetResource": name, "TargetType": asset_type_of(p), "Role": b.get("role")}
                        )

    # numero de proyecto -> projectId, a partir de los nodos Project de la extraccion.
    project_ids = {}
    for a in resources:
        if asset_type_of(a) == PROJECT_TYPE:
            d = get(a, "resource", "data") or {}
            if d.get("projectNumber") and d.get("projectId"):
                project_ids[str(d["projectNumber"])] = d["projectId"]

    graph = []
    for a in resources:
        atype = asset_type_of(a)
        name = a.get("name") or ""
        data = get(a, "resource", "data")
        fn = NORMALIZERS.get(atype)
        ancestors = a.get("ancestors") or []
        graph.append(
            {
                "AssetType": atype,
                "ResourceName": name,
                "Project": project_of(name, ancestors, project_ids),
                "Ancestors": ancestors,
                "Configuration": fn(data or {}) if fn else data,
                "IamBindings": policies.get(name),
            }
        )

    # correo de SA -> llaves creadas por usuarios (las SYSTEM_MANAGED las rota Google y no se pueden descargar).
    user_keys = defaultdict(list)
    for n in graph:
        if n["AssetType"] == "iam.googleapis.com/ServiceAccountKey" and n["Configuration"]["KeyType"] == "USER_MANAGED":
            c = n["Configuration"]
            user_keys[(c["ServiceAccount"] or "").lower()].append(
                {"KeyId": c["KeyId"], "ValidAfter": c["ValidAfter"], "ValidBefore": c["ValidBefore"], "Disabled": c["Disabled"]}
            )

    sa_report = [
        {
            "ServiceAccountEmail": n["Configuration"]["Email"],
            "DisplayName": n["Configuration"]["DisplayName"],
            "Project": n["Project"],
            "UniqueId": n["Configuration"]["UniqueId"],
            "Disabled": n["Configuration"]["Disabled"],
            "UserManagedKeys": user_keys.get((n["Configuration"]["Email"] or "").lower(), []),
            "EffectivePermissions": sa_roles.get((n["Configuration"]["Email"] or "").lower(), []),
        }
        for n in graph
        if n["AssetType"] == "iam.googleapis.com/ServiceAccount"
    ]

    # Todo proyecto ACTIVE tiene politica propia. Si faltan, la extraccion de IAM llego incompleta
    # (gcloud asset list pierde paginas con el tamano de pagina por omision) o la identidad no las ve.
    sin_politica = sorted(
        n["Project"] or n["ResourceName"] for n in graph
        if n["AssetType"] == PROJECT_TYPE and not n["IamBindings"]
        and (n["Configuration"] or {}).get("lifecycleState", "ACTIVE") == "ACTIVE"
    ) if args.iam else []

    # Encabezado: la fecha queda escrita DENTRO del archivo, asi no depende de la fecha de modificacion
    # que le ponga el sistema de archivos cuando alguien lo copie o lo edite.
    generado = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    actualizaciones = [a.get("updateTime") or a.get("update_time") for a in resources]
    header = {
        "AssetType": HEADER_TYPE,
        "ResourceName": "_meta/graph-header",
        "Project": None,
        "Ancestors": [],
        "Configuration": {
            "Comment": "ENCABEZADO, no es un activo. GeneratedAtUtc es la hora (UTC, reloj del equipo que lo "
                       "construyo) en que se genero este grafo; no cambia si el archivo se copia o se edita "
                       "despues. El grafo se construye justo despues de extraer el inventario de Cloud Asset "
                       "Inventory; Inputs trae la huella SHA-256 de esas extracciones.",
            "GeneratedAtUtc": generado,
            "Scope": args.scope or None,
            "Generator": "gcp-asset-graph/build_graph.py",
            "AssetCount": len(graph),
            "AssetTypes": dict(Counter(n["AssetType"] for n in graph).most_common()),
            "IamPolicyCount": iam_count if args.iam else None,
            "LatestAssetUpdateTime": max((u for u in actualizaciones if isinstance(u, str)), default=None),
            "ActiveProjectsWithoutIamPolicy": sin_politica,
            "Inputs": [file_info(p) for p in (args.resources, args.iam) if p],
        },
        "IamBindings": None,
    }

    os.makedirs(args.out_dir, exist_ok=True)
    write_json(os.path.join(args.out_dir, "grafo_maestro_auditado.json"), [header] + graph)
    write_json(os.path.join(args.out_dir, "analisis_cruce_service_accounts.json"), sa_report)

    print("Grafo generado: %s (queda en el encabezado, primer elemento del archivo)" % generado)
    print("Activos en el grafo: %d" % len(graph))
    for atype, count in Counter(n["AssetType"] for n in graph).most_common():
        print("  %6d  %s%s" % (count, atype, "" if atype in NORMALIZERS else "  (sin normalizar)"))
    print("Politicas de IAM leidas: %d; nodos del grafo con bindings: %d"
          % (iam_count, sum(1 for n in graph if n["IamBindings"])))
    print("Service accounts en el inventario: %d; con al menos un rol: %d"
          % (len(sa_report), sum(1 for s in sa_report if s["EffectivePermissions"])))
    print("Service accounts con llaves creadas por usuarios: %d (llaves: %d)"
          % (sum(1 for s in sa_report if s["UserManagedKeys"]), sum(len(s["UserManagedKeys"]) for s in sa_report)))
    if sin_politica:
        print("COBERTURA IAM INCOMPLETA: %d proyecto(s) activos sin politica en la extraccion: %s"
              % (len(sin_politica), ", ".join(sin_politica)))
        print("  Repite la extraccion de IAM con --page-size=1000 y compara el total contra la suma por tipo.")
    if bad or iam_bad:
        print("ADVERTENCIA: lineas que no son JSON valido: recursos=%d, iam=%d" % (bad, iam_bad), file=sys.stderr)
        sys.exit(2)
    if sin_politica:
        sys.exit(3)


if __name__ == "__main__":
    main()
