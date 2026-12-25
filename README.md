# gcp-ai-skills

Agent skills (Claude Code `SKILL.md` format) for working with Google Cloud
Platform. Each skill is a self-contained folder under [skills](skills) and
can be installed on its own.

## Skills

| Skill | What it does |
|---|---|
| [gcp-cli-connect](skills/gcp-cli-connect) | Runs any gcloud-family command (`gcloud`, `bq`, `gsutil`) against any GCP organization or project through one long-running Docker container |
| [gcp-asset-graph](skills/gcp-asset-graph) | Builds an offline JSON graph of the assets and IAM policies of an organization, folder or project from Cloud Asset Inventory |

More GCP skills will be added here over time.

## Requirements

- An agent that loads `SKILL.md` skills, such as Claude Code.
- Whatever each skill lists in its own section below.

## Install

Only the folders under [skills](skills) are skills; the rest of the
repository (this README, the license) is not installed.

With the `skills` CLI, pick one skill by name. `-g` installs it in your
personal skills folder instead of the current project:

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect -g
```

To see what the repository offers without installing anything:

```bash
npx skills add chipx0r/gcp-ai-skills --list
```

Or by hand: clone the repository anywhere and copy the skill folder you
want into your personal skills folder. Keep the folder name unchanged,
because a skill looks for its helper scripts there. If an older copy is
already installed, delete it first.

Windows (PowerShell):

```powershell
git clone https://github.com/chipx0r/gcp-ai-skills.git
Copy-Item gcp-ai-skills\skills\gcp-cli-connect "$env:USERPROFILE\.claude\skills\" -Recurse
```

macOS or Linux:

```bash
git clone https://github.com/chipx0r/gcp-ai-skills.git
cp -R gcp-ai-skills/skills/gcp-cli-connect "$HOME/.claude/skills/"
```

Start a new agent session afterwards so the skill is picked up.

## gcp-cli-connect

Runs any gcloud-family command — `gcloud`, `bq`, `gsutil` — against any GCP
organization or project through one long-running Docker container, instead
of installing the Google Cloud SDK on the host or starting a new container
per command.

It is a **base layer**: it knows the mechanics, not your clients. It does
not hard-code a project, a credential or a container name. You, or a small
"Layer 2" skill you write per client, supply those.

### What it does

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

### Requirements

- Docker, with its daemon running (Docker Desktop, Colima, OrbStack, …).
- A service-account JSON key file, or a Google account you can sign in with
  from a browser.

### Use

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
[SKILL.md](skills/gcp-cli-connect/SKILL.md).

### Files

All under [skills/gcp-cli-connect](skills/gcp-cli-connect):

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-cli-connect/SKILL.md) | The skill: steps, snippets for both hosts, safety rules, contract |
| [references/concurrency-semaphore.md](skills/gcp-cli-connect/references/concurrency-semaphore.md) | Optional lock-file semaphore, read only when it is used |
| [scripts/oauth-login.ps1](skills/gcp-cli-connect/scripts/oauth-login.ps1) | OAuth login helper for Windows |
| [scripts/oauth-login.sh](skills/gcp-cli-connect/scripts/oauth-login.sh) | OAuth login helper for macOS and Linux |

### Security notes

- The skill tells the agent never to print key files, verification codes or
  access tokens.
- A service-account key file is mounted read-only. Activating it stores
  the credential in the container's gcloud config, which is deleted with
  the container.
- The skill persists nothing on the host: no gcloud config volume, no saved
  tokens. To discard a login, stop the container.
- The skill tells the agent to stay read-only unless you explicitly ask for
  a write.

## gcp-asset-graph

Takes a Cloud Asset Inventory snapshot of one organization, folder or
project and turns it into a single JSON graph. Once built, the graph can be
queried offline, with no GCP credentials, and compared between dates.

It is a **Layer 2** skill: it uses `gcp-cli-connect` for the container and
adds the extraction commands and a normalizer script.

### What it does

- Extracts resources and IAM policies with read-only `gcloud asset list`
  into a folder mounted in the container. For very large scopes it can use
  `gcloud asset export` to a bucket you name, only if you ask for it.
- Runs `build_graph.py` inside the container, with the Python that gcloud
  bundles (standard library only), to write two files:
  - `grafo_maestro_auditado.json`: one node per asset, with its normalized
    configuration and the IAM bindings set directly on it. The first
    element is a header with the generation date, the scope and the
    SHA-256 of the extraction files.
  - `analisis_cruce_service_accounts.json`: for each service account, its
    user-managed keys and every role it holds on any resource.
- Never stores secret values: instance metadata is reduced to key names and
  known security flags, and no key material is kept.
- Checks that the IAM extraction is complete and exits with code 3 when an
  active project came without a policy.

### Requirements

- The `gcp-cli-connect` skill, installed next to this one.
- An identity with `roles/cloudasset.viewer` on the scope.
- Optional: the `gcp-security-audit` skill, whose wrapper keeps a
  timestamped log of every command. It is not in this repository yet;
  without it the skill still works, with no command log, and says so.

### Install

```bash
npx skills add chipx0r/gcp-ai-skills --skill gcp-cli-connect --skill gcp-asset-graph -g
```

### Use

Ask the agent, for example:

- "Build the GCP asset graph of folder `123456789` with the service-account
  key at `C:\keys\acme.json`, and save it under `C:\cases\acme`."
- "Construye el grafo maestro de la organización `123456789` con mi login
  de Google."

### Files

All under [skills/gcp-asset-graph](skills/gcp-asset-graph):

| File | Purpose |
|---|---|
| [SKILL.md](skills/gcp-asset-graph/SKILL.md) | The skill: inputs, extraction and build steps, output format, safety rules |
| [scripts/build_graph.py](skills/gcp-asset-graph/scripts/build_graph.py) | Normalizer that builds the graph and the service-account cross-reference |
| [asset-types.txt](skills/gcp-asset-graph/asset-types.txt) | Default asset types to extract, one per line |

The script's messages and the output file names are in Spanish.

## License

MIT — see [LICENSE.md](LICENSE.md).
