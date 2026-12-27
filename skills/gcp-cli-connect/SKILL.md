---
name: gcp-cli-connect
description: >
  Layer 1 base skill: generic, client-and-project-agnostic mechanics for a
  long-running `google-cloud-cli` Docker daemon container (`sleep infinity`,
  reused across calls) running any gcloud-family command (`gcloud`, `bq`,
  `gsutil`) against any GCP org/project. Callers supply a container name,
  optional data mounts, and exactly one auth method: a service-account key
  path (default) or interactive OAuth `gcloud auth login
  --no-launch-browser`. Handles container create/reuse, one-time auth
  (`--rm`: credentials are discarded when it stops), `docker exec` running,
  and an optional concurrency-slot semaphore. Ships `connect.ps1` (Windows,
  PowerShell) and `connect.sh` (macOS and Linux, bash) with the same contract. Other skills (Layer 2, e.g. `acme-gcp-connect`)
  delegate here and layer client-specific container names/mounts on top. Trigger for "spin up a GCP docker connector", "create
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
     user must open themselves, authorize, and then type the resulting
     verification code into their **own terminal** (never into the chat; the
     agent never sees it). Use only when the caller/user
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

## Host platform (Windows, macOS or Linux)

Everything that happens **inside** the container is identical on every host.
Only the host-side shell differs, so each step below ships two equivalent
snippets — use the one for the host you are running on, never mix them:

| | Windows | macOS and Linux |
|---|---|---|
| Shell | PowerShell 7 (`pwsh`) | bash or zsh (snippets work in both; macOS bash is 3.2) |
| Connect script | `scripts\connect.ps1` | `scripts/connect.sh` |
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

Linux-specific notes:

- The user must be able to reach the Docker daemon (member of the `docker`
  group, or rootless Docker).
- Files the container writes into a `DataMountPoints` directory belong to
  root on the host. Read them freely; to delete or change them, do it from
  inside the container (`docker exec <ContainerName> rm ...`) instead of
  using `sudo`.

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

Run the bundled script before every command; it's cheap if the container
already exists. It creates the container when it is missing, authenticates
it once, checks the identity and prints one line, `identity: <account>`.

**Windows (PowerShell 7):**

```powershell
$SkillDir = "$env:USERPROFILE\.claude\skills\gcp-cli-connect"
$ContainerName = "<container name, unique per client>"
$DataMountPoints = @(
    # zero or more of these, e.g.:
    @{ Host = "$env:TEMP\<client>-data"; Container = "/data" }
)
# EXACTLY ONE auth method: -ServiceAccountKeyPath "<path to key.json>"  OR  -UseOAuthLogin
& "$SkillDir\scripts\connect.ps1" -ContainerName $ContainerName `
    -ServiceAccountKeyPath "<path to key.json>" -DataMountPoints $DataMountPoints
```

**macOS / Linux (bash/zsh):**

```bash
SKILL_DIR="$HOME/.claude/skills/gcp-cli-connect"
CONTAINER_NAME="<container name, unique per client>"
TMP_BASE="${TMPDIR:-/tmp}"; TMP_BASE="${TMP_BASE%/}"
# zero or more "host_dir:container_dir" pairs, e.g.:
DATA_MOUNT_POINTS=( "$TMP_BASE/<client>-data:/data" )
# EXACTLY ONE auth method: --sa-key "<absolute path to key.json>"  OR  --oauth
bash "$SKILL_DIR/scripts/connect.sh" --container "$CONTAINER_NAME" \
    --sa-key "<absolute path to key.json>" --mount "${DATA_MOUNT_POINTS[0]}"
```

Calling the script through `bash` means it does not need the executable bit.
Repeat `--mount` for each pair.

| Contract name | `connect.ps1` | `connect.sh` | Notes |
|---|---|---|---|
| `ContainerName` | `-ContainerName` | `--container` | required |
| `ServiceAccountKeyPath` | `-ServiceAccountKeyPath` | `--sa-key` | JSON key; P12 is refused. On macOS/Linux the file must not be readable by other users (`chmod 600`) |
| `UseOAuthLogin` | `-UseOAuthLogin` | `--oauth` | see "Authorization (OAuth login)" |
| `DataMountPoints` | `-DataMountPoints` | `--mount HOST:CONTAINER` | only applied when the container is created; host dirs are created |
| `ExpectedAccount` (optional) | `-ExpectedAccount` | `--expected-account` | stops if the active account is a different one |
| `QuotaProject` (optional) | `-QuotaProject` | `--quota-project` | with OAuth, Cloud Asset Inventory, Security Command Center and Recommender need a quota project |
| — | `-Rotate` | `--rotate` | authenticate again in an existing container |

The auth method is only needed when the container is new, has no active
account, or with rotate: a later call with just the container name reuses
the authenticated container. The image is
`gcr.io/google.com/cloudsdktool/google-cloud-cli:slim`; set the
`GCLOUD_IMAGE` environment variable to use another one.

Exit codes: `0` ready; `1` error (the message says what to fix; report it,
don't work around it); `5` the container is ready but the OAuth login still
has to be completed with the helper of the next section, because there is no
terminal to type the code into (the normal case for an agent).

What the script does with a service-account key: it bind-mounts the file
**read-only** at `/tmp/key.json` when it creates the container and runs
`gcloud auth activate-service-account` from there. The key is never copied,
never passed as an argument and never printed. It then asks gcloud for a
token, discards it, and fails if the credential does not work. Mounts are
fixed when the container is created: to use a key (or a different key, or
other `DataMountPoints`) in a container that already exists, stop it and run
the script again.

The image has no `jq` and, in the `:slim` tag, no `python3` on the PATH. To
run Python inside the container use the one bundled with gcloud:
`PY=$(gcloud info --format="value(basic.python_location)"); "$PY" script.py`.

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

Step 1 with `UseOAuthLogin` creates the container and, when a person runs it
in a real terminal, completes the login right there. An agent has no
terminal: the script exits with code `5` and the login is finished with the
helper below; then run Step 1 again **without** an auth method to check the
identity.

**The verification code never goes through the agent.** Do not ask the user
to paste it in the chat, do not read it from anywhere, and do not put it in
a command or tool call. The agent runs `start` and shows the URL; the
**user** runs `complete` in their own terminal, where the script prompts for
the code with hidden input; the agent then runs `status`. If the user pastes
the code in the chat anyway, do not use it: ask them to run `complete`
themselves.

When the caller chose `UseOAuthLogin`, use the bundled helper script (in
this skill's `scripts` subfolder) — `oauth-login.ps1` on Windows,
`oauth-login.sh` on macOS and Linux — to drive `gcloud auth login --no-launch-browser`
inside the container. **Do not** attempt
`docker exec -it $ContainerName gcloud auth login --no-launch-browser`
directly from the agent, and do not try to drive the login through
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
polls that file with short-lived `docker exec ... cat` calls. `complete`
takes the code from its own hidden prompt and writes it to that FIFO inside
the container.

Alternative with no helper at all: the user runs Step 1 with `UseOAuthLogin`
themselves in their own terminal, which does the whole login there.

**Windows (PowerShell):**

```powershell
$SkillDir = "$env:USERPROFILE\.claude\skills\gcp-cli-connect"

