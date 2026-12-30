import type { Page } from 'playwright';
import { handleReloginPrompt, getReloginPromptType, type ReloginPromptType } from './authentication';

export enum SecurityStatus {
    AWAY = 'Away',
    DISARMED = 'Disarmed',
    HOME = 'Home',
    UNKNOWN = 'Unknown',
}

async function resolveReloginIfNeeded(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
): Promise<ReloginPromptType | null> {
    const reloginType = await getReloginPromptType(page);
    if (!reloginType) {
        return null;
    }

    console.log('Detecting relogin prompt, handling reauthentication...');
    await handleReloginPrompt(page, password, email, loginURL);

    // after relogging in, navigate back to the account dashboard
    await page.goto(accountDashboardURL);
    await new Promise(resolve => setTimeout(resolve, 2000));

    await page.context().storageState({ path: 'session.json' });
    console.log('Session saved to session.json');

    const currentUrl = page.url();
    console.log('Current URL after navigation:', currentUrl);
    return reloginType;
}

function parseSecurityStatus(text: string | null): SecurityStatus {
    const normalized = text?.trim();
    if (normalized === SecurityStatus.AWAY) {
        return SecurityStatus.AWAY;
    }
    if (normalized === SecurityStatus.DISARMED) {
        return SecurityStatus.DISARMED;
    }
    if (normalized === SecurityStatus.HOME) {
        return SecurityStatus.HOME;
    }
    return SecurityStatus.UNKNOWN;
}

async function waitForDashboardAlarmStatus(
    page: Page,
    options?: { waitIfHidden?: boolean; timeoutMs?: number },
): Promise<SecurityStatus> {
    const statusLabel = page.locator('p#alarm-mode-label');
    const waitIfHidden = options?.waitIfHidden ?? false;
    const timeoutMs = options?.timeoutMs ?? 15000;
    const deadline = Date.now() + timeoutMs;

    while (Date.now() < deadline) {
        const visible = await statusLabel.isVisible().catch(() => false);
        if (!visible) {
            if (!waitIfHidden) {
                return SecurityStatus.UNKNOWN;
            }
            await new Promise(resolve => setTimeout(resolve, 250));
            continue;
        }

        const text = (await statusLabel.textContent().catch(() => null))?.trim() ?? '';
        if (text.length > 0 && !text.toLowerCase().includes('connecting')) {
            return parseSecurityStatus(text);
        }

        await new Promise(resolve => setTimeout(resolve, 250));
    }

    return SecurityStatus.UNKNOWN;
}

async function clearBlockingModalBeforeClick(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
) {
    await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);

    const backdrop = page.locator('div[class*="styled__Backdrop"]').first();
    if (!(await backdrop.isVisible().catch(() => false))) {
        return;
    }

    console.log('Detected modal/backdrop before click, attempting to clear...');

    const dismissSelectors = [
        'button[data-testid="modal__accept-button"]',
        'button:has-text("Back to Dashboard")',
        'div[data-testid="modal__close-button"]',
        '[role="alertdialog"] [aria-label*="close" i]',
        '[role="dialog"] button[aria-label*="close" i]',
        '[role="dialog"] button:has-text("Got it")',
        '[role="dialog"] button:has-text("Dismiss")',
    ];

    for (const selector of dismissSelectors) {
        const btn = page.locator(selector).first();
        if (await btn.isVisible().catch(() => false)) {
            await btn.click().catch(() => undefined);
            await new Promise(resolve => setTimeout(resolve, 500));
            if (!(await backdrop.isVisible().catch(() => false))) {
                return;
            }
        }
    }

    await page.keyboard.press('Escape').catch(() => undefined);
    await new Promise(resolve => setTimeout(resolve, 500));

    if (await backdrop.isVisible().catch(() => false)) {
        console.log('Modal/backdrop still blocking page, reloading dashboard...');
        await page.goto(accountDashboardURL);
        await new Promise(resolve => setTimeout(resolve, 2000));
        await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
    }
}

