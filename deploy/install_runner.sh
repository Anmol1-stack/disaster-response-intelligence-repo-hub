#!/bin/bash
# Install the GitHub Actions runner ON the live AWS server, so
# .github/workflows/deploy.yml can update the live site after CI passes.
# Run from the dev VM (it has the gh login and the server's SSH key):
#
#   bash deploy/install_runner.sh
#
# The runner connects out to GitHub; the server's firewall stays as it is.
# Remove it later with: ssh ... 'cd /opt/actions-runner && sudo ./svc.sh stop && sudo ./svc.sh uninstall'
set -euo pipefail
REPO=Anmol1-stack/disaster-response-intelligence-repo-hub
SERVER=ubuntu@13.210.119.136
KEY=~/.ssh/drih-aws.pem

echo "== waking the server"
curl -sS -m 60 -o /dev/null https://dpetxv5iwvrqcccjpxvd7vu3p40khmtp.lambda-url.ap-southeast-2.on.aws/ || true
sleep 30

V=$(gh api repos/actions/runner/releases/latest --jq .tag_name | sed 's/^v//')
TOKEN=$(gh api -X POST "repos/$REPO/actions/runners/registration-token" --jq .token)
echo "== installing runner $V on the server"

ssh -i "$KEY" "$SERVER" "set -e
sudo mkdir -p /opt/actions-runner && sudo chown ubuntu:ubuntu /opt/actions-runner && cd /opt/actions-runner
curl -sSL -o runner.tgz https://github.com/actions/runner/releases/download/v$V/actions-runner-linux-x64-$V.tar.gz
tar xzf runner.tgz && rm runner.tgz
./config.sh --unattended --url https://github.com/$REPO --token $TOKEN --name drih-live-server --labels drih-live --replace
sudo ./svc.sh install ubuntu && sudo ./svc.sh start"

echo "== runners registered on GitHub"
gh api "repos/$REPO/actions/runners" --jq '.runners[]|"\(.name): \(.status)"'
