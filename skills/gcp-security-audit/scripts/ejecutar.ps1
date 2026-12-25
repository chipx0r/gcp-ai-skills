<#
.SYNOPSIS
    Ejecuta un comando de solo lectura dentro del contenedor de gcloud y lo deja documentado en la carpeta de un caso.
    Se puede llamar varias veces al mismo tiempo (varios docker exec sobre el mismo contenedor).

    Por cada ejecución guarda, dentro de la carpeta del caso:
      cmds\NNN.sh                 el comando exacto que se corrió
      evidencia\NNN_<Salida>      la salida estándar, sin modificar
      evidencia\NNN_<Salida>.err  la salida de error
      bitacora\NNN.md             la entrada de bitácora de ese comando
    y regenera bitacora_comandos.md (encabezado + todas las entradas en orden de número).
    Cada entrada lleva en su título la hora de inicio en UTC y la descripción de una línea.

    La primera vez que se usa una carpeta de caso, crea su estructura y copia ahí los scripts de análisis
    (carpeta analisis\ junto a este archivo), para que el caso conserve los scripts exactos con los que se analizó.

    Requiere PowerShell 7 (pwsh).
#>
param(
    [Parameter(Mandatory)][string]$Caso,            # carpeta del caso en el host; debe estar dentro de un montaje del contenedor
    [Parameter(Mandatory)][string]$RutaContenedor,  # la misma carpeta vista desde el contenedor, p. ej. /data/caso-x
    [Parameter(Mandatory)][string]$Contenedor,      # contenedor daemon de gcp-cli-connect
    [Parameter(Mandatory)][string]$Descripcion,     # una línea: qué hace el comando
    [Parameter(Mandatory)][string]$Comando,         # comando bash que corre dentro del contenedor
    [Parameter(Mandatory)][string]$Salida,          # nombre del archivo de salida, p. ej. iam_proyecto.json
    [string]$Titulo                                 # título de la bitácora; solo se usa al crear el encabezado
)

$CasoHost = [System.IO.Path]::GetFullPath($Caso)
$CasoCont = $RutaContenedor.TrimEnd('/')
$bitacora = Join-Path $CasoHost 'bitacora_comandos.md'
$dirEntradas = Join-Path $CasoHost 'bitacora'
$dirAnalisis = Join-Path $CasoHost 'analisis'
$utf8 = New-Object System.Text.UTF8Encoding($false)

# El mutex evita que dos ejecuciones simultáneas tomen el mismo número o escriban la bitácora a la vez.
# Debe crearse con ::new(); New-Object con varios argumentos falla para Mutex.
$mutex = [System.Threading.Mutex]::new($false, 'Global\bitacora-' + (Split-Path $CasoHost -Leaf))

function Write-Bitacora {
    $encabezado = Join-Path $dirEntradas '000_encabezado.md'
    if (-not (Test-Path $encabezado)) {
        $identidad = (docker exec $Contenedor gcloud config get-value account 2>$null)
        $version = (docker exec $Contenedor gcloud version --format='value(core)' 2>$null)
        $tituloFinal = if ($Titulo) { $Titulo } else { Split-Path $CasoHost -Leaf }
        $texto = @"
# Bitácora de comandos — $tituloFinal

- **Identidad usada:** $identidad
- **Herramienta:** gcloud $version dentro del contenedor ``$Contenedor``
- **Regla:** todos los comandos son de solo lectura sobre GCP.
- **Cómo leerla:** cada entrada tiene su número, la hora de inicio en UTC y qué hace; debajo, la hora de fin, el
  código de salida, el archivo de salida con su SHA-256 y el comando exacto. El comando también queda en
  ``cmds\NNN.sh`` y la salida en ``evidencia\``. Las entradas van en orden de número; cuando varios comandos
  corren al mismo tiempo, sus horas de inicio y fin se traslapan. Los comandos fallidos se conservan.

"@
        [System.IO.File]::WriteAllText($encabezado, (($texto -replace "`r`n", "`n").TrimEnd() + "`n`n"), $utf8)
    }
    $todo = (Get-ChildItem $dirEntradas -Filter '*.md' | Sort-Object Name | ForEach-Object { [System.IO.File]::ReadAllText($_.FullName) }) -join ''
    [System.IO.File]::WriteAllText($bitacora, $todo, $utf8)
}

# 1) Preparar la carpeta (solo la primera vez), tomar número y dejar el comando en disco.
[void]$mutex.WaitOne()
try {
    New-Item -ItemType Directory -Force -Path (Join-Path $CasoHost 'cmds'), (Join-Path $CasoHost 'evidencia'), $dirEntradas | Out-Null
    if (-not (Test-Path $dirAnalisis)) {
        New-Item -ItemType Directory -Force -Path $dirAnalisis | Out-Null
        Copy-Item (Join-Path $PSScriptRoot 'analisis\*.py') $dirAnalisis
    }
    $ultimo = Get-ChildItem (Join-Path $CasoHost 'cmds') -Filter '*.sh' | Sort-Object Name | Select-Object -Last 1
    $n = '{0:D3}' -f ($(if ($ultimo) { [int]$ultimo.BaseName } else { 0 }) + 1)
    [System.IO.File]::WriteAllText((Join-Path $CasoHost "cmds\$n.sh"), (($Comando.Trim() -replace "`r`n", "`n") + "`n"), $utf8)
} finally { $mutex.ReleaseMutex() }

# 2) Ejecutar (fuera del mutex, para que varios corran a la vez).
$archivo = "${n}_$Salida"
$inicio = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
docker exec $Contenedor bash -c "bash $CasoCont/cmds/$n.sh > $CasoCont/evidencia/$archivo 2> $CasoCont/evidencia/$archivo.err"
$rc = $LASTEXITCODE
$fin = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')

$ruta = Join-Path $CasoHost "evidencia\$archivo"
if (-not (Test-Path $ruta)) {
    throw "No se creó $ruta. Revisa que -RutaContenedor ($CasoCont) sea la carpeta $CasoHost vista desde el contenedor $Contenedor."
}
$bytes = (Get-Item $ruta).Length
$sha = (Get-FileHash $ruta -Algorithm SHA256).Hash.ToLower()
$errBytes = (Get-Item "$ruta.err").Length

$entrada = @"
## $n — $inicio — $Descripcion

- Fin: $fin · Código de salida: $rc
- Salida: ``evidencia/$archivo`` ($bytes bytes, SHA-256 ``$sha``)$(if ($errBytes) { " · Errores: ``evidencia/$archivo.err`` ($errBytes bytes)" })

``````bash
$($Comando.Trim())
``````

"@

# 3) Guardar la entrada y regenerar la bitácora completa.
[void]$mutex.WaitOne()
try {
    [System.IO.File]::WriteAllText((Join-Path $dirEntradas "$n.md"), ($entrada -replace "`r`n", "`n"), $utf8)
    Write-Bitacora
} finally { $mutex.ReleaseMutex() }

"$n rc=$rc bytes=$bytes err=$errBytes $archivo"
if ($rc -ne 0 -and $errBytes) { '    ' + ((Get-Content "$ruta.err" -TotalCount 2) -join ' ') }
