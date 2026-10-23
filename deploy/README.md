# Deploying the assistant as a live service

The whole stack is one Docker container (web UI + API + ChromaDB +
embedding model). `deploy/install_on_ubuntu.sh` turns a fresh Ubuntu
machine into a running instance. Read **Security** below before the port is
reachable from any network: the LLM endpoints spend your Groq keys.

## Requirements

| | Minimum | Recommended |
|---|---|---|
| CPU | 2 vCPU | 4 vCPU (ingestion is CPU-bound) |
| RAM | 4 GB | 8 GB |
| Disk | 15 GB | 20 GB (image ≈ 3.2 GB, Ushahidi + DB ≈ 0.3 GB) |
| OS | Ubuntu 22.04 / 24.04 | |
| Open port | 8000 (or `PORT`), for your own address only | 443 through a TLS reverse proxy |

On AWS this is an `m7i-flex.large` or `t3.large` (2 vCPU / 8 GB) or a `c5.xlarge` (4 vCPU / 8 GB).
First start fetches Ushahidi at the pinned commit and builds the vector
database: ~20–40 min on 4 vCPU. Every later start is instant because the
data lives in the `rag-data` Docker volume.

## Security

The app serves plain HTTP on port 8000. Out of the box (no settings) it is
meant for one person on a private machine. For anything other people can
reach:

1. **Set `HUB_ACCESS_TOKEN`** (`openssl rand -hex 32`). The LLM endpoints
   (`POST /api/ask`, `/api/explain`, `/api/refactor`) then answer `401` unless
   the request carries the header `X-Hub-Token: <token>`; the web page asks
   each browser for the token once and keeps it in `localStorage`.
   `HUB_ACCESS_SCOPE=api` requires it on every `/api/*` endpoint (search and
   stats too). Give the token only to the people who should spend the keys;
   to rotate it, change it in `.env` and run `docker compose up -d`.
2. **Keep the rate limits** (on by default): `LLM_RATE_LIMIT=20/minute`
   requests per client address and `LLM_MAX_CONCURRENT=4` LLM requests at a
   time; over either limit the API answers `429` with `Retry-After`. Search,
   stats and `/healthz` are never limited. The limiter is in memory, per
   process.
3. **Restrict the firewall / security group** to your own address or your
   team's range. Never open port 8000 to `0.0.0.0/0`: the CloudFormation
   template refuses it.
4. **Put TLS in front for anything public.** A reverse proxy on the same
   machine terminates HTTPS and is the only way in; publish the app on
   localhost only and let it trust the proxy's `X-Forwarded-For`, so the rate
   limit sees real client addresses. With Caddy (automatic HTTPS):
   ```bash
   # /opt/disaster-response-rag/.env (root-only)
   BIND_ADDRESS=127.0.0.1        # docker publishes 8000 on this machine only
   FORWARDED_ALLOW_IPS=*         # only with a proxy that replaces X-Forwarded-For (see below)
   ```
   ```text
   # /etc/caddy/Caddyfile
   hub.example.org {
       reverse_proxy 127.0.0.1:8000
   }
   ```
   Only use `FORWARDED_ALLOW_IPS=*` with a proxy that **replaces** the
   client's `X-Forwarded-For` (Caddy does for untrusted clients). With `*`,
   uvicorn takes the leftmost address of that header; nginx
   (`$proxy_add_x_forwarded_for`), Apache and AWS ALB **append** the real
   address after whatever the client sent, so a client could pick a new
   rate-limit identity per request. With those proxies, trust only the
   proxy's address instead of `*` (e.g. `FORWARDED_ALLOW_IPS=172.17.0.1`, the
   Docker bridge gateway, or the ALB's subnet), or have nginx set
   `proxy_set_header X-Forwarded-For $remote_addr;`.
   Note: `GET /api/search` and `GET /api/sourcegraph` are not rate-limited;
   set `HUB_ACCESS_SCOPE=api` to require the token for them too on a public
   server.
   Then `docker compose up -d`, open TCP 80/443 in the security group and
   close 8000. Without `BIND_ADDRESS`, port 8000 stays published on every
   interface and the proxy can be bypassed.
