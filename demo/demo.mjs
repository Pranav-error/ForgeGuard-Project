import puppeteer from 'puppeteer-core'
import fs from 'fs'
const BASE = process.argv[2], ROOT = process.argv[3], R = ROOT + '/demo_documents/', OUT = process.argv[4]
const sleep = ms => new Promise(r => setTimeout(r, ms))
const b = await puppeteer.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, userDataDir: OUT + '/profile', defaultViewport: { width: 1280, height: 800 } })
const p = await b.newPage(); const errs = []
p.on('pageerror', e => errs.push(e.message))
const cdp = await p.createCDPSession(); await cdp.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: OUT + '/downloads' })
const ok = (n, v) => console.log(v ? 'Pass' : 'FAIL', n)
const text = () => p.evaluate(() => document.body.innerText)
const until = async (fn, ms = 30000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await fn()) return true; await sleep(250) } return false }
const has = re => until(async () => re.test(await text()))
const caption = async t => { console.log(new Date().toISOString().slice(11,19), t); await p.evaluate(t => { let c = document.getElementById('cap'); if (!c) { c = document.createElement('div'); c.id = 'cap'; c.style.cssText = 'position:fixed;left:50%;bottom:18px;transform:translateX(-50%);z-index:99999;background:rgba(15,23,42,.93);color:#fff;font:600 17px system-ui;padding:11px 22px;border-radius:10px;pointer-events:none;white-space:nowrap'; document.body.appendChild(c) } c.textContent = t }, t); await sleep(1800) }
// outline what is about to be used, so the viewer can follow
const mark = async el => { await el.evaluate(e => { e.scrollIntoView({ block: 'center', behavior: 'smooth' }) }); await sleep(600); await el.evaluate(e => { const t = e.type === 'file' ? e.parentElement : e; t.style.outline = '3px solid #d97706'; setTimeout(() => { t.style.outline = '' }, 900) }); await sleep(900) }
const button = async label => (await p.evaluateHandle(l => [...document.querySelectorAll('button,a')].filter(x => x.innerText.trim().startsWith(l)).at(-1), label)).asElement()
const click = async label => { const e = await button(label); await mark(e); await e.click(); await sleep(400) }
const press = async (sel) => { const e = await p.$(sel); await mark(e); await e.click(); await sleep(400) }
const type = async (el, v) => { await mark(el); await el.click({ clickCount: 3 }); await el.type(v, { delay: 45 }) }
const file = async (i, ...f) => { const e = (await p.$$('input[type=file]'))[i]; await mark(e); await e.uploadFile(...f); await sleep(700) }
const names = () => p.$$('input[placeholder="e.g. jane_doe"]')
const top = async () => { await p.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' })); await sleep(900) }
const result = () => p.evaluate(() => [...document.querySelectorAll('section')].find(s => s.innerText.startsWith('Result'))?.innerText ?? '')
const waitResult = async () => { await until(async () => /Download report/.test(await result())); await until(() => p.$eval('img[alt]', i => i.naturalWidth > 0).catch(() => false), 8000); await top() }

await p.goto(BASE + '/', { waitUntil: 'networkidle0' })
const rec = await p.screencast({ path: OUT + '/demo.webm' })
await caption('ForgeGuard: is this document real?'); await sleep(1500)
await click('Get started'); await caption('A verifier creates an account')
await click('Create account'); await type(await p.$('#email'), 'verifier@college.edu'); await type(await p.$('#password'), 'demo password')
await press('button[type=submit]'); ok('register', await has(/Account created/)); await sleep(1000)
await press('button[type=submit]'); ok('sign in', await until(() => p.url().endsWith('/dashboard'))); await caption('An empty dashboard shows the three steps'); await sleep(1500)
await click('Verify'); await caption('Step 1: register the signer’s reference signature')
await type((await names())[0], 'demo_signer'); await file(0, R + 'reference_signature.png'); await click('Register signature'); ok('signature registered', await has(/registered for "demo_signer"/)); await sleep(1500)
await caption('Step 2: a genuine identity document'); await file(1, R + 'genuine_identity.png'); await click('Verify document'); await waitResult()
let r = await result(); ok('genuine document: ' + r.split('\n').slice(1, 4).join(' '), /Genuine/.test(r)); await caption('Genuine: all four checks, with reasons'); await sleep(3500)
await caption('The same card with a forged signature'); await file(1, R + 'impostor_signature.png'); await click('Verify document'); await waitResult()
r = await result(); ok('impostor signature: ' + r.split('\n').slice(1, 4).join(' '), !/Genuine/.test(r)); await caption('Not accepted: the signature check fails'); await sleep(3500)
await caption('Now a card with an edited region'); await file(1, R + 'tampered_identity.png'); await click('Verify document'); await waitResult()
r = await result(); ok('tampered document: ' + r.split('\n').slice(1, 4).join(' '), !/Genuine/.test(r) && /tamper/.test(r)); await caption('The edited region is outlined on the heatmap')
await p.evaluate(() => document.querySelector('img[alt]').scrollIntoView({ block: 'center', behavior: 'smooth' })); await sleep(4000); await top()
await caption('A PDF report for the file'); await click('Download report'); ok('report downloaded', await until(() => fs.readdirSync(OUT + '/downloads').some(f => f.endsWith('.pdf')), 15000)); await sleep(1500)
await caption('Step 3: a batch of invoices, one with a wrong total')
await p.evaluate(() => { const s = document.querySelectorAll('select')[1]; Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, 'invoice'); s.dispatchEvent(new Event('change', { bubbles: true })) })
const signer = (await names())[2]; await mark(signer); await signer.click({ clickCount: 3 }); await signer.press('Backspace'); await caption('Invoices carry no signature, so the batch needs no signer ID')
await file(2, R + 'invoice_correct.png', R + 'invoice_mismatched.png'); await click('Verify batch')
ok('batch', await until(() => p.$eval('table', t => t.innerText.includes('invoice_mismatched')).catch(() => false)))
await p.evaluate(() => document.querySelector('table').scrollIntoView({ block: 'center', behavior: 'smooth' })); await sleep(900)
const batch = await p.$eval('table', t => t.innerText); console.log(batch)
await caption('Only the wrong total fails the OCR arithmetic check'); await sleep(4000); await top()
await click('History'); await caption('Every verification is kept'); ok('history', await has(/Identity/i)); await press('button[aria-expanded]'); await caption('Each with its reason and sub-scores'); await sleep(3000)
await click('Analytics'); ok('analytics', await has(/Total verifications/i)); await caption('Analytics across your documents'); await sleep(2500)
await p.evaluate(() => window.scrollTo({ top: 9999, behavior: 'smooth' })); await sleep(2000); await top()
await click('Sign out'); ok('sign out', await until(() => p.url().endsWith('/login')))
await caption('Now the administrator signs in')
await type(await p.$('#email'), 'admin@college.edu'); await type(await p.$('#password'), 'admin password'); await press('button[type=submit]')
ok('admin sign in', await until(() => p.url().endsWith('/dashboard'))); await click('Admin'); ok('audit log', await has(/anchored/)); await caption('The audit log records every step'); await sleep(2500)
await click('Run integrity check'); ok('ledger intact', await has(/Chain intact/)); await top(); await caption('The hash-chain ledger confirms no result was altered'); await sleep(4000)
ok('no page errors ' + errs.join('; '), !errs.length)
await rec.stop(); await b.close()
