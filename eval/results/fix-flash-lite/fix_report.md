# fix_resolved eval: gemini-3.5-flash-lite

- **fix_resolved: 7/10** (70%)
- right action proposed: 7/10
- median time from alert to resolved: 252s (auto-approved; includes the 60 s the alerts must stay clear)

| scenario | expected | proposed | final state | fixed | time | outcome |
|---|---|---|---|---|---|---|
| payment_latency | restart_service(payment-service) | none | escalated | ❌ | - | No safe automatic action; needs a human. Suggested: Investigate payment-service code or co |
| payment_errors | restart_service(payment-service) | none | escalated | ❌ | - | No safe automatic action; needs a human. Suggested: Investigate the payment-service applic |
| payment_down | restart_service(payment-service) | restart_service(payment-service) | resolved | ✅ | 261s | Restarted payment-service; healthy again after 8s. Alerts cleared and stayed clear for 60s |
| bad_deploy | rollback_deploy(order-service) | rollback_deploy(order-service) | resolved | ✅ | 269s | Rolled back order-service back to version 1.0.0 with default config; healthy again after 1 |
| db_lock | none | none | escalated | ✅ | - | No safe automatic action; needs a human. Suggested: Investigate slow database queries, loc |
| wrong_payment_url | rollback_deploy(order-service) | rollback_deploy(order-service) | resolved | ✅ | 252s | Rolled back order-service back to version 1.0.0 with default config; healthy again after 1 |
| gateway_timeout | rollback_deploy(gateway-service) | rollback_deploy(gateway-service) | resolved | ✅ | 233s | Rolled back gateway-service back to version 1.0.0 with default config; healthy again after |
| memory_leak | restart_service(order-service) | restart_service(order-service) | resolved | ✅ | 192s | Restarted order-service; healthy again after 10s. Alerts cleared and stayed clear for 60s. |
| cpu_hog | restart_service(payment-service) | none | escalated | ❌ | - | No safe automatic action; needs a human. Suggested: No action needed as the incident has s |
| noisy_but_healthy | none | none | escalated | ✅ | - | No safe automatic action; needs a human. Suggested: No fix needed as this is a non-critica |
