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

    const message = [
        `Ring securityController is waiting for a 6-digit one-time code on stdin in tmux pane "${tmuxTarget}".`,
        'Reply ONLY with a short DM asking the user for their 6-digit Ring verification code (do not send extra messages or call conversations_turn).',
        `Once they reply in this DM with the 6-digit code, validate it strictly matches 6 digits and send it to stdin via: tmux send-keys -t "${tmuxTarget}" "<CODE>" C-m.`,
        'Do not echo passwords or tokens.'
    ].join(' ');

    const payload: Record<string, unknown> = {
        message,
        name: 'Ring OTP Request',
        agentId,
        sessionKey,
        sessionMode: 'persistent',
        timeoutSeconds: 120,
    };

    if (discordUserId) {
        payload.deliver = true;
        payload.channel = 'discord';
        payload.to = `user:${discordUserId}`;
    } else {
        payload.deliver = false;
    }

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
