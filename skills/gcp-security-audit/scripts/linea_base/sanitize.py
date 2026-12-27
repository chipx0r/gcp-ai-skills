#!/usr/bin/env python3
"""Quita valores sensibles de la salida de gcloud antes de guardarla (lo usa collect.sh).

Uso: sanitize.py <archivo.json>  -> imprime el JSON saneado

Entrada: `gcloud compute instances list --format=json` (lista) o
`gcloud compute project-info describe --format=json` (objeto).
En cada bloque de metadatos conserva las llaves; el valor solo se conserva para banderas de
seguridad conocidas. De ssh-keys deja el número de llaves y los nombres de usuario. Los scripts de
arranque y cualquier otro valor se reemplazan por su longitud: pueden traer secretos.
"""
import json
import sys

BANDERAS = {"enable-oslogin", "enable-oslogin-2fa", "block-project-ssh-keys", "serial-port-enable",
            "enable-guest-attributes", "serial-port-logging-enable"}


def items(meta):
    out = []
    for it in (meta or {}).get("items") or []:
        k, v = it.get("key"), it.get("value") or ""
        if k in BANDERAS:
            out.append({"key": k, "value": v})
        elif k in ("ssh-keys", "sshKeys"):
            lineas = [x for x in v.splitlines() if x.strip()]
            out.append({"key": k, "ssh_keys": len(lineas),
                        "ssh_users": sorted({x.split(":", 1)[0] for x in lineas if ":" in x})})
        else:
            out.append({"key": k, "value_omitted_chars": len(v)})
    return {"items": out}


d = json.load(open(sys.argv[1], encoding="utf-8"))
if isinstance(d, dict):
    d["commonInstanceMetadata"] = items(d.get("commonInstanceMetadata"))
else:
    for inst in d:
        inst["metadata"] = items(inst.get("metadata"))
json.dump(d, sys.stdout, indent=1)
