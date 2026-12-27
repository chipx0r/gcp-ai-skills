#!/usr/bin/env python3
"""Amplía los informes de gcp-security-audit con plan de acción, explicación y recomendaciones.

Uso: python3 -I enrich.py [--out-dir DIR] informe.md [...]
Escribe una copia ampliada (no toca el original). Idempotente: un informe ya ampliado se deja igual.
Secciones que agrega:
  - "## Plan de acción priorizado"                 antes de "## Matriz de cobertura"
  - "## C. Explicación de hallazgos y recomendaciones"  antes de "## Inventario de roles primitivos"
  - "## D. Cómo cerrar las brechas de cobertura"   al final
Los comandos de verificación son de solo lectura; los de remediación son ejemplos para el dueño del
proyecto (esta auditoría no modifica nada).
"""
import os
import re
import sys

MARK = "<!-- ampliado: enrich.py (gcp) -->"
SEV_ORDER = {"High": 0, "Medium": 1, "Low": 2, "Info": 3}
PLAZO = {"High": "Inmediato: ≤ 7 días (≤ 48 h si el recurso es productivo o expone datos)",
         "Medium": "≤ 30 días", "Low": "≤ 90 días o en el siguiente ciclo de hardening", "Info": "—"}

CAT = [
    dict(id="sa_prim", match=r"^Cuentas de servicio con roles primitivos|^Cuenta de servicio por defecto con rol primitivo",
         nombre="Cuentas de servicio con owner/editor", accion="Reemplazar owner/editor de cuentas de servicio por roles mínimos",
         que="Una cuenta de servicio tiene roles/owner o roles/editor en el proyecto o heredados de una carpeta u organización.",
         riesgo="El token de una cuenta de servicio se obtiene desde cualquier VM, pod o función que corra con ella, o con una "
                "llave filtrada: quien lo tenga puede leer, modificar o borrar casi todo lo que cubre el rol.",
         pasos=["Ver qué usa realmente la cuenta (IAM Recommender o Policy Analyzer) y crear un rol predefinido o propio con eso.",
                "Quitar owner/editor; en la cuenta de Compute por defecto, retirar editor y usar cuentas dedicadas por carga.",
                "Aplicar la política iam.automaticIamGrantsForDefaultServiceAccounts para que no vuelva a ocurrir."],
         verificar="gcloud projects get-iam-policy {p} --flatten='bindings[].members' "
                   "--filter='bindings.role:(roles/owner roles/editor) AND bindings.members:serviceAccount' "
                   "--format='table(bindings.role,bindings.members)'",
         remediar="gcloud projects remove-iam-policy-binding {p} --member='serviceAccount:<cuenta>' --role='roles/editor'",
         refs="CIS Google Cloud Foundations 1.5 · 4.1"),
    dict(id="user_prim", match=r"^Roles primitivos \(owner/editor\) asignados directamente a usuarios",
         nombre="Owner/editor asignados a usuarios individuales", accion="Mover owner/editor de usuarios a grupos con roles mínimos",
         que="Personas con roles/owner o roles/editor asignados directamente (no por grupo).",
         riesgo="Permisos amplios difíciles de auditar y de retirar cuando la persona cambia de puesto; una cuenta "
                "comprometida tiene alcance sobre todo el proyecto.",
         pasos=["Definir grupos por función con roles predefinidos acotados.",
                "Quitar las asignaciones directas y dejar owner solo a un grupo de emergencia con MFA y alertas."],
         verificar="gcloud projects get-iam-policy {p} --flatten='bindings[].members' "
                   "--filter='bindings.role:(roles/owner roles/editor) AND bindings.members:user' --format='table(bindings.role,bindings.members)'",
         remediar="gcloud projects remove-iam-policy-binding {p} --member='user:<correo>' --role='roles/owner'",
         refs="CIS Google Cloud Foundations 1.x (separación de funciones)"),
    dict(id="iam_public", match=r"^Política IAM con allUsers",
         nombre="IAM de proyecto/carpeta con miembros públicos", accion="Quitar allUsers/allAuthenticatedUsers de la política IAM",
         que="La política IAM de un proyecto, carpeta u organización incluye allUsers o allAuthenticatedUsers.",
         riesgo="Cualquier persona (o cualquier cuenta de Google) recibe ese rol sobre todos los recursos del alcance.",
         pasos=["Quitar el miembro público de inmediato.", "Activar iam.allowedPolicyMemberDomains para impedirlo a futuro."],
         verificar="gcloud projects get-iam-policy {p} --format=json | grep -E 'allUsers|allAuthenticatedUsers'",
         remediar="gcloud projects remove-iam-policy-binding {p} --member=allUsers --role=<rol>",
         refs="CIS Google Cloud Foundations 1.1"),
    dict(id="impersonation", match=r"^Roles que permiten suplantar",
         nombre="Suplantación de cuentas de servicio a nivel proyecto", accion="Asignar Token Creator / Service Account User por cuenta, no por proyecto",
         que="Roles como serviceAccountTokenCreator o serviceAccountUser asignados sobre todo el proyecto o más arriba.",
         riesgo="Quien los tiene puede actuar como cualquier cuenta de servicio del proyecto, incluidas las que tienen owner/editor: "
                "es una escalada de privilegios directa.",
         pasos=["Mover cada asignación a la cuenta de servicio concreta que se necesita.",
                "Revisar en Cloud Audit Logs (GenerateAccessToken) quién la ha usado."],
         verificar="gcloud projects get-iam-policy {p} --flatten='bindings[].members' "
                   "--filter='bindings.role:(roles/iam.serviceAccountTokenCreator roles/iam.serviceAccountUser)' --format='table(bindings.role,bindings.members)'",
         remediar="gcloud iam service-accounts add-iam-policy-binding <cuenta> --member='user:<correo>' --role='roles/iam.serviceAccountTokenCreator'\n"
                  "gcloud projects remove-iam-policy-binding {p} --member='user:<correo>' --role='roles/iam.serviceAccountTokenCreator'",
         refs="CIS Google Cloud Foundations 1.6"),
    dict(id="personal", match=r"^Cuentas personales",
         nombre="Cuentas personales con acceso", accion="Reemplazar cuentas personales por identidades corporativas",
         que="Direcciones de dominios de consumo (gmail.com, outlook.com…) con roles en el proyecto.",
         riesgo="La organización no controla esas cuentas (MFA, baja al salir, recuperación), y el acceso no se revoca al terminar la relación.",
         pasos=["Crear o usar la identidad corporativa (Cloud Identity / Workspace) o una federada.",
                "Quitar la cuenta personal y activar iam.allowedPolicyMemberDomains con el ID de cliente de la organización."],
         verificar="gcloud projects get-iam-policy {p} --format=json | grep -iE '@(gmail|googlemail|outlook|hotmail|yahoo)\\.'",
         refs="CIS Google Cloud Foundations 1.1"),
    dict(id="key_old", match=r"^Llaves de cuenta de servicio gestionadas por el usuario con más de 90",
         nombre="Llaves de cuentas de servicio antiguas", accion="Rotar o eliminar las llaves de más de 90 días",
         que="Llaves JSON creadas por usuarios, válidas desde hace más de 90 días.",
         riesgo="Una llave es una credencial permanente fuera de GCP (equipos, repositorios, CI); si se filtra da el acceso "
                "de la cuenta hasta que alguien la borre.",
         pasos=["Identificar dónde se usa cada llave (Policy Analyzer / métricas de uso de llaves).",
                "Sustituir por Workload Identity Federation o suplantación de corta duración; si no es posible, rotar.",
                "Eliminar la llave antigua y bloquear nuevas con iam.disableServiceAccountKeyCreation."],
         verificar="gcloud iam service-accounts keys list --iam-account=<cuenta> --managed-by=user --project={p}",
         remediar="gcloud iam service-accounts keys delete <id-llave> --iam-account=<cuenta> --project={p}",
         refs="CIS Google Cloud Foundations 1.7"),
    dict(id="key_new", match=r"^Llaves de cuenta de servicio gestionadas por el usuario \(recientes\)",
         nombre="Llaves de cuentas de servicio recientes", accion="Justificar o eliminar las llaves de cuenta de servicio",
         que="Llaves JSON creadas por usuarios en los últimos 90 días.",
         riesgo="Igual que una llave antigua, solo que con menos tiempo de exposición.",
         pasos=["Confirmar el dueño y el uso de cada llave.", "Migrar a Workload Identity Federation cuando sea posible."],
         verificar="gcloud iam service-accounts keys list --iam-account=<cuenta> --managed-by=user --project={p}",
         refs="CIS Google Cloud Foundations 1.4"),
    dict(id="fw_admin", match=r"^Reglas de firewall abiertas a 0\.0\.0\.0/0 en puertos de administración",
         nombre="Firewall abierto a Internet en puertos de administración o bases de datos",
         accion="Cerrar SSH/RDP/BD a Internet y usar IAP o rangos de confianza",
         que="Reglas de entrada con origen 0.0.0.0/0 (o ::/0) hacia puertos como 22, 3389 o de bases de datos.",
         riesgo="Esos puertos reciben escaneos y ataques de fuerza bruta constantes; una credencial débil o una vulnerabilidad "
                "del servicio da acceso directo a la VM.",
         pasos=["Limitar sourceRanges a las redes de la organización.",
                "Para SSH/RDP usar IAP TCP forwarding (origen 35.235.240.0/20) con OS Login.",
                "Borrar las reglas que no se usen; revisar las que aplican a todas las instancias (sin targetTags)."],
         verificar="gcloud compute firewall-rules list --project={p} --filter='direction=INGRESS AND sourceRanges:0.0.0.0/0' "
                   "--format='table(name,network,allowed[].map().firewall_rule().list(),targetTags.list())'",
         remediar="gcloud compute firewall-rules update {fw} --project={p} --source-ranges=35.235.240.0/20",
         refs="CIS Google Cloud Foundations 3.6 · 3.7"),
    dict(id="fw_web", match=r"^Reglas de firewall abiertas a 0\.0\.0\.0/0 en puertos de interfaces web",
         nombre="Interfaces web de desarrollo o clúster abiertas a Internet", accion="Cerrar interfaces web de clúster/desarrollo a Internet",
         que="Puertos de Jupyter, YARN, Spark, Grafana o similares abiertos a 0.0.0.0/0.",
         riesgo="Muchas de estas interfaces no piden autenticación o permiten ejecutar código (Jupyter, YARN): es una vía de entrada "
                "frecuente a clústeres Dataproc y VMs de análisis.",
         pasos=["Cerrar la regla a Internet.", "Publicar las interfaces con Dataproc Component Gateway o IAP."],
         verificar="gcloud compute firewall-rules list --project={p} --filter='sourceRanges:0.0.0.0/0'",
         refs="Buenas prácticas de Dataproc (Component Gateway)"),
    dict(id="default_net", match=r"^Existe la red VPC 'default'",
         nombre="Red VPC default", accion="Eliminar o endurecer la red default",
         que="La red default trae reglas precreadas (default-allow-ssh, -rdp, -icmp, -internal) muy permisivas.",
         riesgo="Las VMs que se crean sin pensar en la red heredan esas reglas.",
         pasos=["Migrar las cargas a VPC diseñadas y borrar la red default.", "Usar la política compute.skipDefaultNetworkCreation."],
         verificar="gcloud compute firewall-rules list --project={p} --filter='network:default'",
         refs="CIS Google Cloud Foundations 3.1"),
    dict(id="bucket_pub", match=r"^Buckets con acceso público",
         nombre="Buckets públicos", accion="Quitar el acceso público de los buckets",
         que="Buckets con allUsers o allAuthenticatedUsers en su política IAM.",
         riesgo="Cualquier persona puede leer (o, según el rol, escribir) los objetos: fuga de datos o uso del bucket para alojar contenido.",
         pasos=["Confirmar con el dueño si el bucket debe ser público (sitio estático) y qué objetos.",
                "Quitar los miembros públicos y activar Public Access Prevention.",
                "Si hace falta publicar, usar Cloud CDN / URLs firmadas."],
         verificar="gcloud storage buckets get-iam-policy gs://{bucket} --format=json",
         remediar="gcloud storage buckets remove-iam-policy-binding gs://{bucket} --member=allUsers --role=roles/storage.objectViewer\n"
                  "gcloud storage buckets update gs://{bucket} --public-access-prevention",
         refs="CIS Google Cloud Foundations 5.1"),
    dict(id="bucket_pap", match=r"^Buckets sin Public Access Prevention|^Buckets sin uniform bucket-level access",
         nombre="Buckets sin protecciones de acceso", accion="Activar Public Access Prevention y uniform bucket-level access",
         que="Buckets donde todavía se puede conceder acceso público o controlar el acceso con ACL por objeto.",
         riesgo="Un cambio accidental (ACL de un objeto, rol público) expone datos sin que la política IAM del bucket lo muestre.",
         pasos=["Activar uniform bucket-level access y Public Access Prevention.", "Forzarlo con storage.publicAccessPrevention y storage.uniformBucketLevelAccess."],
         verificar="gcloud storage buckets describe gs://{bucket} --format='value(public_access_prevention,uniform_bucket_level_access)'",
         remediar="gcloud storage buckets update gs://{bucket} --uniform-bucket-level-access --public-access-prevention",
         refs="CIS Google Cloud Foundations 5.2"),
    dict(id="vm_identity", match=r"^VM con cuenta por defecto o rol primitivo|^VM con rol primitivo y scopes",
         nombre="VMs que corren con una identidad demasiado poderosa", accion="Asignar a cada VM una cuenta dedicada con roles mínimos",
         que="Instancias que usan la cuenta por defecto o una cuenta con owner/editor, con scopes amplios.",
         riesgo="Cualquier proceso en la VM (o un atacante que la comprometa, p. ej. por un puerto expuesto) pide al servidor de "
                "metadatos el token de esa cuenta y actúa sobre el proyecto con sus permisos.",
         pasos=["Crear una cuenta de servicio por carga con solo los roles que necesita.",
                "Cambiar la cuenta de la VM (requiere detenerla) y limitar los scopes si no se usa cloud-platform con IAM fino.",
                "Priorizar las VMs con IP pública y puertos expuestos (columna 'Expuesta' de la tabla de identidad)."],
         verificar="gcloud compute instances describe {vm} --zone={zone} --project={p} --format='yaml(serviceAccounts)'",
         remediar="gcloud compute instances set-service-account {vm} --zone={zone} --project={p} "
                  "--service-account=<cuenta-dedicada> --scopes=cloud-platform",
         refs="CIS Google Cloud Foundations 4.1 · 4.2"),
    dict(id="vm_ssh", match=r"^(VM con )?[Ll]laves SSH .*sin OS Login",
         nombre="Llaves SSH en metadatos sin OS Login", accion="Activar OS Login y retirar llaves SSH de los metadatos",
         que="Llaves públicas SSH guardadas en los metadatos del proyecto o de la VM.",
         riesgo="Las llaves de metadatos no caducan ni se ligan a la identidad corporativa: una persona que se va conserva el acceso; "
                "las llaves de proyecto entran a todas las VMs.",
         pasos=["Activar enable-oslogin=TRUE a nivel proyecto (o la política compute.requireOsLogin).",
                "Retirar ssh-keys de los metadatos y conceder roles/compute.osLogin a quien lo necesite."],
         verificar="gcloud compute project-info describe --project={p} --format='value(commonInstanceMetadata.items[].key)'",
         remediar="gcloud compute project-info add-metadata --project={p} --metadata=enable-oslogin=TRUE",
         refs="CIS Google Cloud Foundations 4.3 · 4.4"),
    dict(id="vm_serial", match=r"^VM con puerto serie",
         nombre="Puerto serie interactivo habilitado", accion="Desactivar el puerto serie interactivo",
         que="La consola serie interactiva está activa.", riesgo="Permite entrar a la consola de la VM desde la API, sin pasar por el firewall.",
         pasos=["Quitar serial-port-enable de los metadatos.", "Forzar compute.disableSerialPortAccess."],
         verificar="gcloud compute instances describe {vm} --zone={zone} --project={p} --format='value(metadata.items)'",
         refs="CIS Google Cloud Foundations 4.5"),
    dict(id="vm_boot", match=r"^VM sin Secure Boot",
         nombre="VMs sin Secure Boot", accion="Activar Shielded VM (Secure Boot) en la próxima ventana",
         que="La VM arranca sin verificar la firma del cargador y del kernel.", riesgo="Facilita rootkits de arranque persistentes.",
         pasos=["Activar Secure Boot (requiere detener la VM y una imagen compatible).", "Usar compute.requireShieldedVm para nuevas VMs."],
         verificar="gcloud compute instances describe {vm} --zone={zone} --project={p} --format='value(shieldedInstanceConfig)'",
         refs="CIS Google Cloud Foundations 4.8"),
    dict(id="sql_open", match=r"^Cloud SQL con IP pública y red autorizada 0\.0\.0\.0/0",
         nombre="Base de datos Cloud SQL abierta a Internet", accion="Quitar 0.0.0.0/0 de Cloud SQL y usar IP privada",
         que="Instancias con IP pública que aceptan conexiones desde cualquier dirección.",
         riesgo="La base queda expuesta a fuerza bruta y a vulnerabilidades del motor; es el camino más directo a una fuga de datos.",
         pasos=["Quitar la red 0.0.0.0/0.", "Migrar a IP privada o conectar con Cloud SQL Auth Proxy / conectores con IAM.",
                "Revisar en los logs del motor si hubo conexiones desde IPs desconocidas."],
         verificar="gcloud sql instances describe <instancia> --project={p} --format='yaml(settings.ipConfiguration)'",
         remediar="gcloud sql instances patch <instancia> --project={p} --clear-authorized-networks",
         refs="CIS Google Cloud Foundations 6.5"),
    dict(id="sql_other", match=r"^Cloud SQL",
         nombre="Configuración de Cloud SQL", accion="Exigir TLS, IP privada y respaldos en Cloud SQL",
         que="Instancias con IP pública, sin TLS obligatorio o sin respaldos automáticos.",
         riesgo="Credenciales o datos en claro en la red; sin respaldos no hay recuperación ante borrado o ransomware.",
         pasos=["sslMode=ENCRYPTED_ONLY.", "Respaldos automáticos con PITR.", "IP privada cuando sea posible."],
         verificar="gcloud sql instances describe <instancia> --project={p} --format='yaml(settings.ipConfiguration,settings.backupConfiguration)'",
         remediar="gcloud sql instances patch <instancia> --project={p} --ssl-mode=ENCRYPTED_ONLY --backup-start-time=03:00",
         refs="CIS Google Cloud Foundations 6.4 · 6.6 · 6.7"),
    dict(id="gke", match=r"^(GKE|Nodos GKE)",
         nombre="Configuración de GKE", accion="Endurecer los clústeres GKE (RBAC, plano de control, Workload Identity)",
         que="Clústeres con ABAC heredado, plano de control público sin redes autorizadas, sin Workload Identity o con nodos sobreprivilegiados.",
         riesgo="Escalada dentro del clúster o desde un pod comprometido hacia el proyecto.",
         pasos=["Desactivar legacy ABAC.", "Activar master authorized networks o endpoint privado.",
                "Activar Workload Identity y usar una cuenta de nodo con roles mínimos."],
         verificar="gcloud container clusters describe <clúster> --location=<ubicación> --project={p} "
                   "--format='yaml(legacyAbac,masterAuthorizedNetworksConfig,workloadIdentityConfig,nodeConfig.serviceAccount)'",
         refs="CIS GKE Benchmark 5.x"),
    dict(id="log_vm_token", match=r"^Cambios sensibles hechos con el token de una VM",
         nombre="Cambios sensibles con el token de una VM", accion="Investigar los cambios hechos con el token de una VM",
         que="Llamadas como SetIamPolicy o CreateServiceAccountKey autenticadas con el token de una instancia (servidor de metadatos).",
         riesgo="Es la firma típica de un atacante que comprometió una VM y usa su cuenta para escalar o persistir.",
         pasos=["Tratarlo como posible incidente: identificar la VM, preservar evidencia (snapshot) y revisar sus accesos.",
                "Revisar el cambio concreto (qué rol o llave se creó) y revertirlo si no fue legítimo.",
                "Quitar a la cuenta de la VM los permisos que le permitieron el cambio."],
         verificar="gcloud logging read 'protoPayload.authenticationInfo.serviceAccountDelegationInfo.firstPartyPrincipal.principalEmail:\"compute-system\"' "
                   "--project={p} --freshness=30d --limit=50 --format='table(timestamp,protoPayload.methodName,protoPayload.authenticationInfo.principalEmail)'",
         refs="Google Cloud: detección de abuso de tokens de metadatos"),
    dict(id="log_keys", match=r"^Creación de llaves de cuenta de servicio",
         nombre="Creación reciente de llaves", accion="Validar cada creación reciente de llaves de cuenta de servicio",
         que="Se crearon llaves de cuenta de servicio en la ventana revisada.", riesgo="Es una técnica común de persistencia.",
         pasos=["Confirmar con quien la creó.", "Si no es legítima, eliminar la llave y revisar el resto de su actividad."],
         verificar="gcloud logging read 'protoPayload.methodName=\"google.iam.admin.v1.CreateServiceAccountKey\"' --project={p} --freshness=30d",
         refs="MITRE ATT&CK T1098.001"),
    dict(id="data_access", match=r"^Data Access audit logs no configurados",
         nombre="Data Access logs desactivados", accion="Activar Data Access logs en los servicios con datos sensibles",
         que="Solo se registran los cambios de administración, no quién lee o escribe datos.",
         riesgo="Ante una fuga no se podrá saber qué datos se leyeron ni quién (BigQuery, Cloud Storage, Cloud SQL).",
         pasos=["Activar DATA_READ/DATA_WRITE a nivel organización para los servicios con datos sensibles.",
                "Estimar el costo de logging y definir retención y exclusiones."],
         verificar="gcloud projects get-iam-policy {p} --format='yaml(auditConfigs)'",
         refs="CIS Google Cloud Foundations 2.1"),
    dict(id="orgpol", match=r"^Restricciones de organización no aplicadas",
         nombre="Políticas de organización ausentes", accion="Definir las políticas de organización de base",
         que="Restricciones preventivas que no están aplicadas al proyecto (ni heredadas).",
         riesgo="Sin ellas, cada proyecto depende de que nadie cometa el error (llaves, IPs públicas, dominios externos).",
         pasos=["Definirlas a nivel organización o carpeta en modo dry-run, revisar el impacto y luego aplicarlas.",
                "Documentar las excepciones por proyecto."],
         verificar="gcloud org-policies describe iam.disableServiceAccountKeyCreation --project={p} --effective",
         refs="Google Cloud: políticas de organización recomendadas"),
    dict(id="budget", match=r"^Ningún presupuesto",
         nombre="Sin presupuesto ni alertas de costo", accion="Crear presupuestos con alertas por proyecto",
         que="Ningún presupuesto de la cuenta de facturación cubre este proyecto.",
         riesgo="Un abuso (minería con credenciales robadas, recursos olvidados) se detecta con la factura, semanas después.",
         pasos=["Crear un presupuesto con umbrales (50/90/100 %) y destinatarios.", "Exportar la facturación a BigQuery para detectar picos."],
         verificar="gcloud billing budgets list --billing-account=<cuenta-de-facturación>",
         refs="Buenas prácticas de Cloud Billing"),
    dict(id="scc_off", match=r"^Security Command Center no habilitado",
         nombre="Security Command Center apagado", accion="Activar Security Command Center a nivel organización",
         que="No hay hallazgos de SCC para el proyecto.", riesgo="Se pierde la evaluación continua (Security Health Analytics) y la detección de amenazas.",
         pasos=["Activar SCC Standard (sin costo) a nivel organización; valorar Premium por Event Threat Detection."],
         verificar="gcloud scc findings list projects/{p} --limit=5",
         refs="Google Cloud Security Command Center"),
    dict(id="recommender", match=r"^IAM Recommender",
         nombre="Permisos sobrantes según IAM Recommender", accion="Aplicar las recomendaciones de IAM Recommender",
         que="Google detectó permisos concedidos que no se usaron en 90 días.", riesgo="Superficie de ataque innecesaria.",
         pasos=["Revisar cada recomendación con el dueño y aplicarla."],
         verificar="gcloud recommender recommendations list --recommender=google.iam.policy.Recommender --location=global --project={p}",
         refs="IAM Recommender"),
]
GENERIC = dict(id="generic", nombre=None, generico=True)

