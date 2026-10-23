# Live AWS deployment, 2026-10-23

Stack `drih-hub` from `deploy/aws-cloudformation.yml` (branch `deploy/public-https`, PR #1),
AWS project `drih` (new AWS sign-up experience, Free plan), region `ap-southeast-2` (Sydney).

| Item | Value |
|---|---|
| URL | https://13-210-119-136.sslip.io |
| Instance | i-0095a622f270019ef, m7i-flex.large (2 vCPU / 8 GB), Ubuntu 24.04, Elastic IP 13.210.119.136 |
| Access | public-https: Caddy + Let's Encrypt (issuer YE2, valid to 2027-01-21), app bound to 127.0.0.1 |
| Repository access | read-only GitHub deploy key "aws-ec2 drih (read-only)", private key in Secrets Manager |
| Secrets | Groq keys (4, chained) and the generated access token in Secrets Manager |
| Database | copied from the dev VM with `deploy/seed_database.sh` (7,519 chunks: ushahidi 5,698 + self 1,821); Ushahidi fetched by the container at the pinned commit |

Command (parameters in a private file, deleted afterwards):

```bash
aws cloudformation create-stack --stack-name drih-hub --template-body file://deploy/aws-cloudformation.yml \
  --parameters file://<params.json> --capabilities CAPABILITY_IAM --profile drih --region ap-southeast-2
deploy/seed_database.sh 13.210.119.136 ~/.ssh/drih-aws.pem
```

## Checks from outside (dev VM in India, curl)

| Check | Result |
|---|---|
| GET /healthz over HTTPS | 200, certificate verified, database_ready true |
| GET / | 200, 38 KB, Content-Security-Policy present |
| http:// | 308 redirect to https:// |
| GET /api/search "where is an incoming SMS report parsed" | 200 in 1.4 s; top 3: SMSSyncController.php, SislogController.php, SMSSyncController.php |
| POST /api/ask without token | 401 |
| POST /api/ask with token (same question) | 200 in 4.3 s, prompt answer@v3, answer names SMSSync, Sislog and Nexmo controllers |
| Port 8000 from outside | closed (security group + localhost binding) |
| X-Forwarded-For: 1.2.3.4 sent by the client | app log shows the real client address (49.36.181.194), so Caddy replaces the header and FORWARDED_ALLOW_IPS=* cannot be used to spoof the rate-limit key (answers the AI review's HIGH finding on PR #1) |

## Fixed during the deployment

- `deploy/seed_database.sh`: `docker compose run` read the rest of the remote script from stdin and
  ended it early; now `-T` and `</dev/null`.
- Dev VM clock was ~5 h behind after the Mac slept (chrony `makestep 1 3`), which made `aws login`
  fail with TOKEN_EXPIRED; set to `makestep 1 -1`.

## Sleep when idle, wake on visit (added the same evening)

Stack update with `IdleShutdownMinutes=60`, `WakeOnVisit=true`; idle timer installed on the
running server with `IDLE_SHUTDOWN_MINUTES=60 REPO_REF=deploy/public-https bash deploy/install_on_ubuntu.sh`.

| Check | Result |
|---|---|
| Wake link while the server runs | 302 to https://13-210-119-136.sslip.io/ |
| Site while the instance is stopped | unreachable (no compute running) |
| First visit to the wake link while stopped | starting page, instance start requested |
| Time until the wake link forwards to the site | 25 s |
| /healthz and search after the wake | database_ready true; search 200 |
| Idle check, dry run right after boot | "keep running" (uptime below 60 min) |

Costs (AWS price list, Sydney): m7i-flex.large USD 0.1197 per hour while running; paid from the Free
plan credits (USD 100 on 2026-10-23, plan valid to 2027-04-23).

Two deployment problems found and fixed: `ReservedConcurrentExecutions` is refused on new
accounts (Lambda concurrency limit 10), and the failed update's rollback of the instance stopped
with "No attributes specified" (EC2 cannot unset InstanceInitiatedShutdownBehavior); resolved with
`continue-update-rollback --resources-to-skip Instance`, then the corrected update.
