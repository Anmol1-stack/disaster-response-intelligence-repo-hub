# Self-hosting Sourcegraph (optional)

> **Not run on the dev VM.** The VM has 4 CPUs, about 5.4 GB of RAM and a small
> disk, and the project rule is "no model or image downloads". Everything below
> is a prepared configuration, not a verified deployment. **Verify image size,
> memory and disk needs against Sourcegraph's documentation for the version you
> deploy before use.**

The hub works without this: by default it queries the public
`https://sourcegraph.com`, which indexes `github.com/ushahidi/platform` at the
pinned commit (see `docs/sourcegraph.md`). A self-hosted instance is worth it
when you need:

- your own rate limits (the public instance throttled anonymous searches to
  about 60 s per query after a burst on 2026-10-21);
- private repositories (this project's own repository is private);
- queries that never leave your network.

Files: `docker-compose.sourcegraph.yml` (repository root) and this guide.

## What was checked (2026-10-21, metadata only, nothing pulled)

| check | result |
|---|---|
| Docker Hub tag `sourcegraph/server:6.12.5040` | exists, status active, pushed 2026-02-10, compressed size 1,169,867,654 bytes (about 1.17 GB), `linux/amd64` only |
| image configuration (registry manifest) | entrypoint `/sbin/tini -- /server`; no exposed ports or volumes are declared in the image, so port 7080 and the two volume paths below follow Sourcegraph's long-standing single-container instructions: confirm them for this version |
| Sourcegraph deployment overview (`sourcegraph.com/docs/admin/deploy`) | recommends Sourcegraph Cloud, Kubernetes (Helm) and Docker Compose; the old single-container page now redirects there. Treat the single container as a local evaluation setup, not a production deployment |
| `docker compose -f docker-compose.sourcegraph.yml config` | valid (Docker Compose 2.40) |

## Resource needs (estimates to verify)

| resource | estimate | note |
|---|---|---|
| RAM | about 4 GB or more for the Sourcegraph container alone | the hub container used 612 MiB at idle on the dev VM (`docker stats`, 2026-10-21); the local fallback model `llama3.2:3b` (a 2.0 GB model) also needs memory while loaded |
| CPU | 2 or more cores | cloning and indexing are CPU-bound |
| disk | 1.17 GB compressed image (larger unpacked), plus the clone and search index of `ushahidi/platform`, plus Sourcegraph's databases | the dev VM had 18 GB free |
| architecture | `linux/amd64` | the tag has no ARM image |

On the dev VM (5.4 GB in total) this does not fit next to the hub. A second
machine with clearly more free memory than the estimate above is the realistic
place to run it.

## Steps

### 1. Start the container

```bash
docker compose -f docker-compose.sourcegraph.yml up -d
docker compose -f docker-compose.sourcegraph.yml logs -f sourcegraph   # first start takes a few minutes
curl -sI http://localhost:7080 | head -1                               # answers once the web UI is up
```

The compose file uses its own project name (`drih-sourcegraph`), so its
container, network (`drih-sourcegraph_default`) and volumes
(`drih-sourcegraph_sourcegraph-config`, `drih-sourcegraph_sourcegraph-data`)
never mix with the app's `docker-compose.yml` in the same directory.

### 2. Create the site-admin account

Open `http://localhost:7080`. The first account created becomes the site admin.
Both ports are published on `127.0.0.1` only, so nobody else on the network can
claim it. From a laptop, forward the port like the hub's 8080 (VS Code PORTS
panel or `ssh -L 7080:localhost:7080 <vm>`).

### 3. Add `github.com/ushahidi/platform` as a code host

Site admin → code host connections → add a **GitHub** connection with a
configuration like the one below (menu names differ between Sourcegraph
versions; the steps in this guide were not clicked through on a live instance):

```json
{
  "url": "https://github.com",
  "token": "<GitHub token with read access to public repositories>",
  "repos": ["ushahidi/platform"]
}
```

- The repository then appears as `github.com/ushahidi/platform`, which is the
  hub's default `SOURCEGRAPH_REPO`. If your instance names it differently, set
  `SOURCEGRAPH_REPO` to that name.
- To search this project's code as well, add
  `"Anmol1-stack/disaster-response-intelligence-repo-hub"` to `repos` (the token
  must be able to read that private repository). The hub's client searches only
  `SOURCEGRAPH_REPO`; use the Sourcegraph web UI for the second repository.
