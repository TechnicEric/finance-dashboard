#!/usr/bin/env bash
set -euo pipefail

cd /opt/finance-dashboard
sudo -u finance git pull origin main
sudo -u finance venv/bin/pip install -r requirements.txt --quiet --no-cache-dir
sudo systemctl restart finance-dashboard
echo "Deployed:"
sudo systemctl status finance-dashboard --no-pager -l
