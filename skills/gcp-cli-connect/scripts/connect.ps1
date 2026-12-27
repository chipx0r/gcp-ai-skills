<#
.SYNOPSIS
    gcp-cli-connect, Step 1 as one script for Windows (PowerShell 7).
    Linux/macOS counterpart: connect.sh (same contract).

.DESCRIPTION
    Ensures the long-running gcloud daemon container exists and is
    authenticated with EXACTLY ONE method. Idempotent: cheap when the
    container is already up.

    -ServiceAccountKeyPath / -UseOAuthLogin are only needed when the container
    is new, has no active account, or with -Rotate.

    With -UseOAuthLogin and a console, the login runs interactively. Without a
    console (an agent) the script exits 5: finish the login with
    oauth-login.ps1 and call connect.ps1 again without an auth parameter.

    Output: one line "identity: <account>". Exit 1 on failure, 5 when the
    OAuth login still has to be completed with oauth-login.ps1.

    The key file is bind-mounted read-only at /tmp/key.json when the container
    is created and activated from there; it is never copied, never printed and
    never passed as an argument. A container created without the key (or with
    another one) has to be stopped and created again to use it: mounts cannot
    be added later. The host's gcloud configuration is never mounted. The
    container runs with --rm, so its credentials disappear when it stops.

.EXAMPLE
    & connect.ps1 -ContainerName secaudit-my-project -ServiceAccountKeyPath C:\keys\sa.json `
        -DataMountPoints @(@{ Host = "$env:TEMP\secaudit-my-project-data"; Container = "/data" })
#>
param(
    [Parameter(Mandatory)][string]$ContainerName,   # unique per client/scope
    [string]$ServiceAccountKeyPath,                 # service-account JSON key, OR...
    [switch]$UseOAuthLogin,                         # ...gcloud auth login --no-launch-browser
    [string]$ExpectedAccount,                       # abort if the active account is a different one
    [string]$QuotaProject,                          # quota project for Asset Inventory, SCC, Recommender with user credentials
    [object[]]$DataMountPoints = @(),               # @{ Host = "..."; Container = "/data" }, only applied when the container is created
    [switch]$Rotate,                                # authenticate again in an existing container
    [string]$Image = $(if ($env:GCLOUD_IMAGE) { $env:GCLOUD_IMAGE } else { 'gcr.io/google.com/cloudsdktool/google-cloud-cli:slim' })
)

function Stop-Connect([string]$Message, [int]$Code = 1) {
    [Console]::Error.WriteLine("gcp-cli-connect: ERROR: $Message")
    exit $Code
}
function Get-ActiveAccount {
    $a = docker exec $ContainerName gcloud auth list --filter=status:ACTIVE '--format=value(account)' 2>$null
    if ($a) { ([string[]]$a)[0].Trim() } else { '' }
}

if ($ContainerName -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.-]+$') { Stop-Connect '-ContainerName missing or invalid' }
if ($ExpectedAccount -and $ExpectedAccount -notmatch '^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$') { Stop-Connect '-ExpectedAccount must be an e-mail' }
if ($QuotaProject -and $QuotaProject -cnotmatch '^[a-z][a-z0-9.:-]{4,61}[a-z0-9]$') { Stop-Connect '-QuotaProject is not a valid project id' }
if ($ServiceAccountKeyPath -and $UseOAuthLogin) { Stop-Connect 'give exactly one auth method: -ServiceAccountKeyPath or -UseOAuthLogin' }
if ($ServiceAccountKeyPath -like '*.p12') { Stop-Connect 'P12 keys are not supported; use a JSON key' }
if ($ServiceAccountKeyPath -and -not (Test-Path -LiteralPath $ServiceAccountKeyPath -PathType Leaf)) { Stop-Connect "cannot read $ServiceAccountKeyPath" }
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Stop-Connect 'docker is not installed' }
$null = docker info 2>$null
if ($LASTEXITCODE -ne 0) { Stop-Connect 'cannot reach the Docker daemon (is Docker Desktop running?)' }

$mountArgs = @()
if ($ServiceAccountKeyPath) {
    $keyFile = (Resolve-Path -LiteralPath $ServiceAccountKeyPath).ProviderPath
    $mountArgs += @('--mount', "type=bind,source=$keyFile,target=/tmp/key.json,readonly")
}
foreach ($m in $DataMountPoints) {
    if (-not $m.Host -or -not $m.Container) { Stop-Connect '-DataMountPoints entries must be @{ Host = "..."; Container = "..." }' }
    New-Item -ItemType Directory -Path $m.Host -Force | Out-Null
    $hostDir = (Resolve-Path -LiteralPath $m.Host).ProviderPath
    $mountArgs += @('--mount', "type=bind,source=$hostDir,target=$($m.Container)")
}

$needAuth = [bool]$Rotate
$null = docker inspect -f '{{.State.Running}}' $ContainerName 2>$null
if ($LASTEXITCODE -ne 0) {
    # First use, or the container was stopped and --rm removed it with its credentials.
    $null = docker run --rm -d --name $ContainerName @mountArgs $Image sleep infinity
    if ($LASTEXITCODE -ne 0) { Stop-Connect "could not start the container $ContainerName from $Image" }
    $needAuth = $true
}
if (-not $needAuth -and -not (Get-ActiveAccount)) { $needAuth = $true }

if ($needAuth) {
    if ($ServiceAccountKeyPath) {
        docker exec $ContainerName test -r /tmp/key.json
        if ($LASTEXITCODE -ne 0) {
            Stop-Connect "container $ContainerName was created without a key mounted at /tmp/key.json. Mounts cannot be added to a running container: stop it (docker stop $ContainerName) and run this again."
        }
        docker exec $ContainerName sh -c 'gcloud auth activate-service-account --key-file=/tmp/key.json --quiet >/dev/null 2>&1'
        if ($LASTEXITCODE -ne 0) {
            Stop-Connect "gcloud rejected $ServiceAccountKeyPath (not a service-account JSON key, or the key or its account was disabled or deleted)"
        }
    } elseif ($UseOAuthLogin) {
        if (-not [Console]::IsInputRedirected -and -not [Console]::IsOutputRedirected) {
            docker exec -it $ContainerName gcloud auth login --no-launch-browser
            if ($LASTEXITCODE -ne 0) { Stop-Connect 'gcloud auth login did not complete' }
        } else {
            $o = Join-Path $PSScriptRoot 'oauth-login.ps1'
            [Console]::Error.WriteLine("gcp-cli-connect: container $ContainerName is ready but not logged in, and there is no console here.")
            [Console]::Error.WriteLine("  1) & '$o' -Action Start -ContainerName $ContainerName      (prints the login URL for the user)")
            [Console]::Error.WriteLine("  2) the USER runs in their own terminal: & '$o' -Action Complete -ContainerName $ContainerName      (prompts for the code; never ask for it in chat)")
            [Console]::Error.WriteLine('  3) run connect.ps1 again without -UseOAuthLogin')
            exit 5
        }
    } else {
        Stop-Connect "container $ContainerName is not authenticated: give -ServiceAccountKeyPath or -UseOAuthLogin"
    }
}

$acct = Get-ActiveAccount
if (-not $acct) { Stop-Connect "no active gcloud account in $ContainerName" }
if ($ExpectedAccount -and $acct -ne $ExpectedAccount) {
    # Drop the unexpected identity so a later call cannot use it by accident.
    if ($needAuth) { $null = docker exec $ContainerName gcloud auth revoke --all --quiet 2>$null }
    Stop-Connect "container $ContainerName is authenticated as $acct, expected $ExpectedAccount. Refusing to continue."
}
if ($QuotaProject) {
    $null = docker exec $ContainerName gcloud config set billing/quota_project $QuotaProject --quiet 2>$null
    if ($LASTEXITCODE -ne 0) { Stop-Connect "could not set quota project $QuotaProject" }
}
# A token request proves the credential works. The token is discarded, never printed.
docker exec $ContainerName sh -c 'gcloud auth print-access-token >/dev/null 2>&1'
if ($LASTEXITCODE -ne 0) {
    Stop-Connect "the credential of $acct does not work (expired login: authenticate again with -Rotate; deleted key: use a new key)"
}
"identity: $acct"
