# Fleet Manager

Fleet Manager runs Ansible maintenance from a Vue UI backed by FastAPI. Select Linux nodes, check readiness, inspect storage and GPUs, preview and install apt updates, clear unused container cache, or reboot in batches. The UI also supports device discovery, Reachy Mini daemon restarts, and bulk user management.

## Features

- **One maintenance workspace:** select devices once, run an action, and follow progress and per-device results on the same page.
- **Storage checks:** capacity of the filesystem containing `/home` and each `/etc/fstab` mount. Missing, inaccessible, optional, manual, and pending automount entries remain visible. Swap is excluded; checks do not mount filesystems or scan directory trees.
- **GPU checks:** NVIDIA GPU utilization and memory, process names, PIDs, effective Linux owners, and available Docker/containerd pod context. Unsupported metrics remain unavailable.
- **APT checks:** refresh package lists and show exact candidate versions on Debian and Ubuntu, without requiring Python APT bindings.
- **Reviewed installs:** one confirmation, exact package versions, a 30-minute check validity window, optional rolling batches, explicit approval for package removals, and no automatic reboots.
- **Container cache cleanup:** unused Docker images and build cache, plus unused images in containerd namespaces through nerdctl. Containers, volumes, and networks are retained. BuildKit cache is cleared when available; skipped components are reported.
- **Clear failures:** individual device errors, persistent activity, safe request retries, and automatic health checks when a previous change may be incomplete.
- **Device inventory and Fleet Help:** connection management, discovery, documentation, and recorded job history remain available.

Other maintenance and account-management operations are no longer exposed through the service. Historical jobs and legacy CLI playbooks remain available.

## Prerequisites

- Docker and Docker Compose
- SSH access from the management host to all managed Linux machines
- A dedicated SSH key loaded into an SSH agent
- An existing Linux SSH account on each managed machine

## Startup

