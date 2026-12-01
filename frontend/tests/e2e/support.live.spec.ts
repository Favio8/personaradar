import { test, expect, type Page } from '@playwright/test'

// Explicit opt-in to the disposable HTTP harness, whose Feishu adapter is simulated.
test.skip(
  process.env.RR_SUPPORT_LIVE !== '1',
  'Requires the isolated support browser harness',
)
test.describe.configure({ timeout: 90_000 })

async function login(page: Page, admin = false, destination?: string) {
  await page.goto(destination || (admin ? '/login' : '/portal/login'))
  await expect(page).toHaveURL(/\/login$/)
  await page
    .getByLabel(admin ? '管理员账号' : '学号', { exact: true })
    .fill(admin ? 'support_admin' : 'support_a')
  await page
    .getByLabel('密码', { exact: true })
    .fill(
      admin
        ? 'support-browser-admin-password'
        : 'support-browser-member-password',
    )
  await page
    .getByRole('button', { name: admin ? '进入控制台' : '进入个人主页' })
    .click()
  await expect(page).not.toHaveURL(/\/login$/)
}

async function choose(page: Page, label: string, value: string) {
  await page.getByLabel(label, { exact: true }).click()
  await page
    .locator('.ant-select-dropdown:visible')
    .getByText(value, { exact: true })
    .click()
}

test('real portal uploads retain form data and complete a human verification loop', async ({
  page,
  browser,
  baseURL,
}, info) => {
  expect(baseURL).toMatch(/^http:\/\/(127\.0\.0\.1|localhost):3013$/)
  await login(page, false, '/portal/support')
  await expect(page).toHaveURL(/\/portal\/support$/)
  await page.getByRole('button', { name: /提交反馈$/ }).click()
  const dialog = page.getByRole('dialog', { name: '提交问题或建议' })
  const title = `浏览器验收 ${info.project.name} ${Date.now()}`
  await dialog.getByLabel('标题', { exact: true }).fill(title)
  await dialog
    .getByLabel('内容描述', { exact: true })
    .fill('隔离环境的截图、日志和失败重试验收')
  const input = dialog.locator('input[type=file]')
  await expect(dialog.getByRole('button', { name: /提交反馈$/ })).toBeEnabled()
  await input.setInputFiles([
    {
      name: 'trace.log',
      mimeType: 'text/plain',
      buffer: Buffer.from('synthetic debug log'),
    },
    {
      name: 'broken.png',
      mimeType: 'image/png',
      buffer: Buffer.from('invalid image'),
    },
  ])
  await expect(dialog.getByText('上传完成', { exact: true })).toHaveCount(1, {
    timeout: 20_000,
  })
  await expect(dialog.getByRole('button', { name: /重试$/ })).toBeVisible()
  await expect(dialog.getByLabel('标题', { exact: true })).toHaveValue(title)
  await expect(dialog.getByRole('button', { name: /提交反馈$/ })).toBeDisabled()
  await dialog
    .getByRole('button', { name: '移除 broken.png', exact: true })
    .click()
  // A real PNG is pasted through the same ClipboardEvent used by the portal.
  await dialog.locator('.support-upload').evaluate((element) => {
    const canvas = document.createElement('canvas')
    canvas.width = 100
    canvas.height = 60
    canvas.getContext('2d')!.fillRect(0, 0, 100, 60)
    const bytes = Uint8Array.from(atob(canvas.toDataURL().split(',')[1]), (c) =>
      c.charCodeAt(0),
    )
    const clipboardData = new DataTransfer()
    clipboardData.items.add(
      new File([bytes], 'pasted.png', { type: 'image/png' }),
    )
    element.dispatchEvent(
      new ClipboardEvent('paste', { clipboardData, bubbles: true }),
    )
  })
  await expect(dialog.getByText('上传完成', { exact: true })).toHaveCount(2, {
    timeout: 20_000,
  })
  await dialog.getByRole('button', { name: /提交反馈$/ }).click()
  await expect(page).toHaveURL(/\/portal\/support\/FB-\d+$/)
  const ticketNo = page.url().split('/').pop()!
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  await expect(page.getByText('trace.log', { exact: true })).toBeVisible()
  await page.locator('.support-file-item img').click()
  await expect(page.locator('.ant-image-preview')).toBeVisible()
  await page.locator('.ant-image-preview-close').click()
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.screenshot({
    path: info.outputPath('portal-submitted.png'),
    fullPage: true,
  })

  const adminContext = await browser.newContext({
    viewport: page.viewportSize() || undefined,
  })
  const admin = await adminContext.newPage()
  await login(admin, true, `${baseURL}/support/${ticketNo}`)
  await expect(admin).toHaveURL(new RegExp(`/support/${ticketNo}$`))
  await admin
    .getByRole('button', { name: '领取并开始处理', exact: true })
    .click()
  await expect(
    admin.getByText('已领取并开始处理', { exact: true }),
  ).toBeVisible()
  await admin
    .getByRole('button', { name: '记录修复与验证', exact: true })
    .click()
  const work = admin.getByRole('dialog', { name: '记录处理结果' })
  await work
    .getByLabel('内部处理摘要', { exact: true })
    .fill('browser-internal-evidence')
  await work
    .getByLabel('实际验证结果', { exact: true })
    .fill('截图上传和鉴权下载通过')
  await choose(admin, '同时更新状态', '待验收')
  await work
    .getByLabel('公开处理说明', { exact: true })
    .fill('反馈功能验收处理完成')
  await work
    .getByLabel('成员验收方法', { exact: true })
    .fill('重新打开详情并确认附件和进度')
  await work.getByRole('button', { name: '保存处理结果', exact: true }).click()
  await expect(work).not.toBeVisible()
  await admin.evaluate(() => window.scrollTo(0, 0))
  await admin.screenshot({
    path: info.outputPath('admin-verification.png'),
    fullPage: true,
  })
  await page.reload()
  await expect(
    page.getByText('反馈功能验收处理完成', { exact: true }).first(),
  ).toBeVisible()
  await expect(
    page.getByText('browser-internal-evidence', { exact: true }),
  ).toHaveCount(0)
  await page
    .getByRole('button', { name: '更新状态／确认结果', exact: true })
    .click()
  await choose(page, '目标状态', '已解决')
  await page
    .getByRole('dialog', { name: '更新处理状态' })
    .getByRole('button', { name: '保存处理结果' })
    .click()
  await expect(
    page
      .locator('.support-detail-grid')
      .getByText('已解决', { exact: true })
      .first(),
  ).toBeVisible()
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  )
  expect(overflow).toBe(false)
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.screenshot({
    path: info.outputPath('portal-resolved.png'),
    fullPage: true,
  })
  await adminContext.close()
})

