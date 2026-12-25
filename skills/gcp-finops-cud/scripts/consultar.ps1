# Arma una consulta desde una plantilla y la corre en BigQuery (solo lectura) dentro del contenedor del cliente.
# Siempre primero -DryRun; después la corrida real con -MaxBytes y -OutCsv.
#
#   consultar.ps1 -Config <cliente.json> -Plantilla <x.sql> -Mes 2026-11 -FechaPrecios 2026-11-19 -DryRun
#   consultar.ps1 -Config <cliente.json> -Plantilla <x.sql> -Mes 2026-11 -FechaPrecios 2026-11-19 -MaxBytes 70GB -OutCsv C:\ruta\salida.csv
#
# No crea, detiene ni borra el contenedor: eso es del skill de conexión (gcp-cli-connect y su capa de cliente).
param(
    [Parameter(Mandatory)][string]$Config,
    [Parameter(Mandatory)][string]$Plantilla,
    [string]$Mes, [int]$Meses = 1,
    [string]$Desde, [string]$Hasta,
    [string]$Fin12m,
    [string]$FechaPrecios,
    [hashtable]$Valores = @{},
    [switch]$DryRun,
    [long]$MaxBytes = 0,
    [string]$OutCsv
)
$ErrorActionPreference = 'Stop'
$relojTotal = [Diagnostics.Stopwatch]::StartNew()
if (-not $DryRun -and ($MaxBytes -le 0 -or -not $OutCsv)) { throw 'La corrida real pide -MaxBytes (tope de bytes) y -OutCsv. Corre antes con -DryRun para saber el tope.' }
$Config = (Resolve-Path $Config).Path; $Plantilla = (Resolve-Path $Plantilla).Path
$cfg = Get-Content $Config -Raw | ConvertFrom-Json
$cont = $cfg.contenedor
$montaje = [Environment]::ExpandEnvironmentVariables($cfg.montaje_host)
$dentro = $cfg.montaje_contenedor

$estado = docker inspect -f '{{.State.Running}} {{.HostConfig.AutoRemove}}' $cont 2>$null
if ($LASTEXITCODE -ne 0 -or -not $estado) { throw "El contenedor '$cont' no existe. Créalo con el skill de conexión del cliente (siempre con --rm) e inicia sesión." }
if ($estado -notmatch '^true') { throw "El contenedor '$cont' no está corriendo." }
if ($estado -notmatch 'true$') { Write-Warning "El contenedor '$cont' NO se creó con --rm: avisar al usuario." }