- Store the GitHub token only in the Sourcegraph configuration, never in this
  repository.

### 4. Wait for clone and indexing, then test in the web UI

Site admin → repositories shows the clone and index status. When it is done,
this search should return `src/Ushahidi/Contracts/EntityExists.php`:

```text
repo:^github\.com/ushahidi/platform$ type:symbol EntityExists
```

### 5. Create an access token

User menu → settings → access tokens → generate a token. The hub sends it as
`Authorization: token <value>` (`rag/sourcegraph.py`).

### 6. Point the hub at the instance

Hub running on the host (`python app.py` listens on 8000):

```bash
cd rag
SOURCEGRAPH_URL=http://localhost:7080 SOURCEGRAPH_TOKEN=<token> python app.py
```

or put both lines in the project's `.env` (gitignored; `config.py` reads it at
start-up, and variables already set in the environment win):

```text
SOURCEGRAPH_URL=http://localhost:7080
SOURCEGRAPH_TOKEN=<token>
```

Hub running in Docker: inside a container `localhost` is the container itself,
and the `.env` file is not copied into the image. Join the two containers on
one network and pass the variables to the app container:

```bash
docker network connect drih-sourcegraph_default drih-app     # drih-app = the dev VM's hub container
# recreate the app container with
#   -e SOURCEGRAPH_URL=http://sourcegraph:7080 -e SOURCEGRAPH_TOKEN=<token>
```

With the repository's `docker-compose.yml`, put the variables in the `.env`
next to it (or the shell): the `rag` service passes `SOURCEGRAPH_URL`,
`SOURCEGRAPH_TOKEN`, `SOURCEGRAPH_REV` and `SOURCEGRAPH_MAX_ATTEMPTS` through
when they are set, and leaves them unset otherwise (so the defaults, the
public instance and the pinned commit, still apply). Inside that container
the instance is `http://sourcegraph:7080` once both containers share the
`drih-sourcegraph_default` network.

### 7. Verify from the hub's side

```bash
cd rag
SOURCEGRAPH_TOKEN=<token> python tools/sourcegraph_eval.py --instance http://localhost:7080 \
    --questions 1,8,31 --output ../reports/sourcegraph-selfhosted-check.md
curl -s http://localhost:8000/api/stats | python3 -c 'import json,sys; print(json.load(sys.stdin)["sourcegraph"])'
```

`--instance` sets the base URL; the token is read from `SOURCEGRAPH_TOKEN`.
`/api/stats` reports the instance the running app uses.

## The pinned revision

The hub pins every query to the commit the vector database was built from
(`SOURCEGRAPH_REV`, default `78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382`), so
Sourcegraph results, the local index and the benchmark's ground truth describe
the same code. Sourcegraph's fast indexed search covers the default branch; if
that commit is not the head of the default branch on your instance, a pinned
query may be answered by the slower unindexed search. Setting `SOURCEGRAPH_REV=`
(empty) searches the default branch instead, at the price of results that may
no longer match the indexed snapshot.

## Stop and clean up

```bash
docker compose -f docker-compose.sourcegraph.yml down       # stop, keep configuration and data
docker compose -f docker-compose.sourcegraph.yml down -v    # also delete both volumes (clone, index, accounts)
```

## Security and licensing notes

- Keep both ports on `127.0.0.1` unless the instance sits behind authentication
  you control; Grafana on 3370 is an admin tool.
- The Sourcegraph access token and the GitHub token are secrets: `.env` only,
  never committed, never pasted into reports.
- Sourcegraph's licence and free-tier terms for self-hosted instances have
  changed between releases; check the current terms before relying on it.

## Troubleshooting

| symptom | likely cause | what to check |
|---|---|---|
| `/api/sourcegraph` answers 502 "Could not reach http://localhost:7080" | the app runs in a container, or Sourcegraph is still starting | step 6 (container networking); `docker compose -f docker-compose.sourcegraph.yml logs sourcegraph` |
| 502 "Sourcegraph returned HTTP 401" | missing or wrong token | `SOURCEGRAPH_TOKEN`, token not revoked |
| every query returns nothing | repository name differs from `SOURCEGRAPH_REPO`, or cloning is not finished | the repository name in the web UI; site admin → repositories |
| `type:symbol` queries return nothing while content queries work | symbols not indexed yet | wait for indexing; test the symbol query in the web UI |
| pinned queries are slow | the pinned commit is not the indexed default-branch head | "The pinned revision" above |
