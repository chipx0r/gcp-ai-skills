#!/usr/bin/env python3
"""Línea de tiempo de Admin Activity de un proyecto, a partir de la bitácora ya descargada.

Uso: linea_tiempo_activity.py <log_activity.json> [--todo]
Sin --todo omite los jobs de BigQuery (InsertJob) y las consultas de operaciones (GetOperation).
Salida: una línea por evento, separada por ' | ': hora UTC, principal, método, IP, agente, detalle.
"""
import json
import sys


def corto(s, n):
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def deltas(p):
    out = []
    for origen in (p.get("serviceData") or {}, p.get("metadata") or {}):
        pd = origen.get("policyDelta") or {}
        for d in pd.get("bindingDeltas") or []:
            out.append("%s %s -> %s" % (d.get("action"), d.get("role"), d.get("member")))
        for d in pd.get("auditConfigDeltas") or []:
            out.append("%s auditoría %s %s%s" % (d.get("action"), d.get("service"), d.get("logType"),
                                                  " exento=" + d["exemptedMember"] if d.get("exemptedMember") else ""))
    return out


def detalle(p):
    m = p.get("methodName", "")
    req, resp = p.get("request") or {}, p.get("response") or {}
    if "SetIam" in m or "SetIAM" in m:
        d = deltas(p)
        return "; ".join(d) if d else "sin delta registrado; recurso=" + str(p.get("resourceName"))
    if "BatchEnableServices" in m:
        return ",".join(req.get("serviceIds") or []) or "(operación)"
    if "CreateServiceAccountKey" in m:
        return "cuenta=%s llave=%s tipo=%s válida_desde=%s" % (
            str(p.get("resourceName")).rsplit("/", 1)[-1], str(resp.get("name", "")).rsplit("/", 1)[-1],
            resp.get("key_type"), (resp.get("valid_after_time") or {}).get("seconds"))
    if "ServiceAccount" in m:
        return "cuenta=%s %s" % (str(p.get("resourceName")).rsplit("/", 1)[-1], resp.get("email") or req.get("account_id") or "")
    if "ApiKeys" in m:
        key = req.get("key") or {}
        r = resp.get("restrictions") or key.get("restrictions")
        return "nombre=%s uid=%s restricciones=%s" % (resp.get("displayName") or key.get("displayName"), resp.get("uid"),
                                                      json.dumps(r, ensure_ascii=False) if r else "(no registradas en esta entrada)")
    if "ImportProducerOverrides" in m:
        return corto(json.dumps(req, ensure_ascii=False), 700)
    if "AssignResourceToBillingAccount" in m:
        return str(p.get("resourceName")) + " -> " + str(req.get("billingAccountName") or (req.get("billingInfo") or {}).get("billingAccountName") or "")
    return str(p.get("resourceName") or "")


def main():
    ruta, todo = sys.argv[1], "--todo" in sys.argv
    with open(ruta, encoding="utf-8") as f:
        entradas = json.load(f)
    entradas.sort(key=lambda e: e["timestamp"])
    print("# %s: %d entradas, de %s a %s" % (ruta.rsplit("/", 1)[-1], len(entradas), entradas[0]["timestamp"], entradas[-1]["timestamp"]))
    for e in entradas:
        p = e.get("protoPayload") or {}
        m = p.get("methodName", "")
        if not todo and ("JobService.InsertJob" in m or "GetOperation" in m):
            continue
        rm = p.get("requestMetadata") or {}
        print(" | ".join([
            e["timestamp"][:19] + "Z",
            (p.get("authenticationInfo") or {}).get("principalEmail") or "(sin principal)",
            m.rsplit(".", 1)[-1] if m.startswith("google.") else m,
            rm.get("callerIp") or "",
            corto(rm.get("callerSuppliedUserAgent"), 60),
            detalle(p),
        ]))


if __name__ == "__main__":
    main()
