#!/usr/bin/env bash
# gcp-cli-connect, Step 1 as one script for Linux and macOS (bash 3.2 or later).
# Windows counterpart: connect.ps1 (same contract).
#
# Ensures the long-running gcloud daemon container exists and is authenticated
# with EXACTLY ONE method. Idempotent: cheap when the container is already up.
#
# Usage:
#   connect.sh --container NAME [--sa-key FILE | --oauth]
#              [--expected-account EMAIL] [--quota-project ID]
#              [--mount HOST_DIR:CONTAINER_DIR]... [--rotate]
#
#   --container         ContainerName, unique per client/scope.
#   --sa-key FILE       ServiceAccountKeyPath: service-account JSON key.
#   --oauth             UseOAuthLogin: `gcloud auth login --no-launch-browser`.
#                       With a terminal it runs interactively. Without one (an
#                       agent) it exits 5: finish the login with oauth-login.sh
#                       and call connect.sh again without an auth flag.
#   --expected-account  abort if the active gcloud account is a different one.
#   --quota-project     quota project for APIs that need one with user
#                       credentials (Asset Inventory, SCC, Recommender).
#   --mount             DataMountPoints entry; the host dir is created (mode
#                       700). Only applied when the container is created.
#   --rotate            authenticate again in an existing container.
#   Image: $GCLOUD_IMAGE, default gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
#
# --sa-key/--oauth are only needed when the container is new, has no active
# account, or with --rotate.
#
# Output: one line "identity: <account>". Exit 1 on failure, 5 when the OAuth
# login still has to be completed with oauth-login.sh.
#
# The key file is bind-mounted read-only at /tmp/key.json when the container is
# created and activated from there; it is never copied, never printed and never
# passed as an argument. A container created without the key (or with another
# one) has to be stopped and created again to use it: mounts cannot be added
# later. The host's ~/.config/gcloud is never mounted. The container runs
# with --rm, so its credentials disappear when it stops.
set -euo pipefail

die() { echo "gcp-cli-connect: ERROR: $*" >&2; exit 1; }

CONTAINER="" SA_KEY="" OAUTH=0 EXPECTED="" QUOTA="" ROTATE=0
IMAGE="${GCLOUD_IMAGE:-gcr.io/google.com/cloudsdktool/google-cloud-cli:slim}"
MOUNTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --container)        CONTAINER="${2:-}"; shift 2 ;;
    --sa-key)           SA_KEY="${2:-}"; shift 2 ;;
    --oauth)            OAUTH=1; shift ;;
    --expected-account) EXPECTED="${2:-}"; shift 2 ;;
    --quota-project)    QUOTA="${2:-}"; shift 2 ;;
    --mount)            MOUNTS+=("${2:-}"); shift 2 ;;
    --rotate)           ROTATE=1; shift ;;
    -h|--help)          sed -n '2,37p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ "$CONTAINER" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]+$ ]] || die "--container missing or invalid"
if [ -n "$EXPECTED" ]; then
  [[ "$EXPECTED" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$ ]] || die "--expected-account must be an e-mail"
fi
if [ -n "$QUOTA" ]; then
  [[ "$QUOTA" =~ ^[a-z][a-z0-9.:-]{4,61}[a-z0-9]$ ]] || die "--quota-project is not a valid project id"
fi
if [ -n "$SA_KEY" ] && [ "$OAUTH" -eq 1 ]; then die "give exactly one auth method: --sa-key or --oauth"; fi
case "$SA_KEY" in *.p12) die "P12 keys are not supported; use a JSON key" ;; esac
if [ -n "$SA_KEY" ]; then   # checked before any container is created
  [ -r "$SA_KEY" ] || die "cannot read $SA_KEY"
  mode=$(stat -c %a "$SA_KEY" 2>/dev/null || stat -f %Lp "$SA_KEY")   # GNU stat, then BSD/macOS stat
  [[ "$mode" =~ ^[0-7]00$ ]] || die "$SA_KEY is readable by other users (mode $mode); run: chmod 600 $SA_KEY"
