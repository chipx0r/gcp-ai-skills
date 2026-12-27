#!/bin/bash
#
# oauth-login.sh — macOS/Linux counterpart of oauth-login.ps1.
#
# Drives an interactive `gcloud auth login --no-launch-browser` flow inside a
# gcp-cli-connect daemon container, without needing a real TTY.
#
# `docker exec -it` fails when there is no terminal attached ("the input
# device is not a TTY"), which is the normal situation when an agent runs the
# command. So everything happens INSIDE the container instead of streaming
# through the host:
#   1. Create a FIFO and open it read-write on an fd (`exec 3<>fifo`) before
#      starting gcloud. Opening a FIFO read-only blocks until a writer
#      connects; opening it read-write avoids that AND stops gcloud's read()
#      from seeing a premature EOF later.
#   2. Start `gcloud auth login --no-launch-browser` in the background with
#      stdin dup'd from that fd and stdout/stderr redirected to a plain file
#      (PYTHONUNBUFFERED=1 avoids Python block-buffering that file).
#   3. Poll that file with short-lived `docker exec ... cat` calls until the
#      login URL shows up.
#   4. Once the user supplies the verification code, `docker cp` it into the
#      container and cat it into the FIFO to unblock gcloud, then poll the
#      same output file for the final result.
#
# Usage:
#   oauth-login.sh start    <ContainerName>          # prints gcloud output with the login URL (waits up to ~3 min)
#   oauth-login.sh complete <ContainerName>          # prompts for the code with hidden input (or reads one line from stdin
#                                                    # when there is no terminal), prints the result (waits up to ~15s)
#   oauth-login.sh status   <ContainerName>          # gcloud auth list
#
# `complete` is run by the user in their own terminal. An agent never asks the
# user for the code and never passes it. A 3rd argument with the code is still
# accepted for a person's own scripts, but it lands in the process list and the
# shell history.
#
# Example:
#   ./oauth-login.sh start acme-gcp
#   # show the URL to the user; the user then runs this in their own terminal
#   # and types the code at the hidden prompt:
#   ./oauth-login.sh complete acme-gcp
#   ./oauth-login.sh status acme-gcp

action="${1:-}"
container="${2:-}"
code="${3:-}"

fifo_path="/tmp/oauth_fifo"
out_path="/tmp/oauth_url.txt"

if [ -z "$action" ] || [ -z "$container" ]; then
    echo "Usage: $0 start|complete|status <ContainerName> [<Code>]" >&2
    exit 2
fi

case "$action" in
    start|Start)
        docker exec "$container" bash -c '
            set -e
            rm -f /tmp/oauth_fifo /tmp/oauth_url.txt
            mkfifo /tmp/oauth_fifo
            exec 3<>/tmp/oauth_fifo
            nohup env PYTHONUNBUFFERED=1 gcloud auth login --no-launch-browser <&3 >/tmp/oauth_url.txt 2>&1 &
            disown
        ' >/dev/null || { echo "Could not start the login flow in container '$container'." >&2; exit 1; }

        content=""
        tries=0
        while [ "$tries" -lt 36 ]; do
            sleep 5
            tries=$((tries + 1))
            content="$(docker exec "$container" cat "$out_path" 2>/dev/null)"
            case "$content" in
                *https://accounts.google.com*) break ;;
            esac
        done
        case "$content" in
            *https://accounts.google.com*) printf '%s\n' "$content" ;;
            *) echo "Timed out waiting for the OAuth URL. Last output: $content" >&2; exit 1 ;;
        esac
        ;;

    complete|Complete)
        if [ -z "$code" ]; then
            if [ -t 0 ]; then
                # A person at a terminal: hidden prompt, so the code is not echoed,
                # not in the command line and not in the shell history.
                printf 'Verification code (input hidden): ' >&2
                IFS= read -rs code
                echo >&2
            else
                # No terminal: take one line from stdin (e.g. piped from a password manager).
                IFS= read -r code
            fi
        fi
        if [ -z "$code" ]; then
            echo "No verification code. The user must run this in their own terminal (it prompts for the code); an agent must not ask for the code or pass it." >&2
            exit 2
        fi

        tmp_local="$(mktemp)" || exit 1
        trap 'rm -f "$tmp_local"' EXIT
        printf '%s\n' "$code" > "$tmp_local"
        docker cp "$tmp_local" "${container}:/tmp/code.txt" >/dev/null || exit 1
        rm -f "$tmp_local"

        docker exec "$container" bash -c "cat /tmp/code.txt > $fifo_path; rm -f /tmp/code.txt" >/dev/null

        result=""
        tries=0
        while [ "$tries" -lt 5 ]; do
            sleep 3
            tries=$((tries + 1))
            result="$(docker exec "$container" cat "$out_path" 2>/dev/null)"
            case "$result" in
                *"You are now logged in"*|*ERROR*) break ;;
            esac
        done
        docker exec "$container" bash -c "rm -f $fifo_path $out_path" >/dev/null
        printf '%s\n' "$result"
        ;;

    status|Status)
        docker exec "$container" gcloud auth list
        ;;

    *)
        echo "Unknown action '$action'. Use start, complete or status." >&2
        exit 2
        ;;
esac
