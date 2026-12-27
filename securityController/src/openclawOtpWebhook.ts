export function isOpenClawWebhookEnabled(): boolean {
    return process.env.ENABLE_OPENCLAW_WEBHOOK === 'true' && Boolean(process.env.OPENCLAW_WEBHOOK_TOKEN);
}

export async function notifyOpenClawOtpPrompt(): Promise<void> {
    if (!isOpenClawWebhookEnabled()) {
        return;
    }

    const webhookUrl = process.env.OPENCLAW_WEBHOOK_URL || 'http://127.0.0.1:18789/hooks/agent';
    const webhookToken = process.env.OPENCLAW_WEBHOOK_TOKEN!;
    const discordUserId = process.env.OPENCLAW_DISCORD_USER_ID?.trim();
    const tmuxTarget = process.env.OPENCLAW_TMUX_TARGET?.trim() || 'security-controller:0.0';
    const agentId = process.env.OPENCLAW_AGENT_ID?.trim() || 'main';
    const sessionKey = process.env.OPENCLAW_SESSION_KEY?.trim() || 'agent:main:main';

    const targetHint = discordUserId
        ? `kind: "direct" and target: "user:${discordUserId}"`
        : 'kind: "direct"';

    const message = [
        `Ring securityController is waiting for a 6-digit one-time code on stdin in tmux pane "${tmuxTarget}".`,
        `Find the Discord DM conversation (${targetHint}) using conversations_list({ channel: "discord" }), then send a short DM asking for the 6-digit Ring OTP via conversations_send (do not call conversations_turn) and end this turn with NO_REPLY.`,
        `Once the user replies in this DM with the 6-digit code, validate it strictly matches 6 digits and send it to stdin via: tmux send-keys -t "${tmuxTarget}" "<CODE>" C-m.`,
        'Do not echo passwords or tokens.'
    ].join(' ');

    const payload: Record<string, unknown> = {
        message,
        name: 'Ring OTP Request',
        agentId,
        sessionKey,
        sessionMode: 'persistent',
        deliver: false,
        timeoutSeconds: 120,
    };

    const response = await fetch(webhookUrl, {
        method: 'POST',
        headers: {
            'Authorization': `Bearer ${webhookToken}`,
            'Content-Type': 'application/json',
            'Idempotency-Key': `ring-otp-${Date.now()}`,
        },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(5000),
    });

    if (!response.ok) {
        const body = await response.text().catch(() => '');
        throw new Error(`OpenClaw webhook returned HTTP ${response.status}: ${body}`);
    }

    console.log('[OTP] Notified OpenClaw webhook for Discord OTP prompt');
}
