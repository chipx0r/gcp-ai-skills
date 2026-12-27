<#
.SYNOPSIS
  Drives an interactive `gcloud auth login --no-launch-browser` flow inside a
  gcp-cli-connect daemon container, without needing a real TTY.

.DESCRIPTION
  `docker exec -it` fails in this environment ("cannot attach stdin to a
  TTY-enabled container because stdin is not a terminal"), and naively piping
  stdin from the host (`Get-Content -Wait | docker exec -i ...`, or driving
  `docker exec -i` through a host-side .NET Process with redirected
  stdin/stdout) does not reliably work either: PowerShell's native pipeline,
  the docker CLI, and gcloud's own Python stdout can all buffer output across
  process boundaries in this environment, so the login URL either never
  appears or only shows up after the process has already crashed on EOF.

  The reliable fix is to do everything INSIDE the container instead of
  streaming through the host:
    1. Create a FIFO and open it read-write on an fd (`exec 3<>fifo`) before
       starting gcloud. Opening a FIFO for read-only blocks until a writer
       connects, and a plain background `< fifo` redirect would hang the
       whole launch — opening read-write avoids that AND stops gcloud's own
       read() from seeing EOF later (a lone O_RDWR fd counts as its own
       writer reference).
    2. Start `gcloud auth login --no-launch-browser` in the background with
       its stdin dup'd from that fd and stdout/stderr redirected to a plain
       file (`PYTHONUNBUFFERED=1` avoids Python block-buffering that file).
    3. Poll that file with simple, short-lived `docker exec ... cat` calls
       (each one is fast and self-contained, so there's no long-lived stream
       to buffer) until the login URL shows up.
    4. Once the user supplies the verification code from their browser,
       `docker cp` it into the container and cat it into the FIFO to unblock
       gcloud's read, then poll the same output file for the final result.

.PARAMETER Action
  Start   - launches the login flow in ContainerName and returns the login
            URL once gcloud has printed it (waits up to ~3 min, polling
            every 5s).
  Complete- feeds a verification Code back to the waiting gcloud process and
            returns the final result (waits up to ~15s, polling every 3s),
            then cleans up the
            FIFO/output file inside the container.
  Status  - runs `gcloud auth list` in the container to show the active
            account.

.PARAMETER ContainerName
  Name of the running gcp-cli-connect daemon container.

.PARAMETER Code
  Optional, only for -Action Complete, and only for a person's own scripts.
  Leave it out: Complete then prompts for the code with hidden input (or
  reads one line from stdin when there is no console). An agent never asks
  the user for the code and never passes it here: the user runs Complete in
  their own terminal.

.EXAMPLE
  $url = & .\oauth-login.ps1 -Action Start -ContainerName acme-gcp
  # show $url to the user; the user then runs this in their own terminal and
  # types the code at the hidden prompt:
  & .\oauth-login.ps1 -Action Complete -ContainerName acme-gcp
  & .\oauth-login.ps1 -Action Status -ContainerName acme-gcp
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Start", "Complete", "Status")]
    [string]$Action,

    [Parameter(Mandatory = $true)]
    [string]$ContainerName,

    [string]$Code
)

$fifoPath   = "/tmp/oauth_fifo"
$outPath    = "/tmp/oauth_url.txt"
$scriptPath = "/tmp/start-oauth.sh"

switch ($Action) {
    "Start" {
        $bashScript = @'
#!/bin/bash
set -e
rm -f /tmp/oauth_fifo /tmp/oauth_url.txt
mkfifo /tmp/oauth_fifo
exec 3<>/tmp/oauth_fifo
nohup env PYTHONUNBUFFERED=1 gcloud auth login --no-launch-browser <&3 >/tmp/oauth_url.txt 2>&1 &
disown
echo STARTED
'@
        $tmpLocal = [System.IO.Path]::GetTempFileName()
        # Force LF line endings — bash chokes on CRLF in a shebang script.
        [System.IO.File]::WriteAllText($tmpLocal, ($bashScript -replace "`r`n", "`n"))
        try {
            docker cp $tmpLocal "${ContainerName}:$scriptPath" | Out-Null
        } finally {
            Remove-Item $tmpLocal -ErrorAction SilentlyContinue
        }
        docker exec $ContainerName bash -c "chmod +x $scriptPath; $scriptPath" | Out-Null

        $deadline = (Get-Date).AddSeconds(180)
        $content = ""
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 5
            # Join lines: -notmatch on an array filters elements and is truthy even when the URL is present.
            $content = (docker exec $ContainerName cat $outPath 2>$null) -join "`n"
            if ($content -match "https://accounts.google.com") { break }
        }
        if ($content -notmatch "https://accounts.google.com") {
            throw "Timed out waiting for the OAuth URL. Last output: $content"
        }
        Write-Output $content
    }
    "Complete" {
        if (-not $Code) {
            if ([Console]::IsInputRedirected) {
                # No console: take one line from stdin (e.g. piped from a password manager).
                $Code = [Console]::In.ReadLine()
            } else {
                # A person at a terminal: hidden prompt, so the code is not echoed,
                # not in the command line and not in the shell history.
                $secure = Read-Host -AsSecureString "Verification code (input hidden)"
                $Code = (New-Object System.Net.NetworkCredential('', $secure)).Password
            }
        }
        if ($Code) { $Code = $Code.Trim() }
        if (-not $Code) {
            throw "No verification code. The user must run this in their own terminal (it prompts for the code); an agent must not ask for the code or pass it."
        }
        $tmpLocal = [System.IO.Path]::GetTempFileName()
        try {
            [System.IO.File]::WriteAllText($tmpLocal, "$Code`n")
            docker cp $tmpLocal "${ContainerName}:/tmp/code.txt" | Out-Null
        } finally {
            Remove-Item $tmpLocal -ErrorAction SilentlyContinue
        }
        docker exec $ContainerName bash -c "cat /tmp/code.txt > $fifoPath; rm -f /tmp/code.txt" | Out-Null

        # Poll every 3s, up to ~15s, until gcloud reports success or an error.
        $result = ""
        for ($try = 0; $try -lt 5; $try++) {
            Start-Sleep -Seconds 3
            $result = (docker exec $ContainerName cat $outPath 2>$null) -join "`n"
            if ($result -match "You are now logged in|ERROR") { break }
        }
        docker exec $ContainerName bash -c "rm -f $fifoPath $outPath $scriptPath" | Out-Null
        Write-Output $result
    }
    "Status" {
        docker exec $ContainerName gcloud auth list
    }
}
