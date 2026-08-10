import { Check, Copy, RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";

export function WebhookSetupPanel({
  webhookUrl,
  secret,
  tradingPair,
  onRotate,
  rotatePending,
}: {
  webhookUrl?: string;
  secret?: string | null;
  tradingPair: string;
  onRotate?: () => void;
  rotatePending?: boolean;
}) {
  const [copied, setCopied] = useState<string | null>(null);

  const sampleJson = useMemo(
    () =>
      JSON.stringify(
        {
          action: "buy",
          symbol: tradingPair.replace("-", ""),
          price: "{{close}}",
          alert_id: "{{timenow}}",
          interval: "15",
        },
        null,
        2,
      ),
    [tradingPair],
  );

  const tvWebhookUrl =
    webhookUrl && secret
      ? `${webhookUrl}?secret=${encodeURIComponent(secret)}`
      : webhookUrl;

  const copy = async (key: string, text: string) => {
    await navigator.clipboard.writeText(text);
    setCopied(key);
    setTimeout(() => setCopied(null), 1500);
  };

  return (
    <div className="space-y-4">
      <p className="text-xs text-[var(--color-text-muted)]">
        Paste the URL and JSON into TradingView. Rotating the secret invalidates the old URL until
        you update the alert.
      </p>

      {tvWebhookUrl && (
        <div className="space-y-1">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-[var(--color-text-muted)]">
              TradingView URL{secret ? " (includes secret)" : ""}
            </span>
            <button
              type="button"
              onClick={() => copy("url", tvWebhookUrl)}
              className="flex items-center gap-1 text-xs text-[var(--color-primary)]"
            >
              {copied === "url" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
              Copy
            </button>
          </div>
          <code className="block break-all rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2 py-1.5 text-[11px]">
            {tvWebhookUrl}
          </code>
        </div>
      )}

      <div className="space-y-1">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-[var(--color-text-muted)]">Secret</span>
          <div className="flex items-center gap-2">
            {secret && (
              <button
                type="button"
                onClick={() => copy("secret", secret)}
                className="flex items-center gap-1 text-xs text-[var(--color-primary)]"
              >
                {copied === "secret" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                Copy
              </button>
            )}
            {onRotate && (
              <button
                type="button"
                onClick={onRotate}
                disabled={rotatePending}
                className="flex items-center gap-1 text-xs text-[var(--color-text-muted)] hover:text-[var(--color-primary)] disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${rotatePending ? "animate-spin" : ""}`} />
                Rotate
              </button>
            )}
          </div>
        </div>
        {secret ? (
          <code className="block break-all rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2 py-1.5 text-[11px]">
            {secret}
          </code>
        ) : (
          <p className="rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2 py-1.5 text-[11px] text-[var(--color-text-muted)]">
            Secret not stored yet. Rotate once to generate and show it here.
          </p>
        )}
      </div>

      <div className="space-y-1">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-[var(--color-text-muted)]">TradingView alert message</span>
          <button
            type="button"
            onClick={() => copy("json", sampleJson)}
            className="flex items-center gap-1 text-xs text-[var(--color-primary)]"
          >
            {copied === "json" ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
            Copy
          </button>
        </div>
        <pre className="overflow-x-auto rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-2 py-1.5 text-[11px]">
          {sampleJson}
        </pre>
      </div>
    </div>
  );
}