Before the first start, complete [Create the `.env` secrets](#create-the-env-secrets).

If upgrading a stack that used MinIO, follow [Switching from MinIO](#switching-from-minio) before starting. The search indexes need a one-time rebuild.

Use the idempotent startup target for both first-time setup and normal restarts:

```bash
make start
```

It creates or reuses `~/.ssh/fleet-management-key`, creates or reconnects the project-local agent at `.fleet-ssh/agent.sock`, loads exactly that one key, creates the `known_hosts` seed file, starts the Compose stack, waits for it to become healthy, and then syncs `hosts.csv` when that ignored local file exists.

The first key creation prompts for a passphrase. After a host reboot, the first startup prompts to unlock the key if it is passphrase-protected. If `.env` is missing, the command copies `.env.example` and stops so you can fill in the required secrets before rerunning it.

Useful narrower targets are:

```bash
make prepare       # Prepare only the key, agent socket, and known_hosts seed
make repair-ssh    # Restore SSH agent/proxy access without restarting the stack
make enroll-hosts  # Sync hosts.csv into an already-running stack
make status        # Show the dedicated agent's loaded identity
make test          # Repeat the live model endpoint checks in the running containers
make start-existing  # Normal startup and checks using already-built images
```

### Running on a 2 GB Jetson Nano

Use `make start-existing` after a reboot when the local images are current. It
passes `--no-build` to both Compose startup steps, including the SSH proxy.
It still unlocks the dedicated agent, syncs inventory and checks providers.
Use `make start` for the first build and after changing image contents such as
backend or frontend code. The mounted NAT configuration takes effect when
NAT starts. Recreate NAT if it is already running with an older configuration.

For a small controller, start with these settings in `.env` and recreate web.
Two jobs can overlap, with up to two Ansible forks each. Large batches may
take longer. The hourly scan schedule stays enabled.

```dotenv
ANSIBLE_MAX_CONCURRENT_JOBS=2
ANSIBLE_FORKS=2
```

Fleet Help streams chat through NAT. Its separate async job pool uses one
threaded worker plus a cleanup worker in the same process. This avoids
starting eleven Python worker processes with the bundled NAT 1.9 defaults.
Web and NAT limit native math threads and allocator arenas. Compose rotates
container output at three 5 MB files per service. Activity records and job
logs in `fleet-data` have separate storage and remain intact.

Milvus uses warning-level logs and a RocksMQ cache ratio of 0.02. For detailed
diagnostics or the original cache budget, set `MILVUS_LOG_LEVEL=info` or
`MILVUS_ROCKSMQ_CACHE_RATIO=0.06` in `.env` and recreate Milvus during a
maintenance window. Check `docker stats --no-stream`, `free -m` and
`docker system df -v` after startup and under load. Stopped stacks can have
valuable volumes listed as reclaimable. Keep all fleet and index volumes.

### Startup checks

`make start` runs the same checks before reporting ready. Using synthetic inputs and the running containers' settings, `web` verifies an embedding vector (including `EMBED_DIM` when set) and reads a known phrase from an image. `nat` verifies that the reranker ranks the relevant passage first.

Each check reports `PASS`, `FAIL`, or `SKIP`. An empty effective URL skips that endpoint. Both commands run all checks, list failed checks by name at the end, and exit nonzero if any failed. The reranker always runs last. The containers stay up for diagnosis.

Check the terminal output for the individual failure details. These checks run via `docker compose exec`, so their output does not appear in service logs. Run `make test` to repeat them without restarting services or syncing hosts. If NAT restarted during the check, inspect `docker compose logs --since 15m nat milvus etcd` for startup failures. A passing reranker check verifies the model request independently of NAT server readiness.

Host sync is idempotent: matching existing devices are skipped. A new SSH device is enrolled only when its discovered Ed25519 fingerprint is already trusted by Fleet Manager, matches the verified `.fleet-ssh/known_hosts` seed, or matches an optional `ssh_fingerprint` column in `hosts.csv`. Verify fingerprints through an independent channel before adding them. Startup never accepts an unverified `ssh-keyscan` result on first sight. Fingerprint pins are checked when creating missing devices; existing devices continue to use Fleet Manager's persistent strict host-key trust.

Set `FLEET_SSH_KEY_PATH`, `FLEET_SSH_DIR`, or `FLEET_HOSTS_CSV` to override their defaults. Set `FLEET_HOSTS_CSV=` to start without syncing a CSV.

## Dedicated SSH Key and Agent Setup

The web container receives an SSH agent socket, not private key files. Use a dedicated agent containing only the fleet-management key so the container can't request signatures from unrelated SSH identities. A small proxy container bridges the host-owned socket to the non-root `fleet` process; the private key remains in the host agent.

There are two different users in this design:

| User | Where it exists | Purpose |
|------|-----------------|---------|
| `fleet` | Inside the web container only | Runs Ansible and owns its local temporary files |
| `ssh_user` from the UI or CSV | On every selected remote device | The Linux account used for SSH and remote Ansible tasks |

The remote machines do not need a `fleet` account unless you deliberately set `ansible_user=fleet`.

### 1. Create the key pair

Generate an Ed25519 key pair on the management host. `ssh-keygen` prompts for a passphrase. Use a strong passphrase because the agent will cache it after you unlock the key.

```bash
FLEET_KEY="$HOME/.ssh/fleet-management-key"
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
ssh-keygen -t ed25519 -a 100 -f "$FLEET_KEY" -C "fleet-management"
ssh-keygen -lf "$FLEET_KEY.pub"
```

This creates:

- `~/.ssh/fleet-management-key`, the private key that must remain on the management host
- `~/.ssh/fleet-management-key.pub`, the public key to install on each managed host

### 2. Choose how the public key reaches each managed host

The UI can install the agent's public key automatically when a host is enrolled. Supply the remote account's password in the **One-time bootstrap password** field or CSV column. The application uses it once to update that account's `~/.ssh/authorized_keys`, verifies key authentication, and discards the password without storing it.

If SSH password login is disabled, preinstall the public key instead. Run this once for each remote account and host:

If `ssh-copy-id` is available:

```bash
SSH_USER=your-ssh-user
MANAGED_HOST=dgx-01.example.com
ssh-copy-id -i "$FLEET_KEY.pub" "$SSH_USER@$MANAGED_HOST"
```

If `ssh-copy-id` isn't available, append the public key over an authenticated SSH connection:

```bash
ssh "$SSH_USER@$MANAGED_HOST" \
    'umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys' \
    < "$FLEET_KEY.pub"
```

Then verify key-based access:

```bash
ssh -i "$FLEET_KEY" "$SSH_USER@$MANAGED_HOST" true
```

### 3. Start a dedicated SSH agent

Create the agent socket inside the ignored `.fleet-ssh` directory and load only the fleet-management key:

```bash
mkdir -p .fleet-ssh
chmod 700 .fleet-ssh
eval "$(ssh-agent -a "$PWD/.fleet-ssh/agent.sock")"
ssh-add "$FLEET_KEY"
ssh-add -l
```

Confirm that `ssh-add -l` lists only `fleet-management`. Don't load personal, Git, or other administrative keys into this agent.

### 4. Set `SSH_AUTH_SOCK_PATH`

The correct value is the absolute path printed by `$SSH_AUTH_SOCK`. Validate it and export it for Docker Compose:

```bash
printf 'SSH_AUTH_SOCK_PATH=%s\n' "$SSH_AUTH_SOCK"
test -S "$SSH_AUTH_SOCK" && echo "Valid SSH agent socket"
export SSH_AUTH_SOCK_PATH="$SSH_AUTH_SOCK"
```

Copy the printed assignment into `.env`. For this project-local agent it will look like:

```dotenv
SSH_AUTH_SOCK_PATH=/absolute/path/to/server-maintenance/.fleet-ssh/agent.sock
```

Use the absolute path. Don't put command substitution such as `$(pwd)` in `.env`.

The agent process doesn't survive a host restart. First check whether the dedicated agent is still reachable:

```bash
SSH_AUTH_SOCK="$PWD/.fleet-ssh/agent.sock" ssh-add -l
```

If that command prints the expected fingerprint, reuse the running agent.
Otherwise run `make start-existing` for a stopped stack with current images,
or `make repair-ssh` if web is running. Both handle a stale socket and
recreate the proxy so it mounts the new socket.

Older proxy mounts could leave an empty root-owned directory at
`.fleet-ssh/agent.sock` after a reboot. Startup removes only that kind of
directory with `rmdir`. If startup refuses another object there, inspect
the path with `ls -ld .fleet-ssh/agent.sock` and preserve its contents.
The proxy bind mount now requires the source to exist. Run `make prepare`
before starting it directly with Compose.

### All SSH devices become Unreachable while Reachy still works

If the SSH log shows `Connection established` and a matching host key, followed
by `ssh_fetch_identitylist: communication with agent failed`, the shared SSH
agent path has failed. Missing `/home/fleet/.ssh/id_*` files are expected: the
container uses the dedicated host agent instead of mounted private keys. Reachy
health uses its HTTP daemon and does not depend on this SSH path.

Check both the host agent and the forwarding path, without contacting devices:

```bash
make status
docker compose exec -T web python -c 'from backend.services.ssh_enrollment import get_agent_status; s = get_agent_status(); print(s["detail"]); raise SystemExit(0 if s["ready"] else 1)'
```

The dedicated agent is a host process started by `make start` or `make prepare`;
Docker's restart policy does not supervise it. If it exits, the key must be
loaded into a new agent. A recreated host socket also requires recreating the
proxy's socket mount. `make start` does both, which can make a stack restart look
like the cure. Use the narrower recovery instead:

```bash
make repair-ssh
```

This prepares the dedicated agent (prompting to unlock the key when needed),
rebuilds/recreates only the proxy, waits for its agent query to succeed, and checks
access from the running web container. It does not enroll devices or run fleet
jobs. Afterward, use **Scan** or wait for the next automatic scan to refresh
device status. It restores access but does not prevent external termination of
the host agent; investigate host session/process lifecycle if it recurs.

The proxy health check now queries identities through the forwarded socket with
a three-second timeout and requires exactly one Ed25519 identity. Older images
only checked for a socket file and could remain healthy after losing the host
agent. Docker marks a failed health check unhealthy; it does not automatically
restart unhealthy containers, and restarting the proxy cannot recreate a missing
host agent.

## Create the `.env` secrets

Run the setup commands from the repository root. Keep real values in the ignored `.env` file and your password manager. Do not put them in `.env.example`, source control, chat, or issue reports.

### 1. Generate the three required local secrets

These credentials are created locally. No external account or API key is needed for them.

| Variable | Purpose and required format | Generated value |
|----------|-----------------------------|-----------------|
| `SECRET_KEY` | Signs Fleet Manager login tokens; at least 32 characters | 64 random hexadecimal characters |
| `ADMIN_PASSWORD` | Password for the default `admin` web account; at least 12 characters | 32 random URL-safe characters |
| `HOST_SECRET_KEY` | Encrypts stored SSH and sudo passwords; a URL-safe Base64 encoding of exactly 32 random bytes | 44 characters, including the final `=` |

Run this complete script with Python 3.6 or later. It uses only the Python standard library. It creates `.env` from `.env.example` if needed, fills blank local secrets, and sets file permissions to `0600`. Existing nonempty values remain unchanged. It prints variable names only.

```bash
python3 - <<'PY'
import base64
import os
from pathlib import Path
import secrets

os.umask(0o077)
env_path = Path(".env")
if env_path.is_symlink() or (env_path.exists() and not env_path.is_file()):
    raise SystemExit(".env must be a regular file, not a symbolic link")

source = env_path if env_path.exists() else Path(".env.example")
lines = source.read_text(encoding="utf-8").splitlines()
generators = {
    "SECRET_KEY": lambda: secrets.token_hex(32),
    "ADMIN_PASSWORD": lambda: secrets.token_urlsafe(24),
    "HOST_SECRET_KEY": lambda: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
}
updated = []
for name, generate in generators.items():
    matches = [i for i, line in enumerate(lines) if line.startswith(name + "=")]
    if len(matches) != 1:
        raise SystemExit(f"Expected exactly one {name}= line; fix .env before retrying")
    index = matches[0]
    value = lines[index].partition("=")[2].strip()
    if value in ("", "''", '\"\"'):
        lines[index] = name + "=" + generate()
        updated.append(name)

if env_path.exists():
    env_path.chmod(0o600)
env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
env_path.chmod(0o600)
print("Generated: " + (", ".join(updated) if updated else "none; existing values retained"))
print("Saved .env with permissions 0600. Secret values were not printed.")
PY
```

Open `.env` in a local editor. Save the generated `ADMIN_PASSWORD` in your password manager; use it with username `admin`. The application expects the password itself, not a password hash. The script preserves nonempty placeholder values too, so replace any placeholders before startup.

Back up `HOST_SECRET_KEY` with the Fleet Manager database. If restoring an existing database, restore its original key before running the script. A new key cannot decrypt passwords encrypted with the old key. The generated value follows the [Fernet key format](https://cryptography.io/en/latest/fernet/); preserve its final `=`.

Milvus stores its search indexes in a local Docker volume. No object-storage service, storage credentials, or AWS account is required.

### 2. Create `AI_HELPER_API_KEY`

The default `AI_HELPER_BASE_URL=https://inference-api.nvidia.com/v1` uses NVIDIA's internal Inference Hub. Create its key through the service:

1. Open [Inference Hub](https://inference.nvidia.com/) and sign in with NVIDIA SSO.
2. Select **Profile**, then **Key Management**, then **Generate API Key**.
3. Select **Personal Key** for experiments, **Non-Prod Service** for application development, or **Prod Service** for production.
4. Complete the required service details and select an expiration period.
5. Generate the key and save it in your password manager.
6. In your local `.env`, paste the key after `AI_HELPER_API_KEY=`. Do not include the `Bearer ` prefix.
7. In the model catalog's **Developer Tools**, confirm the model ID for your selected model and set `AI_HELPER_MODEL`.

The template selects `aws/anthropic/bedrock-claude-sonnet-4-6`. Model access and availability depend on the service. Keep the base URL at `/v1`; Fleet Manager appends `/chat/completions`. These steps follow the internal [Inference Hub Getting Started guide](https://nvidia.atlassian.net/wiki/spaces/ITBU/pages/2814902879/Getting+Started), which requires NVIDIA access.

If you use public NVIDIA hosted inference, create a key through [NVIDIA API Catalog](https://build.nvidia.com/): sign in, open a model, select **Get API Key**, then **Generate Key**. Set `AI_HELPER_BASE_URL=https://integrate.api.nvidia.com/v1` and copy that model's API ID into `AI_HELPER_MODEL`. Use the public key with this public endpoint. See NVIDIA's [hosted inference setup instructions](https://docs.nvidia.com/vss/2.2.0/content/installation-remote.html#using-nims-from-build-nvidia-com).

For another OpenAI-compatible provider, create the key in that provider's console. Set the matching base URL and model ID. Random strings generated locally cannot authenticate to a hosted provider.

`AI_HELPER_API_KEY` is needed for Fleet Help chat. Core fleet operations do not use it. Without an AI key or a separate embedding key, document and job-log embedding also remain unavailable.

### 3. Set `EMBED_API_KEY` only when needed

To reuse the chat provider and credential, comment out or remove both `EMBED_API_KEY` and `EMBED_BASE_URL`. The sample includes an empty `EMBED_API_KEY=` assignment. The Rust documentation ingester treats an explicitly empty override as configured, including when launched by the web service.

If embeddings use a different provider or credential:

1. Create a key through that provider's console, using the applicable process in step 2.
2. Enable access to the chosen embedding model where the provider requires it.
3. Set `EMBED_API_KEY` to the issued key.
4. Uncomment `EMBED_BASE_URL` and set the provider's OpenAI-compatible base URL, usually ending in `/v1`.
5. Set `EMBED_MODEL` to the embedding model's API ID and `EMBED_DIM` to its output dimension.

The template selects `nvidia/Nemotron-3.5-Embed-1B-NVFP4` with dimension `2048`. Confirm both values for your provider. A chat model ID cannot be used as an embedding model ID. Rebuild the documentation and job-log indexes if you change embedding models or dimensions.

### 4. Prepare SSH and optional Kubernetes credentials

`SSH_AUTH_SOCK_PATH` is the path to an agent socket. The SSH private key and its passphrase do not belong in `.env`.

```bash
make prepare
```

This creates or reuses the dedicated SSH key, prompts for its passphrase when needed, and prepares the agent and `known_hosts` seed. Follow [Dedicated SSH Key and Agent Setup](#dedicated-ssh-key-and-agent-setup) to install the public key on managed hosts. Choose the passphrase locally and keep it in your password manager.

`make start` supplies the socket and seed paths to Compose automatically. For direct `docker compose` commands, set `SSH_AUTH_SOCK_PATH` to the absolute socket path, normally `/absolute/path/to/server-maintenance/.fleet-ssh/agent.sock`. `SSH_KNOWN_HOSTS_PATH` contains verified server public keys and needs no password.

For legacy Kubernetes CLI maintenance, obtain a kubeconfig for an authorized controller identity from your cluster administrator or provider's login tooling. Follow [legacy Kubernetes CLI maintenance](#kubernetes-aware-maintenance-in-legacy-cli-playbooks) for permissions and configuration. Set `FLEET_KUBECONFIG_PATH` to its absolute host path and protect the file with `chmod 600`. A kubeconfig can contain tokens or private keys. Leave this variable empty if Kubernetes integration is unused.

### 5. Leave `MILVUS_TOKEN` unset for the bundled stack

The supplied Compose stack does not enable Milvus user authentication. Leave `# MILVUS_TOKEN=root:Milvus` commented out. `root:Milvus` is the upstream initial username/password pair, not a newly generated secret. Milvus is reachable only from the Docker network and host loopback.

For the standalone Rust ingester against a separate, authenticated Milvus server, obtain an authorized account from its administrator. `MILVUS_TOKEN` is the literal `username:password` pair. For example, after the administrator creates `fleet_ingester`, store its assigned password locally as `MILVUS_TOKEN='fleet_ingester:the-assigned-password'`. Replace the example password. The account needs permission to create, drop, index, load, and write the target collection.

If you administer that server, use the [Milvus 2.4 authentication guide](https://milvus.io/docs/v2.4.x/authenticate.md) to enable `common.security.authorizationEnabled` in `milvus.yaml`. Use its `MilvusClient.create_user(user_name=..., password=...)` procedure to create the account, then [assign its roles and privileges](https://milvus.io/docs/v2.4.x/users_and_roles.md). Generate the account password in your password manager. Change the initial root password with `MilvusClient.update_password(user_name="root", old_password=..., new_password=...)` before using the server. Creating a `MILVUS_TOKEN` entry alone does not create an account or enable authentication.

Current integration limit: only the Rust ingester reads `MILVUS_TOKEN`. The Python documentation and job-log clients and NAT do not pass it to Milvus. Enabling authentication for the bundled server requires changes to those clients and Compose before the full application can use it.

### 6. Check the configuration and start

Keep secrets on one line in `.env`. If a provider-issued value contains `$` or `#`, surround the value with single quotes. Compose treats single-quoted values literally; see its [`.env` syntax rules](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/#env-file-syntax). The locally generated values above need no quotes.

After SSH preparation, validate Compose without printing the resolved secrets:

```bash
SSH_AUTH_SOCK_PATH="$PWD/.fleet-ssh/agent.sock" docker compose config --quiet
make start
```

If you used a custom `FLEET_SSH_DIR`, substitute its absolute agent socket path in the validation command. Startup checks provider access for embeddings, parsing, and reranking. To verify chat, log in as `admin` and ask Fleet Help a question.

After changing `.env`, run `make start` so Compose recreates affected containers. Changing `SECRET_KEY` invalidates existing login tokens. Changing `ADMIN_PASSWORD` changes future logins but does not revoke issued tokens. Preserve `HOST_SECRET_KEY` unless you also migrate the encrypted credentials; the application has no automatic key-rotation migration.

## Quick Start

Complete [Create the `.env` secrets](#create-the-env-secrets), then run:

```bash
# Prepare SSH, build, run, wait for health, and sync hosts.csv if present
make start

# Open the web UI
open http://localhost:8080
```

Startup validates the admin password, JWT signing key, and host-encryption key.

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `FLEET_PORT` | `8080` | Port the web UI listens on |
| `SSH_AUTH_SOCK_PATH` | required | Dedicated host SSH agent socket bridged to the non-root web container |
| `SSH_KNOWN_HOSTS_PATH` | `./.fleet-ssh/known_hosts` | Optional seed file copied into the UI-managed persistent trust database |
| `FLEET_KUBECONFIG_PATH` | empty | Absolute host path to the controller kubeconfig; used only by legacy Kubernetes CLI maintenance in Docker |
| `APP_ENV` | `development` | Application environment; required secrets are validated in every environment |
| `SECRET_KEY` | required | JWT signing key with at least 32 characters |
| `ADMIN_PASSWORD` | required | Web UI admin password with at least 12 characters |
| `HOST_SECRET_KEY` | required | Fernet key used to encrypt stored SSH and sudo passwords |
| `CORS_ORIGINS` | dev localhost origins | Comma-separated list of allowed browser origins |
| `ANSIBLE_JOB_TIMEOUT_SECONDS` | `3600` | Maximum runtime for one queued Ansible job |
| `ANSIBLE_MAX_CONCURRENT_JOBS` | `4` | Maximum concurrent Ansible jobs |
| `ANSIBLE_FORKS` | Ansible default (`5`) | Optional worker limit per Ansible job. When unset, Ansible reads `forks` from `ansible.cfg` or uses its own default. |
| `AUTOMATIC_SCAN_ENABLED` | `true` | Schedule read-only device scans hourly; checks for due, idle devices at startup and every minute |
| `AI_HELPER_API_KEY` | empty | Provider-issued credential for Fleet Help; see secret setup above |
| `AI_HELPER_MODEL` | `aws/anthropic/bedrock-claude-sonnet-4-6` | Chat model API ID in `.env.example` |
| `AI_HELPER_BASE_URL` | `https://inference-api.nvidia.com/v1` | Chat API base URL in `.env.example`; use the endpoint matching the key |
| `EMBED_MODEL` | `nvidia/qwen/qwen3-embedding-0.6b` | Fallback when unset. The template selects `nvidia/Nemotron-3.5-Embed-1B-NVFP4` |
| `EMBED_DIM` | unset | Expected output dimension. The template sets `2048` for its selected model |
| `EMBED_API_KEY` | unset | Optional embedding credential; omit to reuse `AI_HELPER_API_KEY` |
| `EMBED_BASE_URL` | unset | Optional embedding endpoint; omit to reuse `AI_HELPER_BASE_URL` |
| `MILVUS_URI` | `http://localhost:19530` | Host-facing URI in `.env.example`; Compose sets `http://milvus:19530` inside containers |
| `MILVUS_TOKEN` | unset | Optional `username:password` for the Rust ingester only; leave commented for the bundled stack |
| `DOCS_URLS_FILE` | `/app/docs/urls.txt` | URL-prefix list used by the web container's documentation indexer |
| `DOCS_MARKDOWN_DIR` | `/app/data/docs-crawled` | Directory for crawled Markdown |
| `DOCS_INGESTER_BIN` | `/usr/local/bin/fleet-doc-ingester` | Rust documentation ingester executable |
| `NAT_BASE_URL` | `http://nat:8000` | Internal NeMo Agent Toolkit endpoint in `.env.example`; no secret is required for this URL |

## Adding Devices to the Fleet

### Via Web UI (Recommended)

1. Log in to the dashboard
2. Open **Devices** and click **Add device**
3. Choose **Linux over SSH** or **Reachy Mini Wireless**.
4. Enter an inventory-safe device name, network endpoint, and connection details. Hardware type is discovered instead of selected.
5. Select **Dedicated fleet SSH key**:
   - If the key is already in that user's `authorized_keys`, leave the bootstrap password blank.
   - Otherwise enter a one-time bootstrap password so the UI can install the key.
6. For SSH, click **Discover device**. The UI retrieves the ED25519 host key and shows its fingerprint.
7. Compare that fingerprint with `sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the device console.
8. Approve the verified fingerprint and add the device. Fleet Manager verifies authentication before saving it.
9. Run **Scan device** so portable facts and capabilities replace the initial generic profile.

Use **Import CSV** on the Devices page to preview, discover, fingerprint-check, and enroll multiple devices. `ssh_user` is required for SSH rows. Values such as `true`, `yes`, `key`, or `passwordless` in `passwordless_ssh` use the dedicated agent key. Use `bootstrap_password` only when that public key is not installed yet:

```csv
name,endpoint,transport,ssh_user,ssh_password,become_password,passwordless_ssh,bootstrap_password,daemon_port
compute-01,192.168.1.234,ssh,brandon,,,true,one-time-ssh-password,
edge-01,192.168.1.235,ssh,brandon,,,true,,
reachy-lab,reachy-mini.local,reachy_daemon,,,,true,,8000
```

For unattended `make start` enrollment, copy `hosts.csv.example` to the ignored `hosts.csv` file and add the independently verified fingerprint for each new SSH device:

```csv
name,endpoint,transport,ssh_user,ssh_password,become_password,passwordless_ssh,bootstrap_password,daemon_port,ssh_fingerprint
compute-01,192.0.2.10,ssh,fleetadmin,,,true,,,SHA256:REPLACE_WITH_VERIFIED_ED25519_FINGERPRINT
reachy-lab,reachy-mini.local,reachy_daemon,,,,true,,8000,
```

Protect a credential-bearing manifest with `chmod 600 hosts.csv`. Remove any one-time `bootstrap_password` after successful enrollment; matching existing password-authenticated devices can be synced later without putting their stored password back in the CSV.

For password authentication, set `passwordless_ssh=false` and put the persistent SSH password in `ssh_password`. One-time bootstrap passwords are never stored; persistent SSH and sudo passwords are encrypted before database storage. Treat CSV files containing passwords as temporary secrets and delete them securely after import.

Use **Download CSV** on the Devices page to export every device with the same columns used by the importer. The export includes inventory names and connection settings, but never stored SSH, sudo, or one-time bootstrap passwords. Add the password back to any password-authenticated SSH row before importing it.

### Generated Ansible Inventory

The database is the source of truth. Fleet Manager regenerates `data/inventory/hosts.json` after enrollment and whenever a scan changes capabilities. It provides `managed_hosts`, `compute`, `gpu`, `nvidia_gpu`, `cpu`, `fabric_manager`, `mig`, and `reachy_ssh` groups. Reachy daemon devices stay out of general SSH groups. A Reachy enters only `reachy_ssh` after its dedicated maintenance access is verified.

## Integration Setup Notes

### DGX Spark

1. **First boot**: Complete the 10-step setup wizard (language, user account, network, software download)
2. **Enable SSH**: SSH is available after first boot completes
3. **Network**: Connect Ethernet (10 GbE) and optionally CX7 QSFP cables for Spark Stacking
4. **Verify GPU**: Run `nvidia-smi` to confirm the Grace Blackwell GPU is detected
5. **Add to fleet**: Enroll the device through the Devices page
6. **Scan**: Run a scan to populate dashboard data

Key specs: DGX OS 7.4.0, CUDA 13.0.2, driver 580.142, Grace Blackwell superchip, 128 GB unified memory, CX7 QSFP networking.

### DGX Workstation

1. **First boot**: Complete Ubuntu 24.04 LTS setup with NVIDIA AI Developer Tools
2. **BMC**: Configure the BMC via the dedicated 1 GbE RJ45 port for out-of-band management
3. **Network**: Connect 10 GbE for standard networking and ConnectX-8 QSFP112 ports for high-speed fabric
4. **MIG** (optional): Configure Multi-Instance GPU for up to 7 isolated GPU instances
5. **Verify GPU**: Run `nvidia-smi` to confirm the Blackwell Ultra GPU is detected
6. **Add to fleet**: Enroll the device through the Devices page

Key specs: Ubuntu 24.04 LTS, Blackwell Ultra GPU, 252 GB HBM3e, 496 GB LPDDR5X, ConnectX-8 SuperNIC (800 Gb/s), MIG support.

### Reachy Mini Wireless

1. Connect the robot to the same trusted network as Fleet Manager.
2. Confirm its daemon is available on port `8000`, or enter the configured port.
3. Add it with **Reachy Mini Wireless** as the connection type.
4. Discovery reads `/api/state/full` and never sends movement, torque, camera, audio, or app-control commands.
Reachy Mini devices connected through their daemon support **Restart Reachy Mini daemon**. Select a Reachy Mini in Operations to see the action, review the selected targets, and confirm. It restarts devices one at a time and verifies that each daemon is running with its robot backend ready. Connected apps are interrupted, and the robot may move during initialization. Mixed selections containing non-Reachy Mini devices are rejected. **Scan devices** supports both SSH and Reachy daemon connections. Linux maintenance operations require SSH and their respective discovered capabilities. Reachy app resets and software updates remain unavailable as service operations.

Daemon restarts use the [Reachy Mini restart API](https://github.com/pollen-robotics/reachy_mini/blob/v1.10.0/src/reachy_mini/daemon/app/routers/daemon.py) and retain the remote job ID for progress tracking and recovery. Retrying an accepted request reconnects to the same job; uncertain failures are never automatically replayed. If a restart is interrupted, use **Scan** in device settings to verify the recorded remote job and daemon health. If no remote job ID was acknowledged, Fleet keeps the device in recovery for manual investigation.

## Common Operations

**Operations** is the default page after login.

1. Select the devices once. Search the catalog by task or Ansible filename. An operation with blocked targets lists the devices that need attention.
2. **Scan devices** discovers hardware, software, health, and supported capabilities. Fleet Manager runs it automatically every hour; run it manually whenever you need an immediate refresh. Mixed SSH and Reachy selections share one job; failures remain visible per device. Scans do not install updates, reboot devices, or move robots.
3. Choose an inspection or a change. **Review & install** runs a package check when needed and shows the exact versions. For a multi-node install or reboot, choose **In parallel** (default) or **In rolling batches**. Set **Devices per batch** to 1 for one node at a time, then confirm the targets.
4. Follow progress, discovery facts, package results, cleanup output, and device-specific errors inline. **Activity** retains per-device outcomes and technical logs. Search by inventory name and filter by operation, status, or time across the full history.

**Check maintenance readiness** runs an optional read-only playbook on the selected Linux nodes. It reports root filesystem use, available memory, failed systemd services, and the Debian/Ubuntu reboot marker. Expand a node to see its readings and suggested follow-up. Unavailable observations are labeled individually.

**Find current IP** locates a selected SSH device after an address change. It checks the saved endpoint and DNS first. Optionally enter an IPv4 subnet with at most 256 addresses (`/24` or smaller) to search when those checks find no match. The controller uses Nmap and compares ED25519 keys against the configured `SSH_KNOWN_HOSTS_FILE`, including hashed records. It authenticates only after finding one matching address, pins the trusted key for that connection, and reads `hostname` with the stored credentials. Missing or revoked trust, multiple matching addresses, and failed authentication produce explicit failures. Results show the previous endpoint, verified IP, and remote hostname in Operations and Activity. This read-only check works with stale facts or pending recovery, but never changes inventory, refreshes facts, or clears recovery requirements. Update the endpoint through device settings after reviewing the result, then scan the device.

For manual interactive discovery outside Fleet Manager, run `bash scripts/ssh-discovered-hosts.sh SSH_USERNAME IPV4_SUBNET` in a terminal with Nmap, SSH, and Python 3 installed. The subnet must be `/24` or smaller; omitting it retains the helper's `10.110.16.0/24` default. Choose connect, skip, or quit for each responding address. SSH asks you to review unknown host keys and enter credentials directly. This helper does not use Fleet Manager's saved trust or credentials and does not verify that an address belongs to a selected inventory device.

Automatic scans are enabled by default while Fleet Manager is running. The scheduler checks for due devices on startup and every minute. Each device is scanned once an hour, measured from its last accepted manual or automatic scan; persisted job history preserves this cadence across restarts. Devices busy with another operation are deferred until idle, and automatic scan jobs never overlap each other. Offline devices are retried hourly. **Activity → Triggered By** identifies these jobs as **Automatic hourly scan**, with the same results, cancellation, and device locks as manual scans. Failed scans leave facts stale and existing recovery requirements remain in place. Set `AUTOMATIC_SCAN_ENABLED=false` in `.env` and recreate the web container to disable automatic scans.

A selection is never silently reduced to eligible devices. The page explains blockers and lets you deselect a device or open its settings. When a previous change is incomplete, installation and cleanup automatically check host health within the same job, then continue if the check passes. A failed check stops the action before changes and shows the device error inline. All other device actions, except Find current IP and read-only account discovery in Users, require a successful scan with facts less than one hour old. Missing, failed, or stale discovery blocks the entire selected action; live action-specific checks still run afterward. All service operations treat devices as standalone hosts. Package installation requires no maintenance-mode configuration, Kubernetes access, or node draining. Recovery verification checks host health only.

Cache cleanup targets the privileged system runtime connections on the device. It enumerates containerd namespaces instead of assuming only `k8s.io`, and leaves Docker's `moby` namespace to Docker. BuildKit availability and every skipped or failed runtime are visible in the result. It never prunes containers, volumes, or networks.

**Reboot nodes** requires current discovery facts. Parallel execution can take all selected nodes offline together. Rolling execution limits how many nodes Ansible handles per batch. Ansible waits for a completed reboot on each returning node before progressing to the next batch. Application availability depends on the workloads and cluster topology. It requires no reboot-required flag, package preview, preflight health check, or Kubernetes drain. It remains available when a previous operation needs recovery, while respecting active device reservations. Fleet waits for a new boot and SSH access, then refreshes device details. A failed return is reported as an incomplete change. Existing host-health issues are checked automatically before later installs or cleanup. The CLI `reboot.yml` playbook uses the same unconditional behavior.

A rejected package plan before any mutation is a failed attempt, not a recovery lock. Interrupted or unverified changes trigger automatic health checks before the next install or cleanup; there is no separate Verify step. Network retries reuse a request key, so reconnecting cannot launch the same accepted action twice.

Device scans show a **Recommended hostname** in Operations, Activity, and the device's Identity card. The format is `ai-sae-<model>-<suffix>`, where the detected model is `spark`, `dgx`, or `jetson`. The suffix is the last six characters of the baseboard serial number, with whitespace removed and letters lowercased. Ansible reads this serial from kernel DMI data or `dmidecode`. Jetson devices can fall back to the [device tree serial number](https://forums.developer.nvidia.com/t/modules-serial-number/253494) when the baseboard serial is unavailable. The result identifies which source was used.

Unknown models and missing, placeholder, short, or unsafe serials show an explanation instead of a name. **Hostname command** provides a copyable `sudo hostnamectl set-hostname ...` command. Scanning only recommends a name; it does not rename the device or change its Fleet Manager inventory name or endpoint. Six-character suffixes can collide, so check uniqueness before applying a name. Run a new scan to populate recommendations for existing devices.

### Bulk user management

Open **Users** in navigation or **Manage users** on Operations. The Accounts view opens first and automatically reads accounts from selected devices. Automatic discovery shows regular login accounts: UID at or above the host’s `UID_MIN` (default 1000), a configured home below `/home`, and an interactive login shell. Root, nobody, system accounts such as `_apt` and `_rpc`, and `nologin`/`false` shells are excluded. High-UID directory accounts remain supported. This is a heuristic: a service account configured like a regular user can still appear, and accounts with custom home roots are excluded. Homes are not probed, avoiding network automount delays. Each node shows the observed name, UID, home, groups, shell, and sudo policy. Successful refreshes hide accounts outside this scope without claiming they were deleted. Explicit post-change verification still checks the requested account. Failed refreshes preserve the previous observation and show the error. Account discovery does not require a fresh hardware scan. Select Add users or Edit users to change accounts in a table. You can enter rows manually or upload a UTF-8 CSV. Downloadable templates are provided for both modes. Import validates the entire file and reports row errors before any remote changes. Review the exact usernames, fields, and devices once, then follow progress and per-device outcomes on the same page.

CSV columns: `username,full_name,email,groups,shell,grant_sudo,public_key`. Add requires a full name and either a username or an email from which to derive one. Email is optional with an explicit username and is stored as Fleet Manager metadata. Edit requires a username and at least one changed field. Blank edit fields preserve current values; groups append to existing memberships. Quote fields containing commas. Imports allow 500 users and 1 MB per file; requests target at most 200 explicit devices.

**Login credentials:** Add and Edit each accept one SSH public key per user, in the form or the CSV `public_key` column. Paste the complete OpenSSH public key, such as the contents of `id_ed25519.pub`. Private keys and malformed keys are rejected. The key is appended to the user's `~/.ssh/authorized_keys`; existing keys remain. Add applies keys only to newly created accounts. Use Edit for existing accounts. A supplied public key permits key authentication even when password login is locked, subject to the server's SSH policy.

Edit also provides an optional **Set password** field for each user. A supplied password replaces the current password, including for accounts created without one. Use at least 12 characters. The user must change it at next login. Blank passwords and public keys preserve current settings. Passwords are entered in the form, not CSV. The review indicates password resets without displaying passwords. To use a key without a first-login password change, leave the password field blank.

**Grant sudo access** is an unchecked checkbox on each add or edit row. Check it to grant passwordless sudo for all commands, using Fleet Manager’s existing sudo policy. The review shows each requested grant. Unchecked boxes keep existing sudo access; they do not revoke privileges. CSV accepts `grant_sudo` as `true`, `false`, or blank. A sudo-only edit is supported. Grants are validated with `visudo` before writing the policy.

Add creates missing accounts and preserves existing ones, including sudo access. Use Edit users to grant sudo to an existing account. New accounts default to `/bin/bash` and have password login locked unless an initial password is supplied (12 characters minimum, expired on first login). Edit never creates missing accounts. Live preflight checks account names, protected accounts, platform, and shell availability before changes. Previously interrupted devices get automatic health checks within the same reserved job. A current successful device scan is required; recovery health checks still run automatically. No node draining is performed.

## CLI Usage

Legacy playbooks remain available directly through `ansible-playbook`. They are not part of the service operation catalog. Package installation requires an approved host-to-plan fingerprint map (`fleet_approved_package_plans`) generated by a current package check; use the UI for this workflow:

```bash
# Activate the virtual environment
source .venv/bin/activate

# Install required Ansible collections (first-time setup)
ansible-galaxy collection install -r requirements.yml

# System maintenance
ansible-playbook playbooks/package_preview.yml
ansible-playbook playbooks/docker_cleanup.yml
ansible-playbook playbooks/maintenance_assessment.yml

# Add users (safe groups/shell defaults are built in; override explicitly if needed)
ansible-playbook playbooks/user_management.yml

# Change a user's password
ansible-playbook playbooks/change_password.yml

# Upgrade drivers
ansible-playbook playbooks/driver_upgrade.yml
ansible-playbook playbooks/driver_upgrade.yml -e '{"upgrade_mode":"major","target_driver_version":"570"}'
ansible-playbook playbooks/firmware_inventory.yml
ansible-playbook playbooks/firmware_update.yml -e '{"firmware_mode":"update"}'

# Check fabric manager status
ansible-playbook playbooks/fabric_manager.yml

# Gather host facts
ansible-playbook playbooks/host_facts.yml

# Reset the app environment on a verified Reachy SSH target
ansible-playbook playbooks/reachy_app_reset.yml --limit reachy-mini

# Manage sudoers
ansible-playbook playbooks/manage_sudoers.yml
ansible-playbook playbooks/host_bootstrap.yml --limit ast-spark-01
ansible-playbook playbooks/host_drain.yml -e '{"drain_action":"status"}'
ansible-playbook playbooks/mig_management.yml -e '{"mig_action":"status"}'

# Target specific hosts
ansible-playbook playbooks/package_preview.yml --limit ast-spark-01
```

### Kubernetes-aware maintenance in legacy CLI playbooks

The service's operations and recovery verification treat every device as standalone. They do not drain, cordon, uncordon, or require Kubernetes access. The following configuration applies only to legacy CLI playbooks such as driver maintenance and explicit drain/resume.

Kubernetes API work runs on the Ansible controller. Managed nodes do not need `kubectl` or a kubeconfig. Set the controller kubeconfig before running Ansible directly:

```bash
export KUBECONFIG="$HOME/.kube/config"
ansible-playbook playbooks/host_drain.yml -e drain_action=status
```

For Fleet Manager in Docker, set an absolute host path in `.env`, then recreate the web container:

```dotenv
FLEET_KUBECONFIG_PATH=/absolute/path/to/.kube/config
```

```bash
docker compose up -d --build --force-recreate web
```

The controller identity needs enough RBAC to list nodes and pods, patch node schedulability, and create pod evictions. A host matches a Kubernetes node by the optional `kubernetes_node_name` host variable, then by inventory name, `ansible_host`, discovered hostname/FQDN, or primary IP. Set `kubernetes_context` per host or group when one controller kubeconfig contains multiple clusters. If local kubelet, K3s, RKE2, or MicroK8s files indicate membership but the selected context has no matching node, disruptive work stops instead of treating the host as standalone.

These legacy maintenance playbooks run each task across the selected hosts in parallel. Set `-e maintenance_batch_size=1` for rolling maintenance. A matching node is drained before maintenance and returned to its original scheduling state afterward. A node that was already cordoned stays cordoned. Hosts that do not match a node continue normally. If the Kubernetes API cannot be checked, disruptive work fails closed.

Normal drains use the Eviction API, respect PodDisruptionBudgets, ignore DaemonSets, and refuse to delete `emptyDir` data. Allow `emptyDir` eviction for a planned operation explicitly:

```bash
ansible-playbook playbooks/host_drain.yml \
  -e drain_action=drain \
  -e kubernetes_delete_emptydir_data=true
```

The emergency `force=true` option is intentionally destructive: it permits unmanaged pods and `emptyDir` deletion, bypasses PodDisruptionBudgets by deleting instead of evicting, and continues even if membership or drain cannot be verified.

```bash
ansible-playbook playbooks/host_drain.yml \
  --limit ast-spark-01 \
  -e drain_action=drain \
  -e force=true
```

Use manual drain control when needed:

```bash
ansible-playbook playbooks/host_drain.yml -e drain_action=status
ansible-playbook playbooks/host_drain.yml -e drain_action=drain
ansible-playbook playbooks/host_drain.yml -e drain_action=resume
```

The main controls are `maintenance_batch_size` (default `100%`), `kubernetes_drain_timeout` (default `900` seconds), `kubernetes_delete_emptydir_data` (default `false`), `kubernetes_node_name`, `kubernetes_context`, and `kubernetes_kubeconfig`. Set `kubernetes_membership_required=false` only to dismiss stale local membership files on a confirmed standalone host. Direct CLI runs can pass `-e force=true` as an emergency bypass.

## Fleet Documentation Ingestion

The bundled standalone Milvus uses `COMMON_STORAGETYPE=local`, as in the [upstream Milvus 2.4.21 standalone script](https://github.com/milvus-io/milvus/blob/v2.4.21/scripts/standalone_embed.sh). Vector data and the message queue persist in `milvus-local-data`; metadata persists in `etcd-local-data`. Back up and restore these volumes together. This configuration is for the single-container Milvus service, not a distributed Milvus cluster.

The Rust doc ingester crawls every HTML page under each URL prefix in `docs/urls.txt`, includes local Markdown guidance from `docs/*.md`, converts content to Markdown, embeds the chunks with the `.env` embedding settings, and rebuilds the `fleet_docs` collection in Milvus. The Context UI also accepts UTF-8 `.txt`, `.md`, and `.markdown` uploads, optionally associates them with a device, and adds current discovery facts plus manual device attributes to the same rebuild. The included `docs/fleet-manager-ui.md` file teaches Fleet Help how to guide users through the UI.

Optional Nemotron parser and reranker models are configured independently in `.env`. Both are disabled until their base URL is set. Base URLs must be reachable from the calling container; Kubernetes `*.svc.cluster.local` names typically require running inside that cluster or configuring DNS/routing. Keys are independent of `AI_HELPER_API_KEY`; leave them empty for unauthenticated services, or set the placeholder/key required by your gateway. Model names must match the serving endpoint's configured alias.

```dotenv
# Optional document-image parsing in the web service
PARSER_BASE_URL=http://your-parser:8000/v1
PARSER_MODEL=nvidia/Nemotron-3.5-Parse
PARSER_API_KEY=
PARSER_API_FORMAT=openai
PARSER_MAX_PAGES=20
PARSER_TIMEOUT_SECONDS=100

# Optional reranking in NeMo Agent Toolkit
RERANK_BASE_URL=http://your-reranker:8000/v1
RERANK_MODEL=nvidia/Nemotron-3.5-Rerank-8B-BF16
RERANK_API_KEY=
RERANK_API_FORMAT=rerank
RERANK_CANDIDATE_K=40
RERANK_TIMEOUT_SECONDS=15
```

With the parser configured, **Context** also accepts PDF, PNG, and JPEG uploads. PDF pages are rendered locally one at a time, then sent individually to `PARSER_BASE_URL/chat/completions` using the [Nemotron 3.5 Parse request format](https://huggingface.co/nvidia/Nemotron-3.5-Parse#inference-with-vllm). For a NIM parser exposing [multipart `/v1/parse`](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3_5-parse-infer), set `PARSER_API_FORMAT=nim` and a base URL ending in `/v1`; this fixed-model API does not use `PARSER_MODEL`. The upload stores extracted text with page labels, the original filename/hash/size, and the device association. Binary originals are not retained. Layout control tokens are removed; Markdown, HTML, and native LaTeX table text are retained without advanced table conversion. Re-index after uploading to publish the extracted text to Milvus. Existing HTML crawling, Markdown ingestion, and job-log indexing do not invoke the parser. Changing parser settings does not reparse existing uploads; remove and upload the original again to regenerate text.

For the local `nv-ingest-parser` adapter, set `PARSER_API_FORMAT=nv-ingest` with a base URL ending in `/v1`. It accepts JSON `{"image": "<base64 PNG>"}` at `/parse` and returns `{"markdown": "..."}`; it serves a fixed model and rejects truncated generation with HTTP 422. This is a different API from the NIM multipart endpoint. Match the format to the service's `/openapi.json`: sending multipart to the JSON adapter can produce HTTP 500 during request validation. Fleet Manager reports upstream HTTP status and logs the page, API format, and error type without logging document content, credentials, or remote response bodies.

The default upload limit is 30 MiB, with at most 50 PDF pages when `PARSER_MAX_PAGES` is unset. The example environment sets a 20-page limit. The parser allows 25 million pixels per input image and two simultaneous parsing uploads. These model calls send uploaded page content to the configured parser. Invalid documents, failed requests, empty pages, and truncated model output reject the whole upload before saving it. The total parsing budget defaults to 100 seconds. Set `PARSER_TIMEOUT_SECONDS=1800` for a 30-minute budget, or up to 3600 seconds for large or slow documents. Background inference uses this budget independently of the browser. The 120-second browser deadline covers only file transfer and queue admission; rebuild/recreate the web service after changing settings. This is a total budget across all pages, not a per-page timeout. Text/Markdown uploads continue to work when the parser is unavailable or disabled.

Uploads show measured transfer bytes, queueing, pages prepared, pages parsed, saving, and confirmed completion. Elapsed time and time since the last completed page help identify slow pages; there is no estimated finish time or within-page percentage. The browser reserves an authenticated upload ID, sends the file to `POST /api/v2/context/uploads/{id}/file`, and receives HTTP 202 after queue admission. It polls owner-scoped status once per second until completion. Accepted uploads continue after navigation or disconnection; the browser remembers the ID in session storage and reconnects on returning to Context or reloading. Status failures show a reconnecting notice without resetting page progress or implying the upload failed.

Two lifespan-managed async workers process at most six accepted uploads (running plus queued). Originals are spooled in a private temporary directory and removed on completion, failure, or orderly shutdown. CPU rendering and short database operations run off the event loop; inference uses one reusable HTTP client per document and never holds a database session open while waiting. Page rendering is lazy, bounding image memory to the current page per worker; parsed text keeps its existing size limit. Queue saturation returns HTTP 503. Progress is transient, bounded to 256 records, and retained for 15 minutes after completion; active jobs are retained through their deadline. The current single-process web service keeps jobs/status in memory: server restarts interrupt unfinished uploads, which must be retried. Multi-process or durable execution would need a shared job store/worker service. Saved documents remain in the database. The legacy `POST /api/v2/context/documents` route remains synchronous for existing clients, using the same async parser through a compatibility wrapper. Both routes check for duplicates at save time. Concurrent uploads of identical bytes for the same device, or both for general fleet documentation, create one document. A repeat submission using the same background upload ID follows the original work, even when the queue is full.

When `RERANK_BASE_URL` is set, `nat/prepare_config.py` replaces `fleet_docs` and `fleet_job_logs` with the installed `fleet_reranked_retriever` custom function. Each function embeds the query, fetches at least `RERANK_CANDIDATE_K` candidates from its existing Milvus collection, then reranks their text. Documentation returns the best 3 results; job history returns the best 20. Source, heading, job metadata, document IDs, and original vector distances stay attached; successful reranking adds `rerank_score`. Reranking runs automatically inside retrieval, without a separate agent tool call. The parser runs during ingestion, so NAT retrieves its extracted content through the same tools.

`RERANK_API_FORMAT=rerank` sends `model`, `query`, `documents`, and `top_n` to `<base>/rerank` and reads `results[].index/relevance_score`. This supports a LiteLLM-compatible rerank route; it does not use chat completions. `RERANK_API_FORMAT=nim` sends `query.text` and `passages[].text` to `<base>/ranking` and reads `rankings[].index/logit`. Set the base to the prefix your service actually exposes (some services use `/rerank` at the root instead of `/v1/rerank`). An unavailable reranker, timeout, or invalid response falls back to vector order with the original final result count and a server warning. Queries and candidate text are sent to the configured reranker. Direct-LLM fallback mode still uses its existing local context search.

After changing these settings, rebuild/recreate the affected services with `docker compose up -d --build web nat`. No model weights or GPU serving containers are installed by Fleet Manager. Disabling reranking needs no re-index; changing the embedding model or dimension still requires rebuilding the affected indexes.

The backend tests cover parser uploads, page rendering, API contracts, response validation, and reranker fallback. To check plugin registration and invocation against an installed NAT runtime, install `./nat` in that environment and run `python nat/tests/check_registered_retriever.py`. This smoke test uses a mocked retriever and HTTP endpoint, so it needs no running models or Milvus.

Re-indexing retries the same embedding batch up to five times for connection failures, timeouts, HTTP 408/429, and HTTP 5xx responses, with bounded exponential backoff (and numeric `Retry-After` support). For HTTP 400, 413, or 422, it splits the rejected batch into smaller requests. If a single section is still rejected, it skips that section and continues with the remaining content. Successful sections from split batches are checkpointed immediately. Authentication, other HTTP errors, exhausted transient retries, and malformed embedding results stop the rebuild before collection replacement. The Context status message shows retries and counts completed batches, including sections that were skipped.

Successful chunk embeddings are checkpointed atomically under `/app/data/embedding-checkpoints/fleet_docs`. A subsequent re-index re-crawls sources and automatically reuses exact matches by endpoint, model, configured dimension, and text, even if chunk order or batch size changes. Failed runs keep their checkpoints, so retrying continues with the missing embeddings. This also survives container recreation through `fleet-data`. Skipped sections are not cached and are retried on the next re-index. If some sections are skipped, valid sections replace the index and Context shows **Re-index completed with warnings**, the actual indexed count, the total skipped count, and source details for the first 20 skipped sections. Skipped sections are absent from the rebuilt index. Provider error bodies and section text are not included in these warnings. If no valid sections remain, or a fatal embedding error occurs, the existing collection stays intact. Collection replacement starts only after the retained vectors validate. Milvus insert operations are not blindly retried because the existing schema uses generated IDs.

For direct CLI runs, `--embedding-cache-dir` selects the cache (default: `<markdown-dir>/.embeddings`), `--embedding-max-attempts` sets 1–10 attempts, and `--refresh-embeddings` bypasses saved vectors. Cache files contain source text and vectors, with private directory/file permissions. If weights change behind an unchanged model alias, clear the dedicated cache or use `--refresh-embeddings`; changing the configured model, endpoint, or dimension invalidates cache matches automatically.

In Docker, the web image builds this tool into `/usr/local/bin/fleet-doc-ingester`. The Context page's re-index action runs that binary inside the web container and writes generated Markdown to `/app/data/docs-crawled`. Uploaded source text and associations are stored in the Fleet Manager database; temporary Markdown index sources are generated for each rebuild.

```bash
# Start Milvus first
docker compose up -d etcd milvus

# Crawl, convert, embed, and ingest
cargo run --release --manifest-path tools/dgx-doc-ingester/Cargo.toml -- \
  --urls docs/urls.txt \
  --local-docs-dir docs \
  --env-file .env \
  --markdown-dir docs/crawled

# Crawl/Markdown verification only, no embedding or Milvus writes
cargo run --manifest-path tools/dgx-doc-ingester/Cargo.toml -- \
  --urls docs/urls.txt \
  --local-docs-dir docs \
  --env-file .env \
  --dry-run
```

The tool reads `EMBED_MODEL`, optional `EMBED_DIM`, `EMBED_API_KEY`/`AI_HELPER_API_KEY`, `EMBED_BASE_URL`/`AI_HELPER_BASE_URL`, and `MILVUS_URI` from `.env`. By default it rebuilds `fleet_docs`; pass `--append` to keep an existing collection or `--no-local-markdown` to exclude local UI guidance.

Completed operations are indexed separately in `fleet_job_logs`. Every terminal outcome adds redacted metadata, recap, error context, and bounded log chunks. Each ingestion also refreshes a latest-completed-job-per-device snapshot so Fleet Help can answer questions about recent fleet evidence. SQL activity and full on-disk logs remain the source of truth; Milvus is a derived search index.

Milvus seals segments automatically instead of flushing after every completed
job. Startup checks the first chunk key of each terminal job in batches.
If reading the existing index fails, reconciliation retries before sending any
of those jobs for embedding. This check does not validate every chunk or
remove existing index files.

Snapshots distinguish each device's recorded outcome from the overall job status.
A partial scan can include successful and unreachable devices. Snapshot counts
use the per-device results; missing results in older jobs remain unknown. Fresh
job context and newly indexed log documents also include bounded, filtered
per-device outcomes, even when no Ansible recap is available. Existing search
documents retain their prior contents until refreshed; deploying this change
alone does not rebuild them.

Both Fleet Help chat modes read fresh job evidence directly from the activity database for questions, independently of embeddings or Milvus. Standalone greetings and acknowledgements such as “Hello,” “Thanks,” and “OK” skip automatic job evidence and fallback reference lookups. The filter matches only known whole messages; mixed requests and short follow-ups still receive evidence. Expand a run in Activity and choose **Ask Fleet Help** to discuss that exact job. Chat on a device page scopes recent runs to that device; explicit job IDs or device names in a question take precedence. Follow-ups refresh the evidence. The supplied context includes job metadata, per-host recaps, structured results, and bounded log excerpts that prioritize failed tasks, matching output and the log tail. Running logs are marked partial, and omitted output is identified. These records describe observed operation results, not live device health. The prompt follows the user's request and uses attached evidence only when relevant, rather than producing an unsolicited fleet report.

Fresh job context and newly indexed job documents filter recognized credential
assignments, including `SECRET_KEY`, `HOST_SECRET_KEY`, and Ansible SSH/sudo
password fields. Private-key blocks are filtered even when a running log ends
before the closing marker. This is pattern-based filtering of model/search
context, not a guarantee that arbitrary log text is free of secrets.

NAT exposes `fleet_docs` and `fleet_job_logs`. Product documentation comes from the local index. Setting both `KUBERNETES_MCP_SERVER` and `KUBERNETES_MCP_TOKEN` adds the Kubernetes MCP group to the workflow and makes that server a startup dependency. The group exposes the tools advertised by the server. To keep Fleet Help read-only, use a read-only tool catalog and a token restricted to the intended cluster resources.

Embedding failures can still limit historical semantic search, but do not prevent fresh job evidence from reaching either chat mode.

Fleet Help shows one live progress cue for context preparation or the source being
searched. Search activity is collapsed beneath the completed answer and omits raw
tool names and arguments. These labels record requested searches, not proof that
retrieval succeeded or every source was consulted. Direct fallback reports its
local reference lookup instead of implying NAT tool access. Both modes hold answer
text until the provider acknowledges completion. A token limit or content-filter finish reports an incomplete answer. NAT text from turns that invoke
tools is discarded; explicit leading reasoning blocks are removed, and unfinished
or raw tool-routing output reports an error instead of entering chat history. This
keeps tool syntax from briefly flashing in the conversation while progress remains
live; answer text appears together when the run finishes.

If web logs report `Connection refused` during job-log embedding or reconciliation,
check that the configured embedding service is listening and reachable from the
web container. Healthy web and Milvus containers do not verify provider access.
Inspect `EMBED_BASE_URL` when set; otherwise embeddings use `AI_HELPER_BASE_URL`.
Once the embedding endpoint is reachable, web startup reconciliation backfills missing terminal jobs in `fleet_job_logs`. After all four startup attempts fail, the next web startup is the next automatic backfill. The Context page rebuilds the separate `fleet_docs` collection.

Fleet Help's sole system prompt is `workflow.system_prompt` in `nat/config.yml`. NAT uses it directly, and the direct-LLM fallback reads the same text for each request. Supplied documentation, uploaded context, and job evidence stay separate from system instructions. The prompt favors direct answers, evidence-backed diagnoses, and a small number of useful next steps. Direct fallback uses supplied context and has no callable tools.

Use the repository-local [$fleet-nat-maintainer](.agents/skills/fleet-nat-maintainer/SKILL.md)
to reconcile the full NAT config with current application behavior and keep the
prompt concise. It runs when invoked or selected during relevant work, with no
background scheduler.

Both images include the canonical config, and Compose mounts the same file read-only into both services. After editing the prompt, restart `nat` to reload its workflow; the fallback picks up edits on its next request. When upgrading to this shared-prompt setup, rebuild and recreate `web` and `nat` with `docker compose up -d --build web nat`. Image-only deployments also need both images rebuilt after prompt changes. The direct fallback reports a configuration error if the prompt is missing or invalid instead of silently using another policy.

### Switching from MinIO

Existing installations start with empty search indexes in the new `etcd-local-data` and `milvus-local-data` volumes. Both volumes are new because the old etcd metadata points to objects stored in MinIO. Changing only the storage backend would leave those objects unavailable. This is a rebuild of derived indexes, not an in-place conversion of MinIO data.

1. Finish any running fleet operations, then stop the stack using the updated Compose file. Keep the same Compose project name used by your existing deployment:

   ```bash
   SSH_AUTH_SOCK_PATH="$PWD/.fleet-ssh/agent.sock" docker compose down --remove-orphans
   ```

   Substitute your dedicated socket path if customized. This removes the retired MinIO container too. Do not add `--volumes` or `-v`. Back up `fleet-data`, the old `etcd-data`, `milvus-data`, and `minio-data` volumes, and `.env` while the services are stopped. Docker prefixes volume names with the Compose project name.
2. Remove the unused `MINIO_ACCESS_KEY` and `MINIO_SECRET_KEY` entries from `.env`, then run `make start`. Fleet Manager's database, uploaded context, credentials, and job history remain in the existing `fleet-data` volume.
3. Open **Context** and run its re-index action to rebuild documentation and uploaded-context search. Completed-job search backfills from the activity database at web startup. Both rebuilds require working embedding credentials and can incur provider usage. Check re-index status and web logs before relying on semantic search; restart `web` to retry the job backfill if the embedding service was unavailable.

The old storage volumes remain available for rollback. To roll back, stop the updated stack without deleting volumes, restore the previous Compose file and its storage credentials, and start with the same project name. Keep the old three storage volumes together; they do not contain indexing changes made after the switch. Delete them only after verifying the new indexes and your backups. Custom Milvus collections outside Fleet Manager are not rebuilt by these steps; export them before switching if you need them.

## Project Structure

```
server-maintenance/
├── docker-compose.yml          # Docker Compose configuration
├── Dockerfile                  # Multi-stage build (Node + Python)
├── .env.example                # Environment variable template
├── ansible.cfg                 # Ansible configuration
├── inventory/
│   └── hosts.ini               # Optional CLI inventory and capability groups
├── group_vars/                 # Ansible group variables
├── playbooks/
│   ├── user_management.yml     # Bulk user creation
│   ├── change_password.yml     # Single user password change
│   ├── bulk_password_reset.yml # Bulk password reset
│   ├── manage_sudoers.yml      # Add users to sudoers
│   ├── remove_sudoers.yml      # Remove users from sudoers
│   ├── remove_user.yml         # Remove a user
│   ├── manage_groups.yml       # Create system groups
│   ├── admin_setup.yml         # Single admin sudo setup
│   ├── host_bootstrap.yml      # Groups, admin, Docker/toolkit, scan
│   ├── system_update.yml       # Install reviewed package updates
│   ├── host_readiness.yml         # Standalone readiness check in Operations
│   ├── maintenance_assessment.yml # Legacy preflight and health assessment
│   ├── docker_cleanup.yml      # Docker/containerd image and cache cleanup
│   ├── preflight_check.yml     # Read-only maintenance readiness checks
│   ├── health_diagnostics.yml  # Deep host health diagnostics
│   ├── driver_upgrade.yml      # NVIDIA driver upgrades
│   ├── firmware_inventory.yml  # Firmware inventory
│   ├── firmware_update.yml     # Firmware updates
│   ├── host_drain.yml          # Kubernetes drain/resume helper
│   ├── mig_management.yml      # MIG status/enable/disable
│   ├── fabric_manager.yml      # Fabric manager service control
│   └── host_facts.yml          # Gather host info for dashboard
├── templates/                  # User config templates
├── scripts/                    # Startup and enrollment helpers
├── backend/                    # FastAPI backend (API + Ansible runner)
└── frontend/                   # Vue 3 capability-driven UI
```

## Security

- **SSH keys**: Private keys stay in a dedicated host SSH agent. A constrained proxy exposes only that dedicated agent to the non-root web container.
- **SSH host trust**: Host key verification is always strict. The UI scans ED25519 keys, requires fingerprint approval, rechecks the key before saving it, and maintains the trusted keys in the persistent data volume.
- **Admin password**: `ADMIN_PASSWORD` is required in every environment and must contain at least 12 characters.
- **JWT tokens**: Tokens expire after 8 hours. `SECRET_KEY` is required in every environment and must contain at least 32 characters.
- **Host SSH credentials**: Prefer SSH keys. One-time bootstrap passwords are used only to install the agent public key and are never stored. Persistent SSH and sudo passwords are Fernet-encrypted in SQLite and passed to the single fleet-scoped Ansible process as a host-keyed map through a mode-0600 named pipe. They are never written to the runtime inventory or command line.
- **Fleet execution**: One Ansible process receives the complete selected-host limit, so playbook `serial`, `run_once`, delegation, and cross-host recap behavior remain effective. Per-host locks prevent overlapping jobs on the same machines.
- **Targeting**: Mutating APIs require either explicit host names or `all_hosts=true`; empty host lists are rejected.
- **User passwords**: Passed through to Ansible, hashed with SHA-512 on the target host, marked `no_log` in playbooks, and redacted from job `extra_vars`.
- **TLS**: For production, put a reverse proxy (nginx, Traefik) with TLS in front of the container.
- **Ansible Vault**: Encrypt sensitive group_vars with `ansible-vault encrypt` for secrets at rest.

## Development

```bash
# Backend (from repo root)
pip install -r backend/requirements.txt
uvicorn backend.main:app --reload

# Database migrations
alembic upgrade head

# Frontend (from frontend/)
cd frontend
npm install
npm run dev
```

The Vite dev server proxies `/api` requests to the backend at `localhost:8000`.

For a UI-only preview with synthetic fleet data, run `node frontend/design-review/preview.mjs`
from the repository root and open `http://127.0.0.1:9012/?theme=light#/devices`
(or `theme=dark`). The preview rejects writes and does not connect to fleet devices.

Choose **Manage → Appearance → System, Light, or Dark** to set the interface appearance.
System is the default and follows OS changes automatically. Explicit choices are saved
in this browser and applied before the page paints, including on the login screen.

Navigation and Devices filters use the shared `.glass-surface` material in
`frontend/src/styles/materials.css`, with light/dark tokens in `variables.css`.
Content panels and popovers stay opaque. Blur requires browser support and an explicit
`prefers-reduced-transparency: no-preference` match; unsupported preference detection,
reduced transparency, increased contrast, and forced colors use solid surfaces.
Set `data-material="opaque"` on `<html>` to exercise the opaque fallback. Keep each
control group on one material rather than nesting backdrop filters.

To run the development checks and install Git hooks:

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt
source .venv/bin/activate
ansible-galaxy collection install -r requirements.yml
npm --prefix frontend ci
make hooks
make check
```

Use Node 22 and Rust 1.85 or newer for `make check`. Pre-commit runs file hygiene,
secret detection, Python correctness checks, and syntax checks for every shell
file. Pre-push runs both test suites and the production frontend build. CI runs the same checks plus Ansible lint,
playbook syntax, production frontend compilation, Rust tests on stable and
1.85, and dependency audits. The backend test wrapper requires Ansible instead
of silently skipping the playbook tests. Run `pre-commit run --all-files
--hook-stage pre-push` to exercise the complete installed push gate.

Job list and overview responses contain summaries; fetch `/api/v2/jobs/{job_id}`
for full logs and result artifacts. Progress polling uses
`/api/v2/jobs/{job_id}/progress`, which avoids loading logs and result files;
the frontend fetches full details when the job completes. Activity stops polling
completed details and uses the saved final log after a stream disconnect.
The fleet dashboard polls devices and a
single job overview independently, retaining the last successful observation
if either request fails.


## Repository review and learning

Use `$server-maintenance-review-and-remediate` in Codex to review changes since
the previous review, inspect Docker logs, fix supported issues, and reconcile
documentation. The versioned [skill](.agents/skills/server-maintenance-review-and-remediate/SKILL.md)
maintains verified lessons, a repository guide, and a run checkpoint. Every run
updates its learning state; workflow rules change when evidence supports them.
It runs when invoked, with no background scheduler.

To collect evidence without performing a review:

```bash
python3 .agents/skills/server-maintenance-review-and-remediate/scripts/collect_evidence.py --repo .
```

Collection reads the existing Compose stack and writes bounded, best-effort
redacted evidence under ignored `data/skill-reviews/`. These files can still
contain private operational details. Collection does not advance the review
checkpoint or change containers, indexes, or managed hosts. Review runs keep
those live actions separate from local code, documentation, and skill updates.

## Embedding Test

```bash
export EMBED_API_KEY="not-used"
export EMBED_MODEL="nvidia/llama-nemotron-embed-vl-1b-v2"
export EMBED_BASE_URL="http://192.168.1.12:8000/v1"

curl "${EMBED_BASE_URL}/embeddings" \
  -H "Authorization: Bearer ${EMBED_API_KEY}" \
  -H "Content-Type: application/json" \
  -d "{
    \"model\": \"${EMBED_MODEL}\",
    \"input\": [\"NVIDIA Dynamo optimizes distributed LLM inference.\"],
    \"encoding_format\": \"float\"
  }"
```
