#!/bin/bash
echo "  Stopping all MYBOT bots..."
pkill -f "bot_exness.py"     2>/dev/null
pkill -f "bot_valetax.py"    2>/dev/null
pkill -f "bot_vantage.py"    2>/dev/null
pkill -f "bot_xlence.py"     2>/dev/null
pkill -f "bot_supremefx.py"  2>/dev/null
pkill -f "bot_weltrade.py"   2>/dev/null
pkill -f "bot_justmarkets.py" 2>/dev/null
pkill -f "watchdog.py"       2>/dev/null
echo "  Done."
