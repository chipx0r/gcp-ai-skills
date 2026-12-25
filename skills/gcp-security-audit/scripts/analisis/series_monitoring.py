#!/usr/bin/env python3
"""Descarga series de tiempo de Cloud Monitoring (solo lectura, método timeSeries.list) y las imprime en JSON.

Uso: series_monitoring.py <proyecto> <inicio RFC3339> <fin RFC3339> <filtro> [segundos_de_alineación] [alineador]
Con alineación agrega los puntos por ventana con el alineador indicado (por omisión ALIGN_SUM, para conteos; usa
ALIGN_MEAN en medidores como el uso de CPU). Si la API rechaza el alineador para esa métrica, se reporta el error.
Sin alineación entrega los puntos crudos con todas sus etiquetas.
El token de acceso se pide a gcloud dentro del proceso y nunca se imprime.
Por omisión usa la cuota compartida del cliente de gcloud y reintenta si responde 429. Si la variable de entorno
MON_QUOTA_PROJECT trae un proyecto, la consulta se carga a la cuota de ese proyecto (encabezado x-goog-user-project),
lo que exige el permiso serviceusage.services.use sobre él.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def main():
    proyecto, inicio, fin, filtro = sys.argv[1:5]
    alinear = sys.argv[5] if len(sys.argv) > 5 else None
    alineador = sys.argv[6] if len(sys.argv) > 6 else "ALIGN_SUM"
    token = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True, check=True).stdout.strip()
    base = "https://monitoring.googleapis.com/v3/projects/%s/timeSeries" % proyecto
    params = {"filter": filtro, "interval.startTime": inicio, "interval.endTime": fin, "pageSize": "100000"}
    if alinear:
        params.update({"aggregation.alignmentPeriod": alinear + "s", "aggregation.perSeriesAligner": alineador})
    cabeceras = {"Authorization": "Bearer " + token}
    if os.environ.get("MON_QUOTA_PROJECT"):
        cabeceras["x-goog-user-project"] = os.environ["MON_QUOTA_PROJECT"]
    series, pagina, intentos = [], None, 0
    while True:
        q = dict(params)
        if pagina:
            q["pageToken"] = pagina
        req = urllib.request.Request(base + "?" + urllib.parse.urlencode(q), headers=cabeceras)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                cuerpo = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and intentos < 8:
                intentos += 1
                time.sleep(20)
                continue
            sys.stderr.write("HTTP %s: %s\n" % (e.code, e.read().decode("utf-8", "replace")[:2000]))
            sys.exit(1)
        series += cuerpo.get("timeSeries", [])
        pagina = cuerpo.get("nextPageToken")
        if not pagina:
            break
    json.dump({"proyecto": proyecto, "filtro": filtro, "inicio": inicio, "fin": fin, "alineacion_s": alinear, "series": series},
              sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
