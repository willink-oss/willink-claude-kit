// measure.mjs — render-gate.py に渡す測定 JSON を、描いた後の画面から作る見本（Playwright）。
//   node measure.mjs <url> <selectors.json> > measure.json
//   selectors.json: {"contrast": [{"id": "btn", "selector": ".btn-primary", "kind": "text"}],
//                    "widths": [320, 375, 1280], "tnum": ["Geist"]}
// 測るのは contrast（getComputedStyle の字の色と、祖先をたどった最初の不透明な地）・overflow・tnum の 3 つ。
// focus・overlap・hover の画素の測定（前後の 2 枚・線だけ消す / 字だけ消すの 3 枚の差）はまだ道具にしていない。
// ⚠️ この見本は CI で回していない（判定の render-gate.py だけが self-test を持つ）。使う前に 1 回、直しを外すと
//    render-gate が赤になることを確かめる。
import { chromium } from 'playwright';
import { readFileSync } from 'node:fs';

const [url, selPath] = process.argv.slice(2);
const sel = JSON.parse(readFileSync(selPath, 'utf8'));
const browser = await chromium.launch();
const out = { contrast: [], overflow: [], tnum: [] };
for (const width of sel.widths ?? [375, 1280]) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  await page.goto(url, { waitUntil: 'networkidle' });
  if (width === (sel.widths ?? [375, 1280])[0]) {
    for (const c of sel.contrast ?? []) {
      const got = await page.$eval(c.selector, (el) => {
        const fg = getComputedStyle(el).color;
        let n = el;
        let bg = 'rgb(255, 255, 255)';
        while (n) {
          const b = getComputedStyle(n).backgroundColor;
          if (b && !/rgba\(.*,\s*0\)$/.test(b) && b !== 'transparent') { bg = b; break; }
          n = n.parentElement;
        }
        return { fg, bg };
      });
      out.contrast.push({ id: c.id, kind: c.kind ?? 'text', ...got });
    }
    for (const font of sel.tnum ?? []) {
      const widths = await page.evaluate((f) => [...'0123456789'].map((d) => {
        const s = document.createElement('span');
        s.textContent = d;
        s.style.cssText = `font-family:${f};font-size:100px;font-variant-numeric:tabular-nums;position:absolute;white-space:pre`;
        document.body.appendChild(s);
        const w = Math.round(s.getBoundingClientRect().width * 100) / 100;
        s.remove();
        return w;
      }), font);
      out.tnum.push({ font, digit_widths: widths });
    }
  }
  const right = await page.evaluate(() => Math.max(...[...document.querySelectorAll('body *')].map((e) => e.getBoundingClientRect().right)));
  out.overflow.push({ id: 'page', viewport: width, right: Math.ceil(right) });
  await page.close();
}
await browser.close();
process.stdout.write(JSON.stringify(out, null, 2) + '\n');
