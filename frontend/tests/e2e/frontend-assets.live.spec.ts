import { test, expect } from '@playwright/test'

const targets = process.env.RR_PRODUCTION_SMOKE_URLS?.split(',').filter(Boolean)
const bases = targets ?? ['http://127.0.0.1:3000']

test.skip(!targets?.length, 'Set RR_PRODUCTION_SMOKE_URLS to check a production build')

for (const base of bases) {
  for (const [path, heading] of [['/portal/login', '组员登录'], ['/login', '管理员登录']]) {
    test(`production assets and rendered login ${base}${path}`, async ({ page, request }, testInfo) => {
      const errors: string[] = []
      page.on('pageerror', error => errors.push(error.message))
      page.on('response', response => {
        if (['script', 'stylesheet'].includes(response.request().resourceType()) && response.status() >= 400) {
          errors.push(`${response.status()} ${response.url()}`)
        }
      })
      await page.goto(`${base}${path}`, { waitUntil: 'networkidle' })
      await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible()
      await expect(page.locator('input[type="password"]')).toBeVisible()

      const script = await page.locator('script[type="module"][src]').first().getAttribute('src')
      const style = await page.locator('link[rel="stylesheet"][href]').first().getAttribute('href')
      for (const [asset, mime] of [[script, 'javascript'], [style, 'text/css']]) {
        expect(asset).toMatch(/^\/assets\//)
        const response = await request.get(new URL(asset!, base).href)
        expect(response.status()).toBe(200)
        expect(response.headers()['content-type']).toContain(mime)
      }
      expect(errors).toEqual([])
      await page.screenshot({ path: testInfo.outputPath('rendered-login.png'), fullPage: true })
    })
  }
}