fi
command -v docker >/dev/null || die "docker is not installed"
docker info >/dev/null 2>&1 || die "cannot reach the Docker daemon (is it running? on Linux, is this user in the 'docker' group?)"

mount_args=()
if [ -n "$SA_KEY" ]; then
  key_abs="$(cd "$(dirname "$SA_KEY")" && pwd)/$(basename "$SA_KEY")"
  mount_args+=(--mount "type=bind,source=$key_abs,target=/tmp/key.json,readonly")
fi
for m in "${MOUNTS[@]+"${MOUNTS[@]}"}"; do
  host="${m%%:*}"; ctr="${m#*:}"
  if [ -z "$host" ] || [ -z "$ctr" ] || [ "$host" = "$m" ]; then die "--mount must be HOST_DIR:CONTAINER_DIR"; fi
  mkdir -p "$host"; chmod 700 "$host"
  mount_args+=(--mount "type=bind,source=$(cd "$host" && pwd),target=$ctr")
done

need_auth=$ROTATE
if ! docker inspect -f '{{.State.Running}}' "$CONTAINER" >/dev/null 2>&1; then
  # First use, or the container was stopped and --rm removed it with its credentials.
  docker run --rm -d --name "$CONTAINER" "${mount_args[@]+"${mount_args[@]}"}" "$IMAGE" sleep infinity >/dev/null ||
    die "could not start the container $CONTAINER from $IMAGE"
  need_auth=1
fi
active() { docker exec "$CONTAINER" gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -1; }
if [ "$need_auth" -eq 0 ] && [ -z "$(active)" ]; then need_auth=1; fi

if [ "$need_auth" -eq 1 ]; then
  if [ -n "$SA_KEY" ]; then
    docker exec "$CONTAINER" test -r /tmp/key.json ||
      die "container $CONTAINER was created without a key mounted at /tmp/key.json. Mounts cannot be added to a running container: stop it (docker stop $CONTAINER) and run this again."
    docker exec "$CONTAINER" sh -c 'gcloud auth activate-service-account --key-file=/tmp/key.json --quiet >/dev/null 2>&1' ||
      die "gcloud rejected $SA_KEY (not a service-account JSON key, or the key or its account was disabled or deleted)"
  elif [ "$OAUTH" -eq 1 ]; then
    if [ -t 0 ] && [ -t 1 ]; then
      docker exec -it "$CONTAINER" gcloud auth login --no-launch-browser || die "gcloud auth login did not complete"
    else
      here="$(cd "$(dirname "$0")" && pwd)"
      echo "gcp-cli-connect: container $CONTAINER is ready but not logged in, and there is no terminal here." >&2
      echo "  1) bash $here/oauth-login.sh start $CONTAINER      (prints the login URL for the user)" >&2
      echo "  2) the USER runs in their own terminal: bash $here/oauth-login.sh complete $CONTAINER   (prompts for the code; never ask for it in chat)" >&2
      echo "  3) run connect.sh again without --oauth" >&2
      exit 5
    fi
  else
    die "container $CONTAINER is not authenticated: give --sa-key FILE or --oauth"
  fi
fi

acct=$(active)
[ -n "$acct" ] || die "no active gcloud account in $CONTAINER"
if [ -n "$EXPECTED" ] && [ "$acct" != "$EXPECTED" ]; then
  # Drop the unexpected identity so a later call cannot use it by accident.
  if [ "$need_auth" -eq 1 ]; then docker exec "$CONTAINER" gcloud auth revoke --all --quiet >/dev/null 2>&1 || true; fi
  die "container $CONTAINER is authenticated as $acct, expected $EXPECTED. Refusing to continue."
fi
if [ -n "$QUOTA" ]; then
  docker exec "$CONTAINER" gcloud config set billing/quota_project "$QUOTA" --quiet >/dev/null 2>&1 ||
    die "could not set quota project $QUOTA"
fi
# A token request proves the credential works. The token is discarded, never printed.
docker exec "$CONTAINER" sh -c 'gcloud auth print-access-token >/dev/null 2>&1' ||
  die "the credential of $acct does not work (expired login: authenticate again with --rotate; deleted key: use a new key)"
echo "identity: $acct"
