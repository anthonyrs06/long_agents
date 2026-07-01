# Learnings

<!-- Composer Brain starts fresh. See INSPIRATION_opus_learnings.md for read-only Opus context. -->

## Market Observations
- [2026-06-22 23:01] 1h TT fresh BEARISH flip can align all TFs bearish while book bid + 15m vol_aggr buyers still block shorts — wait for confirm not just HTF flip.
- [2026-06-23 03:00] 15m TT flip back BEARISH ends HTF conflict but 1m/5m EMA bull + bid book still block selective shorts — same pattern as prior all-bearish vetoes.
- [2026-06-23 03:05] Full bearish confirm (EMA+momentum+ask book) after sharp drop often prints RSI<30 — chase veto blocks late shorts even when all TT align.
- [2026-06-23 14:23] HTF CONFLICT (15m BULL vs 1h BEAR) can persist 100+ ticks — expected selectivity, not a strategy bug. Stay FLAT until 1h aligns.
- [2026-06-24 01:02] 1h TT flip BULL ending HTF conflict is the primary entry unlock (session_2 LONG at tick #124 after 123 CONFLICT ticks).
- [2026-06-24 01:02] LEAD-UP SELL/BUY lines repaint on the forming 15m bar — use confirmed 15m TT for bias; LEAD-UP is timing aid only.

## Execution Notes
- [2026-06-23 05:19] Fresh 15m TT SELL flip post-conflict with RSI(1m)=34 + full bear confirm hit TP (+$0.09) in 6 ticks — wider SL 0.006667 held through bid-book noise.
- [2026-06-23 11:03] session_1 false drawdown block at tick #213 (30% of peak PnL on $1 margin) — infrastructure bug, fixed pre-session_3; peak +$0.10 → +$0.07 is 3% vs margin, not a strategy failure.
- [2026-06-24 01:48] session_2 false drawdown block at tick #133 (200% of peak PnL) — same infrastructure bug; peak +$0.03 → -$0.03 is 6% vs $1 margin. Do not treat micro-PnL noise as risk breach.
