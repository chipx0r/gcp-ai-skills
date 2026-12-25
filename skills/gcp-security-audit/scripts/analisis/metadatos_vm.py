#!/usr/bin/env python3
"""Resume metadatos de proyecto o de instancias de Compute Engine sin imprimir valores sensibles.

Uso: metadatos_vm.py <archivo.json>   (o por stdin si no se da archivo)

El JSON es la salida de `gcloud compute project-info describe --format=json` (un objeto) o de
`gcloud compute instances list --format=json` (una lista). Solo imprime nombres de llaves de
metadatos; valores unicamente de banderas de seguridad conocidas. De ssh-keys imprime solo los
nombres de usuario. Los scripts de arranque y demas valores nunca se muestran: pueden traer secretos.
"""
import json
import sys

BANDERAS = ("enable-oslogin", "enable-oslogin-2fa", "block-project-ssh-keys", "serial-port-enable", "enable-guest-attributes")


def resumen(items, sangria="    "):
    if not items:
        print(sangria + "(sin metadatos)")
    for it in items or []:
        k, v = it.get("key"), it.get("value") or ""
        if k in BANDERAS:
            print("%s%s = %s" % (sangria, k, v))
        elif k in ("ssh-keys", "sshKeys"):
            lineas = [x for x in v.splitlines() if x.strip()]
            usuarios = sorted({x.split(":", 1)[0] for x in lineas if ":" in x})
            print("%s%s: %d llaves publicas, usuarios: %s" % (sangria, k, len(lineas), ", ".join(usuarios)))
        else:
            print("%s%s (valor no mostrado, %d caracteres)" % (sangria, k, len(v)))


texto = open(sys.argv[1], encoding="utf-8").read() if len(sys.argv) > 1 else sys.stdin.read()
if not texto.strip():
    sys.exit("metadatos_vm.py: entrada vacia (el comando de gcloud fallo o no hay permiso); es un hueco de cobertura")
d = json.loads(texto)
if isinstance(d, dict):
    print("Metadatos de proyecto %s (defaultServiceAccount=%s)" % (d.get("name"), d.get("defaultServiceAccount")))
    resumen((d.get("commonInstanceMetadata") or {}).get("items"))
else:
    if not d:
        print("ninguna instancia")
    for i in d:
        print("Instancia %s  creada=%s  ultimo arranque=%s" % (i.get("name"), i.get("creationTimestamp"), i.get("lastStartTimestamp")))
        s = i.get("shieldedInstanceConfig") or {}
        print("    shielded: secureBoot=%s vtpm=%s integrity=%s" % (s.get("enableSecureBoot"), s.get("enableVtpm"), s.get("enableIntegrityMonitoring")))
        for sa in i.get("serviceAccounts") or []:
            print("    SA=%s scopes=%s" % (sa.get("email"), ",".join(x.rsplit("/", 1)[-1] for x in sa.get("scopes") or [])))
        resumen((i.get("metadata") or {}).get("items"))
