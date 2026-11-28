## LLM alone (gemini-3.8-flash, raw excerpt <= 1200 events, best-case window) vs KEVIN

| scenario | KEVIN TP/FP/FN | KEVIN hallucinated | LLM TP/FP/FN | LLM hallucinated | LLM cost |
|---|---|---:|---|---:|---:|
| armctl-fixed | 0/0/0 | 0 | 0/0/0 | 0 | free tier |
| armctl-inversion | 2/0/0 | 0 | 1/0/1 | 0 | free tier |
| armctl-inversion-smp | 1/0/0 | 0 | 0/1/1 | 0 | free tier |
| armctl-jitter | 1/0/0 | 0 | 0/1/1 | 0 | free tier |
| armctl-msg-deadlock | 1/0/0 | 0 | 1/0/0 | 0 | free tier |
| armctl-slow-ipc | 2/0/0 | 0 | 1/0/1 | 0 | free tier |
| zoo-abba | 1/0/0 | 0 | 1/0/0 | 0 | free tier |
| zoo-clean | 0/0/0 | 0 | 0/0/0 | 0 | free tier |
| zoo-inherit-ok | 0/0/0 | 0 | 0/0/0 | 0 | free tier |
| zoo-inversion | 1/0/0 | 0 | 1/0/0 | 0 | free tier |
| zoo-inversion-smp | 0/0/0 | 0 | 0/1/0 | 0 | free tier |
| zoo-irq | 1/0/0 | 0 | 0/0/1 | 0 | free tier |
| zoo-irq-ok | 0/0/0 | 0 | 0/0/0 | 0 | free tier |
| zoo-jitter | 1/0/0 | 0 | 0/0/1 | 0 | free tier |
| zoo-msg-deadlock | 1/0/0 | 0 | 1/0/0 | 0 | free tier |
| zoo-slow-ipc | 1/0/0 | 0 | 1/0/0 | 0 | free tier |
| zoo-starve | 1/0/0 | 0 | 1/0/0 | 0 | free tier |

**KEVIN**: precision 1.00, recall 1.00, hallucinated claims 0, cost $0 (no LLM)

**LLM (17/17 run)**: precision 0.73, recall 0.57, hallucinated claims 0, cost $0.00

Note: the LLM's bug list (`KINDS` in `eval/llm_baseline.py`) has no interrupt-latency kind, so
`zoo-irq` can't be scored fairly for it. Without that trace: **KEVIN 13/13 found, 0 false alarms;
gemini-3.8-flash 8/13 found, 3 false alarms**, 0 hallucinated claims for both. Run on the Gemini free
tier, Nov 28 2026; answers cached in `eval/results/llm_baseline/gemini/`.
