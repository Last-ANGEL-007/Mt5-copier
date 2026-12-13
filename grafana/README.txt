=== MYBOT Grafana Setup ===

1. Install Docker Desktop on Windows
2. cd C:\MYBOT\grafana
3. docker-compose up -d
4. Open http://localhost:3000
5. Login: admin / the GRAFANA_ADMIN_PASSWORD value from your local .env

=== Useful Metrics ===

Queue Size:       mybot_queue_size
Execution Lat:    rate(mybot_execution_latency_ms_sum[5m])
Orders Total:     mybot_executions_total
Circuit Breaker:  mybot_circuit_breaker_open
MT5 Reconnects:   mybot_mt5_reconnects_total
Daily PnL:        mybot_daily_pnl_usd
Balance:          mybot_balance_usd
