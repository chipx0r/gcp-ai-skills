#!/usr/bin/env python3
"""gcloud simulado para probar collect.sh + analyze.py sin GCP (datos ficticios, resultado conocido).

Uso: se instala como `gcloud` en un PATH de prueba (ver probar.sh). Responde según los argumentos.
Proyecto ficticio: demo-proj-001 (número 111111111111). Los valores de metadatos llevan un
"SECRETO-DE-PRUEBA" para comprobar que sanitize.py lo elimina antes de guardar.
"""
import json
import sys

a = [x for x in sys.argv[1:] if x != "--quiet"]
s = " ".join(a)
P, N = "demo-proj-001", "111111111111"
DSA = "%s-compute@developer.gserviceaccount.com" % N
APP = "app@%s.iam.gserviceaccount.com" % P


def out(o):
    print(json.dumps(o))
    sys.exit(0)


def fail(msg, rc=1):
    print(msg, file=sys.stderr)
    sys.exit(rc)


if s.startswith("config get-value account"):
    print("auditor@demo-proj-001.iam.gserviceaccount.com"); sys.exit(0)
if s.startswith("auth list"):
    print("auditor@demo-proj-001.iam.gserviceaccount.com"); sys.exit(0)
if s.startswith("config set") or s.startswith("auth revoke"):
    sys.exit(0)
if s.startswith("auth print-access-token"):
    print("token-simulado-no-real"); sys.exit(0)
if s.startswith("asset search-all-resources"):
    print("demo-proj-001\tACTIVE\ndemo-proj-002\tACTIVE\nviejo-proj-003\tDELETE_REQUESTED"); sys.exit(0)
if s.startswith("info"):
    print(sys.executable); sys.exit(0)
if s.startswith("version"):
    print("999.0.0"); sys.exit(0)
if s.startswith("billing projects describe"):
    out({"billingAccountName": "billingAccounts/000000-AAAAAA-BBBBBB", "billingEnabled": True})
if s.startswith("projects describe"):
    out({"projectId": P, "projectNumber": N, "name": "Demo", "parent": {"type": "folder", "id": "222222222222"}})
if "services list" in s:
    out([{"config": {"name": n}} for n in ("compute.googleapis.com", "storage.googleapis.com", "sqladmin.googleapis.com",
                                          "logging.googleapis.com", "iam.googleapis.com")])
if "projects get-iam-policy" in s:
    out({"bindings": [
        {"role": "roles/owner", "members": ["user:jefe@demo.com"]},
        {"role": "roles/editor", "members": ["serviceAccount:" + DSA, "user:externo@gmail.com", "group:devs@demo.com"]},
        {"role": "roles/iam.serviceAccountTokenCreator", "members": ["user:ops@demo.com"]},
        {"role": "roles/viewer", "members": ["group:auditoria@demo.com"]}]})
if "get-ancestors-iam-policy" in s:
    out([{"id": P, "type": "project", "policy": {}},
         {"id": "222222222222", "type": "folder", "policy": {"bindings": [{"role": "roles/owner", "members": ["serviceAccount:" + APP]}]}}])
if "org-policies describe" in s:
    c = a[a.index("describe") + 1]
    if c == "iam.managed.disableServiceAccountKeyCreation":
        fail("ERROR: (gcloud.org-policies.describe) NOT_FOUND: Requested entity was not found.")
    if c == "compute.requireOsLogin":
        out({"name": c, "spec": {"rules": [{"enforce": True}]}})
    out({"name": c, "spec": {}})
if "service-accounts list" in s:
    out([{"email": DSA}, {"email": APP}])
if "keys list" in s:
    if APP in s:
        out([{"name": "projects/%s/serviceAccounts/%s/keys/abcdef0123456789" % (P, APP), "keyType": "USER_MANAGED",
              "validAfterTime": "2025-01-10T00:00:00Z"}])
    out([])
if "firewall-rules list" in s:
    out([{"name": "allow-ssh-all", "network": "global/networks/default", "direction": "INGRESS", "sourceRanges": ["0.0.0.0/0"],
          "allowed": [{"IPProtocol": "tcp", "ports": ["22", "8080-8090"]}]},
         {"name": "allow-web", "network": "global/networks/default", "direction": "INGRESS", "sourceRanges": ["0.0.0.0/0"],
          "allowed": [{"IPProtocol": "tcp", "ports": ["443"]}]},
         {"name": "internal", "network": "global/networks/default", "direction": "INGRESS", "sourceRanges": ["10.0.0.0/8"],
          "allowed": [{"IPProtocol": "all"}]}])
