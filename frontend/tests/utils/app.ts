import { expect, type Page } from "@playwright/test"

export async function waitForAuthenticatedApp(page: Page) {
  await expect(
    page.locator('[data-notification-stream="connected"]'),
  ).toBeVisible({ timeout: 10_000 })
  await expect(page.getByRole("heading").first()).toBeVisible()
  const refreshButtons = page.getByRole("button", { name: "刷新" })
  if ((await refreshButtons.count()) > 0) {
    await expect(refreshButtons.first()).toBeEnabled({ timeout: 10_000 })
  }
  await page.evaluate(() => document.fonts.ready)
}