PERMISOS = {
    "scc": "roles/securitycenter.findingsViewer (a nivel organización) y SCC activado",
    "recommender_iam": "roles/recommender.iamViewer y la API recommender.googleapis.com habilitada en el proyecto de cuota",
    "logging": "roles/logging.viewer (Admin Activity); roles/logging.privateLogViewer para Data Access",
    "services": "roles/serviceusage.serviceUsageViewer",
    "iam": "roles/iam.securityReviewer", "ancestors_iam": "roles/iam.securityReviewer en carpetas/organización y resourcemanager.folders.get",
    "orgpolicy": "roles/orgpolicy.policyViewer", "service_accounts": "roles/iam.securityReviewer",
    "sa_keys": "roles/iam.securityReviewer", "firewall": "roles/compute.viewer", "networks": "roles/compute.viewer",
    "instances": "roles/compute.viewer", "projectinfo": "roles/compute.viewer (compute.projects.get)",
    "buckets": "roles/storage.insightsCollectorService o roles/viewer (storage.buckets.list)",
    "bucket_iam": "storage.buckets.getIamPolicy (roles/iam.securityReviewer)", "sql": "roles/cloudsql.viewer",
    "gke": "roles/container.clusterViewer", "billing": "roles/billing.viewer en la cuenta de facturación",
    "budgets": "roles/billing.viewer (billing.budgets.list) en la cuenta de facturación",
}


