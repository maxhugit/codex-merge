# Codex Merge

An always-on home for Codex CLI: connect from the official desktop app over SSH,
pair the ChatGPT mobile app, or use an SSH terminal on your phone. A small private dashboard shows service
health, authenticated SSH sessions, Codex sign-in state and container resources.

## What runs

- Official `@openai/codex`, pinned to the current stable release at image build time.
- Debian Bookworm, Node.js 24, OpenSSH, Git and tmux.
- A read-only dashboard in French, built with Python's standard library.
- Public-key-only SSH as `codex`; root and password SSH logins are disabled.
- A separate unprivileged HTTP process. Codex credentials are never sent to it.
- Persistent `/config` and `/workspace`; no privileged mode or Docker socket.
- Opt-in ChatGPT Remote supervision; restores access after container replacement.

## Install on Unraid

The published image targets **linux/amd64**, as used by Unraid. Use LAN or VPN
access for SSH and the dashboard. The container is an execution environment:
Codex can modify files accessible to its `codex` account. Only mount the projects
you want it to access. The default Codex configuration uses Docker as its sandbox
boundary because nested Linux sandboxes require additional host configuration.

Create a dedicated client key on your computer, if needed:

```sh
ssh-keygen -t ed25519 -f ~/.ssh/codex_merge -C codex-merge
```

Copy **only the `.pub` file** to the NAS. Keep the private key on your computer.
Run the reviewed installer as root on Unraid, replacing the example address:

```sh
bash scripts/install-unraid.sh --bind 192.0.2.10 --authorized-keys /path/to/authorized_keys
```

The installer creates a DockerMan-managed container and a persistent template,
then enables autostart. If CA Auto Update is already configured, it adds only
`codex-merge` to the selected containers; it does not change the existing update
schedule or enable updates for other applications.

Defaults: **SSH 2222**, **dashboard 8186**, **4 CPU cores**, **4 GiB RAM**.
The ports are bound to the specified LAN address. The installer refuses to
replace an existing container or overwrite an existing authorized-keys file.

Alternatively, use `compose.yaml` with Docker Compose installed. Copy
`.env.example` to `.env` on the NAS, set your LAN address, create the directories,
place your public keys in `CONFIG_PATH/authorized_keys`, and run
`docker compose up -d`. A Compose-managed deployment needs its own update
procedure; the DockerMan installer is recommended for CA Auto Update.

## Connect

Add this alias on your Mac (`~/.ssh/config`):

```sshconfig
Host codex-merge
  HostName 192.0.2.10
  Port 2222
  User codex
  IdentityFile ~/.ssh/codex_merge
  IdentitiesOnly yes
  ServerAliveInterval 30
```

Sign in once, directly on the NAS environment:

```sh
ssh -t codex-merge 'codex login --device-auth'
```

Then add `codex-merge` in the desktop app's **Settings → Connections → SSH**
and select a folder under `/workspace`. The remote `codex` executable is on
the login shell's PATH.

On a phone, use an SSH client to the same host and port. For a terminal session
that survives disconnects:

```sh
tmux new-session -A -s codex
codex
```

### ChatGPT on your phone

Use the same ChatGPT account and workspace on Codex and your phone. With a
current ChatGPT mobile app, enable Remote and generate a temporary manual code
from an SSH session as `codex`:

```sh
codex-mobile enable
codex-mobile pair
```

In ChatGPT, open **Codex / Remote → Add connection** and choose manual code
entry on the scanner screen. Enter `manualPairingCode` before `expiresAt`; run
`codex-mobile pair` again if it expires. Device pairing is still performed by
the official Codex service and depends on account/workspace availability. No
code is stored in this repository, the dashboard, or container logs.

From the Unraid host terminal, use the same commands inside the container:

```sh
docker exec --user codex -e HOME=/home/codex codex-merge codex-mobile enable
docker exec --user codex -e HOME=/home/codex codex-merge codex-mobile pair
```

`codex-mobile status` shows the last relay state. `codex-mobile disable` turns
off restoration and Remote access without deleting Codex's device pairings.
Remote access is **off by default** on new installs; there is no public
app-server port to configure. The dashboard reports relay availability, not
whether a particular phone is connected.

#### Persistence across updates

The opt-in flag is `/config/home/.codex/codex-merge-mobile.json`. Codex retains
its login, device identities, pairings and chats in the same persistent Codex
home. Keep the **entire `/config` mount**, the same `codex` UID/GID, and the same
account when replacing the container; never delete or recreate that home as
part of an update. Back it up privately.

The container supervisor starts an unprivileged mobile worker at boot. After
login it starts the official app-server when needed and restores the relay.
When a desktop SSH connection already owns the app-server, it enables Remote
on that existing server without replacing it or interrupting its tasks.
Temporary failures retry automatically. An update still interrupts active
connections and work; access resumes after startup, with existing pairings
provided Codex and the account continue to accept them. A sign-out, revoked
device, expired/rejected account authorization, incompatible upstream change,
or loss of `/config` can still require intervention or pairing again.

