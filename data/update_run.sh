#!/bin/zsh
cd "/Users/aaditeshkadu/Desktop/Dev Projects/Quant"
export PYTHONUNBUFFERED=1
B=.venv/bin/investbot
step() { echo "=== STEP $1 $(date '+%H:%M:%S')"; }
step "1/5 rate-all"; $B rate-all || echo "STEP FAILED rate-all"
step "2/5 backtest"; $B backtest || echo "STEP FAILED backtest"
step "3/5 trends"; $B trends --top 10 || echo "STEP FAILED trends"
step "4/5 pdf"; $B trends-pdf || echo "STEP FAILED pdf"
step "5/5 gaps"; $B gaps --top 10 || echo "STEP FAILED gaps"
.venv/bin/python -c "
import sqlite3; from investbot.analysis import daily
a = daily.snapshot_and_alerts(sqlite3.connect('data/investbot.db'))
print('ALERTS', len(a)); [print(' ', x[1], x[2], x[5]) for x in a[:40]]"
echo "=== ALL DONE $(date '+%H:%M:%S')"
