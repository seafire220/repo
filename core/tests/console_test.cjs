// Drives the console in headless Chromium against tests/virtual_device.py. Usage: node console_test.cjs URL CHAR_FILE SHOT_DIR
const { chromium } = require("playwright");
const [url, charFile, shots] = process.argv.slice(2);
const checks = [];
const check = (name, ok) => { checks.push([name, ok]); console.log((ok ? "PASS " : "FAIL ") + name); };
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  // (The browser logs each 401 answer. Once the checks ask for some, its line for them is not a script error.)
  let asking401 = false;
  const line401 = "Failed to load resource: the server responded with a status of 401 (Unauthorized)";
  page.on("console", (m) => { if (m.type() === "error" && !(asking401 && m.text() === line401)) errors.push(m.text()); });
  // The page is still once no request to the device is under way (the live events' stream aside) for half a second.
  const going = new Set();
  page.on("request", (q) => { if (q.url().includes("/api/") && !q.url().endsWith("/api/events")) going.add(q); });
  for (const done of ["requestfinished", "requestfailed"]) page.on(done, (q) => going.delete(q));
  const still = async () => { for (let quiet = 0; quiet < 5; quiet = going.size ? 0 : quiet + 1) await page.waitForTimeout(100); };
  await page.goto(url);
  await page.waitForSelector("#login:not([hidden])");
  check("first visit asks to set a password", (await page.textContent("#login-title")) === "Set a password");
  await page.fill("#login-password", "a good password");
  await page.click("#login-form button");
  await page.waitForSelector("#home:not([hidden])");
  check("after setup the home screen shows", true);
  await page.click("#tabs button[data-tab=characters]");
  await page.setInputFiles("#char-file", charFile);
  await page.waitForSelector("#char-list li");
  check("an uploaded character appears", (await page.textContent("#char-list")).includes("Aria"));
  await page.click("#tabs button[data-tab=home]");
  check("it becomes the active character", (await page.textContent("#home-name")) === "Aria");
  await page.fill("#say-text", "hello there");
  await page.click("#say-form button");
  await page.waitForFunction(() => document.querySelector("#log").textContent.includes("stand-in reply"), null, { timeout: 10000 });
  check("typed words get a spoken reply in the log", true);
  check("the timer tag is acted on, not read out", (await page.textContent("#log")).includes("Timer:") && !(await page.textContent("#log")).includes("[timer"));
  await page.screenshot({ path: shots + "/console-home.png", fullPage: true });
  await page.click("#tabs button[data-tab=services]");
  await page.selectOption("#llm-provider", "openai");
  const box = page.locator('[data-key-for="llm"]');
  check("choosing a service shows where to get its key", (await box.textContent()).includes("platform.openai.com"));
  check("an option for another service stays hidden", await page.locator("#llm-effort").isHidden());
  await box.locator("input").fill("sk-very-secret-test-key-123");
  await box.locator("button").click();
  await page.waitForFunction(() => document.querySelector('[data-key-for="llm"]').textContent.includes("Key saved"));
  check("a saved key shows as set", true);
  const html = await page.content();
  check("the key itself never comes back to the page", !html.includes("sk-very-secret"));
  await page.screenshot({ path: shots + "/console-services.png", fullPage: true });
  await page.click("#tabs button[data-tab=memory]");
  await page.waitForFunction(() => document.querySelector("#mem-now").textContent.includes("A conversation is going on"));
  check("the conversation shows in memory", true);
  await page.click("#tabs button[data-tab=animation]");
  await page.click("#btn-rec-start");
  await page.waitForSelector("#rec-box:not([hidden])");
  check("the Animation tab gives a phone a link with a one-time code",
    /\/r\/[A-Z2-9]{6}$/.test(await page.textContent("#rec-link")) && await page.$eval("#rec-qr", (i) => !i.hidden));
  await page.click("#btn-rec-end");
  await page.waitForSelector("#rec-box", { state: "hidden" });
  check("and stops it when asked", true);
  // A wrong password typed on the page is said there: the device answers 401 for it, but the login has not ended.
  asking401 = true;
  await page.click("#tabs button[data-tab=device]");
  const staysOnPage = async () => await page.isHidden("#login") && await page.isVisible("#device");
  await page.check("#dev-family");
  await page.click("#btn-save-device");
  await page.waitForFunction(() => document.querySelector("#device-msg").textContent === "Saved.");
  await page.uncheck("#dev-family");
  await page.fill("#dev-family-pw", "not the password");
  await page.click("#btn-save-device");
  await page.waitForFunction(() => document.querySelector("#device-msg").textContent !== "Saved.");
  check("family-safe off with a wrong password says so, and the page stays",
    (await page.textContent("#device-msg")) === "the password is wrong" && await staysOnPage());
  await page.fill("#pw-old", "not the password");
  await page.fill("#pw-new", "another good password");
  await page.click("#pw-form button");
  await page.waitForFunction(() => document.querySelector("#pw-msg").textContent !== "");
  check("changing the password with a wrong current one says so, and the page stays",
    (await page.textContent("#pw-msg")) === "the current password is wrong" && await staysOnPage());
  page.once("dialog", (d) => d.accept());
  await page.fill("#reset-password", "not the password");     // (RESET not typed: nothing could be reset)
  await page.click("#reset-form button");
  await page.waitForFunction(() => document.querySelector("#reset-msg").textContent !== "");
  check("a reset with a wrong password says so, and the page stays",
    (await page.textContent("#reset-msg")) === "the password is wrong" && await staysOnPage());
  // A login that has really ended still brings the login back.
  await still();
  await page.context().clearCookies();
  await page.click("#tabs button[data-tab=device]");
  await page.waitForSelector("#login:not([hidden])");
  check("an ended login brings the login back", (await page.textContent("#login-title")) === "Log in");
  await page.fill("#login-password", "a good password");
  await page.click("#login-form button");
  await page.waitForSelector("#home:not([hidden])");
  await still();                                // (what the page loads on logging in, before the login ends again)
  await page.click("#tabs button[data-tab=device]");
  await page.click("#btn-logout");
  await page.waitForSelector("#login:not([hidden])");
  check("logging out returns to the login", (await page.textContent("#login-title")) === "Log in");
  check("no script errors", errors.length === 0 || (console.log(errors), false));
  await browser.close();
  process.exit(checks.every(([, ok]) => ok) ? 0 : 1);
})().catch((e) => { console.error(e); process.exit(2); });
