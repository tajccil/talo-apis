import { AppConfig, loadConfig } from "../config.js";
import { AutomationAction, AutomationExecutionResult, AutomationPlan, EventContext } from "../types.js";

interface AutomationProvider {
  execute(action: AutomationAction, context: EventContext): Promise<AutomationExecutionResult>;
}

class DryRunProvider implements AutomationProvider {
  async execute(action: AutomationAction): Promise<AutomationExecutionResult> {
    return {
      actionId: action.id,
      type: action.type,
      provider: "dry-run",
      status: "dry_run",
      message: "Dry run only. No external application was called.",
      response: {
        wouldSend: action.payload
      }
    };
  }
}

class WebhookProvider implements AutomationProvider {
  constructor(
    private readonly webhookUrl: string,
    private readonly webhookToken?: string
  ) {}

  async execute(action: AutomationAction, context: EventContext): Promise<AutomationExecutionResult> {
    const response = await fetch(this.webhookUrl, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        ...(this.webhookToken ? { authorization: `Bearer ${this.webhookToken}` } : {})
      },
      body: JSON.stringify({
        action,
        context,
        sentAt: new Date().toISOString()
      })
    });

    const contentType = response.headers.get("content-type") ?? "";
    const body = contentType.includes("application/json") ? await response.json() : await response.text();

    if (!response.ok) {
      return {
        actionId: action.id,
        type: action.type,
        provider: "webhook",
        status: "failed",
        message: `Webhook failed with HTTP ${response.status}.`,
        response: body
      };
    }

    return {
      actionId: action.id,
      type: action.type,
      provider: "webhook",
      status: "sent",
      message: "Webhook request sent successfully.",
      requestId: response.headers.get("x-request-id") ?? undefined,
      response: body
    };
  }
}

function createProvider(config: AppConfig): AutomationProvider {
  if (config.automation.mode === "webhook") {
    if (!config.automation.webhookUrl) {
      throw new Error("AUTOMATION_MODE is webhook, but AUTOMATION_WEBHOOK_URL is empty.");
    }
    return new WebhookProvider(config.automation.webhookUrl, config.automation.webhookToken);
  }

  return new DryRunProvider();
}

export async function executeAutomationPlan(
  plan: AutomationPlan,
  context: EventContext,
  options: { confirmExternalActions?: boolean; config?: AppConfig } = {}
): Promise<AutomationExecutionResult[]> {
  const config = options.config ?? loadConfig();
  const provider = createProvider(config);
  const results: AutomationExecutionResult[] = [];

  for (const action of plan.actions) {
    if (config.automation.mode !== "dry-run" && action.requiresConfirmation && !options.confirmExternalActions) {
      results.push({
        actionId: action.id,
        type: action.type,
        provider: "webhook",
        status: "skipped",
        message: "Skipped because this external action requires confirmExternalActions=true."
      });
      continue;
    }

    results.push(await provider.execute(action, context));
  }

  return results;
}