# candado de concurrencia (opcional, lo define la capa del cliente)
$slot = $null; $slotPath = $null
if ($cfg.candados) {
    $dirC = [Environment]::ExpandEnvironmentVariables($cfg.candados.carpeta)
    New-Item -ItemType Directory -Force $dirC | Out-Null
    $limite = (Get-Date).AddSeconds(60)
    while (-not $slot) {
        for ($i = 1; $i -le [int]$cfg.candados.slots; $i++) {
            $c = Join-Path $dirC "slot-$i.lock"
            if ((Test-Path $c) -and ((Get-Item $c).LastWriteTime -lt (Get-Date).AddMinutes(-30))) { [IO.File]::Delete($c) }
            try { $slot = [IO.File]::Open($c, 'CreateNew', 'Write', 'None'); $slotPath = $c; break } catch { }
        }
        if (-not $slot) { if ((Get-Date) -gt $limite) { throw 'Todos los slots del contenedor están ocupados.' }; Start-Sleep -Seconds 2 }
    }
}
$id = 'finops_' + [guid]::NewGuid().ToString('N')
$stage = Join-Path $montaje $id
try {
    New-Item -ItemType Directory -Force $stage | Out-Null
    Copy-Item (Join-Path $PSScriptRoot 'finops_cud.py') $stage
    Copy-Item $Plantilla (Join-Path $stage 'plantilla.sql')
    Copy-Item $Config (Join-Path $stage 'config.json')
    if ($cfg.archivos) {
        foreach ($p in $cfg.archivos.PSObject.Properties) {
            $origen = if ([IO.Path]::IsPathRooted($p.Value)) { $p.Value } else { Join-Path (Split-Path $Config) $p.Value }
            $destino = Join-Path $stage $p.Value
            New-Item -ItemType Directory -Force (Split-Path $destino) | Out-Null
            Copy-Item $origen $destino
        }
    }
    [IO.File]::WriteAllText((Join-Path $stage 'valores.json'), ($Valores | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
    $w = "$dentro/$id"
    $a = "--plantilla $w/plantilla.sql --config $w/config.json --out $w/query.sql --valores-json $w/valores.json --meses $Meses"
    foreach ($par in @(@('--mes', $Mes), @('--desde', $Desde), @('--hasta', $Hasta), @('--fin-12m', $Fin12m), @('--fecha-precios', $FechaPrecios))) {
        if ($par[1]) {
            if ($par[1] -notmatch '^\d{4}-\d{2}(-\d{2})?$') { throw "Fecha inválida: $($par[1])" }
            $a += " $($par[0]) $($par[1])"
        }
    }
    docker exec $cont bash -c "PY=`$(gcloud info --format='value(basic.python_location)'); `"`$PY`" $w/finops_cud.py render $a"
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo armar la consulta (ver mensaje de arriba).' }

    $proy = $cfg.proyecto_trabajo
    $relojBq = [Diagnostics.Stopwatch]::StartNew()
    if ($DryRun) {
        $salida = docker exec $cont bash -c "bq query --project_id=$proy --use_legacy_sql=false --dry_run < $w/query.sql 2>&1"
        $salida
        if (($salida -join ' ') -match 'upper bound of (\d+) bytes|process (\d+) bytes') {
            $b = [long]($Matches[1] + $Matches[2])
            'Dry run: {0:N1} GiB. Tope sugerido para la corrida real: -MaxBytes {1}' -f ($b / 1GB), [long]($b * 1.15)
            'Tiempo: dry run {0:N1} s; total {1:N1} s' -f $relojBq.Elapsed.TotalSeconds, $relojTotal.Elapsed.TotalSeconds
        } elseif ($LASTEXITCODE -ne 0) { throw 'El dry run falló.' }
    } else {
        docker exec $cont bash -c "bq query --project_id=$proy --use_legacy_sql=false --maximum_bytes_billed=$MaxBytes --format=csv --max_rows=1000000 < $w/query.sql > $w/out.csv 2> $w/err.txt"
        $codigo = $LASTEXITCODE
        $segBq = $relojBq.Elapsed.TotalSeconds
        if ($codigo -ne 0) {
            Get-Content (Join-Path $stage 'err.txt'), (Join-Path $stage 'out.csv') -TotalCount 15 -ErrorAction SilentlyContinue
            throw "bq terminó con código $codigo."
        }
        $OutCsv = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutCsv)
        New-Item -ItemType Directory -Force (Split-Path $OutCsv) | Out-Null
        Copy-Item (Join-Path $stage 'out.csv') $OutCsv -Force
        Copy-Item (Join-Path $stage 'query.sql') ([IO.Path]::ChangeExtension($OutCsv, '.sql')) -Force
        $n = [Math]::Max(0, (Get-Content $OutCsv | Measure-Object -Line).Lines - 1)
        "Listo: $n filas en $OutCsv (la consulta exacta quedó junto, con extensión .sql)"
        'Tiempo: consulta en BigQuery {0:N1} s (incluye la descarga del resultado); total {1:N1} s' -f $segBq, $relojTotal.Elapsed.TotalSeconds
    }
}
finally {
    if (Test-Path $stage) { Remove-Item $stage -Recurse -Force -Confirm:$false }
    if ($slot) { $slot.Close(); [IO.File]::Delete($slotPath) }
}
