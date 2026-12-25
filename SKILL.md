---
name: gcp-cli-connect
description: >
  Layer 1 base skill: generic, client-and-project-agnostic mechanics for a
  long-running `google-cloud-cli` Docker daemon container (`sleep infinity`,
  reused across calls) running any gcloud-family command (`gcloud`, `bq`,
  `gsutil`) against any GCP org/project. Callers supply a container name,
  optional data mounts, and exactly one auth method (never both): a
  service-account key path (default) or interactive OAuth `gcloud auth login
  --no-launch-browser` (prints a URL for the user's browser). Handles
  container create/reuse, auth once per container (created with `--rm`, so
  credentials are discarded when it stops), `docker exec` running, and an
  optional concurrency-slot semaphore. Works on Windows hosts (PowerShell)
  and macOS hosts (bash/zsh). Other skills (Layer 2, one per client, e.g.
  `acme-gcp-connect`) delegate here and layer client-specific container
  names/mounts on top. Trigger for "spin up a GCP docker connector", "create
  a gcloud daemon container", "set up a GCP CLI container for client X", or
  "connect to GCP with my own Google login instead of a service account".
argument-hint: "[ServiceAccountKeyPath XOR UseOAuthLogin, ContainerName, optional DataMountPoints]"
license: MIT
---

# GCP CLI Connect (Layer 1 — base mechanics)

This is the reusable, credential-and-project-agnostic base layer for talking
to Google Cloud through a single long-running
`gcr.io/google.com/cloudsdktool/google-cloud-cli:slim` Docker **daemon
container**, instead of spinning up a fresh container per command. It does
not know which client, GCP organization/project, or credential to use —
callers (Layer 2 skills, one per client/company) always supply:

1. **Exactly one** authentication method — never both at once:
   - `ServiceAccountKeyPath` (first/default option) — path to a
     service-account JSON key file readable by the current user (e.g. an env
     var like `$env:ADC` on Windows / `$ADC` on macOS, or a client-specific
     variable). Non-interactive,
     preferred for automated/unattended use.
   - `UseOAuthLogin` (second option) — a switch requesting interactive OAuth
     user login instead, via `gcloud auth login --no-launch-browser` inside
     the container. The container has no browser, so this prints a URL the
     user must open themselves, authorize, and paste the resulting
     verification code back into the terminal. Use only when the caller/user
     explicitly wants to authenticate as their own Google identity rather
     than a service account.
2. `ContainerName` — a name for the daemon container, **chosen by the
   caller** so different clients/companies never share a container.
3. `DataMountPoints` — optional array of `{Host, Container}` bind-mount pairs
   for scratch files, query files, or other data the container needs to read
   or write (beyond the read-only key-file mount, which is only added when
   using `ServiceAccountKeyPath`).

**Isolation rule:** because a docker container bakes in one activated
identity (service account or OAuth user), never reuse the same
`ContainerName` (or its data mount dirs) across different clients/GCP
organizations. Each client/company gets its own container name and its own
host-side mount directories so credentials, data, and lock files never mix.

## Host platform (Windows or macOS)

Everything that happens **inside** the container is identical on every host.
Only the host-side shell differs, so each step below ships two equivalent
snippets — use the one for the host you are running on, never mix them:

| | Windows | macOS |
|---|---|---|
| Shell | PowerShell | bash or zsh (snippets work in both; macOS bash is 3.2) |
| OAuth helper | `scripts\oauth-login.ps1` | `scripts/oauth-login.sh` |
| Temp base dir | `$env:TEMP` | `${TMPDIR:-/tmp}` (strip the trailing `/`) |
| Skill directory | `$env:USERPROFILE\.claude\skills\gcp-cli-connect` | `$HOME/.claude/skills/gcp-cli-connect` |

macOS-specific notes:

- Docker Desktop (or another Docker runtime such as Colima/OrbStack) must be
  running; the `docker` CLI alone is not enough.
- Bind-mount sources (the key file and every `DataMountPoints` host dir) must
  be absolute paths inside a location the Docker runtime shares with its VM.
  Docker Desktop shares `/Users`, `/Volumes`, `/private`, `/tmp` and
  `/var/folders` by default, which covers `$HOME` and `$TMPDIR`. A path
  outside the shared list fails with "Mounts denied" — report it and ask the
  user; don't change Docker's settings.
- In zsh, never name a variable `path` or `status` (they are special); the
  snippets below avoid both.
- On Apple Silicon, if Docker reports that the image has no matching
  `linux/arm64` manifest, add `--platform linux/amd64` to `docker run`
  (runs under emulation).

The macOS snippets also work unchanged on a Linux host.

## Prerequisites (check once, don't repeat every call)

- Docker must be available and its daemon running (`docker info`).
- Exactly one of the two auth methods must be chosen before Step 1:
  - If using `ServiceAccountKeyPath`, it must point to a valid, readable
    service-account JSON key file.
  - If using `UseOAuthLogin`, confirm with the caller/user that interactive
    browser authorization is acceptable (a human must be available to open
    the printed URL and complete the consent flow).
  - If both are supplied, or neither is supplied, stop and ask the caller to
    pick one — do not guess.

## Step 1 — Ensure the daemon container is running (idempotent)

Run this before every command; it's cheap if the container already exists.

**Windows (PowerShell):**

```powershell
# Inputs supplied by the caller — choose EXACTLY ONE of these two auth
# methods and leave the other unset/$false:
$ServiceAccountKeyPath = "<path to key.json>"   # option 1 (default), OR...
$UseOAuthLogin = $false                          # option 2 (set $true to use it)

if ($ServiceAccountKeyPath -and $UseOAuthLogin) {
    throw "Choose ServiceAccountKeyPath OR UseOAuthLogin, not both."
}
if (-not $ServiceAccountKeyPath -and -not $UseOAuthLogin) {
    throw "Provide ServiceAccountKeyPath OR set UseOAuthLogin — one is required."
}

$ContainerName = "<container name, unique per client>"
$DataMountPoints = @(
    # zero or more of these, e.g.:
    @{ Host = "$env:TEMP\<client>-data"; Container = "/data" }
)

$mountArgs = @()
if ($ServiceAccountKeyPath) {
    $mountArgs += @("--mount", "type=bind,source=$ServiceAccountKeyPath,target=/tmp/key.json,readonly")
}
foreach ($m in $DataMountPoints) {
    New-Item -ItemType Directory -Path $m.Host -Force | Out-Null
    $mountArgs += @("--mount", "type=bind,source=$($m.Host),target=$($m.Container)")
}

$null = docker inspect -f "{{.State.Running}}" $ContainerName 2>$null
if ($LASTEXITCODE -ne 0) {
    # Container doesn't exist (first use, or it was stopped and `--rm`
    # removed it together with its credentials) — create it and authenticate.
    docker run --rm -d --name $ContainerName @mountArgs `
      gcr.io/google.com/cloudsdktool/google-cloud-cli:slim `
      sleep infinity

    if ($ServiceAccountKeyPath) {
        docker exec $ContainerName gcloud auth activate-service-account --key-file=/tmp/key.json --quiet
    } else {
        # OAuth path — see "## Authorization (OAuth login)" below. Do NOT use
        # `docker exec -it $ContainerName gcloud auth login --no-launch-browser`
        # here: there is no real TTY available in this environment, so `-it`
        # fails outright, and naive non-TTY workarounds silently hang/buffer.
        # Use scripts\oauth-login.ps1 (shipped with this skill) instead.
    }
}
# else: the container is already running and authenticated — reuse it.
```

**macOS (bash/zsh):**

```bash
# Inputs supplied by the caller — choose EXACTLY ONE of these two auth
# methods and leave the other empty/false:
SERVICE_ACCOUNT_KEY_PATH="<absolute path to key.json>"   # option 1 (default), OR...
USE_OAUTH_LOGIN=false                                    # option 2 (set to true to use it)

if [ -n "$SERVICE_ACCOUNT_KEY_PATH" ] && [ "$USE_OAUTH_LOGIN" = true ]; then
    echo "Choose SERVICE_ACCOUNT_KEY_PATH OR USE_OAUTH_LOGIN, not both." >&2; exit 1
fi
if [ -z "$SERVICE_ACCOUNT_KEY_PATH" ] && [ "$USE_OAUTH_LOGIN" != true ]; then
    echo "Provide SERVICE_ACCOUNT_KEY_PATH OR set USE_OAUTH_LOGIN — one is required." >&2; exit 1
fi

CONTAINER_NAME="<container name, unique per client>"
TMP_BASE="${TMPDIR:-/tmp}"; TMP_BASE="${TMP_BASE%/}"
# zero or more "host_dir:container_dir" pairs, e.g.:
DATA_MOUNT_POINTS=( "$TMP_BASE/<client>-data:/data" )

mount_args=()
if [ -n "$SERVICE_ACCOUNT_KEY_PATH" ]; then
    mount_args+=( --mount "type=bind,source=$SERVICE_ACCOUNT_KEY_PATH,target=/tmp/key.json,readonly" )
fi
for m in "${DATA_MOUNT_POINTS[@]}"; do
    host_dir="${m%%:*}"; container_dir="${m#*:}"
    mkdir -p "$host_dir"
    mount_args+=( --mount "type=bind,source=$host_dir,target=$container_dir" )
done

if ! docker inspect -f '{{.State.Running}}' "$CONTAINER_NAME" >/dev/null 2>&1; then
    # Container doesn't exist (first use, or it was stopped and `--rm`
    # removed it together with its credentials) — create it and authenticate.
    docker run --rm -d --name "$CONTAINER_NAME" "${mount_args[@]}" \
      gcr.io/google.com/cloudsdktool/google-cloud-cli:slim \
      sleep infinity

    if [ -n "$SERVICE_ACCOUNT_KEY_PATH" ]; then
        docker exec "$CONTAINER_NAME" gcloud auth activate-service-account --key-file=/tmp/key.json --quiet
    fi
    # else: OAuth path — see "## Authorization (OAuth login)" below and use
    # scripts/oauth-login.sh; never `docker exec -it ... gcloud auth login`.
fi
# else: the container is already running and authenticated — reuse it.
```

**Credentials are ephemeral by design.** The container is created with
`--rm`, so the activated identity (service-account activation or OAuth
login) lives only in the running container's filesystem. Stopping the
container, restarting Docker, or rebooting the host removes the container
and its credentials with it; nothing is left behind in a stopped container
or a volume. There is no "stopped" state to restart: the next call finds no
container, creates a fresh one, and authenticates again — automatically
with `ServiceAccountKeyPath`, or by repeating the interactive flow with
`UseOAuthLogin`. Never drop `--rm`, and never mount a host directory or
volume over `/root/.config/gcloud` to make the login survive.

`gcloud`, `bq` and `gsutil` all use the container's active gcloud account,
with either auth method — no Application Default Credentials (ADC) are
needed for them, and neither auth path creates any. ADC only matters for
code that runs inside the container through Google client libraries or
third-party tools (e.g. a Python script using `google-cloud-bigquery`):
those do not read the gcloud account. That case is outside this skill — the
helper scripts run a plain `gcloud auth login --no-launch-browser` and do
not set up ADC.

## Authorization (OAuth login)

When the caller chose `UseOAuthLogin`, use the bundled helper script (in
this skill's `scripts` subfolder) — `oauth-login.ps1` on Windows,
`oauth-login.sh` on macOS — to drive `gcloud auth login --no-launch-browser`
inside the container. **Do not** attempt
`docker exec -it $ContainerName gcloud auth login --no-launch-browser`
directly, and do not try to pipe a verification code back through
`docker exec -i` from the host — neither works reliably here:

- `docker exec -it` fails immediately with "cannot attach stdin to a
  TTY-enabled container because stdin is not a terminal" (Windows) or "the
  input device is not a TTY" (macOS) — there's no real TTY to allocate in
  this environment.
- Dropping `-t` and piping stdin from the host (e.g.
  `Get-Content -Wait | docker exec -i ...`, or driving `docker exec -i`
  through a host-side .NET `Process` with redirected stdin/stdout) *looks*
  like it should work, but PowerShell's native pipeline, the docker CLI, and
  gcloud's own Python stdout can all buffer output across that many process
  boundaries. In practice the login URL either never appears, or only shows
  up after gcloud has already crashed on stdin EOF — the interactive
  back-and-forth never actually happens.

Both helper scripts sidestep all of that by doing the back-and-forth
**inside** the container instead of streaming through the host: each creates
a FIFO, opens it read-write (`exec 3<>fifo`, which avoids both the
open-blocks-until-a-writer problem and gcloud later seeing a premature EOF),
starts `gcloud auth login --no-launch-browser` in the background with its
stdin dup'd from that FIFO and stdout/stderr redirected to a plain file, and
polls that file with short-lived `docker exec ... cat` calls. Feeding the
verification code back is just a `docker cp` + `cat > fifo` inside the
container.

**Windows (PowerShell):**

```powershell
$SkillDir = "$env:USERPROFILE\.claude\skills\gcp-cli-connect"

# 1. Start the flow and get the URL (waits up to ~3 min for gcloud to print it):
$url = & "$SkillDir\scripts\oauth-login.ps1" -Action Start -ContainerName $ContainerName

# 2. Show $url to the user and ask them to open it, sign in, and paste back
#    the verification code shown at the end. Never print the code itself to
#    chat/output beyond what the user already typed.

# 3. Complete the login with that code (waits up to ~15s, then cleans up the
#    FIFO/output file inside the container):
& "$SkillDir\scripts\oauth-login.ps1" -Action Complete -ContainerName $ContainerName -Code $verificationCode

# 4. Confirm the active account:
& "$SkillDir\scripts\oauth-login.ps1" -Action Status -ContainerName $ContainerName
```

**macOS (bash/zsh):**

```bash
SKILL_DIR="$HOME/.claude/skills/gcp-cli-connect"

# 1. Start the flow and get the URL (waits up to ~3 min for gcloud to print it):
url_output="$(bash "$SKILL_DIR/scripts/oauth-login.sh" start "$CONTAINER_NAME")"

# 2. Show the URL in $url_output to the user and ask them to open it, sign
#    in, and paste back the verification code shown at the end. Never print
#    the code itself to chat/output beyond what the user already typed.

# 3. Complete the login with that code (waits up to ~15s, then cleans up the
#    FIFO/output file inside the container):
bash "$SKILL_DIR/scripts/oauth-login.sh" complete "$CONTAINER_NAME" "$verification_code"

# 4. Confirm the active account:
bash "$SKILL_DIR/scripts/oauth-login.sh" status "$CONTAINER_NAME"
```

Calling the script through `bash` means it does not need the executable bit.

## Step 2 — Run a gcloud-family command

Same command on both hosts (quote the variable on macOS):

```powershell
docker exec $ContainerName bash -c "<gcloud|bq|gsutil ...>"
```

For anything with multiline content, backticks, or quotes that would break
through `bash -c "..."`, write it to a file inside one of the mounted
`DataMountPoints` directories and pipe it in via stdin instead — this is how
a Layer 2 BigQuery skill would pass SQL text to `bq query`:

**Windows (PowerShell):**

```powershell
$fileName = "cmd_$([guid]::NewGuid().ToString('N')).sql"
$hostPath = Join-Path $DataMountPoints[0].Host $fileName
$containerPath = "$($DataMountPoints[0].Container)/$fileName"
[System.IO.File]::WriteAllText($hostPath, $content, (New-Object System.Text.UTF8Encoding($false)))
try {
    docker exec $ContainerName bash -c "<tool> ... < $containerPath"
} finally {
    Remove-Item $hostPath -ErrorAction SilentlyContinue
}
```

**macOS (bash/zsh):**

```bash
first_mount="${DATA_MOUNT_POINTS[@]:0:1}"          # first "host_dir:container_dir" pair
file_name="cmd_$(uuidgen | tr -d '-' | tr 'A-Z' 'a-z').sql"
host_file="${first_mount%%:*}/$file_name"
container_file="${first_mount#*:}/$file_name"
printf '%s' "$content" > "$host_file"
docker exec "$CONTAINER_NAME" bash -c "<tool> ... < $container_file"
rc=$?
rm -f "$host_file"      # always clean up, even when the command failed
```

## Optional: concurrency-slot semaphore (for shared-container load)

If a caller expects many concurrent invocations against the same daemon
container and wants to cap its own concurrency (e.g. to leave headroom for
manual `docker exec -it` debug shells), use this generic lock-file
semaphore. The caller chooses `LockDir` (unique per client, to avoid
sharing slots across unrelated skills) and `MaxSlots`.

**Windows (PowerShell):**

```powershell
$LockDir = "<e.g. $env:TEMP\<client>-locks>"
$MaxSlots = <e.g. 8>

New-Item -ItemType Directory -Path $LockDir -Force | Out-Null
$slotPath = $null
$slotHandle = $null
$deadline = (Get-Date).AddSeconds(60)

while (-not $slotHandle) {
    for ($i = 1; $i -le $MaxSlots; $i++) {
        $candidate = Join-Path $LockDir "slot-$i.lock"
        if ((Test-Path $candidate) -and ((Get-Item $candidate).LastWriteTime -lt (Get-Date).AddMinutes(-10))) {
            Remove-Item $candidate -ErrorAction SilentlyContinue  # reclaim stale lock
        }
        try {
            $slotHandle = [System.IO.File]::Open($candidate, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
            $slotPath = $candidate
            break
        } catch { }
    }
    if (-not $slotHandle) {
        if ((Get-Date) -gt $deadline) { throw "All $MaxSlots slots for $LockDir are busy. Try again shortly." }
        Start-Sleep -Seconds 2
    }
}

try {
    # ... run the docker exec command(s) here ...
} finally {
    $slotHandle.Close()
    Remove-Item $slotPath -ErrorAction SilentlyContinue
}
```

**macOS (bash/zsh):** same idea; the slot is taken with an atomic
create-if-absent (`noclobber`), since there is no exclusive file handle to
hold.

```bash
LOCK_DIR="<e.g. $TMP_BASE/<client>-locks>"
MAX_SLOTS=8

mkdir -p "$LOCK_DIR"
slot_file=""
deadline=$(( $(date +%s) + 60 ))

while [ -z "$slot_file" ]; do
    i=1
    while [ "$i" -le "$MAX_SLOTS" ]; do
        candidate="$LOCK_DIR/slot-$i.lock"
        find "$candidate" -mmin +10 -delete 2>/dev/null   # reclaim stale lock
        if ( set -o noclobber; : > "$candidate" ) 2>/dev/null; then
            slot_file="$candidate"
            break
        fi
        i=$((i + 1))
    done
    if [ -z "$slot_file" ]; then
        if [ "$(date +%s)" -gt "$deadline" ]; then
            echo "All $MAX_SLOTS slots for $LOCK_DIR are busy. Try again shortly." >&2; exit 1
        fi
        sleep 2
    fi
done

# ... run the docker exec command(s) here ...
rc=$?
rm -f "$slot_file"      # always release the slot, even when the command failed
```

## Manual debug shells (for the user, not the skill)

Because the container is long-lived, the user can attach their own
interactive shell to inspect/debug alongside the skill's automated commands:

```powershell
docker exec -it <ContainerName> bash
```

If a Layer 2 skill uses the concurrency-slot semaphore above, manual shells
are **not** subject to it — that budget only caps the skill's own automated
concurrency, leaving headroom for manual sessions.

## Safety rules

- Never print the contents of the service-account key file or any part of it
  to chat or command output.
- Never print OAuth verification codes, tokens, or `gcloud auth print-access-token`
  output to chat.
- Never mix clients: don't point two different clients' Layer 2 skills at
  the same `ContainerName` or the same host-side mount directories.
- Never supply both `ServiceAccountKeyPath` and `UseOAuthLogin` for the same
  container — pick exactly one auth method and stop to ask if the caller
  didn't specify.
- Always clean up per-call temp files written into a `DataMountPoints`
  directory, and always release any concurrency-slot lock, even on failure
  (use `finally` in PowerShell; in bash/zsh run the cleanup unconditionally
  right after the command instead of chaining it with `&&`).
- Never `docker stop`/`docker rm` a daemon container as part of a routine
  command — it's a shared, long-lived resource, and stopping it deletes it
  and its credentials (`--rm`), forcing a new login. Only recreate it if
  `docker inspect` shows it's genuinely gone. Stop it on purpose only when
  the user wants the credentials discarded.
- If Docker isn't running, `ServiceAccountKeyPath` isn't valid, or the OAuth
  login flow can't complete interactively, report that plainly and ask the
  user rather than guessing.
- Read-only by default for whatever GCP resource is being queried, unless the
  caller/user explicitly asked for a write — this is a mechanics layer, so
  the read/write policy itself is enforced by the Layer 2 skill.

## Contract for higher layers

Any skill that delegates here must supply:
1. **Exactly one** auth method — never both:
   - `ServiceAccountKeyPath` — path to the service-account JSON key file
     (first/default option), or
   - `UseOAuthLogin` — request interactive `gcloud auth login
     --no-launch-browser` instead (second option).
2. `ContainerName` — unique daemon container name for this client/company.
3. `DataMountPoints` — optional array of `{Host, Container}` bind-mount
   pairs (omit if the command needs no extra file exchange).
4. The gcloud-family command(s) to run.
5. Optionally, `LockDir` and `MaxSlots` if it wants the concurrency-slot
   semaphore.

Parameter names are the same on both hosts; the macOS snippets just spell
them in shell style (`CONTAINER_NAME`, `DATA_MOUNT_POINTS` as
`host_dir:container_dir` pairs, etc.). A Layer 2 skill that hard-codes
Windows-only values (`$env:TEMP`, `$env:ADC`, PowerShell snippets) needs its
own macOS equivalents to be usable from a Mac.
