// Record a short video of an example viewer, frame by frame, with headless Chromium (Playwright).
// Used for the docs Gallery (Documentation/assets/gallery). Works without a GPU (software WebGL).
//
//   python -m http.server 8765                      # from the repo root, in another terminal
//   node Tools/record_viewer.js <mode> <outdir> [first last] [width]
//   ffmpeg -framerate 30 -i <outdir>/f%04d.png -vf "scale=960:-2,format=yuv420p" \
//          -c:v libx264 -preset slow -crf 26 -movflags +faststart -an out.mp4
//
// mode:   stromgren  one full turn around the shells (240 frames)
//         impact     every snapshot, 5 frames each, with a slow orbit and a hold on the last one (30 frames)
//         star       all snapshots blended in steps of 1/8, Auto camera on (225 frames); [first last]
//                    picks a frame range, so several processes can share the work (software WebGL is slow)
// width:  canvas width in pixels (default 1280; height is 16:9)
// Needs `npm i playwright` (and `npx playwright install chromium`) if Playwright is not already installed.
const { chromium } = require('playwright');
const fs = require('fs');
const [mode, out, first, last, W = '1280'] = process.argv.slice(2);
const dirs = {stromgren: 'Stromgren_Ionization_Front', impact: 'Planet_Impact', star: 'Star_Formation'};
if (!dirs[mode] || !out){ console.log('usage: node Tools/record_viewer.js <stromgren|impact|star> <outdir> [first last] [width]'); process.exit(1); }
const base = process.env.VIEWER_BASE || 'http://localhost:8765';
fs.mkdirSync(out, {recursive: true});
(async () => {
  const b = await chromium.launch({args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist']});
  const p = await b.newPage({viewport: {width: +W + 300, height: Math.round(+W * 9 / 16) + 80}});   // 300 px side panel, 80 px time bar
  p.on('pageerror', e => console.log('page error:', e.message));
  await p.goto(`${base}/Example/${dirs[mode]}/Viewer/index.html`);
  await p.waitForFunction(() => window.__ready, null, {timeout: 300000});
  await p.addStyleTag({content: '#keys,#note,#hint{display:none!important}'});   // no key hints or progress notes in the video
  const cv = p.locator('#c'), box = await cv.boundingBox();
  const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
  const raf = () => p.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
  let n = 0;
  const shot = async () => { await raf(); await cv.screenshot({path: `${out}/f${String(n++).padStart(4, '0')}.png`}); };
  let mx = cx;   // orbit = a mouse drag; restart it from the centre before it leaves the canvas
  const drag = async dx => { mx += dx;
    if (mx > box.x + box.width - 5 || mx < box.x + 5){ await p.mouse.up(); mx = cx; await p.mouse.move(mx, cy); await p.mouse.down(); }
    await p.mouse.move(mx, cy); };
  const slider = (id, v) => p.evaluate(([id, v]) => { const s = document.getElementById(id); s.value = v; s.dispatchEvent(new Event('input')); }, [id, v]);
  if (mode === 'stromgren'){
    await p.waitForTimeout(1500);
    await p.mouse.move(cx, cy); await p.mouse.down();
    const N = 240, dx = 2 * Math.PI / N / 0.006;           // the viewer turns 0.006 rad per pixel dragged
    for (let i = 0; i < N; i++){ await shot(); await drag(dx); }
    await p.mouse.up();
  } else if (mode === 'impact'){
    await p.waitForFunction(() => document.getElementById('tload').textContent === 'all loaded', null, {timeout: 600000});
    const nF = await p.evaluate(() => +document.getElementById('tslider').max + 1);
    await p.mouse.move(cx, cy); await p.mouse.down();
    for (let i = 0; i < nF; i++){
      await slider('tslider', i);
      await p.waitForFunction(i => document.getElementById('tslider').dataset.shown === String(i), i, {timeout: 60000});   // decoded on demand
      for (let k = 0; k < 5; k++){ await shot(); await drag(1.2); }
    }
    for (let k = 0; k < 30; k++){ await shot(); await drag(1.2); }   // hold the last snapshot
    await p.mouse.up();
  } else {
    await p.waitForFunction(() => { const s = [...document.querySelectorAll('#buf span')]; return s.length > 1 && s.every(x => x.classList.contains('r')); }, null, {timeout: 900000});
    const nF = await p.evaluate(() => +document.getElementById('t').max + 1);
    const j1 = last !== undefined ? +last : 8 * (nF - 1) + 1;
    for (let j = +(first || 0); j < j1; j++){
      const t = j / 8; if (t > nF - 1 + 1e-6) break;
      n = j;                                                     // frame number = position in the whole video
      await slider('t', t);
      await p.waitForFunction(() => !document.getElementById('note').classList.contains('show'), null, {timeout: 60000});
      await p.waitForTimeout(60);
      await shot();
    }
  }
  console.log(mode, 'done, last frame', n - 1);
  await b.close();
})();
