#!/usr/bin/env bash
set -euo pipefail

cd /opt/finance-dashboard
git pull origin main
source venv/bin/activate
pip install -r requirements.txt --quiet
sudo systemctl restart finance-dashboard
echo "Deployed:"
sudo systemctl status finance-dashboard --no-pager -l
