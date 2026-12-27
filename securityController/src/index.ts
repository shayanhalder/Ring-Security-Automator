import type { Browser, Page } from 'playwright';
import express from 'express';
import { initializeBrowser } from './setup';
import { armSecurityAway, disarmSecurity, armSecurityHome, getSecurityStatus } from './ringSecurityControllers';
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

let page: Page;
let browser: Browser;
let pageMutex: Promise<void> = Promise.resolve();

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
        const securityStatus = await withPageLock(async () => {
            if (!page) {
                throw new Error('Page object is not initialized');
            }
            return getSecurityStatus(page, password, accountDashboardURL, email, loginURL);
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
});