test('admin can replace receiver, test notifications and issue scoped Agent access', async ({
  page,
  baseURL,
}, info) => {
  expect(baseURL).toMatch(/^http:\/\/(127\.0\.0\.1|localhost):3013$/)
  await login(page, true)
  await page.goto('/support')
  await page.getByRole('button', { name: /通知与 Agent$/ }).click()
  const drawer = page.getByRole('dialog', { name: '反馈通知与 Agent 访问' })
  await drawer
    .getByLabel('手动填写 open_id', { exact: true })
    .fill('ou_browser_a')
  await drawer.getByRole('switch').check()
  await drawer.getByRole('button', { name: /保存通知设置$/ }).click()
  await expect(
    page.getByText('通知设置已生效', { exact: true }).last(),
  ).toBeVisible()
  await drawer.getByRole('button', { name: /发送测试消息$/ }).click()
  await expect(
    drawer.getByText('测试结果 已通知', { exact: true }),
  ).toBeVisible({ timeout: 15_000 })
  await drawer
    .getByLabel('手动填写 open_id', { exact: true })
    .fill('ou_browser_b')
  await drawer.getByRole('button', { name: /保存通知设置$/ }).click()
  await expect(
    page.getByText('通知设置已生效', { exact: true }).last(),
  ).toBeVisible()
  await drawer.getByRole('tab', { name: '投递回执', exact: true }).click()
  await expect(
    drawer
      .getByRole('tabpanel', { name: '投递回执', exact: true })
      .getByText(/simulated-/)
      .first(),
  ).toBeVisible()
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.screenshot({
    path: info.outputPath('notification-receipts.png'),
    fullPage: true,
  })
  const headers = {
    Authorization: 'Bearer support-browser-admin-token-synthetic',
  }
  const draft = await page.request.post(
    `${baseURL}/api/admin/support/upload-sessions`,
    { headers, data: {} },
  )
  const created = await page.request.post(
    `${baseURL}/api/admin/support/tickets`,
    {
      headers,
      data: {
        upload_session_id: (await draft.json()).id,
        title: `Agent 验收 ${info.project.name}`,
        description: '指定工单令牌读取和撤销验收',
        visibility: 'private',
      },
    },
  )
  expect(created.status()).toBe(201)
  const ticket = await created.json()
  await drawer.getByRole('tab', { name: 'Agent 访问', exact: true }).click()
  await drawer.getByText('创建 Agent 访问令牌', { exact: true }).click()
  const agentName = `browser-scoped-${Date.now()}`
  await drawer.getByLabel('Agent 名称', { exact: true }).fill(agentName)
  await drawer
    .getByLabel('授权工单编号', { exact: true })
    .fill(ticket.ticket_no)
  const tokenResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith('/agent-tokens') &&
      response.request().method() === 'POST',
  )
  await drawer.getByRole('button', { name: '生成令牌', exact: true }).click()
  const token = await (await tokenResponse).json()
  expect(token.token).toMatch(/^rrfb_/)
  await page
    .getByRole('dialog', { name: '保存 Agent 访问令牌' })
    .getByRole('button', { name: '已保存', exact: true })
    .click()
  const context = await page.request.get(
    `${baseURL}/api/agent/support/tickets/${ticket.ticket_no}/context`,
    { headers: { Authorization: `Bearer ${token.token}` } },
  )
  expect(context.status()).toBe(200)
  expect((await context.json()).ticket.ticket_no).toBe(ticket.ticket_no)
  const row = drawer.getByRole('row').filter({ hasText: agentName })
  await row.getByRole('button', { name: /撤\s*销$/ }).click()
  await expect(row.getByText('已撤销', { exact: true })).toBeVisible()
  const rejected = await page.request.get(
    `${baseURL}/api/agent/support/tickets/${ticket.ticket_no}/context`,
    { headers: { Authorization: `Bearer ${token.token}` } },
  )
  expect(rejected.status()).toBe(401)
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.screenshot({
    path: info.outputPath('agent-scope-revoked.png'),
    fullPage: true,
  })
})
