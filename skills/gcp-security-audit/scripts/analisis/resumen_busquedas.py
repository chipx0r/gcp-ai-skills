#!/usr/bin/env python3
"""Resume los CSV de búsqueda en bitácoras (columnas: hora, bitácora, principal, IP, agente, servicio, método).

Uso: resumen_busquedas.py <carpeta evidencia> <patrón de nombre, p. ej. _ips_> [--detalle]
Por archivo imprime, para cada combinación IP / principal / agente: número de entradas, primera y última hora,
y los servicios. Con --detalle imprime además cada entrada (para archivos chicos).
"""
import csv
import glob
import os
import sys
from collections import defaultdict


def main():
    carpeta, patron = sys.argv[1], sys.argv[2]
    detalle = "--detalle" in sys.argv
    csv.field_size_limit(10 ** 9)
    for ruta in sorted(glob.glob(os.path.join(carpeta, "*%s*.csv" % patron))):
        grupos = defaultdict(lambda: {"n": 0, "pri": None, "ult": None, "serv": defaultdict(int), "bit": defaultdict(int)})
        filas = []
        with open(ruta, encoding="utf-8", newline="") as f:
            for fila in csv.reader(f):
                if len(fila) < 7:
                    continue
                hora, bitacora, principal, ip, agente, servicio, metodo = fila[:7]
                g = grupos[(ip, principal, agente[:50])]
                g["n"] += 1
                g["pri"] = hora if g["pri"] is None or hora < g["pri"] else g["pri"]
                g["ult"] = hora if g["ult"] is None or hora > g["ult"] else g["ult"]
                g["serv"][servicio.split(".")[0]] += 1
                g["bit"][bitacora.split("%2F")[-1]] += 1
                filas.append(fila[:7])
        nombre = os.path.basename(ruta)
        if not grupos:
            print("## %s: sin coincidencias" % nombre)
            continue
        print("## %s: %d entradas" % (nombre, sum(g["n"] for g in grupos.values())))
        for (ip, principal, agente), g in sorted(grupos.items(), key=lambda kv: kv[1]["pri"]):
            print("  %6d | %s | %s | %s | %s -> %s | %s | %s" % (
                g["n"], ip, principal, agente, g["pri"][:19], g["ult"][:19],
                ",".join("%s=%d" % kv for kv in sorted(g["serv"].items())),
                ",".join("%s=%d" % kv for kv in sorted(g["bit"].items()))))
        if detalle:
            for fila in sorted(filas):
                print("    " + " | ".join([fila[0][:19], fila[1].split("%2F")[-1], fila[2], fila[3], fila[4][:40], fila[6].rsplit(".", 1)[-1]]))


if __name__ == "__main__":
    main()
