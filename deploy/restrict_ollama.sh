#!/usr/bin/env bash
# Restrict the host's Ollama (the app's local fallback model) to this
# machine and its Docker containers. Run once with sudo:
#
#   sudo bash deploy/restrict_ollama.sh
#
# Ollama keeps listening on 0.0.0.0:11434, because the app container reaches
# it through host.docker.internal (the Docker bridge), but systemd's per-unit
# IP firewall (IPAddressDeny/IPAddressAllow, enforced in the kernel) drops
# every packet of the service that is not to or from localhost or a Docker
# network (172.16.0.0/12). Side effect: `ollama pull` cannot download new
# models while this is in place; remove the file below and restart to pull.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo bash $0"; exit 1
fi

DROPIN=/etc/systemd/system/ollama.service.d/restrict-network.conf
install -d /etc/systemd/system/ollama.service.d
cat > "$DROPIN" <<'CONF'
# Written by deploy/restrict_ollama.sh: only this machine and Docker containers may talk to Ollama
[Service]
IPAddressDeny=any
IPAddressAllow=localhost 172.16.0.0/12
CONF
systemctl daemon-reload
systemctl restart ollama
sleep 3
systemctl show ollama -p IPAddressDeny -p IPAddressAllow
if curl -s --max-time 5 http://127.0.0.1:11434/api/version >/dev/null; then
    echo "OK: Ollama answers on localhost"
else
    echo "WARNING: Ollama does not answer on localhost; undo with: sudo rm $DROPIN && sudo systemctl daemon-reload && sudo systemctl restart ollama"
fi
