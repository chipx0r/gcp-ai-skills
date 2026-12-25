---
name: gcp-finops-cud
description: >
  Layer 2 skill, client-agnostic: read-only FinOps review of GCP Committed Use Discounts (CUD) over the
  detailed billing export and the pricing export in BigQuery. Ships the queries as parameterized .sql
  templates (tables, period, pricing snapshot, billing-account map) and a Python analysis: FinOps score
  (coverage x utilization), waste, always-on resources by type (VM, Cloud SQL, network appliances) with a
  portfolio/campaign split, machine family vs region, CUD by SKU for one customer, serverless potential,
  who already has a CUD, and a commitment proposal. Each client supplies a config file (Layer 3, e.g.
  `acme-finops-cud`). Uses the `gcp-cli-connect` container: dry run first, then a run with a bytes cap,
  output to local CSV. Scripts, SQL comments and CSV columns are in Spanish. Trigger: "FinOps CUD
  review", "run the CUD wave for <month>", "always-on resources", "FinOps score", "CUD by SKU for
  <customer>", "CUD proposal", "revisión FinOps de CUD", "oleada de CUD", "puntaje FinOps".
argument-hint: "[review to run] [month YYYY-MM] [client config] [output folder]"
license: MIT
---

# GCP FinOps CUD (generic layer)

Repeats the CUD review of a GCP reseller or organization quickly. The queries are already written and
validated; here you only choose the period and the client.

The scripts, their parameters and messages, the SQL comments and the CSV column names are in Spanish.
Do not translate identifiers. Terms used below: *oleada* = the mass run over every customer, *siempre
prendido* = always on, *cartera* = portfolio (large accounts), *campaña* = campaign (small accounts),
*desperdicio* = waste, *puntaje* = score, *foto de precios* = pricing snapshot (a partition of the
pricing table), *candados* = lock files.

## Rules

- **Read-only in BigQuery.** No tables, views, datasets or Scheduled Queries. `finops_cud.py render`
  rejects any query that is not a single `WITH`/`SELECT`. Results are local CSV files.
- **Always dry run before running.** `consultar.ps1` does not run without `-MaxBytes`; use the cap the
  dry run suggests (bytes x 1.15). Tell the user how many GiB each query reads before running it.
- **The container does not belong to this skill.** It is never created, stopped or removed here. If it
  does not exist or has no session, start it with the client's connection skill (which delegates to
  `gcp-cli-connect`), copying its `docker run --rm -d ...` as is. If `consultar.ps1` warns that the
  container was created without `--rm`, tell the user.
- Never print credentials, tokens or OAuth codes.
- The CSV files hold customer data: save them in the folder the user names, never inside the skill.

## Files

| File | Purpose |
|---|---|
| `scripts/consultar.ps1` | Builds the query from a template and runs it with `bq` inside the container (dry run, or run to CSV). Leaves the exact query that ran next to the CSV (`.sql`). |
| `scripts/analizar.ps1` | Local Python steps over CSV files already downloaded. Uses a single-use container (`--rm`, no network); needs no GCP session. |
| `scripts/finops_cud.py` | `render`, `oleada-resumen`, `familia-grupos`, `propuesta`. Standard library only. |
| `config_ejemplo.json` | Template of a client configuration. |
| `sql/*.sql` | Query templates. Values go in as `{{TOKEN}}`. |

Requires PowerShell 7 and Docker. The `.ps1` scripts have only been used on Windows.

## Client configuration (Layer 3)

A JSON like `config_ejemplo.json`: container (`contenedor`), working project (`proyecto_trabajo`), the
host folder mounted in the container (`montaje_host`, `montaje_contenedor`), optional concurrency locks
(`candados`), `valores` (fixed tokens) and `archivos` (tokens whose value comes from a file; relative
paths are resolved against the folder of the config file).

- `TABLA_DETALLE`: detailed billing export (`project.dataset.table`). Works with the standard export
  with resources or with the reseller export.
- `TABLA_PRECIOS`: `cloud_pricing_export`.
- `ZONA_PRECIOS`: pricing zone of the resource-based commitment SKUs (for example `Americas`).
- `CUENTAS_SQL`: file with a `SELECT` that returns one row per billing account with `ba`, `cliente`
  and `dominio`. Customer groups go there. `sql/cuentas_vacio.sql` leaves each account as its own
  customer.

## Period

| `consultar.ps1` parameter | Tokens it fills |
|---|---|
| `-Mes 2026-11` (and `-Meses 3` for a window that ends in that month) | `USO_INI`, `USO_FIN` (exclusive), `EXPORT_FIN` (= end + 7 days, for the export delay), `HORAS`, `DIAS` |
| `-Desde 2026-11-18 -Hasta 2026-11-22` | The same, with loose dates |
| `-Fin12m 2026-09` | `INV_INI`, `INV_FIN`, `Q1_INI`…`Q4_FIN` (invoice months `YYYYMM`) |
| `-FechaPrecios 2026-11-19` | `FECHA_PRECIOS` (partition of the pricing table; find it with `00_fotos_precios.sql`) |
| `-Valores @{ CLIENTE_REGEX = '(^|\.)customer\.com$' }` | Any other token |

Run a month only after day 7 of the following month; before that the export does not hold all the
usage yet.

## Templates

