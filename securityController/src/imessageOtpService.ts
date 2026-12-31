import { execFile } from 'child_process';
import { promisify } from 'util';

const execFileAsync = promisify(execFile);

const POLL_INTERVAL_MS = 2000;
const DEFAULT_TIMEOUT_MS = 90000;
const RECENT_CHAT_LIMIT = 20;
// Carrier timestamps can be rounded down to the second.
const TIMESTAMP_SLACK_MS = 2000;

interface ImsgChat {
    id: number;
    last_message_at?: string;
}

interface ImsgMessage {
    sender?: string;
    is_from_me: boolean;
    text?: string;
    created_at: string;
}

export function isImessageOtpEnabled(): boolean {
    return process.env.ENABLE_IMESSAGE_OTP === 'true';
}

function getTimeoutMs(): number {
    const value = Number.parseInt(process.env.IMESSAGE_OTP_TIMEOUT_MS ?? '', 10);
    return value > 0 ? value : DEFAULT_TIMEOUT_MS;
}

// imsg --json prints one JSON object per line.
async function runImsg<T>(args: string[]): Promise<T[]> {
    const { stdout } = await execFileAsync('imsg', [...args, '--no-contacts', '--json'], { timeout: 10000 });
    return stdout
        .split('\n')
        .filter((line) => line.trim())
        .map((line) => JSON.parse(line) as T);
}

function parseRingOtp(message: ImsgMessage): string | null {
    const expectedSender = process.env.RING_OTP_SENDER?.trim();
    if (message.is_from_me || (expectedSender && message.sender !== expectedSender)) {
        return null;
    }

    const text = message.text ?? '';
    if (!/\bring\b/i.test(text)) {
        return null;
    }
    return text.match(/\b(\d{6})\b/)?.[1] ?? null;
}

async function findRingOtp(since: Date): Promise<string | null> {
    const chats = await runImsg<ImsgChat>(['chats', '--limit', String(RECENT_CHAT_LIMIT)]);
    let newest: { code: string; receivedAt: number } | null = null;

    for (const chat of chats) {
        if (!chat.last_message_at || Date.parse(chat.last_message_at) < since.getTime()) {
            continue;
        }

        const messages = await runImsg<ImsgMessage>([
            'history', '--chat-id', String(chat.id), '--limit', '10', '--start', since.toISOString(),
        ]);
        for (const message of messages) {
            const code = parseRingOtp(message);
            const receivedAt = Date.parse(message.created_at);
            if (code && receivedAt >= since.getTime() && (!newest || receivedAt > newest.receivedAt)) {
                newest = { code, receivedAt };
            }
        }
    }

    return newest?.code ?? null;
}

/** Waits for the Ring OTP that iPhone Text Message Forwarding delivers to Messages on this Mac. */
export async function waitForRingOtp(requestedAt: Date): Promise<string> {
    const since = new Date(requestedAt.getTime() - TIMESTAMP_SLACK_MS);
    const timeoutMs = getTimeoutMs();
    const deadline = Date.now() + timeoutMs;

    console.log('[OTP] Waiting for the Ring code to arrive in Messages...');
    while (Date.now() < deadline) {
        const code = await findRingOtp(since);
        if (code) {
            console.log('[OTP] Received one-time code via Messages');
            return code;
        }
        await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
    }

    throw new Error(`No Ring code arrived in Messages within ${timeoutMs / 1000}s`);
}