5. **Bind Ollama before exposing the machine.** The optional local fallback
   model runs in Ollama on the host. The dev VM's systemd unit sets
   `OLLAMA_HOST=0.0.0.0:11434`, so anyone on the network can use that model
   without any token. Bind it to `127.0.0.1` when only host processes use it,
   or to the Docker bridge address (`172.17.0.1:11434`, the address behind
   `host.docker.internal`) so the app container keeps its fallback, then
   restart Ollama. `sudo bash deploy/restrict_ollama.sh` does the
   equivalent without moving the address: a systemd IP firewall lets only
   localhost and Docker networks reach the service. By hand:
   ```bash
   sudo systemctl edit ollama      # [Service] Environment="OLLAMA_HOST=172.17.0.1:11434"
   sudo systemctl restart ollama && ss -ltn | grep 11434
   ```
   (or block 11434 for everything but the Docker networks in the host
   firewall).
6. **Secrets stay out of user data, URLs and shell history**: see the next
   section. The page itself sends a Content-Security-Policy and loads its
   CDN libraries pinned with Subresource Integrity (`rag/app.py`).

## Credentials: the private repository and the keys

`Anmol1-stack/disaster-response-intelligence-repo-hub` is private. Do **not**
use `REPO_URL=https://<user>:<token>@github.com/...`: git stores that URL,
token included, in `.git/config`, and it shows up in the process list. Pick
one of:

- **Read-only deploy key (preferred)**: on the server
  `ssh-keygen -t ed25519 -N '' -f /root/.ssh/drih_deploy_key`, add the `.pub`
  file under the repository's Settings → Deploy keys (read access only),
  check GitHub's SSH host key fingerprints against its documentation, then:
  ```bash
  export GIT_SSH_COMMAND='ssh -i /root/.ssh/drih_deploy_key -o IdentitiesOnly=yes'
  git clone git@github.com:Anmol1-stack/disaster-response-intelligence-repo-hub.git /opt/disaster-response-rag
  REPO_URL=git@github.com:Anmol1-stack/disaster-response-intelligence-repo-hub.git bash /opt/disaster-response-rag/deploy/install_on_ubuntu.sh
  ```
- **Read-only token in a root-only file**: a fine-grained token with
  Contents: read-only on this one repository:
  ```bash
  install -d -m 700 /root/.config/drih
  install -m 600 /dev/null /root/.config/drih/github-token
  nano /root/.config/drih/github-token       # paste the token here, not on a command line
  ```
  Copy `deploy/install_on_ubuntu.sh` to the server (`scp`) and run it with
  `GIT_TOKEN_FILE=/root/.config/drih/github-token`: it clones (and later
  updates) the repository through a `GIT_ASKPASS` helper, so the token never
  appears in `.git/config`, the remote URL or a command line; it refuses a
  token file other users can read. The CloudFormation template does the same
  (parameter `GitHubToken`).

**Groq keys and the access token** never go into EC2 user data in plain text
(user data is readable by every process on the instance and by anyone with
`ec2:DescribeInstanceAttribute`). Either store them in Secrets Manager or
SSM Parameter Store and let the instance role read them at boot (the
CloudFormation template does this), or type them over SSH without echo:

```bash
read -rs GROQ_API_KEYS && export GROQ_API_KEYS     # not shown, not in the shell history
```

The install script writes them to `/opt/disaster-response-rag/.env`
(mode 600, root only), which is never committed.

## AWS with one click: CloudFormation

`deploy/aws-cloudformation.yml` creates the instance (default
`m7i-flex.large`, 2 vCPU / 8 GB, free-plan eligible on accounts created after
2025-07-15), a fixed public IP (Elastic IP), the security group, the 20 GB
disk, Secrets Manager secrets for the Groq key(s), a generated access token
(`HUB_ACCESS_TOKEN`) and the optional repository credential, and an instance
role that may read exactly those secrets, then runs the install script as
user data. No secret appears in user data or in the stack's plain-text
parameters (`cfn-lint`: no findings). It needs an AWS account with a default
VPC, and the stack must be allowed to create the IAM role (the
**CAPABILITY_IAM** checkbox in the console, or the flag below).

