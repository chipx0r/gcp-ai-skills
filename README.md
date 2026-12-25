# gcp-cli-connect

An agent skill (Claude Code `SKILL.md` format) that runs any gcloud-family
command — `gcloud`, `bq`, `gsutil` — against any GCP organization or project
through one long-running Docker container, instead of installing the Google
Cloud SDK on the host or starting a new container per command.

It is a **base layer**: it knows the mechanics, not your clients. It does
not hard-code a project, a credential or a container name. You, or a small
"Layer 2" skill you write per client, supply those.

## What it does

- Creates or reuses a `google-cloud-cli:slim` daemon container
  (`sleep infinity`) and runs commands in it with `docker exec`.
- Authenticates once per container, with exactly one of two methods:
  - a **service-account key file**, mounted read-only (default, unattended);
  - an **interactive OAuth login** as your own Google account. The bundled
    helper scripts drive `gcloud auth login --no-launch-browser` without a
    TTY: the agent shows you a URL and you give back the verification code.
- Keeps credentials **ephemeral**: the container is created with `--rm`, so
  stopping it, or restarting Docker or the host, discards the login.
- Keeps clients **isolated**: one container name and one set of mount
  directories per client, never shared.
- Optionally caps concurrent commands with a lock-file semaphore.
- Works on Windows (PowerShell) and on macOS or Linux (bash/zsh).

## Requirements

- Docker, with its daemon running (Docker Desktop, Colima, OrbStack, …).
- An agent that loads `SKILL.md` skills, such as Claude Code.
- A service-account JSON key file, or a Google account you can sign in with
  from a browser.

## Install

Clone the repository into your personal skills folder. The folder must be
named `gcp-cli-connect`, because the skill looks for its helper scripts
there.

Windows (PowerShell):

```powershell
git clone https://github.com/chipx0r/gcp-cli-connect.git "$env:USERPROFILE\.claude\skills\gcp-cli-connect"
```

macOS or Linux:

```bash
git clone https://github.com/chipx0r/gcp-cli-connect.git "$HOME/.claude/skills/gcp-cli-connect"
```

Start a new agent session afterwards so the skill is picked up. To update,
run `git pull` in that folder.

## Use

Ask the agent for what you need and say which auth method to use, for
example:

- "Set up a GCP CLI container named `acme-gcp` with the service-account key
  at `C:\keys\acme.json` and list the Cloud Run services of project
  `acme-prod`."
- "Connect to GCP with my own Google login instead of a service account and
  run this BigQuery query."

The skill needs:

| Input | Required | Meaning |
|---|---|---|
| `ServiceAccountKeyPath` **or** `UseOAuthLogin` | yes, exactly one | How to authenticate |
| `ContainerName` | yes | Daemon container name, unique per client |
| `DataMountPoints` | no | Host/container folder pairs for query files and other data |
| `LockDir`, `MaxSlots` | no | Enables the concurrency semaphore |

For a client you work with often, write a Layer 2 skill that fixes these
values (container name, mounts, default key path, default project) and
delegates everything else here. The full contract is in the last section of
[SKILL.md](SKILL.md).

## Files

| File | Purpose |
|---|---|
| [SKILL.md](SKILL.md) | The skill: steps, snippets for both hosts, safety rules, contract |
| [scripts/oauth-login.ps1](scripts/oauth-login.ps1) | OAuth login helper for Windows |
| [scripts/oauth-login.sh](scripts/oauth-login.sh) | OAuth login helper for macOS and Linux |

## Security notes

- The skill tells the agent never to print key files, verification codes or
  access tokens.
- A service-account key file is mounted read-only. Activating it stores
  the credential in the container's gcloud config, which is deleted with
  the container.
- The skill persists nothing on the host: no gcloud config volume, no saved
  tokens. To discard a login, stop the container.
- The skill tells the agent to stay read-only unless you explicitly ask for
  a write.

## License

MIT — see [LICENSE.md](LICENSE.md).
