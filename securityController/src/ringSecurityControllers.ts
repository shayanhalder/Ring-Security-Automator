import type { Page } from 'playwright';
import { handleReloginPrompt, checkReloginPrompt } from './authentication';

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
): Promise<boolean> {
    const reloginPrompt = await checkReloginPrompt(page);
    if (!reloginPrompt) {
        return false;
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
    return true;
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
        .waitFor({ state: 'visible', timeout: 3000 })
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
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
) {
    await clearBlockingModalBeforeClick(page, password, accountDashboardURL, email, loginURL);

    const modeButton = page.locator(buttonSelector);
    await modeButton.waitFor();
    await modeButton.click();

    await new Promise(resolve => setTimeout(resolve, 2000));

    const reloggedIn = await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
    if (reloggedIn) {
        console.log('Re-authenticated after mode click, retrying mode button click...');
        await clearBlockingModalBeforeClick(page, password, accountDashboardURL, email, loginURL);
        await modeButton.waitFor();
        await modeButton.click();
        await new Promise(resolve => setTimeout(resolve, 2000));
        await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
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
        password,
        accountDashboardURL,
        email,
        loginURL,
    );
}


export async function getSecurityStatus(
    page: Page,
    password: string,
    accountDashboardURL: string,
    email?: string,
    loginURL?: string,
) {
    const securityStatus = page.locator('p#alarm-mode-label');

    try {
        await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);
        await securityStatus.waitFor();
    } catch {
        console.log('Security status wait timed out, reloading page and running relogin sequence...');
        await page.reload();
        await new Promise(resolve => setTimeout(resolve, 2000));

        await resolveReloginIfNeeded(page, password, accountDashboardURL, email, loginURL);

        await securityStatus.waitFor();
    }

    const securityStatusText = await securityStatus.textContent();

    if (securityStatusText === SecurityStatus.AWAY) {
        return SecurityStatus.AWAY;
    } else if (securityStatusText === SecurityStatus.DISARMED) {
        return SecurityStatus.DISARMED;
    } else if (securityStatusText === SecurityStatus.HOME) {
        return SecurityStatus.HOME;
    } else {
        return SecurityStatus.UNKNOWN;
    }
}


