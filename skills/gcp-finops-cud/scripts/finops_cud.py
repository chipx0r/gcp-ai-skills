#!/usr/bin/env python3
"""FinOps de CUD en GCP: arma las consultas desde plantillas y procesa los CSV en local.

No toca BigQuery: solo lee y escribe archivos. Solo usa la biblioteca estándar.

Subcomandos:
  render           plantilla .sql + configuración + periodo -> .sql listo para bq (solo SELECT)
  oleada-resumen   CSV de 50_oleada_siempre_prendidos -> resumen por cliente (cartera/campaña) y por tipo
  familia-grupos   CSV de 51_familia_por_region + resumen de la oleada -> archivos de cartera y de campaña
  propuesta        lista de candidatos + uso por hora -> propuesta de compromiso por cliente
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sys
from collections import defaultdict


# ---------- utilerías ----------
def leer_csv(ruta):
    with open(ruta, newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def fmt(v):
    if isinstance(v, float):
        if v == 0:
            return '0'
        return str(int(v)) if v.is_integer() else repr(round(v, 4))
    return '' if v is None else str(v)


def escribir_csv(ruta, filas, campos):
    with open(ruta, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)
        w.writerow(campos)
        for fila in filas:
            w.writerow([fmt(fila.get(c)) for c in campos])
    print(f'{os.path.basename(ruta)}: {len(filas)} filas')


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def r2(x):
    return round(x + 0.0, 2)


# ---------- render ----------
def mes_siguiente(d, n=1):
    total = d.year * 12 + (d.month - 1) + n
    return dt.date(total // 12, total % 12 + 1, 1)


def tokens_periodo(args):
    t = {}
    if args.mes:
        y, m = map(int, args.mes.split('-'))
        fin = mes_siguiente(dt.date(y, m, 1))
        ini = mes_siguiente(fin, -args.meses)
    elif args.desde:
        ini = dt.date.fromisoformat(args.desde)
        fin = dt.date.fromisoformat(args.hasta) if args.hasta else dt.date.today() + dt.timedelta(days=1)
    else:
        ini = fin = None
    if ini:
        if fin <= ini:
            sys.exit('El periodo está vacío: revisar --mes/--meses o --desde/--hasta.')
        t.update(USO_INI=ini.isoformat(), USO_FIN=fin.isoformat(),
                 EXPORT_FIN=(fin + dt.timedelta(days=7)).isoformat(),
                 DIAS=str((fin - ini).days), HORAS=str((fin - ini).days * 24))
    if args.fin_12m:
        y, m = map(int, args.fin_12m.split('-'))
        ultimo = dt.date(y, m, 1)
        meses = [mes_siguiente(ultimo, -k) for k in range(11, -1, -1)]
        ym = [f'{d.year}{d.month:02d}' for d in meses]
        t.update(INV_INI=ym[0], INV_FIN=ym[11])
        for q in range(4):
            t[f'Q{q + 1}_INI'] = ym[q * 3]
            t[f'Q{q + 1}_FIN'] = ym[q * 3 + 2]
    if args.fecha_precios:
        t['FECHA_PRECIOS'] = dt.date.fromisoformat(args.fecha_precios).isoformat()
    return t


PROHIBIDAS = r'\b(INSERT|UPDATE|DELETE|MERGE|CREATE|DROP|ALTER|TRUNCATE|EXPORT|GRANT|REVOKE|CALL|LOAD|DECLARE|EXECUTE)\b'


def sin_comentarios_ni_textos(sql):
    sql = re.sub(r'--[^\n]*', ' ', sql)
    sql = re.sub(r"'(?:[^'\\]|\\.)*'", "''", sql)
    return sql


def cmd_render(args):
    with open(args.config, encoding='utf-8-sig') as f:
        cfg = json.load(f)
    base = os.path.dirname(os.path.abspath(args.config))
    valores = dict(cfg.get('valores', {}))
    for nombre, archivo in cfg.get('archivos', {}).items():
        ruta = archivo if os.path.isabs(archivo) else os.path.join(base, archivo)
        with open(ruta, encoding='utf-8-sig') as f:
            texto = re.sub(r'--[^\n]*', '', f.read()).strip().rstrip(';')
        valores[nombre] = texto
    valores.update(tokens_periodo(args))
    for par in args.set or []:
        k, _, v = par.partition('=')
        valores[k.strip()] = v
    if args.valores_json:
        with open(args.valores_json, encoding='utf-8-sig') as f:
            valores.update(json.load(f))
    for k, v in valores.items():
        if k != 'CUENTAS_SQL' and "'" in str(v):
            sys.exit(f'El valor de {k} no puede llevar comilla simple.')
    with open(args.plantilla, encoding='utf-8-sig') as f:
        sql = f.read()
    for _ in range(3):  # CUENTAS_SQL puede traer tokens adentro
        sql = re.sub(r'\{\{([A-Z0-9_]+)\}\}', lambda m: str(valores.get(m.group(1), m.group(0))), sql)
    faltan = sorted(set(re.findall(r'\{\{([A-Z0-9_]+)\}\}', sql)))
    if faltan:
        sys.exit('Faltan valores para: ' + ', '.join(faltan))
    limpio = sin_comentarios_ni_textos(sql)
    if ';' in limpio.strip().rstrip(';'):
        sys.exit('La consulta trae más de una sentencia: no se permite.')
    if not re.match(r'\s*(WITH|SELECT)\b', limpio, re.I):
        sys.exit('La consulta no empieza con WITH o SELECT: no se permite.')
    mala = re.search(PROHIBIDAS, limpio, re.I)
    if mala:
        sys.exit(f'La consulta trae la palabra {mala.group(1).upper()}: solo se permite lectura.')
    with open(args.out, 'w', encoding='utf-8', newline='\n') as f:
        f.write(sql)
    usados = {k: valores[k] for k in sorted(valores) if k != 'CUENTAS_SQL' and ('{{' + k + '}}') in open(args.plantilla, encoding='utf-8-sig').read()}
    print('valores: ' + ', '.join(f'{k}={v}' for k, v in usados.items()))


# ---------- oleada: resumen por cliente y por tipo ----------
def grupo_de(sin_cubrir, a):
    if sin_cubrir >= a.corte_cartera:
        return 'cartera'
    if sin_cubrir >= a.corte_media:
        return 'campaña media'
    if sin_cubrir >= a.corte_chica:
        return 'campaña chica'
    return 'mínimos'


def cmd_oleada_resumen(args):
    filas = [f for f in leer_csv(args.oleada) if f['siempre_prendido'] == 'si']
    cli = defaultdict(lambda: defaultdict(float))
    tip = defaultdict(lambda: defaultdict(float))
    for f in filas:
        c, t = f['cliente'], f['tipo']
        lista, cub = num(f['lista_usd']), num(f['ya_cubierto_usd'])
        for d in (cli[c], tip[(c, t)]):
            d['recursos'] += 1
            d['lista_usd'] += lista
            d['ya_cubierto_usd'] += cub
            d['pagado_usd'] += num(f['pagado_usd'])
            d['ahorro_1a_usd'] += num(f['ahorro_1a_usd'])
            d['ahorro_3a_usd'] += num(f['ahorro_3a_usd'])
        cli[c]['n_' + t] += 1
        if t == 'Cloud SQL':
            cli[c]['ahorro_1a_cloud_sql_usd'] += num(f['ahorro_1a_usd'])
    resumen, grupos = [], {}
    for c, d in cli.items():
        sin = r2(d['lista_usd'] - d['ya_cubierto_usd'])
        grupos[c] = grupo_de(sin, args)
        resumen.append({
            'cliente': c, 'grupo': grupos[c],
            'vm_siempre_prendidas': int(d['n_VM']), 'cloud_sql': int(d['n_Cloud SQL']), 'equipos_de_red': int(d['n_equipo de red']),
            'lista_usd': r2(d['lista_usd']), 'ya_cubierto_usd': r2(d['ya_cubierto_usd']), 'sin_cubrir_usd': sin,
            'pagado_usd': r2(d['pagado_usd']), 'ahorro_1a_usd': r2(d['ahorro_1a_usd']), 'ahorro_3a_usd': r2(d['ahorro_3a_usd']),
            'ahorro_1a_cloud_sql_usd': r2(d['ahorro_1a_cloud_sql_usd'])})
    resumen.sort(key=lambda x: (-x['sin_cubrir_usd'], x['cliente']))
    escribir_csv(os.path.join(args.out_dir, 'oleada_resumen_por_cliente.csv'), resumen,
                 ['cliente', 'grupo', 'vm_siempre_prendidas', 'cloud_sql', 'equipos_de_red', 'lista_usd', 'ya_cubierto_usd',
                  'sin_cubrir_usd', 'pagado_usd', 'ahorro_1a_usd', 'ahorro_3a_usd', 'ahorro_1a_cloud_sql_usd'])

    campos_tipo = ['recursos', 'lista_usd', 'ya_cubierto_usd', 'sin_cubrir_usd', 'pagado_usd', 'ahorro_1a_usd', 'ahorro_3a_usd']
    por_tipo = []
    for (c, t), d in tip.items():
        por_tipo.append({'cliente': c, 'grupo': grupos[c], 'tipo': t, 'recursos': int(d['recursos']),
                         'lista_usd': r2(d['lista_usd']), 'ya_cubierto_usd': r2(d['ya_cubierto_usd']),
                         'sin_cubrir_usd': r2(d['lista_usd'] - d['ya_cubierto_usd']), 'pagado_usd': r2(d['pagado_usd']),
                         'ahorro_1a_usd': r2(d['ahorro_1a_usd']), 'ahorro_3a_usd': r2(d['ahorro_3a_usd'])})
    por_tipo.sort(key=lambda x: (x['cliente'].lower(), x['tipo']))
    escribir_csv(os.path.join(args.out_dir, 'oleada_por_cliente_y_tipo.csv'), por_tipo, ['cliente', 'grupo', 'tipo'] + campos_tipo)

    tot = defaultdict(lambda: defaultdict(float))
    clientes = defaultdict(set)
    for x in por_tipo:
        for llave in ((x['grupo'], x['tipo']), ('todos', x['tipo'])):
            clientes[llave].add(x['cliente'])
            for k in campos_tipo:
                tot[llave][k] += x[k]
    orden = {'cartera': 0, 'campaña media': 1, 'campaña chica': 2, 'mínimos': 3, 'todos': 4}
    totales = [dict({'grupo': g, 'tipo': t, 'clientes': len(clientes[(g, t)])},
                    **{k: (int(v) if k == 'recursos' else r2(v)) for k, v in d.items()})
               for (g, t), d in sorted(tot.items(), key=lambda kv: (orden[kv[0][0]], kv[0][1]))]
    escribir_csv(os.path.join(args.out_dir, 'oleada_totales_por_tipo.csv'), totales, ['grupo', 'tipo', 'clientes'] + campos_tipo)
    cuenta = defaultdict(int)
    for g in grupos.values():
        cuenta[g] += 1
    print('grupos: ' + ', '.join(f'{g}={cuenta[g]}' for g in sorted(cuenta, key=orden.get)))
    for x in totales:
        if x['grupo'] == 'todos':
            print(f"  {x['tipo']}: {x['recursos']} recursos en {x['clientes']} clientes, sin cubrir {x['sin_cubrir_usd']:,.0f} USD, "
                  f"ahorro 1a {x['ahorro_1a_usd']:,.0f}, 3a {x['ahorro_3a_usd']:,.0f}")


# ---------- familia x región: separar cartera y campaña ----------
def cmd_familia_grupos(args):
    grupos = {f['cliente']: f['grupo'] for f in leer_csv(args.resumen)}
    filas = leer_csv(args.familia)
    campos = ['grupo'] + list(filas[0].keys()) if filas else ['grupo']
    cartera, campana, fuera = [], [], set()
    for f in filas:
        g = grupos.get(f['cliente'])
        if g is None:
            fuera.add(f['cliente'])
            continue
        f = dict(f, grupo=g)
        (cartera if g == 'cartera' else campana).append(f)
    escribir_csv(os.path.join(args.out_dir, 'familia_por_region_cartera.csv'), cartera, campos)
    escribir_csv(os.path.join(args.out_dir, 'familia_por_region_campana.csv'), campana, campos)
    print(f'clientes sin recursos siempre prendidos (no entran a ningún grupo): {len(fuera)}')
    for nombre, lote in (('cartera', cartera), ('campaña', campana)):
        v = defaultdict(float)
        for f in lote:
            v[f['veredicto']] += num(f['lista_usd'])
        print(f'  {nombre}: ' + '; '.join(f'{k} = {val:,.0f} USD' for k, val in sorted(v.items())))


# ---------- propuesta de compromiso ----------
def col(fila, *nombres):
    for n in nombres:
        if n in fila:
            return fila[n]
    sys.exit('Falta la columna ' + ' o '.join(nombres))


def cmd_propuesta(args):
    anual = 365 / args.dias
    lista = leer_csv(args.lista)
    ya = {f['cliente']: f['nota'] for f in leer_csv(args.ya_con_cud)} if args.ya_con_cud else {}
    familias = re.compile(r'^(' + args.familias_recurso + r') ')
    det = []
    for x in leer_csv(args.detalle):
        prom, mn = num(x['uso_promedio_periodo']), num(x['uso_min_hora'])
        cob = min(1.0, mn / prom) if prom > 0 else 0.0
        if cob <= 0:
            continue
        base = num(col(x, 'lista_usd_periodo', 'lista_usd_3m')) * anual * cob
        sud = -num(col(x, 'sud_actual_usd_periodo', 'sud_actual_usd_3m')) * anual * cob
        f1 = num(col(x, 'ahorro_max_flex_1a_usd_periodo', 'ahorro_max_flex_1a_usd_3m')) * anual * cob
        f3 = num(col(x, 'ahorro_max_flex_3a_usd_periodo', 'ahorro_max_flex_3a_usd_3m')) * anual * cob
        por_recurso = x['servicio'] == 'Compute Engine' and bool(familias.match(x['tipo_sku']))
        if por_recurso:
            custom = 'Custom' in x['tipo_sku']
            rc1 = base * (args.desc_custom_1a if custom else args.desc_recurso_1a)
            rc3 = base * (args.desc_custom_3a if custom else args.desc_recurso_3a)
        else:
            rc1, rc3 = f1, f3
        det.append({
            'cliente': x['cliente'], 'servicio': x['servicio'], 'tipo_sku': x['tipo_sku'], 'region': x['region'], 'unidad': x['unidad'],
            'cantidad_a_comprometer': float(math.floor(mn)), 'uso_promedio': prom, 'uso_maximo': num(x['uso_max_hora']),
            'cobertura_pct': float(round(100 * cob)), 'base_anual_lista_usd': float(round(base)),
            'sud_que_se_pierde_anual_usd': float(round(sud)), 'admite_cud_por_recurso': 'si' if por_recurso else 'no',
            'ahorro_neto_flexible_1a_usd': float(round(f1 - sud)), 'ahorro_neto_flexible_3a_usd': float(round(f3 - sud)),
            'ahorro_neto_recurso_1a_usd': float(round(rc1 - sud)), 'ahorro_neto_recurso_3a_usd': float(round(rc3 - sud))})
    det.sort(key=lambda d: (d['cliente'].lower(), -d['base_anual_lista_usd']))
    escribir_csv(os.path.join(args.out_dir, 'propuesta_cud_detalle.csv'), det, list(det[0].keys()) if det else [])

    por = defaultdict(list)
    for d in det:
        por[d['cliente']].append(d)
    sumar = lambda g, k: float(round(sum(d[k] for d in g)))
    clientes = []
    for c, g in por.items():
        v = next((l for l in lista if l['cliente'] == c), {})
        core = [d for d in g if d['servicio'] == 'Compute Engine' and d['unidad'] == 'h']
        ram = [d for d in g if d['servicio'] == 'Compute Engine' and d['unidad'] != 'h']
        top = defaultdict(float)
        for d in core:
            top[re.sub(r' Instance Core| Core', '', d['tipo_sku']) + ' @ ' + d['region']] += d['cantidad_a_comprometer']
        top3 = sorted(top.items(), key=lambda kv: -kv[1])[:3]
        vmax, vmin = sum(d['uso_maximo'] for d in core), sum(d['cantidad_a_comprometer'] for d in core)
        notas = []
        if c in ya:
            notas.append('AHORRO NO VÁLIDO: ' + ya[c] + '; revisar cobertura')
        if vmin > 0 and vmax / vmin > 1.5:
            notas.append('Uso con picos: comprometer solo la base')
        if num(v.get('compromisos_ya_comprados_12m_usd')) > 0:
            notas.append('Ya pagó compromisos en los 12 meses previos: revisar vigencia')
        clientes.append({
            'nivel': v.get('nivel', ''), 'cliente': c, 'vendedor': v.get('vendedor', ''), 'ing_ventas': v.get('ing_ventas', ''),
            'customer_engineer': v.get('customer_engineer', ''),
            'vcpu_a_comprometer': vmin, 'gib_ram_a_comprometer': sum(d['cantidad_a_comprometer'] for d in ram),
            'principales_familia_region': ' | '.join(f'{n}: {fmt(q)} vCPU' for n, q in top3),
            'base_anual_lista_usd': sumar(g, 'base_anual_lista_usd'),
            'de_eso_cloudsql_usd': sumar([d for d in g if d['servicio'] == 'Cloud SQL'], 'base_anual_lista_usd'),
            'sud_que_se_pierde_anual_usd': sumar(g, 'sud_que_se_pierde_anual_usd'),
            'ahorro_neto_flexible_1a_usd': sumar(g, 'ahorro_neto_flexible_1a_usd'),
            'ahorro_neto_flexible_3a_usd': sumar(g, 'ahorro_neto_flexible_3a_usd'),
            'ahorro_neto_recurso_1a_usd': sumar(g, 'ahorro_neto_recurso_1a_usd'),
            'ahorro_neto_recurso_3a_usd': sumar(g, 'ahorro_neto_recurso_3a_usd'),
            'nota': '; '.join(notas)})
    clientes.sort(key=lambda d: -d['ahorro_neto_recurso_1a_usd'])
    escribir_csv(os.path.join(args.out_dir, 'propuesta_cud_por_cliente.csv'), clientes, list(clientes[0].keys()) if clientes else [])

    miles = lambda n: f'{max(1000, round(n / 1000) * 1000):,.0f}'
    ventas = []
    for d in sorted(clientes, key=lambda d: (d['nivel'], -d['ahorro_neto_recurso_3a_usd'])):
        c = d['cliente']
        poco = d['ahorro_neto_flexible_1a_usd'] < 0.25 * d['ahorro_neto_recurso_1a_usd']
        if c in ya:
            ahorro, rec = 'sin estimar', ya[c] + ': no ofrecer uno nuevo sin revisar antes qué parte de su uso ya está cubierta'
        else:
            ahorro = f"de {miles(d['ahorro_neto_flexible_1a_usd'])} a {miles(d['ahorro_neto_recurso_3a_usd'])}"
            rec = ('CUD por recurso o plazo de 3 años: ya recibe descuento por uso sostenido y el flexible a 1 año casi no le suma' if poco
                   else 'CUD por recurso para la base en su región principal; flexible si quiere libertad de cambiar de familia o región')
        ventas.append({k: d[k] for k in ('nivel', 'cliente', 'vendedor', 'ing_ventas', 'customer_engineer', 'vcpu_a_comprometer',
                                         'gib_ram_a_comprometer', 'principales_familia_region')}
                      | {'ahorro_anual_estimado_usd': ahorro, 'recomendacion': rec, 'nota': d['nota']})
    escribir_csv(os.path.join(args.out_dir, 'propuesta_cud_ventas.csv'), ventas, list(ventas[0].keys()) if ventas else [])
    for k in ('base_anual_lista_usd', 'sud_que_se_pierde_anual_usd', 'ahorro_neto_flexible_1a_usd', 'ahorro_neto_flexible_3a_usd',
              'ahorro_neto_recurso_1a_usd', 'ahorro_neto_recurso_3a_usd'):
        print(f'  {k} = {sum(d[k] for d in clientes):,.0f}')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest='cmd', required=True)

    r = s.add_parser('render')
    r.add_argument('--plantilla', required=True)
    r.add_argument('--config', required=True)
    r.add_argument('--out', required=True)
    r.add_argument('--mes', help='YYYY-MM: último mes de uso del periodo')
    r.add_argument('--meses', type=int, default=1, help='cuántos meses terminan en --mes')
    r.add_argument('--desde', help='YYYY-MM-DD, en lugar de --mes')
    r.add_argument('--hasta', help='YYYY-MM-DD exclusivo; por omisión, mañana')
    r.add_argument('--fin-12m', dest='fin_12m', help='YYYY-MM: último mes de factura de la ventana de 12 meses')
    r.add_argument('--fecha-precios', dest='fecha_precios', help='YYYY-MM-DD: partición de la tabla de precios')
    r.add_argument('--set', action='append', help='TOKEN=valor (se puede repetir)')
    r.add_argument('--valores-json', dest='valores_json', help='archivo JSON con TOKEN: valor (para valores con caracteres especiales)')
    r.set_defaults(fn=cmd_render)

    o = s.add_parser('oleada-resumen')
    o.add_argument('--oleada', required=True)
    o.add_argument('--out-dir', dest='out_dir', required=True)
    o.add_argument('--corte-cartera', dest='corte_cartera', type=float, default=2083.0, help='USD/mes siempre prendido sin cubrir')
    o.add_argument('--corte-media', dest='corte_media', type=float, default=500.0)
    o.add_argument('--corte-chica', dest='corte_chica', type=float, default=100.0)
    o.set_defaults(fn=cmd_oleada_resumen)

    f = s.add_parser('familia-grupos')
    f.add_argument('--familia', required=True)
    f.add_argument('--resumen', required=True)
    f.add_argument('--out-dir', dest='out_dir', required=True)
    f.set_defaults(fn=cmd_familia_grupos)

    q = s.add_parser('propuesta')
    q.add_argument('--lista', required=True)
    q.add_argument('--detalle', required=True)
    q.add_argument('--ya-con-cud', dest='ya_con_cud', help='CSV con columnas cliente,nota')
    q.add_argument('--out-dir', dest='out_dir', required=True)
    q.add_argument('--dias', type=float, required=True, help='días del periodo de uso por hora (para anualizar)')
    q.add_argument('--familias-recurso', dest='familias_recurso', default='E2|N2|N2D AMD|N1 Predefined|Custom')
    q.add_argument('--desc-recurso-1a', dest='desc_recurso_1a', type=float, default=0.37)
    q.add_argument('--desc-recurso-3a', dest='desc_recurso_3a', type=float, default=0.55)
    q.add_argument('--desc-custom-1a', dest='desc_custom_1a', type=float, default=0.40)
    q.add_argument('--desc-custom-3a', dest='desc_custom_3a', type=float, default=0.571)
    q.set_defaults(fn=cmd_propuesta)

    a = p.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()