# 1. Start the flow and get the URL (waits up to ~3 min for gcloud to print it):
$url = & "$SkillDir\scripts\oauth-login.ps1" -Action Start -ContainerName $ContainerName

# 2. Show $url to the user and ask them to open it and sign in. Do NOT ask
#    for the verification code shown at the end.

# 3. Give the user this command to run in THEIR OWN terminal (do not run it
#    yourself). It prompts for the code with hidden input, waits up to ~15s
#    and cleans up the FIFO/output file inside the container:
#      & "<SkillDir>\scripts\oauth-login.ps1" -Action Complete -ContainerName <ContainerName>

# 4. When the user says it is done, confirm the active account:
& "$SkillDir\scripts\oauth-login.ps1" -Action Status -ContainerName $ContainerName
```

**macOS / Linux (bash/zsh):**

```bash
SKILL_DIR="$HOME/.claude/skills/gcp-cli-connect"

# 1. Start the flow and get the URL (waits up to ~3 min for gcloud to print it):
url_output="$(bash "$SKILL_DIR/scripts/oauth-login.sh" start "$CONTAINER_NAME")"

# 2. Show the URL in $url_output to the user and ask them to open it and
#    sign in. Do NOT ask for the verification code shown at the end.

# 3. Give the user this command to run in THEIR OWN terminal (do not run it
#    yourself). It prompts for the code with hidden input, waits up to ~15s
#    and cleans up the FIFO/output file inside the container:
#      bash "<SKILL_DIR>/scripts/oauth-login.sh" complete <ContainerName>

# 4. When the user says it is done, confirm the active account:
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
manual `docker exec -it` debug shells), wrap the `docker exec` call(s) in a
lock-file semaphore. The caller chooses `LockDir` (unique per client, to
avoid sharing slots across unrelated skills) and `MaxSlots`.

**Suggested limit: `MaxSlots` of at most 8 per container.** Use 8 when the
caller wants the semaphore but gives no number, and say so if a caller asks
for more: above 8, concurrent gcloud processes in one container mostly add
memory pressure and API rate-limit errors (HTTP 429), not speed. Every skill
that shares a container shares the same `LockDir`, so the 8 slots are one
budget for all of them, not 8 each.

The PowerShell and bash/zsh snippets are in
[references/concurrency-semaphore.md](references/concurrency-semaphore.md).
Read that file only when the caller supplied `LockDir` and `MaxSlots`;
skip it otherwise.

## Manual debug shells (for the user, not the skill)

Because the container is long-lived, the user can attach their own
interactive shell to inspect/debug alongside the skill's automated commands:

```powershell
docker exec -it <ContainerName> bash
```

If a Layer 2 skill uses the concurrency-slot semaphore, manual shells
are **not** subject to it — that budget only caps the skill's own automated
concurrency, leaving headroom for manual sessions.

## Safety rules

- Never print the contents of the service-account key file or any part of it
  to chat or command output.
- Never ask for, read, or pass an OAuth verification code: the user types it
  in their own terminal (`oauth-login` `complete`).
- Never print tokens or `gcloud auth print-access-token` output to chat.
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
   Optionally `ExpectedAccount` and `QuotaProject` (see Step 1).
4. The gcloud-family command(s) to run.
5. Optionally, `LockDir` and `MaxSlots` if it wants the concurrency-slot
   semaphore (suggested limit: at most 8 slots per container).

Parameter names are the same on every host; the macOS/Linux snippets just
spell them in shell style (`CONTAINER_NAME`, `DATA_MOUNT_POINTS` as
`host_dir:container_dir` pairs, etc.). A Layer 2 skill that hard-codes
Windows-only values (`$env:TEMP`, `$env:ADC`, PowerShell snippets) needs its
own macOS/Linux equivalents to be usable from a Mac or a Linux host.
