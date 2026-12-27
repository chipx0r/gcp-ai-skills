# Concurrency-slot semaphore

Optional part of the `gcp-cli-connect` skill. Use it only when the caller
supplied `LockDir` and `MaxSlots`; it wraps the `docker exec` call(s) of
Step 2 in `SKILL.md`.

How it works:

- A slot is a lock file `slot-<n>.lock` in `LockDir`, with `n` from 1 to
  `MaxSlots`. A call takes the first free slot.
- Suggested limit: `MaxSlots` of at most 8 per container, and 8 when the
  caller gives no number. Skills that share a container share one `LockDir`
  and therefore one budget of 8.
- If every slot is busy, the call retries every 2 seconds and gives up
  after 60 seconds.
- A lock file older than 10 minutes is treated as stale (left behind by a
  call that died) and is reclaimed.
- `LockDir` must be unique per client, so unrelated skills never share
  slots.
- Always release the slot, even when the command fails.

The macOS snippet uses `$TMP_BASE`, which Step 1 of `SKILL.md` defines.

**Windows (PowerShell):**

```powershell
$LockDir = "<e.g. $env:TEMP\<client>-locks>"
$MaxSlots = 8   # suggested maximum per container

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
MAX_SLOTS=8   # suggested maximum per container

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
