<#
.SYNOPSIS
    gcp-security-audit, línea base completa en Windows (PowerShell 7).
    Equivalente en Linux/macOS: run.sh (mismo contrato y misma salida).
    conectar -> listar proyectos -> recolectar -> analizar -> ampliar -> resumen.

.DESCRIPTION
    Da exactamente un alcance: -Project, -Folder u -Organization.

    -Folder/-Organization  lista todos los proyectos ACTIVE debajo (todos los niveles) y audita cada uno.
                           Si son más de 10, se detiene (código 4) y muestra la lista: repetir con -All o
                           con -ProjectsFile para elegir un subconjunto.
    -ProjectsFile          subconjunto del alcance: un id de proyecto por línea, # para comentarios.
    -ListOnly              solo muestra la lista de proyectos del alcance.
    -ServiceAccountKeyPath / -UseOAuthLogin  solo hacen falta la primera vez (o si el contenedor ya no
                           está autenticado).
    -OutDir                destino de los informes. Por defecto .\reports-gcp
    -KeepRaw               conserva el JSON crudo (inventario sensible). Por defecto se borra.
    -Parallel              proyectos en paralelo (defecto 4).
    -ContainerName         por defecto secaudit-<alcance>.
    -DataDir               carpeta del host montada en /data. Por defecto $env:TEMP\secaudit-<alcance>-data
    Ajustes por entorno: SA_MAX, BUCKET_MAX, LOG_DAYS, LOG_MAX, SCC_MAX (ver linea_base\collect.sh).

    El host solo necesita PowerShell 7 y docker: la recolección y el análisis corren dentro del contenedor
    (linea_base/auditar.sh) con el Python que trae gcloud. Solo lectura contra GCP.

    Códigos de salida: 0 todo bien · 1 error · 3 algún proyecto sin informe · 4 más de 10 proyectos sin
    -All · 5 falta completar el login OAuth (ver gcp-cli-connect).

.EXAMPLE
    & run.ps1 -Project my-project -ServiceAccountKeyPath C:\keys\sa-audit.json -OutDir .\reports-gcp
.EXAMPLE
    & run.ps1 -Folder 123456789012 -ListOnly
#>
param(
    [string]$Project,
    [string]$Folder,
    [string]$Organization,
    [string]$ProjectsFile,
    [string]$ServiceAccountKeyPath,
    [switch]$UseOAuthLogin,
    [string]$ExpectedAccount,
    [string]$QuotaProject,
    [string]$OutDir = (Join-Path (Get-Location) 'reports-gcp'),
    [switch]$All,
    [switch]$ListOnly,
    [switch]$KeepRaw,
    [int]$Parallel = 4,
    [string]$ContainerName,
    [string]$DataDir
)

function Stop-Run([string]$Message, [int]$Code = 1) {
    [Console]::Error.WriteLine("gcp-security-audit: ERROR: $Message")
    exit $Code
}

