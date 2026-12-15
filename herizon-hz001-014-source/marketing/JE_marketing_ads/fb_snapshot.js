const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 2200 } });
  page.setDefaultTimeout(45000);
  await page.goto('https://www.facebook.com/people/JE-Horizon/61584722069784/', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(6000);
  const title = await page.title();
  const text = await page.evaluate(() => document.body ? document.body.innerText.slice(0, 8000) : '');
  const url = page.url();
  await page.screenshot({ path: 'E:/JE_marketing_ads/fb-page.png', fullPage: false });
  console.log('URL=' + url);
  console.log('TITLE=' + title);
  console.log('---TEXT---');
  console.log(text);
  await browser.close();
})().catch(e => { console.error('FAIL ' + e.message); process.exit(1); });
