#!/usr/bin/env python3
"""Resume un archivo de series de Monitoring descargado con series_monitoring.py.

Uso: resumen_series.py <series.json> [filtro etiqueta=valor ...] [--por etiqueta,etiqueta] [--hora|--minuto|--dia]
Imprime: número de series, suma total, primer y último punto con valor, los valores distintos de cada etiqueta
con su suma, y (con --por) una tabla de sumas por ventana de tiempo y combinación de etiquetas.
"""
import json
import sys
from collections import Counter, defaultdict


def valor(p):
    v = p.get("value", {})
    for k in ("int64Value", "doubleValue"):
        if k in v:
            return float(v[k])
    return 0.0


def main():
    args = sys.argv[1:]
    ruta = args.pop(0)
    por, corte, filtros = [], None, {}
    while args:
        a = args.pop(0)
        if a == "--por":
            por = args.pop(0).split(",")
        elif a in ("--hora", "--minuto", "--dia"):
            corte = {"--hora": 13, "--minuto": 16, "--dia": 10}[a]
        else:
            k, _, v = a.partition("=")
            filtros[k] = v
    with open(ruta, encoding="utf-8") as f:
        doc = json.load(f)
    series = []
    for s in doc["series"]:
        etiquetas = dict(s.get("resource", {}).get("labels", {}))
        etiquetas.update(s.get("metric", {}).get("labels", {}))
        if all(etiquetas.get(k, "") == v for k, v in filtros.items()):
            series.append((etiquetas, s.get("points", [])))

    total, primero, ultimo = 0.0, None, None
    por_etiqueta = defaultdict(Counter)
    tabla = defaultdict(Counter)
    for etiquetas, puntos in series:
        suma = 0.0
        for p in puntos:
            v = valor(p)
            if not v:
                continue
            t = p["interval"].get("startTime") or p["interval"]["endTime"]
            suma += v
            primero = t if primero is None or t < primero else primero
            ultimo = t if ultimo is None or t > ultimo else ultimo
            if por and corte:
                tabla[t[:corte]][" / ".join(etiquetas.get(k, "") or "(vacío)" for k in por)] += v
        total += suma
        for k, v in etiquetas.items():
            por_etiqueta[k][v or "(vacío)"] += suma

    print("# %s" % ruta.rsplit("/", 1)[-1])
    print("filtro de la consulta: %s | intervalo: %s a %s | alineación: %s s" % (doc["filtro"], doc["inicio"], doc["fin"], doc["alineacion_s"]))
    if filtros:
        print("filtro local: %s" % filtros)
    print("series: %d | suma total: %.0f | primer punto con valor: %s | último: %s" % (len(series), total, primero, ultimo))
    print("\n## Suma por etiqueta")
    for k in sorted(por_etiqueta):
        valores = por_etiqueta[k].most_common()
        print("- %s (%d valores): %s%s" % (k, len(valores), "; ".join("%s=%.0f" % (a, b) for a, b in valores[:25]),
                                             " …" if len(valores) > 25 else ""))
    if por and corte:
        columnas = sorted({c for fila in tabla.values() for c in fila})
        print("\n## Suma por %s y %s" % ({13: "hora", 16: "minuto", 10: "día"}[corte], ", ".join(por)))
        print("tiempo (UTC)\t" + "\t".join(columnas))
        for t in sorted(tabla):
            print(t + "\t" + "\t".join("%.0f" % tabla[t][c] for c in columnas))


if __name__ == "__main__":
    main()