if "networks list" in s:
    out([{"name": "default"}])
if "sql instances list" in s:
    out([{"name": "db1", "databaseVersion": "POSTGRES_15",
          "settings": {"ipConfiguration": {"ipv4Enabled": True, "authorizedNetworks": [{"value": "0.0.0.0/0"}]},
                       "backupConfiguration": {"enabled": False}}}])
if "compute instances list" in s:
    out([{"name": "vm-web", "zone": "zones/us-central1-a",
          "networkInterfaces": [{"network": "global/networks/default", "accessConfigs": [{"natIP": "203.0.113.10"}]}],
          "serviceAccounts": [{"email": DSA, "scopes": ["https://www.googleapis.com/auth/cloud-platform"]}],
          "metadata": {"items": [{"key": "startup-script", "value": "export DB_PASS=SECRETO-DE-PRUEBA"},
                                 {"key": "ssh-keys", "value": "ana:ssh-rsa AAAA ana\nluis:ssh-ed25519 BBBB luis"},
                                 {"key": "serial-port-enable", "value": "true"}]},
          "shieldedInstanceConfig": {"enableSecureBoot": False}},
         {"name": "vm-batch", "zone": "zones/us-central1-b", "labels": {"goog-dataproc-cluster-name": "etl"},
          "networkInterfaces": [{"network": "global/networks/default"}],
          "serviceAccounts": [{"email": APP, "scopes": ["https://www.googleapis.com/auth/devstorage.full_control"]}],
          "metadata": {}}])
if "project-info describe" in s:
    out({"name": P, "commonInstanceMetadata": {"items": [{"key": "ssh-keys", "value": "root:ssh-rsa CCCC root"},
                                                         {"key": "token-app", "value": "SECRETO-DE-PRUEBA"}]}})
if "buckets list" in s:
    out([{"name": "demo-publico", "public_access_prevention": "inherited", "uniform_bucket_level_access": False},
         {"name": "demo-privado", "public_access_prevention": "enforced", "uniform_bucket_level_access": True}])
if "buckets get-iam-policy" in s:
    if "demo-publico" in s:
        out({"bindings": [{"role": "roles/storage.objectViewer", "members": ["allUsers"]}]})
    out({"bindings": []})
if "sql instances list" in s:
    out([{"name": "db1", "databaseVersion": "POSTGRES_15",
          "settings": {"ipConfiguration": {"ipv4Enabled": True, "authorizedNetworks": [{"value": "0.0.0.0/0"}]},
                       "backupConfiguration": {"enabled": False}}}])
if "logging read" in s:
    out([{"timestamp": "2026-12-20T03:10:00Z", "protoPayload": {
            "methodName": "SetIamPolicy", "authenticationInfo": {
                "principalEmail": DSA, "serviceAccountDelegationInfo": [
                    {"firstPartyPrincipal": {"principalEmail": "service-%s@compute-system.iam.gserviceaccount.com" % N}}]},
            "requestMetadata": {"callerIp": "198.51.100.7"}}},
         {"timestamp": "2026-12-21T10:00:00Z", "protoPayload": {
            "methodName": "google.iam.admin.v1.CreateServiceAccountKey", "authenticationInfo": {"principalEmail": "ops@demo.com"},
            "requestMetadata": {"callerIp": "192.0.2.5"}}}])
if "scc findings list" in s:
    fail("ERROR: (gcloud.scc.findings.list) PERMISSION_DENIED: The caller does not have permission")
if "recommender recommendations list" in s:
    fail("ERROR: (gcloud.recommender.recommendations.list) Recommender API has not been used in project %s before or it is disabled. SERVICE_DISABLED" % N)
if "billing projects describe" in s:
    out({"billingAccountName": "billingAccounts/000000-AAAAAA-BBBBBB", "billingEnabled": True})
if "budgets list" in s:
    out([{"displayName": "otro", "budgetFilter": {"projects": ["projects/999"]}}])
fail("gcloud_simulado: comando no simulado: " + s, 2)