| Template | What it gives | Period | Approx. read (mid-size reseller) |
|---|---|---|---|
| `00_fotos_precios.sql` | Latest snapshots of the pricing table | — | minimal |
| `10_precios_cud_por_recurso.sql` | Resource-based CUD discount % per machine family | — | minimal |
| `20_puntaje_finops.sql` | Coverage, utilization and score per customer | 1 month | ~50 GiB |
| `21_desperdicio.sql` | Unused commitments, reservations and IPs; items to review | 1 month | ~55 GiB |
| `30_serverless_por_cliente.sql` | Ceiling of VMs that are Cloud Run candidates, and profile of current serverless | 1 month | ~72 GiB |
| `31_serverless_por_servicio.sql` | Hourly profile of each Cloud Run service | 1 month | ~65 GiB |
| `40_cud_por_sku_cliente.sql` | CUD by SKU for one customer (`CLIENTE_REGEX`), per month | 1 to 3 months | ~45 GiB per month |
| `50_oleada_siempre_prendidos.sql` | One row per VM, Cloud SQL instance or network appliance, with `siempre_prendido` and savings | 1 month | ~60 GiB |
| `51_familia_por_region.sql` | Does the machine family have a CUD in the region where it runs? Every customer | 1 month | ~40 GiB |
| `60_cuentas_con_cud.sql` | Accounts that already have some CUD | a few days (`-Desde`) | ~6 GiB per day |

The GiB figures come from the case the templates were validated with (dry run, 2026-12-08); the dry
run of each run is what counts.

## Flow

1. Confirm with the user: which review, which month, the client configuration and the output folder.
2. Check that the client's container is up and has a session (the client's connection skill).
3. Pick the pricing snapshot (`00_fotos_precios.sql`) if it is not known.
4. For each template: dry run, report the GiB, run with the cap, save the CSV.

```powershell
$sk = "$env:USERPROFILE\.claude\skills\gcp-finops-cud"   # adjust if the skill is installed elsewhere
& "$sk\scripts\consultar.ps1" -Config <client.json> -Plantilla "$sk\sql\50_oleada_siempre_prendidos.sql" -Mes 2026-11 -FechaPrecios 2026-11-19 -DryRun
& "$sk\scripts\consultar.ps1" -Config <client.json> -Plantilla "$sk\sql\50_oleada_siempre_prendidos.sql" -Mes 2026-11 -FechaPrecios 2026-11-19 -MaxBytes <cap> -OutCsv <folder>\oleada_2026-11.csv
```

5. Local steps, depending on the review:

```powershell
# Oleada: summary per customer (cartera / campaña media / campaña chica / mínimos) and per type (VM, Cloud SQL, equipo de red)
& "$sk\scripts\analizar.ps1" -Comando oleada-resumen -Archivos @{ oleada = '<folder>\oleada_2026-11.csv' } -SalidaDir <folder>
# Family x region, split into cartera and campaña
& "$sk\scripts\analizar.ps1" -Comando familia-grupos -Archivos @{ familia = '<folder>\familia_2026-11.csv'; resumen = '<folder>\oleada_resumen_por_cliente.csv' } -SalidaDir <folder>
# Commitment proposal (candidate list + hourly usage; both come from the client layer)
& "$sk\scripts\analizar.ps1" -Comando propuesta -Archivos @{ lista = '...'; detalle = '...'; 'ya-con-cud' = '...' } -SalidaDir <folder> -Extra '--dias 92'
```

6. Report: what ran, GiB read, files and the main figures. Say what was not validated.

## Local steps

- **`oleada-resumen`**: only resources with `siempre_prendido = si`. The group comes from the uncovered
  always-on spend, in USD per month at list price: `cartera` from 2,083 (25 thousand a year), `campaña
  media` from 500, `campaña chica` from 100, `mínimos` the rest. Change them with
  `-Extra '--corte-cartera 3000 --corte-media 800'`. Outputs: `oleada_resumen_por_cliente.csv`,
  `oleada_por_cliente_y_tipo.csv`, `oleada_totales_por_tipo.csv`.
- **`familia-grupos`**: adds the group and splits the result into `familia_por_region_cartera.csv` and
  `familia_por_region_campana.csv`. Customers with no always-on resources are left out.
- **`propuesta`**: quantity to commit = minimum hourly usage; coverage = minimum / average; net savings
  = CUD savings minus the sustained use discount that is lost. Resource-based CUD: 37 % / 55 %
  (predefined) and 40 % / 57.1 % (Custom) on E2, N2, N2D and N1, measured in `Americas`; change them
  with `--desc-recurso-1a`, etc. `--dias` is the number of days of the hourly-usage period. The
  `ya-con-cud` file (columns `cliente,nota`) marks who already has a CUD so no savings are estimated
  for them.

## CUD rules the queries use

- Compute flexible CUD (spend-based): 28 % at 1 year and 46 % at 3 years; the exact discounts come from
  the pricing table per SKU.
- No flexible CUD: T2D, A2 and A3 (resource-based CUD only). No CUD at all: shared-core G1 and F1 (ask
  for a move to E2). Disks, snapshots, licenses, network, IPs and Spot are not included.
- Usage covered by a spend-based CUD does not show up as a credit: it shows up as a consumption model
  other than `Default`.
- The commitment is paid 24 hours a day: commit the floor, never the peak.

## Known limits

- GKE and autoscaled-group VMs change names and come out as not always on; their stable base shows by
  SKU (`40_cud_por_sku_cliente.sql`).
- A resource created mid-month comes out as not always on.
- Resource-based CUD utilization is an approximation by list price.
- On a reseller table grouped by payer, filtering by account does not lower the query cost.
- Network appliances recognized "by name" (`por nombre`) can be false positives.
