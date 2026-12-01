import { expect, test } from '@playwright/test'

async function login(page: import('@playwright/test').Page) {
  await page.goto('/login')
  await page.getByLabel('管理员账号').fill('admin')
  await page.getByLabel('密码').fill('research-radar-admin')
  await page.getByRole('button', { name: '进入控制台' }).click()
  await expect(page.getByRole('heading', { name: '运行总览' })).toBeVisible({ timeout: 15_000 })
}

test('admin can sign in and navigate core management views', async ({ page }, testInfo) => {
  await login(page)
  await page.screenshot({ path: testInfo.outputPath('dashboard.png'), fullPage: true })

  for (const [menu, heading] of [
    ['飞书群', '飞书群'],
    ['成员画像', '成员画像'],
    ['成员推荐', '成员推荐'],
    ['论文库', '论文库'],
    ['任务中心', '任务中心'],
    ['系统状态', '系统状态'],
  ] as const) {
    await page.getByRole('menuitem', { name: menu }).click()
    await expect(page.getByRole('heading', { name: heading })).toBeVisible()
  }

  await expect(page.getByText('PostgreSQL')).toBeVisible()
  await expect(page.getByText('Celery Worker / Beat')).toBeVisible()
})

test('task center exposes creation and active task controls', async ({ page }) => {
  await login(page)
  await page.getByRole('menuitem', { name: '任务中心' }).click()
  await expect(page.getByRole('button', { name: '新建任务' })).toBeVisible()
  await expect(page.getByTitle('停止任务').first()).toBeVisible()
})

test('login and dashboard remain usable at a narrow viewport', async ({ page }, testInfo) => {
  await login(page)
  await expect(page.getByText('论文收录')).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('dashboard-mobile.png'), fullPage: true })
})

test('direct dashboard access without a session redirects to login', async ({ page }) => {
  await page.goto('/dashboard')
  await expect(page.getByRole('heading', { name: '管理员登录' })).toBeVisible()
  await expect(page).toHaveURL(/\/login$/)
})
