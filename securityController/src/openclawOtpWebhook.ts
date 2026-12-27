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

    const targetHint = discordUserId
        ? `the Discord DM conversation for user:${discordUserId}`
        : 'the owner Discord DM conversation (kind: "direct")';

    const message = [
        `Ring securityController is waiting for a 6-digit one-time code on stdin in tmux pane "${tmuxTarget}".`,
        `Find ${targetHint} using conversations_list({ channel: "discord" }), then call conversations_turn with timeoutSeconds: 240 asking the user for the 6-digit Ring OTP.`,
        `When they reply, extract the 6-digit numeric code (strictly /^\\d{6}$/ after matching \\b(\\d{6})\\b) and send it to stdin with: tmux send-keys -t "${tmuxTarget}" "<CODE>" C-m.`,
        'Do not echo passwords or tokens.'
    ].join(' ');

    const response = await fetch(webhookUrl, {
        method: 'POST',
        headers: {
            'Authorization': `Bearer ${webhookToken}`,
            'Content-Type': 'application/json',
            'Idempotency-Key': `ring-otp-${Date.now()}`,
        },
        body: JSON.stringify({
            message,
            name: 'Ring OTP Request',
            agentId,
            deliver: false,
            timeoutSeconds: 300,
        }),
        signal: AbortSignal.timeout(5000),
    });

    if (!response.ok) {
        const body = await response.text().catch(() => '');
        throw new Error(`OpenClaw webhook returned HTTP ${response.status}: ${body}`);
    }

    console.log('[OTP] Notified OpenClaw webhook for Discord OTP prompt');
}
