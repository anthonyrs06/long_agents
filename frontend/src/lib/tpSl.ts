/** Reference BTC price for approximate $ move hints in Strategy Settings. */
export const REF_BTC_USD = 97_000;

/** Margin ROI % → hummingbot barrier (price/notional fraction). */
export function positionPctToBarrier(positionPct: number, leverage: number): number {
  const lev = Math.max(leverage, 1);
  return (positionPct / 100) / lev;
}

/** Hummingbot barrier → margin ROI % for display. */
export function barrierToPositionPct(barrier: number, leverage: number): number {
  const lev = Math.max(leverage, 1);
  return barrier * lev * 100;
}

/** Margin ROI % → raw price move % (before fees). */
export function priceMovePctFromPosition(positionPct: number, leverage: number): number {
  const lev = Math.max(leverage, 1);
  return positionPct / lev;
}

/** Dollar profit on margin at the configured ROI %. */
export function marginProfitUsd(marginQuote: number, positionPct: number): number {
  return marginQuote * (positionPct / 100);
}

/** Approximate absolute BTC price move for a margin ROI target. */
export function approxPriceMoveUsd(
  positionPct: number,
  leverage: number,
  referencePriceUsd: number = REF_BTC_USD,
): number {
  return referencePriceUsd * (priceMovePctFromPosition(positionPct, leverage) / 100);
}

export function formatTpSlHint(
  positionPct: number,
  leverage: number,
  marginQuote: number,
  referencePriceUsd: number = REF_BTC_USD,
): string {
  const pricePct = priceMovePctFromPosition(positionPct, leverage);
  const profit = marginProfitUsd(marginQuote, positionPct);
  const moveUsd = approxPriceMoveUsd(positionPct, leverage, referencePriceUsd);
  return `$${profit.toFixed(0)} profit on $${marginQuote.toFixed(0)} margin · ≈ ${pricePct.toFixed(3)}% price · ~$${Math.round(moveUsd)} BTC move at $${Math.round(referencePriceUsd / 1000)}k`;
}
