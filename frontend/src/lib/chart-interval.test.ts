import { describe, expect, it } from "vitest";

import {
  barSeconds,
  candleKey,
  chartIntervalLabel,
  sampleAlertJson,
} from "./chart-interval";
import {
  cooldownAfterIntervalChange,
  emptyForm,
  formFromStrategy,
  formToPayload,
} from "@/components/webhooks/StrategyForm";

describe("chart-interval", () => {
  it("maps bar seconds and labels", () => {
    expect(barSeconds("1")).toBe(60);
    expect(barSeconds("15")).toBe(900);
    expect(barSeconds("60")).toBe(3600);
    expect(chartIntervalLabel("15")).toBe("15m");
    expect(chartIntervalLabel("60")).toBe("1h");
    expect(candleKey("3")).toBe("3m");
    expect(candleKey("60")).toBe("1h");
  });

  it("builds TV sample JSON from the strategy interval", () => {
    const json = JSON.parse(sampleAlertJson("BTC-USD", "1"));
    expect(json.interval).toBe("1");
    expect(json.symbol).toBe("BTCUSD");
  });

  it("create payload includes chart_interval and signal candles", () => {
    const form = { ...emptyForm("local"), strategy_id: "tv_3m", chart_interval: "3" };
    const payload = formToPayload(form);
    expect(payload.chart_interval).toBe("3");
    expect(payload.context?.candles_raw).toContain("3m");
    expect(payload.cooldown_sec).toBe(900);
  });

  it("keeps an explicit cooldown of 0 when the chart interval changes", () => {
    expect(cooldownAfterIntervalChange(0, "15", "60")).toBe(0);
    expect(cooldownAfterIntervalChange(0, "15", "1")).toBe(0);
  });

  it("only auto-updates cooldown when it still matches the previous bar", () => {
    expect(cooldownAfterIntervalChange(900, "15", "60")).toBe(3600);
    expect(cooldownAfterIntervalChange(120, "15", "60")).toBe(120);
  });

  it("round-trips cooldown 0 through form payload", () => {
    const form = {
      ...emptyForm("local"),
      strategy_id: "tv_zero",
      cooldown_sec: 0,
    };
    expect(formToPayload(form).cooldown_sec).toBe(0);
    const fromApi = formFromStrategy({
      ...formToPayload(form),
      notional_quote: 20,
      controller_id: "tv_webhook_tv_zero",
      account_name: "master_account",
      has_secret: true,
      trailing_stop: formToPayload(form).trailing_stop,
      take_profit: 0.2,
      stop_loss: 0.4,
      cooldown_sec: 0,
    } as never);
    expect(fromApi.cooldown_sec).toBe(0);
  });
});
