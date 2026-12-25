#!/usr/bin/env python3
"""Imprime, una por renglón, las entradas de bitácora de auditoría de uno o más archivos JSON (salida de gcloud logging read).

Uso: detalle_entradas.py <archivo.json> [...] [--max N]
Por entrada: hora, bitácora, principal, llave de cuenta de servicio usada (si viene), IP, agente, método, recurso,
código/mensaje de estado y un extracto de la petición (consulta SQL, permisos, etc.) recortado a N caracteres (300).
"""
import json
import sys


def main():
    args = sys.argv[1:]
    maximo = 300
    if "--max" in args:
        i = args.index("--max")
        maximo = int(args[i + 1])
        del args[i:i + 2]
    for ruta in args:
        with open(ruta, encoding="utf-8") as f:
            texto = f.read().strip()
        entradas = json.loads(texto) if texto else []
        print("## %s: %d entradas" % (ruta.rsplit("/", 1)[-1], len(entradas)))
        for e in sorted(entradas, key=lambda x: x.get("timestamp", "")):
            p = e.get("protoPayload", {})
            a = p.get("authenticationInfo", {})
            m = p.get("requestMetadata", {})
            estado = p.get("status", {})
            llave = a.get("serviceAccountKeyName", "").rsplit("/", 1)[-1]
            deleg = ";".join(d.get("firstPartyPrincipal", {}).get("principalEmail", "") or
                             d.get("thirdPartyPrincipal", {}).get("thirdPartyClaims", {}).get("sub", "?")
                             for d in a.get("serviceAccountDelegationInfo", []))
            extracto = json.dumps(p.get("request") or p.get("serviceData") or p.get("metadata") or {}, ensure_ascii=False)
            print(" | ".join([
                e.get("timestamp", "")[:23],
                e.get("logName", "").rsplit("%2F", 1)[-1],
                a.get("principalEmail", "(sin principal)"),
                "llave=" + (llave or "-"),
                "deleg=" + (deleg or "-"),
                m.get("callerIp", "-"),
                (m.get("callerSuppliedUserAgent", "-") or "-")[:60],
                p.get("methodName", "-"),
                p.get("resourceName", "-")[:120],
                "estado=%s %s" % (estado.get("code", 0), (estado.get("message", "") or "")[:120]),
                extracto[:maximo],
            ]))


if __name__ == "__main__":
    main()
