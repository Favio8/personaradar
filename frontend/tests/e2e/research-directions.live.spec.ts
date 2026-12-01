import { expect, test, type Page, type APIRequestContext } from '@playwright/test'
import path from 'node:path'

test.skip(!process.env.RD_LIVE_E2E, 'Requires the opt-in isolated real backend and worker')
test.setTimeout(180_000)
test.use({ actionTimeout: 10_000, navigationTimeout: 15_000 })
const evidence = path.resolve(process.cwd(), '../../_workspace/.tmp-quality/research-directions-fix-20261018')
test.beforeEach(async ({ request }) => {
  await expect.poll(async () => {
    try { return (await request.get('/ready')).status() } catch { return 0 }
  }, { timeout: 30_000, intervals: [500, 1000] }).toBe(200)
})

async function login(page: Page, username: string) {
  await page.goto('/portal/login')
  await page.getByLabel('学号', { exact: true }).fill(username)
  await page.getByLabel('密码', { exact: true }).fill('e2e-password-123')
  const response = page.waitForResponse(response => response.url().endsWith('/api/member/auth/login'))
  await page.getByRole('button', { name: /登录|进入/ }).click()
  const loginResponse = await response
  expect(loginResponse.ok(), await loginResponse.text()).toBeTruthy()
  await page.waitForURL(/\/portal\/?$/)
}
async function json(request: APIRequestContext, url: string) {
  const response = await request.get(url)
  expect(response.ok(), await response.text()).toBeTruthy()
  return response.json()
}
async function headers(page: Page) {
  const cookies = await page.context().cookies()
  return { 'X-CSRF-Token': cookies.find(cookie => cookie.name === 'rr_member_csrf')!.value }
}
async function createDirection(page: Page, name: string, description: string) {
  await page.getByRole('button', { name: '新增方向', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新增研究方向' })
  await dialog.getByLabel('方向名称', { exact: true }).fill(name)
  await dialog.getByLabel(/简单说说/).fill(description)
  const created = page.waitForResponse(response => new URL(response.url()).pathname === '/api/member/research-directions' && response.request().method() === 'POST')
  await dialog.getByRole('button', { name: '创建草稿', exact: true }).click()
  const response = await created
  expect(response.status(), await response.text()).toBe(201)
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  return (await response.json()).id as number
}
async function addDOI(page: Page, doi: string) {
  await page.getByRole('button', { name: '添加代表论文', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '添加代表论文' })
  await dialog.getByLabel('输入方式').click()
  await page.getByRole('option', { name: 'DOI', exact: true }).click()
  await dialog.getByLabel('论文标题、标识符或链接').fill(doi)
  await dialog.getByRole('button', { name: '添加并解析' }).click()
  await expect(page.getByRole('button', { name: '核对无误', exact: true })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: '核对无误', exact: true }).click()
  await expect(page.getByText('已核对 1 篇，最多 3 篇', { exact: true })).toBeVisible()
}
async function closeDrawer(page: Page, name: string) {
  await page.getByRole('dialog', { name, exact: true }).getByRole('button', { name: /关闭|Close/ }).click()
}

test('real portal, PDF, Celery generation, publish, recommendation, compatibility and recovery', async ({ page, browser }, info) => {
  const username = 'e2e_' + info.project.name + '_' + Date.now()
  const adminHeaders = { Authorization: 'Bearer rd-e2e-token' }
  const chatIds = ['chat_' + username, 'chat_' + username + '_second']
  for (const chat_id of chatIds) {
    const chat = await page.request.post('/api/admin/chats', {
      headers: adminHeaders, data: { chat_id, chat_name: '合成联调研究群', enabled: true, push_config: { night_silence: { enabled: false }, min_interval_minutes: 1 } },
    })
    expect(chat.ok(), await chat.text()).toBeTruthy()
    const member = await page.request.post('/api/admin/members', {
      headers: adminHeaders, data: { chat_id, open_id: 'ou_' + username, name: '合成联调成员' },
    })
    expect(member.ok(), await member.text()).toBeTruthy()
  }
  const account = await page.request.post('/api/admin/member-accounts', {
    headers: adminHeaders, data: { username, open_id: 'ou_' + username, password: 'e2e-password-123', display_name: '联调账号' },
  })
  expect(account.status(), await account.text()).toBe(201)
  const directionName = '事件相机研究 ' + info.project.name
  const description = 'I study event camera edge object detection with low power and low latency.'
  const pageErrors: string[] = []
  page.on('pageerror', error => pageErrors.push(error.message))
  await login(page, username)
  const existing = await json(page.request, '/api/member/research-directions')
  for (const item of existing.items.filter((item: { archived: boolean }) => !item.archived)) {
    await page.request.post('/api/member/research-directions/' + item.id + '/archive', { headers: await headers(page) })
  }
  await page.goto('/portal/profile')
  await expect(page.getByRole('tab', { name: '推荐偏好', exact: true })).toBeVisible()
  await expect(page.getByRole('tab', { name: '画像摘要', exact: true })).toHaveCount(0)
  const id = await createDirection(page, directionName, description)
  await addDOI(page, '10.1000/e2e.seed.' + info.project.name)

  // This is an actual binary upload with a Chinese filename and real PDF text extraction.
  await page.getByRole('button', { name: '添加代表论文', exact: true }).click()
  let dialog = page.getByRole('dialog', { name: '添加代表论文' })
  await dialog.getByLabel('输入方式').click()
  await page.getByRole('option', { name: '上传 PDF', exact: true }).click()
  await dialog.locator('input[type=file]').setInputFiles(path.join(evidence, '研究论文.pdf'))
  await dialog.getByRole('button', { name: '添加并解析' }).click()
  await expect(page.getByRole('button', { name: '核对无误', exact: true })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: '核对无误', exact: true }).click()
  await expect(page.getByText('已核对 2 篇，最多 3 篇', { exact: true })).toBeVisible()

  let detail = await json(page.request, '/api/member/research-directions/' + id)
  expect(detail.draft.papers.some((paper: { raw_input: string }) => paper.raw_input === '研究论文.pdf')).toBeTruthy()
  expect(detail.draft.papers.some((paper: { material_level: string }) => paper.material_level === 'fulltext_excerpt')).toBeTruthy()
  expect((await json(page.request, '/api/member/academic-profile')).has_confirmed_directions).toBeFalsy()

  // Genuine server-side rejection, not an intercepted success response.
  const badUpload = await page.request.post('/api/member/research-directions/' + id + '/papers/upload?expected_revision=' + detail.draft.revision, {
    headers: { ...await headers(page), 'Content-Type': 'application/pdf', 'X-Filename': 'fake.pdf' }, data: Buffer.from('not PDF'),
  })
  expect(badUpload.status()).toBe(422)
  expect((await json(page.request, '/api/member/research-directions/' + id)).draft.papers).toHaveLength(2)
  const missingCsrf = await page.request.patch('/api/member/research-directions/' + id, { data: { expected_revision: detail.draft.revision, name: 'Should not be saved' } })
  expect(missingCsrf.status()).toBe(403)

  const acceptedTask = page.waitForResponse(response => response.url().endsWith('/research-directions/' + id + '/generate') && response.request().method() === 'POST')
  await page.getByRole('button', { name: 'AI 整理说明', exact: true }).click()
  expect((await acceptedTask).status()).toBe(202)
  await page.reload()
  // Return to the same persisted task instead of creating another model request.
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).tasks[0]?.status, { timeout: 20_000 }).toBe('succeeded')
  await expect(page.getByLabel('匹配摘要', { exact: true })).toHaveValue(description)
  await page.getByLabel('方法', { exact: true }).fill('Transformer')
  await page.getByLabel('方法', { exact: true }).press('Enter')
  await page.getByLabel('匹配摘要', { exact: true }).fill(description + ' I focus on Transformer methods.')
  await page.getByRole('button', { name: '确认方向', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).active_version?.version_no).toBe(1)
  detail = await json(page.request, '/api/member/research-directions/' + id)
  expect(detail.active_version.structured.methods).toEqual(['Transformer'])
  expect(detail.active_version.structured.field_basis.methods.source).toBe('user_edit')
  const firstVersionId = detail.active_version.id
  const revision = detail.draft.revision
  const again = await page.request.post('/api/member/research-directions/' + id + '/confirm', { headers: await headers(page), data: { expected_revision: revision } })
  expect(again.ok(), await again.text()).toBeTruthy()
  expect((await again.json()).direction.active_version.id).toBe(firstVersionId)
  await page.screenshot({ path: info.outputPath('directions-published.png'), fullPage: true })

  await page.getByRole('button', { name: '查看生效画像', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '当前生效画像' }).getByText('Transformer', { exact: false }).first()).toBeVisible()
  await closeDrawer(page, '当前生效画像')
  await page.getByRole('tab', { name: '推荐偏好', exact: true }).click()
  await expect(page.getByText('当前方向文本（历史资料，只读）', { exact: true })).toHaveCount(0)
  await expect(page.getByText('研究方向已由“我的研究方向”管理', { exact: true })).toHaveCount(0)
  await page.getByLabel('额外感兴趣的关键词（选填）').fill('edge computing')
  await page.getByLabel('额外感兴趣的关键词（选填）').press('Enter')
  await page.getByRole('button', { name: '保存偏好', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/profiles')).every((profile: { keywords: string[] }) => profile.keywords.includes('edge computing'))).toBeTruthy()
  await page.screenshot({ path: info.outputPath('preferences-simplified.png'), fullPage: true })

  // Actual Celery discovery -> per-paper analysis -> chord -> allocation -> delivery adapter.
  const jobResponse = await page.request.post('/api/admin/jobs/daily-digest', {
    headers: { Authorization: 'Bearer rd-e2e-token' }, data: { chat_id: chatIds[0] },
  })
  expect(jobResponse.ok(), await jobResponse.text()).toBeTruthy()
  const jobId = (await jobResponse.json()).job_id
  await expect.poll(async () => {
    const response = await page.request.get('/api/admin/jobs/' + jobId, { headers: { Authorization: 'Bearer rd-e2e-token' } })
    const job = await response.json()
    if (job.status === 'failed') throw new Error(JSON.stringify(job))
    return job.status
  }, { timeout: 45_000, intervals: [1000, 1500, 2000] }).toBe('completed')
  await expect.poll(async () => (await json(page.request, '/api/member/recommendations')).items.filter((rec: { direction_evidence?: unknown[] }) => rec.direction_evidence?.length).length, { timeout: 20_000 }).toBeGreaterThan(0)
  const recs = (await json(page.request, '/api/member/recommendations')).items
  const originalEvidence = recs.find((rec: { direction_evidence?: unknown[] }) => rec.direction_evidence?.length).direction_evidence
  expect(originalEvidence[0].version_id).toBe(firstVersionId)

  // Reject and preserve edits; abandoning a draft must not silently save it.
  await page.goto('/portal/profile')
  await page.getByLabel('方向名称', { exact: true }).fill('未保存的名称')
  await page.getByRole('tab', { name: '推荐偏好', exact: true }).click()
  dialog = page.getByRole('dialog', { name: '有未保存的修改' })
  await dialog.getByRole('button', { name: '继续编辑', exact: true }).click()
  await expect(page.getByLabel('方向名称', { exact: true })).toHaveValue('未保存的名称')
  await page.getByRole('tab', { name: '推荐偏好', exact: true }).click()
  await page.getByRole('dialog', { name: '有未保存的修改' }).getByRole('button', { name: '放弃修改', exact: true }).click()
  await page.getByRole('tab', { name: /我的研究方向/ }).click()
  await expect(page.getByLabel('方向名称', { exact: true })).toHaveValue(directionName)
  await page.getByLabel('简单说说你在研究什么', { exact: true }).fill(description + ' Saved draft only.')
  await page.getByRole('tab', { name: '推荐偏好', exact: true }).click()
  await page.getByRole('dialog', { name: '有未保存的修改' }).getByRole('button', { name: '保存并继续', exact: true }).click()
  await expect(page.getByRole('heading', { name: '我的画像', exact: true })).toBeVisible()
  expect((await json(page.request, '/api/member/research-directions/' + id)).active_version.id).toBe(firstVersionId)
  await page.getByRole('tab', { name: /我的研究方向/ }).click()

  // Editing and failed generation leave v1 in effect.
  await page.getByLabel('简单说说你在研究什么', { exact: true }).fill(description + ' FAIL_MODEL')
  await page.getByRole('button', { name: 'AI 整理说明', exact: true }).click()
  await page.getByRole('dialog', { name: '重新整理这份说明？' }).getByRole('button', { name: '保留当前说明' }).click()
  await expect(page.getByLabel('简单说说你在研究什么', { exact: true })).toHaveValue(description + ' FAIL_MODEL')
  await page.getByRole('button', { name: 'AI 整理说明', exact: true }).click()
  await page.getByRole('dialog', { name: '重新整理这份说明？' }).getByRole('button', { name: '重新整理', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).tasks[0]?.status, { timeout: 20_000 }).toBe('failed')
  expect((await json(page.request, '/api/member/research-directions/' + id)).active_version.id).toBe(firstVersionId)
  await page.getByLabel('简单说说你在研究什么', { exact: true }).fill(description + ' Updated focus.')
  await page.getByRole('button', { name: 'AI 整理说明', exact: true }).click()
  await page.getByRole('dialog', { name: '重新整理这份说明？' }).getByRole('button', { name: '重新整理', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).tasks[0]?.status, { timeout: 20_000 }).toBe('succeeded')
  await expect(page.getByLabel('匹配摘要', { exact: true })).toHaveValue(description + ' Updated focus.')
  await page.getByRole('button', { name: '确认方向', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).active_version?.version_no).toBe(2)
  const preserved = (await json(page.request, '/api/member/recommendations')).items.find((rec: { direction_evidence?: unknown[] }) => rec.direction_evidence?.length).direction_evidence
  expect(preserved).toEqual(originalEvidence)
  await page.goto('/portal/papers')
  await page.getByText('查看方向与版本依据', { exact: true }).first().click()
  await expect(page.getByText('v1', { exact: true }).first()).toBeVisible()

  // Cross-account object access is checked by the actual authentication layer.
  const other = await browser.newContext({ baseURL: info.project.use.baseURL ?? process.env.RR_E2E_BASE_URL })
  await other.request.post('/api/member/auth/login', { data: { username: 'e2e_legacy', password: 'e2e-password-123' } })
  expect((await other.request.get('/api/member/research-directions/' + id)).status()).toBe(404)
  expect((await other.request.get('/api/member/research-direction-tasks/' + detail.tasks[0].id)).status()).toBe(404)
  await other.close()
  await page.goto('/portal/research-directions')
  await expect(page).toHaveURL(/\/portal\/profile/)
  await expect(page.getByLabel('方向名称', { exact: true })).toHaveValue(directionName)
  await page.getByRole('button', { name: '归档', exact: true }).click()
  dialog = page.getByRole('dialog', { name: '归档“' + directionName + '”？' })
  await expect(dialog.getByText(/最后一个生效方向/)).toBeVisible()
  await dialog.getByRole('button', { name: '确认归档', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/academic-profile')).has_confirmed_directions).toBeFalsy()
  await page.getByRole('button', { name: '恢复为草稿', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).archived).toBeFalsy()
  expect((await json(page.request, '/api/member/research-directions/' + id)).active_version).toBeNull()
  expect(pageErrors).toEqual([])
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy()
})

test('direct confirmation and optional AI work without representative papers', async ({ page }, info) => {
  const username = 'e2e_confirm_' + info.project.name + '_' + Date.now()
  const created = await page.request.post('/api/admin/member-accounts', {
    headers: { Authorization: 'Bearer rd-e2e-token' },
    data: { username, open_id: 'ou_' + username, password: 'e2e-password-123' },
  })
  expect(created.status()).toBe(201)
  await login(page, username)
  await page.goto('/portal/profile')
  const description = 'Research in low power event camera detection, focusing on real time edge devices.'
  const id = await createDirection(page, '直接确认方向 ' + info.project.name, description)
  const confirm = page.getByRole('button', { name: '确认方向', exact: true })
  await expect(confirm).toBeEnabled()
  await confirm.click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).active_version?.version_no).toBe(1)
  let detail = await json(page.request, '/api/member/research-directions/' + id)
  expect(detail.tasks).toEqual([])
  expect(detail.active_version.papers).toEqual([])
  expect(detail.active_version.structured.matching_summary).toBe(description)
  await page.screenshot({ path: info.outputPath('direct-confirmation.png'), fullPage: true })

  const updated = description + ' I also study sparse object tracking.'
  await page.getByLabel('简单说说你在研究什么', { exact: true }).fill(updated)
  await page.getByRole('button', { name: '保存草稿', exact: true }).click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).draft.description).toBe(updated)
  expect((await json(page.request, '/api/member/research-directions/' + id)).active_version.version_no).toBe(1)
  await confirm.click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).active_version?.version_no).toBe(2)
  detail = await json(page.request, '/api/member/research-directions/' + id)
  expect(detail.active_version.structured.matching_summary).toBe(updated)

  await page.getByRole('button', { name: 'AI 整理说明', exact: true }).click()
  await expect(page.getByLabel('匹配摘要', { exact: true })).toHaveValue(updated, { timeout: 20_000 })
  expect((await json(page.request, '/api/member/research-directions/' + id)).active_version.version_no).toBe(2)
  const edited = updated + ' Member reviewed summary.'
  await page.getByLabel('匹配摘要', { exact: true }).fill(edited)
  await confirm.click()
  await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).active_version?.version_no).toBe(3)
  detail = await json(page.request, '/api/member/research-directions/' + id)
  expect(detail.active_version.structured.matching_summary).toBe(edited)
  expect(detail.active_version.structured.keywords_en).toEqual(['event camera', 'edge detection'])
  await page.screenshot({ path: info.outputPath('ai-edit-and-confirm.png'), fullPage: true })
})