**Access** decides who can reach the site:

| Access | Open ports | URL |
|---|---|---|
| `public-https` (default) | 80 and 443 to everyone; 22 to `AllowedCidr` | `https://<DomainName>`, or `https://<ip-with-dashes>.sslip.io` without a domain |
| `private-http` | 22 and `AppPort` to `AllowedCidr` | `http://<ip>:8000` |

With `public-https`, Caddy on the instance obtains the certificate
automatically and is the only way in: the app listens on localhost
(`BIND_ADDRESS=127.0.0.1`, `FORWARDED_ALLOW_IPS=*`, safe because Caddy
replaces `X-Forwarded-For`). Search works for every visitor; asking,
Explain and Refactor need the access token. `sslip.io` is a free DNS name
that resolves to the IP written in it, so no domain is needed. For your own
domain set **DomainName** and create a DNS A record pointing to the
**PublicIp** output (Caddy retries until the record resolves).

**Private repository:** the instance needs read access. Either a read-only
deploy key (`ssh-keygen -t ed25519 -N "" -f key`, add `key.pub` under the
repository's Settings, Deploy keys, without write access), passed as
`GitHubDeployKey="$(base64 -w0 key)"` with
`RepoUrl=git@github.com:owner/repo.git`, or a fine-grained read-only token
in **GitHubToken** with the https `RepoUrl`.

From the AWS CLI:

```bash
aws cloudformation deploy --stack-name rag-assistant --region ap-southeast-2 \
  --template-file deploy/aws-cloudformation.yml --capabilities CAPABILITY_IAM \
  --parameter-overrides AllowedCidr=203.0.113.4/32 KeyPairName=my-key \
      RepoUrl=git@github.com:Anmol1-stack/disaster-response-intelligence-repo-hub.git \
      GitHubDeployKey="$(base64 -w0 ~/.ssh/drih-deploy-key)" \
      GroqApiKeys="$(cat ~/.secrets/groq-keys)"
aws cloudformation describe-stacks --stack-name rag-assistant --region ap-southeast-2 --query 'Stacks[0].Outputs'
```

In the console: **CloudFormation, Create stack, Upload a template file**,
then the same parameters (the secret ones are hidden).

**Skip the first database build** (about an hour on 2 vCPU): when the
install log shows `[deploy] done`, copy the database of a machine that has
one:

```bash
deploy/seed_database.sh <PublicIp> ~/.ssh/my-key.pem
```

The container then fetches the Ushahidi checkout by itself
(`rag/docker-entrypoint.sh`) and reports `database_ready` within a minute or
two.

**Sleep when idle, wake on visit** (defaults `IdleShutdownMinutes=60`,
`WakeOnVisit=true`): a timer on the instance powers it off after 60 minutes
without a request to `/api/` (the page calls `/api/stats` as soon as a person
opens it; health checks and bots that do not run the page do not count), and
EC2 turns that into a stop, so compute stops costing money. Share the
**WakeUrl** output instead of AppUrl: a small Lambda function that starts the
stopped instance, shows a "starting" page that reloads itself, and forwards
to the site once `/healthz` reports the database ready (about two minutes).
While stopped, only the disk, the Elastic IP and the secrets cost money. Check
the timer with `sudo DRY_RUN=1 /usr/local/sbin/drih-idle-shutdown 60
/opt/disaster-response-rag`; `IDLE_SHUTDOWN_MINUTES=0` with the install
script removes it.

Delete the stack to remove everything (the instance, the IP, the disk, the
security group, the secrets, the roles and the wake function). The first-start log is
`/var/log/rag-install.log`. Cost: an `m7i-flex.large` running all month is
roughly USD 70 in us-east-1 (less in some regions), plus the public IPv4
address; on the free plan it is paid from the sign-up credits. Stop the
instance when nobody needs the site; the IP and the URL stay the same.

## AWS EC2 by hand, step by step

1. **Launch an instance:** Ubuntu 24.04 AMI, `t3.large` or larger, 20 GB
   gp3 disk, a key pair you own.
2. **Security group:** allow inbound TCP 22 and TCP 8000 from your IP only
   (or your team's range). For public access use 443 through a TLS proxy
   (**Security**).
3. **Secrets:** create a SecureString parameter (or a Secrets Manager
   secret) for the Groq key(s), e.g. `/drih/groq-api-keys`, and give the
   instance a role that may `ssm:GetParameter` that one parameter (the default
   `aws/ssm` key needs no extra KMS permission).
4. **Install over SSH** (`sudo -i` first), with the repository credentials
   from the previous section and the install script copied to the server:
   ```bash
   GROQ_API_KEYS=$(aws ssm get-parameter --name /drih/groq-api-keys --with-decryption \
       --query Parameter.Value --output text) && export GROQ_API_KEYS
   export HUB_ACCESS_TOKEN=$(openssl rand -hex 32)
   GIT_TOKEN_FILE=/root/.config/drih/github-token bash install_on_ubuntu.sh
   grep HUB_ACCESS_TOKEN /opt/disaster-response-rag/.env      # the token to hand out
   ```
   The AWS CLI is a snap on Ubuntu 24.04 (`snap install aws-cli --classic`).
   User data may run the same commands: the secret is fetched at boot, it is
   never written into the user data itself.
5. **Wait for the database:** `curl http://localhost:8000/healthz` returns
   `"database_ready": true` when ingestion has finished. Watch progress
   with `docker compose -f /opt/disaster-response-rag/docker-compose.yml logs -f`.
6. **Open** `http://<public-ip>:8000` and paste the access token when the
   page asks for it.

## Any other VM / bare Ubuntu

With the install script copied to the machine, or from a clone of the
repository (credentials as above):

```bash
sudo -i
read -rs GROQ_API_KEYS && export GROQ_API_KEYS
export HUB_ACCESS_TOKEN=$(openssl rand -hex 32)
bash deploy/install_on_ubuntu.sh
```

All settings the script understands are listed at its top. Values given in
the environment are written to `.env`; values not given keep what `.env`
already has, so a later update run needs none of them.

## Operating it

| Task | Command (in `/opt/disaster-response-rag`, as root) |
|---|---|
| Logs | `docker compose logs -f` |
| Stop / start | `docker compose stop` / `docker compose start` |
| Update to latest code | `GIT_TOKEN_FILE=/root/.config/drih/github-token bash deploy/install_on_ubuntu.sh` (keeps the DB and `.env`; no token file with a deploy key) |
| Rebuild the vector DB | `docker compose exec rag python ingestion.py` |
| Change the Groq key | edit `.env`, then `docker compose up -d` (CloudFormation: rotate the secret, then the same) |
| Rotate the access token | new value for `HUB_ACCESS_TOKEN` in `.env`, then `docker compose up -d`; browsers with the old token are asked again |
| Health | `curl localhost:8000/healthz`, `curl localhost:8000/api/stats` |

The container restarts automatically after a reboot (`restart: unless-stopped`).

## Production notes

- Groq keys are read from `.env`, which is never committed (`GROQ_API_KEYS=k1,k2,...`
  tried in order). Rotate a key from the Groq console if it leaks.
- Optional local fallback: install Ollama on the host and set `OLLAMA_MODEL`
  (e.g. `llama3.2:3b`); the container reaches it via `host.docker.internal`.
  Bind Ollama as described in **Security**, point 5.
- Without a key the service still answers with search results, so a
  deployment never goes fully dark when the LLM provider is down.
- `scripts/smoke_test_compose.sh` verifies the exact one-command start
  used here, from scratch, and writes `reports/compose-smoke-<date>.log`.
