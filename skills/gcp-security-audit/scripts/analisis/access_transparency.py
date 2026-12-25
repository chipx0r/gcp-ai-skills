#!/usr/bin/env python3
"""Imprime, una por renglón, las entradas de Access Transparency (accesos de personal de Google) de archivos JSON.

Uso: access_transparency.py <archivo.json> [...]
Por entrada: hora, producto, motivo(s) con su detalle, ubicación de quien accedió, recursos y métodos.
"""
import json
import sys


def main():
    for ruta in sys.argv[1:]:
        with open(ruta, encoding="utf-8") as f:
            texto = f.read().strip()
        entradas = json.loads(texto) if texto else []
        print("## %s: %d entradas" % (ruta.rsplit("/", 1)[-1], len(entradas)))
        for e in sorted(entradas, key=lambda x: x.get("timestamp", "")):
            j = e.get("jsonPayload", {})
            motivos = "; ".join("%s (%s)" % (r.get("type", ""), r.get("detail", "")) for r in j.get("reason", []))
            ubic = j.get("location", {})
            accesos = "; ".join("%s -> %s" % (a.get("methodName", ""), a.get("resourceName", "")) for a in j.get("accesses", []))
            print(" | ".join([
                e.get("timestamp", "")[:19],
                ",".join(j.get("product", [])) if isinstance(j.get("product"), list) else str(j.get("product", "")),
                motivos or "-",
                "oficina=%s ubicación=%s" % (ubic.get("principalOfficeCountry", "-"), ubic.get("principalPhysicalLocationCountry", "-")),
                accesos[:400] or "-",
            ]))


if __name__ == "__main__":
    main()
