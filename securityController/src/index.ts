import type { Browser, Page } from 'playwright';
import express from 'express';
import { initializeBrowser } from './setup';
import {
    armSecurityAway,
    disarmSecurity,
    armSecurityHome,
    getSecurityStatus,
    reloadDashboardTab,
    SecurityStatus,
} from './ringSecurityControllers';
import dotenv from 'dotenv';

dotenv.config();

const email = process.env.EMAIL;
const password = process.env.PASSWORD;
const loginURL = process.env.LOGIN_URL;
const accountDashboardURL = process.env.ACCOUNT_DASHBOARD_URL;
const headlessMode = process.env.HEADLESS_MODE === 'true';
const forceTestOtp = process.argv.includes('--force-test-otp');

if (!email || !password || !loginURL || !accountDashboardURL) {
    console.error('EMAIL or PASSWORD or LOGIN_URL or ACCOUNT_DASHBOARD_URL is not set');
    process.exit(1);
}

if (forceTestOtp) {
    console.log('[TEST] --force-test-otp: skipping session.json load, will run full login if needed');
}

const app = express();
const port = 3000;

const TAB_RELOAD_INTERVAL_MS = 30 * 60 * 1000; // 30 minutes
const PACIFIC_TIMEZONE = 'America/Los_Angeles';
const OVERNIGHT_PAUSE_START_HOUR = 23; // 11:00 PM PT
const OVERNIGHT_PAUSE_END_HOUR = 7;    // 7:00 AM PT

let page: Page;
let browser: Browser;
let pageMutex: Promise<void> = Promise.resolve();
let lastKnownSecurityStatus: SecurityStatus | null = null;
let scheduledReloadQueued = false;
let scheduledReloadActive = false;

function getPacificHour(date: Date = new Date()): number {
    const parts = new Intl.DateTimeFormat('en-US', {
        timeZone: PACIFIC_TIMEZONE,
        hour: '2-digit',
        hourCycle: 'h23',
    }).formatToParts(date);
    const hourValue = parts.find((part) => part.type === 'hour')?.value ?? '0';
    return Number.parseInt(hourValue, 10) % 24;
}

function isOvernightPauseWindow(date: Date = new Date()): boolean {
    const hour = getPacificHour(date);
    return hour >= OVERNIGHT_PAUSE_START_HOUR || hour < OVERNIGHT_PAUSE_END_HOUR;
}

function withPageLock<T>(task: () => Promise<T>): Promise<T> {
    const run = pageMutex.then(task, task);
    pageMutex = run.then(
        () => undefined,
        () => undefined,
    );
    return run;
}

function getBrowserInitOptions() {
    return forceTestOtp ? { forceTestOtp: true } : undefined;
}

app.get('/', async (_req, res) => {
    try {
        res.send('Ring Security Client active and running');
    } catch (error) {
        console.error('Error in route handler:', error);
        res.status(500).send({
            'success': false,
            'message': 'Internal server error: ' + error
        });
    }
});

app.post('/arm-security-away', async (_req, res) => {
    try {
        await withPageLock(async () => {
            if (!page) {
                throw new Error('Page object is not initialized');
            }
            console.log("Received request to arm security away...");
            await armSecurityAway(page, password, accountDashboardURL, email, loginURL);
            lastKnownSecurityStatus = SecurityStatus.AWAY;
        });
        return res.status(200).send({
            'success': true,
            'message': 'Armed security away successfully'
        });
    } catch (error) {
        console.error('Error in route handler:', error);
        return res.status(500).send({
            'success': false,
            'message': 'Internal server error: ' + error
        });
    }
});

app.post('/disarm-security', async (_req, res) => {
    try {
        await withPageLock(async () => {
            if (!page) {
                throw new Error('Page object is not initialized');
            }
            console.log("Received request to disarm security...");
            await disarmSecurity(page, password, accountDashboardURL, email, loginURL);
            lastKnownSecurityStatus = SecurityStatus.DISARMED;
        });
        return res.status(200).send({
            'success': true,
            'message': 'Disarmed security successfully'
        });
    } catch (error) {
        console.error('Error in route handler:', error);
        return res.status(500).send({
            'success': false,
            'message': 'Internal server error: ' + error
        });
    }
});