def classify(title):
    for e in CAT:
        if re.search(e["match"], title):
            return e
    return GENERIC


def cells(line):
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def parse_findings(md):
    rows, sec = [], ""
    for line in md.splitlines():
        if line.startswith("## "):
            sec = line
        if not (sec.startswith("## A.") or sec.startswith("## B.")) or not line.startswith("| "):
            continue
        c = cells(line)
        if len(c) == 6 and c[0] in SEV_ORDER:
            rows.append(dict(sev=c[0], title=re.sub(r"\s*_\(también en .*\)_", "", c[1]), dup="_(también en" in c[1],
                             control=c[2], resources=c[3], fix=c[4], evidence=c[5]))
    return rows


def parse_gaps(md):
    out, inside = [], False
    for line in md.splitlines():
        if line.startswith("## Brechas"):
            inside = True
            continue
        if inside and line.startswith("## "):
            break
        c = cells(line) if inside and line.startswith("| ") else []
        if len(c) == 4 and c[0] not in ("Check",) and not c[0].startswith("---"):
            out.append(dict(check=c[0], status=c[1], scope=c[2], detail=c[3]))
    return out


def fill(tpl, rows, project):
    txt = " ".join(r["resources"] for r in rows)
    vm = re.search(r"(?:^|;\s*)([a-z][a-z0-9-]*) \(([a-z]+-[a-z]+\d-[a-z])\)", txt)
    b = re.search(r"gs://([a-z0-9._-]+)", txt)
    fw = re.search(r"(?:^|;\s*)([a-z][a-z0-9-]*) \([^)]+\): ", txt)
    return (tpl.replace("{p}", project).replace("{vm}", vm.group(1) if vm else "<vm>")
            .replace("{zone}", vm.group(2) if vm else "<zona>").replace("{bucket}", b.group(1) if b else "<bucket>")
            .replace("{fw}", fw.group(1) if fw else "<regla>"))


