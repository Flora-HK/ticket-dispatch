import { type APIRequestContext, expect, test } from "@playwright/test"

import { apiBaseUrl, firstSuperuser, firstSuperuserPassword } from "./config.ts"
import { randomEmail, randomPassword, randomTeamName } from "./utils/random.ts"
import { logInUser } from "./utils/user.ts"

async function adminToken(request: APIRequestContext) {
  const response = await request.post(`${apiBaseUrl}/login/access-token`, {
    form: {
      username: firstSuperuser,
      password: firstSuperuserPassword,
    },
  })
  expect(response.status()).toBe(200)
  return (await response.json()).access_token as string
}

test("Handler receives a dispatched notification without refreshing", async ({
  browser,
  request,
}) => {
  test.setTimeout(60_000)
  const token = await adminToken(request)
  const authHeaders = { Authorization: `Bearer ${token}` }
  const handlerEmail = randomEmail()
  const handlerPassword = randomPassword()
  const handlerName = "实时通知处理人"
  const ticketTitle = `实时通知工单 ${Date.now()}`

  const createdUser = await request.post(`${apiBaseUrl}/users`, {
    headers: {
      ...authHeaders,
      "Idempotency-Key": crypto.randomUUID(),
    },
    data: {
      email: handlerEmail,
      password: handlerPassword,
      full_name: handlerName,
      roles: ["HANDLER"],
    },
  })
  expect(createdUser.status()).toBe(201)
  const handler = await createdUser.json()

  const createdTeam = await request.post(`${apiBaseUrl}/teams`, {
    headers: {
      ...authHeaders,
      "Idempotency-Key": crypto.randomUUID(),
    },
    data: { name: randomTeamName() },
  })
  expect(createdTeam.status()).toBe(201)
  const team = await createdTeam.json()

  const membership = await request.put(
    `${apiBaseUrl}/teams/${team.id}/members/${handler.id}`,
    {
      headers: {
        ...authHeaders,
        "Idempotency-Key": crypto.randomUUID(),
      },
      data: {
        is_available: true,
        expected_team_version: team.version,
      },
    },
  )
  expect(membership.status()).toBe(200)

  const createdTicket = await request.post(`${apiBaseUrl}/tickets`, {
    headers: {
      ...authHeaders,
      "Idempotency-Key": crypto.randomUUID(),
    },
    data: {
      team_id: team.id,
      title: ticketTitle,
      description: "验证 SSE 无需刷新即可刷新 Handler 通知列表。",
    },
  })
  expect(createdTicket.status()).toBe(201)
  const ticket = await createdTicket.json()

  const handlerContext = await browser.newContext({
    storageState: { cookies: [], origins: [] },
  })
  const handlerPage = await handlerContext.newPage()
  try {
    await logInUser(handlerPage, handlerEmail, handlerPassword)
    await handlerPage.goto("/notifications")
    await expect(handlerPage.getByText("当前没有通知")).toBeVisible()
    await expect(
      handlerPage.locator('[data-notification-stream="connected"]'),
    ).toBeVisible({ timeout: 10_000 })

    const dispatched = await request.post(
      `${apiBaseUrl}/tickets/${ticket.id}/dispatch`,
      {
        headers: {
          ...authHeaders,
          "Idempotency-Key": crypto.randomUUID(),
        },
        data: {
          mode: "MANUAL",
          handler_id: handler.id,
          reason: null,
          expected_ticket_version: ticket.version,
          expected_assignment_id: null,
          expected_assignment_version: null,
        },
      },
    )
    expect(dispatched.status()).toBe(201)

    await expect(handlerPage).toHaveURL(/\/notifications$/)
    await expect(
      handlerPage.getByText(`工单“${ticketTitle}”已派发给你。`),
    ).toBeVisible({ timeout: 10_000 })
  } finally {
    await handlerContext.close()
  }
})