app.post('/arm-security-home', async (_req, res) => {
    try {
        await withPageLock(async () => {
            if (!page) {
                throw new Error('Page object is not initialized');
            }
            console.log("Received request to arm security home...");
            await armSecurityHome(page, password, accountDashboardURL, email, loginURL);
            lastKnownSecurityStatus = SecurityStatus.HOME;
        });
        return res.status(200).send({
            'success': true,
            'message': 'Armed security home successfully'
        });
    } catch (error) {
        console.error('Error in route handler:', error);
        return res.status(500).send({
            'success': false,
            'message': 'Internal server error: ' + error
        });
    }
});

app.get('/get-security-status', async (_req, res) => {
    try {
        if (scheduledReloadActive && lastKnownSecurityStatus !== null) {
            return res.status(200).send({
                'success': true,
                'message': 'Security status retrieved from cache during scheduled tab reload',
                'security_status': lastKnownSecurityStatus
            });
        }

        const securityStatus = await withPageLock(async () => {
            if (!page) {
                throw new Error('Page object is not initialized');
            }
            const status = await getSecurityStatus(page, password, accountDashboardURL, email, loginURL);
            if (status !== SecurityStatus.UNKNOWN || lastKnownSecurityStatus === null) {
                lastKnownSecurityStatus = status;
            }
            return status;
        });
        return res.status(200).send({
            'success': true,
            'message': 'Security status retrieved successfully',
            'security_status': securityStatus
        });
    } catch (error) {
        console.error('Error in route handler:', error);
        return res.status(500).send({
            'success': false,
            'message': 'Internal server error: ' + error
        });
    }
});

app.post('/restart-browser', async (_req, res) => {
    try {
        await withPageLock(async () => {
            if (!browser) {
                throw new Error('Browser object is not initialized');
            }
            await browser.close();
            const { initialPage, initialBrowser } = await initializeBrowser(
                accountDashboardURL,
                loginURL,
                email,
                password,
                headlessMode,
                getBrowserInitOptions(),
            );
            browser = initialBrowser;
            page = initialPage;
        });
        return res.status(200).send({
            'success': true,
            'message': 'Browser restarted successfully'
        });
    } catch (error) {
        console.error('Error while restarting browser:', error);
        return res.status(500).send({
            'success': false,
            'message': 'Internal server error: ' + error
        });
    }
});

app.listen(port, async () => {
    console.log(`Server is running on port ${port}`);

    console.log('Email:', email);
    console.log('Password:', password);
    console.log('Login URL:', loginURL);
    console.log('Account Dashboard URL:', accountDashboardURL);

    try {
        await withPageLock(async () => {
            const { initialPage, initialBrowser } = await initializeBrowser(
                accountDashboardURL,
                loginURL,
                email,
                password,
                headlessMode,
                getBrowserInitOptions(),
            );
            browser = initialBrowser;
            page = initialPage;
        });
    } catch (error) {
        console.error('Failed to initialize browser:', error);
    }

    setInterval(() => {
        if (!page || scheduledReloadQueued || scheduledReloadActive) {
            return;
        }

        if (isOvernightPauseWindow()) {
            console.log('[TabReload] Paused overnight (11:00 PM - 7:00 AM PT); skipping scheduled tab reload.');
            return;
        }

        scheduledReloadQueued = true;
        void withPageLock(async () => {
            scheduledReloadQueued = false;
            if (!page) {
                return;
            }
            if (isOvernightPauseWindow()) {
                console.log('[TabReload] Entered overnight pause window before reload started; skipping.');
                return;
            }

            scheduledReloadActive = true;
            try {
                console.log('[TabReload] Running scheduled 30-minute Ring dashboard tab reload...');
                const status = await reloadDashboardTab(
                    page,
                    password,
                    accountDashboardURL,
                    email,
                    loginURL,
                );
                if (status !== SecurityStatus.UNKNOWN || lastKnownSecurityStatus === null) {
                    lastKnownSecurityStatus = status;
                }
                console.log(`[TabReload] Dashboard tab reloaded successfully (status: ${status}).`);
            } finally {
                scheduledReloadActive = false;
            }
        }).catch((error) => {
            scheduledReloadQueued = false;
            scheduledReloadActive = false;
            console.error('[TabReload] Error during scheduled dashboard tab reload:', error);
        });
    }, TAB_RELOAD_INTERVAL_MS);
});
