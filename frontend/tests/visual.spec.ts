import { test } from "@playwright/test"

import { apiBaseUrl, firstSuperuser, firstSuperuserPassword } from "./config.ts"
import { waitForAuthenticatedApp } from "./utils/app.ts"

const pages = [
  ["overview", "/", true],
  ["dispatch", "/dispatch", true],
  ["tickets", "/tickets", true],
  ["notifications", "/notifications", true],
  ["admin-users", "/admin/users", false],
  ["admin-teams", "/admin/teams", false],
  ["admin-audit", "/admin/audit", false],
] as const

async function signInAsDispatcher(page: import("@playwright/test").Page) {
  await page.goto("/login")
  await page.evaluate(() => localStorage.removeItem("access_token"))
  await page.reload()
  await page.getByTestId("email-input").fill("demo.dispatcher@example.com")
  await page.getByTestId("password-input").fill("Demo-dispatch-2026!")
  await page.getByRole("button", { name: "登录" }).click()
  await page.waitForURL("/")
}

for (const [name, path, asDispatcher] of pages) {
  test(`capture ${name}`, async ({ page }, testInfo) => {
    const screenshotProject = testInfo.project.name.replace(/^visual-/, "")
    if (asDispatcher) await signInAsDispatcher(page)
    await page.goto(path)
    await waitForAuthenticatedApp(page)
    await page.screenshot({
      path: `playwright/screenshots/${name}-${screenshotProject}.png`,
      fullPage: true,
    })
  })
}

test("capture dark overview", async ({ page }, testInfo) => {
  const screenshotProject = testInfo.project.name.replace(/^visual-/, "")
  await signInAsDispatcher(page)
  await page.evaluate(() => localStorage.setItem("vite-ui-theme", "dark"))
  await page.reload()
  await waitForAuthenticatedApp(page)
  await page.screenshot({
    path: `playwright/screenshots/overview-dark-${screenshotProject}.png`,
    fullPage: true,
  })
})

test("capture ticket detail", async ({ page, request }, testInfo) => {
  const screenshotProject = testInfo.project.name.replace(/^visual-/, "")
  const login = await request.post(`${apiBaseUrl}/login/access-token`, {
    form: {
      username: firstSuperuser,
      password: firstSuperuserPassword,
    },
  })
  const token = (await login.json()).access_token as string
  const tickets = await request.get(
    `${apiBaseUrl}/tickets?limit=1&sort=updated_at:desc`,
    { headers: { Authorization: `Bearer ${token}` } },
  )
  const ticket = (await tickets.json()).items[0] as { id: string }

  await signInAsDispatcher(page)
  await page.goto(`/tickets/${ticket.id}`)
  await waitForAuthenticatedApp(page)
  await page.screenshot({
    path: `playwright/screenshots/ticket-detail-${screenshotProject}.png`,
    fullPage: true,
  })
})