def ordered_groups(rows):
    groups = {}
    for r in rows:
        if r["sev"] == "Info" or r["dup"]:
            continue
        e = classify(r["title"])
        key = e["id"] if e is not GENERIC else "g:" + r["title"]
        g = groups.setdefault(key, dict(entry=e if e is not GENERIC else dict(GENERIC, nombre=r["title"]), rows=[], sev=r["sev"]))
        g["rows"].append(r)
        if SEV_ORDER[r["sev"]] < SEV_ORDER[g["sev"]]:
            g["sev"] = r["sev"]
    return sorted(groups.values(), key=lambda g: (SEV_ORDER[g["sev"]], -len(g["rows"])))


def project_of(md):
    m = re.search(r"^# .*proyecto\s+(\S+)", md, re.M)
    return m.group(1) if m else "<proyecto>"


def sections(md):
    p = project_of(md)
    groups = ordered_groups(parse_findings(md))
    plan = ["## Plan de acción priorizado", "", "_Plazos sugeridos según la severidad; ajustar al criterio de riesgo del cliente._", "",
            "| # | Acción recomendada | Severidad | Plazo sugerido |", "|---|---|---|---|"]
    for n, g in enumerate(groups, 1):
        plan.append("| %d | %s | %s | %s |" % (n, g["entry"].get("accion") or g["rows"][0]["fix"] or g["entry"]["nombre"],
                                               g["sev"], PLAZO[g["sev"]]))
    if not groups:
        plan.append("| — | Sin hallazgos que remediar (revisar las brechas de cobertura) | — | — |")
    C = ["## C. Explicación de hallazgos y recomendaciones", "",
         "Para cada tipo de hallazgo: qué se encontró en este proyecto, qué significa, por qué es un riesgo, qué hacer y "
         "cómo verificarlo. Los comandos de verificación son de solo lectura; los de remediación son ejemplos para el "
         "equipo dueño del proyecto, a aplicar con su proceso de cambios (esta auditoría no modificó nada).", ""]
    for n, g in enumerate(groups, 1):
        e, rs = g["entry"], g["rows"]
        C += ["### C%d %s" % (n, e["nombre"]), "", "**Severidad:** %s · **Plazo sugerido:** %s" % (g["sev"], PLAZO[g["sev"]]), "",
              "**Qué se encontró en este proyecto:**", ""]
        C += ["- %s: %s — %s %s" % (r["sev"], r["title"], r["resources"], r["evidence"]) for r in sorted(rs, key=lambda r: SEV_ORDER[r["sev"]])]
        C.append("")
        if e.get("generico"):
            if rs[0]["fix"]:
                C += ["**Recomendación:** " + rs[0]["fix"], ""]
            continue
        C += ["**Qué significa:** " + e["que"], "", "**Por qué es un riesgo:** " + e["riesgo"], "", "**Recomendación:**", ""]
        C += ["%d. %s" % (k, s) for k, s in enumerate(e["pasos"], 1)] + [""]
        C += ["**Cómo verificar (solo lectura):**", "", "```", fill(e["verificar"], rs, p), "```", ""]
        if e.get("remediar"):
            C += ["**Ejemplo de remediación (cambio; lo aplica el dueño del proyecto):**", "", "```", fill(e["remediar"], rs, p), "```", ""]
        C += ["**Referencias:** " + e["refs"], ""]
    if not groups:
        C += ["_Sin hallazgos. Revisar la sección D: una comprobación sin permiso no equivale a un resultado limpio._", ""]
    gaps = parse_gaps(md)
    D = []
    if gaps:
        D = ["## D. Cómo cerrar las brechas de cobertura", "",
             "Estas comprobaciones no pudieron evaluarse. Para la siguiente auditoría hay que conceder el rol indicado a la "
             "identidad de auditoría (de preferencia a nivel organización o carpeta) o justificar por qué no aplica.", "",
             "| Comprobación | Estado | Alcance | Rol o acción necesaria |", "|---|---|---|---|"]
        for gp in gaps:
            if "not_enabled" in gp["status"]:
                need = "La API está apagada en el proyecto (o en el proyecto de cuota): no se habilitó; decidir si debe activarse."
            elif "unavailable" in gp["status"]:
                need = "La credencial dejó de ser válida durante la recolección: renovar y repetir."
            else:
                need = PERMISOS.get(gp["check"], "Revisar el permiso indicado en el detalle del error.")
            D.append("| %s | %s | %s | %s |" % (gp["check"], gp["status"], gp["scope"], need))
        D.append("")
    return "\n".join(plan) + "\n", "\n".join(C), "\n".join(D)


def enrich(md):
    if MARK in md:
        return md
    plan, C, D = sections(md)
    out, ip, ic = [], False, False
    for line in md.splitlines():
        if not ip and line.startswith("## Matriz de cobertura"):
            out += plan.splitlines() + [""]
            ip = True
        if not ic and (line.startswith("## Inventario de roles primitivos") or line.startswith("## Brechas")):
            out += C.splitlines() + [""]
            ic = True
        out.append(line)
    if D:
        out += [""] + D.splitlines()
    return "\n".join(out).rstrip() + "\n\n" + MARK + "\n"


def main(argv):
    out_dir = None
    if argv[:1] == ["--out-dir"]:
        out_dir, argv = argv[1], argv[2:]
    if not argv:
        sys.exit(__doc__)
    for f in argv:
        md = open(f, encoding="utf-8").read()
        dest = os.path.join(out_dir, os.path.basename(f)) if out_dir else f[:-3] + ".ampliado.md"
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(enrich(md))
        print(dest)


if __name__ == "__main__":
    main(sys.argv[1:])
