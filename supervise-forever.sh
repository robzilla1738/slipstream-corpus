#!/bin/bash
cd /Users/devin/repos/Slipstream
while true; do
  .venv/bin/python src/slipstream.py supervise >> logs/supervisor.log 2>&1
  echo "$(date) supervisor exited rc=$? — restarting in 5s" >> logs/supervisor.log
  sleep 5
done
