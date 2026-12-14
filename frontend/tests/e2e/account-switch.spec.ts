import { expect, test } from '@playwright/test'

test('cancelled password reset never follows the admin to another account', async ({ page }) => {
  const items = ['alpha', 'beta'].map((username, i) => ({
    id: i + 1, username, open_id: 'person-' + i, enabled: true, chats: [],
    display_name: null, member_name: null, last_login_at: null, created_at: null,
  }))
  const writes: string[] = []
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (route.request().method() !== 'GET') writes.push(path)
    if (path === '/api/workspace') return route.fulfill({ json: { single_user_mode: false } })
    if (path === '/api/admin/auth/me') return route.fulfill({ json: { username: 'admin' } })
    if (path === '/api/admin/member-accounts') return route.fulfill({ json: { items, total: 2 } })
    return route.fulfill({ status: 403, json: { detail: 'Unexpected request' } })
  })
  await page.goto('/accounts')
  await expect(page.getByRole('row').filter({ hasText: 'alpha' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
  const open = async (username: string) => {
    const row = page.getByRole('row').filter({ hasText: username })
    await row.getByRole('button', { name: /重置密码/ }).click()
    const dialog = page.getByRole('dialog', { name: '重置密码：' + username })
    await expect(dialog).toBeVisible()
    return dialog.getByLabel('新密码')
  }
  await (await open('alpha')).fill('temporary-test-value')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(await open('beta')).toHaveValue('')
  expect(writes).toEqual([])
})
