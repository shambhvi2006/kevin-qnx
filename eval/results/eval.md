## KEVIN eval: 17 labelled traces (17 synthetic, 0 real QNX captures)

| detector | TP | FP | FN | precision | recall |
|---|---:|---:|---:|---:|---:|
| deadlock | 1 | 0 | 0 | 1.00 | 1.00 |
| irq_latency | 1 | 0 | 0 | 1.00 | 1.00 |
| jitter | 1 | 0 | 0 | 1.00 | 1.00 |
| missed_deadline | 4 | 0 | 0 | 1.00 | 1.00 |
| msg_deadlock | 2 | 0 | 0 | 1.00 | 1.00 |
| priority_inversion | 3 | 0 | 0 | 1.00 | 1.00 |
| slow_ipc | 2 | 0 | 0 | 1.00 | 1.00 |
| starvation | 1 | 0 | 0 | 1.00 | 1.00 |
| **all** | 15 | 0 | 0 | 1.00 | 1.00 |

| scenario | expected | TP | FP | FN | finding kinds |
|---|---:|---:|---:|---:|---|
| armctl-fixed (synthetic) | 0 | 0 | 0 | 0 | - |
| armctl-inversion (synthetic) | 2 | 2 | 0 | 0 | jitter, missed_deadline, priority_inversion |
| armctl-jitter (synthetic) | 1 | 1 | 0 | 0 | missed_deadline |
| armctl-msg-deadlock (synthetic) | 2 | 2 | 0 | 0 | missed_deadline, msg_deadlock |
| armctl-slow-ipc (synthetic) | 2 | 2 | 0 | 0 | missed_deadline, slow_ipc |
| zoo-abba (synthetic) | 1 | 1 | 0 | 0 | deadlock |
| zoo-clean (synthetic) | 0 | 0 | 0 | 0 | - |
| zoo-inherit-ok (synthetic) | 0 | 0 | 0 | 0 | - |
| zoo-inversion (synthetic) | 1 | 1 | 0 | 0 | priority_inversion |
| zoo-irq (synthetic) | 1 | 1 | 0 | 0 | irq_latency, jitter, missed_deadline |
| zoo-irq-ok (synthetic) | 0 | 0 | 0 | 0 | - |
| zoo-jitter (synthetic) | 1 | 1 | 0 | 0 | jitter, missed_deadline |
| zoo-msg-deadlock (synthetic) | 1 | 1 | 0 | 0 | msg_deadlock |
| zoo-slow-ipc (synthetic) | 1 | 1 | 0 | 0 | slow_ipc |
| zoo-smp-inversion (synthetic) | 1 | 1 | 0 | 0 | priority_inversion |
| zoo-smp-ok (synthetic) | 0 | 0 | 0 | 0 | - |
| zoo-starve (synthetic) | 1 | 1 | 0 | 0 | starvation |