SSH terminals and mobile/desktop chats are different interfaces; pairing does
not mirror an interactive terminal session. See the [official CLI Remote
reference](https://learn.chatgpt.com/docs/cli/reference#codex-remote-control).

### Outbound SSH to your servers

Generate a separate key for each destination **inside the container as `codex`**:

```sh
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_myserver -C codex-merge:myserver
```

Install only its `.pub` on the destination server, preserving existing authorized
keys. For unattended access, leave the passphrase empty; keep the private key in
the persistent home. Add an alias to `/home/codex/.ssh/config`:

```sshconfig
Host myserver
  HostName server.example.com
  User debian
  IdentityFile ~/.ssh/id_ed25519_myserver
  IdentitiesOnly yes
  BatchMode yes
  StrictHostKeyChecking yes
  ConnectTimeout 10
  ServerAliveInterval 30
```

Verify the destination's public host key through an existing trusted connection,
then put it in `~/.ssh/known_hosts`. Use mode `0700` for `.ssh` and `0600` for
private keys and SSH configuration. Test with `ssh myserver 'hostname; id -un'`.

Declare the alias, destination user and permitted use in the persistent global
Codex instructions at `/home/codex/.codex/AGENTS.md`, so new tasks know which
connection to use. Keep private keys and server-specific configuration out of
this public repository.

The home directory maps to `/config/home`: outbound keys, host trust, aliases
and instructions survive updates when the same `/config` mount is retained.
Also persist `authorized_keys` on each destination. On Unraid, verify that root's
file resolves into `/boot/config/ssh/root/authorized_keys`. Updates interrupt
active SSH commands; fresh connections reuse the saved keys. Revoking a key or
changing a server's host key still requires updating the configuration.

## Status dashboard

Open `http://YOUR_NAS_LAN_IP:8186`. Retrieve its generated password on the NAS:

```sh
docker exec codex-merge cat /config/dashboard.token
```

The password is never printed in container logs. It authenticates only the
status page, and is unrelated to your SSH key or ChatGPT account. Cookies are
HttpOnly and SameSite=Strict, login is rate-limited, and the page offers no shell,
file browsing or administration endpoints. Use a VPN, HTTPS reverse proxy or
an SSH tunnel on an untrusted network. When serving behind HTTPS, set
`DASHBOARD_SECURE_COOKIE=true`.

The page updates every five seconds. It shows authenticated SSH channels,
including noninteractive desktop connections; it does not count unauthenticated
TCP connections. CPU and memory refer to the **container**, and disk capacity
refers to the filesystem backing `/workspace`. A logged-out Codex account is
shown as requiring sign-in, not as a server failure.

`GET /healthz` is public but returns only `ok` or `unavailable`. Detailed status
requires authentication. Stale collector data makes the health check fail.

## Automated image updates

GitHub Actions runs on main pushes, manually, and daily at **00:23 UTC**:

1. Resolve the latest stable Codex release from the official npm package.
2. Run authentication, mobile opt-in, protocol, and session-tracking tests.
3. Rebuild with a fresh base image and fresh Debian packages.
4. Test actual SSH login, the Codex app-server handshake, root denial, dashboard authentication, connection
   tracking, resource limits and persistence across container replacement.
5. Publish the exact tested image to `ghcr.io/maxhugit/codex-merge:latest` and
   `codex-VERSION-build-RUN_NUMBER`. Failed builds never replace `latest`.

The built-in GitHub `GITHUB_TOKEN` publishes the image; no NAS credentials or
personal access token are needed in this repository. On first publication,
check that the GHCR package visibility is **public**, so Unraid can pull without
registry credentials. Image visibility is separate from repository visibility.

Configure **CA Auto Update** on Unraid to check after the build window, with
`codex-merge` selected. Updates stop and recreate the container: active tasks are
interrupted, while durable conversation history and projects survive. tmux does
not survive container replacement. Update during an idle period.

GitHub may disable scheduled workflows in public repositories after 60 days
without repository activity. Check Actions periodically and re-enable the
schedule if GitHub disables it. Dependabot proposes action/base-image updates;
those proposals still need review and merging.

For rollback, change the image in DockerMan to an earlier immutable
`codex-VERSION-build-RUN_NUMBER` tag and apply it. Temporarily exclude this
container from automatic updates while investigating the issue.

## Persistent state and secrets

| Path | Purpose | Owner |
| --- | --- | --- |
| `/config/authorized_keys` | Allowed public client keys | root |
| `/config/ssh/` | SSH server private identity | root, mode 0700 |
| `/config/dashboard.token` | Dashboard password | root, mode 0600 |
| `/config/home/.codex/` | Codex configuration, login, conversations and global `AGENTS.md` | codex, mode 0700 |
| `/config/home/.ssh/` | Outbound private keys, SSH aliases and trusted host keys | codex, mode 0700 |
| `/workspace` | Projects | configured PUID/PGID |

Back up the two NAS directories privately. Never commit them, include them in
a Docker build context, upload them as CI artifacts, or print their contents in
public issues. The Docker context uses an allowlist and contains only the
Dockerfile and `container/`. SSH host keys are created at first boot, never at
image build time. Restart the container after updating `authorized_keys` or
rotating `dashboard.token`.

## Local development

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
docker build --build-arg CODEX_VERSION=YOUR_STABLE_VERSION -t codex-merge:test .
python3 tests/smoke.py codex-merge:test
```

No production credentials or model calls are needed for tests. The dashboard
uses no frontend framework, CDN or external analytics.

## License

MIT for this project. Bundled tools retain their respective licenses. This is
an independent deployment project, not an official OpenAI product.