async function dismissBackToDashboardModal(page: Page) {
    const backToDashboardButton = page.getByRole('button', { name: 'Back to Dashboard' });
    const isVisible = await backToDashboardButton
        .waitFor({ state: 'visible', timeout: 30000 })
        .then(() => true)
        .catch(() => false);

    if (isVisible) {
        await backToDashboardButton.click();
    } else {
        console.log('Back to dashboard button not found, continuing...');
    }
}

async function clickModeButtonWithReloginRetry(
    page: Page,
    buttonSelector: string,
    targetStatus: SecurityStatus,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
) {
    await clearBlockingModalBeforeClick(page, password, accountDashboardURL, email, loginURL);

    const statusBeforeClick = await waitForDashboardAlarmStatus(page);
    if (statusBeforeClick === targetStatus) {
        console.log(`Security already in ${targetStatus} mode, skipping mode click.`);
        await dismissBackToDashboardModal(page);
        return;
    }

    const modeButton = page.locator(buttonSelector);
    await modeButton.waitFor({ timeout: 30000 });
    await modeButton.click();

    await new Promise(resolve => setTimeout(resolve, 2000));

    const reloginType = await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
    if (reloginType) {
        await clearBlockingModalBeforeClick(page, password, accountDashboardURL, email, loginURL);
        const statusAfterRelogin = await waitForDashboardAlarmStatus(page, { waitIfHidden: true });

        if (statusAfterRelogin === targetStatus) {
            console.log(`Re-authenticated (${reloginType}) and security is now ${targetStatus}; skipping redundant retry click.`);
        } else if (reloginType === 'verify_iframe') {
            if (await modeButton.isVisible().catch(() => false)) {
                console.log('Re-authenticated via verification iframe and mode button still visible, retrying click...');
                await modeButton.click();
                await new Promise(resolve => setTimeout(resolve, 2000));
                await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
            } else {
                console.log(`Re-authenticated via verification iframe and mode button is no longer present (status: ${statusAfterRelogin}); continuing.`);
            }
        } else {
            console.log('Re-authenticated after mode click, retrying mode button click...');
            await modeButton.waitFor({ timeout: 30000 });
            await modeButton.click();
            await new Promise(resolve => setTimeout(resolve, 2000));
            await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
        }
    }

    await dismissBackToDashboardModal(page);
}

export async function armSecurityAway(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
) {
    await clickModeButtonWithReloginRetry(
        page,
        'div[aria-label="To arm & set to away mode, press this button."]',
        SecurityStatus.AWAY,
        password,
        accountDashboardURL,
        email,
        loginURL,
    );
}

export async function disarmSecurity(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
) {
    await clickModeButtonWithReloginRetry(
        page,
        'div[aria-label="To disarm your Ring Alarm system, press this button."]',
        SecurityStatus.DISARMED,
        password,
        accountDashboardURL,
        email,
        loginURL,
    );
}

export async function armSecurityHome(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
) {
    await clickModeButtonWithReloginRetry(
        page,
        'div[aria-label="To arm & set to home mode, press this button."]',
        SecurityStatus.HOME,
        password,
        accountDashboardURL,
        email,
        loginURL,
    );
}


export async function reloadDashboardTab(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
): Promise<SecurityStatus> {
    await page.goto(accountDashboardURL);
    await new Promise(resolve => setTimeout(resolve, 2000));

    await clearBlockingModalBeforeClick(page, password, accountDashboardURL, email, loginURL);

    const status = await waitForDashboardAlarmStatus(page, {
        waitIfHidden: true,
        timeoutMs: 30000,
    });

    if (!page.url().includes('ring.com/users/sign_in')) {
        await page.context().storageState({ path: 'session.json' });
    }

    return status;
}

export async function getSecurityStatus(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
): Promise<SecurityStatus> {
    await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
    const status = await waitForDashboardAlarmStatus(page, {
        waitIfHidden: true,
        timeoutMs: 10000,
    });

    if (status !== SecurityStatus.UNKNOWN) {
        return status;
    }

    console.log('Security status unavailable or stuck connecting, reloading dashboard and running relogin sequence...');
    return reloadDashboardTab(page, password, accountDashboardURL, email, loginURL);
}


