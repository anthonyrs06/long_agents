# Mistakes

<!-- Every stop-out or error: indicator state at entry, what happened, prevention rule. -->

## 2026-07-04 — Overnight long stopped out by an impulse bar spanning trigger AND stop (SL, ~-20% on margin, ~-$0.21 realized; session 4 tick 219→324)

*(Backfilled post-session per memory protocol — the lesson was journaled as a learning at the stop-out but never recorded here.)*

- **Entry (tick 219, Jul 3 20:47 UTC, ~62734):** VALID by playbook — pullback tagged the rising 5m EMA (62609), reignited on a 251-BTC bar to 62814, 15m momentum back positive, 15m+1h TT bullish. Fifth trade after 4 straight TP wins (+$0.34 session). The entry filter was NOT the mistake this time.
- **The hold thesis:** the trigger-above-SL ordering from trade 4 — with the rising 15m flip trigger (ended 62354) sitting ABOVE the SL (62316), regime invalidation should fire before the stop, making the SL a wick-backstop. Rode -16% and -19% marks on that basis; 5m TT SELL flips ignored per rules; TP never approached over 105 ticks (~9.5h, overnight).
- **What happened (tick 324, Jul 4 06:24):** the ordering failed exactly where it can — a single 185-BTC 5m impulse bar flushed 62434→62319, crossing the 15m trigger (62354) AND the SL (62316) in one bar. The stop filled before any flip could confirm. Realized ~-$0.21 (session +$0.34 → +$0.13).
- **The tell (visible for ticks beforehand):** repeated absorbed-but-lower probes on rising volume — 62433 → 62423 → 62319, each dip bought but each low lower (ticks ~318-323, second lower low on a 58-BTC 5m bar at 323). That pattern is impulse LOADING, not absorption; it is the same signature that preceded the tick-89 bull trap.
- **Contrast with the four wins:** the wins' coils printed HIGHER lows into the TP (accumulation); this hold printed LOWER lows on rising sell volume under a rejected high (distribution). Same "hold through noise" rule, opposite low-ladder direction.
- **Prevention rules:**
  1. Trigger-above-SL ordering protects against GRINDS only — an accelerating breakdown can span both levels in one bar. Treat the ordering as comfort, not protection, once impulse risk is visible.
  2. Repeated absorbed-but-lower probes on rising volume = impulse loading → tighten the stop toward the probe lows or exit discretionarily; do not wait for the 15m flip that the impulse will out-run.
  3. A multi-hour hold whose low-ladder turns DOWN under a rejected high has flipped from accumulation to distribution — the higher-lows condition that justifies holding must be re-checked, not assumed from entry.
- **Process note:** entry quality was good and the first ~90 ticks of holding were rule-correct; the mistake was not downgrading the hold when the low-ladder inverted at ~tick 318. The stop did its job as designed — this entry exists so the tell gets acted on a bar earlier next time.

## 2026-07-02 — Band-defense long stopped out (SL, -20% on margin, ~-$0.22 w/ fees)

- **Entry (tick 56, 05:10 UTC):** LONG 60850 after double 5m band defense (lows 60658/60699 vs band 60656) + reignition. At entry: momentum 5m +0.247% but 15m -0.012% FLAT and 30m +0.064% marginal; book +0.994; 5m vol_aggression 0.72; 15m TT BULLISH 8 bars (aged, not fresh); price ~3h into the trend leg after a +1.9% session rally.
- **What happened:** consolidation rolled into distribution — five band tests over 10 ticks (60658, 60699, 60736, 60476, 60436), each bounce weaker. 5m EMA cross and 5m TT flipped bearish mid-hold; 15m HA TT NEVER flipped (SL at 60444 hit at low 60436 with the 15m flip trigger at 60453 — stop and thesis invalidation coincided by design). Max favorable excursion only +0.05%; TP never approached.
- **Contrast with the tick-38 WIN:** the winner entered ONE tick after a fresh V-bounce with a 746-vol 5m reignition surge and 15m momentum +0.207%. The loser entered after slow sideways consolidation with 15m momentum flat and the trend leg 3h old, where "band defense" was actually absorption before breakdown.
- **Prevention rules:**
  1. Do not count multiple slow band tests as bullish "defense" — repeated tests with fading bounces and 30m momentum decaying (+1.04% → +0.06% over 5 ticks pre-entry) = distribution, not accumulation.
  2. Require 15m momentum > 0 at entry (the win had +0.207%; the loss had -0.012%). Book imbalance alone (+0.99) is not a substitute — it whipsawed ±0.9 all session on thin tape.
  3. Prefer entries within ~1h of the last impulsive leg; a 3h-old 5m regime near session VWAP+1% has poor continuation odds.
- **Process note:** the HOLD chain (ticks 57-65) followed the rules correctly — 5m-only signals never justified early exit, and the SL sat exactly at the 15m flip trigger, so the barrier exit WAS the thesis-invalidation exit. The mistake was the entry filter, not the hold.
