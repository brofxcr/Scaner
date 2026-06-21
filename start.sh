#!/bin/bash
# Funding Rate Arbitrage Scanner - Startup
cd "$(dirname "$0")"
echo ""
echo "╔══════════════════════════════════════════════════╗"
echo "║     FUNDING RATE ARBITRAGE SCANNER v1.1          ║"
echo "║   Binance · Bybit · Bitget · MEXC · Gate.io      ║"
echo "╚══════════════════════════════════════════════════╝"
echo ""

# Install if needed
python3 -c "import flask, requests" 2>/dev/null || pip install flask requests --break-system-packages -q

echo "→ Starting at http://localhost:5000"
echo "→ First scan begins immediately (takes ~30s)"
echo "→ Press Ctrl+C to stop"
echo ""
python3 app.py