test('legacy account keeps editable original profile and original recommendation', async ({ page }) => {
  await login(page, 'e2e_legacy')
  await page.goto('/portal/profile?tab=preferences')
  await expect(page.getByLabel('原有研究描述', { exact: true })).toHaveValue('旧研究描述')
  await expect(page.getByLabel('额外感兴趣的关键词（选填）')).toBeVisible()
  const recs = await json(page.request, '/api/member/recommendations')
  const old = recs.items.find((rec: { reason: string }) => rec.reason === '原有推荐理由保持不变')
  expect(old.direction_evidence).toEqual([])
})

test('all public input formats, source failure, SSRF rejection and manual recovery use real API', async ({ page }, info) => {
  await login(page, 'e2e_legacy')
  const csrf = await headers(page)
  const response = await page.request.post('/api/member/research-directions', {
    headers: csrf, data: { name: '论文输入联调 ' + info.project.name, description: 'Research in event camera edge detection, with controlled source fixtures.' },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  const id = (await response.json()).id
  const add = async (input_kind: string, value: string) => {
    const detail = await json(page.request, '/api/member/research-directions/' + id)
    const result = await page.request.post('/api/member/research-directions/' + id + '/papers', {
      headers: csrf, data: { expected_revision: detail.draft.revision, input_kind, value },
    })
    expect(result.ok(), await result.text()).toBeTruthy()
    const refId = (await result.json()).paper.id
    await expect.poll(async () => (await json(page.request, '/api/member/research-directions/' + id)).draft.papers.find((paper: { id: number }) => paper.id === refId).parse_status, { timeout: 20_000 }).not.toBe('pending')
    return (await json(page.request, '/api/member/research-directions/' + id)).draft.papers.find((paper: { id: number }) => paper.id === refId)
  }
  expect((await add('title', 'A personally supplied uncommon seed title')).parse_status).toBe('user_only')
  expect((await add('doi', '10.1000/six.doi')).doi).toBe('10.1000/six.doi')
  expect((await add('arxiv', '2401.12345v2')).arxiv).toBe('2401.12345v2')
  expect((await add('url', 'https://doi.org/10.1000/six.url')).parse_status).toBe('resolved')
  expect((await add('pdf_url', 'https://papers.example.org/fixture.pdf')).material_level).toBe('fulltext_excerpt')
  const blocked = await add('pdf_url', 'http://127.0.0.1:8107/health')
  expect(blocked.parse_status).toBe('failed')
  expect(blocked.raw_input).toBe('http://127.0.0.1:8107/health')
  const failed = await add('title', 'FAIL_SOURCE retained input')
  expect(failed.parse_status).toBe('failed')
  let detail = await json(page.request, '/api/member/research-directions/' + id)
  const repaired = await page.request.patch('/api/member/research-directions/' + id + '/papers/' + failed.id, {
    headers: csrf, data: { expected_revision: detail.draft.revision, title: 'Member supplied corrected title', abstract: 'My own understanding of event detection.' },
  })
  expect(repaired.ok(), await repaired.text()).toBeTruthy()
  detail = await json(page.request, '/api/member/research-directions/' + id)
  const verified = await page.request.post('/api/member/research-directions/' + id + '/papers/verify', {
    headers: csrf, data: { expected_revision: detail.draft.revision, ref_id: failed.id, verified: true },
  })
  expect(verified.ok(), await verified.text()).toBeTruthy()
  const paper = (await verified.json()).paper
  expect(paper.source).toBe('user_edit')
  expect(paper.verified).toBeTruthy()
  expect(paper.material_level).toBe('user_abstract')
  await page.request.post('/api/member/research-directions/' + id + '/archive', { headers: csrf })
})

test('disabled feature keeps old links and editable preferences working', async ({ browser }, info) => {
  test.skip(!process.env.RD_DISABLED_E2E, 'Requires the isolated disabled-feature server')
  const context = await browser.newContext({ baseURL: 'http://127.0.0.1:8108', viewport: info.project.use.viewport })
  await expect.poll(async () => {
    try { return (await context.request.get('/ready')).status() } catch { return 0 }
  }, { timeout: 30_000 }).toBe(200)
  const page = await context.newPage()
  await login(page, 'e2e_legacy')
  await page.goto('/portal/research-directions')
  await expect(page).toHaveURL(/\/portal\/profile/)
  await expect(page.getByLabel('原有研究描述', { exact: true })).toHaveValue('旧研究描述')
  await expect(page.getByRole('tab', { name: /我的研究方向/ })).toHaveCount(0)
  const disabled = await json(context.request, '/api/member/research-directions')
  expect(disabled.enabled).toBeFalsy()
  const rejected = await context.request.post('/api/member/research-directions', { headers: await headers(page), data: { name: '不能写入的方向' } })
  expect(rejected.status()).toBe(403)
  const saved = page.waitForResponse(response => response.request().method() === 'PUT' && /\/api\/member\/profiles\/\d+$/.test(response.url()))
  await page.getByRole('button', { name: '保存偏好', exact: true }).click()
  expect((await saved).status()).toBe(200)
  await context.close()
})

test('keyboard direction switching and browser back preserve unfinished edits', async ({ page }, info) => {
  const username = 'e2e_nav_' + info.project.name + '_' + Date.now()
  const account = await page.request.post('/api/admin/member-accounts', {
    headers: { Authorization: 'Bearer rd-e2e-token' },
    data: { username, open_id: 'ou_' + username, password: 'e2e-password-123' },
  })
  expect(account.status()).toBe(201)
  await login(page, username)
  if (info.project.name === 'mobile') await page.getByRole('button', { name: '打开导航' }).click()
  await page.getByRole('menuitem', { name: /我的画像/ }).click()
  const alpha = await createDirection(page, '研究方向 Alpha', 'Event camera research on edge object detection.')
  const beta = await createDirection(page, '研究方向 Beta', 'A second research interest about low power detection.')
  await page.getByLabel('简单说说你在研究什么', { exact: true }).fill('An unfinished edit that should be saved before switching.')
  if (info.project.name === 'mobile') {
    await page.getByLabel('选择研究方向').click()
    await page.getByRole('option', { name: '研究方向 Alpha · 草稿', exact: true }).click()
  } else {
    const target = page.locator('.rd-sidebar').getByRole('button', { name: /研究方向 Alpha/ })
    await target.focus()
    await page.keyboard.press('Enter')
  }
  await page.getByRole('dialog', { name: '有未保存的修改' }).getByRole('button', { name: '保存并继续', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '有未保存的修改' })).toBeHidden()
  await expect(page.getByLabel('方向名称', { exact: true })).toHaveValue('研究方向 Alpha')
  expect((await json(page.request, '/api/member/research-directions/' + beta)).draft.description).toContain('unfinished edit')
  await page.getByLabel('方向名称', { exact: true }).fill('未保存的 Alpha')
  await page.goBack({ waitUntil: 'commit' })
  await page.getByRole('dialog', { name: '有未保存的修改' }).getByRole('button', { name: '继续编辑', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '有未保存的修改' })).toBeHidden()
  await expect(page.getByLabel('方向名称', { exact: true })).toHaveValue('未保存的 Alpha')
  await page.goBack({ waitUntil: 'commit' })
  await page.getByRole('dialog', { name: '有未保存的修改' }).getByRole('button', { name: '放弃修改', exact: true }).click()
  await expect(page).toHaveURL(/\/portal\/?$/)
  expect((await json(page.request, '/api/member/research-directions/' + alpha)).draft.name).toBe('研究方向 Alpha')
})
