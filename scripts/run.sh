#!/bin/zsh
# Daily entry point for cron / launchd. Logs go to data/logs/.
export PATH="$HOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "${0:A:h}/.."
mkdir -p data/logs
/usr/bin/env python3 daily.py "${@:-all}" >> data/logs/scheduler.out 2>&1