# La salida del contenedor es UTF-8; sin esto los acentos llegan rotos a la consola.
$encodingPrevio = [Console]::OutputEncoding
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try {
    $idRe = '^[a-z][a-z0-9.:-]{4,61}[a-z0-9]$'
    $nScope = @($Project, $Folder, $Organization | Where-Object { $_ }).Count
    if ($nScope -ne 1) { Stop-Run 'da exactamente un alcance: -Project, -Folder u -Organization' }
    if ($Project -and $Project -cnotmatch $idRe) { Stop-Run "-Project no parece un id de proyecto: $Project" }
    if (($Folder + $Organization) -and ($Folder + $Organization) -notmatch '^[0-9]{6,20}$') { Stop-Run '-Folder/-Organization deben ser numéricos' }
    if ($Parallel -lt 1 -or $Parallel -gt 99) { Stop-Run '-Parallel debe ser 1..99' }
    $connect = if ($env:GCP_CLI_CONNECT) { $env:GCP_CLI_CONNECT } else { Join-Path $PSScriptRoot '..\..\gcp-cli-connect\scripts\connect.ps1' }
    if (-not (Test-Path -LiteralPath $connect)) {
        Stop-Run "no encuentro gcp-cli-connect en $connect (instala ese skill junto a este o define GCP_CLI_CONNECT)"
    }

    $scope = if ($Project) { $Project } elseif ($Folder) { "folder-$Folder" } else { "org-$Organization" }
    $scopeSafe = $scope -replace '[:.]', '-'
    if (-not $ContainerName) { $ContainerName = "secaudit-$scopeSafe" }
    if (-not $DataDir) { $DataDir = Join-Path $env:TEMP "secaudit-$scopeSafe-data" }

    $conn = @{ ContainerName = $ContainerName; DataMountPoints = @(@{ Host = $DataDir; Container = '/data' }) }
    if ($ServiceAccountKeyPath) { $conn.ServiceAccountKeyPath = $ServiceAccountKeyPath }
    if ($UseOAuthLogin) { $conn.UseOAuthLogin = $true }
    if ($ExpectedAccount) { $conn.ExpectedAccount = $ExpectedAccount }
    if ($QuotaProject) { $conn.QuotaProject = $QuotaProject }
    & $connect @conn
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    docker exec $ContainerName test -d /data
    if ($LASTEXITCODE -ne 0) {
        Stop-Run "el contenedor $ContainerName existe pero no tiene /data montado (se creó sin -DataMountPoints). Detenlo con: docker stop $ContainerName, y repite."
    }
    docker exec $ContainerName mkdir -p /opt/gcpaudit
    $null = docker cp "$(Join-Path $PSScriptRoot 'linea_base')/." "${ContainerName}:/opt/gcpaudit/"
    if ($LASTEXITCODE -ne 0) { Stop-Run "no pude copiar linea_base al contenedor $ContainerName" }

    # ------------------------------------------------------------ lista de proyectos
    if ($ProjectsFile) {
        if (-not (Test-Path -LiteralPath $ProjectsFile -PathType Leaf)) { Stop-Run "no puedo leer $ProjectsFile" }
        $lista = Get-Content -LiteralPath $ProjectsFile | ForEach-Object { ($_ -replace '#.*', '') -replace '\s', '' }
    } elseif ($Project) {
        $lista = @($Project)
    } else {
        $kind, $id = if ($Organization) { 'organizations', $Organization } else { 'folders', $Folder }
        $lista = docker exec $ContainerName bash /opt/gcpaudit/auditar.sh list $kind $id
    }
    $projects = @($lista | ForEach-Object { "$_".Trim() } | Where-Object { $_ } | Sort-Object -Unique)
    foreach ($p in $projects) { if ($p -cnotmatch $idRe) { Stop-Run "id de proyecto inválido en la lista: $p" } }
    if (-not $projects.Count) { Stop-Run "no hay proyectos en el alcance $scope (¿permiso resourcemanager.projects.list?)" }
    "[run] alcance ${scope}: $($projects.Count) proyecto(s)"
    if ($ListOnly -or (-not $Project -and -not $ProjectsFile -and $projects.Count -gt 10 -and -not $All)) {
        $projects | ForEach-Object { "  $_" }
        if ($ListOnly) { exit 0 }
        [Console]::Error.WriteLine('[run] Son más de 10 proyectos: repite con -All, o con -ProjectsFile para un subconjunto.')
        exit 4
    }

    # ------------------------------------------------------------ corrida dentro del contenedor
    $sello = Get-Date -Format 'yyyyMMdd-HHmmss'
    $run = "run-$sello"
    $envArgs = foreach ($v in 'SA_MAX', 'BUCKET_MAX', 'LOG_DAYS', 'LOG_MAX', 'SCC_MAX') {
        $val = [Environment]::GetEnvironmentVariable($v)
        if ($val) { '-e'; "$v=$val" }
    }
    docker exec @envArgs $ContainerName bash /opt/gcpaudit/auditar.sh run "/data/$run" $sello $scope $Parallel @projects
    $rc = $LASTEXITCODE
    if ($rc -ne 0 -and $rc -ne 3) { Stop-Run "la corrida terminó con código $rc dentro del contenedor" }

    $salida = Join-Path $DataDir "$run\salida"
    if (-not (Test-Path -LiteralPath $salida)) {
        Stop-Run "no encuentro ${salida}: ¿-DataDir es la carpeta montada en /data de $ContainerName?"
    }
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    Copy-Item -Path (Join-Path $salida '*') -Destination $OutDir -Recurse -Force
    if (-not $KeepRaw) {
        docker exec $ContainerName rm -rf "/data/$run"
        '[done] datos crudos borrados (-KeepRaw para conservarlos)'
    } else {
        "[done] datos crudos en $(Join-Path $DataDir $run) (inventario sensible)"
    }
    "[done] informes en $OutDir · estado: $(Join-Path $OutDir "estado-$sello.tsv")"
    exit $rc
} finally {
    [Console]::OutputEncoding = $encodingPrevio
}
